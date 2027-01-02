"""Non-vacuous projectable-response gate enumeration (spec 6.8 D2)."""

from __future__ import annotations

import os
from typing import Any

from .guard import RESPONSE_RESOURCE_OVERRIDES, resource_for_tool
from .mcp_client import AuditError

CONFIRMATION_MARKERS = {"deleted", "success", "ok", "error", "details", "message"}

REFERENCE_TOOLS: dict[str, str] = {
    "customers": "get_customer_by_id",
    "items": "get_item_by_id",
    "units": "get_unit_by_id",
    "invoices": "get_invoice_by_id",
    "estimates": "get_estimate_by_id",
    "expenses": "get_expense_by_id",
    "expense_categories": "get_expense_category_by_id",
    "payments": "get_payment_by_id",
    "payment_methods": "get_payment_method_by_id",
    "custom_fields": "get_custom_field_by_id",
    "tax_types": "get_tax_type_by_id",
    "notes": "get_note_by_id",
    "recurring_invoices": "get_recurring_invoice_by_id",
    "roles": "get_role_by_id",
}


def _flag() -> bool:
    return os.getenv("ALLOW_ALL_AGGREGATE", "false").lower() in ("true", "1", "yes")


def _find_records(value: Any, depth: int = 0) -> list[dict[str, Any]]:
    if depth > 5:
        return []
    if isinstance(value, dict):
        if value.get("id") is not None and not (set(value) <= {"id"}):
            return [value]
        for key in ("data", "result", "payload", "item", "role", "customer"):
            if key in value:
                found = _find_records(value[key], depth + 1)
                if found:
                    return found
        for item in value.values():
            found = _find_records(item, depth + 1)
            if found:
                return found
    elif isinstance(value, list):
        records: list[dict[str, Any]] = []
        for item in value:
            records.extend(_find_records(item, depth + 1))
        return records
    return []


def _is_confirmation(data: Any) -> bool:
    if isinstance(data, dict):
        if not data:
            return True
        if set(data) <= {"id", "deleted"} and ("deleted" in data or set(data) <= {"id"}):
            return True
        return bool(set(data) & CONFIRMATION_MARKERS) and any(
            key in data for key in CONFIRMATION_MARKERS
        )
    if isinstance(data, list):
        return len(data) == 0
    return False


def _response_proof(data: Any) -> str:
    if isinstance(data, dict):
        keys = sorted(str(k) for k in data.keys())
        if not keys:
            return "empty object"
        return f"response keys={keys[:20]}"
    if isinstance(data, list):
        return f"response list length={len(data)}"
    return f"response type={type(data).__name__}"


def _probe_response(run, tool: str, args: dict[str, Any], call, account: str) -> dict[str, Any]:
    if _is_confirmation(call.data):
        return {
            "status": "SKIP",
            "detail": (f"{tool}: live response proved no projectable record fields "
                       f"({_response_proof(call.data)})"),
        }
    records = _find_records(call.data)
    if not records:
        return {
            "status": "SKIP",
            "detail": (f"{tool}: live response proved no projectable record fields "
                       f"({_response_proof(call.data)})"),
        }
    record = records[0]
    ident = record.get("id")
    resource = RESPONSE_RESOURCE_OVERRIDES.get(tool) or resource_for_tool(tool)
    ref_tool = REFERENCE_TOOLS.get(resource)
    client = run.clients.get(account)
    if not ref_tool or client is None:
        return {
            "status": "FAIL",
            "detail": f"{tool}: cannot resolve live reference resource for {resource!r}",
        }
    try:
        default_call = client.call(ref_tool, {"id": ident, "include_all_fields": False})
        full_call = client.call(ref_tool, {"id": ident, "include_all_fields": True})
        run.tools_called.add(ref_tool)
    except Exception as exc:
        return {
            "status": "FAIL",
            "detail": f"{tool}: reference {ref_tool} calls failed: {type(exc).__name__}: {exc}",
        }
    if default_call.is_error or full_call.is_error:
        return {
            "status": "FAIL",
            "detail": (
                f"{tool}: reference {ref_tool} returned error "
                f"(default={default_call.is_error}, full={full_call.is_error})"
            ),
        }
    default_record = _find_records(default_call.data)
    full_record = _find_records(full_call.data)
    if not default_record or not full_record:
        return {
            "status": "FAIL",
            "detail": f"{tool}: reference {ref_tool} returned no readable record",
        }
    default_keys = set(default_record[0])
    full_keys = set(full_record[0])
    response_keys = set(record)
    if not default_keys <= full_keys:
        return {
            "status": "FAIL",
            "detail": (f"{tool}: reference default keys not subset of full: "
                       f"default={sorted(default_keys)} full={sorted(full_keys)}"),
        }
    if _flag():
        if not response_keys <= full_keys:
            return {
                "status": "FAIL",
                "detail": (f"{tool}: gate=true response keys beyond full reference: "
                           f"{sorted(response_keys - full_keys)}"),
            }
        if not (response_keys - default_keys):
            return {
                "status": "FAIL",
                "detail": (f"{tool}: gate=true response keys {sorted(response_keys)} "
                           f"did not expand beyond default {sorted(default_keys)}"),
            }
        return {
            "status": "PASS",
            "detail": (f"{tool}: gate=true default-vs-full asserted "
                       f"(response={sorted(response_keys)} default={sorted(default_keys)} "
                       f"full={sorted(full_keys)})"),
        }
    extra = sorted(response_keys - default_keys)
    if extra:
        return {
            "status": "FAIL",
            "detail": (f"{tool}: gate=false response leaked projectable fields {extra} "
                       f"(default={sorted(default_keys)} response={sorted(response_keys)})"),
        }
    return {
        "status": "PASS",
        "detail": (f"{tool}: gate=false default projection asserted "
                   f"(response={sorted(response_keys)} default={sorted(default_keys)})"),
    }


def capture_call(run, tool: str, args: dict[str, Any], call, account: str,
                 source: str = "call") -> None:
    if not run.guard.is_mutating(tool) or call.is_error:
        return
    if tool in run.gate_asserted:
        return
    existing = run.gate_probes.get(tool)
    if existing is not None and existing.get("status") != "SKIP":
        return
    probe = _probe_response(run, tool, args, call, account)
    if existing is not None and existing.get("status") == "SKIP" and probe["status"] == "SKIP":
        return
    run.gate_probes[tool] = probe


def run_gate_enumeration(run, full_run: bool = True) -> None:
    """Record one gate result per mutating tool from captured live responses."""
    for tool in run.client.tools():
        name = str(tool.get("name") or "")
        annotations = tool.get("annotations") or {}
        if annotations.get("readOnlyHint") is not False:
            continue
        if name in run.gate_asserted:
            run.record(
                "projection", "gate_enumeration",
                f"gate enumeration {name}", name, "PASS",
                "default-vs-full gate asserted in projection lifecycle checks",
            )
            continue
        probe = run.gate_probes.get(name)
        if probe is None:
            if not full_run:
                continue
            run.record(
                "projection", "gate_enumeration",
                f"gate enumeration {name}", name, "FAIL",
                "no successful live response captured for mutating tool gate enumeration",
            )
            continue
        run.record(
            "projection", "gate_enumeration",
            f"gate enumeration {name}", name, probe["status"], probe["detail"],
        )

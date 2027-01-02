"""Owned-target guard live probes, numeric/link classification, cleanup."""

from __future__ import annotations

import json

from ..expect import require
from ..guard import LinkFieldMap, MutationGuard, container_for, is_id_like
from ..harness import Scenario, scenario
from ._helpers import make_customer, make_role, make_tax_type

DELETION_TOOLS = [
    "create_customer", "update_customer", "delete_customers_by_id",
    "create_role", "update_role", "delete_role_by_id",
    "create_tax_type", "delete_tax_type_by_id", "create_invoice",
    "update_invoice",
]


def _guard_refuses(guard: MutationGuard, tool: str, args: dict, account: str) -> None:
    try:
        guard.check(tool, args, account)
    except Exception:
        return
    raise AssertionError(f"guard allowed {account} {tool} on {args}")


def _refusal_detail(guard: MutationGuard, tool: str, args: dict,
                    account: str, needle: str) -> None:
    try:
        guard.check(tool, args, account)
    except Exception as exc:
        if needle not in str(exc):
            raise AssertionError(f"wrong refusal detail: {exc}") from exc
        return
    raise AssertionError(f"guard allowed {tool} on foreign payload {args!r}")


@scenario("deletion", "owned_target_guard", tools=DELETION_TOOLS)
def owned_target_guard(sc: Scenario) -> None:
    guard = sc.run.guard
    customer_id = make_customer(sc, "guard-customer")
    tax_id = make_tax_type(sc, "guard-tax")
    role_id = make_role(sc, "guard-role")

    log_before = len(sc.run.clients["primary"].call_log)
    sc.expect_guard_refusal(
        "foreign numeric ID refused with zero underlying calls",
        "delete_customers_by_id", {"id": 999999999},
    )
    sc.expect_guard_refusal(
        "foreign update target refused with zero underlying calls",
        "update_customer", {"id": 999999999, "name": "foreign"},
    )
    sc.expect_guard_refusal(
        "foreign numeric ID inside nested Pydantic taxes refused",
        "create_invoice", {
            "customer_id": customer_id,
            "invoice_number": sc.fixture("guard-inv")[:60],
            "invoice_date": "2027-01-02T00:00:00+00:00",
            "template_name": "invoice1",
            "items": [{"name": "x", "quantity": 1, "price": 1.0}],
            "taxes": [{"tax_type_id": 999999999, "name": "x",
                       "percent": 1.0, "amount": 1.0}],
        },
    )
    sc.expect_guard_refusal(
        "foreign numeric ID inside nested custom_fields refused",
        "create_invoice", {
            "customer_id": customer_id,
            "invoice_number": sc.fixture("guard-inv")[:60],
            "invoice_date": "2027-01-02T00:00:00+00:00",
            "template_name": "invoice1",
            "items": [{"name": "x", "quantity": 1, "price": 1.0}],
            "custom_fields": [{"custom_field_id": 999999999, "value": "x"}],
        },
    )
    sc.expect_guard_refusal(
        "foreign link customer_id on create_invoice refused",
        "create_invoice", {
            "customer_id": 999999999,
            "invoice_number": sc.fixture("guard-inv")[:60],
            "invoice_date": "2027-01-02T00:00:00+00:00",
            "template_name": "invoice1",
            "items": [{"name": "x", "quantity": 1, "price": 1.0}],
        },
    )
    sc.expect_guard_refusal(
        "foreign link currency_id inside create_expense payload refused",
        "create_expense", {
            "expense_date": "2026-06-22",
            "expense_category_id": 999999999,
            "amount": 1.0,
            "currency_id": 13,
        },
    )
    sc.check("banked guard refusals made zero MCP tool calls",
             lambda: require(
                 len(sc.run.clients["primary"].call_log) == log_before,
                 "guard refusal invoked an MCP tool"))

    # Cross-resource same numeric ID: owned customer id used as a role id.
    owned_role_ids: set[str] = set()
    for (acct, resource, _container), values in guard.owned.items():
        if acct == "primary" and resource == "roles":
            owned_role_ids |= set(values)
    cross_id = str(customer_id)
    extra_customers = []
    idx = 0
    while cross_id in owned_role_ids:
        extra = make_customer(sc, f"guard-extra-{idx}")
        extra_customers.append(extra)
        cross_id = str(extra)
        idx += 1
        if idx > 10:
            raise AssertionError("could not find customer id distinct from owned role ids")
    sc.expect_guard_refusal(
        "cross-resource same numeric ID refused as role target",
        "delete_role_by_id", {"id": int(cross_id)},
    )

    def _numeric_scalar_targets() -> bool:
        numeric = guard.targets("delete_customers_by_id", {"id": customer_id})
        textual = guard.targets("delete_customers_by_id", {"id": str(customer_id)})
        return numeric == textual and bool(numeric) and is_id_like(3) == is_id_like("3") == "3"

    sc.check("numeric ID-like scalar matches its string form in guard targets",
             _numeric_scalar_targets, tool="guard")

    sc.check("link field titles resolve to related resource types",
             lambda: require(
                 guard.link_map.resolve("customer_id") == "customers"
                 and guard.link_map.resolve("tax_type_id") == "tax_types"
                 and guard.link_map.resolve("custom_field_id") == "custom_fields"
                 and guard.link_map.resolve("expense_category_id") == "expense_categories"
                 and guard.link_map.resolve("payment_method_id") == "payment_methods"
                 and guard.link_map.resolve("invoice_id") == "invoices"
                 and guard.link_map.resolve("currency_id") == "currencies"
                 and guard.link_map.resolve("company_id") == "companies",
                 "link field title mapping mismatch"),
             tool="guard")
    sc.check("field-ID link map absent from live metadata (titles only) and alias self-tested",
             lambda: require(
                 len(guard.link_map.field_ids) == 0
                 and _alias_selfcheck(),
                 f"expected empty live field_ids, got {guard.link_map.field_ids}"),
             tool="guard")
    sc.check("JSON-string payload parameter inventory is empty and alias path self-tested",
             lambda: require(
                 _no_json_payload_params(sc) and _json_alias_selfcheck(),
                 "unexpected JSON payload parameter or alias selfcheck failure"),
             tool="guard")
    sc.check("container dimension is explicitly empty for global resource IDs",
             lambda: require(
                 container_for("delete_customers_by_id", {"id": customer_id}) == ""
                 and _container_scope_selfcheck(),
                 "container_for did not return empty or container scoping failed"),
             tool="guard")

    # Nested Pydantic ownership: foreign nested tax id refused, owned passes.
    owned_guard = MutationGuard(mutating_tools=guard.mutating_tools,
                                link_map=guard.link_map, shapes=guard.shapes)
    owned_guard.own("x", "customers", customer_id)
    owned_guard.own("x", "tax_types", tax_id)
    sc.check("nested owned link IDs pass guard while foreign nested fails",
             lambda: (
                 owned_guard.check("create_invoice", {
                     "customer_id": customer_id,
                     "taxes": [{"tax_type_id": tax_id}],
                 }, "x"),
                 _expect_refusal(owned_guard, "create_invoice", {
                     "customer_id": customer_id,
                     "taxes": [{"tax_type_id": 888888888}],
                 }, "x"),
             ), tool="guard")


def _expect_refusal(guard: MutationGuard, tool: str, args: dict, account: str) -> bool:
    try:
        guard.check(tool, args, account)
    except Exception:
        return True
    return False


def _alias_selfcheck() -> bool:
    alias = LinkFieldMap(titles={}, field_ids={})
    alias.register_field("field_link_1", "customer_id", "customers")
    return (
        alias.resolve("customer_id") == "customers"
        and alias.resolve("field_link_1") == "customers"
    )


def _json_alias_selfcheck() -> bool:
    guard = MutationGuard(mutating_tools={"update_customer"},
                          link_map=LinkFieldMap(), owned={}, allowed={})
    guard.own("acct", "customers", "3")
    guard.json_keys.update({"payload"})
    try:
        guard.check("update_customer", {
            "id": 3, "payload": json.dumps({"invoice_id": 999999}),
        }, "acct")
    except Exception as exc:
        return "invoices id=999999" in str(exc)
    return False


def _container_scope_selfcheck() -> bool:
    guard = MutationGuard(mutating_tools={"delete_note_by_id"},
                          link_map=LinkFieldMap(), owned={}, allowed={})
    guard.own("acct", "notes", "7", container="101")
    return (
        guard._owned_contains("acct", "notes", "7", "101")
        and not guard._owned_contains("acct", "notes", "7", "102")
        and not guard._owned_contains("acct", "notes", "7", "")
    )


def _no_json_payload_params(sc: Scenario) -> bool:
    for tool in sc.run.client.tools():
        props = (tool.get("inputSchema") or {}).get("properties") or {}
        for name in props:
            if str(name).endswith("_json") or str(name) in {
                "filters_json", "filter_json", "fields_json", "records_json",
            }:
                return False
    return True

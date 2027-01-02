"""Owned-target mutation guard (spec 6.8 E) for the InvoiceShelf audit.

Refuses destructive/mutating calls unless every target ID was created by this
audit run for the same account and resource type (and container, where one
exists), or is explicitly allowlisted. Mutating tools are derived from live
tool metadata (readOnlyHint=False); a prefix list is only a fallback.

InvoiceShelf identifiers are numeric and globally unique per resource table.
The API has no nested parent containers, so each target is scoped by resource
type with an empty container; cross-resource ID collisions are still refused.
Link-field titles map to related resource types; the backend exposes fixed
title keys and no distinct field-ID link definitions, so FIELD_ID_LINKS stays
empty and title-key mapping is used (field-ID aliases are still supported and
self-tested). JSON numeric ID-like scalars are classified exactly like their
string form. Nested objects and arrays (Pydantic model parameters) are
inspected recursively. InvoiceShelf has no JSON-string payload parameters.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from .mcp_client import AuditError

MUTATING_PREFIXES = (
    "create_", "update_", "delete_", "remove_", "bulk_", "set_", "add_",
    "send_", "clone_", "change_", "convert_", "duplicate_", "upload_",
    "import_", "merge_", "move_", "copy_", "assign_", "archive_",
    "restore_", "toggle_", "cancel_", "revoke_", "trigger_",
)

TOOL_RESOURCE_MAP: dict[str, str] = {
    # Customers
    "list_all_customers": "customers",
    "get_customer_by_id": "customers",
    "get_customer_roles_by_id": "customers",
    "get_customer_stats": "customers",
    "create_customer": "customers",
    "update_customer": "customers",
    "delete_customers_by_id": "customers",
    # Items
    "list_all_items": "items",
    "get_item_by_id": "items",
    "create_item": "items",
    "update_item": "items",
    "delete_items_by_id": "items",
    # Units
    "list_all_units": "units",
    "get_unit_by_id": "units",
    "create_unit": "units",
    "update_unit": "units",
    "delete_unit_by_id": "units",
    # Invoices
    "list_all_invoices": "invoices",
    "get_invoice_by_id": "invoices",
    "create_invoice": "invoices",
    "update_invoice": "invoices",
    "delete_invoices_by_id": "invoices",
    "send_invoice": "invoices",
    "clone_invoice": "invoices",
    "change_invoice_status": "invoices",
    "get_invoice_send_preview": "invoices",
    # Estimates
    "list_all_estimates": "estimates",
    "get_estimate_by_id": "estimates",
    "create_estimate": "estimates",
    "update_estimate": "estimates",
    "delete_estimates_by_id": "estimates",
    "send_estimate": "estimates",
    "clone_estimate": "estimates",
    "change_estimate_status": "estimates",
    "convert_estimate_to_invoice": "estimates",
    "get_estimate_send_preview": "estimates",
    # Expenses
    "list_all_expenses": "expenses",
    "get_expense_by_id": "expenses",
    "create_expense": "expenses",
    "update_expense": "expenses",
    "delete_expenses_by_id": "expenses",
    "duplicate_expense": "expenses",
    # Expense categories
    "list_all_expense_categories": "expense_categories",
    "get_expense_category_by_id": "expense_categories",
    "create_expense_category": "expense_categories",
    "update_expense_category": "expense_categories",
    "delete_expense_category_by_id": "expense_categories",
    # Payments
    "list_all_payments": "payments",
    "get_payment_by_id": "payments",
    "create_payment": "payments",
    "update_payment": "payments",
    "delete_payments_by_id": "payments",
    "send_payment": "payments",
    "get_payment_send_preview": "payments",
    # Payment methods
    "list_all_payment_methods": "payment_methods",
    "get_payment_method_by_id": "payment_methods",
    "create_payment_method": "payment_methods",
    "update_payment_method": "payment_methods",
    "delete_payment_method_by_id": "payment_methods",
    # Custom fields
    "list_all_custom_fields": "custom_fields",
    "get_custom_field_by_id": "custom_fields",
    "create_custom_field": "custom_fields",
    "update_custom_field": "custom_fields",
    "delete_custom_field_by_id": "custom_fields",
    # Tax types
    "list_all_tax_types": "tax_types",
    "get_tax_type_by_id": "tax_types",
    "create_tax_type": "tax_types",
    "update_tax_type": "tax_types",
    "delete_tax_type_by_id": "tax_types",
    # Notes
    "list_all_notes": "notes",
    "get_note_by_id": "notes",
    "create_note": "notes",
    "update_note": "notes",
    "delete_note_by_id": "notes",
    # Recurring invoices
    "list_all_recurring_invoices": "recurring_invoices",
    "get_recurring_invoice_by_id": "recurring_invoices",
    "create_recurring_invoice": "recurring_invoices",
    "update_recurring_invoice": "recurring_invoices",
    "delete_recurring_invoices_by_id": "recurring_invoices",
    # Roles
    "list_all_roles": "roles",
    "get_role_by_id": "roles",
    "create_role": "roles",
    "update_role": "roles",
    "delete_role_by_id": "roles",
    # Companies / reference read-only helpers
    "list_all_companies": "companies",
    "get_current_company": "companies",
    "get_company_roles_by_id": "companies",
    "get_current_user_roles": "users",
}

LINK_FIELDS: dict[str, str] = {
    "customer_id": "customers",
    "customer_ids": "customers",
    "invoice_id": "invoices",
    "invoice_ids": "invoices",
    "estimate_id": "estimates",
    "estimate_ids": "estimates",
    "expense_id": "expenses",
    "expense_ids": "expenses",
    "payment_id": "payments",
    "payment_ids": "payments",
    "expense_category_id": "expense_categories",
    "expense_category_ids": "expense_categories",
    "payment_method_id": "payment_methods",
    "payment_method_ids": "payment_methods",
    "item_id": "items",
    "item_ids": "items",
    "unit_id": "units",
    "unit_ids": "units",
    "tax_type_id": "tax_types",
    "tax_type_ids": "tax_types",
    "custom_field_id": "custom_fields",
    "custom_field_ids": "custom_fields",
    "role_id": "roles",
    "role_ids": "roles",
    "currency_id": "currencies",
    "country_id": "countries",
    "company_id": "companies",
    "company_ids": "companies",
    "user_id": "users",
    "user_ids": "users",
    "owner_id": "users",
    "creator_id": "users",
}

# InvoiceShelf exposes fixed title keys only and no distinct field-ID link
# metadata; field_ids stays empty and title-key mapping is used.
FIELD_ID_LINKS: dict[str, str] = {}

_JSON_PAYLOAD_KEYS = {"filters_json", "filter_json", "fields_json", "records_json"}

RESPONSE_RESOURCE_OVERRIDES: dict[str, str] = {
    "convert_estimate_to_invoice": "invoices",
}

# Mutating tools whose input targets a different resource than their response.
TARGET_RESOURCE_OVERRIDES: dict[str, str] = {
    "convert_estimate_to_invoice": "estimates",
}


def _numeric_canonical(value: Any) -> str | None:
    """Normalize a numeric-shaped scalar/string ID (3 == "3")."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return None
    if isinstance(value, str):
        text = value.strip()
        if text and text.isdigit():
            return text
    return None


def is_id_like(value: Any) -> str | None:
    return _numeric_canonical(value)


class IdShapeRegistry:
    """Live-derived ID shape registry per resource type."""

    def __init__(self) -> None:
        self.observed: dict[str, set[str]] = {}
        self.schema_kind: dict[str, str] = {}

    def observe(self, resource: str, value: Any) -> None:
        if not resource or value is None or isinstance(value, bool):
            return
        if isinstance(value, (dict, list, tuple)):
            return
        text = str(value).strip()
        if not text:
            return
        kind = "numeric" if text.isdigit() else "text"
        self.observed.setdefault(resource, set()).add(kind)

    def observe_snapshot(self, snapshot: dict[str, Any] | None) -> None:
        for resource, info in (snapshot or {}).items():
            if not isinstance(info, dict):
                continue
            for ident in info.get("ids") or []:
                text = str(ident)
                self.observe(resource, text.rsplit(":", 1)[-1])

    def observe_tools(self, tools: list[dict[str, Any]]) -> None:
        for tool in tools:
            name = str(tool.get("name") or "")
            resource = TOOL_RESOURCE_MAP.get(name, "")
            props = (tool.get("inputSchema") or {}).get("properties") or {}
            for prop, spec in props.items():
                target = resource if prop == "id" else LINK_FIELDS.get(prop)
                if not target:
                    continue
                kind = _schema_kind(spec)
                if kind:
                    self.schema_kind.setdefault(target, kind)
                for nested_name, nested_spec in _nested_props(spec).items():
                    nested_target = LINK_FIELDS.get(nested_name)
                    if nested_target:
                        nested_kind = _schema_kind(nested_spec)
                        if nested_kind:
                            self.schema_kind.setdefault(nested_target, nested_kind)

    def kind(self, resource: str) -> str | None:
        observed = self.observed.get(resource, set())
        if "text" in observed:
            return "text"
        if "numeric" in observed:
            return "numeric"
        return self.schema_kind.get(resource)


def _schema_kind(spec: Any) -> str | None:
    if not isinstance(spec, dict):
        return None
    kind = spec.get("type")
    if kind == "integer":
        return "numeric"
    if kind == "string":
        return "text"
    for variant in spec.get("anyOf") or []:
        inner = _schema_kind(variant)
        if inner:
            return inner
    return None


def canonical_target(resource: str, value: Any,
                     registry: IdShapeRegistry | None = None) -> str | None:
    kind = registry.kind(resource) if registry is not None else None
    if kind == "numeric":
        return _numeric_canonical(value)
    if kind == "text":
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if isinstance(value, float) and not value.is_integer():
                return None
            return str(int(value)) if isinstance(value, float) else str(value)
        return None
    numeric = _numeric_canonical(value)
    if numeric is not None:
        return numeric
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def resource_for_tool(tool: str) -> str:
    return TOOL_RESOURCE_MAP.get(tool, "")


def target_resource_for_tool(tool: str) -> str:
    return TARGET_RESOURCE_OVERRIDES.get(tool, resource_for_tool(tool))


@dataclass
class LinkFieldMap:
    """Maps link field titles *and* field IDs to related resource types."""

    titles: dict[str, str] = field(default_factory=lambda: dict(LINK_FIELDS))
    field_ids: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for key, value in FIELD_ID_LINKS.items():
            self.field_ids.setdefault(key, value)

    def register_field(self, field_id: str, title: str, resource_type: str) -> None:
        fid = str(field_id)
        self.field_ids[fid] = resource_type
        if title:
            self.titles[title] = resource_type
        numeric = is_id_like(fid)
        if numeric and numeric != fid:
            self.field_ids[numeric] = resource_type

    def resolve(self, key: str) -> str | None:
        if key in self.titles:
            return self.titles[key]
        if key in self.field_ids:
            return self.field_ids[key]
        return None

    def populate_from_live(self, tools: list[dict[str, Any]]) -> None:
        for tool in tools:
            props = (tool.get("inputSchema") or {}).get("properties") or {}
            for prop, spec in props.items():
                nested = _nested_props(spec)
                for nested_name in nested:
                    resource = self.resolve(nested_name) or self.resolve(prop)
                    if resource and nested_name.endswith("_id"):
                        self.titles.setdefault(nested_name, resource)
                if prop.endswith("_id"):
                    resource = self.resolve(prop)
                    if resource:
                        self.titles.setdefault(prop, resource)


def _nested_props(spec: Any) -> dict[str, Any]:
    if not isinstance(spec, dict):
        return {}
    if spec.get("type") == "object" and isinstance(spec.get("properties"), dict):
        return spec["properties"]
    if spec.get("type") == "array":
        item = spec.get("items") or {}
        if isinstance(item, dict) and item.get("type") == "object":
            return item.get("properties") or {}
    for variant in spec.get("anyOf") or []:
        inner = _nested_props(variant)
        if inner:
            return inner
    return {}


def container_for(tool: str, args: dict[str, Any], resource: str = "") -> str:
    # InvoiceShelf IDs are globally unique per resource table and the API has
    # no nested containers; the container dimension is always empty.
    return ""


@dataclass
class MutationGuard:
    mutating_tools: set[str] = field(default_factory=set)
    link_map: LinkFieldMap = field(default_factory=LinkFieldMap)
    shapes: IdShapeRegistry = field(default_factory=IdShapeRegistry)
    json_keys: set[str] = field(default_factory=lambda: set(_JSON_PAYLOAD_KEYS))
    owned: dict[tuple[str, str, str], set[str]] = field(default_factory=dict)
    allowed: dict[tuple[str, str, str], set[str]] = field(default_factory=dict)

    @classmethod
    def from_tools(cls, tools: list[dict[str, Any]]) -> "MutationGuard":
        mutating: set[str] = set()
        json_keys = set(_JSON_PAYLOAD_KEYS)
        for tool in tools:
            name = str(tool.get("name") or "")
            annotations = tool.get("annotations") or {}
            read_only = annotations.get("readOnlyHint")
            if read_only is False:
                mutating.add(name)
            elif read_only is None and name.startswith(MUTATING_PREFIXES):
                mutating.add(name)
            props = (tool.get("inputSchema") or {}).get("properties") or {}
            for prop, spec in props.items():
                desc = str((spec or {}).get("description") or "").lower()
                if prop.endswith("_json") or "json" in desc:
                    json_keys.add(prop)
        link_map = LinkFieldMap()
        link_map.populate_from_live(tools)
        shapes = IdShapeRegistry()
        shapes.observe_tools(tools)
        return cls(mutating_tools=mutating, link_map=link_map,
                   shapes=shapes, json_keys=json_keys)

    def observe(self, resource: str, value: Any) -> None:
        self.shapes.observe(resource, value)

    def observe_snapshot(self, snapshot: dict[str, Any] | None) -> None:
        self.shapes.observe_snapshot(snapshot)

    def is_mutating(self, tool: str) -> bool:
        if self.mutating_tools:
            return tool in self.mutating_tools
        return tool.startswith(MUTATING_PREFIXES)

    def own(self, account: str, resource: str, value: Any,
            container: str = "") -> str:
        canonical = canonical_target(resource, value, self.shapes)
        if canonical is None:
            return ""
        self.shapes.observe(resource, canonical)
        key = (account, resource, str(container))
        self.owned.setdefault(key, set()).add(canonical)
        return canonical

    def allow(self, account: str, resource: str, value: Any,
              container: str = "") -> None:
        canonical = canonical_target(resource, value, self.shapes)
        if canonical is None:
            return
        self.shapes.observe(resource, canonical)
        key = (account, resource, str(container))
        self.allowed.setdefault(key, set()).add(canonical)

    def _owned_contains(self, account: str, resource: str, value: str,
                        container: str = "") -> bool:
        key = (account, resource, str(container))
        return value in self.owned.get(key, set()) or value in self.allowed.get(key, set())

    def _collect_link_values(self, resource: str, container: str, value: Any,
                             targets: list[tuple[str, str, str]]) -> None:
        if isinstance(value, dict):
            for item in value.values():
                self._collect_link_values(resource, container, item, targets)
        elif isinstance(value, list):
            for item in value:
                self._collect_link_values(resource, container, item, targets)
        elif isinstance(value, tuple):
            for item in value:
                self._collect_link_values(resource, container, item, targets)
        else:
            target = canonical_target(resource, value, self.shapes)
            if target:
                targets.append((resource, container, target))

    def _parsed_json(self, key: str, value: Any) -> Any:
        if not isinstance(value, str):
            return None
        stripped = value.strip()
        if not (
            key.endswith("_json")
            or key in self.json_keys
            or stripped.startswith("{")
            or stripped.startswith("[")
        ):
            return None
        try:
            parsed = json.loads(value)
        except (json.JSONDecodeError, TypeError):
            return None
        return parsed if isinstance(parsed, (dict, list)) else None

    def _walk_nested(self, node: Any,
                     targets: list[tuple[str, str, str]]) -> None:
        if isinstance(node, list):
            for item in node:
                self._walk_nested(item, targets)
            return
        if not isinstance(node, dict):
            return
        for key, value in node.items():
            target_resource = self.link_map.resolve(key)
            if target_resource:
                self._collect_link_values(target_resource, "", value, targets)
            elif isinstance(value, (dict, list)):
                self._walk_nested(value, targets)
            else:
                parsed = self._parsed_json(key, value)
                if parsed is not None:
                    self._walk_nested(parsed, targets)

    def targets(self, tool: str, args: dict[str, Any],
                account: str = "primary") -> list[tuple[str, str, str]]:
        """Collect (resource_type, container, id) targets from a mutating call."""
        targets: list[tuple[str, str, str]] = []
        default_resource = target_resource_for_tool(tool)
        container = container_for(tool, args, default_resource) if default_resource else ""
        for key, value in args.items():
            if key in ("ctx",):
                continue
            if key == "id" and default_resource:
                target = canonical_target(default_resource, value, self.shapes)
                if target:
                    targets.append((default_resource, container, target))
                continue
            if key == "ids" and default_resource:
                items = value if isinstance(value, list) else [value]
                for item in items:
                    target = canonical_target(default_resource, item, self.shapes)
                    if target:
                        targets.append((default_resource, container, target))
                continue
            target_resource = self.link_map.resolve(key)
            if target_resource:
                self._collect_link_values(target_resource, "", value, targets)
                continue
            if isinstance(value, (dict, list)):
                self._walk_nested(value, targets)
            else:
                parsed = self._parsed_json(key, value)
                if parsed is not None:
                    self._walk_nested(parsed, targets)
        return targets

    def check(self, tool: str, args: dict[str, Any], account: str = "primary") -> None:
        if not self.is_mutating(tool):
            return
        for resource, container, target in self.targets(tool, args, account):
            if self._owned_contains(account, resource, target, container):
                continue
            raise AuditError(
                f"{tool}: refusing to mutate {resource} id={target}"
                f"{' in container ' + container if container else ''}; it was not "
                f"created by this audit run for account {account!r} and is not allowlisted."
            )

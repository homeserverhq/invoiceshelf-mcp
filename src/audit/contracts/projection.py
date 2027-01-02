"""Projection, aggregate-gate and privacy contracts (Section 3G/3J)."""

from __future__ import annotations

import os
from typing import Any

from ..expect import check_keys_subset, require
from ..harness import Scenario, scenario
from ._helpers import (
    email_fixture,
    make_category,
    make_custom_field,
    make_customer,
    make_expense,
    make_invoice,
    make_item,
    make_note,
    make_payment,
    make_payment_method,
    make_recurring_invoice,
    make_role,
    make_tax_type,
    make_unit,
    record_of,
)

PROJECTION_TOOLS = [
    "list_all_customers", "get_customer_by_id", "list_all_items",
    "get_item_by_id", "list_all_units", "get_unit_by_id",
    "list_all_invoices", "get_invoice_by_id", "list_all_estimates",
    "get_estimate_by_id", "list_all_expenses", "get_expense_by_id",
    "list_all_expense_categories", "get_expense_category_by_id",
    "list_all_payments", "get_payment_by_id", "list_all_payment_methods",
    "get_payment_method_by_id", "list_all_custom_fields",
    "get_custom_field_by_id", "list_all_tax_types", "get_tax_type_by_id",
    "list_all_notes", "get_note_by_id", "list_all_recurring_invoices",
    "get_recurring_invoice_by_id", "list_all_roles", "get_role_by_id",
    "list_invoice_templates", "list_estimate_templates",
    "search_customers_and_users", "search_users",
]


def _flag() -> bool:
    return os.getenv("ALLOW_ALL_AGGREGATE", "false").lower() in ("true", "1", "yes")


def _item_by_id(items: list[Any], ident: Any) -> dict[str, Any]:
    for item in items:
        if isinstance(item, dict) and str(item.get("id")) == str(ident):
            return item
    raise AssertionError(f"fixture id={ident} not found among {len(items)} items")


def _check_projection(sc: Scenario, label: str, resource: str,
                      ident: Any, get_tool: str, list_tool: str,
                      list_args: dict[str, Any] | None = None) -> None:
    default = sc.call(f"{label} get default", get_tool,
                      {"id": ident, "include_all_fields": False})
    full = sc.call(f"{label} get full", get_tool,
                   {"id": ident, "include_all_fields": True})
    drec = record_of(default) if isinstance(default.data, dict) and default.data.get("id") is not None else {}
    frec = record_of(full) if isinstance(full.data, dict) and full.data.get("id") is not None else {}
    sc.check(f"{get_tool} default is subset of full and expands",
             lambda: (
                 check_keys_subset(drec, frec, get_tool),
                 require(bool(set(frec) - set(drec)),
                         f"{get_tool} full did not expand: default={sorted(drec)} full={sorted(frec)}"),
             ))
    args = list_args or {}
    list_default = sc.call(f"{label} list default", list_tool,
                           {**args, "include_all_fields": False})
    list_full = sc.call(f"{label} list full", list_tool,
                        {**args, "include_all_fields": True})
    d_item = _item_by_id(list_default.any_records(), ident)
    f_item = _item_by_id(list_full.any_records(), ident)
    sc.check(f"{list_tool} aggregate gate",
             lambda: _check_list_gate(list_tool, d_item, f_item))


def _check_list_gate(tool: str, d_item: dict[str, Any],
                     f_item: dict[str, Any]) -> None:
    check_keys_subset(d_item, f_item, tool)
    if _flag():
        require(bool(set(f_item) - set(d_item)),
                f"{tool}: ALLOW_ALL_AGGREGATE=true full list did not expand "
                f"(both {sorted(d_item)})")
    else:
        require(set(d_item) == set(f_item),
                f"{tool}: ALLOW_ALL_AGGREGATE=false gate bypassed: "
                f"default={sorted(d_item)} full={sorted(f_item)}")


@scenario("projection", "resource_projections_and_gates", tools=PROJECTION_TOOLS)
def resource_projections_and_gates(sc: Scenario) -> None:
    customers = make_customer(sc, "proj-customer")
    _check_projection(sc, "customer", "customers", customers,
                      "get_customer_by_id", "list_all_customers",
                      {"page_size": 0})
    item = make_item(sc, "proj-item")
    _check_projection(sc, "item", "items", item, "get_item_by_id",
                      "list_all_items", {"page_size": 0})
    unit = make_unit(sc, "proj-unit")
    _check_projection(sc, "unit", "units", unit, "get_unit_by_id",
                      "list_all_units")
    category = make_category(sc, "proj-category")
    _check_projection(sc, "category", "expense_categories", category,
                      "get_expense_category_by_id",
                      "list_all_expense_categories")
    pm = make_payment_method(sc, "proj-pm")
    _check_projection(sc, "payment method", "payment_methods", pm,
                      "get_payment_method_by_id", "list_all_payment_methods")
    tax = make_tax_type(sc, "proj-tax")
    _check_projection(sc, "tax type", "tax_types", tax,
                      "get_tax_type_by_id", "list_all_tax_types")
    note = make_note(sc, "proj-note")
    _check_projection(sc, "note", "notes", note, "get_note_by_id",
                      "list_all_notes")
    field = make_custom_field(sc, "proj-field")
    _check_projection(sc, "custom field", "custom_fields", field,
                      "get_custom_field_by_id", "list_all_custom_fields")
    role = make_role(sc, "proj-role")
    _check_projection(sc, "role", "roles", role, "get_role_by_id",
                      "list_all_roles")
    invoice = make_invoice(sc, customers, "proj-invoice")
    _check_projection(sc, "invoice", "invoices", invoice, "get_invoice_by_id",
                      "list_all_invoices", {"page_size": 0})
    estimate = sc.call("create proj estimate", "create_estimate", {
        "customer_id": customers,
        "estimate_number": sc.fixture("proj-estimate")[:60],
        "estimate_date": __import__("datetime").date.today().isoformat(),
        "template_name": "estimate1",
        "items": [{"name": sc.fixture("proj-est-line"), "quantity": 1,
                   "price": 10.0}],
    })
    estimate_id = record_of(estimate).get("id")
    sc.own("estimates", estimate_id)
    sc.cleanup("delete_estimates_by_id", {"id": estimate_id})
    _check_projection(sc, "estimate", "estimates", estimate_id,
                      "get_estimate_by_id", "list_all_estimates",
                      {"page_size": 0})
    expense = make_expense(sc, category, "proj-expense")
    _check_projection(sc, "expense", "expenses", expense, "get_expense_by_id",
                      "list_all_expenses", {"page_size": 0})
    payment = make_payment(sc, customers, "proj-payment")
    _check_projection(sc, "payment", "payments", payment, "get_payment_by_id",
                      "list_all_payments", {"page_size": 0})
    recurring = make_recurring_invoice(sc, customers, "proj-recurring")
    _check_projection(sc, "recurring", "recurring_invoices", recurring,
                      "get_recurring_invoice_by_id",
                      "list_all_recurring_invoices", {"page_size": 0})

    for label, tool, key in (
        ("invoice templates", "list_invoice_templates", "invoiceTemplates"),
        ("estimate templates", "list_estimate_templates", "estimateTemplates"),
    ):
        default = sc.call(f"list {label} default", tool,
                          {"include_all_fields": False})
        full = sc.call(f"list {label} full", tool,
                       {"include_all_fields": True})
        def _items(call, key=key):
            from ..mcp_client import decode_value
            data = call.data if isinstance(call.data, dict) else {}
            items = decode_value(data.get(key)) if isinstance(data.get(key), str) else data.get(key)
            return items or []
        d_items = _items(default)
        f_items = _items(full)
        sc.require(f"{tool} projection default subset of full",
                   bool(d_items) and bool(f_items)
                   and set(d_items[0]) <= set(f_items[0]),
                   f"default={d_items[:1]!r} full={f_items[:1]!r}")
        if _flag():
            if set(f_items[0]) - set(d_items[0]):
                sc.require(f"{tool} aggregate gate expands under true",
                           set(d_items[0]) < set(f_items[0]))
            else:
                sc._record(f"{tool} aggregate gate", tool, "SKIP",
                           f"{tool}: full response exposes only {sorted(d_items[0])}; "
                           f"no additional projectable fields exist")
        else:
            sc.require(f"{tool} false gate keeps projection",
                       set(d_items[0]) == set(f_items[0]),
                       f"default={sorted(d_items[0])} full={sorted(f_items[0])}")

    # Privacy: token-heavy nested roles/creators are stripped from default
    # projections; default company/customer projections hide full-only fields.
    cust_default = sc.call("customer privacy default", "get_customer_by_id",
                           {"id": customers, "include_all_fields": False})
    sc.require("customer default hides roles/creator fields",
               "roles" not in record_of(cust_default)
               and set(record_of(cust_default)) <= {
                   "id", "name", "email", "currency_id", "phone"})

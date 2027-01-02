"""CRUD lifecycle, domain-mutation and nested-parameter contracts."""

from __future__ import annotations

from typing import Any

from ..expect import require
from ..harness import Scenario, scenario
from ._helpers import (
    bootstrap_currency,
    current_user_email,
    email_fixture,
    make_category,
    make_custom_field,
    make_customer,
    make_expense,
    make_invoice,
    make_item,
    make_payment,
    make_payment_method,
    make_recurring_invoice,
    make_role,
    make_tax_type,
    make_unit,
    now_datetime,
    record_of,
    today_date,
)

CUSTOMERS_TOOLS = [
    "list_all_customers", "get_customer_by_id", "get_customer_roles_by_id",
    "get_customer_stats", "create_customer", "update_customer",
    "delete_customers_by_id",
]
ITEMS_TOOLS = [
    "list_all_items", "get_item_by_id", "create_item", "update_item",
    "delete_items_by_id",
]
UNITS_TOOLS = [
    "list_all_units", "get_unit_by_id", "create_unit", "update_unit",
    "delete_unit_by_id",
]
EXPENSE_CATEGORIES_TOOLS = [
    "list_all_expense_categories", "get_expense_category_by_id",
    "create_expense_category", "update_expense_category",
    "delete_expense_category_by_id",
]
PAYMENT_METHODS_TOOLS = [
    "list_all_payment_methods", "get_payment_method_by_id",
    "create_payment_method", "update_payment_method",
    "delete_payment_method_by_id",
]
TAX_TYPES_TOOLS = [
    "list_all_tax_types", "get_tax_type_by_id", "create_tax_type",
    "update_tax_type", "delete_tax_type_by_id",
]
NOTES_TOOLS = [
    "list_all_notes", "get_note_by_id", "create_note", "update_note",
    "delete_note_by_id",
]
CUSTOM_FIELDS_TOOLS = [
    "list_all_custom_fields", "get_custom_field_by_id", "create_custom_field",
    "update_custom_field", "delete_custom_field_by_id",
]
ROLES_TOOLS = [
    "list_all_roles", "get_role_by_id", "create_role", "update_role",
    "delete_role_by_id",
]
INVOICES_TOOLS = [
    "list_all_invoices", "get_invoice_by_id", "create_invoice",
    "update_invoice", "delete_invoices_by_id", "send_invoice",
    "clone_invoice", "change_invoice_status", "list_invoice_templates",
    "get_invoice_send_preview",
]
ESTIMATES_TOOLS = [
    "list_all_estimates", "get_estimate_by_id", "create_estimate",
    "update_estimate", "delete_estimates_by_id", "send_estimate",
    "clone_estimate", "change_estimate_status", "convert_estimate_to_invoice",
    "list_estimate_templates", "get_estimate_send_preview",
]
EXPENSES_TOOLS = [
    "list_all_expenses", "get_expense_by_id", "create_expense",
    "update_expense", "delete_expenses_by_id", "duplicate_expense",
]
PAYMENTS_TOOLS = [
    "list_all_payments", "get_payment_by_id", "create_payment",
    "update_payment", "delete_payments_by_id", "send_payment",
    "get_payment_send_preview",
]
RECURRING_TOOLS = [
    "list_all_recurring_invoices", "get_recurring_invoice_by_id",
    "create_recurring_invoice", "update_recurring_invoice",
    "delete_recurring_invoices_by_id",
]

ADDRESS = {
    "name": "Audit Billing",
    "address_street_1": "1 Main St",
    "address_street_2": "Suite 2",
    "city": "Springfield",
    "state": "IL",
    "country_id": "1",
    "zip": "62701",
    "phone": "555-0100",
    "fax": "555-0101",
}


def _ids_from_list(call) -> set[str]:
    records = call.any_records()
    ids: set[str] = set()
    for item in records:
        if isinstance(item, dict) and item.get("id") is not None:
            ids.add(str(item["id"]))
    return ids


@scenario("crud", "customers_lifecycle", tools=CUSTOMERS_TOOLS)
def customers_lifecycle(sc: Scenario) -> None:
    name = sc.fixture("crud-customer")
    email = email_fixture(sc, "crud-customer")
    created = sc.call("create customer", "create_customer", {
        "name": name,
        "email": email,
        "currency_id": str(bootstrap_currency(sc)),
        "phone": "555-0100",
        "billing": ADDRESS,
        "shipping": ADDRESS,
        "enable_portal": False,
    })
    cid = record_of(created).get("id")
    sc.own("customers", cid)
    sc.cleanup("delete_customers_by_id", {"id": cid})

    default = sc.call("get customer default", "get_customer_by_id",
                      {"id": cid, "include_all_fields": False})
    full = sc.call("get customer full", "get_customer_by_id",
                   {"id": cid, "include_all_fields": True})
    sc.require("customer fresh read persists",
               record_of(default).get("id") == cid
               and record_of(default).get("name") == name)
    sc.require("customer default projection is common-only subset",
               set(record_of(default)) <= {"id", "name", "email", "currency_id", "phone"},
               f"default fields={sorted(record_of(default))}")
    sc.require("customer full expands and includes address",
               bool(set(record_of(full)) - set(record_of(default)))
               and record_of(full).get("billing") is not None,
               f"full fields={sorted(record_of(full))}")

    roles_default = sc.call("customer roles default", "get_customer_roles_by_id",
                            {"id": cid, "include_all_fields": False})
    roles_full = sc.call("customer roles full", "get_customer_roles_by_id",
                         {"id": cid, "include_all_fields": True})
    role_defaults = (
        roles_default.data.get("roles")
        if isinstance(roles_default.data, dict) else None
    )
    role_fulls = (
        roles_full.data.get("roles")
        if isinstance(roles_full.data, dict) else None
    )
    sc.require("customer roles endpoint returns list",
               isinstance(role_defaults, list) and isinstance(role_fulls, list),
               f"default={roles_default.data!r} full={roles_full.data!r}")
    default_role_dicts = [r for r in role_defaults or [] if isinstance(r, dict)]
    full_role_dicts = [r for r in role_fulls or [] if isinstance(r, dict)]
    full_by_id = {str(r.get("id")): r for r in full_role_dicts}
    sc.require("customer roles default projection common only",
               bool(default_role_dicts)
               and len(default_role_dicts) == len(role_defaults or [])
               and all(set(r) <= {"id", "name", "title"} for r in default_role_dicts),
               f"default roles={role_defaults!r}")
    sc.require("customer roles default subset of full",
               bool(default_role_dicts)
               and len(full_by_id) == len(full_role_dicts)
               and all(
                   str(r.get("id")) in full_by_id
                   and set(r) <= set(full_by_id[str(r.get("id"))])
                   for r in default_role_dicts
               ),
               f"default={default_role_dicts!r} full={full_role_dicts!r}")
    sc.require("customer roles full expands role fields",
               bool(default_role_dicts)
               and bool(full_role_dicts)
               and any(
                   bool(set(full_by_id[str(r.get("id"))]) - set(r))
                   for r in default_role_dicts
                   if str(r.get("id")) in full_by_id
               ),
               f"default={default_role_dicts!r} full={full_role_dicts!r}")
    stats_default = sc.call("customer stats default", "get_customer_stats",
                            {"id": cid, "include_all_fields": False})
    stats_full = sc.call("customer stats full", "get_customer_stats",
                         {"id": cid, "include_all_fields": True})
    sc.require("customer stats has meta",
               isinstance(stats_default.data, dict) and "meta" in stats_default.data)
    sc.require("customer stats full expands beyond default",
               bool(set(stats_full.data) - set(stats_default.data)),
               f"default={sorted(stats_default.data)} full={sorted(stats_full.data)}")

    listed = sc.call("list customers", "list_all_customers",
                     {"page_size": 0, "include_all_fields": False})
    sc.require("created customer appears in list", str(cid) in _ids_from_list(listed))

    updated_name = sc.fixture("crud-customer-updated")
    sc.call("update customer", "update_customer", {
        "id": cid, "name": updated_name, "phone": "555-0101",
        "billing": {**ADDRESS, "city": "Updated City"},
        "shipping": {**ADDRESS, "zip": "62702"},
        "enable_portal": True,
    })
    after = sc.call("get customer after update", "get_customer_by_id",
                    {"id": cid, "include_all_fields": True})
    sc.require("customer update persisted",
               record_of(after).get("name") == updated_name
               and record_of(after).get("phone") == "555-0101")

    sc.call("delete customer", "delete_customers_by_id", {"id": cid})
    sc.expect_error("deleted customer get errors", "get_customer_by_id", {"id": cid})
    remaining = sc.call("list customers after delete", "list_all_customers",
                        {"page_size": 0})
    sc.require("deleted customer excluded from list",
               str(cid) not in _ids_from_list(remaining))


@scenario("crud", "items_lifecycle", tools=ITEMS_TOOLS)
def items_lifecycle(sc: Scenario) -> None:
    created = sc.call("create item", "create_item", {
        "name": sc.fixture("crud-item"), "price": 100, "description": "audit",
    })
    iid = record_of(created).get("id")
    sc.own("items", iid)
    sc.cleanup("delete_items_by_id", {"id": iid})
    default = sc.call("get item default", "get_item_by_id",
                      {"id": iid, "include_all_fields": False})
    full = sc.call("get item full", "get_item_by_id",
                   {"id": iid, "include_all_fields": True})
    sc.require("item default common-only subset",
               set(record_of(default)) <= {"id", "name", "price", "unit_id", "currency_id"})
    sc.require("item full expands", set(record_of(full)) > set(record_of(default)))
    listed = sc.call("list items", "list_all_items", {"page_size": 0})
    sc.require("created item appears in list", str(iid) in _ids_from_list(listed))
    sc.call("update item", "update_item",
            {"id": iid, "name": sc.fixture("crud-item-updated"), "price": 150})
    after = sc.call("get item after update", "get_item_by_id",
                    {"id": iid, "include_all_fields": True})
    sc.require("item update reflected",
               record_of(after).get("name") == sc.fixture("crud-item-updated")
               and record_of(after).get("price") == 150)
    sc.call("delete item", "delete_items_by_id", {"id": iid})
    sc.expect_error("deleted item get errors", "get_item_by_id", {"id": iid})
    remaining = sc.call("list items after delete", "list_all_items", {"page_size": 0})
    sc.require("deleted item excluded from list", str(iid) not in _ids_from_list(remaining))


@scenario("crud", "units_lifecycle", tools=UNITS_TOOLS)
def units_lifecycle(sc: Scenario) -> None:
    created = sc.call("create unit", "create_unit", {"name": sc.fixture("crud-unit")})
    uid = record_of(created).get("id")
    sc.own("units", uid)
    sc.cleanup("delete_unit_by_id", {"id": uid})
    default = sc.call("get unit default", "get_unit_by_id",
                      {"id": uid, "include_all_fields": False})
    full = sc.call("get unit full", "get_unit_by_id",
                   {"id": uid, "include_all_fields": True})
    sc.require("unit default common-only subset",
               set(record_of(default)) <= {"id", "name"})
    sc.require("unit full expands", set(record_of(full)) > set(record_of(default)))
    listed = sc.call("list units", "list_all_units", {})
    sc.require("created unit appears in list", str(uid) in _ids_from_list(listed))
    sc.call("update unit", "update_unit",
            {"id": uid, "name": sc.fixture("crud-unit-updated")})
    after = sc.call("get unit after update", "get_unit_by_id",
                    {"id": uid, "include_all_fields": True})
    sc.require("unit update reflected",
               record_of(after).get("name") == sc.fixture("crud-unit-updated"))
    sc.call("delete unit", "delete_unit_by_id", {"id": uid})
    sc.expect_error("deleted unit get errors", "get_unit_by_id", {"id": uid})


@scenario("crud", "expense_categories_lifecycle", tools=EXPENSE_CATEGORIES_TOOLS)
def expense_categories_lifecycle(sc: Scenario) -> None:
    created = sc.call("create expense category", "create_expense_category", {
        "name": sc.fixture("crud-category"), "description": "audit",
    })
    cid = record_of(created).get("id")
    sc.own("expense_categories", cid)
    sc.cleanup("delete_expense_category_by_id", {"id": cid})
    default = sc.call("get category default", "get_expense_category_by_id",
                      {"id": cid, "include_all_fields": False})
    full = sc.call("get category full", "get_expense_category_by_id",
                   {"id": cid, "include_all_fields": True})
    sc.require("category default common-only subset",
               set(record_of(default)) <= {"id", "name", "description", "company_id"})
    sc.require("category full expands", set(record_of(full)) > set(record_of(default)))
    listed = sc.call("list categories", "list_all_expense_categories", {})
    sc.require("created category appears in list", str(cid) in _ids_from_list(listed))
    sc.call("update category", "update_expense_category",
            {"id": cid, "name": sc.fixture("crud-category-updated")})
    after = sc.call("get category after update", "get_expense_category_by_id",
                    {"id": cid, "include_all_fields": True})
    sc.require("category update reflected",
               record_of(after).get("name") == sc.fixture("crud-category-updated"))
    sc.call("delete category", "delete_expense_category_by_id", {"id": cid})
    sc.expect_error("deleted category get errors",
                    "get_expense_category_by_id", {"id": cid})


@scenario("crud", "payment_methods_lifecycle", tools=PAYMENT_METHODS_TOOLS)
def payment_methods_lifecycle(sc: Scenario) -> None:
    created = sc.call("create payment method", "create_payment_method",
                      {"name": sc.fixture("crud-pm")})
    pid = record_of(created).get("id")
    sc.own("payment_methods", pid)
    sc.cleanup("delete_payment_method_by_id", {"id": pid})
    default = sc.call("get payment method default", "get_payment_method_by_id",
                      {"id": pid, "include_all_fields": False})
    full = sc.call("get payment method full", "get_payment_method_by_id",
                   {"id": pid, "include_all_fields": True})
    sc.require("payment method default common-only subset",
               set(record_of(default)) <= {"id", "name", "type"})
    sc.require("payment method full expands",
               set(record_of(full)) > set(record_of(default)))
    listed = sc.call("list payment methods", "list_all_payment_methods", {})
    sc.require("created payment method appears in list",
               str(pid) in _ids_from_list(listed))
    sc.call("update payment method", "update_payment_method",
            {"id": pid, "name": sc.fixture("crud-pm-updated")})
    after = sc.call("get payment method after update",
                    "get_payment_method_by_id",
                    {"id": pid, "include_all_fields": True})
    sc.require("payment method update reflected",
               record_of(after).get("name") == sc.fixture("crud-pm-updated"))
    sc.call("delete payment method", "delete_payment_method_by_id", {"id": pid})
    sc.expect_error("deleted payment method get errors",
                    "get_payment_method_by_id", {"id": pid})


@scenario("crud", "tax_types_lifecycle", tools=TAX_TYPES_TOOLS)
def tax_types_lifecycle(sc: Scenario) -> None:
    created = sc.call("create tax type", "create_tax_type", {
        "name": sc.fixture("crud-tax"), "calculation_type": "percentage",
        "percent": "10", "description": "audit",
    })
    tid = record_of(created).get("id")
    sc.own("tax_types", tid)
    sc.cleanup("delete_tax_type_by_id", {"id": tid})
    default = sc.call("get tax type default", "get_tax_type_by_id",
                      {"id": tid, "include_all_fields": False})
    full = sc.call("get tax type full", "get_tax_type_by_id",
                   {"id": tid, "include_all_fields": True})
    sc.require("tax type default common-only subset",
               set(record_of(default)) <= {"id", "name", "calculation_type", "percent"})
    sc.require("tax type full expands", set(record_of(full)) > set(record_of(default)))
    listed = sc.call("list tax types", "list_all_tax_types", {})
    sc.require("created tax type appears in list", str(tid) in _ids_from_list(listed))
    sc.call("update tax type", "update_tax_type",
            {"id": tid, "name": sc.fixture("crud-tax-updated"), "percent": "15"})
    after = sc.call("get tax type after update", "get_tax_type_by_id",
                    {"id": tid, "include_all_fields": True})
    sc.require("tax type update reflected",
               record_of(after).get("name") == sc.fixture("crud-tax-updated"))
    sc.call("delete tax type", "delete_tax_type_by_id", {"id": tid})
    sc.expect_error("deleted tax type get errors", "get_tax_type_by_id", {"id": tid})


@scenario("crud", "notes_lifecycle", tools=NOTES_TOOLS)
def notes_lifecycle(sc: Scenario) -> None:
    created = sc.call("create note", "create_note", {
        "type": "invoice", "name": sc.fixture("crud-note"),
        "notes": "audit note", "is_default": False,
    })
    nid = record_of(created).get("id")
    sc.own("notes", nid)
    sc.cleanup("delete_note_by_id", {"id": nid})
    default = sc.call("get note default", "get_note_by_id",
                      {"id": nid, "include_all_fields": False})
    full = sc.call("get note full", "get_note_by_id",
                   {"id": nid, "include_all_fields": True})
    sc.require("note default common-only subset",
               set(record_of(default)) <= {"id", "name", "type", "is_default"})
    sc.require("note full expands", set(record_of(full)) > set(record_of(default)))
    listed = sc.call("list notes", "list_all_notes", {})
    sc.require("created note appears in list", str(nid) in _ids_from_list(listed))
    sc.call("update note", "update_note",
            {"id": nid, "name": sc.fixture("crud-note-updated"),
             "notes": "updated note"})
    after = sc.call("get note after update", "get_note_by_id",
                    {"id": nid, "include_all_fields": True})
    sc.require("note update reflected",
               record_of(after).get("name") == sc.fixture("crud-note-updated"))
    sc.call("delete note", "delete_note_by_id", {"id": nid})
    sc.expect_error("deleted note get errors", "get_note_by_id", {"id": nid})


@scenario("crud", "custom_fields_lifecycle", tools=CUSTOM_FIELDS_TOOLS)
def custom_fields_lifecycle(sc: Scenario) -> None:
    created = sc.call("create custom field", "create_custom_field", {
        "name": sc.fixture("crud-field"), "label": sc.fixture("crud-field-label"),
        "model_type": "Invoice", "order": 1, "type": "INPUT",
        "is_required": False, "placeholder": "value",
    })
    fid = record_of(created).get("id")
    sc.own("custom_fields", fid)
    sc.cleanup("delete_custom_field_by_id", {"id": fid})
    default = sc.call("get custom field default", "get_custom_field_by_id",
                      {"id": fid, "include_all_fields": False})
    full = sc.call("get custom field full", "get_custom_field_by_id",
                   {"id": fid, "include_all_fields": True})
    sc.require("custom field default common-only subset",
               set(record_of(default)) <= {"id", "name", "label", "model_type", "type"})
    sc.require("custom field full expands",
               set(record_of(full)) > set(record_of(default)))
    listed = sc.call("list custom fields", "list_all_custom_fields", {})
    sc.require("created custom field appears in list",
               str(fid) in _ids_from_list(listed))
    sc.call("update custom field", "update_custom_field",
            {"id": fid, "label": sc.fixture("crud-field-label-updated")})
    after = sc.call("get custom field after update", "get_custom_field_by_id",
                    {"id": fid, "include_all_fields": True})
    sc.require("custom field update reflected",
               record_of(after).get("label") == sc.fixture("crud-field-label-updated"))
    sc.call("delete custom field", "delete_custom_field_by_id", {"id": fid})
    sc.expect_error("deleted custom field get errors",
                    "get_custom_field_by_id", {"id": fid})


@scenario("crud", "roles_lifecycle", tools=ROLES_TOOLS)
def roles_lifecycle(sc: Scenario) -> None:
    created = sc.call("create role", "create_role", {
        "name": sc.fixture("crud-role"),
        "abilities": [{"ability": "*"}],
    })
    rid = record_of(created).get("id")
    sc.own("roles", rid)
    sc.cleanup("delete_role_by_id", {"id": rid})
    default = sc.call("get role default", "get_role_by_id",
                      {"id": rid, "include_all_fields": False})
    full = sc.call("get role full", "get_role_by_id",
                   {"id": rid, "include_all_fields": True})
    sc.require("role default common-only subset",
               set(record_of(default)) <= {"id", "name", "title"})
    sc.require("role full expands", set(record_of(full)) > set(record_of(default)))
    listed = sc.call("list roles", "list_all_roles", {})
    sc.require("created role appears in list", str(rid) in _ids_from_list(listed))
    sc.call("update role", "update_role", {
        "id": rid, "name": sc.fixture("crud-role-updated"),
        "abilities": [{"ability": "*"}],
    })
    after = sc.call("get role after update", "get_role_by_id",
                    {"id": rid, "include_all_fields": True})
    sc.require("role update reflected",
               record_of(after).get("name") == sc.fixture("crud-role-updated"))
    sc.call("delete role", "delete_role_by_id", {"id": rid})
    sc.expect_error("deleted role get errors", "get_role_by_id", {"id": rid})


@scenario("crud", "invoices_lifecycle", tools=INVOICES_TOOLS)
def invoices_lifecycle(sc: Scenario) -> None:
    cid = make_customer(sc, "invoice-customer")
    tax_id = make_tax_type(sc, "invoice-tax")
    field_id = make_custom_field(sc, "invoice-field", model_type="Invoice")
    invoice_number = sc.fixture("crud-invoice")[:60]
    created = sc.call("create invoice", "create_invoice", {
        "customer_id": cid,
        "invoice_number": invoice_number,
        "invoice_date": now_datetime(),
        "due_date": today_date(),
        "template_name": "invoice1",
        "items": [{"name": sc.fixture("invoice-line"), "quantity": 2,
                   "price": 25.0, "description": "audit line"}],
        "taxes": [{"tax_type_id": tax_id, "name": "Audit VAT",
                   "percent": 10.0, "amount": 5.0}],
        "custom_fields": [{"custom_field_id": field_id, "value": "audit-value"}],
        "notes": "audit invoice notes",
        "discount": 0, "discount_val": 0, "exchange_rate": "1",
    })
    iid = record_of(created).get("id")
    sc.own("invoices", iid)
    sc.cleanup("delete_invoices_by_id", {"id": iid})
    default = sc.call("get invoice default", "get_invoice_by_id",
                      {"id": iid, "include_all_fields": False})
    full = sc.call("get invoice full", "get_invoice_by_id",
                   {"id": iid, "include_all_fields": True})
    sc.require("invoice fresh read persists",
               record_of(default).get("id") == iid
               and record_of(default).get("invoice_number") == invoice_number)
    sc.require("invoice default projection common-only subset",
               set(record_of(default)) <= {
                   "id", "invoice_number", "customer_id", "status",
                   "paid_status", "total"},
               f"default={sorted(record_of(default))}")
    sc.require("invoice full expands and contains items",
               bool(set(record_of(full)) - set(record_of(default)))
               and bool(record_of(full).get("items")),
               f"full keys={sorted(record_of(full))}")
    listed = sc.call("list invoices", "list_all_invoices", {"page_size": 0})
    sc.require("created invoice appears in list", str(iid) in _ids_from_list(listed))

    sc.call("update invoice", "update_invoice", {
        "id": iid,
        "customer_id": cid,
        "invoice_number": invoice_number,
        "invoice_date": now_datetime(),
        "due_date": today_date(),
        "template_name": "invoice1",
        "items": [{"name": sc.fixture("invoice-line-updated"), "quantity": 3,
                   "price": 30.0, "description": "updated line"}],
        "taxes": [{"tax_type_id": tax_id, "name": "Audit VAT",
                   "percent": 10.0, "amount": 9.0}],
        "custom_fields": [{"custom_field_id": field_id, "value": "updated-value"}],
        "notes": "updated invoice notes",
        "discount": 0, "discount_val": 0, "exchange_rate": "1",
    })
    after = sc.call("get invoice after update", "get_invoice_by_id",
                    {"id": iid, "include_all_fields": True})
    sc.require("invoice update reflected",
               record_of(after).get("notes") == "updated invoice notes"
               and bool(record_of(after).get("items")))

    cloned = sc.call("clone invoice", "clone_invoice", {"id": iid})
    clone_id = record_of(cloned).get("id")
    sc.require("cloned invoice has new id", clone_id != iid and clone_id is not None)
    sc.own("invoices", clone_id)
    sc.cleanup("delete_invoices_by_id", {"id": clone_id})

    sc.call("change invoice status sent", "change_invoice_status",
            {"id": iid, "status": "SENT"})
    status_after = sc.call("get invoice after status change", "get_invoice_by_id",
                           {"id": iid, "include_all_fields": True})
    sc.require("invoice status updated to SENT",
               str(record_of(status_after).get("status")).upper() == "SENT")

    templates_default = sc.call("list invoice templates default",
                                "list_invoice_templates",
                                {"include_all_fields": False})
    templates_full = sc.call("list invoice templates full",
                             "list_invoice_templates",
                             {"include_all_fields": True})
    def _templates(call):
        data = call.data if isinstance(call.data, dict) else {}
        items = data.get("invoiceTemplates")
        if isinstance(items, str):
            from ..mcp_client import decode_value
            items = decode_value(items)
        return items or []
    tdef = _templates(templates_default)
    tfull = _templates(templates_full)
    sc.require("invoice templates include invoice1",
               any(str(x.get("name")) == "invoice1" for x in tdef if isinstance(x, dict))
               and any(str(x.get("name")) == "invoice1" for x in tfull if isinstance(x, dict)))

    sc.call("send invoice", "send_invoice", {
        "id": iid, "to": email_fixture(sc, "invoice-to"),
        "from_": email_fixture(sc, "invoice-from"),
        "subject": sc.fixture("invoice-send"), "body": "audit send",
    })
    preview = sc.call("get_invoice_send_preview", "get_invoice_send_preview", {
        "id": iid, "to": email_fixture(sc, "invoice-preview-to"),
        "from_": email_fixture(sc, "invoice-preview-from"),
        "subject": sc.fixture("invoice-preview"), "body": "audit preview",
    })
    sc.require("invoice preview returns html",
               isinstance(preview.data, dict)
               and bool(preview.data.get("html")))

    sc.call("delete invoice", "delete_invoices_by_id", {"id": iid})
    sc.call("delete cloned invoice", "delete_invoices_by_id", {"id": clone_id})
    sc.expect_error("deleted invoice get errors", "get_invoice_by_id", {"id": iid})
    remaining = sc.call("list invoices after delete", "list_all_invoices",
                        {"page_size": 0})
    sc.require("deleted invoice excluded from list", str(iid) not in _ids_from_list(remaining))


@scenario("crud", "estimates_lifecycle", tools=ESTIMATES_TOOLS)
def estimates_lifecycle(sc: Scenario) -> None:
    cid = make_customer(sc, "estimate-customer")
    tax_id = make_tax_type(sc, "estimate-tax")
    field_id = make_custom_field(sc, "estimate-field", model_type="Estimate")
    estimate_number = sc.fixture("crud-estimate")[:60]
    created = sc.call("create estimate", "create_estimate", {
        "customer_id": cid,
        "estimate_number": estimate_number,
        "estimate_date": today_date(),
        "expiry_date": today_date(),
        "template_name": "estimate1",
        "items": [{"name": sc.fixture("estimate-line"), "quantity": 2,
                   "price": 25.0, "description": "audit line"}],
        "taxes": [{"tax_type_id": tax_id, "name": "Audit VAT",
                   "percent": 10.0, "amount": 5.0}],
        "custom_fields": [{"custom_field_id": field_id, "value": "audit-value"}],
        "notes": "audit estimate notes", "discount": 0, "discount_val": 0,
        "exchange_rate": "1",
    })
    eid = record_of(created).get("id")
    sc.own("estimates", eid)
    sc.cleanup("delete_estimates_by_id", {"id": eid})
    default = sc.call("get estimate default", "get_estimate_by_id",
                      {"id": eid, "include_all_fields": False})
    full = sc.call("get estimate full", "get_estimate_by_id",
                   {"id": eid, "include_all_fields": True})
    sc.require("estimate fresh read persists",
               record_of(default).get("id") == eid
               and record_of(default).get("estimate_number") == estimate_number)
    sc.require("estimate default common-only subset",
               set(record_of(default)) <= {
                   "id", "estimate_number", "customer_id", "status", "total"})
    sc.require("estimate full expands",
               bool(set(record_of(full)) - set(record_of(default))))
    listed = sc.call("list estimates", "list_all_estimates", {"page_size": 0})
    sc.require("created estimate appears in list", str(eid) in _ids_from_list(listed))

    sc.call("update estimate", "update_estimate", {
        "id": eid, "customer_id": cid, "estimate_number": estimate_number,
        "estimate_date": today_date(), "expiry_date": today_date(),
        "template_name": "estimate1",
        "items": [{"name": sc.fixture("estimate-line-updated"), "quantity": 3,
                   "price": 30.0, "description": "updated line"}],
        "taxes": [{"tax_type_id": tax_id, "name": "Audit VAT",
                   "percent": 10.0, "amount": 9.0}],
        "custom_fields": [{"custom_field_id": field_id, "value": "updated-value"}],
        "notes": "updated estimate notes", "discount": 0, "discount_val": 0,
        "exchange_rate": "1",
    })
    after = sc.call("get estimate after update", "get_estimate_by_id",
                    {"id": eid, "include_all_fields": True})
    sc.require("estimate update reflected",
               record_of(after).get("notes") == "updated estimate notes"
               and bool(record_of(after).get("items")))

    cloned = sc.call("clone estimate", "clone_estimate", {"id": eid})
    clone_id = record_of(cloned).get("id")
    sc.require("cloned estimate has new id", clone_id != eid and clone_id is not None)
    sc.own("estimates", clone_id)
    sc.cleanup("delete_estimates_by_id", {"id": clone_id})

    sc.call("change estimate status accepted", "change_estimate_status",
            {"id": eid, "status": "ACCEPTED"})
    status_after = sc.call("get estimate after status change", "get_estimate_by_id",
                           {"id": eid, "include_all_fields": True})
    sc.require("estimate status updated",
               str(record_of(status_after).get("status")).upper() == "ACCEPTED")

    converted = sc.call("convert estimate to invoice", "convert_estimate_to_invoice",
                        {"id": eid})
    converted_id = record_of(converted).get("id")
    sc.require("converted invoice id present", converted_id is not None)
    sc.own("invoices", converted_id)
    sc.cleanup("delete_invoices_by_id", {"id": converted_id})

    templates_default = sc.call("list estimate templates default",
                                "list_estimate_templates",
                                {"include_all_fields": False})
    templates_full = sc.call("list estimate templates full",
                             "list_estimate_templates",
                             {"include_all_fields": True})
    def _templates(call):
        data = call.data if isinstance(call.data, dict) else {}
        items = data.get("estimateTemplates")
        if isinstance(items, str):
            from ..mcp_client import decode_value
            items = decode_value(items)
        return items or []
    tdef = _templates(templates_default)
    tfull = _templates(templates_full)
    sc.require("estimate templates include estimate1",
               any(str(x.get("name")) == "estimate1" for x in tdef if isinstance(x, dict))
               and any(str(x.get("name")) == "estimate1" for x in tfull if isinstance(x, dict)))

    sc.call("send estimate", "send_estimate", {
        "id": eid, "to": email_fixture(sc, "estimate-to"),
        "from_": email_fixture(sc, "estimate-from"),
        "subject": sc.fixture("estimate-send"), "body": "audit send",
    })
    preview = sc.call("get_estimate_send_preview", "get_estimate_send_preview", {
        "id": eid, "to": email_fixture(sc, "estimate-preview-to"),
        "from_": email_fixture(sc, "estimate-preview-from"),
        "subject": sc.fixture("estimate-preview"), "body": "audit preview",
    })
    sc.require("estimate preview returns html",
               isinstance(preview.data, dict) and bool(preview.data.get("html")))

    sc.call("delete estimate", "delete_estimates_by_id", {"id": eid})
    sc.call("delete cloned estimate", "delete_estimates_by_id", {"id": clone_id})
    sc.call("delete converted invoice", "delete_invoices_by_id", {"id": converted_id})
    sc.expect_error("deleted estimate get errors", "get_estimate_by_id", {"id": eid})


@scenario("crud", "expenses_lifecycle", tools=EXPENSES_TOOLS)
def expenses_lifecycle(sc: Scenario) -> None:
    category_id = make_category(sc, "expense-category")
    created = sc.call("create expense", "create_expense", {
        "expense_date": today_date(),
        "expense_category_id": category_id,
        "amount": 100.0,
        "currency_id": bootstrap_currency(sc),
        "expense_number": sc.fixture("crud-expense")[:60],
        "exchange_rate": "1",
    })
    eid = record_of(created).get("id")
    sc.own("expenses", eid)
    sc.cleanup("delete_expenses_by_id", {"id": eid})
    default = sc.call("get expense default", "get_expense_by_id",
                      {"id": eid, "include_all_fields": False})
    full = sc.call("get expense full", "get_expense_by_id",
                   {"id": eid, "include_all_fields": True})
    sc.require("expense default common-only subset",
               set(record_of(default)) <= {
                   "id", "expense_date", "amount", "expense_category_id",
                   "customer_id"})
    sc.require("expense full expands", set(record_of(full)) > set(record_of(default)))
    listed = sc.call("list expenses", "list_all_expenses", {"page_size": 0})
    sc.require("created expense appears in list", str(eid) in _ids_from_list(listed))
    sc.call("update expense", "update_expense",
            {"id": eid, "expense_date": today_date(),
             "expense_category_id": category_id, "amount": 120.0,
             "currency_id": bootstrap_currency(sc), "exchange_rate": "1"})
    after = sc.call("get expense after update", "get_expense_by_id",
                    {"id": eid, "include_all_fields": True})
    sc.require("expense update reflected",
               float(record_of(after).get("amount") or 0) == 120.0)
    duplicated = sc.call("duplicate expense", "duplicate_expense",
                         {"id": eid, "expense_date": today_date()})
    dup_id = record_of(duplicated).get("id")
    sc.require("duplicate expense has new id", dup_id != eid and dup_id is not None)
    sc.own("expenses", dup_id)
    sc.cleanup("delete_expenses_by_id", {"id": dup_id})
    sc.call("delete expense", "delete_expenses_by_id", {"id": eid})
    sc.call("delete duplicate expense", "delete_expenses_by_id", {"id": dup_id})
    sc.expect_error("deleted expense get errors", "get_expense_by_id", {"id": eid})


@scenario("crud", "payments_lifecycle", tools=PAYMENTS_TOOLS)
def payments_lifecycle(sc: Scenario) -> None:
    cid = make_customer(sc, "payment-customer")
    pm_id = make_payment_method(sc, "payment-method")
    created = sc.call("create payment", "create_payment", {
        "payment_date": today_date(),
        "customer_id": cid,
        "amount": 50.0,
        "payment_number": sc.fixture("crud-payment")[:60],
        "payment_method_id": str(pm_id),
        "exchange_rate": "1",
    })
    pid = record_of(created).get("id")
    sc.own("payments", pid)
    sc.cleanup("delete_payments_by_id", {"id": pid})
    default = sc.call("get payment default", "get_payment_by_id",
                      {"id": pid, "include_all_fields": False})
    full = sc.call("get payment full", "get_payment_by_id",
                   {"id": pid, "include_all_fields": True})
    sc.require("payment default common-only subset",
               set(record_of(default)) <= {
                   "id", "payment_number", "customer_id", "invoice_id",
                   "amount", "payment_date"})
    sc.require("payment full expands", set(record_of(full)) > set(record_of(default)))
    listed = sc.call("list payments", "list_all_payments", {"page_size": 0})
    sc.require("created payment appears in list", str(pid) in _ids_from_list(listed))
    sc.call("update payment", "update_payment", {
        "id": pid, "payment_date": today_date(), "customer_id": cid,
        "amount": 75.0, "payment_number": sc.fixture("crud-payment")[:60],
        "payment_method_id": str(pm_id), "exchange_rate": "1",
    })
    after = sc.call("get payment after update", "get_payment_by_id",
                    {"id": pid, "include_all_fields": True})
    sc.require("payment update reflected",
               float(record_of(after).get("amount") or 0) == 75.0)
    sc.call("send payment", "send_payment", {
        "id": pid, "to": email_fixture(sc, "payment-to"),
        "from_": email_fixture(sc, "payment-from"),
        "subject": sc.fixture("payment-send"), "body": "audit send",
    })
    preview = sc.call("get_payment_send_preview", "get_payment_send_preview", {
        "id": pid, "to": email_fixture(sc, "payment-preview-to"),
        "from_": email_fixture(sc, "payment-preview-from"),
        "subject": sc.fixture("payment-preview"), "body": "audit preview",
    })
    sc.require("payment preview returns html",
               isinstance(preview.data, dict) and bool(preview.data.get("html")))
    sc.call("delete payment", "delete_payments_by_id", {"id": pid})
    sc.expect_error("deleted payment get errors", "get_payment_by_id", {"id": pid})


@scenario("crud", "recurring_invoices_lifecycle", tools=RECURRING_TOOLS)
def recurring_invoices_lifecycle(sc: Scenario) -> None:
    cid = make_customer(sc, "recurring-customer")
    tax_id = make_tax_type(sc, "recurring-tax")
    created = sc.call("create recurring invoice", "create_recurring_invoice", {
        "customer_id": cid,
        "starts_at": now_datetime(),
        "frequency": "0 0 1 * *",
        "status": "ACTIVE",
        "limit_by": "COUNT",
        "limit_count": "2",
        "send_automatically": False,
        "items": [{"name": sc.fixture("recurring-line"), "quantity": 1,
                   "price": 10.0, "description": "audit line"}],
        "taxes": [{"tax_type_id": tax_id, "name": "Audit VAT",
                   "percent": 10.0, "amount": 1.0}],
        "exchange_rate": "1",
    })
    rid = record_of(created).get("id")
    sc.own("recurring_invoices", rid)
    sc.cleanup("delete_recurring_invoices_by_id", {"id": rid})
    default = sc.call("get recurring default", "get_recurring_invoice_by_id",
                      {"id": rid, "include_all_fields": False})
    full = sc.call("get recurring full", "get_recurring_invoice_by_id",
                   {"id": rid, "include_all_fields": True})
    sc.require("recurring default common-only subset",
               set(record_of(default)) <= {
                   "id", "customer_id", "frequency", "status", "total"})
    sc.require("recurring full expands",
               set(record_of(full)) > set(record_of(default)))
    listed = sc.call("list recurring invoices", "list_all_recurring_invoices",
                     {"page_size": 0})
    sc.require("created recurring invoice appears in list",
               str(rid) in _ids_from_list(listed))
    sc.call("update recurring invoice", "update_recurring_invoice", {
        "id": rid, "customer_id": cid, "starts_at": now_datetime(),
        "frequency": "0 0 1 * *", "status": "ON_HOLD", "limit_by": "COUNT",
        "limit_count": "3", "send_automatically": False,
        "items": [{"name": sc.fixture("recurring-line-updated"),
                   "quantity": 2, "price": 20.0, "description": "updated"}],
        "taxes": [{"tax_type_id": tax_id, "name": "Audit VAT",
                   "percent": 10.0, "amount": 4.0}],
        "discount": 0, "discount_val": 0, "exchange_rate": "1",
    })
    after = sc.call("get recurring after update", "get_recurring_invoice_by_id",
                    {"id": rid, "include_all_fields": True})
    sc.require("recurring update reflected",
               str(record_of(after).get("status")).upper() == "ON_HOLD")
    sc.call("delete recurring invoice", "delete_recurring_invoices_by_id",
            {"id": rid})
    sc.call("delete recurring invoice repeat probe",
            "delete_recurring_invoices_by_id", {"id": rid})
    sc.expect_error("deleted recurring get errors",
                    "get_recurring_invoice_by_id", {"id": rid})


PARTIAL_UPDATE_TOOLS = [
    "create_customer", "update_customer", "update_expense", "get_expense_by_id",
    "delete_expenses_by_id", "update_payment", "get_payment_by_id",
    "delete_payments_by_id", "create_expense", "create_payment",
    "create_invoice", "update_invoice", "get_invoice_by_id",
    "delete_invoices_by_id", "create_estimate", "update_estimate",
    "get_estimate_by_id", "delete_estimates_by_id",
    "create_recurring_invoice", "update_recurring_invoice",
    "get_recurring_invoice_by_id", "delete_recurring_invoices_by_id",
    "create_expense_category", "delete_expense_category_by_id",
    "create_tax_type", "delete_tax_type_by_id", "create_payment_method",
    "delete_payment_method_by_id",
]


@scenario("crud", "partial_update_preservation", tools=PARTIAL_UPDATE_TOOLS)
def partial_update_preservation(sc: Scenario) -> None:
    adapter = sc.run.adapter
    foreign_currency = getattr(adapter, "foreign_currency_id", None)
    if foreign_currency is None:
        sc._record("foreign currency available for partial updates", "",
                   "FAIL", "no non-default currency available on stack")
        return
    foreign_currency = int(foreign_currency)
    precision = int(
        getattr(adapter, "foreign_currency_precision", None)
        or (getattr(adapter, "currencies", {}) or {}).get(foreign_currency, {}).get("precision", 2)
        or 2
    )
    primary_currency = int(adapter.company_currency_id or bootstrap_currency(sc))
    primary_precision = int(
        getattr(adapter, "company_currency_precision", None)
        or (getattr(adapter, "currencies", {}) or {}).get(primary_currency, {}).get("precision", 2)
        or 2
    )
    primary_id = str(adapter.own_company_id or current_company_id(sc))

    def _raw(path: str) -> dict[str, Any]:
        data = adapter._request(
            "GET", path, headers={"company": primary_id}
        )
        return data.get("data", data) if isinstance(data, dict) else {}

    def _dec(value: float) -> float:
        return round(value, precision)

    def _minor(value: float) -> int:
        return int(round(value * (10 ** precision)))

    foreign_customer = make_customer(
        sc, "partial-foreign-customer", currency_id=str(foreign_currency)
    )
    # Customer currency change is honored by the backend and needs no
    # amount/exchange_rate; other customer fields must be preserved.
    currency_customer_src = sc.call("create customer for currency change",
                                    "create_customer", {
        "name": sc.fixture("partial-currency-customer"),
        "email": email_fixture(sc, "partial-currency-customer"),
        "currency_id": str(primary_currency),
        "phone": "555-0100",
        "company_name": "Currency Co",
        "contact_name": "Currency Contact",
        "website": "https://currency.example.test",
        "prefix": "CUR",
        "tax_id": "TAX-CUR",
        "enable_portal": True,
    })
    currency_customer = record_of(currency_customer_src).get("id")
    sc.own("customers", currency_customer)
    sc.cleanup("delete_customers_by_id", {"id": currency_customer})
    sc.call("update customer currency change", "update_customer", {
        "id": currency_customer, "currency_id": str(foreign_currency),
    })
    cust_after = sc.call("get customer after currency change",
                         "get_customer_by_id",
                         {"id": currency_customer, "include_all_fields": True})
    cust_raw = _raw(f"/api/v1/customers/{currency_customer}")
    sc.require("customer currency change honored and other fields preserved",
               int(cust_raw.get("currency_id")) == foreign_currency
               and int(cust_after.data.get("currency_id")) == foreign_currency
               and cust_after.data.get("phone") == "555-0100"
               and cust_after.data.get("company_name") == "Currency Co"
               and cust_after.data.get("contact_name") == "Currency Contact"
               and cust_after.data.get("website") == "https://currency.example.test"
               and cust_after.data.get("prefix") == "CUR"
               and cust_after.data.get("tax_id") == "TAX-CUR"
               and bool(cust_after.data.get("enable_portal")),
               f"display={cust_after.data!r} raw={cust_raw!r}")
    category_id = make_category(sc, "partial-category")
    tax_id = make_tax_type(sc, "partial-tax")
    pm_id = make_payment_method(sc, "partial-pm")

    # Expense: notes-only and amount-only preserve every omitted editable field
    # and exact raw minor units; currency change requires amount + rate.
    expense_number = sc.fixture("partial-expense")[:60]
    expense_amount = _dec(12.3456789)
    expense_src = sc.call("create foreign-currency expense", "create_expense", {
        "expense_date": today_date(),
        "expense_category_id": category_id,
        "amount": expense_amount,
        "currency_id": foreign_currency,
        "exchange_rate": "1.5",
        "expense_number": expense_number,
        "payment_method_id": str(pm_id),
        "customer_id": str(foreign_customer),
        "notes": "partial-expense-notes",
    })
    expense_id = record_of(expense_src).get("id")
    sc.own("expenses", expense_id)
    sc.cleanup("delete_expenses_by_id", {"id": expense_id})
    sc.call("expense notes-only partial update", "update_expense", {
        "id": expense_id, "notes": "partial-expense-notes-updated",
    })
    after = sc.call("get expense after notes-only update", "get_expense_by_id",
                    {"id": expense_id, "include_all_fields": True})
    raw_after = _raw(f"/api/v1/expenses/{expense_id}")
    sc.require("expense notes-only preserves currency/rate/amount/optional fields",
               after.data.get("notes") == "partial-expense-notes-updated"
               and int(after.data.get("currency_id")) == foreign_currency
               and abs(float(after.data.get("exchange_rate")) - 1.5) < 1e-9
               and abs(float(after.data.get("amount")) - expense_amount) < 1e-9
               and after.data.get("expense_number") == expense_number
               and str(after.data.get("payment_method_id")) == str(pm_id)
               and str(after.data.get("customer_id")) == str(foreign_customer)
               and int(raw_after.get("amount")) == _minor(expense_amount)
               and int(raw_after.get("currency_id")) == foreign_currency
               and abs(float(raw_after.get("exchange_rate")) - 1.5) < 1e-9
               and raw_after.get("expense_number") == expense_number
               and str(raw_after.get("customer_id")) == str(foreign_customer)
               and str(raw_after.get("payment_method_id")) == str(pm_id),
               f"display={after.data!r} raw={raw_after!r}")
    expense_amount2 = _dec(7.7777777)
    sc.call("expense amount-only partial update", "update_expense", {
        "id": expense_id, "amount": expense_amount2,
    })
    after2 = sc.call("get expense after amount-only update", "get_expense_by_id",
                     {"id": expense_id, "include_all_fields": True})
    raw_after2 = _raw(f"/api/v1/expenses/{expense_id}")
    sc.require("expense amount-only preserves notes/optional and exact raw minor units",
               after2.data.get("notes") == "partial-expense-notes-updated"
               and abs(float(after2.data.get("amount")) - expense_amount2) < 1e-9
               and after2.data.get("expense_number") == expense_number
               and str(after2.data.get("payment_method_id")) == str(pm_id)
               and str(after2.data.get("customer_id")) == str(foreign_customer)
               and int(raw_after2.get("amount")) == _minor(expense_amount2),
               f"display={after2.data!r} raw={raw_after2!r}")
    sc.expect_error("expense currency change without amount/rate refused",
                    "update_expense",
                    {"id": expense_id, "currency_id": int(primary_currency)},
                    contains=("requires explicit amount and exchange_rate",))
    raw_guard = _raw(f"/api/v1/expenses/{expense_id}")
    sc.require("expense currency-change guard sent zero PUT calls",
               int(raw_guard.get("currency_id")) == foreign_currency
               and int(raw_guard.get("amount")) == _minor(expense_amount2)
               and raw_guard.get("notes") == "partial-expense-notes-updated",
               f"raw={raw_guard!r}")
    expense_new_amount = round(100.1234, primary_precision)
    sc.call("expense currency change to primary succeeds", "update_expense", {
        "id": expense_id,
        "currency_id": int(primary_currency),
        "amount": expense_new_amount,
        "exchange_rate": "2",
    })
    exp_changed = sc.call("get expense after currency change",
                          "get_expense_by_id",
                          {"id": expense_id, "include_all_fields": True})
    raw_changed = _raw(f"/api/v1/expenses/{expense_id}")
    sc.require("expense currency change honored and converts with new precision",
               int(raw_changed.get("currency_id")) == int(primary_currency)
               and int(raw_changed.get("amount")) == int(round(expense_new_amount * 10 ** primary_precision))
               and abs(float(exp_changed.data.get("amount")) - expense_new_amount) < 1e-6
               and raw_changed.get("notes") == "partial-expense-notes-updated"
               and raw_changed.get("expense_number") == expense_number
               and str(raw_changed.get("customer_id")) == str(foreign_customer)
               and str(raw_changed.get("payment_method_id")) == str(pm_id),
               f"display={exp_changed.data!r} raw={raw_changed!r}")

    # Payment: foreign-currency customer; notes-only/amount-only preserve fields
    # and currency-change guard requires amount + rate.
    payment_number = sc.fixture("partial-payment")[:60]
    payment_amount = _dec(5.1234567)
    payment_src = sc.call("create foreign-currency payment", "create_payment", {
        "payment_date": today_date(),
        "customer_id": foreign_customer,
        "amount": payment_amount,
        "payment_number": payment_number,
        "currency_id": str(foreign_currency),
        "exchange_rate": "1.5",
        "payment_method_id": str(pm_id),
        "notes": "partial-payment-notes",
    })
    payment_id = record_of(payment_src).get("id")
    sc.own("payments", payment_id)
    sc.cleanup("delete_payments_by_id", {"id": payment_id})
    sc.call("payment notes-only partial update", "update_payment", {
        "id": payment_id, "notes": "partial-payment-notes-updated",
    })
    pay_after = sc.call("get payment after notes-only update", "get_payment_by_id",
                        {"id": payment_id, "include_all_fields": True})
    pay_raw = _raw(f"/api/v1/payments/{payment_id}")
    sc.require("payment notes-only preserves currency/rate/amount/optional fields",
               pay_after.data.get("notes") == "partial-payment-notes-updated"
               and int(pay_after.data.get("currency_id")) == foreign_currency
               and abs(float(pay_after.data.get("exchange_rate")) - 1.5) < 1e-9
               and abs(float(pay_after.data.get("amount")) - payment_amount) < 1e-9
               and str(pay_after.data.get("payment_method_id")) == str(pm_id)
               and str(pay_after.data.get("customer_id")) == str(foreign_customer)
               and int(pay_raw.get("amount")) == _minor(payment_amount)
               and int(pay_raw.get("currency_id")) == foreign_currency
               and abs(float(pay_raw.get("exchange_rate")) - 1.5) < 1e-9
               and pay_raw.get("payment_number") == payment_number
               and str(pay_raw.get("payment_method_id")) == str(pm_id),
               f"display={pay_after.data!r} raw={pay_raw!r}")
    payment_amount2 = _dec(8.7654321)
    sc.call("payment amount-only partial update", "update_payment", {
        "id": payment_id, "amount": payment_amount2,
    })
    pay_after2 = sc.call("get payment after amount-only update", "get_payment_by_id",
                         {"id": payment_id, "include_all_fields": True})
    pay_raw2 = _raw(f"/api/v1/payments/{payment_id}")
    sc.require("payment amount-only preserves notes/optional and raw minor units",
               pay_after2.data.get("notes") == "partial-payment-notes-updated"
               and abs(float(pay_after2.data.get("amount")) - payment_amount2) < 1e-9
               and str(pay_after2.data.get("payment_method_id")) == str(pm_id)
               and int(pay_raw2.get("amount")) == _minor(payment_amount2),
               f"display={pay_after2.data!r} raw={pay_raw2!r}")
    payment_amount3 = _dec(6.5432109)
    sc.call("payment equal-currency edit allowed", "update_payment", {
        "id": payment_id, "currency_id": str(foreign_currency),
        "amount": payment_amount3, "notes": "partial-payment-notes-equal",
    })
    pay_eq = _raw(f"/api/v1/payments/{payment_id}")
    sc.require("payment explicit same-currency edit preserves precision",
               int(pay_eq.get("currency_id")) == foreign_currency
               and int(pay_eq.get("amount")) == _minor(payment_amount3)
               and abs(float(pay_eq.get("exchange_rate")) - 1.5) < 1e-9
               and pay_eq.get("notes") == "partial-payment-notes-equal",
               f"raw={pay_eq!r}")
    sc.expect_error("payment explicit currency change refused (derived currency)",
                    "update_payment",
                    {"id": payment_id, "currency_id": str(primary_currency),
                     "amount": 50.0, "exchange_rate": "2"},
                    contains=("derived from the customer's currency",
                              "customer's currency"))
    sc.expect_error("payment currency change without amount/rate refused (derived currency)",
                    "update_payment",
                    {"id": payment_id, "currency_id": str(primary_currency)},
                    contains=("derived from the customer's currency",
                              "customer's currency"))
    pay_guard = _raw(f"/api/v1/payments/{payment_id}")
    sc.require("payment currency-change rejection sent zero PUT calls and kept record unchanged",
               int(pay_guard.get("currency_id")) == foreign_currency
               and int(pay_guard.get("amount")) == _minor(payment_amount3)
               and abs(float(pay_guard.get("exchange_rate")) - 1.5) < 1e-9
               and pay_guard.get("notes") == "partial-payment-notes-equal",
               f"raw={pay_guard!r}")

    # Helper to verify preserved document fields after notes-only updates for
    # invoice/estimate/recurring.
    def _assert_doc_preserved(kind: str, doc_id: Any, raw_path: str,
                              currency_key: str = "currency_id") -> None:
        full = sc.call(f"get {kind} after notes-only update",
                       f"get_{kind}_by_id",
                       {"id": doc_id, "include_all_fields": True})
        raw = _raw(raw_path)
        currency_ok = (
            int(raw.get(currency_key) or (raw.get("currency") or {}).get("id") or 0)
            == foreign_currency
        )
        sc.require(
            f"{kind} notes-only preserves currency/rate/items/taxes",
            full.data.get("notes") == f"partial-{kind}-notes-updated"
            and currency_ok
            and abs(float(raw.get("exchange_rate")) - 1.5) < 1e-9
            and bool(raw.get("items"))
            and int(raw["items"][0].get("price")) == _minor(item_price)
            and (
                not raw.get("taxes")
                or int(raw["taxes"][0].get("amount")) == _minor(tax_amount)
            ),
            f"display={full.data!r} raw={raw!r}",
        )

    tax_amount = _dec(1.2345678)
    # Invoice foreign currency.
    item_price = _dec(10.1234567)
    invoice_number = sc.fixture("partial-invoice")[:60]
    inv_src = sc.call("create foreign-currency invoice", "create_invoice", {
        "customer_id": foreign_customer,
        "invoice_number": invoice_number,
        "invoice_date": now_datetime(),
        "due_date": today_date(),
        "template_name": "invoice1",
        "items": [{"name": sc.fixture("partial-inv-line"), "quantity": 2,
                   "price": item_price, "description": "partial line"}],
        "taxes": [{"tax_type_id": tax_id, "name": "Partial VAT",
                   "percent": 10.0, "amount": tax_amount}],
        "exchange_rate": "1.5",
        "currency_id": str(foreign_currency),
        "notes": "partial-invoice-notes",
        "discount": 0, "discount_val": 0,
    })
    invoice_id = record_of(inv_src).get("id")
    sc.own("invoices", invoice_id)
    sc.cleanup("delete_invoices_by_id", {"id": invoice_id})
    sc.call("invoice notes-only partial update", "update_invoice", {
        "id": invoice_id, "notes": "partial-invoice-notes-updated",
    })
    _assert_doc_preserved("invoice", invoice_id, f"/api/v1/invoices/{invoice_id}")
    inv_before = _raw(f"/api/v1/invoices/{invoice_id}")
    sc.expect_error("invoice explicit currency change refused (derived currency)",
                    "update_invoice",
                    {"id": invoice_id, "currency_id": str(primary_currency),
                     "total": 50.0, "exchange_rate": "2"},
                    contains=("derived from the customer's currency",
                              "customer's currency"))
    sc.expect_error("invoice currency change without total/rate refused (derived currency)",
                    "update_invoice",
                    {"id": invoice_id, "currency_id": str(primary_currency)},
                    contains=("derived from the customer's currency",
                              "customer's currency"))
    inv_guard = _raw(f"/api/v1/invoices/{invoice_id}")
    sc.require("invoice currency-change rejection sent zero PUT calls and kept record unchanged",
               int(inv_guard.get("currency_id")) == foreign_currency
               and abs(float(inv_guard.get("exchange_rate")) - 1.5) < 1e-9
               and inv_guard.get("notes") == "partial-invoice-notes-updated"
               and inv_guard.get("total") == inv_before.get("total")
               and inv_guard.get("exchange_rate") == inv_before.get("exchange_rate"),
               f"before={inv_before!r} raw={inv_guard!r}")

    # Estimate foreign currency.
    item_price = _dec(3.1256789)
    estimate_number = sc.fixture("partial-estimate")[:60]
    est_src = sc.call("create foreign-currency estimate", "create_estimate", {
        "customer_id": foreign_customer,
        "estimate_number": estimate_number,
        "estimate_date": today_date(),
        "expiry_date": today_date(),
        "template_name": "estimate1",
        "items": [{"name": sc.fixture("partial-est-line"), "quantity": 2,
                   "price": item_price, "description": "partial line"}],
        "taxes": [{"tax_type_id": tax_id, "name": "Partial VAT",
                   "percent": 10.0, "amount": tax_amount}],
        "exchange_rate": "1.5",
        "currency_id": str(foreign_currency),
        "notes": "partial-estimate-notes",
        "discount": 0, "discount_val": 0,
    })
    estimate_id = record_of(est_src).get("id")
    sc.own("estimates", estimate_id)
    sc.cleanup("delete_estimates_by_id", {"id": estimate_id})
    sc.call("estimate notes-only partial update", "update_estimate", {
        "id": estimate_id, "notes": "partial-estimate-notes-updated",
    })
    _assert_doc_preserved("estimate", estimate_id, f"/api/v1/estimates/{estimate_id}")
    est_before = _raw(f"/api/v1/estimates/{estimate_id}")
    sc.expect_error("estimate explicit currency change refused (derived currency)",
                    "update_estimate",
                    {"id": estimate_id, "currency_id": str(primary_currency),
                     "total": 50.0, "exchange_rate": "2"},
                    contains=("derived from the customer's currency",
                              "customer's currency"))
    sc.expect_error("estimate currency change without total/rate refused (derived currency)",
                    "update_estimate",
                    {"id": estimate_id, "currency_id": str(primary_currency)},
                    contains=("derived from the customer's currency",
                              "customer's currency"))
    est_guard = _raw(f"/api/v1/estimates/{estimate_id}")
    sc.require("estimate currency-change rejection sent zero PUT calls and kept record unchanged",
               int(est_guard.get("currency_id")) == foreign_currency
               and abs(float(est_guard.get("exchange_rate")) - 1.5) < 1e-9
               and est_guard.get("notes") == "partial-estimate-notes-updated"
               and est_guard.get("total") == est_before.get("total")
               and est_guard.get("exchange_rate") == est_before.get("exchange_rate"),
               f"before={est_before!r} raw={est_guard!r}")

    # Recurring invoice foreign currency.
    item_price = _dec(4.5678912)
    ri_src = sc.call("create foreign-currency recurring", "create_recurring_invoice", {
        "customer_id": foreign_customer,
        "starts_at": now_datetime(),
        "frequency": "0 0 1 * *",
        "status": "ACTIVE",
        "limit_by": "COUNT",
        "limit_count": "2",
        "send_automatically": False,
        "items": [{"name": sc.fixture("partial-rec-line"), "quantity": 2,
                   "price": item_price, "description": "partial line"}],
        "taxes": [{"tax_type_id": tax_id, "name": "Partial VAT",
                   "percent": 10.0, "amount": tax_amount}],
        "exchange_rate": "1.5",
        "currency_id": str(foreign_currency),
        "notes": "partial-recurring_invoice-notes",
        "discount": 0, "discount_val": 0,
    })
    ri_id = record_of(ri_src).get("id")
    sc.own("recurring_invoices", ri_id)
    sc.cleanup("delete_recurring_invoices_by_id", {"id": ri_id})
    sc.call("recurring notes-only partial update", "update_recurring_invoice", {
        "id": ri_id, "notes": "partial-recurring_invoice-notes-updated",
    })
    _assert_doc_preserved(
        "recurring_invoice", ri_id, f"/api/v1/recurring-invoices/{ri_id}"
    )
    ri_before = _raw(f"/api/v1/recurring-invoices/{ri_id}")
    sc.expect_error("recurring explicit currency change refused (derived currency)",
                    "update_recurring_invoice",
                    {"id": ri_id, "currency_id": str(primary_currency),
                     "total": 50.0, "exchange_rate": "2"},
                    contains=("derived from the customer's currency",
                              "customer's currency"))
    sc.expect_error("recurring currency change without total/rate refused (derived currency)",
                    "update_recurring_invoice",
                    {"id": ri_id, "currency_id": str(primary_currency)},
                    contains=("derived from the customer's currency",
                              "customer's currency"))
    ri_guard = _raw(f"/api/v1/recurring-invoices/{ri_id}")
    sc.require("recurring currency-change rejection sent zero PUT calls and kept record unchanged",
               int((ri_guard.get("currency") or {}).get("id") or ri_guard.get("currency_id") or 0) == foreign_currency
               and abs(float(ri_guard.get("exchange_rate")) - 1.5) < 1e-9
               and ri_guard.get("notes") == "partial-recurring_invoice-notes-updated"
               and ri_guard.get("total") == ri_before.get("total")
               and ri_guard.get("exchange_rate") == ri_before.get("exchange_rate"),
               f"before={ri_before!r} raw={ri_guard!r}")

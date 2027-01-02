"""Error behavior contracts: missing IDs, repeat deletes, cleanup tolerance."""

from __future__ import annotations

from ..harness import Scenario, is_benign_cleanup_error, scenario
from ._helpers import (
    make_category,
    make_custom_field,
    make_customer,
    make_estimate,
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
)

GET_TOOLS = {
    "get_customer_by_id": "customers",
    "get_customer_roles_by_id": "customers",
    "get_item_by_id": "items",
    "get_unit_by_id": "units",
    "get_invoice_by_id": "invoices",
    "get_estimate_by_id": "estimates",
    "get_expense_by_id": "expenses",
    "get_expense_category_by_id": "expense_categories",
    "get_payment_by_id": "payments",
    "get_payment_method_by_id": "payment_methods",
    "get_custom_field_by_id": "custom_fields",
    "get_tax_type_by_id": "tax_types",
    "get_note_by_id": "notes",
    "get_recurring_invoice_by_id": "recurring_invoices",
    "get_role_by_id": "roles",
}
DELETE_TOOLS = [
    "delete_customers_by_id",
    "delete_items_by_id",
    "delete_unit_by_id",
    "delete_invoices_by_id",
    "delete_estimates_by_id",
    "delete_expenses_by_id",
    "delete_expense_category_by_id",
    "delete_payments_by_id",
    "delete_payment_method_by_id",
    "delete_custom_field_by_id",
    "delete_tax_type_by_id",
    "delete_note_by_id",
    "delete_recurring_invoices_by_id",
    "delete_role_by_id",
]
ERROR_TOOLS = list(GET_TOOLS) + DELETE_TOOLS + [
    "update_recurring_invoice", "update_note",
]
MISSING_ID = 999999999
NOT_FOUND_NEEDLES = (
    "404", "not found", "no query results", "does not exist",
    "could not be found", "resource",
)


@scenario("errors", "error_contracts", tools=ERROR_TOOLS)
def error_contracts(sc: Scenario) -> None:
    for tool in GET_TOOLS:
        sc.expect_error(f"{tool} missing id returns structured error", tool,
                        {"id": MISSING_ID}, contains=NOT_FOUND_NEEDLES)

    customer = make_customer(sc, "repeat-customer")
    item = make_item(sc, "repeat-item")
    unit = make_unit(sc, "repeat-unit")
    category = make_category(sc, "repeat-category")
    pm = make_payment_method(sc, "repeat-pm")
    tax = make_tax_type(sc, "repeat-tax")
    note = make_note(sc, "repeat-note")
    field = make_custom_field(sc, "repeat-field")
    role = make_role(sc, "repeat-role")
    invoice = make_invoice(sc, customer, "repeat-invoice")
    estimate = make_estimate(sc, customer, "repeat-estimate")
    payment = make_payment(sc, customer, "repeat-payment")
    expense = make_expense(sc, category, "repeat-expense")
    recurring = make_recurring_invoice(sc, customer, "repeat-recurring")

    repeat_targets = [
        ("delete_invoices_by_id", invoice, False),
        ("delete_estimates_by_id", estimate, False),
        ("delete_payments_by_id", payment, False),
        ("delete_expenses_by_id", expense, False),
        ("delete_recurring_invoices_by_id", recurring, True),
        ("delete_expense_category_by_id", category, False),
        ("delete_unit_by_id", unit, False),
        ("delete_items_by_id", item, False),
        ("delete_payment_method_by_id", pm, False),
        ("delete_tax_type_by_id", tax, False),
        ("delete_note_by_id", note, False),
        ("delete_custom_field_by_id", field, False),
        ("delete_role_by_id", role, False),
        ("delete_customers_by_id", customer, False),
    ]
    for tool, ident, repeat_noop in repeat_targets:
        sc.call(f"{tool} first delete", tool, {"id": ident})
        if repeat_noop:
            second = sc.call(f"{tool} repeat delete succeeds/no-ops", tool,
                             {"id": ident})
            sc.require(f"{tool} repeat delete succeeded", not second.is_error)
        else:
            sc.expect_error(
                f"{tool} repeat delete errors", tool, {"id": ident},
                contains=("404", "422", "500", "invalid", "not found",
                          "No query results", "Server Error", "expense_attached",
                          "items_attached"),
            )

    # Delete-like status/type transitions on update tools are rejected.
    remaining = make_customer(sc, "status-customer")
    ri = make_recurring_invoice(sc, remaining, "status-recurring")
    sc.expect_error("update_recurring rejects delete-like status",
                    "update_recurring_invoice",
                    {"id": ri, "status": "trash"},
                    contains=("Invalid RecurringStatusEnum", "allowed",
                              "validation", "trash"))
    n = make_note(sc, "status-note")
    sc.expect_error("update_note rejects delete-like type",
                    "update_note", {"id": n, "type": "trash"},
                    contains=("Invalid NoteTypeEnum", "allowed", "validation",
                              "invoice"))

    # Cleanup tolerance: not-found is benign; validation errors are not.
    sc.check("cleanup tolerates not-found-family errors",
             lambda: (
                 is_benign_cleanup_error("404 Not Found for DELETE /x"),
                 is_benign_cleanup_error('{"message":"No query results for model"}'),
             ))
    sc.check("cleanup does not tolerate validation errors",
             lambda: (
                 not is_benign_cleanup_error("422 Unprocessable Content: validation failed"),
                 not is_benign_cleanup_error("400 Bad Request: invalid payload"),
             ))

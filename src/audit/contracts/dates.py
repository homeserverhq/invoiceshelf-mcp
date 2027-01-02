"""Datetime and date-only class contracts (Section 3I)."""

from __future__ import annotations

from ..expect import is_date_only, is_iso_datetime, require
from ..harness import Scenario, scenario
from ._helpers import (
    bootstrap_currency,
    make_category,
    make_customer,
    now_datetime,
    record_of,
    today_date,
)

DATES_TOOLS = [
    "create_invoice", "update_invoice", "get_invoice_by_id",
    "create_estimate", "update_estimate", "get_estimate_by_id",
    "create_expense", "update_expense", "duplicate_expense",
    "create_payment", "update_payment", "get_payment_by_id",
    "create_recurring_invoice", "update_recurring_invoice",
    "get_recurring_invoice_frequency", "get_customer_by_id",
]

DATE_ERR = ("Invalid datetime", "Invalid date", "date-only", "offset", "400",
            "422", "validation")


@scenario("dates", "datetime_and_date_only_classes", tools=DATES_TOOLS)
def datetime_and_date_only_classes(sc: Scenario) -> None:
    cid = make_customer(sc, "dates-customer")
    category = make_category(sc, "dates-category")

    # Returned timestamps are ISO 8601 with explicit +00:00 offset.
    cust_full = sc.call("customer full timestamps", "get_customer_by_id",
                        {"id": cid, "include_all_fields": True})
    created_at = record_of(cust_full).get("created_at")
    sc.check("customer created_at is ISO 8601 with offset",
             lambda: require(is_iso_datetime(created_at),
                             f"created_at={created_at!r}"))

    # Datetime class: invoice_date accepts offset and Z, rejects naive/space/date-only/epoch.
    inv = sc.call("create invoice offset datetime", "create_invoice", {
        "customer_id": cid,
        "invoice_number": sc.fixture("dates-inv")[:60],
        "invoice_date": "2027-01-02T15:00:00-04:00",
        "due_date": "2027-01-03",
        "template_name": "invoice1",
        "items": [{"name": sc.fixture("dates-line"), "quantity": 1,
                   "price": 1.0}],
    })
    iid = record_of(inv).get("id")
    sc.own("invoices", iid)
    sc.cleanup("delete_invoices_by_id", {"id": iid})
    inv_full = sc.call("get invoice date round trip", "get_invoice_by_id",
                       {"id": iid, "include_all_fields": True})
    rec = record_of(inv_full)
    sc.check("invoice_date returns ISO 8601 +00:00 in UTC",
             lambda: require(
                 rec.get("invoice_date") == "2027-01-02T19:00:00+00:00"
                 and is_iso_datetime(rec.get("invoice_date")),
                 f"invoice_date={rec.get('invoice_date')!r}"))
    sc.check("due_date returns date-only YYYY-MM-DD",
             lambda: require(
                 rec.get("due_date") == "2027-01-03"
                 and is_date_only(rec.get("due_date")),
                 f"due_date={rec.get('due_date')!r}"))

    sc.call("update invoice Z datetime", "update_invoice", {
        "id": iid, "invoice_date": "2027-01-02T15:00:00Z",
        "due_date": "2027-01-04",
    })
    inv_z = sc.call("get invoice Z round trip", "get_invoice_by_id",
                    {"id": iid, "include_all_fields": True})
    sc.check("invoice_date Z normalizes to +00:00",
             lambda: require(
                 record_of(inv_z).get("invoice_date") == "2027-01-02T15:00:00+00:00",
                 f"invoice_date={record_of(inv_z).get('invoice_date')!r}"))

    for bad in ("2027-01-02", "2026-06-22T15:00:00", "2026-06-22 15:00:00", "1782000000"):
        sc.expect_error(f"create invoice rejects invoice_date {bad!r}",
                        "create_invoice", {
                            "customer_id": cid,
                            "invoice_number": sc.fixture("dates-bad")[:60],
                            "invoice_date": bad,
                            "template_name": "invoice1",
                            "items": [{"name": "x", "quantity": 1, "price": 1.0}],
                        }, contains=DATE_ERR)
    for bad in ("2027-01-03T15:00:00+00:00", "2027-01-03 15:00:00", "1782000000"):
        sc.expect_error(f"create invoice rejects due_date {bad!r}",
                        "create_invoice", {
                            "customer_id": cid,
                            "invoice_number": sc.fixture("dates-bad-due")[:60],
                            "invoice_date": "2027-01-02T15:00:00Z",
                            "due_date": bad,
                            "template_name": "invoice1",
                            "items": [{"name": "x", "quantity": 1, "price": 1.0}],
                        }, contains=DATE_ERR)
    sc.expect_error("update invoice rejects naive invoice_date",
                    "update_invoice",
                    {"id": iid, "invoice_date": "2026-06-22T15:00:00"},
                    contains=DATE_ERR)
    sc.expect_error("update invoice rejects datetime due_date",
                    "update_invoice",
                    {"id": iid, "due_date": "2026-06-22T15:00:00+00:00"},
                    contains=DATE_ERR)

    # Date-only class: estimate dates.
    est = sc.call("create estimate date-only", "create_estimate", {
        "customer_id": cid,
        "estimate_number": sc.fixture("dates-est")[:60],
        "estimate_date": "2026-06-22",
        "expiry_date": "2026-06-29",
        "template_name": "estimate1",
        "items": [{"name": sc.fixture("dates-est-line"), "quantity": 1,
                   "price": 1.0}],
    })
    eid = record_of(est).get("id")
    sc.own("estimates", eid)
    sc.cleanup("delete_estimates_by_id", {"id": eid})
    est_full = sc.call("get estimate date round trip", "get_estimate_by_id",
                       {"id": eid, "include_all_fields": True})
    sc.check("estimate_date and expiry_date return date-only",
             lambda: (
                 require(record_of(est_full).get("estimate_date") == "2026-06-22",
                         f"estimate_date={record_of(est_full).get('estimate_date')!r}"),
                 require(record_of(est_full).get("expiry_date") == "2026-06-29",
                         f"expiry_date={record_of(est_full).get('expiry_date')!r}"),
             ))
    for field_name in ("estimate_date", "expiry_date"):
        sc.expect_error(f"create estimate rejects datetime {field_name}",
                        "create_estimate", {
                            "customer_id": cid,
                            "estimate_number": sc.fixture("dates-est-bad")[:60],
                            "estimate_date": "2026-06-22T15:00:00+00:00"
                            if field_name == "estimate_date" else "2026-06-22",
                            "expiry_date": "2026-06-22T15:00:00+00:00"
                            if field_name == "expiry_date" else "2026-06-29",
                            "template_name": "estimate1",
                            "items": [{"name": "x", "quantity": 1, "price": 1.0}],
                        }, contains=DATE_ERR)
    sc.expect_error("update estimate rejects datetime estimate_date",
                    "update_estimate",
                    {"id": eid, "estimate_date": "2026-06-22 15:00:00"},
                    contains=DATE_ERR)

    # Expense, duplicate and payment date-only classes.
    exp = sc.call("create expense date-only", "create_expense", {
        "expense_date": "2026-06-22",
        "expense_category_id": category,
        "amount": 10.0,
        "currency_id": bootstrap_currency(sc),
        "expense_number": sc.fixture("dates-exp")[:60],
        "exchange_rate": "1",
    })
    exp_id = record_of(exp).get("id")
    sc.own("expenses", exp_id)
    sc.cleanup("delete_expenses_by_id", {"id": exp_id})
    exp_full = sc.call("get expense date round trip", "get_expense_by_id",
                       {"id": exp_id, "include_all_fields": True})
    sc.check("expense_date returns date-only",
             lambda: require(record_of(exp_full).get("expense_date") == "2026-06-22",
                             f"expense_date={record_of(exp_full).get('expense_date')!r}"))
    sc.expect_error("create expense rejects datetime expense_date",
                    "create_expense", {
                        "expense_date": "2026-06-22T15:00:00+00:00",
                        "expense_category_id": category,
                        "amount": 10.0,
                        "currency_id": 13,
                        "exchange_rate": "1",
                    }, contains=DATE_ERR)
    sc.expect_error("update expense rejects datetime expense_date",
                    "update_expense",
                    {"id": exp_id, "expense_date": "2026-06-22T15:00:00+00:00"},
                    contains=DATE_ERR)
    sc.expect_error("duplicate expense rejects datetime expense_date",
                    "duplicate_expense",
                    {"id": exp_id, "expense_date": "2026-06-22T15:00:00+00:00"},
                    contains=DATE_ERR)
    dup = sc.call("duplicate expense date-only", "duplicate_expense",
                  {"id": exp_id, "expense_date": "2026-06-23"})
    dup_id = record_of(dup).get("id")
    sc.own("expenses", dup_id)
    sc.cleanup("delete_expenses_by_id", {"id": dup_id})

    pay = sc.call("create payment date-only", "create_payment", {
        "payment_date": "2026-06-22",
        "customer_id": cid,
        "amount": 5.0,
        "payment_number": sc.fixture("dates-pay")[:60],
    })
    pid = record_of(pay).get("id")
    sc.own("payments", pid)
    sc.cleanup("delete_payments_by_id", {"id": pid})
    pay_full = sc.call("get payment date round trip", "get_payment_by_id",
                       {"id": pid, "include_all_fields": True})
    sc.check("payment_date returns date-only",
             lambda: require(record_of(pay_full).get("payment_date") == "2026-06-22",
                             f"payment_date={record_of(pay_full).get('payment_date')!r}"))
    sc.expect_error("create payment rejects datetime payment_date",
                    "create_payment", {
                        "payment_date": "2026-06-22T15:00:00+00:00",
                        "customer_id": cid,
                        "amount": 5.0,
                        "payment_number": sc.fixture("dates-pay-bad")[:60],
                    }, contains=DATE_ERR)
    sc.expect_error("update payment rejects datetime payment_date",
                    "update_payment",
                    {"id": pid, "payment_date": "2026-06-22T15:00:00+00:00"},
                    contains=DATE_ERR)

    # Recurring invoice: starts_at datetime, limit_date date-only.
    ri = sc.call("create recurring datetime starts_at", "create_recurring_invoice", {
        "customer_id": cid,
        "starts_at": "2027-01-02T15:00:00-04:00",
        "frequency": "0 0 1 * *",
        "status": "ACTIVE",
        "limit_by": "DATE",
        "limit_date": "2027-06-01",
        "send_automatically": False,
        "items": [{"name": sc.fixture("dates-ri-line"), "quantity": 1,
                   "price": 1.0}],
    })
    ri_id = record_of(ri).get("id")
    sc.own("recurring_invoices", ri_id)
    sc.cleanup("delete_recurring_invoices_by_id", {"id": ri_id})
    ri_full = sc.call("get recurring date round trip", "get_recurring_invoice_by_id",
                      {"id": ri_id, "include_all_fields": True})
    sc.check("recurring starts_at is ISO +00:00 and limit_date date-only",
             lambda: (
                 require(is_iso_datetime(record_of(ri_full).get("starts_at")),
                         f"starts_at={record_of(ri_full).get('starts_at')!r}"),
                 require(is_date_only(record_of(ri_full).get("limit_date")),
                         f"limit_date={record_of(ri_full).get('limit_date')!r}"),
             ))
    sc.expect_error("create recurring rejects naive starts_at",
                    "create_recurring_invoice", {
                        "customer_id": cid,
                        "starts_at": "2027-01-02T15:00:00",
                        "frequency": "0 0 1 * *",
                        "status": "ACTIVE",
                        "limit_by": "COUNT", "limit_count": "2",
                        "send_automatically": False,
                        "items": [{"name": "x", "quantity": 1, "price": 1.0}],
                    }, contains=DATE_ERR)
    sc.expect_error("create recurring rejects datetime limit_date",
                    "create_recurring_invoice", {
                        "customer_id": cid,
                        "starts_at": now_datetime(),
                        "frequency": "0 0 1 * *",
                        "status": "ACTIVE",
                        "limit_by": "DATE",
                        "limit_date": "2027-06-01T15:00:00+00:00",
                        "send_automatically": False,
                        "items": [{"name": "x", "quantity": 1, "price": 1.0}],
                    }, contains=DATE_ERR)
    sc.expect_error("update recurring rejects naive starts_at",
                    "update_recurring_invoice",
                    {"id": ri_id, "starts_at": "2027-01-02 15:00:00"},
                    contains=DATE_ERR)
    sc.expect_error("update recurring rejects datetime limit_date",
                    "update_recurring_invoice",
                    {"id": ri_id, "limit_date": "2027-06-01T15:00:00+00:00"},
                    contains=DATE_ERR)

    # Query datetime parameter and returned next_invoice_at.
    freq = sc.call("recurring frequency accepts offset", "get_recurring_invoice_frequency",
                   {"frequency": "0 0 1 * *",
                    "starts_at": "2027-01-02T15:00:00-04:00"})
    sc.require("recurring frequency returns ISO +00:00 next_invoice_at",
               is_iso_datetime((freq.data or {}).get("next_invoice_at")),
               f"data={freq.data!r}")
    sc.call("recurring frequency accepts Z", "get_recurring_invoice_frequency",
            {"frequency": "0 0 1 * *", "starts_at": "2027-01-02T15:00:00Z"})
    for bad in ("2026-06-22T15:00:00", "2026-06-22 15:00:00", "1782000000"):
        sc.expect_error(f"recurring frequency rejects {bad!r}",
                        "get_recurring_invoice_frequency",
                        {"frequency": "0 0 1 * *", "starts_at": bad},
                        contains=DATE_ERR)
    sc.skip("duration class params", "",
            "InvoiceShelf exposes no ISO 8601 duration string parameters")

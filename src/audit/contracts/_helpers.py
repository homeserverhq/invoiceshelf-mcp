"""Shared fixture helpers for InvoiceShelf semantic audit scenarios."""

from __future__ import annotations

import datetime as dt
import re
from typing import Any

from ..expect import find_record_id, require
from ..guard import resource_for_tool


def slug_fixture(sc, suffix: str = "") -> str:
    raw = sc.fixture(suffix).lower()
    return re.sub(r"[^a-z0-9_-]+", "-", raw)[:120]


def email_fixture(sc, suffix: str = "customer") -> str:
    raw = re.sub(r"[^a-z0-9]+", "-", sc.fixture(suffix).lower())[:80].strip("-")
    return f"{raw}@example.test"


def today_date() -> str:
    return dt.date.today().isoformat()


def now_datetime() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def _created_id(call, label: str) -> Any:
    value = find_record_id(call.data, label)
    if value is None:
        raise AssertionError(f"{label}: create response had no id: {call.data!r}")
    return value


def record_of(call_or_data: Any) -> dict[str, Any]:
    data = call_or_data.data if hasattr(call_or_data, "data") else call_or_data
    if isinstance(data, dict) and data.get("id") is not None:
        return data
    found = _find_record_dict(data)
    if found is not None:
        return found
    raise AssertionError(f"no record dict in response: {data!r}")


def _find_record_dict(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        if value.get("id") is not None:
            return value
        for item in value.values():
            found = _find_record_dict(item)
            if found is not None:
                return found
    elif isinstance(value, list):
        for item in value:
            found = _find_record_dict(item)
            if found is not None:
                return found
    return None


def bootstrap_currency(sc) -> int:
    adapter = getattr(sc.run, "adapter", None)
    if adapter is not None and getattr(adapter, "company_currency_id", None):
        return int(adapter.company_currency_id)
    data = sc.call("bootstrap for company currency", "get_bootstrap", {},
                   required=True).data
    return int((data.get("current_company_currency") or {}).get("id") or 13)


def current_company_id(sc) -> int:
    adapter = getattr(sc.run, "adapter", None)
    if adapter is not None and getattr(adapter, "own_company_id", ""):
        return int(adapter.own_company_id)
    data = sc.call("get current company id", "get_current_company", {},
                   required=True).data
    return int(data.get("id") or 1)


def current_user_email(sc) -> str:
    adapter = getattr(sc.run, "adapter", None)
    if adapter is not None and getattr(adapter, "own_email", ""):
        return str(adapter.own_email)
    data = sc.call("bootstrap for user email", "get_bootstrap", {},
                   required=True).data
    return str((data.get("current_user") or {}).get("email") or "")


def make_customer(sc, suffix: str = "customer", **extra: Any) -> int:
    payload = {
        "name": sc.fixture(suffix),
        "email": email_fixture(sc, suffix),
        "currency_id": str(bootstrap_currency(sc)),
        **extra,
    }
    call = sc.call(f"create {suffix}", "create_customer", payload)
    ident = _created_id(call, "create_customer")
    sc.own("customers", ident)
    sc.cleanup("delete_customers_by_id", {"id": ident})
    return int(ident)


def make_item(sc, suffix: str = "item", **extra: Any) -> int:
    payload = {"name": sc.fixture(suffix), "price": 100, **extra}
    call = sc.call(f"create {suffix}", "create_item", payload)
    ident = _created_id(call, "create_item")
    sc.own("items", ident)
    sc.cleanup("delete_items_by_id", {"id": ident})
    return int(ident)


def make_unit(sc, suffix: str = "unit", **extra: Any) -> int:
    payload = {"name": sc.fixture(suffix), **extra}
    call = sc.call(f"create {suffix}", "create_unit", payload)
    ident = _created_id(call, "create_unit")
    sc.own("units", ident)
    sc.cleanup("delete_unit_by_id", {"id": ident})
    return int(ident)


def make_category(sc, suffix: str = "category", **extra: Any) -> int:
    payload = {"name": sc.fixture(suffix), "description": "audit fixture", **extra}
    call = sc.call(f"create {suffix}", "create_expense_category", payload)
    ident = _created_id(call, "create_expense_category")
    sc.own("expense_categories", ident)
    sc.cleanup("delete_expense_category_by_id", {"id": ident})
    return int(ident)


def make_payment_method(sc, suffix: str = "payment-method", **extra: Any) -> int:
    payload = {"name": sc.fixture(suffix), **extra}
    call = sc.call(f"create {suffix}", "create_payment_method", payload)
    ident = _created_id(call, "create_payment_method")
    sc.own("payment_methods", ident)
    sc.cleanup("delete_payment_method_by_id", {"id": ident})
    return int(ident)


def make_tax_type(sc, suffix: str = "tax-type", **extra: Any) -> int:
    payload = {
        "name": sc.fixture(suffix),
        "calculation_type": "percentage",
        "percent": "10",
        **extra,
    }
    call = sc.call(f"create {suffix}", "create_tax_type", payload)
    ident = _created_id(call, "create_tax_type")
    sc.own("tax_types", ident)
    sc.cleanup("delete_tax_type_by_id", {"id": ident})
    return int(ident)


def make_note(sc, suffix: str = "note", **extra: Any) -> int:
    payload = {
        "type": "invoice",
        "name": sc.fixture(suffix),
        "notes": "audit fixture",
        "is_default": False,
        **extra,
    }
    call = sc.call(f"create {suffix}", "create_note", payload)
    ident = _created_id(call, "create_note")
    sc.own("notes", ident)
    sc.cleanup("delete_note_by_id", {"id": ident})
    return int(ident)


def make_custom_field(sc, suffix: str = "custom-field", **extra: Any) -> int:
    payload = {
        "name": sc.fixture(suffix),
        "label": sc.fixture(suffix),
        "model_type": "Invoice",
        "order": 1,
        "type": "INPUT",
        "is_required": False,
        **extra,
    }
    call = sc.call(f"create {suffix}", "create_custom_field", payload)
    ident = _created_id(call, "create_custom_field")
    sc.own("custom_fields", ident)
    sc.cleanup("delete_custom_field_by_id", {"id": ident})
    return int(ident)


def make_role(sc, suffix: str = "role", **extra: Any) -> int:
    payload = {"name": sc.fixture(suffix), "abilities": [{"ability": "*"}], **extra}
    call = sc.call(f"create {suffix}", "create_role", payload)
    ident = _created_id(call, "create_role")
    sc.own("roles", ident)
    sc.cleanup("delete_role_by_id", {"id": ident})
    return int(ident)


def make_invoice(sc, customer_id: int, suffix: str = "invoice",
                 **extra: Any) -> int:
    payload = {
        "customer_id": customer_id,
        "invoice_number": sc.fixture(suffix)[:60],
        "invoice_date": now_datetime(),
        "template_name": "invoice1",
        "items": [{"name": sc.fixture(f"{suffix}-line"), "quantity": 1,
                   "price": 10.0, "description": "audit line"}],
        **extra,
    }
    call = sc.call(f"create {suffix}", "create_invoice", payload)
    ident = _created_id(call, "create_invoice")
    sc.own("invoices", ident)
    sc.cleanup("delete_invoices_by_id", {"id": ident})
    return int(ident)


def make_estimate(sc, customer_id: int, suffix: str = "estimate",
                  **extra: Any) -> int:
    payload = {
        "customer_id": customer_id,
        "estimate_number": sc.fixture(suffix)[:60],
        "estimate_date": today_date(),
        "template_name": "estimate1",
        "items": [{"name": sc.fixture(f"{suffix}-line"), "quantity": 1,
                   "price": 10.0, "description": "audit line"}],
        **extra,
    }
    call = sc.call(f"create {suffix}", "create_estimate", payload)
    ident = _created_id(call, "create_estimate")
    sc.own("estimates", ident)
    sc.cleanup("delete_estimates_by_id", {"id": ident})
    return int(ident)


def make_payment(sc, customer_id: int, suffix: str = "payment",
                 **extra: Any) -> int:
    payload = {
        "payment_date": today_date(),
        "customer_id": customer_id,
        "amount": 10.0,
        "payment_number": sc.fixture(suffix)[:60],
        **extra,
    }
    call = sc.call(f"create {suffix}", "create_payment", payload)
    ident = _created_id(call, "create_payment")
    sc.own("payments", ident)
    sc.cleanup("delete_payments_by_id", {"id": ident})
    return int(ident)


def make_expense(sc, category_id: int, suffix: str = "expense",
                 **extra: Any) -> int:
    payload = {
        "expense_date": today_date(),
        "expense_category_id": category_id,
        "amount": 10.0,
        "currency_id": bootstrap_currency(sc),
        "expense_number": sc.fixture(suffix)[:60],
        "exchange_rate": "1",
        **extra,
    }
    call = sc.call(f"create {suffix}", "create_expense", payload)
    ident = _created_id(call, "create_expense")
    sc.own("expenses", ident)
    sc.cleanup("delete_expenses_by_id", {"id": ident})
    return int(ident)


def make_recurring_invoice(sc, customer_id: int, suffix: str = "recurring",
                           **extra: Any) -> int:
    payload = {
        "customer_id": customer_id,
        "starts_at": now_datetime(),
        "frequency": "0 0 1 * *",
        "status": "ACTIVE",
        "limit_by": "COUNT",
        "limit_count": "2",
        "send_automatically": False,
        "items": [{"name": sc.fixture(f"{suffix}-line"), "quantity": 1,
                   "price": 10.0, "description": "audit line"}],
        **extra,
    }
    call = sc.call(f"create {suffix}", "create_recurring_invoice", payload)
    ident = _created_id(call, "create_recurring_invoice")
    sc.own("recurring_invoices", ident)
    sc.cleanup("delete_recurring_invoices_by_id", {"id": ident})
    return int(ident)

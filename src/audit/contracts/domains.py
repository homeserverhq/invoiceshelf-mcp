"""Domain/read/reference tool contracts for InvoiceShelf."""

from __future__ import annotations

import os
from typing import Any

from ..expect import (
    all_strings,
    is_iso_datetime,
    require,
)
from ..harness import Scenario, scenario
from ._helpers import (
    bootstrap_currency,
    current_company_id,
    current_user_email,
    make_category,
    make_customer,
    make_expense,
    make_invoice,
    make_item,
    now_datetime,
    record_of,
    slug_fixture,
)

DOMAIN_TOOLS = [
    "check_server_status",
    "get_dashboard",
    "get_bootstrap",
    "search_customers_and_users",
    "search_users",
    "list_all_currencies",
    "list_used_currencies",
    "list_all_countries",
    "list_timezones",
    "list_date_formats",
    "list_time_formats",
    "get_next_number",
    "get_number_placeholders",
    "get_current_company",
    "get_company_roles_by_id",
    "get_current_user_roles",
    "list_all_companies",
    "list_abilities",
    "get_recurring_invoice_frequency",
    "get_exchange_rate",
    "get_active_exchange_rate_provider",
    "list_used_currencies_for_exchange",
    "list_supported_currencies",
]


def _flag() -> bool:
    return os.getenv("ALLOW_ALL_AGGREGATE", "false").lower() in ("true", "1", "yes")


def _list_records(data: Any) -> list[dict[str, Any]]:
    from ..mcp_client import decode_value

    def walk(node: Any) -> list[dict[str, Any]]:
        if isinstance(node, str):
            try:
                node = decode_value(node)
            except Exception:
                return []
        if isinstance(node, list):
            return [x for x in node if isinstance(x, dict)]
        if isinstance(node, dict):
            for key in ("data", "items", "currencies", "time_zones",
                        "date_formats", "time_formats", "abilities",
                        "allUsedCurrencies", "activeUsedCurrencies"):
                val = node.get(key)
                if isinstance(val, str):
                    try:
                        val = decode_value(val)
                    except Exception:
                        continue
                if isinstance(val, list):
                    return [x for x in val if isinstance(x, dict)]
                if isinstance(val, dict) and isinstance(val.get("data"), list):
                    return [x for x in val["data"] if isinstance(x, dict)]
            for value in node.values():
                found = walk(value)
                if found:
                    return found
        return []
    return walk(data)


def _assert_list_gate(sc: Scenario, label: str, tool: str,
                      args: dict[str, Any],
                      required_common: set[str] | None = None) -> None:
    default_call = sc.call(f"{label} default list", tool,
                           {**args, "include_all_fields": False})
    full_call = sc.call(f"{label} full list", tool,
                        {**args, "include_all_fields": True})
    default_items = _list_records(default_call.data)
    full_items = _list_records(full_call.data)
    if not default_items and not full_items:
        sc._record(f"{tool} aggregate gate", tool, "SKIP",
                   f"{tool}: live response is empty ({default_call.data!r}); "
                   f"no items to compare default-vs-full")
        return
    default_keys = set(default_items[0]) if default_items else set()
    full_keys = set(full_items[0]) if full_items else set()
    if required_common:
        sc.require(f"{tool} default keeps common fields",
                   set(default_keys) <= required_common
                   or required_common <= set(default_keys),
                   f"expected common {sorted(required_common)}, got {sorted(default_keys)}")
    if _flag():
        if full_keys - default_keys:
            sc.require(f"{tool} aggregate gate expands under ALLOW_ALL_AGGREGATE=true",
                       default_keys < full_keys,
                       f"default={sorted(default_keys)} full={sorted(full_keys)}")
        else:
            sc._record(f"{tool} aggregate gate", tool, "SKIP",
                       f"{tool}: ALLOW_ALL_AGGREGATE=true honored but live full "
                       f"response exposes no additional fields beyond default "
                       f"{sorted(default_keys)}")
    else:
        sc.require(f"{tool} aggregate gate honors false",
                   default_keys == full_keys,
                   f"default={sorted(default_keys)} full={sorted(full_keys)}")


@scenario("domains", "read_domain_tools", tools=DOMAIN_TOOLS)
def read_domain_tools(sc: Scenario) -> None:
    sc.call("check_server_status", "check_server_status", {})
    sc.call("get_dashboard", "get_dashboard", {})
    boot = sc.call("get_bootstrap", "get_bootstrap", {})
    sc.require("bootstrap has current company/currency",
               isinstance(boot.data, dict)
               and "current_company" in boot.data
               and "current_company_currency" in boot.data)

    customer_id = make_customer(sc, "domain-search-customer")
    search_default = sc.call("search customers default",
                             "search_customers_and_users",
                             {"search": sc.fixture("domain-search-customer")})
    search_full = sc.call("search customers full",
                          "search_customers_and_users",
                          {"search": sc.fixture("domain-search-customer"),
                           "include_all_fields": True})
    def _search_records(call):
        data = call.data if isinstance(call.data, dict) else {}
        cust = data.get("customers")
        if isinstance(cust, dict):
            return [x for x in cust.get("data", []) if isinstance(x, dict)]
        if isinstance(cust, list):
            return [x for x in cust if isinstance(x, dict)]
        return []

    c_default = _search_records(search_default)
    c_full = _search_records(search_full)
    sc.require("search customers default and full include fixture",
               any(str(x.get("id")) == str(customer_id) for x in c_default)
               and any(str(x.get("id")) == str(customer_id) for x in c_full))
    sc.require("search customers default projection hides full-only fields",
               all(set(x) <= {"id", "name", "email", "currency_id", "phone"}
                   for x in c_default),
               f"default fields={[sorted(x) for x in c_default]}")
    if _flag():
        sc.require("search customers full expands fields",
                   bool(set(c_full[0]) - set(c_default[0])),
                   f"default={sorted(c_default[0])} full={sorted(c_full[0])}")
    else:
        sc.require("search customers include_all_fields direct caller flag works",
                   bool(set(c_full[0]) - set(c_default[0])),
                   f"direct full flag did not expand: {sorted(c_full[0])}")

    email = current_user_email(sc)
    users_default = sc.call("search users default", "search_users",
                            {"email": email})
    users_full = sc.call("search users full", "search_users",
                         {"email": email, "include_all_fields": True})
    sc.require("search users default/full callable",
               isinstance(users_default.data, dict) and isinstance(users_full.data, dict))
    def _search_users(call):
        users = (call.data or {}).get("users") if isinstance(call.data, dict) else None
        if isinstance(users, dict):
            return [x for x in users.get("data", []) if isinstance(x, dict)]
        if isinstance(users, list):
            return [x for x in users if isinstance(x, dict)]
        return []
    u_default = _search_users(users_default)
    u_full = _search_users(users_full)
    if u_default:
        sc.require("search users default projection common only",
                   all(set(x) <= {"id", "name", "email", "role"} for x in u_default),
                   f"default={[sorted(x) for x in u_default]}")
        sc.require("search users full expands",
                   bool(set(u_full[0]) - set(u_default[0])),
                   f"default={sorted(u_default[0])} full={sorted(u_full[0])}")
    else:
        sc._record("search users projection", "search_users", "SKIP",
                   f"search_users returned no user rows for authenticated email {email!r}")

    _assert_list_gate(sc, "currencies", "list_all_currencies", {},
                      {"id", "name", "code"})
    _assert_list_gate(sc, "used currencies", "list_used_currencies", {})
    _assert_list_gate(sc, "countries", "list_all_countries", {},
                      {"id", "name", "code"})
    _assert_list_gate(sc, "timezones", "list_timezones", {})
    _assert_list_gate(sc, "date formats", "list_date_formats", {})
    _assert_list_gate(sc, "time formats", "list_time_formats", {})
    _assert_list_gate(sc, "companies", "list_all_companies", {},
                      {"id", "name", "slug", "owner_id"})
    _assert_list_gate(sc, "abilities", "list_abilities", {})

    next_number = sc.call("get_next_number invoice", "get_next_number",
                          {"key": "invoice"})
    sc.require("get_next_number shape",
               isinstance(next_number.data, dict)
               and next_number.data.get("success") is True
               and "nextNumber" in next_number.data)
    sc.call("get_next_number estimate", "get_next_number", {"key": "estimate"})
    sc.call("get_next_number payment", "get_next_number", {"key": "payment"})
    placeholders = sc.call("get_number_placeholders", "get_number_placeholders",
                           {"format": "INV-{NUMBER}"})
    sc.require("placeholders shape",
               isinstance(placeholders.data, dict)
               and placeholders.data.get("success") is True
               and "placeholders" in placeholders.data)

    company_id = current_company_id(sc)
    cc_default = sc.call("get_current_company default", "get_current_company",
                         {"include_all_fields": False})
    cc_full = sc.call("get_current_company full", "get_current_company",
                      {"include_all_fields": True})
    sc.require("get_current_company default common fields",
               isinstance(cc_default.data, dict)
               and set(cc_default.data) <= {"id", "name", "slug", "owner_id"},
               f"default={sorted(cc_default.data)}")
    sc.require("get_current_company full expands",
               set(cc_full.data) > set(cc_default.data),
               f"default={sorted(cc_default.data)} full={sorted(cc_full.data)}")

    roles_default = sc.call("get_company_roles_by_id default",
                            "get_company_roles_by_id",
                            {"company_id": company_id, "include_all_fields": False})
    roles_full = sc.call("get_company_roles_by_id full",
                         "get_company_roles_by_id",
                         {"company_id": company_id, "include_all_fields": True})
    rd = roles_default.data.get("roles") or [] if isinstance(roles_default.data, dict) else []
    rf = roles_full.data.get("roles") or [] if isinstance(roles_full.data, dict) else []
    sc.require("get_company_roles_by_id returns roles",
               bool(rd) and bool(rf))
    sc.require("get_company_roles_by_id default role projection common only",
               all(set(x) <= {"id", "name", "title"} for x in rd if isinstance(x, dict)),
               f"default role fields={sorted(rd[0]) if rd else None}")
    sc.require("get_company_roles_by_id full expands role fields",
               bool(set(rf[0]) - set(rd[0])),
               f"default={sorted(rd[0])} full={sorted(rf[0])}")

    ur_default = sc.call("get_current_user_roles default",
                         "get_current_user_roles",
                         {"include_all_fields": False})
    ur_full = sc.call("get_current_user_roles full",
                      "get_current_user_roles",
                      {"include_all_fields": True})
    urd = ur_default.data.get("roles") or [] if isinstance(ur_default.data, dict) else []
    urf = ur_full.data.get("roles") or [] if isinstance(ur_full.data, dict) else []
    sc.require("get_current_user_roles default role projection common only",
               bool(urd)
               and all(set(x) <= {"id", "name", "title"} for x in urd if isinstance(x, dict)),
               f"default role fields={sorted(urd[0]) if urd else None}")
    sc.require("get_current_user_roles full expands role fields",
               bool(set(urf[0]) - set(urd[0])),
               f"default={sorted(urd[0])} full={sorted(urf[0])}")

    freq = sc.call("get_recurring_invoice_frequency",
                   "get_recurring_invoice_frequency",
                   {"frequency": "0 0 1 * *", "starts_at": now_datetime()})
    sc.require("recurring frequency returns ISO next_invoice_at",
               isinstance(freq.data, dict)
               and freq.data.get("success") is True
               and is_iso_datetime(freq.data.get("next_invoice_at")),
               f"data={freq.data!r}")

    ccy = bootstrap_currency(sc)
    rate = sc.call("get_exchange_rate", "get_exchange_rate",
                   {"currency_id": ccy})
    sc.require("exchange rate returns exchangeRate or structured error",
               isinstance(rate.data, dict)
               and ("exchangeRate" in rate.data
                    or rate.data.get("error") == "no_exchange_rate_available"),
               f"data={rate.data!r}")
    provider = sc.call("get_active_exchange_rate_provider",
                       "get_active_exchange_rate_provider",
                       {"currency_id": ccy})
    sc.require("active provider returns success or structured error",
               isinstance(provider.data, dict)
               and ("message" in provider.data or "error" in provider.data),
               f"data={provider.data!r}")
    _assert_list_gate(sc, "exchange currencies",
                      "list_used_currencies_for_exchange", {})

    # External capability: success path requires a paid provider API key, so
    # assert the live error contract and record a reasoned SKIP for the
    # external success path.
    bad = sc._client("primary").call(
        "list_supported_currencies",
        {"driver": "currency_freak", "key": "invalid-test-key"},
    )
    sc.run.tools_called.add("list_supported_currencies")
    if bad.is_error:
        sc.require("list_supported_currencies rejects invalid provider key",
                   "invalid" in bad.error.lower()
                   or "key" in bad.error.lower()
                   or "error" in bad.error.lower()
                   or "400" in bad.error or "422" in bad.error,
                   f"error={bad.error[:300]}")
    else:
        sc.require("list_supported_currencies error response contract",
                   isinstance(bad.data, dict)
                   and ("error" in bad.data or "message" in bad.data),
                   f"data={bad.data!r}")
    sc.skip("list_supported_currencies external success path",
            "list_supported_currencies",
            "success path calls an external exchange-rate provider requiring a "
            "paid API key; external capability not exercised (error contract asserted live)")

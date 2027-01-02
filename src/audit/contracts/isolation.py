"""Visibility/ownership/isolation contracts with a disposable tenant company."""

from __future__ import annotations

from ..expect import require
from ..harness import Scenario, scenario
from ..mcp_client import AuditClient
from ._helpers import (
    bootstrap_currency,
    current_company_id,
    email_fixture,
    make_customer,
    record_of,
    today_date,
)

ISOLATION_TOOLS = [
    "create_customer", "get_customer_by_id", "list_all_customers",
    "delete_customers_by_id", "get_bootstrap",
]
NOT_FOUND = ("404", "403", "not found", "could not be found", "No query results",
             "unauthorized", "forbidden", "resource")


@scenario("isolation", "disposable_tenant_isolation", tools=ISOLATION_TOOLS)
def disposable_tenant_isolation(sc: Scenario) -> None:
    if "tenant" not in sc.run.clients:
        if getattr(sc.run.adapter, "tenant_error", ""):
            sc._record("disposable tenant isolation checks", "", "FAIL",
                       f"disposable tenant setup failed (fail-closed): "
                       f"{sc.run.adapter.tenant_error}")
        elif sc.run.tenant_opted_out:
            sc.skip("disposable tenant isolation checks", "",
                    "AUDIT_TENANT=false explicit opt-out (--no-tenant); "
                    "tenant isolation checks skipped by explicit operator choice")
        else:
            sc.skip("disposable tenant isolation checks", "",
                    "disposable tenant unavailable")
        return

    primary_customer = make_customer(sc, "iso-primary-customer")
    tenant_boot = sc.call("tenant bootstrap", "get_bootstrap", {},
                          account="tenant")
    tenant_currency = int(
        ((tenant_boot.data or {}).get("current_company_currency") or {}).get("id")
        or 13
    )
    tenant_call = sc.call("create tenant customer", "create_customer", {
        "name": sc.fixture("iso-tenant-customer"),
        "email": email_fixture(sc, "iso-tenant-customer"),
        "currency_id": str(tenant_currency),
    }, account="tenant")
    tenant_customer = record_of(tenant_call).get("id")
    sc.own("customers", tenant_customer, account="tenant")
    sc.cleanup("delete_customers_by_id", {"id": tenant_customer}, account="tenant")

    primary_list = sc.call("primary list customers isolation",
                           "list_all_customers", {"page_size": 0})
    sc.require("primary list excludes tenant customer",
               all(str(item.get("id")) != str(tenant_customer)
                   for item in primary_list.any_records()
                   if isinstance(item, dict)),
               "tenant customer visible to primary company")
    tenant_list = sc.call("tenant list customers isolation",
                          "list_all_customers", {"page_size": 0},
                          account="tenant")
    sc.require("tenant list excludes primary customer",
               all(str(item.get("id")) != str(primary_customer)
                   for item in tenant_list.any_records()
                   if isinstance(item, dict)),
               "primary customer visible to tenant company")
    sc.expect_error("primary cannot read tenant customer", "get_customer_by_id",
                    {"id": tenant_customer}, contains=NOT_FOUND)
    sc.expect_error("tenant cannot read primary customer", "get_customer_by_id",
                    {"id": primary_customer}, account="tenant",
                    contains=NOT_FOUND)

    log_before = len(sc.run.clients["primary"].call_log)
    sc.expect_guard_refusal("guard refuses tenant mutation of primary customer",
                            "delete_customers_by_id",
                            {"id": primary_customer}, account="tenant")
    sc.expect_guard_refusal("guard refuses primary mutation of tenant customer",
                            "delete_customers_by_id",
                            {"id": tenant_customer}, account="primary")
    sc.check("banked tenant guard refusals made zero MCP tool calls",
             lambda: require(
                 len(sc.run.clients["primary"].call_log) == log_before,
                 "tenant guard refusal invoked an MCP tool"))

    primary_after = sc.call("primary customer intact after tenant attempts",
                            "get_customer_by_id", {"id": primary_customer})
    sc.require("primary customer unchanged",
               record_of(primary_after).get("id") == primary_customer,
               f"unexpected: {primary_after.data!r}")


MULTI_COMPANY_TOOLS = [
    "get_bootstrap", "get_current_company", "get_company_roles_by_id",
    "list_all_companies", "create_customer", "get_customer_by_id",
    "list_all_customers", "delete_customers_by_id", "create_expense",
    "get_expense_by_id", "delete_expenses_by_id", "create_expense_category",
    "delete_expense_category_by_id",
]


@scenario("isolation", "multi_company_scope", tools=MULTI_COMPANY_TOOLS)
def multi_company_scope(sc: Scenario) -> None:
    adapter = sc.run.adapter
    second_id = getattr(adapter, "second_company_id", "")
    if getattr(adapter, "multi_company_error", "") or not second_id:
        sc._record("multi-company fixture available", "", "FAIL",
                   f"multi-company fixture unavailable: {getattr(adapter, 'multi_company_error', 'missing')}")
        return
    primary_id = int(adapter.own_company_id)
    second_int = int(second_id)
    second_currency = int(adapter.second_company_currency_id)
    second_precision = int(adapter.second_company_currency_precision or 2)
    primary_currency = int(adapter.company_currency_id or bootstrap_currency(sc))
    primary_precision = int(adapter.company_currency_precision or 2)
    client = sc.run.clients["primary"]

    # Same user/token belongs to both companies; header selection must switch
    # bootstrap currency/precision per company without cache leakage.
    boot_primary = sc.call("primary bootstrap scoped", "get_bootstrap",
                           {"company_id": primary_id})
    boot_second = sc.call("second bootstrap scoped", "get_bootstrap",
                          {"company_id": second_int})
    sc.require("primary bootstrap returns primary company currency",
               (boot_primary.data.get("current_company") or {}).get("id") == primary_id
               and (boot_primary.data.get("current_company_currency") or {}).get("id") == primary_currency
               and int((boot_primary.data.get("current_company_currency") or {}).get("precision", -1)) == primary_precision,
               f"data={str(boot_primary.data)[:400]}")
    sc.require("second bootstrap returns second company currency",
               (boot_second.data.get("current_company") or {}).get("id") == second_int
               and (boot_second.data.get("current_company_currency") or {}).get("id") == second_currency
               and int((boot_second.data.get("current_company_currency") or {}).get("precision", -1)) == second_precision,
               f"data={str(boot_second.data)[:400]}")
    # Switch back and forth to prove caches do not leak between companies.
    boot_primary_again = sc.call("primary bootstrap after switch", "get_bootstrap",
                                 {"company_id": primary_id})
    sc.require("company switch back returns primary currency again",
               (boot_primary_again.data.get("current_company_currency") or {}).get("id") == primary_currency,
               f"data={str(boot_primary_again.data)[:300]}")
    cc_second = sc.call("get_current_company second", "get_current_company",
                        {"company_id": second_int})
    sc.require("get_current_company honors company header",
               int(cc_second.data.get("id") or 0) == second_int,
               f"data={cc_second.data!r}")
    roles_primary = sc.call("company roles primary", "get_company_roles_by_id",
                            {"company_id": primary_id})
    roles_second = sc.call("company roles second", "get_company_roles_by_id",
                           {"company_id": second_int})
    sc.require("get_company_roles_by_id works for both member companies",
               bool((roles_primary.data or {}).get("roles"))
               and bool((roles_second.data or {}).get("roles"))
               and roles_primary.data.get("id") == primary_id
               and roles_second.data.get("id") == second_int,
               f"primary={roles_primary.data!r} second={roles_second.data!r}")
    companies = sc.call("list companies exempt", "list_all_companies", {})
    company_ids = {str(item.get("id")) for item in companies.any_records()
                   if isinstance(item, dict)}
    sc.require("list_all_companies lists both companies",
               {str(primary_id), str(second_int)} <= company_ids,
               f"ids={sorted(company_ids)}")

    # Tenant token (member of only its own company) must be refused access to
    # the primary company by the MCP membership guard before any target call.
    if "tenant" in sc.run.clients and sc.run.adapter.tenant:
        tenant_c = sc.run.clients["tenant"]
        before = len(tenant_c.call_log)
        denied = tenant_c.call(
            "get_current_company", {"company_id": primary_id},
            inject_company=False,
        )
        sc.require("foreign company header refused for non-member token",
                   denied.is_error and "not accessible" in denied.error.lower(),
                   f"is_error={denied.is_error} error={denied.error[:300]}")
        sc.require("foreign company refusal made no second tool call",
                   len(tenant_c.call_log) == before + 1)

    # Missing company_id without INVOICESHELF_DEFAULT_COMPANY_ID: clear tool
    # error and zero backend calls (invalid token proves no backend request).
    raw_call = client.call("get_bootstrap", {}, inject_company=False)
    sc.require("missing company_id read returns clear tool error",
               raw_call.is_error and "company_id is required" in raw_call.error.lower(),
               f"is_error={raw_call.is_error} error={raw_call.error[:300]}")
    missing_name = sc.fixture("missing-scope-customer")
    raw_write = client.call("create_customer", {
        "name": missing_name,
        "email": email_fixture(sc, "missing-scope-customer"),
        "currency_id": str(primary_currency),
    }, inject_company=False)
    sc.require("missing company_id write returns clear tool error",
               raw_write.is_error and "company_id is required" in raw_write.error.lower(),
               f"is_error={raw_write.is_error} error={raw_write.error[:300]}")
    bad_client = AuditClient(url=client.url, token="invalid_key_probe",
                             require_token=True)
    try:
        bad_read = bad_client.call("get_bootstrap", {}, inject_company=False)
        bad_write = bad_client.call("create_customer", {
            "name": missing_name,
            "email": email_fixture(sc, "missing-scope-customer"),
            "currency_id": str(primary_currency),
        }, inject_company=False)
        sc.require("missing company_id read fails before backend (zero API calls)",
                   bad_read.is_error
                   and "company_id is required" in bad_read.error.lower()
                   and "401" not in bad_read.error
                   and "unauthorized" not in bad_read.error.lower(),
                   f"error={bad_read.error[:300]}")
        sc.require("missing company_id write fails before backend (zero API calls)",
                   bad_write.is_error
                   and "company_id is required" in bad_write.error.lower()
                   and "401" not in bad_write.error
                   and "unauthorized" not in bad_write.error.lower(),
                   f"error={bad_write.error[:300]}")
    finally:
        bad_client.close()
    check_list = sc.call("list customers after missing-scope write",
                         "list_all_customers", {"page_size": 0})
    sc.require("missing-scope write created no record",
               all(str(item.get("name")) != missing_name
                   for item in check_list.any_records()
                   if isinstance(item, dict)))

    # Wrong/foreign numeric company id refused by membership guard.
    sc.expect_error("foreign company id refused by guard",
                    "get_current_company",
                    {"company_id": 999999999},
                    contains=("not accessible", "company_id"))
    foreign_customer_name = sc.fixture("foreign-scope-create")
    foreign_create = client.call("create_customer", {
        "company_id": 999999999,
        "name": foreign_customer_name,
        "email": email_fixture(sc, "foreign-scope-create"),
    }, inject_company=False)
    sc.require("foreign company create_customer without currency_id returns access error",
               foreign_create.is_error
               and "not accessible" in foreign_create.error.lower()
               and "unable to resolve company default currency" not in foreign_create.error.lower(),
               f"is_error={foreign_create.is_error} error={foreign_create.error[:300]}")
    sc.expect_error("foreign company roles refused by guard",
                    "get_company_roles_by_id",
                    {"company_id": 999999999},
                    contains=("not accessible", "company_id"))

    # Concurrency proof: simultaneous foreign-company requests must all fail
    # closed (the server membership guard awaits in-flight validation).
    import threading
    from concurrent.futures import ThreadPoolExecutor

    barrier = threading.Barrier(6)

    def _foreign_probe(_index: int) -> tuple[bool, str]:
        probe_client = AuditClient(
            url=client.url, token=client.token, require_token=True
        )
        try:
            barrier.wait(timeout=15)
            call = probe_client.call(
                "get_bootstrap", {"company_id": 999999998},
                inject_company=False,
            )
            return (
                call.is_error and "not accessible" in call.error.lower(),
                call.error,
            )
        finally:
            probe_client.close()

    with ThreadPoolExecutor(max_workers=6) as pool:
        probe_results = list(pool.map(_foreign_probe, range(6)))
    sc.require("concurrent foreign-company probes all fail closed",
               all(ok for ok, _ in probe_results),
               f"results={probe_results!r}")

    # Same-token create/list/get isolation across two companies.
    primary_customer = make_customer(sc, "multi-primary-customer")
    second_customer_call = sc.call("create second-company customer",
                                   "create_customer", {
        "company_id": second_int,
        "name": sc.fixture("multi-second-customer"),
        "email": email_fixture(sc, "multi-second-customer"),
        "currency_id": str(second_currency),
    })
    second_customer = record_of(second_customer_call).get("id")
    sc.own("customers", second_customer)
    sc.cleanup("delete_customers_by_id",
               {"id": second_customer, "company_id": second_int})
    primary_list = sc.call("primary customer list isolation",
                           "list_all_customers", {"page_size": 0})
    second_list = sc.call("second customer list isolation",
                          "list_all_customers",
                          {"company_id": second_int, "page_size": 0})
    primary_ids = {str(item.get("id")) for item in primary_list.any_records()
                   if isinstance(item, dict)}
    second_ids = {str(item.get("id")) for item in second_list.any_records()
                  if isinstance(item, dict)}
    sc.require("company lists are isolated",
               str(second_customer) in second_ids
               and str(second_customer) not in primary_ids
               and str(primary_customer) in primary_ids
               and str(primary_customer) not in second_ids,
               f"primary={sorted(primary_ids)[:10]} second={sorted(second_ids)[:10]}")
    sc.expect_error("primary read of second-company customer refused",
                    "get_customer_by_id",
                    {"id": second_customer, "company_id": primary_id},
                    contains=("404", "not found", "no query results",
                              "does not exist", "403", "forbidden"))
    sc.expect_error("second-company header cannot read primary customer",
                    "get_customer_by_id",
                    {"id": primary_customer, "company_id": second_int},
                    contains=("404", "not found", "no query results",
                              "does not exist", "403", "forbidden"))

    # Per-company currency precision through resolve_company_currency_id and
    # cached currencies: default-currency expenses convert with each company's
    # own precision; switch back and forth.
    primary_cat = sc.call("create primary expense category",
                          "create_expense_category",
                          {"name": sc.fixture("multi-primary-cat")})
    primary_cat_id = record_of(primary_cat).get("id")
    sc.own("expense_categories", primary_cat_id)
    sc.cleanup("delete_expense_category_by_id", {"id": primary_cat_id})
    second_cat = sc.call("create second expense category",
                         "create_expense_category", {
                             "company_id": second_int,
                             "name": sc.fixture("multi-second-cat"),
                         })
    second_cat_id = record_of(second_cat).get("id")
    sc.own("expense_categories", second_cat_id)
    sc.cleanup("delete_expense_category_by_id",
               {"id": second_cat_id, "company_id": second_int})
    primary_amount = 12.34 if primary_precision == 2 else 12.3456
    second_amount = 12.345 if second_precision == 3 else 12.34
    primary_exp = sc.call("create primary default-currency expense",
                          "create_expense", {
                              "expense_date": today_date(),
                              "expense_category_id": primary_cat_id,
                              "amount": primary_amount,
                              "expense_number": sc.fixture("multi-primary-exp")[:60],
                          })
    primary_exp_id = record_of(primary_exp).get("id")
    sc.own("expenses", primary_exp_id)
    sc.cleanup("delete_expenses_by_id", {"id": primary_exp_id})
    second_exp = sc.call("create second default-currency expense",
                         "create_expense", {
                             "company_id": second_int,
                             "expense_date": today_date(),
                             "expense_category_id": second_cat_id,
                             "amount": second_amount,
                             "expense_number": sc.fixture("multi-second-exp")[:60],
                         })
    second_exp_id = record_of(second_exp).get("id")
    sc.own("expenses", second_exp_id)
    sc.cleanup("delete_expenses_by_id",
               {"id": second_exp_id, "company_id": second_int})
    primary_get = sc.call("get primary expense", "get_expense_by_id",
                          {"id": primary_exp_id})
    second_get = sc.call("get second expense", "get_expense_by_id",
                         {"id": second_exp_id, "company_id": second_int})
    primary_raw = adapter._request(
        "GET", f"/api/v1/expenses/{primary_exp_id}", headers={"company": str(primary_id)}
    )
    second_raw = adapter._request(
        "GET", f"/api/v1/expenses/{second_exp_id}", headers={"company": str(second_int)}
    )
    primary_raw_rec = primary_raw.get("data", primary_raw)
    second_raw_rec = second_raw.get("data", second_raw)
    sc.require("primary default-currency expense uses primary currency+precision",
               int(primary_raw_rec.get("currency_id")) == primary_currency
               and int(primary_raw_rec.get("amount")) == int(round(primary_amount * 10 ** primary_precision))
               and abs(float(primary_get.data.get("amount")) - primary_amount) < 1e-6,
               f"raw={primary_raw_rec.get('amount')!r} display={primary_get.data!r}")
    sc.require("second default-currency expense uses second currency+precision",
               int(second_raw_rec.get("currency_id")) == second_currency
               and int(second_raw_rec.get("amount")) == int(round(second_amount * 10 ** second_precision))
               and abs(float(second_get.data.get("amount")) - second_amount) < 1e-6,
               f"raw={second_raw_rec.get('amount')!r} display={second_get.data!r}")
    boot_primary_after = sc.call("primary bootstrap after money conversion",
                                 "get_bootstrap", {"company_id": primary_id})
    boot_second_after = sc.call("second bootstrap after money conversion",
                                "get_bootstrap", {"company_id": second_int})
    sc.require("company currency state did not leak after switching",
               (boot_primary_after.data.get("current_company_currency") or {}).get("id") == primary_currency
               and (boot_second_after.data.get("current_company_currency") or {}).get("id") == second_currency,
               f"primary={boot_primary_after.data.get('current_company_currency')!r} "
               f"second={boot_second_after.data.get('current_company_currency')!r}")

"""Visibility/ownership/isolation contracts with a disposable tenant company."""

from __future__ import annotations

from ..expect import require
from ..harness import Scenario, scenario
from ._helpers import email_fixture, make_customer, record_of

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

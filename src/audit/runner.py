"""CLI for the InvoiceShelf MCP semantic audit suite (Section 6.8).

Examples:
    python -m src.audit.runner --list-domains
    python -m src.audit.runner --l0
    python -m src.audit.runner --domain documents,isolation
    python -m src.audit.runner --all --report /tmp/invoiceshelf-audit.md --json /tmp/invoiceshelf-audit.json
"""

from __future__ import annotations

import argparse
import importlib
import os
import pkgutil
import platform
import sys
from pathlib import Path

from . import contracts
from .backend import InvoiceShelfAdapter
from .guard import MutationGuard
from .harness import Run
from .mcp_client import AuditClient, token_from_env
from .report import coverage, write_json, write_markdown


def _load_contracts() -> None:
    package_dir = Path(contracts.__file__).parent
    for module in pkgutil.iter_modules([str(package_dir)]):
        if module.name.startswith("_"):
            continue
        importlib.import_module(f"{contracts.__name__}.{module.name}")


def _domains() -> list[str]:
    from .harness import REGISTRY

    return sorted({definition.domain for definition in REGISTRY})


def _parse_domains(values: list[str] | None) -> set[str] | None:
    if not values:
        return None
    domains: set[str] = set()
    for value in values:
        for part in value.split(","):
            part = part.strip()
            if part:
                domains.add(part)
    return domains


def _fingerprint() -> dict[str, str]:
    return {
        "python": platform.python_version(),
        "ALLOW_ALL_AGGREGATE": os.getenv("ALLOW_ALL_AGGREGATE", "false"),
        "IS_STATEFUL": os.getenv("IS_STATEFUL", "false"),
        "MCP_URL": os.getenv("MCP_URL", ""),
        "INVOICESHELF_BASE_URL": os.getenv("INVOICESHELF_BASE_URL", ""),
        "INVOICESHELF_PUBLIC_URL": os.getenv("INVOICESHELF_PUBLIC_URL", ""),
    }


def _residue(run: Run, adapter: InvoiceShelfAdapter) -> None:
    for resource in sorted(adapter.snapshot_before):
        try:
            probe = adapter.live_count_probe(resource)
            run.record(
                "residue", "live_count_probe",
                f"{resource} live-count probe", "", "PASS",
                f"count={probe['count']} walked={probe['walked']}",
            )
        except Exception as exc:
            run.record(
                "residue", "live_count_probe",
                f"{resource} live-count probe", "", "FAIL",
                f"{type(exc).__name__}: {exc}",
            )
    report = adapter.residue(run.run_id, run.deleted_ids)
    for resource in sorted(adapter.snapshot_errors):
        run.record(
            "residue", "snapshot", f"{resource} pre-run snapshot fetched",
            "", "FAIL", adapter.snapshot_errors[resource],
        )
    scan_errors = dict(report["errors"])
    for resource, error in scan_errors.items():
        run.record(
            "residue", "residue_scan", f"{resource} residue scan", "",
            "FAIL", error,
        )
    total_residue = sum(report["counts"].values())
    for resource, count in sorted(report["counts"].items()):
        examples = ", ".join(report.get("examples", {}).get(resource, []))
        run.record(
            "residue", "fixture_scan", f"{resource} fixtures removed", "",
            "PASS" if count == 0 else "FAIL",
            f"{count} record(s) still match {report['prefix']}: {examples}",
        )
    for resource, still in sorted(report.get("deleted_present", {}).items()):
        run.record(
            "residue", "deleted_identifiers",
            f"{resource} deleted fixture identifiers absent", "",
            "FAIL",
            f"deleted identifiers still present: {still}",
        )
    for resource, info in sorted(report.get("preserved", {}).items()):
        missing = report.get("missing_pre_existing", {}).get(resource, [])
        preserved_ok = info["before"] == info["after"] and not missing
        detail = (
            f"before={info['before']} after={info['after']} "
            f"pre_existing={info['pre_existing']} preserved"
        )
        if preserved_ok:
            status = "PASS"
            row_detail = detail
        elif not missing and info["after"] > info["before"]:
            status = "WARN"
            row_detail = f"{detail} (additional non-fixture records observed; inspect)"
        else:
            status = "FAIL"
            row_detail = (
                f"{detail}; missing_pre_existing={missing[:5]}"
            )
        run.record(
            "residue", "snapshot",
            f"{resource} pre-existing records preserved", "",
            status, row_detail,
        )
    deleted_present = report.get("deleted_present") or {}
    missing_pre_existing = report.get("missing_pre_existing") or {}
    if (
        not scan_errors
        and total_residue == 0
        and not deleted_present
        and not missing_pre_existing
    ):
        run.record(
            "residue", "residue_summary",
            "no fixture residue (clean leak scan)", "", "PASS",
            "all created resource types scanned with zero errors and zero matches",
        )
    else:
        run.record(
            "residue", "residue_summary",
            "fixture residue scan incomplete or non-clean", "", "FAIL",
            f"scan_errors={sorted(scan_errors)} residue_counts={report['counts']}",
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="InvoiceShelf MCP semantic audit")
    parser.add_argument("--domain", action="append",
                        help="Domain or comma-separated domains (repeatable)")
    parser.add_argument("--all", action="store_true",
                        help="Run every contract and enforce coverage/residue gates")
    parser.add_argument("--l0", "--schema-only", dest="l0", action="store_true",
                        help="Run only schema/metadata checks; no token or coverage gate")
    parser.add_argument("--list-domains", action="store_true",
                        help="List registered domains and exit")
    parser.add_argument("--url", help="MCP endpoint (default: MCP_URL env)")
    parser.add_argument("--report", default="/tmp/invoiceshelf-mcp-audit.md",
                        help="Markdown report path")
    parser.add_argument("--json", dest="json_path",
                        default="/tmp/invoiceshelf-mcp-audit.json",
                        help="JSON report path")
    parser.add_argument("--quiet", action="store_true",
                        help="Only print the summary")
    parser.add_argument("--no-tenant", action="store_true",
                        help="Do not create a disposable second company/user (explicit opt-out)")
    args = parser.parse_args(argv)

    _load_contracts()
    if args.list_domains:
        for domain in _domains():
            print(domain)
        return 0

    if args.l0:
        domains = {"schema"}
    elif args.all:
        domains = None
    else:
        domains = _parse_domains(args.domain)
        if not domains:
            parser.error("pass --domain <domain>, --all, or --l0")

    token = token_from_env()
    if not token and not args.l0:
        parser.error("set API_KEY before running the live audit")

    if args.no_tenant:
        os.environ["AUDIT_TENANT"] = "false"

    primary = AuditClient(url=args.url, token=token, require_token=not args.l0)
    adapter: InvoiceShelfAdapter | None = None
    warnings: list[str] = []
    clients: dict[str, AuditClient] = {"primary": primary}
    live_tools = primary.tool_names()
    guard = MutationGuard.from_tools(primary.tools())
    run = Run(clients, adapter, domains=domains, guard=guard)

    if args.l0:
        run.tenant_opted_out = os.getenv("AUDIT_TENANT", "true").lower() in (
            "false", "0", "no",
        )
    if not args.l0:
        adapter = InvoiceShelfAdapter(token)
        run.adapter = adapter
        warnings = adapter.preflight(run.run_id, full=bool(args.all or domains))
        guard.observe_snapshot(adapter.snapshot_before)
        run.warnings.extend(warnings)
        primary.company_id = int(adapter.own_company_id) if adapter.own_company_id else None
        if adapter.own_user_id:
            run.allow("primary", "users", adapter.own_user_id)
            run.allow("primary", "companies", adapter.own_company_id)
        if adapter.second_company_id:
            run.allow("primary", "companies", adapter.second_company_id)
        if adapter.multi_company_error:
            run.record(
                "isolation", "multi_company_setup",
                "multi-company fixture setup", "", "FAIL",
                f"multi-company fixture setup failed: {adapter.multi_company_error}",
            )
        for ref_resource, ref_ids in adapter.reference_ids.items():
            for ref_id in ref_ids:
                run.allow("primary", ref_resource, ref_id)
                run.allow("tenant", ref_resource, ref_id)
        if adapter.tenant_error:
            run.record(
                "isolation", "tenant_setup", "disposable tenant setup", "",
                "FAIL",
                f"disposable tenant setup failed (fail-closed): {adapter.tenant_error}",
            )
        if adapter.tenant:
            clients["tenant"] = AuditClient(
                url=args.url, token=adapter.tenant_token
            )
            user_id = adapter.tenant.get("user_id", "")
            company_id = adapter.tenant.get("company_id", "")
            clients["tenant"].company_id = int(company_id) if company_id else None
            run.allow("tenant", "users", user_id)
            run.allow("tenant", "companies", company_id)
            run.tenant = {
                "created": bool(adapter.tenant.get("created")),
                "user_id_prefix": str(user_id)[:4],
                "company_id_prefix": str(company_id)[:4],
            }
        if os.getenv("AUDIT_TENANT", "true").lower() in ("false", "0", "no"):
            run.tenant_opted_out = True

    if not args.quiet:
        print(f"Audit {run.run_id} against {primary.url}", file=sys.stderr)
        print(f"Live tools: {len(live_tools)}", file=sys.stderr)
        for warning in warnings:
            print(f"WARN {warning}", file=sys.stderr)

    run.run()

    if args.all or (domains is not None and "projection" in domains):
        from .gate_enumeration import run_gate_enumeration
        run_gate_enumeration(run, full_run=bool(args.all))

    teardown_errors: list[str] = []
    if adapter is not None:
        multi_errors = adapter.teardown_multi_company()
        if multi_errors:
            for error in multi_errors:
                run.record("residue", "multi_company_teardown",
                           "multi-company fixture cleanup", "", "FAIL", error)
            teardown_errors.extend(multi_errors)
        had_tenant_info = bool(run.tenant)
        had_partial_resources = bool(
            adapter._cleanup_handles or adapter._partial_tenant or adapter.tenant_token
        )
        teardown_errors = adapter.teardown_tenant()
        if teardown_errors:
            for error in teardown_errors:
                run.record("residue", "tenant_teardown", "audit tenant cleanup",
                           "", "FAIL", error)
            run.record(
                "residue", "tenant_teardown", "disposable tenant teardown failed",
                "", "FAIL", "; ".join(teardown_errors),
            )
        elif had_tenant_info or had_partial_resources:
            if adapter.tenant is None:
                detail = (
                    "disposable tenant removed and verified absent"
                    if not adapter.tenant_error
                    else "partial tenant resources cleaned up and verified absent"
                )
                run.record("residue", "tenant_teardown",
                           "disposable tenant removed", "", "PASS", detail)
                run.tenant = {}
            else:
                run.record("residue", "tenant_teardown",
                           "disposable tenant removed", "", "FAIL",
                           "tenant state still present after teardown")
        elif adapter.tenant_error:
            run.record(
                "residue", "tenant_teardown", "disposable tenant cleanup",
                "", "SKIP",
                "disposable tenant setup failed before resource creation "
                "(fail-closed; see isolation tenant_setup FAIL)",
            )
        elif run.tenant_opted_out:
            run.record(
                "residue", "tenant_teardown", "disposable tenant disabled",
                "", "SKIP", "AUDIT_TENANT=false explicit opt-out (--no-tenant)",
            )

    if args.all and adapter is not None:
        _residue(run, adapter)

    metadata = {
        "multi_company": {
            "second_company_id_prefix": (
                adapter.second_company_id[:4]
                if adapter is not None and adapter.second_company_id else ""
            ),
            "second_currency_id": (
                adapter.second_company_currency_id
                if adapter is not None else None
            ),
            "second_currency_precision": (
                adapter.second_company_currency_precision
                if adapter is not None else None
            ),
        },
        "identity": {
            "role": "admin" if (adapter and adapter.is_admin) else "user",
            "user_id_prefix": (adapter.own_user_id[:4] if adapter else ""),
            "company_id_prefix": (adapter.own_company_id[:4] if adapter else ""),
        } if adapter else {},
        "tenant": run.tenant,
        "fingerprint": _fingerprint(),
        "notes": [
            "Direct backend REST is used only for independent truth checks, pre/post "
            "snapshots, disposable tenant setup/teardown, residue scans, and cleanup.",
            "InvoiceShelf numeric IDs are globally unique per resource table and the API "
            "has no nested parent containers, so the guard scopes ownership by resource "
            "type with an empty container (module/empty container; container coverage is "
            "not claimed). Cross-resource numeric IDs are still refused by resource type.",
            "InvoiceShelf exposes fixed field-title keys only and no distinct field-ID "
            "link metadata: title-key mapping is populated from the live tool schema, "
            "field-ID-keyed link mapping is absent/not claimed, and LinkFieldMap "
            "field-ID alias registration is self-tested.",
            "No InvoiceShelf MCP tool exposes JSON-string payload parameters "
            "(filters_json/filter_json/fields_json/records_json); JSON numeric ID-like "
            "scalars are classified equally to their string form and the JSON alias "
            "path is self-tested.",
            "All MCP deletes physically remove records except repeat delete on "
            "delete_recurring_invoices_by_id which succeeds/no-ops; no unavoidable "
            "residue exists on this backend.",
            "PUBLIC_URL verification covers server-owned URL-typed fields "
            "(invoice_pdf_url, estimate_pdf_url, payment_pdf_url, search paginator "
            "URLs), origin-boundary anchored free-text rewriting (invoice notes), "
            "untouched external URL-typed fields (config.base_url from "
            "https://invoiceshelf.com and lookalike hosts), and real PUBLIC_URL-unset "
            "fallback values using INVOICESHELF_BASE_URL. Host/X-Forwarded-* header "
            "forwarding is used in addition to anchored response rewriting.",
            "External capabilities: send_invoice/send_estimate/send_payment are "
            "exercised for their MCP/backend success responses but SMTP delivery is "
            "not verified (no mail sink); list_supported_currencies success requires an "
            "external provider API key and is an explicit reasoned SKIP while its error "
            "contract is asserted live.",
            "Pydantic model parameters (InvoiceLineItem, TaxItem, CustomFieldItem, "
            "CustomerAddress, RoleAbility) are last-resort list/object inputs whose "
            "fields and full examples are documented in the owning tool docstrings.",
            "Tenant isolation uses a disposable company/user created and torn down via "
            "backend REST; setup failure is fail-closed FAIL (never silent SKIP) unless "
            "explicitly opted out with --no-tenant/AUDIT_TENANT=false.",
            "Multi-company scoping: every company-scoped tool sends the selected "
            "company header; currency/bootstrap caches are keyed by "
            "(api_key, company_id); missing company_id without "
            "INVOICESHELF_DEFAULT_COMPANY_ID returns a tool error before any backend "
            "call (schema-optional + runtime-required per spec v2.34), and "
            "inaccessible company ids are refused by the client membership guard "
            "which awaits in-flight validation (no concurrency bypass) and propagates "
            "guard/bootstrap errors without negative caching; "
            "get_company_roles_by_id refuses foreign ids with a tool error. A second "
            "company with a distinct default currency precision exercises same-token "
            "isolation and per-company money conversion.",
            "Partial updates: PUT tools read the raw record with convert_money=False, "
            "preserve all editable fields in raw minor units, overlay converted "
            "supplied changes, and reject currency changes without explicit monetary "
            "value + exchange_rate. Backend-derived currency tools (payment, invoice, "
            "estimate, recurring_invoice) reject explicit currency_id changes with a "
            "clear tool error and zero PUT calls (currency follows the customer); "
            "update_customer may change currency without amount/exchange_rate. "
            "GET-to-PUT race (no PATCH/optimistic lock) is a residual backend "
            "limitation.",
        ],
    }
    write_markdown(run, live_tools, args.report, metadata,
                   sorted(domains) if domains else None)
    write_json(run, live_tools, args.json_path, metadata)

    from .report import summarize
    summary = summarize(run)
    total_pass = sum(row["PASS"] for row in summary.values())
    total_fail = sum(row["FAIL"] for row in summary.values())
    total_skip = sum(row["SKIP"] for row in summary.values())
    total_warn = sum(row["WARN"] for row in summary.values())
    cov = coverage(run, live_tools)

    print("")
    print("| Domain | PASS | FAIL | SKIP | WARN |")
    print("|---|---:|---:|---:|---:|")
    for domain in sorted(summary):
        row = summary[domain]
        print(f"| {domain} | {row['PASS']} | {row['FAIL']} | "
              f"{row['SKIP']} | {row['WARN']} |")
    print(f"| Total | {total_pass} | {total_fail} | {total_skip} | {total_warn} |")
    print("")
    if not args.l0:
        print(f"Coverage: {cov['declared']}/{cov['live']} tools declared, "
              f"{cov['called']} called, {cov['skipped']} explicitly skipped")
        if cov["missing_contracts"]:
            print(f"Missing contracts: {len(cov['missing_contracts'])}")
            for name in cov["missing_contracts"]:
                print(f"  - {name}")
        if cov["unknown_contract_tools"]:
            print(f"Unknown contract tools: {cov['unknown_contract_tools']}")
        if cov["uncalled"]:
            print(f"Declared but not called: {len(cov['uncalled'])}")
            for name in cov["uncalled"]:
                print(f"  - {name}")
        if cov["unexercised_nested"]:
            print(f"Nested parameters never exercised: "
                  f"{len(cov['unexercised_nested'])}")
            for name in cov["unexercised_nested"][:30]:
                print(f"  - {name}")
    print(f"Report: {args.report}")
    print(f"JSON:   {args.json_path}")

    coverage_failure = bool(cov["unknown_contract_tools"]) if not args.l0 else False
    if args.all and (cov["missing_contracts"] or cov["uncalled"]
                     or cov["unexercised_nested"]):
        coverage_failure = True
    primary.close()
    for client in clients.values():
        if client is not primary:
            client.close()
    if adapter is not None:
        adapter.close()
    return 1 if (total_fail or coverage_failure or teardown_errors) else 0


if __name__ == "__main__":
    raise SystemExit(main())

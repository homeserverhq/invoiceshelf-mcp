"""PUBLIC_URL rewriting, external URL inventory and fallback contracts (3L)."""

from __future__ import annotations

import os
import re

from ..expect import require
from ..harness import Scenario, scenario
from ._helpers import (
    make_customer,
    make_estimate,
    make_invoice,
    make_payment,
    record_of,
)

URL_TOOLS = [
    "create_customer", "get_customer_by_id", "create_invoice",
    "update_invoice", "get_invoice_by_id", "create_estimate",
    "get_estimate_by_id", "create_payment", "get_payment_by_id",
    "search_customers_and_users", "get_bootstrap", "get_dashboard",
]


@scenario("urls", "public_url_rewriting_and_fallback", tools=URL_TOOLS)
def public_url_rewriting_and_fallback(sc: Scenario) -> None:
    base = (os.getenv("INVOICESHELF_BASE_URL") or "").strip().rstrip("/")
    public = (os.getenv("INVOICESHELF_PUBLIC_URL") or "").strip().rstrip("/")
    origin = public or base
    sc.check("base and effective public origin configured",
             lambda: (
                 require(base.startswith(("http://", "https://")),
                         f"invalid INVOICESHELF_BASE_URL={base!r}"),
                 require(origin.startswith(("http://", "https://")),
                         f"invalid effective origin={origin!r}"),
             ))
    lookalike = f"{base}.evil.example/path"
    notes_text = f"internal {base}/probe lookalike {lookalike} exact {base}"
    expected_notes = f"internal {origin}/probe lookalike {lookalike} exact {origin}"
    customer = make_customer(
        sc, "url-customer",
        website=lookalike,
    )
    customer_full = sc.call("get url customer full", "get_customer_by_id",
                            {"id": customer, "include_all_fields": True})
    sc.check("external lookalike URL-typed website field untouched",
             lambda: require(
                 record_of(customer_full).get("website") == lookalike,
                 f"website was rewritten: {record_of(customer_full).get('website')!r}"))

    invoice = make_invoice(sc, customer, "url-invoice", notes=notes_text)
    invoice_full = sc.call("get url invoice full", "get_invoice_by_id",
                           {"id": invoice, "include_all_fields": True})
    inv_record = record_of(invoice_full)
    sc.check("server-owned internal free-text URL rewritten at boundary once",
             lambda: require(
                 inv_record.get("notes") == expected_notes,
                 f"notes={inv_record.get('notes')!r} expected={expected_notes!r}"))
    sc.check("external lookalike host in free text untouched",
             lambda: require(
                 lookalike in str(inv_record.get("notes") or "")
                 and (
                     origin == base
                     or f"{origin}.evil.example/path" not in str(inv_record.get("notes") or "")
                 ),
                 f"lookalike altered: {inv_record.get('notes')!r}"))
    pdf_url = str(inv_record.get("invoice_pdf_url") or "")
    sc.check("URL-typed invoice_pdf_url uses effective public origin",
             lambda: require(
                 pdf_url.startswith(origin + "/invoices/pdf/")
                 and not pdf_url.startswith(origin + "/" + origin),
                 f"invoice_pdf_url={pdf_url!r} origin={origin!r}"))
    if public and public != base:
        sc.check("invoice_pdf_url does not leak internal origin",
                 lambda: require(base not in pdf_url,
                                 f"internal origin leaked: {pdf_url!r}"))
    else:
        sc.check("PUBLIC_URL-unset fallback keeps base origin in invoice_pdf_url",
                 lambda: require(
                     public == "" and pdf_url.startswith(base + "/invoices/pdf/"),
                     f"fallback invoice_pdf_url={pdf_url!r} base={base!r}"))

    estimate = make_estimate(sc, customer, "url-estimate")
    estimate_full = sc.call("get url estimate full", "get_estimate_by_id",
                            {"id": estimate, "include_all_fields": True})
    est_pdf = str(record_of(estimate_full).get("estimate_pdf_url") or "")
    sc.check("URL-typed estimate_pdf_url uses effective public origin",
             lambda: require(
                 est_pdf.startswith(origin + "/estimates/pdf/"),
                 f"estimate_pdf_url={est_pdf!r} origin={origin!r}"))
    if public and public != base:
        sc.check("estimate_pdf_url does not leak internal origin",
                 lambda: require(base not in est_pdf,
                                 f"internal origin leaked: {est_pdf!r}"))
    else:
        sc.check("PUBLIC_URL-unset fallback keeps base origin in estimate_pdf_url",
                 lambda: require(est_pdf.startswith(base + "/estimates/pdf/"),
                                 f"fallback estimate_pdf_url={est_pdf!r}"))

    payment = make_payment(sc, customer, "url-payment")
    payment_full = sc.call("get url payment full", "get_payment_by_id",
                           {"id": payment, "include_all_fields": True})
    pay_pdf = str(record_of(payment_full).get("payment_pdf_url") or "")
    sc.check("URL-typed payment_pdf_url uses effective public origin",
             lambda: require(
                 pay_pdf.startswith(origin + "/payments/pdf/"),
                 f"payment_pdf_url={pay_pdf!r} origin={origin!r}"))
    if public and public != base:
        sc.check("payment_pdf_url does not leak internal origin",
                 lambda: require(base not in pay_pdf,
                                 f"internal origin leaked: {pay_pdf!r}"))
    else:
        sc.check("PUBLIC_URL-unset fallback keeps base origin in payment_pdf_url",
                 lambda: require(pay_pdf.startswith(base + "/payments/pdf/"),
                                 f"fallback payment_pdf_url={pay_pdf!r}"))

    search = sc.call("search customers public paginator",
                     "search_customers_and_users",
                     {"search": sc.fixture("url-customer")})
    customers = (search.data or {}).get("customers") if isinstance(search.data, dict) else None
    first_url = str((customers or {}).get("first_page_url") or "") if isinstance(customers, dict) else ""
    sc.check("server-owned search paginator URL uses effective public origin",
             lambda: require(
                 first_url.startswith(origin + "/api/v1/search"),
                 f"first_page_url={first_url!r} origin={origin!r}"))
    if public and public != base:
        sc.check("search paginator URL does not leak internal origin",
                 lambda: require(base not in first_url,
                                 f"internal origin leaked: {first_url!r}"))
    else:
        sc.check("PUBLIC_URL-unset fallback keeps base origin in paginator URL",
                 lambda: require(first_url.startswith(base + "/api/v1/search"),
                                 f"fallback first_page_url={first_url!r}"))

    boot = sc.call("bootstrap external config URL untouched", "get_bootstrap", {})
    config = (boot.data or {}).get("config") if isinstance(boot.data, dict) else {}
    external_base = str((config or {}).get("base_url") or "") if isinstance(config, dict) else ""
    sc.check("external URL-typed config.base_url is left untouched",
             lambda: require(
                 external_base == "https://invoiceshelf.com"
                 and origin not in external_base,
                 f"config.base_url={external_base!r} origin={origin!r}"))

    dashboard = sc.call("dashboard no leaked internal origin", "get_dashboard", {})
    internal_boundary = re.compile(
        re.escape(base) + r"(?=$|[/?#\"'\s<])"
    )

    def _dashboard_clean() -> None:
        blob = str(dashboard.data)
        match = internal_boundary.search(blob)
        require(
            not (public and public != base) or match is None,
            f"dashboard leaked internal origin {base!r}: context={blob[max(0, (match.start() if match else 0) - 80):(match.start() if match else 0) + 160]!r}",
        )

    sc.check("dashboard response contains no leaked internal origin when public set",
             _dashboard_clean)
    sc.call("update invoice public URL probe", "update_invoice",
            {"id": invoice, "notes": notes_text})
    if public and public != base:
        sc.check("configured PUBLIC_URL differs from base and is actually used",
                 lambda: require(public != base and origin == public,
                                 f"public={public!r} base={base!r}"))
    else:
        sc.check("PUBLIC_URL unset fallback asserts actual base-origin values",
                 lambda: require(
                     public == "" and origin == base
                     and inv_record.get("notes") == expected_notes
                     and pdf_url.startswith(base + "/"),
                     f"fallback values incorrect: notes={inv_record.get('notes')!r} "
                     f"pdf={pdf_url!r}"))

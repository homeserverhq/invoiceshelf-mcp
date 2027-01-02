"""Schema/metadata-only contract checks (Section 6.8 A/D9) — no token needed."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

from ..expect import require
from ..harness import Scenario, scenario

EXPECTED_TOOL_COUNT = 109
INCLUDE_DOC = "Default False (common fields only). Set True for all fields."
ACCESS_LEVELS = {"basic", "primary", "advanced"}
DATETIME_HINT = "ISO 8601 format (2026-06-22T15:00:00-04:00)."
DATE_HINT = "ISO 8601 date format (2026-06-22)."
EXTERNAL_TOOLS = {
    "get_exchange_rate",
    "list_supported_currencies",
    "send_invoice",
    "send_estimate",
    "send_payment",
}
DELETE_REPEAT_NOOP = {"delete_recurring_invoices_by_id"}
DATETIME_PARAMS = {"invoice_date", "starts_at"}
DATE_ONLY_PARAMS = {
    "due_date", "estimate_date", "expiry_date", "expense_date",
    "payment_date", "limit_date",
}
READONLY_RECORD_PREFIXES = ("list_all_",)
READONLY_RECORD_EXACT = {
    "search_customers_and_users",
    "search_users",
    "get_current_company",
    "get_company_roles_by_id",
    "get_current_user_roles",
    "get_customer_roles_by_id",
    "get_customer_stats",
}


def _props(tool: dict[str, Any]) -> dict[str, Any]:
    return (tool.get("inputSchema") or {}).get("properties") or {}


def _all_properties(spec: Any) -> list[tuple[str, dict[str, Any]]]:
    found: list[tuple[str, dict[str, Any]]] = []
    if not isinstance(spec, dict):
        return found
    if isinstance(spec.get("properties"), dict):
        for name, prop in spec["properties"].items():
            if isinstance(prop, dict):
                found.append((name, prop))
                found.extend(_all_properties(prop))
    if isinstance(spec.get("items"), dict):
        found.extend(_all_properties(spec["items"]))
    for variant in spec.get("anyOf") or []:
        found.extend(_all_properties(variant))
    return found


def _is_read_only(name: str) -> bool:
    return name.startswith(("get_", "list_", "search_", "check_"))


def _formal_title(name: str) -> str:
    return " ".join(part.capitalize() for part in name.split("_"))


def _include_all_docstring_problems(by_name: dict[str, Any]) -> list[str]:
    source_path = Path(__file__).resolve().parents[2] / "main.py"
    try:
        tree = ast.parse(source_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [f"could not read tool source docstrings: {type(exc).__name__}: {exc}"]
    functions: dict[str, ast.AST] = {}
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        is_tool = False
        for decorator in node.decorator_list:
            target = decorator.func if isinstance(decorator, ast.Call) else decorator
            text = ast.unparse(target)
            if text.endswith("mcp.tool"):
                is_tool = True
                break
        if is_tool:
            functions[node.name] = node
    problems: list[str] = []
    expected_line = f"include_all_fields: {INCLUDE_DOC}"
    missing_functions = sorted(set(by_name) - set(functions))
    if missing_functions:
        problems.append(f"tool functions missing from src/main.py: {missing_functions}")
    for name in sorted(by_name):
        node = functions.get(name)
        if node is None:
            continue
        doc = ast.get_docstring(node) or ""
        lines = [line.strip() for line in doc.splitlines()
                 if line.strip().startswith("include_all_fields:")]
        exposes = "include_all_fields" in _props(by_name[name])
        if exposes:
            if lines != [expected_line]:
                problems.append(
                    f"{name}: include_all_fields docstring line(s) {lines!r} != "
                    f"{[expected_line]!r}"
                )
        elif lines:
            problems.append(
                f"{name}: non-exposing tool must not document include_all_fields "
                f"(found {lines!r})"
            )
    return problems


@scenario("schema", "metadata_checks", tools=[])
def metadata_checks(sc: Scenario) -> None:
    tools = sc.run.client.tools()
    by_name = {str(t.get("name") or ""): t for t in tools}
    names = sorted(by_name)

    def check(label: str, ok: bool, detail: str = "") -> None:
        sc._record(label, "", "PASS" if ok else "FAIL", detail)

    check("tool count is 109", len(tools) == EXPECTED_TOOL_COUNT, f"found {len(tools)}")
    check("tool names unique", len(names) == len(tools), "duplicate names found")
    check(
        "tool names snake_case",
        all(re.fullmatch(r"[a-z][a-z0-9_]*", n) for n in names),
        f"invalid: {[n for n in names if not re.fullmatch(r'[a-z][a-z0-9_]*', n)]}",
    )
    check(
        "all tools have descriptions",
        all(str(t.get("description") or "").strip() for t in tools),
        f"missing: {[n for n, t in by_name.items() if not str(t.get('description') or '').strip()]}",
    )
    check(
        "all input schemas are objects",
        all((t.get("inputSchema") or {}).get("type") == "object" for t in tools),
        "",
    )

    missing_param_desc: list[str] = []
    for name, tool in by_name.items():
        schema = tool.get("inputSchema") or {}
        props = schema.get("properties") or {}
        if "ctx" in props:
            missing_param_desc.append(f"{name}.ctx:leaked")
        for prop_name, prop in _all_properties(schema):
            if not str(prop.get("description") or "").strip():
                missing_param_desc.append(f"{name}.{prop_name}")
    check("all parameters have schema descriptions", not missing_param_desc,
          f"missing: {missing_param_desc[:30]}")

    missing_ann: list[str] = []
    bad_titles: list[str] = []
    bad_tags: list[str] = []
    for name, tool in by_name.items():
        ann = tool.get("annotations") or {}
        required = ("title", "readOnlyHint", "destructiveHint",
                    "idempotentHint", "openWorldHint")
        missing = [k for k in required if k not in ann or ann[k] is None]
        if missing:
            missing_ann.append(f"{name}:{missing}")
        elif not isinstance(ann.get("title"), str) or not ann["title"].strip():
            missing_ann.append(f"{name}:empty-title")
        else:
            expected = name.replace("_", " ").strip().lower()
            if re.sub(r"\s+", " ", ann["title"]).strip().lower() != expected:
                bad_titles.append(f"{name}:{ann['title']}")
        tags = ((tool.get("_meta") or {}).get("fastmcp") or {}).get("tags") or []
        if (
            len(tags) != 2
            or sum(1 for tag in tags if tag in ACCESS_LEVELS) != 1
            or "invoiceshelf" not in tags
        ):
            bad_tags.append(f"{name}:{tags}")
    check("all annotations have five fields", not missing_ann,
          f"issues: {missing_ann[:30]}")
    check("annotation titles are formal tool names", not bad_titles,
          f"issues: {bad_titles[:20]}")
    check("tags are exactly access-level + invoiceshelf", not bad_tags,
          f"issues: {bad_tags[:20]}")

    conflicts: list[str] = []
    for name, tool in by_name.items():
        ann = tool.get("annotations") or {}
        read_expected = _is_read_only(name)
        if ann.get("readOnlyHint") is not read_expected:
            conflicts.append(f"{name}:readOnlyHint={ann.get('readOnlyHint')} expected {read_expected}")
        if name.startswith("delete_"):
            if ann.get("destructiveHint") is not True:
                conflicts.append(f"{name}:destructive")
            expected_idem = name in DELETE_REPEAT_NOOP
            if ann.get("idempotentHint") is not expected_idem:
                conflicts.append(f"{name}:idempotentHint={ann.get('idempotentHint')} expected {expected_idem}")
        else:
            if ann.get("destructiveHint") is not False:
                conflicts.append(f"{name}:destructive")
        if name.startswith("create_") and ann.get("idempotentHint") is not False:
            conflicts.append(f"{name}:create-idempotent")
        if name.startswith("update_") and ann.get("idempotentHint") is not True:
            conflicts.append(f"{name}:update-idempotent")
        expected_open = name in EXTERNAL_TOOLS
        if ann.get("openWorldHint") is not expected_open:
            conflicts.append(f"{name}:openWorldHint={ann.get('openWorldHint')} expected {expected_open}")
        if ann.get("openWorldHint") is True:
            desc = str(tool.get("description") or "")
            if not re.search(r"(?i)\b(external|outbound|smtp|mailer|third[- ]party)\b", desc):
                conflicts.append(f"{name}:openworld-reason-missing")
    check("annotation safety hints consistent", not conflicts,
          f"conflicts: {conflicts[:40]}")

    bad_dates: list[str] = []
    for name, tool in by_name.items():
        for prop_name, prop in _all_properties(tool.get("inputSchema") or {}):
            desc = str(prop.get("description") or "").strip()
            if prop_name in DATETIME_PARAMS:
                if not desc.startswith(DATETIME_HINT):
                    bad_dates.append(f"{name}.{prop_name}:expected leading {DATETIME_HINT!r} got {desc[:120]!r}")
            elif prop_name in DATE_ONLY_PARAMS:
                if not desc.startswith(DATE_HINT):
                    bad_dates.append(f"{name}.{prop_name}:expected leading {DATE_HINT!r} got {desc[:120]!r}")
            elif "ISO 8601" in desc and not (
                desc.startswith(DATETIME_HINT) or desc.startswith(DATE_HINT)
            ):
                bad_dates.append(f"{name}.{prop_name}:noncanonical ISO hint {desc[:120]!r}")
    check("canonical datetime/date-only hints on schema", not bad_dates,
          f"bad: {bad_dates[:20]}")
    sc.skip("duration class params", "",
            "InvoiceShelf exposes no ISO 8601 duration string parameters")

    bad_pagination: list[str] = []
    for name, tool in by_name.items():
        props = _props(tool)
        if "page" in props:
            spec = props["page"]
            if spec.get("type") != "integer" or spec.get("default") != 0:
                bad_pagination.append(f"{name}.page:type/default")
            desc = str(spec.get("description") or "")
            if ">= 0" not in desc and "0 uses" not in desc:
                bad_pagination.append(f"{name}.page:description")
        if "page_size" in props:
            spec = props["page_size"]
            if spec.get("type") != "integer" or spec.get("default") != 10:
                bad_pagination.append(f"{name}.page_size:type/default")
            desc = str(spec.get("description") or "")
            if "0 returns all" not in desc or "500" not in desc:
                bad_pagination.append(f"{name}.page_size:description")
    check("pagination fields are typed integers with sensible defaults",
          not bad_pagination, f"bad: {bad_pagination}")

    bad_include: list[str] = []
    include_tools = 0
    missing_readonly_include: list[str] = []
    mutating_include: list[str] = []
    for name, tool in by_name.items():
        props = _props(tool)
        ann = tool.get("annotations") or {}
        exposes = "include_all_fields" in props
        if exposes:
            include_tools += 1
            spec = props["include_all_fields"]
            if spec.get("type") != "boolean" or spec.get("default") is not False:
                bad_include.append(f"{name}:type/default")
            if str(spec.get("description") or "").strip() != INCLUDE_DOC:
                bad_include.append(f"{name}:description={spec.get('description')!r}")
            if ann.get("readOnlyHint") is False:
                mutating_include.append(name)
        else:
            if (
                name.startswith(READONLY_RECORD_PREFIXES)
                or name in READONLY_RECORD_EXACT
                or (name.startswith("get_") and name.endswith("_by_id"))
            ):
                missing_readonly_include.append(name)
    check("include_all_fields schema description is exact", not bad_include,
          f"bad: {bad_include[:20]}")
    check("read-only record tools expose include_all_fields",
          not missing_readonly_include,
          f"missing: {missing_readonly_include[:30]}")
    check("mutating tools do not expose include_all_fields",
          not mutating_include, f"mutating: {mutating_include}")
    check("include_all_fields schema present on tools", include_tools > 0,
          f"include_tools={include_tools}")

    problems = _include_all_docstring_problems(by_name)
    check("include_all_fields docstring wording is exact (source AST)",
          not problems, f"problems: {problems[:20]}")

    # Spec v2.34: company_id is schema-optional + runtime-required unless
    # INVOICESHELF_DEFAULT_COMPANY_ID is set; only get_company_roles_by_id owns
    # a statically required company_id argument.
    exempt_company = {"check_server_status", "list_all_companies"}
    missing_company: list[str] = []
    bad_company_desc: list[str] = []
    for name, tool in by_name.items():
        props = _props(tool)
        if name in exempt_company:
            if "company_id" in props:
                bad_company_desc.append(f"{name}:exempt-exposes-company_id")
            continue
        if "company_id" not in props:
            missing_company.append(name)
            continue
        desc = str((props.get("company_id") or {}).get("description") or "").strip()
        if not desc:
            bad_company_desc.append(f"{name}:missing-description")
    check("every company-scoped tool exposes company_id in schema "
          "(schema-optional; runtime-required unless default env)",
          not missing_company, f"missing: {missing_company[:30]}")
    check("company_id schema carries a clear description",
          not bad_company_desc, f"bad: {bad_company_desc[:30]}")
    roles_schema = by_name.get("get_company_roles_by_id", {}).get("inputSchema") or {}
    check("get_company_roles_by_id special-case requires its own company_id",
          "company_id" in set(roles_schema.get("required") or []),
          f"required={roles_schema.get('required')}")

    targetless: list[str] = []
    for name, tool in by_name.items():
        if not (
            name.startswith(("update_", "delete_", "send_", "clone_",
                             "change_", "convert_", "duplicate_"))
        ):
            continue
        schema = tool.get("inputSchema") or {}
        required = set(schema.get("required") or [])
        if "id" not in required:
            targetless.append(f"{name}:{sorted(required)}")
    check("update/delete/mutating-by-id tools require id",
          not targetless, f"targetless: {targetless[:20]}")

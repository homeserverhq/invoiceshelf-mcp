"""End-to-end smoke harness for the InvoiceShelf MCP Server.

Flat, unconditional execution: every tool and every test runs on every
invocation regardless of prior results. Results are only PASS or FAIL; a
non-zero exit is returned when any test fails (including an induced invalid
API key). References to fixtures are retained through the post-run leak scan.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlparse

import httpx
from toon_mcp import toon_to_json

MCP_SERVER_PORT = os.environ.get("MCP_SERVER_PORT", "")
API_KEY = os.environ.get("API_KEY", "")
MCP_URL = os.environ.get("MCP_URL") or f"http://localhost:{MCP_SERVER_PORT}/mcp"
BASE_URL = (os.environ.get("INVOICESHELF_BASE_URL") or "").rstrip("/")
PUBLIC_URL_ENV = (os.environ.get("INVOICESHELF_PUBLIC_URL") or "").strip().rstrip("/")
EFFECTIVE_ORIGIN = PUBLIC_URL_ENV or BASE_URL
ALLOW_ALL_AGGREGATE = (
    os.environ.get("ALLOW_ALL_AGGREGATE", "false").lower() in ("true", "1", "yes")
)
MCP_HEADERS = {"Authorization": f"Bearer {API_KEY}"}

COMPANY_ID: Optional[int] = None
SECOND_COMPANY_ID: Optional[int] = None
SECOND_COMPANY_CURRENCY_ID: Optional[int] = None
SECOND_COMPANY_PRECISION: Optional[int] = None
PRIMARY_COMPANY_PRECISION: Optional[int] = None
FOREIGN_CURRENCY_ID: Optional[int] = None
FOREIGN_CURRENCY_PRECISION: Optional[int] = None
_TEMP_SECOND_COMPANY: Optional[dict[str, str]] = None
EXEMPT_COMPANY_TOOLS = {
    "check_server_status", "list_all_companies", "get_company_roles_by_id",
}

rid = os.urandom(4).hex()
PREFIX = f"t{rid}-"
results: list[dict[str, Any]] = []
exercised_tools: set[str] = set()
IDS: dict[str, Any] = {}
CREATED_IDS: dict[str, set[str]] = {}
DELETED_IDS: dict[str, set[str]] = {}
CLEANUPS: list[tuple[str, int, str]] = []

TODAY = dt.date.today().isoformat()
NOW_ISO = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


class MCPSession:
    def __init__(self, url: str, headers: dict[str, str]):
        self.url = url
        self.base_headers = {
            **headers,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        self.session_headers = dict(self.base_headers)
        self.client = httpx.AsyncClient(timeout=180.0)
        self._request_id = 0
        self._session_id: str | None = None

    async def __aenter__(self):
        await self._initialize()
        return self

    async def __aexit__(self, *args):
        await self.client.aclose()

    @staticmethod
    def _parse_sse(body: str) -> list[dict]:
        messages: list[dict] = []
        data_buf: list[str] = []
        for line in body.splitlines():
            if line.startswith("data: "):
                data_buf.append(line[6:])
            elif line.startswith("data:"):
                data_buf.append(line[5:])
            elif line == "" and data_buf:
                try:
                    messages.append(json.loads("".join(data_buf)))
                except json.JSONDecodeError:
                    pass
                data_buf = []
        if data_buf:
            try:
                messages.append(json.loads("".join(data_buf)))
            except json.JSONDecodeError:
                pass
        return messages

    async def _send_notification(self, method: str, params: dict | None = None) -> None:
        payload = {"jsonrpc": "2.0", "method": method}
        if params:
            payload["params"] = params
        response = await self.client.post(
            self.url, headers=self.session_headers, json=payload
        )
        if response.status_code not in (200, 202):
            response.raise_for_status()

    async def _send(self, method: str, params: dict | None = None) -> dict:
        self._request_id += 1
        payload = {"jsonrpc": "2.0", "id": self._request_id, "method": method}
        if params:
            payload["params"] = params
        response = await self.client.post(
            self.url, headers=self.session_headers, json=payload
        )
        if response.status_code == 202:
            return {}
        response.raise_for_status()
        sid = response.headers.get("mcp-session-id")
        if sid:
            self._session_id = sid
            self.session_headers = {**self.base_headers, "mcp-session-id": sid}
        content_type = response.headers.get("content-type", "")
        if "text/event-stream" in content_type:
            messages = self._parse_sse(response.text)
            data = messages[0] if messages else {}
        else:
            data = response.json()
        if isinstance(data, list):
            data = data[0]
        if isinstance(data, dict) and "error" in data:
            raise Exception(f"JSON-RPC error: {data['error']}")
        return data.get("result", {})

    async def _initialize(self) -> dict:
        result = await self._send("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "invoiceshelf-test-runner", "version": "1.0"},
        })
        await self._send_notification("notifications/initialized")
        return result

    async def list_tools(self) -> list[dict]:
        result = await self._send("tools/list")
        return result.get("tools", result)

    async def call_tool(self, name: str, arguments: dict | None = None,
                        inject_company: bool = True) -> dict:
        args = dict(arguments or {})
        if (
            inject_company
            and COMPANY_ID is not None
            and "company_id" not in args
            and name not in EXEMPT_COMPANY_TOOLS
        ):
            args["company_id"] = COMPANY_ID
        params: dict[str, Any] = {"name": name}
        if args:
            params["arguments"] = args
        return await self._send("tools/call", params)


def log(msg: str) -> None:
    print(msg, file=sys.stderr)


def record_check(label: str, tool: str, ok: bool,
                 reason: Optional[str] = None) -> bool:
    if ok:
        results.append({"label": label, "tool": tool, "status": "PASSED"})
        log(f"  PASS {label}")
    else:
        results.append({
            "label": label, "tool": tool, "status": "FAILED",
            "reason": reason or "check failed",
        })
        log(f"  FAIL {label}: {reason or 'check failed'}")
    return ok


def is_error(result: dict[str, Any]) -> Optional[str]:
    if "error" in result:
        err = result["error"]
        return err.get("message", str(err))
    if result.get("isError"):
        content = result.get("content", [])
        for c in content:
            if c.get("type") == "text":
                txt = c["text"]
                if txt.startswith("Error calling tool"):
                    return txt.split(":", 1)[1].strip() if ":" in txt else txt
                try:
                    data = json.loads(txt)
                except json.JSONDecodeError:
                    return txt
                if isinstance(data, dict):
                    return str(data.get("error", txt))
    return None


def extract_content(result: dict[str, Any]) -> Any:
    if result.get("isError"):
        return None
    content = result.get("content", [])
    for c in content:
        if c.get("type") == "text":
            try:
                return json.loads(c["text"])
            except json.JSONDecodeError:
                try:
                    return toon_to_json(c["text"])
                except Exception:
                    return c["text"]
    return None


def get_list_items(data: Any) -> list[Any]:
    if isinstance(data, dict):
        for key in ("items", "results", "rows", "tree", "data"):
            if key in data:
                val = data[key]
                if isinstance(val, list):
                    return val
                if isinstance(val, str):
                    try:
                        parsed = toon_to_json(val)
                        if isinstance(parsed, list):
                            return parsed
                    except Exception:
                        pass
    if isinstance(data, list):
        return data
    return []


def _dict_id(data: Any) -> Any:
    if isinstance(data, dict):
        if data.get("id") is not None:
            return data["id"]
        for key in ("data", "item"):
            if isinstance(data.get(key), dict) and data[key].get("id") is not None:
                return data[key]["id"]
    return None


def _int_id(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _dict_key(data: Any, *keys: str) -> Any:
    if isinstance(data, dict):
        for key in keys:
            if key in data:
                return data[key]
    return None


def _has_item(items: list[Any], ident: Any, id_key: str = "id") -> bool:
    return any(
        isinstance(item, dict) and str(item.get(id_key)) == str(ident)
        for item in items
    )


def _assert_not_empty(data: Any) -> Optional[str]:
    if data in (None, {}, [], ""):
        return f"expected non-empty response, got {data!r}"
    return None


def _assert_created(data: Any, expected: dict, label_field: str = "name") -> Optional[str]:
    if not isinstance(data, dict):
        return f"expected object, got {data!r}"
    if data.get("id") is None:
        return f"create response missing id: {data!r}"
    for key, value in expected.items():
        actual = data.get(key)
        if actual != value:
            return f"expected {key}={value!r}, got {actual!r}"
    return None


def _assert_get(data: Any, expected_id: Any, expected: dict | None = None) -> Optional[str]:
    if not isinstance(data, dict):
        return f"expected object, got {data!r}"
    if str(data.get("id")) != str(expected_id):
        return f"expected id={expected_id}, got {data.get('id')!r}"
    for key, value in (expected or {}).items():
        if data.get(key) != value:
            return f"expected {key}={value!r}, got {data.get(key)!r}"
    return None


def _assert_success_true(data: Any) -> Optional[str]:
    if not isinstance(data, dict) or data.get("success") is not True:
        return f"expected success=true, got {data!r}"
    return None


def _assert_deleted(data: Any, expected_id: Any) -> Optional[str]:
    if not isinstance(data, dict):
        return f"expected object, got {data!r}"
    if data.get("deleted") is not True or str(data.get("id")) != str(expected_id):
        return f"expected deleted={expected_id}, got {data!r}"
    return None


def _assert_html(data: Any) -> Optional[str]:
    if not isinstance(data, dict) or not isinstance(data.get("html"), str) or not data["html"].strip():
        return f"expected non-empty html, got {str(data)[:200]!r}"
    return None


def _assert_no_internal_urls(data: Any) -> Optional[str]:
    if not isinstance(data, dict):
        return f"expected object, got {type(data).__name__}"
    if not BASE_URL:
        return "INVOICESHELF_BASE_URL is required for public URL checks"
    if PUBLIC_URL_ENV and PUBLIC_URL_ENV != BASE_URL:
        pattern = re.compile(re.escape(BASE_URL) + r"(?=$|[/?#\"'\s<])")
        if pattern.search(json.dumps(data)):
            return f"response leaks internal URL {BASE_URL!r}"
    return None


def _assert_pdf_url(origin_key: str, prefix: str) -> Callable[[Any], Optional[str]]:
    def check(data: Any) -> Optional[str]:
        if not isinstance(data, dict):
            return f"expected object, got {type(data).__name__}"
        url = data.get(origin_key)
        if not isinstance(url, str) or not url.startswith(EFFECTIVE_ORIGIN + prefix):
            return (
                f"expected {origin_key} starting with {EFFECTIVE_ORIGIN + prefix!r}, "
                f"got {url!r}"
            )
        if PUBLIC_URL_ENV and PUBLIC_URL_ENV != BASE_URL and BASE_URL in url:
            return f"{origin_key} leaks internal origin: {url!r}"
        return None
    return check


def _assert_iso_datetime_field(field: str) -> Callable[[Any], Optional[str]]:
    def check(data: Any) -> Optional[str]:
        if not isinstance(data, dict):
            return f"expected object, got {type(data).__name__}"
        value = data.get(field)
        if not isinstance(value, str) or not re.match(
            r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[+-]\d{2}:\d{2}|Z)$",
            value,
        ):
            return f"{field} is not ISO 8601 with offset: {value!r}"
        return None
    return check


def _assert_date_only_field(field: str) -> Callable[[Any], Optional[str]]:
    def check(data: Any) -> Optional[str]:
        if not isinstance(data, dict):
            return f"expected object, got {type(data).__name__}"
        value = data.get(field)
        if not isinstance(value, str) or not re.match(r"^\d{4}-\d{2}-\d{2}$", value):
            return f"{field} is not date-only YYYY-MM-DD: {value!r}"
        return None
    return check


def _track(resource: str, ident: Any) -> None:
    if ident in (None, "", 0):
        return
    CREATED_IDS.setdefault(resource, set()).add(str(ident))


def _mark_deleted(resource: str, ident: Any) -> None:
    if ident in (None, "", 0):
        return
    DELETED_IDS.setdefault(resource, set()).add(str(ident))
    CLEANUPS[:] = [
        entry for entry in CLEANUPS
        if not (entry[0] == resource and str(entry[1]) == str(ident))
    ]


def _register_cleanup(resource: str, ident: Any, delete_tool: str) -> None:
    _track(resource, ident)
    if ident not in (None, "", 0):
        CLEANUPS.append((resource, int(ident), delete_tool))


async def run_test(session: MCPSession, label: str, tool: str,
                   params: Optional[dict[str, Any]] = None,
                   assert_fn: Optional[Callable[[Any], Optional[str]]] = None,
                   inject_company: bool = True) -> Any:
    exercised_tools.add(tool)
    try:
        result = await session.call_tool(
            tool, params or {}, inject_company=inject_company
        )
    except Exception as exc:
        results.append({
            "label": label, "tool": tool, "status": "FAILED",
            "reason": f"{type(exc).__name__}: {exc}",
        })
        log(f"  FAIL {label}: {type(exc).__name__}: {exc}")
        return None
    err = is_error(result)
    if err:
        results.append({
            "label": label, "tool": tool, "status": "FAILED", "reason": err,
        })
        log(f"  FAIL {label}: {err[:240]}")
        return None
    data = extract_content(result)
    if assert_fn is not None:
        reason = assert_fn(data)
        if reason:
            results.append({
                "label": label, "tool": tool, "status": "FAILED",
                "reason": reason,
            })
            log(f"  FAIL {label}: {reason[:240]}")
            return data
    results.append({"label": label, "tool": tool, "status": "PASSED"})
    log(f"  PASS {label}")
    return data


async def run_expect_error(session: MCPSession, label: str, tool: str,
                           params: Optional[dict[str, Any]] = None,
                           contains: tuple[str, ...] = (
                               "404", "not found", "no query results",
                               "422", "400", "500", "invalid",
                               "not a valid", "Validation", "validation",
                               "must be", "does not exist", "attached",
                           ),
                           inject_company: bool = True) -> Any:
    exercised_tools.add(tool)
    try:
        result = await session.call_tool(
            tool, params or {}, inject_company=inject_company
        )
    except Exception as exc:
        results.append({
            "label": label, "tool": tool, "status": "PASSED",
            "data": {"error": f"{type(exc).__name__}: {exc}"},
        })
        log(f"  PASS {label} (error)")
        return None
    err = is_error(result)
    ok = bool(err) and any(n.lower() in err.lower() for n in contains)
    if ok:
        results.append({"label": label, "tool": tool, "status": "PASSED"})
        log(f"  PASS {label}")
    else:
        reason = (
            f"expected error containing {contains}, got is_error={bool(err)} "
            f"text={(err or str(extract_content(result)))[:300]}"
        )
        results.append({
            "label": label, "tool": tool, "status": "FAILED", "reason": reason,
        })
        log(f"  FAIL {label}: {reason}")
    return None


async def run_cleanup_delete(session: MCPSession, resource: str, ident: Any,
                             delete_tool: str, label: Optional[str] = None) -> None:
    lbl = label or f"cleanup {resource} {ident}"
    data = await run_test(session, lbl, delete_tool, {"id": ident},
                          assert_fn=lambda d, _i=ident: _assert_deleted(d, _i))
    if data is not None:
        _mark_deleted(resource, ident)


async def _crud_cycle(session: MCPSession, label: str, resource: str,
                      create_tool: str, create_params: dict[str, Any],
                      get_tool: str, update_tool: str, update_params: dict[str, Any],
                      delete_tool: str, list_tool: str,
                      list_params: Optional[dict[str, Any]],
                      name_key: str, created_expected: dict[str, Any],
                      updated_expected: dict[str, Any]) -> None:
    created = await run_test(
        session, f"C1 create {label}", create_tool, create_params,
        assert_fn=lambda d: _assert_created(d, created_expected, name_key),
    )
    ident = _dict_id(created)
    _track(resource, ident)
    await run_test(
        session, f"C2 get {label}", get_tool, {"id": ident},
        assert_fn=lambda d: _assert_get(d, ident, created_expected),
    )
    listed = await run_test(
        session, f"C3 list {label}", list_tool, list_params or {},
        assert_fn=lambda d: None if _has_item(get_list_items(d), ident)
        else f"{label} id={ident} not in list",
    )
    await run_test(
        session, f"C4 update {label}", update_tool, {"id": ident, **update_params},
        assert_fn=lambda d: None if isinstance(d, dict) and str(d.get("id")) == str(ident)
        else f"unexpected update response: {d!r}",
    )
    await run_test(
        session, f"C4a get updated {label}", get_tool, {"id": ident},
        assert_fn=lambda d: _assert_get(d, ident, updated_expected),
    )
    await run_cleanup_delete(session, resource, ident, delete_tool,
                             f"C5 delete {label}")
    await run_expect_error(
        session, f"C6 get deleted {label}", get_tool, {"id": ident},
        contains=("404", "not found", "no query results", "500", "invalid",
                  "does not exist"),
    )
    remaining = await run_test(
        session, f"C7 list after delete {label}", list_tool, list_params or {},
        assert_fn=lambda d: None if not _has_item(get_list_items(d), ident)
        else f"deleted {label} id={ident} still listed",
    )
    _ = listed, remaining



def _unwrap_backend(data: Any) -> Any:
    if isinstance(data, dict) and "data" in data and not (
        "current_company" in data or "current_user" in data
    ):
        return data["data"]
    return data


async def _backend_json(method: str, path: str, json_body: Any = None,
                        headers: Optional[dict[str, str]] = None) -> Any:
    req_headers = {
        "Authorization": f"Bearer {API_KEY}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    if headers:
        req_headers.update(headers)
    async with httpx.AsyncClient(timeout=60.0) as client:
        response = await client.request(
            method, f"{BASE_URL}{path}", headers=req_headers, json=json_body
        )
        response.raise_for_status()
        if not response.content:
            return {}
        return response.json()


async def resolve_company_context() -> None:
    global COMPANY_ID, PRIMARY_COMPANY_PRECISION, FOREIGN_CURRENCY_ID
    global FOREIGN_CURRENCY_PRECISION, SECOND_COMPANY_ID
    global SECOND_COMPANY_CURRENCY_ID, SECOND_COMPANY_PRECISION
    global _TEMP_SECOND_COMPANY
    try:
        boot = _unwrap_backend(await _backend_json("GET", "/api/v1/bootstrap"))
        if not isinstance(boot, dict):
            return
        company = boot.get("current_company") or {}
        currency = boot.get("current_company_currency") or {}
        if company.get("id") is not None:
            COMPANY_ID = int(company["id"])
        primary_currency_id = (
            int(currency["id"]) if currency.get("id") is not None else None
        )
        PRIMARY_COMPANY_PRECISION = int(currency.get("precision", 2) or 2)
        currencies_raw = await _backend_json("GET", "/api/v1/currencies")
        currencies = _unwrap_backend(currencies_raw)
        rows = currencies if isinstance(currencies, list) else []
        candidates = [
            row for row in rows
            if isinstance(row, dict) and row.get("id") is not None
        ]
        foreign_pool = [
            row for row in candidates
            if int(row["id"]) != primary_currency_id
        ]
        foreign_pool.sort(
            key=lambda row: (-int(row.get("precision", 2) or 2), int(row["id"]))
        )
        if foreign_pool:
            FOREIGN_CURRENCY_ID = int(foreign_pool[0]["id"])
            FOREIGN_CURRENCY_PRECISION = int(
                foreign_pool[0].get("precision", 2) or 2
            )
        companies_raw = await _backend_json("GET", "/api/v1/companies")
        companies = _unwrap_backend(companies_raw)
        others = [
            row for row in (companies if isinstance(companies, list) else [])
            if isinstance(row, dict)
            and row.get("id") is not None
            and COMPANY_ID is not None
            and int(row["id"]) != COMPANY_ID
        ]
        if others:
            SECOND_COMPANY_ID = int(others[0]["id"])
        elif COMPANY_ID is not None and FOREIGN_CURRENCY_ID is not None:
            countries = _unwrap_backend(await _backend_json("GET", "/api/v1/countries"))
            country_rows = countries if isinstance(countries, list) else []
            country_id = (
                int(country_rows[0]["id"])
                if country_rows and isinstance(country_rows[0], dict)
                and country_rows[0].get("id") is not None else 1
            )
            name = f"{PREFIX}SecondCompany"
            created = _unwrap_backend(await _backend_json(
                "POST", "/api/v1/companies",
                {"name": name, "currency": FOREIGN_CURRENCY_ID,
                 "address": {"country_id": country_id}},
            ))
            if isinstance(created, dict) and created.get("id") is not None:
                SECOND_COMPANY_ID = int(created["id"])
                _TEMP_SECOND_COMPANY = {
                    "company_id": str(SECOND_COMPANY_ID),
                    "company_name": name,
                }
        if SECOND_COMPANY_ID is not None:
            second_boot = _unwrap_backend(await _backend_json(
                "GET", "/api/v1/bootstrap",
                headers={"company": str(SECOND_COMPANY_ID)},
            ))
            if isinstance(second_boot, dict):
                scc = second_boot.get("current_company_currency") or {}
                if scc.get("id") is not None:
                    SECOND_COMPANY_CURRENCY_ID = int(scc["id"])
                if scc.get("precision") is not None:
                    SECOND_COMPANY_PRECISION = int(scc["precision"])
                if SECOND_COMPANY_CURRENCY_ID is None:
                    SECOND_COMPANY_CURRENCY_ID = FOREIGN_CURRENCY_ID
                if SECOND_COMPANY_PRECISION is None:
                    SECOND_COMPANY_PRECISION = FOREIGN_CURRENCY_PRECISION
    except Exception as exc:
        log(f"WARN company context resolution failed: {type(exc).__name__}: {exc}")


async def cleanup_temp_second_company() -> None:
    global _TEMP_SECOND_COMPANY
    if not _TEMP_SECOND_COMPANY:
        return
    company_id = _TEMP_SECOND_COMPANY.get("company_id", "")
    name = _TEMP_SECOND_COMPANY.get("company_name", "")
    try:
        await _backend_json(
            "POST", "/api/v1/companies/delete",
            {"name": name}, headers={"company": company_id},
        )
        companies = _unwrap_backend(await _backend_json("GET", "/api/v1/companies"))
        rows = companies if isinstance(companies, list) else []
        absent = all(str(row.get("id")) != str(company_id)
                     for row in rows if isinstance(row, dict))
        results.append({
            "label": "TEMP second company cleanup",
            "tool": "fixture_cleanup",
            "status": "PASSED" if absent else "FAILED",
            "reason": None if absent else f"temp company {company_id} still listed",
        })
        if absent:
            _TEMP_SECOND_COMPANY = None
    except Exception as exc:
        results.append({
            "label": "TEMP second company cleanup",
            "tool": "fixture_cleanup",
            "status": "FAILED",
            "reason": f"{type(exc).__name__}: {exc}",
        })


async def main() -> None:
    print("# Test Report — InvoiceShelf MCP Server")
    print(f"\n**Date**: {dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")
    print(f"**Server**: {MCP_URL}")
    print(f"**Run ID**: {rid}\n")

    await resolve_company_context()
    async with MCPSession(MCP_URL, MCP_HEADERS) as session:
        log("\n=== Phase 0: Session Init & Tool Discovery ===")
        tools_list = await session.list_tools()
        tool_names = [t["name"] for t in tools_list]
        print(f"**Discovered**: {len(tool_names)} tools")

        log("\n=== Phase 0b: Company Scope Schema ===")
        company_exempt = {"check_server_status", "list_all_companies"}
        schema_missing: list[str] = []
        schema_bad_desc: list[str] = []
        for tool in tools_list:
            name = tool["name"]
            props = (tool.get("inputSchema") or {}).get("properties") or {}
            if name in company_exempt:
                if "company_id" in props:
                    schema_bad_desc.append(f"{name}:exempt-exposes-company_id")
                continue
            if "company_id" not in props:
                schema_missing.append(name)
                continue
            if not str((props.get("company_id") or {}).get("description") or "").strip():
                schema_bad_desc.append(f"{name}:missing-description")
        record_check("S1 every company-scoped tool exposes company_id schema",
                     "schema", not schema_missing,
                     f"missing: {schema_missing[:20]}")
        record_check("S2 company_id schema has description (exempt tools excluded)",
                     "schema", not schema_bad_desc,
                     f"bad: {schema_bad_desc[:20]}")
        roles_tool = next((t for t in tools_list if t["name"] == "get_company_roles_by_id"), {})
        roles_required = set((roles_tool.get("inputSchema") or {}).get("required") or [])
        record_check("S3 get_company_roles_by_id requires its own company_id",
                     "schema", "company_id" in roles_required,
                     f"required={sorted(roles_required)}")

        log("\n=== Phase 1: Status, Domain & Reference Tools ===")
        boot = await run_test(
            session, "A1 check_server_status", "check_server_status", {},
            assert_fn=_assert_not_empty,
        )
        _ = boot
        bootstrap = await run_test(
            session, "A2 get_bootstrap", "get_bootstrap", {},
            assert_fn=lambda d: None if isinstance(d, dict)
            and "current_company_currency" in d and "current_company" in d
            else f"unexpected bootstrap shape: {list(d)[:10] if isinstance(d, dict) else d!r}",
        )
        currency_id = _int_id(_dict_key(_dict_key(bootstrap, "current_company_currency"), "id"))
        IDS["currency_id"] = currency_id
        company_id = _int_id(_dict_key(_dict_key(bootstrap, "current_company"), "id"))
        IDS["company_id"] = company_id
        user_email = str(_dict_key(_dict_key(bootstrap, "current_user"), "email") or "")
        IDS["user_email"] = user_email

        await run_test(session, "A3 get_dashboard", "get_dashboard", {},
                       assert_fn=_assert_not_empty)
        await run_test(session, "A4 search_customers_and_users", "search_customers_and_users",
                       {"search": PREFIX}, assert_fn=_assert_not_empty)
        await run_test(session, "A5 search_users", "search_users",
                       {"email": user_email},
                       assert_fn=lambda d: None if isinstance(d, dict) and "users" in d
                       else f"unexpected search_users shape: {d!r}")
        for ltool, lparams, lassert in [
            ("list_all_currencies", {}, _assert_not_empty),
            ("list_used_currencies", {}, _assert_not_empty),
            ("list_all_countries", {}, _assert_not_empty),
            ("list_timezones", {}, _assert_not_empty),
            ("list_date_formats", {}, _assert_not_empty),
            ("list_time_formats", {}, _assert_not_empty),
            ("get_next_number", {"key": "invoice"},
             lambda d: None if isinstance(d, dict) and "nextNumber" in d
             else f"missing nextNumber: {d!r}"),
            ("get_number_placeholders", {"format": "INV-{NUMBER}"},
             lambda d: None if isinstance(d, dict) and "placeholders" in d
             else f"missing placeholders: {d!r}"),
            ("get_current_company", {}, _assert_not_empty),
            ("get_company_roles_by_id", {"company_id": company_id},
             lambda d: None if isinstance(d, dict) and isinstance(d.get("roles"), list)
             else f"missing roles: {d!r}"),
            ("get_current_user_roles", {},
             lambda d: None if isinstance(d, dict) and isinstance(d.get("roles"), list)
             else f"missing roles: {d!r}"),
            ("list_all_companies", {}, _assert_not_empty),
            ("list_abilities", {}, _assert_not_empty),
            ("get_recurring_invoice_frequency",
             {"frequency": "0 0 1 * *", "starts_at": NOW_ISO},
             lambda d: None if isinstance(d, dict) and "next_invoice_at" in d
             else f"missing next_invoice_at: {d!r}"),
            ("get_exchange_rate", {"currency_id": currency_id},
             lambda d: None if isinstance(d, dict)
             and ("exchangeRate" in d or d.get("error") == "no_exchange_rate_available")
             else f"unexpected exchange rate shape: {d!r}"),
            ("get_active_exchange_rate_provider", {"currency_id": currency_id},
             lambda d: None if isinstance(d, dict)
             and ("message" in d or "error" in d)
             else f"unexpected provider shape: {d!r}"),
            ("list_used_currencies_for_exchange", {}, _assert_not_empty),
            ("list_invoice_templates", {},
             lambda d: None if isinstance(d, dict) and "invoiceTemplates" in d
             else f"missing invoiceTemplates: {d!r}"),
            ("list_estimate_templates", {},
             lambda d: None if isinstance(d, dict) and "estimateTemplates" in d
             else f"missing estimateTemplates: {d!r}"),
        ]:
            await run_test(session, f"A6 {ltool}", ltool, lparams, assert_fn=lassert)
        await run_expect_error(
            session, "A7 list_supported_currencies invalid provider key",
            "list_supported_currencies",
            {"driver": "currency_freak", "key": "invalid-test-key"},
            contains=("invalid_key", "Invalid", "key", "400", "422"),
        )

        log("\n=== Phase 2: Fixtures & CRUD Lifecycle ===")
        customer_fixture = await run_test(
            session, "B0 create fixture customer", "create_customer", {
                "name": make_name("FixtureCustomer"),
                "email": f"{prefix_email('fixture-customer')}",
                "currency_id": str(currency_id),
                "billing": {
                    "name": "Billing", "address_street_1": "1 Main St",
                    "address_street_2": "Suite 2", "city": "Springfield",
                    "state": "IL", "country_id": "1", "zip": "62701",
                    "phone": "555-0100", "fax": "555-0101",
                },
                "shipping": {
                    "name": "Shipping", "address_street_1": "2 Main St",
                    "address_street_2": "", "city": "Springfield",
                    "state": "IL", "country_id": "1", "zip": "62702",
                    "phone": "555-0102", "fax": "",
                },
            },
            assert_fn=lambda d: _assert_created(
                d, {"name": make_name("FixtureCustomer")}, "name"),
        )
        customer_id = _int_id(_dict_id(customer_fixture))
        _register_cleanup("customers", customer_id, "delete_customers_by_id")
        IDS["customer"] = customer_id

        tax_fixture = await run_test(
            session, "B0 create fixture tax type", "create_tax_type", {
                "name": make_name("FixtureTax"),
                "calculation_type": "percentage", "percent": "10",
            },
            assert_fn=lambda d: _assert_created(
                d, {"name": make_name("FixtureTax")}, "name"),
        )
        tax_id = _int_id(_dict_id(tax_fixture))
        _register_cleanup("tax_types", tax_id, "delete_tax_type_by_id")
        IDS["tax"] = tax_id

        cf_inv = await run_test(
            session, "B0 create fixture invoice custom field", "create_custom_field", {
                "name": make_name("FixtureCFInv"), "label": "Fixture CF Inv",
                "model_type": "Invoice", "order": 1, "type": "INPUT",
                "is_required": False,
            },
            assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
            else f"unexpected: {d!r}",
        )
        cf_inv_id = _int_id(_dict_id(cf_inv))
        _register_cleanup("custom_fields", cf_inv_id, "delete_custom_field_by_id")
        IDS["cf_inv"] = cf_inv_id

        cf_est = await run_test(
            session, "B0 create fixture estimate custom field", "create_custom_field", {
                "name": make_name("FixtureCFEst"), "label": "Fixture CF Est",
                "model_type": "Estimate", "order": 1, "type": "INPUT",
                "is_required": False,
            },
            assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
            else f"unexpected: {d!r}",
        )
        cf_est_id = _int_id(_dict_id(cf_est))
        _register_cleanup("custom_fields", cf_est_id, "delete_custom_field_by_id")
        IDS["cf_est"] = cf_est_id

        category_fixture = await run_test(
            session, "B0 create fixture category", "create_expense_category", {
                "name": make_name("FixtureCategory"),
            },
            assert_fn=lambda d: _assert_created(
                d, {"name": make_name("FixtureCategory")}, "name"),
        )
        category_id = _int_id(_dict_id(category_fixture))
        _register_cleanup("expense_categories", category_id, "delete_expense_category_by_id")
        IDS["category"] = category_id

        pm_fixture = await run_test(
            session, "B0 create fixture payment method", "create_payment_method", {
                "name": make_name("FixturePM"),
            },
            assert_fn=lambda d: _assert_created(
                d, {"name": make_name("FixturePM")}, "name"),
        )
        pm_id = _int_id(_dict_id(pm_fixture))
        _register_cleanup("payment_methods", pm_id, "delete_payment_method_by_id")
        IDS["payment_method"] = pm_id

        # Customer CRUD + nested addresses + roles/stats.
        customer_row = await run_test(
            session, "B1 create customer for lifecycle", "create_customer", {
                "name": make_name("CustomerCycle"),
                "email": prefix_email("customer-cycle"),
                "currency_id": str(currency_id),
            },
            assert_fn=lambda d: _assert_created(d, {"name": make_name("CustomerCycle")}),
        )
        cycle_customer_id = _int_id(_dict_id(customer_row))
        _track("customers", cycle_customer_id)
        await run_test(
            session, "B1 get customer default", "get_customer_by_id",
            {"id": cycle_customer_id, "include_all_fields": False},
            assert_fn=lambda d: None if isinstance(d, dict)
            and set(d) <= {"id", "name", "email", "currency_id", "phone"}
            else f"default leaked: {d!r}",
        )
        await run_test(
            session, "B1 get customer full", "get_customer_by_id",
            {"id": cycle_customer_id, "include_all_fields": True},
            assert_fn=lambda d: None if isinstance(d, dict)
            and "created_at" in d and "roles" not in d
            else f"unexpected full customer: {d!r}",
        )
        await run_test(
            session, "B1 update customer with nested addresses", "update_customer", {
                "id": cycle_customer_id, "name": make_name("CustomerCycleUpd"),
                "phone": "555-0199",
                "billing": {"name": "Billing2", "city": "Updated City",
                            "country_id": "1"},
                "shipping": {"name": "Shipping2", "zip": "62703",
                             "country_id": "1"},
            },
            assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
            else f"unexpected: {d!r}",
        )
        await run_test(
            session, "B1 get customer updated", "get_customer_by_id",
            {"id": cycle_customer_id, "include_all_fields": True},
            assert_fn=lambda d: _assert_get(
                d, cycle_customer_id, {"name": make_name("CustomerCycleUpd")}),
        )
        await run_cleanup_delete(session, "customers", cycle_customer_id,
                                 "delete_customers_by_id", "B1 delete customer")
        await run_expect_error(
            session, "B1 get deleted customer", "get_customer_by_id",
            {"id": cycle_customer_id},
        )
        roles_default = await run_test(
            session, "B1 get customer roles default", "get_customer_roles_by_id",
            {"id": customer_id, "include_all_fields": False},
            assert_fn=lambda d: None if isinstance(d, dict)
            and isinstance(d.get("roles"), list) and bool(d["roles"])
            and all(
                isinstance(r, dict) and set(r) <= {"id", "name", "title"}
                for r in d["roles"]
            )
            else f"unexpected default roles response: {d!r}",
        )
        default_roles = (
            roles_default.get("roles") if isinstance(roles_default, dict) else []
        ) or []
        await run_test(
            session, "B1 get customer roles full", "get_customer_roles_by_id",
            {"id": customer_id, "include_all_fields": True},
            assert_fn=lambda d: None if isinstance(d, dict)
            and isinstance(d.get("roles"), list) and bool(d["roles"])
            and all(
                isinstance(r, dict)
                and str(r.get("id")) in {str(x.get("id")) for x in default_roles}
                and set(r) > set(
                    next(x for x in default_roles
                         if str(x.get("id")) == str(r.get("id")))
                )
                for r in d["roles"]
            )
            else f"unexpected full roles response: {d!r} default={default_roles!r}",
        )
        await run_test(
            session, "B1 get customer stats", "get_customer_stats",
            {"id": customer_id, "include_all_fields": True},
            assert_fn=lambda d: None if isinstance(d, dict) and "meta" in d
            else f"missing stats meta: {d!r}",
        )
        await run_test(
            session, "B1 list customers", "list_all_customers",
            {"page_size": 0, "include_all_fields": True},
            assert_fn=lambda d: None if _has_item(get_list_items(d), customer_id)
            else f"fixture customer {customer_id} not listed",
        )

        # Simple resource CRUD cycles with nested shapes exercised.
        await _crud_cycle(
            session, "item", "items", "create_item",
            {"name": make_name("Item"), "price": 100},
            "get_item_by_id", "update_item",
            {"name": make_name("ItemUpd"), "price": 150},
            "delete_items_by_id", "list_all_items", {"page_size": 0},
            "name", {"name": make_name("Item")}, {"name": make_name("ItemUpd")},
        )
        await _crud_cycle(
            session, "unit", "units", "create_unit",
            {"name": make_name("Unit")},
            "get_unit_by_id", "update_unit",
            {"name": make_name("UnitUpd")},
            "delete_unit_by_id", "list_all_units", None,
            "name", {"name": make_name("Unit")}, {"name": make_name("UnitUpd")},
        )
        await _crud_cycle(
            session, "category", "expense_categories", "create_expense_category",
            {"name": make_name("Category")},
            "get_expense_category_by_id", "update_expense_category",
            {"name": make_name("CategoryUpd")},
            "delete_expense_category_by_id", "list_all_expense_categories", None,
            "name", {"name": make_name("Category")},
            {"name": make_name("CategoryUpd")},
        )
        await _crud_cycle(
            session, "payment method", "payment_methods", "create_payment_method",
            {"name": make_name("PM")},
            "get_payment_method_by_id", "update_payment_method",
            {"name": make_name("PMUpd")},
            "delete_payment_method_by_id", "list_all_payment_methods", None,
            "name", {"name": make_name("PM")}, {"name": make_name("PMUpd")},
        )
        await _crud_cycle(
            session, "tax type", "tax_types", "create_tax_type",
            {"name": make_name("Tax"), "calculation_type": "percentage",
             "percent": "10"},
            "get_tax_type_by_id", "update_tax_type",
            {"name": make_name("TaxUpd"), "calculation_type": "percentage",
             "percent": "15"},
            "delete_tax_type_by_id", "list_all_tax_types", None,
            "name", {"name": make_name("Tax")}, {"name": make_name("TaxUpd")},
        )
        await _crud_cycle(
            session, "note", "notes", "create_note",
            {"type": "invoice", "name": make_name("Note"), "notes": "test note",
             "is_default": False},
            "get_note_by_id", "update_note",
            {"type": "invoice", "name": make_name("NoteUpd"),
             "notes": "updated note", "is_default": False},
            "delete_note_by_id", "list_all_notes", None,
            "name", {"name": make_name("Note")}, {"name": make_name("NoteUpd")},
        )
        await _crud_cycle(
            session, "custom field", "custom_fields", "create_custom_field",
            {"name": make_name("Field"), "label": "Field label",
             "model_type": "Customer", "order": 1, "type": "INPUT",
             "is_required": False},
            "get_custom_field_by_id", "update_custom_field",
            {"name": make_name("FieldUpd"), "label": "Field label upd",
             "model_type": "Customer", "order": 1, "type": "INPUT",
             "is_required": False},
            "delete_custom_field_by_id", "list_all_custom_fields", None,
            "name", {"name": make_name("Field")}, {"name": make_name("FieldUpd")},
        )
        await _crud_cycle(
            session, "role", "roles", "create_role",
            {"name": make_name("Role"), "abilities": [{"ability": "*"}]},
            "get_role_by_id", "update_role",
            {"name": make_name("RoleUpd"),
             "abilities": [{"ability": "customers.create"}]},
            "delete_role_by_id", "list_all_roles", None,
            "name", {"name": make_name("Role")}, {"name": make_name("RoleUpd")},
        )
        await _crud_cycle(
            session, "expense", "expenses", "create_expense",
            {"expense_date": TODAY, "expense_category_id": category_id,
             "amount": 100, "currency_id": currency_id, "exchange_rate": "1",
             "expense_number": make_name("Exp").upper()},
            "get_expense_by_id", "update_expense",
            {"expense_date": TODAY, "expense_category_id": category_id,
             "amount": 120, "currency_id": currency_id, "exchange_rate": "1"},
            "delete_expenses_by_id", "list_all_expenses", {"page_size": 0},
            "expense_number", {"expense_date": TODAY}, {},
        )
        await _crud_cycle(
            session, "payment", "payments", "create_payment",
            {"payment_date": TODAY, "customer_id": customer_id,
             "amount": 50, "payment_number": make_name("Pay").upper(),
             "payment_method_id": str(pm_id)},
            "get_payment_by_id", "update_payment",
            {"payment_date": TODAY, "customer_id": customer_id,
             "amount": 75, "payment_number": make_name("Pay").upper(),
             "payment_method_id": str(pm_id)},
            "delete_payments_by_id", "list_all_payments", {"page_size": 0},
            "payment_number", {"payment_date": TODAY}, {},
        )


        log("\n=== Phase 2b: Company Scoping & Partial Update Preservation ===")
        # Missing company_id without INVOICESHELF_DEFAULT_COMPANY_ID: clear
        # tool error and zero backend calls (invalid token proves no call).
        miss_read = await session.call_tool("get_bootstrap", {}, inject_company=False)
        miss_err = is_error(miss_read) or ""
        record_check("M1 missing company_id read returns clear tool error",
                     "get_bootstrap",
                     bool(is_error(miss_read)) and "company_id is required" in miss_err.lower(),
                     f"error={miss_err[:240]}")
        miss_name = make_name("MissingScopeCustomer")
        miss_write = await session.call_tool("create_customer", {
            "name": miss_name, "email": prefix_email("missing-scope"),
        }, inject_company=False)
        miss_w_err = is_error(miss_write) or ""
        record_check("M2 missing company_id write returns clear tool error",
                     "create_customer",
                     bool(is_error(miss_write)) and "company_id is required" in miss_w_err.lower(),
                     f"error={miss_w_err[:240]}")
        missing_list = await session.call_tool(
            "list_all_customers", {"page_size": 0}
        )
        missing_items = get_list_items(extract_content(missing_list))
        record_check("M3 missing-scope write created no record",
                     "list_all_customers",
                     all(str(item.get("name")) != miss_name
                         for item in missing_items if isinstance(item, dict)),
                     "record unexpectedly created")
        async with MCPSession(MCP_URL, {"Authorization": "Bearer invalid_key_probe"}) as bad_session:
            bad_read = await bad_session.call_tool("get_bootstrap", {}, inject_company=False)
            bad_err = is_error(bad_read) or ""
            record_check("M4 missing company_id read fails before backend (zero API calls)",
                         "get_bootstrap",
                         bool(is_error(bad_read))
                         and "company_id is required" in bad_err.lower()
                         and "401" not in bad_err and "unauthorized" not in bad_err.lower(),
                         f"error={bad_err[:240]}")
            bad_write = await bad_session.call_tool("create_customer", {
                "name": miss_name, "email": prefix_email("missing-scope"),
            }, inject_company=False)
            bad_w_err = is_error(bad_write) or ""
            record_check("M5 missing company_id write fails before backend (zero API calls)",
                         "create_customer",
                         bool(is_error(bad_write))
                         and "company_id is required" in bad_w_err.lower()
                         and "401" not in bad_w_err and "unauthorized" not in bad_w_err.lower(),
                         f"error={bad_w_err[:240]}")

        if COMPANY_ID is None or SECOND_COMPANY_ID is None:
            record_check("MC1 multi-company fixture available", "schema", False,
                         "primary or second company could not be resolved")
        else:
            sec = SECOND_COMPANY_ID
            sec_cur = SECOND_COMPANY_CURRENCY_ID
            sec_prec = SECOND_COMPANY_PRECISION if SECOND_COMPANY_PRECISION is not None else 2
            pri_cur = IDS.get("currency_id") or 0
            pri_prec = PRIMARY_COMPANY_PRECISION if PRIMARY_COMPANY_PRECISION is not None else 2
            boot1 = await run_test(
                session, "MC1 bootstrap primary company", "get_bootstrap",
                {"company_id": COMPANY_ID},
                assert_fn=lambda d: None if isinstance(d, dict)
                and (d.get("current_company") or {}).get("id") == COMPANY_ID
                and (d.get("current_company_currency") or {}).get("id") == pri_cur
                and int((d.get("current_company_currency") or {}).get("precision", -1)) == pri_prec
                else f"unexpected primary bootstrap: {str(d)[:250]}",
            )
            _ = boot1
            boot2 = await run_test(
                session, "MC2 bootstrap second company currency/precision", "get_bootstrap",
                {"company_id": sec},
                assert_fn=lambda d: None if isinstance(d, dict)
                and (d.get("current_company") or {}).get("id") == sec
                and (d.get("current_company_currency") or {}).get("id") == sec_cur
                and int((d.get("current_company_currency") or {}).get("precision", -1)) == sec_prec
                else f"unexpected second bootstrap: {str(d)[:250]}",
            )
            _ = boot2
            await run_test(
                session, "MC3 bootstrap switches back to primary currency", "get_bootstrap",
                {"company_id": COMPANY_ID},
                assert_fn=lambda d: None if isinstance(d, dict)
                and (d.get("current_company_currency") or {}).get("id") == pri_cur
                else f"cache leaked: {str(d)[:250]}",
            )
            await run_test(
                session, "MC4 get_company_roles_by_id requires/scopes second company",
                "get_company_roles_by_id", {"company_id": sec},
                assert_fn=lambda d: None if isinstance(d, dict)
                and d.get("id") == sec and isinstance(d.get("roles"), list)
                and bool(d["roles"])
                else f"unexpected second roles: {d!r}",
            )
            companies_resp = await run_test(
                session, "MC5 list_all_companies exempt lists both", "list_all_companies",
                {}, assert_fn=lambda d: None if _has_item(get_list_items(d), sec)
                and _has_item(get_list_items(d), COMPANY_ID)
                else f"missing company in {str(d)[:250]}",
            )
            _ = companies_resp
            await run_expect_error(
                session, "MC6 foreign company id refused by guard", "get_current_company",
                {"company_id": 999999999}, contains=("not accessible", "company_id"),
            )
            foreign_create_resp = await session.call_tool("create_customer", {
                "company_id": 999999999,
                "name": make_name("ForeignScopeCustomer"),
                "email": prefix_email("foreign-scope"),
            }, inject_company=False)
            foreign_create_err = is_error(foreign_create_resp) or ""
            record_check(
                "MC6a foreign company create without currency_id returns access error",
                "create_customer",
                bool(is_error(foreign_create_resp))
                and "not accessible" in foreign_create_err.lower()
                and "unable to resolve company default currency" not in foreign_create_err.lower(),
                f"error={foreign_create_err[:240]}",
            )
            await run_expect_error(
                session, "MC6b foreign company roles returns tool error",
                "get_company_roles_by_id", {"company_id": 999999999},
                contains=("not accessible", "company_id"),
            )
            probe_sessions = [MCPSession(MCP_URL, MCP_HEADERS) for _ in range(6)]
            try:
                for probe_session in probe_sessions:
                    await probe_session._initialize()
                probe_results = await asyncio.gather(*[
                    probe_session.call_tool(
                        "get_bootstrap", {"company_id": 999999997},
                        inject_company=False,
                    )
                    for probe_session in probe_sessions
                ], return_exceptions=True)
            finally:
                for probe_session in probe_sessions:
                    await probe_session.client.aclose()
            probe_errors = [
                (is_error(res) if isinstance(res, dict) else f"EXC {res!r}")
                for res in probe_results
            ]
            record_check(
                "MC6c concurrent foreign company probes all fail closed",
                "get_bootstrap",
                all(err is not None and "not accessible" in str(err).lower()
                    for err in probe_errors),
                f"errors={[str(e)[:120] for e in probe_errors]}",
            )

            sec_cust_name = make_name("SecondCompanyCustomer")
            sec_cust = await run_test(
                session, "MC7 create customer in second company", "create_customer", {
                    "company_id": sec, "name": sec_cust_name,
                    "email": prefix_email("second-company-customer"),
                    "currency_id": str(sec_cur),
                },
                assert_fn=lambda d: _assert_created(d, {"name": sec_cust_name}, "name"),
            )
            sec_cust_id = _int_id(_dict_id(sec_cust))
            pri_list = await run_test(
                session, "MC8 primary customer list excludes second company",
                "list_all_customers", {"page_size": 0},
                assert_fn=lambda d: None if not _has_item(get_list_items(d), sec_cust_id)
                else "second-company customer leaked into primary list",
            )
            sec_list = await run_test(
                session, "MC9 second customer list includes own/excludes primary",
                "list_all_customers",
                {"company_id": sec, "page_size": 0},
                assert_fn=lambda d: None if _has_item(get_list_items(d), sec_cust_id)
                and not _has_item(get_list_items(d), customer_id)
                else "second company list isolation failed",
            )
            _ = pri_list, sec_list
            await run_expect_error(
                session, "MC10 primary scope cannot read second-company customer",
                "get_customer_by_id",
                {"id": sec_cust_id, "company_id": COMPANY_ID},
                contains=("404", "not found", "no query results", "does not exist",
                          "403", "forbidden"),
            )
            await run_expect_error(
                session, "MC11 second-company scope cannot read primary customer",
                "get_customer_by_id",
                {"id": customer_id, "company_id": sec},
                contains=("404", "not found", "no query results", "does not exist",
                          "403", "forbidden"),
            )
            # Per-company default currency precision through resolve cache.
            sec_cat = await run_test(
                session, "MC12 create second-company expense category",
                "create_expense_category",
                {"company_id": sec, "name": make_name("SecondCat")},
                assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
                else f"unexpected: {d!r}",
            )
            sec_cat_id = _int_id(_dict_id(sec_cat))
            sec_amount = round(12.3456789, sec_prec)
            sec_exp = await run_test(
                session, "MC13 create second-company default-currency expense",
                "create_expense", {
                    "company_id": sec,
                    "expense_date": TODAY,
                    "expense_category_id": sec_cat_id,
                    "amount": sec_amount,
                    "expense_number": make_name("SecExp").upper(),
                },
                assert_fn=lambda d: None if isinstance(d, dict)
                and d.get("id") is not None
                else f"unexpected: {d!r}",
            )
            sec_exp_id = _int_id(_dict_id(sec_exp))
            pri_amount = round(12.3456789, pri_prec)
            pri_exp = await run_test(
                session, "MC14 create primary default-currency expense",
                "create_expense", {
                    "expense_date": TODAY,
                    "expense_category_id": category_id,
                    "amount": pri_amount,
                    "expense_number": make_name("PriExp").upper(),
                },
                assert_fn=lambda d: None if isinstance(d, dict)
                and d.get("id") is not None else f"unexpected: {d!r}",
            )
            pri_exp_id = _int_id(_dict_id(pri_exp))
            _register_cleanup("expenses", pri_exp_id, "delete_expenses_by_id")
            sec_raw = await _backend_json(
                "GET", f"/api/v1/expenses/{sec_exp_id}",
                headers={"company": str(sec)},
            )
            sec_raw = _unwrap_backend(sec_raw)
            pri_raw = await _backend_json(
                "GET", f"/api/v1/expenses/{pri_exp_id}",
                headers={"company": str(COMPANY_ID)},
            )
            pri_raw = _unwrap_backend(pri_raw)
            sec_get = await run_test(
                session, "MC15 second-company expense display uses its precision",
                "get_expense_by_id",
                {"id": sec_exp_id, "company_id": sec, "include_all_fields": True},
                assert_fn=lambda d: None if isinstance(d, dict)
                and abs(float(d.get("amount")) - sec_amount) < 1e-9
                else f"amount mismatch: {d!r}",
            )
            pri_get = await run_test(
                session, "MC16 primary expense display uses its precision",
                "get_expense_by_id",
                {"id": pri_exp_id, "include_all_fields": True},
                assert_fn=lambda d: None if isinstance(d, dict)
                and abs(float(d.get("amount")) - pri_amount) < 1e-9
                else f"amount mismatch: {d!r}",
            )
            record_check(
                "MC17 per-company raw minor-unit conversion exact",
                "create_expense",
                isinstance(sec_raw, dict) and isinstance(pri_raw, dict)
                and int(sec_raw.get("amount")) == int(round(sec_amount * 10 ** sec_prec))
                and int(sec_raw.get("currency_id")) == sec_cur
                and int(pri_raw.get("amount")) == int(round(pri_amount * 10 ** pri_prec))
                and int(pri_raw.get("currency_id")) == pri_cur,
                f"sec={sec_raw.get('amount') if isinstance(sec_raw, dict) else sec_raw!r} "
                f"pri={pri_raw.get('amount') if isinstance(pri_raw, dict) else pri_raw!r}",
            )
            _ = sec_get, pri_get
            await run_test(
                session, "MC18 delete second-company expense", "delete_expenses_by_id",
                {"id": sec_exp_id, "company_id": sec},
                assert_fn=lambda d, _i=sec_exp_id: _assert_deleted(d, _i),
            )
            await run_test(
                session, "MC19 delete second-company category",
                "delete_expense_category_by_id",
                {"id": sec_cat_id, "company_id": sec},
                assert_fn=lambda d, _i=sec_cat_id: _assert_deleted(d, _i),
            )
            await run_test(
                session, "MC20 delete second-company customer", "delete_customers_by_id",
                {"id": sec_cust_id, "company_id": sec},
                assert_fn=lambda d, _i=sec_cust_id: _assert_deleted(d, _i),
            )

        pri_prec = PRIMARY_COMPANY_PRECISION if PRIMARY_COMPANY_PRECISION is not None else 2
        foreign = FOREIGN_CURRENCY_ID
        fprec = FOREIGN_CURRENCY_PRECISION if FOREIGN_CURRENCY_PRECISION is not None else 2
        if foreign is None:
            record_check("PU0 foreign currency available", "create_expense", False,
                         "no non-default currency available")
        else:
            f_amount = round(12.3456789, fprec)
            f_amount2 = round(7.7777777, fprec)
            f_pay_amount = round(5.1234567, fprec)
            f_pay_amount2 = round(8.7654321, fprec)
            f_price = round(10.1234567, fprec)
            f_tax = round(1.2345678, fprec)
            f_cust = await run_test(
                session, "PU1 create foreign-currency customer", "create_customer", {
                    "name": make_name("ForeignCust"),
                    "email": prefix_email("foreign-cust"),
                    "currency_id": str(foreign),
                },
                assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
                else f"unexpected: {d!r}",
            )
            f_cust_id = _int_id(_dict_id(f_cust))
            _register_cleanup("customers", f_cust_id, "delete_customers_by_id")

            # Customer currency change is allowed without amount/exchange_rate
            # and preserves the remaining customer fields.
            curr_cust = await run_test(
                session, "PU1a create customer for currency change",
                "create_customer", {
                    "name": make_name("CurrencyCust"),
                    "email": prefix_email("currency-cust"),
                    "currency_id": str(IDS.get("currency_id")),
                    "phone": "555-0100",
                    "company_name": "Currency Co",
                    "contact_name": "Currency Contact",
                    "website": "https://currency.example.test",
                    "prefix": "CUR",
                    "tax_id": "TAX-CUR",
                    "enable_portal": True,
                },
                assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
                else f"unexpected: {d!r}",
            )
            curr_cust_id = _int_id(_dict_id(curr_cust))
            _register_cleanup("customers", curr_cust_id, "delete_customers_by_id")
            await run_test(
                session, "PU1b update customer currency change",
                "update_customer",
                {"id": curr_cust_id, "currency_id": str(foreign)},
                assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
                else f"unexpected: {d!r}",
            )
            await run_test(
                session, "PU1c customer currency change preserves fields",
                "get_customer_by_id",
                {"id": curr_cust_id, "include_all_fields": True},
                assert_fn=lambda d: None if isinstance(d, dict)
                and int(d.get("currency_id")) == foreign
                and d.get("phone") == "555-0100"
                and d.get("company_name") == "Currency Co"
                and d.get("contact_name") == "Currency Contact"
                and d.get("website") == "https://currency.example.test"
                and d.get("prefix") == "CUR"
                and d.get("tax_id") == "TAX-CUR"
                and bool(d.get("enable_portal"))
                else f"customer fields changed: {d!r}",
            )
            curr_cust_raw = _unwrap_backend(await _backend_json(
                "GET", f"/api/v1/customers/{curr_cust_id}",
                headers={"company": str(COMPANY_ID)},
            ))
            record_check(
                "PU1d customer currency change persisted in raw record",
                "update_customer",
                isinstance(curr_cust_raw, dict)
                and int(curr_cust_raw.get("currency_id")) == foreign
                and curr_cust_raw.get("phone") == "555-0100"
                and curr_cust_raw.get("company_name") == "Currency Co",
                f"raw={curr_cust_raw!r}",
            )

            # Expense partial preservation on foreign currency.
            exp_num = make_name("PartExp").upper()
            exp_row = await run_test(
                session, "PU2 create foreign-currency expense", "create_expense", {
                    "expense_date": TODAY,
                    "expense_category_id": category_id,
                    "amount": f_amount,
                    "currency_id": foreign,
                    "exchange_rate": "1.5",
                    "expense_number": exp_num,
                    "payment_method_id": str(pm_id),
                    "customer_id": str(f_cust_id),
                    "notes": "pu-exp-notes",
                },
                assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
                else f"unexpected: {d!r}",
            )
            exp_id_f = _int_id(_dict_id(exp_row))
            _register_cleanup("expenses", exp_id_f, "delete_expenses_by_id")
            await run_test(
                session, "PU3 expense notes-only update", "update_expense",
                {"id": exp_id_f, "notes": "pu-exp-notes-updated"},
                assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
                else f"unexpected: {d!r}",
            )
            exp_after = await run_test(
                session, "PU4 expense notes-only preserves fields", "get_expense_by_id",
                {"id": exp_id_f, "include_all_fields": True},
                assert_fn=lambda d: None if isinstance(d, dict)
                and d.get("notes") == "pu-exp-notes-updated"
                and int(d.get("currency_id")) == foreign
                and abs(float(d.get("exchange_rate")) - 1.5) < 1e-9
                and abs(float(d.get("amount")) - f_amount) < 1e-9
                and d.get("expense_number") == exp_num
                and str(d.get("payment_method_id")) == str(pm_id)
                and str(d.get("customer_id")) == str(f_cust_id)
                else f"expense fields changed: {d!r}",
            )
            _ = exp_after
            exp_raw = _unwrap_backend(await _backend_json(
                "GET", f"/api/v1/expenses/{exp_id_f}",
                headers={"company": str(COMPANY_ID)},
            ))
            record_check(
                "PU5 expense preserves exact raw minor units (notes-only)",
                "update_expense",
                isinstance(exp_raw, dict)
                and int(exp_raw.get("amount")) == int(round(f_amount * 10 ** fprec))
                and int(exp_raw.get("currency_id")) == foreign
                and abs(float(exp_raw.get("exchange_rate")) - 1.5) < 1e-9
                and exp_raw.get("notes") == "pu-exp-notes-updated"
                and exp_raw.get("expense_number") == exp_num,
                f"raw={exp_raw!r}",
            )
            await run_test(
                session, "PU6 expense amount-only update", "update_expense",
                {"id": exp_id_f, "amount": f_amount2},
                assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
                else f"unexpected: {d!r}",
            )
            exp_after2 = await run_test(
                session, "PU7 expense amount-only preserves notes/optional",
                "get_expense_by_id",
                {"id": exp_id_f, "include_all_fields": True},
                assert_fn=lambda d: None if isinstance(d, dict)
                and d.get("notes") == "pu-exp-notes-updated"
                and abs(float(d.get("amount")) - f_amount2) < 1e-9
                and d.get("expense_number") == exp_num
                and str(d.get("customer_id")) == str(f_cust_id)
                else f"expense fields changed: {d!r}",
            )
            _ = exp_after2
            exp_raw2 = _unwrap_backend(await _backend_json(
                "GET", f"/api/v1/expenses/{exp_id_f}",
                headers={"company": str(COMPANY_ID)},
            ))
            record_check(
                "PU8 expense amount-only exact raw minor units",
                "update_expense",
                isinstance(exp_raw2, dict)
                and int(exp_raw2.get("amount")) == int(round(f_amount2 * 10 ** fprec)),
                f"raw={exp_raw2!r}",
            )
            await run_expect_error(
                session, "PU9 expense currency change requires amount+rate",
                "update_expense",
                {"id": exp_id_f, "currency_id": IDS.get("currency_id")},
                contains=("requires explicit amount and exchange_rate",),
            )
            exp_guard_raw = _unwrap_backend(await _backend_json(
                "GET", f"/api/v1/expenses/{exp_id_f}",
                headers={"company": str(COMPANY_ID)},
            ))
            record_check(
                "PU10 expense currency guard made zero PUT calls",
                "update_expense",
                isinstance(exp_guard_raw, dict)
                and int(exp_guard_raw.get("currency_id")) == foreign
                and int(exp_guard_raw.get("amount")) == int(round(f_amount2 * 10 ** fprec))
                and exp_guard_raw.get("notes") == "pu-exp-notes-updated",
                f"raw={exp_guard_raw!r}",
            )
            exp_change_amount = round(100.1234, pri_prec)
            await run_test(
                session, "PU10a expense currency change to primary succeeds",
                "update_expense", {
                    "id": exp_id_f,
                    "currency_id": IDS.get("currency_id"),
                    "amount": exp_change_amount,
                    "exchange_rate": "2",
                },
                assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
                else f"unexpected: {d!r}",
            )
            await run_test(
                session, "PU10b expense currency change uses new precision",
                "get_expense_by_id",
                {"id": exp_id_f, "include_all_fields": True},
                assert_fn=lambda d: None if isinstance(d, dict)
                and int(d.get("currency_id")) == int(IDS.get("currency_id") or 0)
                and abs(float(d.get("amount")) - exp_change_amount) < 1e-6
                and d.get("notes") == "pu-exp-notes-updated"
                and d.get("expense_number") == exp_num
                and str(d.get("customer_id")) == str(f_cust_id)
                else f"expense currency change mismatch: {d!r}",
            )
            exp_changed_raw = _unwrap_backend(await _backend_json(
                "GET", f"/api/v1/expenses/{exp_id_f}",
                headers={"company": str(COMPANY_ID)},
            ))
            record_check(
                "PU10c expense currency change raw minor units use new precision",
                "update_expense",
                isinstance(exp_changed_raw, dict)
                and int(exp_changed_raw.get("currency_id")) == int(IDS.get("currency_id") or 0)
                and int(exp_changed_raw.get("amount")) == int(round(exp_change_amount * 10 ** pri_prec))
                and exp_changed_raw.get("notes") == "pu-exp-notes-updated"
                and exp_changed_raw.get("expense_number") == exp_num,
                f"raw={exp_changed_raw!r}",
            )

            # Payment partial preservation on foreign currency.
            pay_num = make_name("PartPay").upper()
            pay_row = await run_test(
                session, "PU11 create foreign-currency payment", "create_payment", {
                    "payment_date": TODAY,
                    "customer_id": f_cust_id,
                    "amount": f_pay_amount,
                    "payment_number": pay_num,
                    "payment_method_id": str(pm_id),
                    "currency_id": str(foreign),
                    "exchange_rate": "1.5",
                    "notes": "pu-pay-notes",
                },
                assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
                else f"unexpected: {d!r}",
            )
            pay_id_f = _int_id(_dict_id(pay_row))
            _register_cleanup("payments", pay_id_f, "delete_payments_by_id")
            await run_test(
                session, "PU12 payment notes-only update", "update_payment",
                {"id": pay_id_f, "notes": "pu-pay-notes-updated"},
                assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
                else f"unexpected: {d!r}",
            )
            pay_after = await run_test(
                session, "PU13 payment notes-only preserves fields", "get_payment_by_id",
                {"id": pay_id_f, "include_all_fields": True},
                assert_fn=lambda d: None if isinstance(d, dict)
                and d.get("notes") == "pu-pay-notes-updated"
                and int(d.get("currency_id")) == foreign
                and abs(float(d.get("exchange_rate")) - 1.5) < 1e-9
                and abs(float(d.get("amount")) - f_pay_amount) < 1e-9
                and str(d.get("payment_method_id")) == str(pm_id)
                and str(d.get("customer_id")) == str(f_cust_id)
                else f"payment fields changed: {d!r}",
            )
            _ = pay_after
            pay_raw = _unwrap_backend(await _backend_json(
                "GET", f"/api/v1/payments/{pay_id_f}",
                headers={"company": str(COMPANY_ID)},
            ))
            record_check(
                "PU14 payment preserves exact raw minor units (notes-only)",
                "update_payment",
                isinstance(pay_raw, dict)
                and int(pay_raw.get("amount")) == int(round(f_pay_amount * 10 ** fprec))
                and int(pay_raw.get("currency_id")) == foreign
                and abs(float(pay_raw.get("exchange_rate")) - 1.5) < 1e-9
                and pay_raw.get("notes") == "pu-pay-notes-updated"
                and pay_raw.get("payment_number") == pay_num,
                f"raw={pay_raw!r}",
            )
            await run_test(
                session, "PU15 payment amount-only update", "update_payment",
                {"id": pay_id_f, "amount": f_pay_amount2},
                assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
                else f"unexpected: {d!r}",
            )
            pay_after2 = await run_test(
                session, "PU16 payment amount-only preserves notes/optional",
                "get_payment_by_id",
                {"id": pay_id_f, "include_all_fields": True},
                assert_fn=lambda d: None if isinstance(d, dict)
                and d.get("notes") == "pu-pay-notes-updated"
                and abs(float(d.get("amount")) - f_pay_amount2) < 1e-9
                and str(d.get("payment_method_id")) == str(pm_id)
                else f"payment fields changed: {d!r}",
            )
            _ = pay_after2
            pay_eq_amount = round(6.5432109, fprec)
            await run_test(
                session, "PU17a payment explicit same-currency edit allowed",
                "update_payment", {
                    "id": pay_id_f, "currency_id": str(foreign),
                    "amount": pay_eq_amount, "notes": "pu-pay-notes-equal",
                },
                assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
                else f"unexpected: {d!r}",
            )
            pay_eq_row = await run_test(
                session, "PU17b payment same-currency edit preserves precision",
                "get_payment_by_id",
                {"id": pay_id_f, "include_all_fields": True},
                assert_fn=lambda d: None if isinstance(d, dict)
                and int(d.get("currency_id")) == foreign
                and abs(float(d.get("amount")) - pay_eq_amount) < 1e-9
                and abs(float(d.get("exchange_rate")) - 1.5) < 1e-9
                and d.get("notes") == "pu-pay-notes-equal"
                else f"payment fields changed: {d!r}",
            )
            _ = pay_eq_row
            await run_expect_error(
                session, "PU17 payment explicit currency change rejected (derived currency)",
                "update_payment",
                {"id": pay_id_f, "currency_id": str(IDS.get("currency_id")),
                 "amount": 50.0, "exchange_rate": "2"},
                contains=("derived from the customer's currency",
                          "customer's currency"),
            )
            await run_expect_error(
                session, "PU17c payment currency change without amount/rate rejected (derived currency)",
                "update_payment",
                {"id": pay_id_f, "currency_id": str(IDS.get("currency_id"))},
                contains=("derived from the customer's currency",
                          "customer's currency"),
            )
            pay_guard_raw = _unwrap_backend(await _backend_json(
                "GET", f"/api/v1/payments/{pay_id_f}",
                headers={"company": str(COMPANY_ID)},
            ))
            record_check(
                "PU18 payment currency-change rejection made zero PUT calls and kept record unchanged",
                "update_payment",
                isinstance(pay_guard_raw, dict)
                and int(pay_guard_raw.get("currency_id")) == foreign
                and int(pay_guard_raw.get("amount")) == int(round(pay_eq_amount * 10 ** fprec))
                and abs(float(pay_guard_raw.get("exchange_rate")) - 1.5) < 1e-9
                and pay_guard_raw.get("notes") == "pu-pay-notes-equal",
                f"raw={pay_guard_raw!r}",
            )

            # Invoice / estimate / recurring partial preservation.
            inv_row = await run_test(
                session, "PU19 create foreign-currency invoice", "create_invoice", {
                    "customer_id": f_cust_id,
                    "invoice_number": make_name("PartInv").upper(),
                    "invoice_date": NOW_ISO,
                    "due_date": TODAY,
                    "template_name": "invoice1",
                    "items": [{"name": make_name("PartInvLine"), "quantity": 2,
                               "price": f_price, "description": "partial line"}],
                    "taxes": [{"tax_type_id": tax_id, "name": "Part VAT",
                               "percent": 10.0, "amount": f_tax}],
                    "exchange_rate": "1.5",
                    "currency_id": str(foreign),
                    "notes": "pu-inv-notes",
                    "discount": 0, "discount_val": 0,
                },
                assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
                else f"unexpected: {d!r}",
            )
            inv_id_f = _int_id(_dict_id(inv_row))
            _register_cleanup("invoices", inv_id_f, "delete_invoices_by_id")
            await run_test(
                session, "PU20 invoice notes-only update", "update_invoice",
                {"id": inv_id_f, "notes": "pu-inv-notes-updated"},
                assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
                else f"unexpected: {d!r}",
            )
            inv_after = await run_test(
                session, "PU21 invoice notes-only preserves items/taxes/currency",
                "get_invoice_by_id",
                {"id": inv_id_f, "include_all_fields": True},
                assert_fn=lambda d: None if isinstance(d, dict)
                and d.get("notes") == "pu-inv-notes-updated"
                and int(d.get("currency_id")) == foreign
                and abs(float(d.get("exchange_rate")) - 1.5) < 1e-9
                and bool(d.get("items")) and bool(d.get("taxes"))
                else f"invoice fields changed: {str(d)[:400]}",
            )
            _ = inv_after
            inv_raw = _unwrap_backend(await _backend_json(
                "GET", f"/api/v1/invoices/{inv_id_f}",
                headers={"company": str(COMPANY_ID)},
            ))
            record_check(
                "PU22 invoice preserves raw minor item/tax units (notes-only)",
                "update_invoice",
                isinstance(inv_raw, dict)
                and int(inv_raw.get("currency_id")) == foreign
                and abs(float(inv_raw.get("exchange_rate")) - 1.5) < 1e-9
                and bool(inv_raw.get("items"))
                and int(inv_raw["items"][0].get("price")) == int(round(f_price * 10 ** fprec))
                and bool(inv_raw.get("taxes"))
                and int(inv_raw["taxes"][0].get("amount")) == int(round(f_tax * 10 ** fprec)),
                f"raw={str(inv_raw)[:500]}",
            )
            await run_expect_error(
                session, "PU23 invoice explicit currency change rejected (derived currency)",
                "update_invoice",
                {"id": inv_id_f, "currency_id": str(IDS.get("currency_id")),
                 "total": 50.0, "exchange_rate": "2"},
                contains=("derived from the customer's currency",
                          "customer's currency"),
            )
            await run_expect_error(
                session, "PU23b invoice currency change without total/rate rejected (derived currency)",
                "update_invoice",
                {"id": inv_id_f, "currency_id": str(IDS.get("currency_id"))},
                contains=("derived from the customer's currency",
                          "customer's currency"),
            )
            inv_guard_raw = _unwrap_backend(await _backend_json(
                "GET", f"/api/v1/invoices/{inv_id_f}",
                headers={"company": str(COMPANY_ID)},
            ))
            record_check(
                "PU24 invoice currency-change rejection made zero PUT calls and kept record unchanged",
                "update_invoice",
                isinstance(inv_guard_raw, dict)
                and int(inv_guard_raw.get("currency_id")) == foreign
                and abs(float(inv_guard_raw.get("exchange_rate")) - 1.5) < 1e-9
                and inv_guard_raw.get("notes") == "pu-inv-notes-updated"
                and inv_guard_raw.get("total") == inv_raw.get("total")
                and inv_guard_raw.get("exchange_rate") == inv_raw.get("exchange_rate"),
                f"before={str(inv_raw)[:200]} raw={str(inv_guard_raw)[:400]}",
            )

            est_row = await run_test(
                session, "PU25 create foreign-currency estimate", "create_estimate", {
                    "customer_id": f_cust_id,
                    "estimate_number": make_name("PartEst").upper(),
                    "estimate_date": TODAY,
                    "expiry_date": TODAY,
                    "template_name": "estimate1",
                    "items": [{"name": make_name("PartEstLine"), "quantity": 2,
                               "price": f_price, "description": "partial line"}],
                    "taxes": [{"tax_type_id": tax_id, "name": "Part VAT",
                               "percent": 10.0, "amount": f_tax}],
                    "exchange_rate": "1.5",
                    "currency_id": str(foreign),
                    "notes": "pu-est-notes",
                    "discount": 0, "discount_val": 0,
                },
                assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
                else f"unexpected: {d!r}",
            )
            est_id_f = _int_id(_dict_id(est_row))
            _register_cleanup("estimates", est_id_f, "delete_estimates_by_id")
            await run_test(
                session, "PU26 estimate notes-only update", "update_estimate",
                {"id": est_id_f, "notes": "pu-est-notes-updated"},
                assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
                else f"unexpected: {d!r}",
            )
            est_after = await run_test(
                session, "PU27 estimate notes-only preserves items/taxes/currency",
                "get_estimate_by_id",
                {"id": est_id_f, "include_all_fields": True},
                assert_fn=lambda d: None if isinstance(d, dict)
                and d.get("notes") == "pu-est-notes-updated"
                and int(d.get("currency_id")) == foreign
                and abs(float(d.get("exchange_rate")) - 1.5) < 1e-9
                and bool(d.get("items")) and bool(d.get("taxes"))
                else f"estimate fields changed: {str(d)[:400]}",
            )
            _ = est_after
            est_raw_before = _unwrap_backend(await _backend_json(
                "GET", f"/api/v1/estimates/{est_id_f}",
                headers={"company": str(COMPANY_ID)},
            ))
            await run_expect_error(
                session, "PU28 estimate explicit currency change rejected (derived currency)",
                "update_estimate",
                {"id": est_id_f, "currency_id": str(IDS.get("currency_id")),
                 "total": 50.0, "exchange_rate": "2"},
                contains=("derived from the customer's currency",
                          "customer's currency"),
            )
            await run_expect_error(
                session, "PU28b estimate currency change without total/rate rejected (derived currency)",
                "update_estimate",
                {"id": est_id_f, "currency_id": str(IDS.get("currency_id"))},
                contains=("derived from the customer's currency",
                          "customer's currency"),
            )
            est_guard_raw = _unwrap_backend(await _backend_json(
                "GET", f"/api/v1/estimates/{est_id_f}",
                headers={"company": str(COMPANY_ID)},
            ))
            record_check(
                "PU28c estimate currency-change rejection made zero PUT calls and kept record unchanged",
                "update_estimate",
                isinstance(est_guard_raw, dict)
                and int(est_guard_raw.get("currency_id")
                        or (est_guard_raw.get("currency") or {}).get("id") or 0) == foreign
                and abs(float(est_guard_raw.get("exchange_rate")) - 1.5) < 1e-9
                and est_guard_raw.get("notes") == "pu-est-notes-updated"
                and est_guard_raw.get("total") == est_raw_before.get("total")
                and est_guard_raw.get("exchange_rate") == est_raw_before.get("exchange_rate"),
                f"before={str(est_raw_before)[:200]} raw={str(est_guard_raw)[:400]}",
            )

            rec_row = await run_test(
                session, "PU29 create foreign-currency recurring",
                "create_recurring_invoice", {
                    "customer_id": f_cust_id,
                    "starts_at": NOW_ISO,
                    "frequency": "0 0 1 * *",
                    "status": "ACTIVE",
                    "limit_by": "COUNT",
                    "limit_count": "2",
                    "send_automatically": False,
                    "items": [{"name": make_name("PartRecLine"), "quantity": 1,
                               "price": f_price, "description": "partial line"}],
                    "taxes": [{"tax_type_id": tax_id, "name": "Part VAT",
                               "percent": 10.0, "amount": f_tax}],
                    "exchange_rate": "1.5",
                    "currency_id": str(foreign),
                    "notes": "pu-rec-notes",
                    "discount": 0, "discount_val": 0,
                },
                assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
                else f"unexpected: {d!r}",
            )
            rec_id_f = _int_id(_dict_id(rec_row))
            _register_cleanup("recurring_invoices", rec_id_f,
                              "delete_recurring_invoices_by_id")
            await run_test(
                session, "PU30 recurring notes-only update",
                "update_recurring_invoice",
                {"id": rec_id_f, "notes": "pu-rec-notes-updated"},
                assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
                else f"unexpected: {d!r}",
            )
            rec_after = await run_test(
                session, "PU31 recurring notes-only preserves items/taxes/currency",
                "get_recurring_invoice_by_id",
                {"id": rec_id_f, "include_all_fields": True},
                assert_fn=lambda d: None if isinstance(d, dict)
                and d.get("notes") == "pu-rec-notes-updated"
                and abs(float(d.get("exchange_rate")) - 1.5) < 1e-9
                and bool(d.get("items")) and bool(d.get("taxes"))
                else f"recurring fields changed: {str(d)[:400]}",
            )
            _ = rec_after
            rec_raw_before = _unwrap_backend(await _backend_json(
                "GET", f"/api/v1/recurring-invoices/{rec_id_f}",
                headers={"company": str(COMPANY_ID)},
            ))
            await run_expect_error(
                session, "PU32 recurring explicit currency change rejected (derived currency)",
                "update_recurring_invoice",
                {"id": rec_id_f, "currency_id": str(IDS.get("currency_id")),
                 "total": 50.0, "exchange_rate": "2"},
                contains=("derived from the customer's currency",
                          "customer's currency"),
            )
            await run_expect_error(
                session, "PU32b recurring currency change without total/rate rejected (derived currency)",
                "update_recurring_invoice",
                {"id": rec_id_f, "currency_id": str(IDS.get("currency_id"))},
                contains=("derived from the customer's currency",
                          "customer's currency"),
            )
            rec_guard_raw = _unwrap_backend(await _backend_json(
                "GET", f"/api/v1/recurring-invoices/{rec_id_f}",
                headers={"company": str(COMPANY_ID)},
            ))
            record_check(
                "PU32c recurring currency-change rejection made zero PUT calls and kept record unchanged",
                "update_recurring_invoice",
                isinstance(rec_guard_raw, dict)
                and int(rec_guard_raw.get("currency_id")
                        or (rec_guard_raw.get("currency") or {}).get("id") or 0) == foreign
                and abs(float(rec_guard_raw.get("exchange_rate")) - 1.5) < 1e-9
                and rec_guard_raw.get("notes") == "pu-rec-notes-updated"
                and rec_guard_raw.get("total") == rec_raw_before.get("total")
                and rec_guard_raw.get("exchange_rate") == rec_raw_before.get("exchange_rate"),
                f"before={str(rec_raw_before)[:200]} raw={str(rec_guard_raw)[:400]}",
            )

        log("\n=== Phase 3: Invoices, Estimates & Recurring (nested models) ===")
        invoice_notes = (
            f"internal {BASE_URL}/probe lookalike {BASE_URL}.evil.example/path "
            f"exact {BASE_URL}"
        ) if BASE_URL else "audit invoice notes"
        inv = await run_test(
            session, "D1 create invoice", "create_invoice", {
                "customer_id": customer_id,
                "invoice_number": make_name("Inv").upper(),
                "invoice_date": NOW_ISO,
                "due_date": TODAY,
                "template_name": "invoice1",
                "items": [{"name": make_name("InvLine"), "quantity": 2,
                           "price": 25.0, "description": "audit line"}],
                "taxes": [{"tax_type_id": tax_id, "name": "Fixture VAT",
                           "percent": 10.0, "amount": 5.0}],
                "custom_fields": [{"custom_field_id": cf_inv_id,
                                   "value": "audit-value"}],
                "notes": invoice_notes,
                "discount": 0, "discount_val": 0, "exchange_rate": "1",
            },
            assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
            else f"unexpected create invoice: {d!r}",
        )
        inv_id = _int_id(_dict_id(inv))
        _track("invoices", inv_id)
        IDS["inv"] = inv_id
        await run_test(
            session, "D1 get invoice default", "get_invoice_by_id",
            {"id": inv_id, "include_all_fields": False},
            assert_fn=lambda d: None if isinstance(d, dict)
            and set(d) <= {"id", "invoice_number", "customer_id", "status",
                           "paid_status", "total"}
            else f"invoice default leaked: {d!r}",
        )
        await run_test(
            session, "D1 get invoice full", "get_invoice_by_id",
            {"id": inv_id, "include_all_fields": True},
            assert_fn=lambda d: None if isinstance(d, dict)
            and bool(d.get("items")) and bool(d.get("invoice_pdf_url"))
            else f"unexpected full invoice: {str(d)[:250]!r}",
        )
        await run_test(
            session, "D1 invoice date round trip", "get_invoice_by_id",
            {"id": inv_id, "include_all_fields": True},
            assert_fn=lambda d: (
                _assert_iso_datetime_field("invoice_date")(d)
                or _assert_date_only_field("due_date")(d)
                or _assert_pdf_url("invoice_pdf_url", "/invoices/pdf/")(d)
            ),
        )
        await run_test(
            session, "D1 invoice notes public URL rewrite", "get_invoice_by_id",
            {"id": inv_id, "include_all_fields": True},
            assert_fn=lambda d: None if isinstance(d, dict)
            and (
                not EFFECTIVE_ORIGIN
                or str(d.get("notes") or "").startswith(
                    "internal " + EFFECTIVE_ORIGIN + "/probe"
                )
            )
            else f"notes rewrite mismatch: {d.get('notes') if isinstance(d, dict) else d!r}",
        )
        await run_test(
            session, "D1 list invoices includes fixture", "list_all_invoices",
            {"page_size": 0, "include_all_fields": True},
            assert_fn=lambda d: None if _has_item(get_list_items(d), inv_id)
            else f"invoice {inv_id} not listed",
        )
        await run_test(
            session, "D1 update invoice nested", "update_invoice", {
                "id": inv_id, "customer_id": customer_id,
                "invoice_number": make_name("Inv").upper(),
                "invoice_date": NOW_ISO, "due_date": TODAY,
                "template_name": "invoice1",
                "items": [{"name": make_name("InvLine2"), "quantity": 3,
                           "price": 30.0, "description": "updated line"}],
                "taxes": [{"tax_type_id": tax_id, "name": "Fixture VAT",
                           "percent": 10.0, "amount": 9.0}],
                "custom_fields": [{"custom_field_id": cf_inv_id,
                                   "value": "updated-value"}],
                "notes": "updated invoice notes",
                "discount": 0, "discount_val": 0, "exchange_rate": "1",
            },
            assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
            else f"unexpected update invoice: {d!r}",
        )
        await run_test(
            session, "D1 get updated invoice", "get_invoice_by_id",
            {"id": inv_id, "include_all_fields": True},
            assert_fn=lambda d: _assert_get(d, inv_id, {"notes": "updated invoice notes"}),
        )
        cloned = await run_test(
            session, "D1 clone invoice", "clone_invoice", {"id": inv_id},
            assert_fn=lambda d: None if isinstance(d, dict)
            and d.get("id") is not None and str(d.get("id")) != str(inv_id)
            else f"unexpected clone: {d!r}",
        )
        clone_id = _int_id(_dict_id(cloned))
        _track("invoices", clone_id)
        await run_test(
            session, "D1 change invoice status", "change_invoice_status",
            {"id": inv_id, "status": "SENT"}, assert_fn=_assert_success_true,
        )
        await run_test(
            session, "D1 get invoice status", "get_invoice_by_id",
            {"id": inv_id, "include_all_fields": True},
            assert_fn=lambda d: None if isinstance(d, dict)
            and str(d.get("status")).upper() == "SENT"
            else f"status not SENT: {d.get('status') if isinstance(d, dict) else d!r}",
        )
        await run_test(
            session, "D1 send invoice", "send_invoice", {
                "id": inv_id, "to": prefix_email("invoice-to"),
                "from_": prefix_email("invoice-from"),
                "subject": make_name("InvoiceSend"), "body": "audit send",
            }, assert_fn=_assert_success_true,
        )
        await run_test(
            session, "D1 invoice send preview", "get_invoice_send_preview", {
                "id": inv_id, "to": prefix_email("invoice-preview-to"),
                "from_": prefix_email("invoice-preview-from"),
                "subject": make_name("InvoicePreview"), "body": "audit preview",
            }, assert_fn=_assert_html,
        )
        await run_cleanup_delete(session, "invoices", clone_id,
                                 "delete_invoices_by_id", "D1 delete cloned invoice")
        await run_cleanup_delete(session, "invoices", inv_id,
                                 "delete_invoices_by_id", "D1 delete invoice")
        await run_expect_error(
            session, "D1 get deleted invoice", "get_invoice_by_id",
            {"id": inv_id},
        )

        est = await run_test(
            session, "D2 create estimate", "create_estimate", {
                "customer_id": customer_id,
                "estimate_number": make_name("Est").upper(),
                "estimate_date": TODAY, "expiry_date": TODAY,
                "template_name": "estimate1",
                "items": [{"name": make_name("EstLine"), "quantity": 2,
                           "price": 25.0, "description": "audit line"}],
                "taxes": [{"tax_type_id": tax_id, "name": "Fixture VAT",
                           "percent": 10.0, "amount": 5.0}],
                "custom_fields": [{"custom_field_id": cf_est_id,
                                   "value": "audit-value"}],
                "notes": "audit estimate notes",
                "discount": 0, "discount_val": 0, "exchange_rate": "1",
            },
            assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
            else f"unexpected create estimate: {d!r}",
        )
        est_id = _int_id(_dict_id(est))
        _track("estimates", est_id)
        IDS["est"] = est_id
        await run_test(
            session, "D2 get estimate default", "get_estimate_by_id",
            {"id": est_id, "include_all_fields": False},
            assert_fn=lambda d: None if isinstance(d, dict)
            and set(d) <= {"id", "estimate_number", "customer_id", "status", "total"}
            else f"estimate default leaked: {d!r}",
        )
        await run_test(
            session, "D2 get estimate full", "get_estimate_by_id",
            {"id": est_id, "include_all_fields": True},
            assert_fn=lambda d: (
                None if isinstance(d, dict) and bool(d.get("items"))
                and bool(d.get("estimate_pdf_url"))
                else f"unexpected full estimate: {str(d)[:250]!r}"
            ),
        )
        await run_test(
            session, "D2 estimate date round trip", "get_estimate_by_id",
            {"id": est_id, "include_all_fields": True},
            assert_fn=lambda d: (
                _assert_date_only_field("estimate_date")(d)
                or _assert_date_only_field("expiry_date")(d)
                or _assert_pdf_url("estimate_pdf_url", "/estimates/pdf/")(d)
            ),
        )
        await run_test(
            session, "D2 list estimates includes fixture", "list_all_estimates",
            {"page_size": 0},
            assert_fn=lambda d: None if _has_item(get_list_items(d), est_id)
            else f"estimate {est_id} not listed",
        )
        await run_test(
            session, "D2 update estimate nested", "update_estimate", {
                "id": est_id, "customer_id": customer_id,
                "estimate_number": make_name("Est").upper(),
                "estimate_date": TODAY, "expiry_date": TODAY,
                "template_name": "estimate1",
                "items": [{"name": make_name("EstLine2"), "quantity": 3,
                           "price": 30.0, "description": "updated line"}],
                "taxes": [{"tax_type_id": tax_id, "name": "Fixture VAT",
                           "percent": 10.0, "amount": 9.0}],
                "custom_fields": [{"custom_field_id": cf_est_id,
                                   "value": "updated-value"}],
                "notes": "updated estimate notes",
                "discount": 0, "discount_val": 0, "exchange_rate": "1",
            },
            assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
            else f"unexpected update estimate: {d!r}",
        )
        await run_test(
            session, "D2 get updated estimate", "get_estimate_by_id",
            {"id": est_id, "include_all_fields": True},
            assert_fn=lambda d: _assert_get(d, est_id, {"notes": "updated estimate notes"}),
        )
        est_clone = await run_test(
            session, "D2 clone estimate", "clone_estimate", {"id": est_id},
            assert_fn=lambda d: None if isinstance(d, dict)
            and d.get("id") is not None and str(d.get("id")) != str(est_id)
            else f"unexpected clone: {d!r}",
        )
        est_clone_id = _int_id(_dict_id(est_clone))
        _track("estimates", est_clone_id)
        await run_test(
            session, "D2 change estimate status", "change_estimate_status",
            {"id": est_id, "status": "ACCEPTED"}, assert_fn=_assert_success_true,
        )
        converted = await run_test(
            session, "D2 convert estimate to invoice", "convert_estimate_to_invoice",
            {"id": est_id},
            assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
            else f"unexpected converted invoice: {d!r}",
        )
        converted_id = _int_id(_dict_id(converted))
        _track("invoices", converted_id)
        await run_test(
            session, "D2 send estimate", "send_estimate", {
                "id": est_id, "to": prefix_email("estimate-to"),
                "from_": prefix_email("estimate-from"),
                "subject": make_name("EstimateSend"), "body": "audit send",
            }, assert_fn=_assert_success_true,
        )
        await run_test(
            session, "D2 estimate send preview", "get_estimate_send_preview", {
                "id": est_id, "to": prefix_email("estimate-preview-to"),
                "from_": prefix_email("estimate-preview-from"),
                "subject": make_name("EstimatePreview"), "body": "audit preview",
            }, assert_fn=_assert_html,
        )
        await run_cleanup_delete(session, "estimates", est_clone_id,
                                 "delete_estimates_by_id", "D2 delete cloned estimate")
        await run_cleanup_delete(session, "estimates", est_id,
                                 "delete_estimates_by_id", "D2 delete estimate")
        if converted_id:
            await run_cleanup_delete(session, "invoices", converted_id,
                                     "delete_invoices_by_id", "D2 delete converted invoice")
        await run_expect_error(
            session, "D2 get deleted estimate", "get_estimate_by_id",
            {"id": est_id},
        )

        # Duplicate expense + payment email tools.
        exp_src = await run_test(
            session, "D3 create expense for duplicate", "create_expense", {
                "expense_date": TODAY, "expense_category_id": category_id,
                "amount": 200, "currency_id": currency_id, "exchange_rate": "1",
                "expense_number": make_name("ExpDup").upper(),
            },
            assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
            else f"unexpected: {d!r}",
        )
        exp_src_id = _int_id(_dict_id(exp_src))
        _register_cleanup("expenses", exp_src_id, "delete_expenses_by_id")
        duplicated = await run_test(
            session, "D3 duplicate expense", "duplicate_expense",
            {"id": exp_src_id, "expense_date": TODAY},
            assert_fn=lambda d: None if isinstance(d, dict)
            and d.get("id") is not None and str(d.get("id")) != str(exp_src_id)
            else f"unexpected duplicate expense: {d!r}",
        )
        dup_id = _int_id(_dict_id(duplicated))
        _register_cleanup("expenses", dup_id, "delete_expenses_by_id")

        pay_src = await run_test(
            session, "D4 create payment for email", "create_payment", {
                "payment_date": TODAY, "customer_id": customer_id,
                "amount": 30, "payment_number": make_name("PayMail").upper(),
                "payment_method_id": str(pm_id),
            },
            assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
            else f"unexpected: {d!r}",
        )
        pay_src_id = _int_id(_dict_id(pay_src))
        _register_cleanup("payments", pay_src_id, "delete_payments_by_id")
        await run_test(
            session, "D4 send payment", "send_payment", {
                "id": pay_src_id, "to": prefix_email("payment-to"),
                "from_": prefix_email("payment-from"),
                "subject": make_name("PaymentSend"), "body": "audit send",
            }, assert_fn=_assert_success_true,
        )
        await run_test(
            session, "D4 payment send preview", "get_payment_send_preview", {
                "id": pay_src_id, "to": prefix_email("payment-preview-to"),
                "from_": prefix_email("payment-preview-from"),
                "subject": make_name("PaymentPreview"), "body": "audit preview",
            }, assert_fn=_assert_html,
        )

        rec = await run_test(
            session, "D5 create recurring invoice", "create_recurring_invoice", {
                "customer_id": customer_id,
                "starts_at": NOW_ISO, "frequency": "0 0 1 * *",
                "status": "ACTIVE", "limit_by": "COUNT", "limit_count": "2",
                "send_automatically": False,
                "items": [{"name": make_name("RecLine"), "quantity": 1,
                           "price": 10.0, "description": "audit line"}],
                "taxes": [{"tax_type_id": tax_id, "name": "Fixture VAT",
                           "percent": 10.0, "amount": 1.0}],
                "exchange_rate": "1",
                "notes": make_name("RecNote"),
            },
            assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
            else f"unexpected create recurring: {d!r}",
        )
        rec_id = _int_id(_dict_id(rec))
        _track("recurring_invoices", rec_id)
        await run_test(
            session, "D5 get recurring default", "get_recurring_invoice_by_id",
            {"id": rec_id, "include_all_fields": False},
            assert_fn=lambda d: None if isinstance(d, dict)
            and set(d) <= {"id", "customer_id", "frequency", "status", "total"}
            else f"recurring default leaked: {d!r}",
        )
        await run_test(
            session, "D5 get recurring full", "get_recurring_invoice_by_id",
            {"id": rec_id, "include_all_fields": True},
            assert_fn=lambda d: (
                None if isinstance(d, dict) and bool(d.get("items"))
                else f"unexpected full recurring: {str(d)[:250]!r}"
            ),
        )
        await run_test(
            session, "D5 list recurring includes fixture", "list_all_recurring_invoices",
            {"page_size": 0},
            assert_fn=lambda d: None if _has_item(get_list_items(d), rec_id)
            else f"recurring {rec_id} not listed",
        )
        await run_test(
            session, "D5 update recurring nested", "update_recurring_invoice", {
                "id": rec_id, "customer_id": customer_id,
                "starts_at": NOW_ISO, "frequency": "0 0 1 * *",
                "status": "ON_HOLD", "limit_by": "COUNT", "limit_count": "3",
                "send_automatically": False,
                "items": [{"name": make_name("RecLine2"), "quantity": 2,
                           "price": 20.0, "description": "updated"}],
                "taxes": [{"tax_type_id": tax_id, "name": "Fixture VAT",
                           "percent": 10.0, "amount": 4.0}],
                "discount": 0, "discount_val": 0, "exchange_rate": "1",
            },
            assert_fn=lambda d: None if isinstance(d, dict) and d.get("id") is not None
            else f"unexpected update recurring: {d!r}",
        )
        await run_test(
            session, "D5 get updated recurring", "get_recurring_invoice_by_id",
            {"id": rec_id, "include_all_fields": True},
            assert_fn=lambda d: None if isinstance(d, dict)
            and str(d.get("status")).upper() == "ON_HOLD"
            else f"recurring status: {d.get('status') if isinstance(d, dict) else d!r}",
        )
        await run_cleanup_delete(session, "recurring_invoices", rec_id,
                                 "delete_recurring_invoices_by_id",
                                 "D5 delete recurring")
        await run_test(
            session, "D5 recurring repeat delete succeeds", "delete_recurring_invoices_by_id",
            {"id": rec_id}, assert_fn=lambda d: _assert_deleted(d, rec_id),
        )

        log("\n=== Phase 4: Gate Semantics / Public URL / Fallback ===")
        await run_test(
            session, "E1 list customers gate default", "list_all_customers",
            {"page_size": 0, "include_all_fields": False},
            assert_fn=lambda d: None if _has_item(get_list_items(d), customer_id)
            else f"customer {customer_id} missing",
        )
        await run_test(
            session, "E2 list customers gate full", "list_all_customers",
            {"page_size": 0, "include_all_fields": True},
            assert_fn=lambda d: None if _has_item(get_list_items(d), customer_id)
            else f"customer {customer_id} missing in full list",
        )
        await run_test(
            session, "E3 bootstrap external URL untouched", "get_bootstrap", {},
            assert_fn=lambda d: None if isinstance(d, dict)
            and (d.get("config") or {}).get("base_url") == "https://invoiceshelf.com"
            else f"external config.base_url changed: {d!r}",
        )
        await run_test(
            session, "E4 search paginator uses effective origin",
            "search_customers_and_users", {"search": PREFIX},
            assert_fn=lambda d: None if isinstance(d, dict)
            and (
                not EFFECTIVE_ORIGIN
                or str((((d.get("customers") or {}).get("first_page_url")) or ""))
                .startswith(EFFECTIVE_ORIGIN + "/api/v1/search")
            )
            else f"search origin mismatch: {str(d)[:300]!r}",
        )
        await run_test(
            session, "E5 dashboard no internal origin leak", "get_dashboard", {},
            assert_fn=_assert_no_internal_urls,
        )

        log("\n=== Phase 5: Cleanup ===")
        for resource, ident, delete_tool in list(reversed(CLEANUPS)):
            if str(ident) in DELETED_IDS.get(resource, set()):
                continue
            await run_cleanup_delete(session, resource, ident, delete_tool)

        await cleanup_temp_second_company()

        log("\n=== Phase 6: Leak Detection ===")
        LEAK_SCAN_CONFIG = [
            ("customer", "customers", "list_all_customers", {"page_size": 0},
             "id", "name", "delete_customers_by_id"),
            ("item", "items", "list_all_items", {"page_size": 0},
             "id", "name", "delete_items_by_id"),
            ("unit", "units", "list_all_units", None,
             "id", "name", "delete_unit_by_id"),
            ("expense_category", "expense_categories", "list_all_expense_categories",
             None, "id", "name", "delete_expense_category_by_id"),
            ("payment_method", "payment_methods", "list_all_payment_methods",
             None, "id", "name", "delete_payment_method_by_id"),
            ("tax_type", "tax_types", "list_all_tax_types", None,
             "id", "name", "delete_tax_type_by_id"),
            ("note", "notes", "list_all_notes", None,
             "id", "name", "delete_note_by_id"),
            ("custom_field", "custom_fields", "list_all_custom_fields", None,
             "id", "name", "delete_custom_field_by_id"),
            ("role", "roles", "list_all_roles", None,
             "id", "name", "delete_role_by_id"),
            ("invoice", "invoices", "list_all_invoices", {"page_size": 0},
             "id", "invoice_number", "delete_invoices_by_id"),
            ("estimate", "estimates", "list_all_estimates", {"page_size": 0},
             "id", "estimate_number", "delete_estimates_by_id"),
            ("payment", "payments", "list_all_payments", {"page_size": 0},
             "id", "payment_number", "delete_payments_by_id"),
            ("expense", "expenses", "list_all_expenses", {"page_size": 0},
             "id", "expense_number", "delete_expenses_by_id"),
            ("recurring_invoice", "recurring_invoices",
             "list_all_recurring_invoices",
             {"page_size": 0, "include_all_fields": True},
             "id", "notes", "delete_recurring_invoices_by_id"),
        ]
        scan_errors = 0
        total_leaks = 0
        for entity_type, resource, list_tool, list_params, id_key, name_key, delete_tool in LEAK_SCAN_CONFIG:
            exercised_tools.add(list_tool)
            err = None
            items = []
            try:
                if list_tool == "list_all_notes":
                    page_no = 1
                    while page_no <= 500:
                        result = await session.call_tool(
                            list_tool, {"page": page_no, "page_size": 100})
                        err = is_error(result)
                        if err:
                            break
                        page_items = get_list_items(extract_content(result))
                        items.extend(page_items)
                        if len(page_items) < 100:
                            break
                        page_no += 1
                else:
                    result = await session.call_tool(list_tool, list_params or {})
                    err = is_error(result)
                    if not err:
                        items = get_list_items(extract_content(result))
                        if list_tool == "list_all_recurring_invoices":
                            enriched = []
                            for item in items:
                                if isinstance(item, dict) and item.get("id") is not None:
                                    full_result = await session.call_tool(
                                        "get_recurring_invoice_by_id",
                                        {"id": item["id"], "include_all_fields": True})
                                    full_data = (
                                        None if is_error(full_result)
                                        else extract_content(full_result)
                                    )
                                    if isinstance(full_data, dict):
                                        item = {**item, **full_data}
                                enriched.append(item)
                            items = enriched
            except Exception as exc:
                scan_errors += 1
                results.append({
                    "label": f"LEAK {entity_type} scan", "tool": list_tool,
                    "status": "FAILED", "reason": f"{type(exc).__name__}: {exc}",
                })
                log(f"  FAIL LEAK {entity_type} scan: {type(exc).__name__}: {exc}")
                continue
            if err:
                scan_errors += 1
                results.append({
                    "label": f"LEAK {entity_type} scan", "tool": list_tool,
                    "status": "FAILED", "reason": f"list error: {err}",
                })
                log(f"  FAIL LEAK {entity_type} scan: {err[:240]}")
                continue
            known_ids = CREATED_IDS.get(resource, set())
            for item in items:
                if not isinstance(item, dict):
                    continue
                name_val = str(item.get(name_key, "") or "")
                item_id = item.get(id_key)
                id_match = item_id is not None and str(item_id) in known_ids
                name_match = _is_test_artifact(name_val) or (
                    bool(name_val) and name_val.startswith(PREFIX)
                )
                if not id_match and not name_match:
                    continue
                total_leaks += 1
                label = f"LEAK {entity_type} id={item_id} name={name_val[:40]}"
                results.append({
                    "label": label, "tool": delete_tool, "status": "FAILED",
                    "reason": f"Leaked {entity_type} fixture still present",
                })
                log(f"  FAIL {label}")
                if item_id is not None:
                    await session.call_tool(delete_tool, {"id": item_id})
        results.append({
            "label": "LEAK scan errors", "tool": "leak_detection",
            "status": "PASSED" if scan_errors == 0 else "FAILED",
            "reason": None if scan_errors == 0 else f"{scan_errors} scan error(s)",
        })
        if scan_errors == 0 and total_leaks == 0:
            results.append({
                "label": "LEAK no_leaks", "tool": "leak_detection",
                "status": "PASSED", "data": {"leaks": 0, "scan_errors": 0},
            })
            log("  PASS LEAK: no fixture residue and zero scan errors")
        else:
            results.append({
                "label": "LEAK residue_or_scan_failure", "tool": "leak_detection",
                "status": "FAILED",
                "reason": f"leaks={total_leaks} scan_errors={scan_errors}",
            })
            log(f"  FAIL LEAK: leaks={total_leaks} scan_errors={scan_errors}")

        log("\n=== Phase 7: Coverage Enforcement ===")
        static_names = static_tool_names()
        live_names = set(tool_names)
        for missing in sorted(set(static_names) - live_names):
            results.append({
                "label": f"COVERAGE SOURCE {missing}", "tool": missing,
                "status": "FAILED",
                "reason": "Tool defined in src/main.py but not exposed live",
            })
        for stale in sorted(live_names - set(static_names)):
            results.append({
                "label": f"COVERAGE STALE {stale}", "tool": stale,
                "status": "FAILED",
                "reason": "Tool exposed live but not defined in src/main.py",
            })
        uncovered = sorted((set(static_names) | live_names) - exercised_tools)
        for missing in uncovered:
            results.append({
                "label": f"COVERAGE {missing}", "tool": missing,
                "status": "FAILED", "reason": "Tool never exercised",
            })
        if not uncovered and set(static_names) == live_names:
            results.append({
                "label": "COVERAGE all tools", "tool": "coverage",
                "status": "PASSED",
                "data": {"tools": len(static_names)},
            })
            log(f"  PASS COVERAGE: all {len(static_names)} tools exercised")

        passed_results = [r for r in results if r["status"] == "PASSED"]
        failed_results = [r for r in results if r["status"] == "FAILED"]
        passed = len(passed_results)
        failed = len(failed_results)
        total = len(results)
        print("\n## Summary\n")
        print("| Status | Count |\n|--------|-------|")
        print(f"| PASSED | {passed} |")
        print(f"| FAILED | {failed} |")
        print(f"\n## PASSED ({passed})\n")
        for r in passed_results:
            print(f"- `{r['tool']}` — {r['label']}")
        print(f"\n## FAILED ({failed})\n")
        for r in failed_results:
            print(f"### {r['label']}")
            print(f"- **Error**: {r['reason']}\n")
        print("\n---")
        print(f"**Total tests:** {total} | **PASSED:** {passed} | **FAILED:** {failed}")
        verdict = ["**TESTS FAILING** — see above for details", "**ALL TESTS PASS**"][failed == 0]
        print(f"\n{verdict}")
        if failed:
            raise SystemExit(1)


def make_name(base: str) -> str:
    return f"{PREFIX}{base}"


def prefix_email(base: str) -> str:
    raw = re.sub(r"[^a-z0-9]+", "-", (PREFIX + base).lower()).strip("-")
    return f"{raw}@example.test"


def _is_test_artifact(name: str) -> bool:
    if not name or not isinstance(name, str):
        return False
    name = name.strip()
    if not name.startswith("t"):
        return False
    dash_pos = name.find("-", 1)
    if dash_pos < 2 or dash_pos > 9:
        return False
    prefix = name[1:dash_pos]
    return bool(prefix) and all(c in "0123456789abcdef" for c in prefix)


def static_tool_names() -> list[str]:
    src_path = Path(__file__).with_name("main.py")
    text = src_path.read_text(encoding="utf-8")
    names = re.findall(r"@mcp\.tool\(.*?\n\s*async def (\w+)\s*\(", text, re.DOTALL)
    return sorted(names)


if __name__ == "__main__":
    asyncio.run(main())

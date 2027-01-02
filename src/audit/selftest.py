"""Self-test for the semantic audit helpers.

Exercises real transport/decoding/projection/date/URL/guard/snapshot/tenant
helpers (no server implementation entrypoint imports and no tautological
local-only fixtures).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os

from toon_mcp import json_to_toon

from ..client import (
    COMMON_FIELDS,
    InvoiceShelfClient,
    _denormalize_response,
    _filter_fields,
    _filter_paginator,
    _normalize_datetime,
    _parse_iso_datetime,
    _validate_date_only,
    _validate_http_url,
    reset_company_id,
    set_company_id,
)
from .backend import InvoiceShelfAdapter, extract_objects
from .expect import (
    find_record_id,
    is_date_only,
    is_iso_datetime,
    require_date_only,
    require_iso_datetime,
)
from .guard import (
    IdShapeRegistry,
    LinkFieldMap,
    MutationGuard,
    canonical_target,
    is_id_like,
)
from .harness import is_benign_cleanup_error
from .mcp_client import (
    AuditError,
    ToolCall,
    _parse_sse,
    decode_value,
    normalize_records,
)
from .report import redact

TESTS: list[tuple[str, object]] = []


def selftest(name: str):
    def deco(fn):
        TESTS.append((name, fn))
        return fn
    return deco


@selftest("toon_and_list_decoding")
def check_toon() -> None:
    payload = [{"id": 1, "name": "fixture"}]
    encoded = json_to_toon(payload)
    assert decode_value(encoded) == payload
    assert normalize_records({"items": encoded}, "list_all_customers") == payload
    assert normalize_records({"data": payload}, "x") == payload
    paginator = {"customers": {"current_page": 1, "data": payload}}
    assert normalize_records(paginator, "search_customers_and_users") == payload
    try:
        normalize_records({"unexpected": 1}, "x")
    except AuditError:
        pass
    else:
        raise AssertionError("normalize_records accepted an unknown shape")


@selftest("sse_parsing")
def check_sse() -> None:
    body = (
        "event: message\n"
        'data: {"jsonrpc":"2.0","id":2,"result":{"ok":true}}\n\n'
        'data: {"jsonrpc":"2.0","method":"notifications/progress"}\n\n'
    )
    messages = _parse_sse(body)
    assert len(messages) == 2
    assert messages[0]["result"]["ok"] is True


@selftest("projection_wrapper_and_pagination_shape")
def check_projection() -> None:
    record = {
        "id": 7, "name": "fixture", "email": "f@example.test",
        "phone": None, "currency_id": 1, "extra": True,
        "password": "secret",
    }
    filtered = _filter_fields(record, COMMON_FIELDS["customer"])
    assert set(filtered) == {"id", "name", "email", "phone", "currency_id"}
    assert "extra" not in filtered and "password" not in filtered
    paginator = {"data": [record], "meta": {"total": 1}}
    filtered_page = _filter_paginator(paginator, COMMON_FIELDS["customer"])
    assert filtered_page["meta"] == {"total": 1}
    assert set(filtered_page["data"][0]) == {
        "id", "name", "email", "phone", "currency_id"}
    assert _filter_fields({"id": 1, "extra": 2}, {"id"}) == {"id": 1}
    search = {"customers": paginator, "users": []}
    assert set(search) == {"customers", "users"}


@selftest("datetime_and_date_only_validation")
def check_dates() -> None:
    parsed = _parse_iso_datetime("2026-06-22T15:00:00-04:00")
    assert parsed.utcoffset() == dt.timedelta(hours=-4)
    assert _parse_iso_datetime("2026-06-22T15:00:00Z").tzinfo is not None
    for bad in ("2026-06-22T15:00:00", "2026-06-22 15:00:00", "1782000000",
                "2026-06-22"):
        try:
            _parse_iso_datetime(bad)
        except ValueError as exc:
            assert "Timezone offset is required" in str(exc)
        else:
            raise AssertionError(f"accepted invalid datetime {bad!r}")
    assert _normalize_datetime("2026-06-22T15:00:00-04:00") == "2026-06-22 19:00:00"
    assert _normalize_datetime("2026-06-22T15:00:00Z") == "2026-06-22 15:00:00"
    assert _validate_date_only("2026-06-22") == "2026-06-22"
    for bad in ("2026-06-22T15:00:00+00:00", "2026-06-22 15:00:00", "1782000000",
                "2026-02-30"):
        try:
            _validate_date_only(bad)
        except ValueError as exc:
            assert "date-only" in str(exc)
        else:
            raise AssertionError(f"accepted invalid date-only {bad!r}")
    assert is_iso_datetime("2026-06-22T15:00:00+00:00")
    assert not is_iso_datetime("2026-06-22 15:00:00")
    assert is_date_only("2026-06-22")
    assert require_date_only("2026-06-22", "d") == "2026-06-22"
    assert require_iso_datetime("2026-06-22T15:00:00Z", "t").endswith("Z")


@selftest("response_timestamp_and_public_url_rewriting")
def check_response_and_urls() -> None:
    base = "http://internal-api:8080"
    public = "https://public.example.com"
    old_public = os.environ.pop("INVOICESHELF_PUBLIC_URL", None)
    try:
        os.environ["INVOICESHELF_PUBLIC_URL"] = public
        client = InvoiceShelfClient(base_url=base)
        path = client._rewrite_public_urls({
            "a": f"{base}/x",
            "b": f"{base}",
            "c": f"{base}.evil.example/path",
            "d": f"{public}/already",
            "e": f"prefix {base}?q=1",
            "f": json.dumps({"link": f"{base}/y"}),
        })
        assert path["a"] == f"{public}/x"
        assert path["b"] == public
        assert path["c"] == f"{base}.evil.example/path"
        assert path["d"] == f"{public}/already"
        assert path["e"] == f"prefix {public}?q=1"
        os.environ["INVOICESHELF_PUBLIC_URL"] = public
        client2 = InvoiceShelfClient(base_url=base)
        out = client2._rewrite_public_urls({"x": f"{public}/already",
                                            "y": f"{base}/one"})
        assert out["x"] == f"{public}/already"
        assert out["y"] == f"{public}/one"
        assert f"{public}/{public}" not in out["y"]
    finally:
        os.environ.pop("INVOICESHELF_PUBLIC_URL", None)
        if old_public is not None:
            os.environ["INVOICESHELF_PUBLIC_URL"] = old_public
    denorm = _denormalize_response({
        "created_at": "2026-06-22T15:00:00.000000Z",
        "space_time": "2026-06-22 15:00:00",
        "date_only": "2026-06-22",
        "invoice_date": "2027-01-02T00:00:00+00:00",
    })
    assert denorm["created_at"] == "2026-06-22T15:00:00+00:00"
    assert denorm["space_time"] == "2026-06-22T15:00:00+00:00"
    assert denorm["date_only"] == "2026-06-22"
    assert denorm["invoice_date"] == "2027-01-02T00:00:00+00:00"
    try:
        _validate_http_url("ftp://example.test", "X_URL")
    except ValueError:
        pass
    else:
        raise AssertionError("_validate_http_url accepted non-http scheme")


@selftest("guard_numeric_link_json_and_container")
def check_guard() -> None:
    assert is_id_like(3) == "3"
    assert is_id_like("3") == "3"
    assert is_id_like(" 42 ") == "42"
    assert is_id_like(True) is None
    assert is_id_like(3.5) is None
    shapes = IdShapeRegistry()
    shapes.observe_tools([
        {"name": "get_customer_by_id", "inputSchema": {
            "properties": {"id": {"type": "integer"}}}},
    ])
    assert shapes.kind("customers") == "numeric"
    assert canonical_target("customers", "3", shapes) == "3"
    guard = MutationGuard(
        mutating_tools={"update_customer", "delete_customers_by_id",
                        "create_invoice"},
        link_map=LinkFieldMap(), shapes=shapes, owned={}, allowed={},
    )
    guard.own("acct", "customers", 3)
    guard.own("acct", "tax_types", 9)
    guard.check("update_customer", {"id": 3, "name": "x"}, "acct")
    guard.check("update_customer", {"id": "3", "name": "x"}, "acct")
    for args in ({"id": 4, "name": "x"}, {"id": "4", "name": "x"}):
        try:
            guard.check("update_customer", args, "acct")
        except AuditError:
            continue
        raise AssertionError(f"allowed foreign id {args!r}")
    guard.check("create_invoice", {
        "customer_id": 3, "taxes": [{"tax_type_id": 9}],
    }, "acct")
    try:
        guard.check("create_invoice", {
            "customer_id": 3, "taxes": [{"tax_type_id": 999}],
        }, "acct")
    except AuditError as exc:
        assert "tax_types id=999" in str(exc)
    else:
        raise AssertionError("foreign nested tax id not refused")
    guard.json_keys.add("payload")
    try:
        guard.check("update_customer", {
            "id": 3, "payload": json.dumps({"invoice_id": 888}),
        }, "acct")
    except AuditError as exc:
        assert "invoices id=888" in str(exc)
    else:
        raise AssertionError("foreign JSON-string payload id not refused")
    alias = LinkFieldMap(titles={}, field_ids={})
    alias.register_field("field_link_1", "customer_id", "customers")
    assert alias.resolve("customer_id") == "customers"
    assert alias.resolve("field_link_1") == "customers"
    scoped = MutationGuard(mutating_tools={"delete_note_by_id"},
                           link_map=LinkFieldMap(), owned={}, allowed={})
    scoped.own("acct", "notes", "7", container="101")
    assert scoped._owned_contains("acct", "notes", "7", "101")
    assert not scoped._owned_contains("acct", "notes", "7", "102")


@selftest("tenant_partial_setup_teardown")
def check_partial_tenant_teardown() -> None:
    adapter = InvoiceShelfAdapter("token", base_url="http://example.invalid")
    adapter.company_currency_id = 13
    adapter.country_id = "1"
    calls: list[str] = []

    def fake_request(method: str, path: str, headers=None, **kwargs):
        calls.append(f"{method} {path}")
        if method == "POST" and path == "/api/v1/companies":
            return {"data": {"id": 61}}
        if method == "POST" and path == "/api/v1/users":
            raise AuditError("simulated user creation failure")
        return {}

    adapter._request = fake_request
    try:
        adapter._setup_tenant("partialrun")
    except Exception:
        pass
    else:
        raise AssertionError("setup should fail in simulated partial run")
    assert adapter._cleanup_handles.get("company") == "61"
    assert adapter._partial_tenant.get("company_id") == "61"

    deleted: list[str] = []

    def teardown_request(method: str, path: str, headers=None, **kwargs):
        deleted.append(f"{method} {path}")
        return {"success": True}

    adapter._request = teardown_request
    adapter._request_status = lambda *a, **k: (404, {})
    adapter._get = lambda path, params=None, headers=None: {"data": []}
    errors = adapter.teardown_tenant()
    assert not errors, f"partial teardown failed: {errors}"
    assert any("/api/v1/companies/delete" in item for item in deleted)
    assert adapter._cleanup_handles == {}

    # Fail-closed: a failing delete keeps handles and reports errors.
    adapter2 = InvoiceShelfAdapter("token", base_url="http://example.invalid")
    adapter2._partial_tenant = {"company_id": "71", "company_name": "x"}
    adapter2._cleanup_handles = {"company": "71", "company_name": "x"}

    def boom(method: str, path: str, headers=None, **kwargs):
        raise AuditError("simulated delete failure")

    adapter2._request = boom
    adapter2._request_status = lambda *a, **k: (200, {})
    errors2 = adapter2.teardown_tenant()
    assert errors2
    assert adapter2._cleanup_handles.get("company") == "71"
    adapter.close()
    adapter2.close()


@selftest("tenant_full_setup_teardown_and_backend_shapes")
def check_full_tenant_and_backend() -> None:
    adapter = InvoiceShelfAdapter("token", base_url="http://example.invalid")
    adapter.company_currency_id = 13
    adapter.country_id = "1"
    state = {"bootstrap": 0}

    def fake_request(method: str, path: str, headers=None, **kwargs):
        if method == "POST" and path == "/api/v1/companies":
            return {"data": {"id": 81}}
        if method == "POST" and path == "/api/v1/users":
            return {"data": {"id": 82}}
        if method == "POST" and path == "/api/v1/auth/login":
            return {"token": "tenant-token"}
        return {"success": True}

    def fake_status(method: str, path: str, headers=None, **kwargs):
        if method == "GET" and path == "/api/v1/bootstrap":
            if state["bootstrap"] == 0:
                state["bootstrap"] += 1
                return 200, {"current_company": {"id": 81}}
            return 401, {"message": "Unauthenticated"}
        return 404, {}

    adapter._request = fake_request
    adapter._request_status = fake_status
    adapter._get = lambda path, params=None, headers=None: {"data": []}
    adapter._setup_tenant("fullrun")
    assert adapter.tenant and adapter.tenant_token == "tenant-token"
    errors = adapter.teardown_tenant()
    assert not errors, f"full teardown failed: {errors}"
    assert adapter._cleanup_handles == {}
    adapter.close()

    assert extract_objects([{"id": 1}]) == [{"id": 1}]
    assert extract_objects({"data": [{"id": 2}]}) == [{"id": 2}]
    assert extract_objects({"data": {"data": [{"id": 3}]}}) == [{"id": 3}]
    try:
        extract_objects({"unexpected": 1})
    except AuditError:
        pass
    else:
        raise AssertionError("extract_objects accepted an unknown shape")


@selftest("cleanup_tolerance_and_report_redaction")
def check_cleanup_and_report() -> None:
    assert is_benign_cleanup_error("404 Not Found for DELETE /x")
    assert is_benign_cleanup_error("No query results for model")
    assert not is_benign_cleanup_error("422 Unprocessable Content: validation failed")
    assert not is_benign_cleanup_error("400 Bad Request: invalid payload")
    redacted = redact({"password": "x", "nested": {
        "access_token": "y", "name": "ok", "email": "e@example.test"}})
    assert redacted["password"] == "***"
    assert redacted["nested"]["access_token"] == "***"
    assert redacted["nested"]["email"] == "***"
    assert redacted["nested"]["name"] == "ok"
    call = ToolCall("x", {}, {
        "structuredContent": {"items": json_to_toon([{"id": 1}])}
    }, 0.0)
    assert call.items() == [{"id": 1}]
    assert find_record_id({"data": {"id": 9}}) == 9



class _FakeUpdateClient(InvoiceShelfClient):
    def __init__(self) -> None:
        super().__init__(base_url="http://internal-api:8080")
        self.raw_record = {
            "id": 5,
            "expense_date": "2026-01-02",
            "expense_number": "EXP-1",
            "expense_category_id": 3,
            "payment_method_id": 4,
            "amount": 12345,
            "customer_id": 7,
            "notes": "original note",
            "currency_id": 14,
            "exchange_rate": 1.5,
        }
        self.sent_body = None

    async def get(self, path: str, api_key=None, **kwargs):
        if path.endswith("/currencies"):
            return {"data": [
                {"id": 13, "code": "KES", "precision": 2},
                {"id": 14, "code": "KWD", "precision": 3},
            ]}
        if path.endswith("/bootstrap"):
            return {"current_company_currency": {"id": 13, "precision": 2}}
        return {"data": dict(self.raw_record)}

    async def put(self, path: str, api_key=None, **kwargs):
        self.sent_body = kwargs.get("json")
        return {"data": {"id": 5, **self.sent_body}}


@selftest("partial_put_preservation_helper")
def check_partial_put_helper() -> None:
    async def run() -> None:
        token = set_company_id(1)
        try:
            client = _FakeUpdateClient()
            await client._put_preserving(
                "/api/v1/expenses/5", {"notes": "updated note"},
                "token", True, "expense",
            )
            body = client.sent_body or {}
            assert body.get("notes") == "updated note"
            assert body.get("amount") == 12345
            assert isinstance(body.get("amount"), int)
            assert body.get("currency_id") == 14
            assert body.get("exchange_rate") == 1.5
            assert body.get("expense_number") == "EXP-1"
            assert body.get("customer_id") == 7
            assert body.get("payment_method_id") == 4
            assert body.get("expense_category_id") == 3
            assert body.get("expense_date") == "2026-01-02"

            client.sent_body = None
            await client._put_preserving(
                "/api/v1/expenses/5", {"amount": 7.777},
                "token", True, "expense",
            )
            body = client.sent_body or {}
            assert body.get("amount") == 7777
            assert isinstance(body.get("amount"), int)
            assert body.get("notes") == "original note"
            assert body.get("expense_number") == "EXP-1"
            assert body.get("customer_id") == 7
            assert body.get("payment_method_id") == 4
            assert body.get("currency_id") == 14
            assert body.get("exchange_rate") == 1.5

            client.sent_body = None
            try:
                await client._put_preserving(
                    "/api/v1/expenses/5", {"currency_id": 13},
                    "token", True, "expense",
                )
            except ValueError as exc:
                assert "requires explicit amount and exchange_rate" in str(exc)
            else:
                raise AssertionError("currency change without amount/rate accepted")
            assert client.sent_body is None

            await client._put_preserving(
                "/api/v1/expenses/5",
                {"currency_id": 13, "amount": 12.34, "exchange_rate": "2"},
                "token", True, "expense",
            )
            body = client.sent_body or {}
            assert body.get("currency_id") == 13
            assert body.get("amount") == 1234
            assert isinstance(body.get("amount"), int)
            assert body.get("exchange_rate") == "2"
            assert body.get("notes") == "original note"
            assert body.get("expense_number") == "EXP-1"
        finally:
            reset_company_id(token)

    asyncio.run(run())


class _GuardClient(InvoiceShelfClient):
    def __init__(self, ids: list[int]) -> None:
        super().__init__(base_url="http://internal-api:8080")
        self.ids = ids
        self.calls = 0
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def get(self, path: str, api_key=None, **kwargs):
        self.calls += 1
        self.started.set()
        await self.release.wait()
        return {"data": [{"id": item_id} for item_id in self.ids]}


@selftest("membership_guard_concurrency_fail_closed")
def check_membership_guard_concurrency() -> None:
    async def run() -> None:
        token = set_company_id(1)
        try:
            client = _GuardClient([1])
            first = asyncio.create_task(
                client._validate_company_access("tok", 999999999)
            )
            await client.started.wait()
            second = asyncio.create_task(
                client._validate_company_access("tok", 999999999)
            )
            await asyncio.sleep(0)
            assert not second.done(), (
                "concurrent caller returned before in-flight validation finished"
            )
            client.release.set()
            results = await asyncio.gather(first, second, return_exceptions=True)
            assert all(
                isinstance(result, ValueError)
                and "not accessible" in str(result)
                for result in results
            ), results
            assert client.calls == 1, client.calls
            try:
                await client._validate_company_access("tok", 999999999)
            except ValueError:
                pass
            else:
                raise AssertionError("cached inaccessible company was allowed")
            assert client.calls == 1

            ok_client = _GuardClient([1, 2])
            ok_first = asyncio.create_task(
                ok_client._validate_company_access("tok", 2)
            )
            await ok_client.started.wait()
            ok_second = asyncio.create_task(
                ok_client._validate_company_access("tok", 2)
            )
            await asyncio.sleep(0)
            assert not ok_second.done(), (
                "concurrent caller bypassed pending membership validation"
            )
            ok_client.release.set()
            ok_results = await asyncio.gather(
                ok_first, ok_second, return_exceptions=True
            )
            assert ok_results == [None, None], ok_results
            assert ok_client.calls == 1, ok_client.calls
            await ok_client._validate_company_access("tok", 2)
            assert ok_client.calls == 1
        finally:
            reset_company_id(token)

    asyncio.run(run())


class _BootstrapClient(InvoiceShelfClient):
    def __init__(self) -> None:
        super().__init__(base_url="http://internal-api:8080")
        self.script: list[object] = []

    async def get(self, path: str, api_key=None, **kwargs):
        if path.endswith("/bootstrap"):
            item = self.script.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        raise AssertionError(f"unexpected path {path}")


@selftest("company_state_propagates_and_never_negative_caches")
def check_company_state_errors() -> None:
    async def run() -> None:
        token = set_company_id(1)
        try:
            client = _BootstrapClient()
            key = client._state_key("tok")
            client.script = [
                ValueError(
                    "company_id 999999999 is not accessible for the authenticated user"
                )
            ]
            try:
                await client.resolve_company_currency_id("tok")
            except ValueError as exc:
                assert "not accessible" in str(exc)
            else:
                raise AssertionError("membership error was masked")
            assert key not in client._bootstrap_cache
            client.script = [RuntimeError("bootstrap unavailable")]
            try:
                await client._get_company_state("tok")
            except RuntimeError as exc:
                assert "unavailable" in str(exc)
            else:
                raise AssertionError("transient bootstrap error was swallowed")
            assert key not in client._bootstrap_cache
            client.script = [
                {"current_company_currency": {"id": 14, "precision": 3}}
            ]
            state = await client._get_company_state("tok")
            assert state == {"precision": 3, "currency_id": 14}, state
            assert client._bootstrap_cache[key] == state
            assert await client.resolve_company_currency_id("tok") == 14
            assert client.script == []
        finally:
            reset_company_id(token)

    asyncio.run(run())


@selftest("derived_currency_rejection_and_customer_currency_change")
def check_derived_currency_and_customer_change() -> None:
    async def run() -> None:
        token = set_company_id(1)
        try:
            base_raw = {
                "id": 5, "notes": "orig", "currency_id": 13,
                "exchange_rate": "1.5", "amount": 5000,
                "payment_date": "2026-01-02", "payment_number": "PAY-1",
                "customer_id": 7, "payment_method_id": 4, "total": 5000,
                "invoice_number": "INV-1", "invoice_date": "2026-01-02",
                "due_date": "2026-01-02", "estimate_number": "EST-1",
                "estimate_date": "2026-01-02", "expiry_date": "2026-01-02",
                "frequency": "0 0 1 * *", "status": "ACTIVE",
                "limit_by": "COUNT", "limit_count": "2",
                "starts_at": "2026-01-02 00:00:00",
                "send_automatically": False, "discount": 0,
                "discount_val": 0, "sub_total": 5000, "tax": 0,
                "tax_included": False, "tax_per_item": False,
                "discount_per_item": False, "items": [], "taxes": [],
                "reference_number": "R1", "template_name": "invoice1",
            }
            cases = [
                ("update_payment",
                 {"currency_id": 14, "amount": 50.0, "exchange_rate": "2"}),
                ("update_invoice",
                 {"currency_id": 14, "total": 50.0, "exchange_rate": "2"}),
                ("update_estimate",
                 {"currency_id": 14, "total": 50.0, "exchange_rate": "2"}),
                ("update_recurring_invoice",
                 {"currency_id": 14, "total": 50.0, "exchange_rate": "2"}),
            ]
            for method, payload in cases:
                client = _FakeUpdateClient()
                client.raw_record = dict(base_raw)
                try:
                    await getattr(client, method)(5, payload, "token")
                except ValueError as exc:
                    assert "derived from the customer's currency" in str(exc), str(exc)
                else:
                    raise AssertionError(f"{method} accepted currency change")
                assert client.sent_body is None, f"{method} sent PUT"

            client = _FakeUpdateClient()
            client.raw_record = dict(base_raw)
            await client.update_payment(
                5, {"currency_id": "13", "amount": 50.0, "notes": "eq"}, "token"
            )
            body = client.sent_body or {}
            assert int(body.get("currency_id")) == 13 and body.get("amount") == 5000, body
            assert body.get("notes") == "eq"

            customer_raw = {
                "id": 5, "name": "Cust", "email": "c@example.test",
                "phone": "555", "company_name": "Co", "contact_name": "P",
                "website": "https://x", "prefix": "C", "tax_id": "T",
                "enable_portal": True, "currency_id": 1,
                "estimate_prefix": "E", "payment_prefix": "P",
                "invoice_prefix": "I",
                "billing": {"name": "B", "city": "X"},
                "shipping": {"name": "S", "zip": "1"},
            }
            customer_client = _FakeUpdateClient()
            customer_client.raw_record = customer_raw
            await customer_client.update_customer(5, {"currency_id": 14}, "token")
            cbody = customer_client.sent_body or {}
            assert cbody.get("currency_id") == 14, cbody
            assert cbody.get("name") == "Cust" and cbody.get("email") == "c@example.test"
            assert cbody.get("phone") == "555" and cbody.get("website") == "https://x"
            assert cbody.get("billing", {}).get("name") == "B"
            assert cbody.get("shipping", {}).get("zip") == "1"
        finally:
            reset_company_id(token)

    asyncio.run(run())


def main() -> int:
    failures = 0
    for name, fn in TESTS:
        try:
            fn()
        except Exception as exc:
            failures += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    passed = len(TESTS) - failures
    print(f"{passed} self-tests passed")
    if failures:
        print(f"{failures} self-tests failed")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

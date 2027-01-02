import asyncio
import copy
import datetime as dt
import os
import re
from contextvars import ContextVar
from typing import Any, Optional
from urllib.parse import urlsplit

import httpx

_current_company_id: ContextVar[Optional[int]] = ContextVar(
    "invoiceshelf_company_id", default=None
)


def set_company_id(company_id: Optional[int]):
    return _current_company_id.set(company_id)


def reset_company_id(token: Any) -> None:
    _current_company_id.reset(token)


def get_company_id() -> Optional[int]:
    return _current_company_id.get()


COMMON_FIELDS: dict[str, set[str]] = {
    "customer": {"id", "name", "email", "currency_id", "phone"},
    "item": {"id", "name", "price", "unit_id", "currency_id"},
    "unit": {"id", "name"},
    "invoice": {"id", "invoice_number", "customer_id", "status", "paid_status", "total"},
    "estimate": {"id", "estimate_number", "customer_id", "status", "total"},
    "expense": {"id", "expense_date", "amount", "expense_category_id", "customer_id"},
    "expense_category": {"id", "name", "description", "company_id"},
    "payment": {"id", "payment_number", "customer_id", "invoice_id", "amount", "payment_date"},
    "payment_method": {"id", "name", "type"},
    "custom_field": {"id", "name", "label", "model_type", "type"},
    "tax_type": {"id", "name", "calculation_type", "percent"},
    "note": {"id", "name", "type", "is_default"},
    "role": {"id", "name", "title"},
    "recurring_invoice": {"id", "customer_id", "frequency", "status", "total"},
    "company": {"id", "name", "slug", "owner_id"},
    "currency": {"id", "name", "code"},
    "country": {"id", "name", "code"},
    "user": {"id", "name", "email", "role"},
    "timezone": {"value", "key"},
    "date_format": {"display_date", "carbon_format_value", "moment_format_value"},
    "time_format": {"display_time", "carbon_format_value", "moment_format_value"},
    "ability": {"name", "ability", "model"},
    "invoice_template": {"name"},
    "estimate_template": {"name"},
}

MONEY_FIELDS: set[str] = {
    "price", "amount", "sub_total", "total", "tax", "due_amount",
    "base_price", "base_sub_total", "base_total", "base_tax", "base_due_amount",
    "base_discount_val",
    "total_amount_due", "total_sales", "total_receipts", "total_expenses",
    "total_net_income", "invoice_totals", "expense_totals", "receipt_totals",
    "net_income_totals",
}

PREFIX = "/api/v1"


def _filter_fields(data: Any, common_set: set[str]) -> Any:
    if isinstance(data, dict):
        return {k: v for k, v in data.items() if k in common_set}
    if isinstance(data, list):
        return [_filter_fields(item, common_set) for item in data]
    return data


def _strip_roles(data: Any) -> Any:
    """Recursively remove the token-heavy 'roles' key from any dict."""
    if isinstance(data, dict):
        return {k: _strip_roles(v) for k, v in data.items() if k != "roles"}
    if isinstance(data, list):
        return [_strip_roles(item) for item in data]
    return data


def _money_amount(value: Any) -> Optional[float]:
    """Return a numeric amount for an int/float or a numeric string, else None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        s = value.strip()
        if s and re.fullmatch(r"[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", s):
            try:
                return float(s)
            except ValueError:
                return None
    return None


def _convert_money(amount: float, factor: float, precision: int, is_outbound: bool) -> Any:
    """Convert a single money amount between minor units (cents) and whole units."""
    if is_outbound:
        return int(round(amount * factor))
    value = round(amount / factor, precision)
    if float(value).is_integer():
        return int(value)
    return value


def _apply_money_factor(data: Any, factor: float, precision: int, is_outbound: bool = False) -> None:
    """Apply factor to MONEY_FIELDS in a single dict node. Does NOT recurse."""
    if not isinstance(data, dict):
        return
    for k, v in list(data.items()):
        money_field = k in MONEY_FIELDS or (
            k == "discount_val"
            and _money_amount(v) is not None
            and data.get("discount_type") == "fixed"
        )
        if not money_field:
            continue
        if isinstance(v, (list, tuple)):
            converted: list[Any] = []
            for x in v:
                amt = _money_amount(x)
                if amt is None:
                    converted.append(x)
                else:
                    converted.append(_convert_money(amt, factor, precision, is_outbound))
            data[k] = converted
        else:
            amt = _money_amount(v)
            if amt is not None:
                data[k] = _convert_money(amt, factor, precision, is_outbound)


DATE_ONLY_FIELDS: set[str] = {
    "due_date", "estimate_date", "expiry_date", "expense_date",
    "payment_date", "limit_date",
}
DATETIME_FIELDS: set[str] = {"invoice_date", "starts_at"}

_ISO_DATETIME_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[+-]\d{2}:\d{2}|Z)$"
)
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _parse_iso_datetime(value: str) -> dt.datetime:
    if not isinstance(value, str) or not _ISO_DATETIME_RE.match(value):
        raise ValueError(
            f"Invalid datetime: {value!r}. Timezone offset is required. "
            "Must use format: 2026-06-22T15:00:00-04:00"
        )
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def _validate_date_only(value: str) -> str:
    if not isinstance(value, str) or not _ISO_DATE_RE.match(value):
        raise ValueError(
            f"Invalid date: {value!r}. Must use date-only format: 2026-06-22"
        )
    try:
        dt.date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(
            f"Invalid date: {value!r}. Must use date-only format: 2026-06-22"
        ) from exc
    return value


def _normalize_datetime(value: str) -> str:
    """Validate ISO 8601 input with offset and return UTC backend wire format."""
    parsed = _parse_iso_datetime(value).astimezone(dt.timezone.utc)
    return parsed.strftime("%Y-%m-%d %H:%M:%S")


def _denormalize_datetime(value: str) -> str:
    """Normalize backend/ISO timestamps to ISO 8601 with an explicit +00:00 offset."""
    parsed: Optional[dt.datetime] = None
    if re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)?$", value):
        parsed = dt.datetime.fromisoformat(value)
    elif _ISO_DATETIME_RE.match(value):
        try:
            parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return value
    if parsed is not None:
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    return value


def _denormalize_response(data: Any) -> Any:
    if isinstance(data, dict):
        return {k: _denormalize_response(v) for k, v in data.items()}
    if isinstance(data, list):
        return [_denormalize_response(item) for item in data]
    if isinstance(data, str):
        return _denormalize_datetime(data)
    return data


def _validate_http_url(value: str, env_name: str) -> str:
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError(
            f"{env_name} must be an http:// or https:// URL with a host: {value!r}"
        )
    return value.rstrip("/")


def _filter_paginator(paginator: Any, common: set[str]) -> Any:
    if isinstance(paginator, dict) and isinstance(paginator.get("data"), list):
        result = dict(paginator)
        result["data"] = _filter_fields(paginator["data"], common)
        return result
    if isinstance(paginator, list):
        return _filter_fields(paginator, common)
    return paginator



def _pagination_params(page: Any, page_size: Any) -> dict[str, str]:
    if isinstance(page, bool) or not isinstance(page, int) or page < 0:
        raise ValueError(f"Invalid page: {page!r}. Must be an integer >= 0 (0 uses default).")
    if (
        isinstance(page_size, bool)
        or not isinstance(page_size, int)
        or page_size < 0
        or page_size > 500
    ):
        raise ValueError(
            f"Invalid page_size: {page_size!r}. Must be 0 (all) or an integer 1-500."
        )
    params: dict[str, str] = {}
    if page_size > 0:
        params["limit"] = str(page_size)
        params["page"] = str(page if page > 0 else 1)
    else:
        params["limit"] = "all"
    return params


_BACKEND_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
_LINE_ITEM_FIELDS = (
    "name", "description", "price", "quantity", "discount_type",
    "discount_val", "tax", "item_id", "unit_name",
)
_TAX_PAYLOAD_FIELDS = (
    "tax_type_id", "name", "percent", "amount", "calculation_type",
    "fixed_amount", "compound_tax", "collective_tax",
)
_ADDRESS_FIELDS = (
    "name", "address_street_1", "address_street_2", "city", "state",
    "country_id", "zip", "phone", "fax",
)


def _map_line_item(raw: dict[str, Any]) -> dict[str, Any]:
    out = {
        key: copy.deepcopy(raw[key]) for key in _LINE_ITEM_FIELDS if key in raw
    }
    out.setdefault("discount_val", 0)
    out.setdefault("discount_type", "none")
    out.setdefault("tax", 0)
    if isinstance(raw.get("taxes"), list):
        out["taxes"] = [
            _map_tax(tax) for tax in raw["taxes"] if isinstance(tax, dict)
        ]
    return out


def _map_tax(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        key: copy.deepcopy(raw[key]) for key in _TAX_PAYLOAD_FIELDS if key in raw
    }


def _map_abilities(raw: list[Any]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for item in raw:
        if isinstance(item, str):
            out.append({"ability": item})
        elif isinstance(item, dict):
            ability = item.get("ability") or item.get("name")
            if ability:
                out.append({"ability": str(ability)})
    return out


def _map_address(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        key: copy.deepcopy(raw[key]) for key in _ADDRESS_FIELDS if key in raw
    }


def _preserve_wire_value(field: str, value: Any) -> Any:
    if isinstance(value, str):
        if field in DATETIME_FIELDS and not _BACKEND_DATETIME_RE.match(value):
            try:
                parsed = _parse_iso_datetime(value) if _ISO_DATETIME_RE.match(value) else dt.datetime.fromisoformat(
                    value.replace("Z", "+00:00")
                )
                if parsed.tzinfo is not None:
                    parsed = parsed.astimezone(dt.timezone.utc)
                return parsed.strftime("%Y-%m-%d %H:%M:%S")
            except ValueError:
                return value
        if field in DATE_ONLY_FIELDS and len(value) > 10 and value[4] == "-" and value[7] == "-":
            return value[:10]
    return copy.deepcopy(value)


def _normalize_changes(payload: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in payload.items():
        if isinstance(value, str) and value:
            if key in DATETIME_FIELDS:
                result[key] = _normalize_datetime(value)
                continue
            if key in DATE_ONLY_FIELDS:
                result[key] = _validate_date_only(value)
                continue
        result[key] = copy.deepcopy(value)
    return result


class InvoiceShelfClient:

    def __init__(self, base_url: Optional[str] = None):
        raw_base = base_url or os.getenv("INVOICESHELF_BASE_URL", "")
        if not raw_base:
            raise ValueError(
                "InvoiceShelf URL required. Set INVOICESHELF_BASE_URL env var "
                "or pass base_url."
            )
        self.base_url = _validate_http_url(raw_base, "INVOICESHELF_BASE_URL")
        raw_public = os.getenv("INVOICESHELF_PUBLIC_URL", "").strip()
        self.public_url = (
            _validate_http_url(raw_public, "INVOICESHELF_PUBLIC_URL")
            if raw_public
            else self.base_url
        )
        self._internal_origin_re = re.compile(
            re.escape(self.base_url) + r"(?=$|[/?#\"'\s<])"
        )
        # When a public URL is configured, forward its origin to the backend via
        # Host / X-Forwarded-Proto so the backend builds links (JSON responses
        # AND email bodies) with the public-facing origin instead of the internal
        # Docker host. The backend derives links from the request Host header.
        self._public_headers: dict[str, str] = {}
        if self.public_url != self.base_url:
            parts = urlsplit(self.public_url)
            self._public_headers["Host"] = parts.netloc
            self._public_headers["X-Forwarded-Proto"] = parts.scheme.lower()
            if parts.port:
                self._public_headers["X-Forwarded-Port"] = str(parts.port)
        # All company-dependent state is keyed by (api_key, company_id) so
        # switching companies in one process never leaks currency/precision
        # state between tenants. No shared mutable currency attributes.
        self._currencies_by_id: dict[tuple[str, Optional[int]], dict[int, dict]] = {}
        self._bootstrap_cache: dict[tuple[str, Optional[int]], dict[str, Any]] = {}
        self._membership_cache: dict[tuple[str, int], bool] = {}
        self._membership_inflight: dict[tuple[str, int], asyncio.Future] = {}

    def _state_key(self, api_key: Optional[str] = None) -> tuple[str, Optional[int]]:
        return (api_key or "", _current_company_id.get())

    def _get_headers(self, api_key: Optional[str] = None) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        company_id = _current_company_id.get()
        if company_id is not None:
            headers["company"] = str(company_id)
        return headers

    async def _validate_company_access(self, api_key: Optional[str], company_id: int) -> None:
        key = (api_key or "", company_id)
        cached = self._membership_cache.get(key)
        if cached is True:
            return
        if cached is False:
            raise ValueError(
                f"company_id {company_id} is not accessible for the authenticated user"
            )
        loop = asyncio.get_running_loop()
        inflight = self._membership_inflight.get(key)
        if inflight is not None and (
            inflight.done() or inflight.get_loop() is not loop
        ):
            inflight = None
        if inflight is not None:
            # Await the same validation result; never allow a concurrent caller
            # to bypass a membership check that is still in flight.
            result = await asyncio.shield(inflight)
            if isinstance(result, BaseException):
                raise result
            if result is True:
                return
            raise ValueError(
                f"company_id {company_id} is not accessible for the authenticated user"
            )
        future: asyncio.Future = loop.create_future()
        self._membership_inflight[key] = future
        try:
            data = await self.get(
                f"{PREFIX}/companies", api_key, convert_money=False,
                rewrite_urls=False,
            )
            companies = self._unwrap(data)
            ids: set[int] = set()
            for item in companies if isinstance(companies, list) else []:
                if isinstance(item, dict) and item.get("id") is not None:
                    try:
                        ids.add(int(item["id"]))
                    except (TypeError, ValueError):
                        continue
            ok = company_id in ids
        except asyncio.CancelledError:
            err = RuntimeError(
                f"company_id {company_id} membership validation was cancelled"
            )
            if not future.done():
                future.set_result(err)
            raise
        except BaseException as exc:
            if not future.done():
                future.set_result(exc)
            raise
        finally:
            if self._membership_inflight.get(key) is future:
                del self._membership_inflight[key]
        self._membership_cache[key] = ok
        if ok:
            if not future.done():
                future.set_result(True)
            return
        err = ValueError(
            f"company_id {company_id} is not accessible for the authenticated user"
        )
        if not future.done():
            future.set_result(err)
        raise err

    async def request(self, method: str, path: str, api_key: Optional[str] = None, keep_roles: bool = False, convert_money: bool = True, rewrite_urls: bool = True, **kwargs: Any) -> Any:
        url = f"{self.base_url}{path}"
        company_id = _current_company_id.get()
        if (
            company_id is not None
            and path not in (f"{PREFIX}/companies", "/api/ping")
        ):
            await self._validate_company_access(api_key, company_id)
        headers = self._get_headers(api_key)
        headers.update(self._public_headers)
        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.request(method, url, headers=headers, **kwargs)
            attempt = 0
            while response.status_code == 429 and attempt < 3:
                attempt += 1
                retry_after = response.headers.get("retry-after", "")
                try:
                    delay = min(65.0, max(1.0, float(retry_after)))
                except ValueError:
                    delay = min(65.0, float(10 * attempt))
                import asyncio
                await asyncio.sleep(delay)
                response = await client.request(method, url, headers=headers, **kwargs)
            if response.status_code >= 400:
                body = response.text[:500]
                raise httpx.HTTPStatusError(
                    f"{response.status_code} {response.reason_phrase} for {method} {path}: {body}",
                    request=response.request, response=response,
                )
            if response.status_code == 204:
                return {}
            if response.headers.get("content-type", "").startswith("application/json"):
                data = response.json()
                # Inbound money conversion on the response
                if convert_money:
                    await self._ensure_currencies(api_key)
                    state = await self._get_company_state(api_key)
                    currencies = self._currencies_by_id.get(self._state_key(api_key), {})
                    self._inbound_money_convert(
                        data, int(state.get("precision", 2)), currencies
                    )
                if not keep_roles:
                    data = _strip_roles(data)
                if rewrite_urls:
                    data = self._rewrite_public_urls(data)
                return data
            return {"text": response.text}

    async def get(self, path: str, api_key: Optional[str] = None, **kwargs: Any) -> Any:
        return await self.request("GET", path, api_key, **kwargs)

    async def post(self, path: str, api_key: Optional[str] = None, **kwargs: Any) -> Any:
        return await self.request("POST", path, api_key, **kwargs)

    async def put(self, path: str, api_key: Optional[str] = None, **kwargs: Any) -> Any:
        return await self.request("PUT", path, api_key, **kwargs)

    async def delete(self, path: str, api_key: Optional[str] = None, **kwargs: Any) -> Any:
        return await self.request("DELETE", path, api_key, **kwargs)

    def _unwrap(self, data: Any) -> Any:
        if isinstance(data, dict) and "data" in data:
            return data["data"]
        return data

    def _apply(self, data: Any, api_key: Optional[str] = None, include_all_fields: bool = False, resource_key: str = "") -> Any:
        result = self._unwrap(data)
        if not include_all_fields and resource_key:
            result = _filter_fields(result, COMMON_FIELDS[resource_key])
        return _denormalize_response(result)

    async def _normalize_payload(self, payload: dict[str, Any], api_key: Optional[str] = None) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for k, v in payload.items():
            if isinstance(v, str) and v:
                if k in DATETIME_FIELDS:
                    result[k] = _normalize_datetime(v)
                    continue
                if k in DATE_ONLY_FIELDS:
                    result[k] = _validate_date_only(v)
                    continue
            result[k] = copy.deepcopy(v)
        if api_key:
            await self._ensure_currencies(api_key)
            state = await self._get_company_state(api_key)
            currencies = self._currencies_by_id.get(self._state_key(api_key), {})
            self._outbound_money_convert(
                result, int(state.get("precision", 2)), currencies
            )
        return result

    def _rewrite_public_urls(self, data: Any) -> Any:
        """Rewrite internal base-origin URLs to the public origin at URL-origin boundaries."""
        if self.public_url == self.base_url:
            return data
        if isinstance(data, dict):
            return {k: self._rewrite_public_urls(v) for k, v in data.items()}
        if isinstance(data, list):
            return [self._rewrite_public_urls(item) for item in data]
        if isinstance(data, str) and self.base_url in data:
            return self._internal_origin_re.sub(self.public_url, data)
        return data

    # =========================================================================
    # Currency-aware money conversion (used by request())
    # =========================================================================

    async def _ensure_currencies(self, api_key: Optional[str] = None) -> dict[int, dict]:
        key = self._state_key(api_key)
        cached = self._currencies_by_id.get(key)
        if cached is not None:
            return cached
        data = await self.get(
            f"{PREFIX}/currencies", api_key, convert_money=False, rewrite_urls=False
        )
        currencies: dict[int, dict] = {}
        for c in (self._unwrap(data) or []):
            if isinstance(c, dict) and "id" in c:
                cid = int(c["id"])
                currencies[cid] = c
        self._currencies_by_id[key] = currencies
        return currencies

    async def _get_company_state(self, api_key: Optional[str] = None) -> dict[str, Any]:
        key = self._state_key(api_key)
        cached = self._bootstrap_cache.get(key)
        if cached is not None:
            return cached
        # Propagate membership/authorization/HTTP failures instead of caching a
        # default precision; never negatively cache bootstrap state.
        data = await self.get(
            f"{PREFIX}/bootstrap", api_key, convert_money=False,
            rewrite_urls=False,
        )
        unwrapped = self._unwrap(data)
        ccc = (
            (unwrapped or {}).get("current_company_currency")
            if isinstance(unwrapped, dict) else None
        )
        if not isinstance(ccc, dict):
            ccc = {}
        precision = int(ccc.get("precision", 2)) if ccc.get("precision") is not None else 2
        currency_id = int(ccc["id"]) if ccc.get("id") is not None else None
        state = {"precision": precision, "currency_id": currency_id}
        self._bootstrap_cache[key] = state
        return state

    async def resolve_company_currency_id(self, api_key: Optional[str] = None, provided: Any = None) -> int:
        if provided not in (None, "", 0):
            return int(provided)
        state = await self._get_company_state(api_key)
        if state.get("currency_id") is None:
            raise RuntimeError("Unable to resolve company default currency; specify currency_id explicitly")
        return int(state["currency_id"])

    def _get_precision(
        self, currency_id: Any, currencies: Optional[dict[int, dict]] = None,
        default_precision: int = 2,
    ) -> int:
        if currency_id is not None:
            try:
                cid = int(currency_id)
            except (TypeError, ValueError):
                cid = None
            if cid is not None:
                pool = currencies if currencies is not None else {}
                c = pool.get(cid)
                if c:
                    return int(c.get("precision", 2))
        return default_precision

    @staticmethod
    def _dict_currency_id(data: dict[str, Any]) -> Any:
        cid = data.get("currency_id")
        if cid is None and isinstance(data.get("currency"), dict):
            cid = data["currency"].get("id")
        return cid

    def _inbound_money_convert(
        self, data: Any, default_precision: int,
        currencies: Optional[dict[int, dict]] = None,
    ) -> None:
        if isinstance(data, dict):
            cid = self._dict_currency_id(data)
            precision = (
                self._get_precision(cid, currencies, default_precision)
                if cid is not None else default_precision
            )
            _apply_money_factor(data, 10 ** precision, precision, is_outbound=False)
            for v in data.values():
                if isinstance(v, (dict, list)):
                    self._inbound_money_convert(v, precision, currencies)
        elif isinstance(data, list):
            for item in data:
                self._inbound_money_convert(item, default_precision, currencies)

    def _outbound_money_convert(
        self, data: Any, default_precision: int,
        currencies: Optional[dict[int, dict]] = None,
    ) -> None:
        if isinstance(data, dict):
            cid = self._dict_currency_id(data)
            precision = (
                self._get_precision(cid, currencies, default_precision)
                if cid is not None else default_precision
            )
            _apply_money_factor(data, 10 ** precision, precision, is_outbound=True)
            for k, v in list(data.items()):
                if isinstance(v, dict):
                    self._outbound_money_convert(v, precision, currencies)
                elif isinstance(v, list):
                    for item in v:
                        if isinstance(item, dict):
                            self._outbound_money_convert(item, precision, currencies)

    # =========================================================================
    # Partial PUT preservation (centralized helper)
    # =========================================================================

    _UPDATE_EDITABLE: dict[str, tuple[str, ...]] = {
        "customer": (
            "name", "email", "phone", "company_name", "contact_name", "website",
            "prefix", "tax_id", "enable_portal", "currency_id", "estimate_prefix",
            "payment_prefix", "invoice_prefix", "billing", "shipping",
        ),
        "item": ("name", "price", "unit_id", "description"),
        "unit": ("name",),
        "invoice": (
            "invoice_date", "due_date", "customer_id", "invoice_number",
            "reference_number", "exchange_rate", "discount", "discount_val",
            "sub_total", "total", "tax", "template_name", "notes",
            "discount_type", "tax_included", "currency_id", "tax_per_item",
            "discount_per_item", "sent", "viewed", "sales_tax_type",
            "sales_tax_address_type", "items", "taxes",
        ),
        "estimate": (
            "estimate_date", "expiry_date", "customer_id", "estimate_number",
            "reference_number", "exchange_rate", "discount", "discount_val",
            "sub_total", "total", "tax", "template_name", "notes",
            "discount_type", "tax_included", "currency_id", "tax_per_item",
            "discount_per_item", "sales_tax_type", "sales_tax_address_type",
            "items", "taxes",
        ),
        "expense": (
            "expense_date", "expense_number", "expense_category_id",
            "payment_method_id", "amount", "customer_id", "notes",
            "currency_id", "exchange_rate",
        ),
        "expense_category": ("name", "description"),
        "payment": (
            "payment_date", "customer_id", "amount", "payment_number",
            "invoice_id", "payment_method_id", "notes", "currency_id",
            "exchange_rate",
        ),
        "payment_method": ("name",),
        "custom_field": (
            "name", "label", "model_type", "order", "type", "is_required",
            "options", "placeholder",
        ),
        "tax_type": (
            "name", "calculation_type", "percent", "fixed_amount",
            "description", "compound_tax", "collective_tax",
        ),
        "note": ("type", "name", "notes", "is_default"),
        "recurring_invoice": (
            "starts_at", "send_automatically", "customer_id", "exchange_rate",
            "discount", "discount_val", "sub_total", "total", "tax", "status",
            "frequency", "limit_by", "limit_count", "limit_date", "notes",
            "discount_type", "tax_included", "template_name", "currency_id",
            "tax_per_item", "discount_per_item", "sales_tax_type",
            "sales_tax_address_type", "items", "taxes",
        ),
        "role": ("name", "abilities"),
    }

    async def _put_preserving(
        self,
        path: str,
        payload: dict[str, Any],
        api_key: Optional[str],
        include_all_fields: bool,
        resource_key: str,
        currency_change_requires: tuple[str, ...] = ("amount", "exchange_rate"),
        derived_currency: bool = False,
    ) -> Any:
        """Read raw current record (minor units), preserve all editable fields,
        overlay supplied changes (converted once from display units), and PUT.
        """
        raw_data = await self.get(
            path, api_key, convert_money=False, rewrite_urls=False
        )
        raw = self._unwrap(raw_data)
        if not isinstance(raw, dict):
            raise RuntimeError(f"Unable to read current {resource_key} record for partial update")

        raw_currency = raw.get("currency_id")
        if raw_currency is None and isinstance(raw.get("currency"), dict):
            raw_currency = raw["currency"].get("id")
        raw_currency_int: Optional[int] = None
        if raw_currency is not None:
            try:
                raw_currency_int = int(raw_currency)
            except (TypeError, ValueError):
                raw_currency_int = None

        supplied = dict(payload)
        supplied_currency = supplied.get("currency_id")
        supplied_currency_int: Optional[int] = None
        if supplied_currency not in (None, ""):
            try:
                supplied_currency_int = int(supplied_currency)
            except (TypeError, ValueError):
                supplied_currency_int = None
            if (
                derived_currency
                and supplied_currency_int is not None
                and supplied_currency_int != raw_currency_int
            ):
                raise ValueError(
                    f"Changing {resource_key} currency_id from {raw_currency_int} "
                    f"to {supplied_currency_int} is not supported: "
                    f"{resource_key} currency is derived from the customer's "
                    f"currency (update the customer's currency_id instead); "
                    f"no update was sent"
                )
            if (
                raw_currency_int is not None
                and supplied_currency_int is not None
                and supplied_currency_int != raw_currency_int
            ):
                missing = [
                    key for key in currency_change_requires
                    if supplied.get(key) in (None, "")
                ]
                if missing:
                    raise ValueError(
                        f"Changing currency_id from {raw_currency_int} to "
                        f"{supplied_currency_int} requires explicit "
                        f"{' and '.join(currency_change_requires)}; no update was sent"
                    )

        editable = self._UPDATE_EDITABLE.get(resource_key, tuple(raw.keys()))
        body: dict[str, Any] = {}
        for field in editable:
            if field == "items":
                if isinstance(raw.get("items"), list):
                    body["items"] = [
                        _map_line_item(item) for item in raw["items"]
                        if isinstance(item, dict)
                    ]
                continue
            if field == "taxes":
                if isinstance(raw.get("taxes"), list):
                    body["taxes"] = [
                        _map_tax(item) for item in raw["taxes"]
                        if isinstance(item, dict)
                    ]
                continue
            if field == "abilities":
                if isinstance(raw.get("abilities"), list):
                    body["abilities"] = _map_abilities(raw["abilities"])
                continue
            if field in ("billing", "shipping"):
                address = raw.get(field)
                if isinstance(address, dict):
                    body[field] = _map_address(address)
                continue
            if field == "currency_id":
                value = raw.get("currency_id")
                if value is None:
                    value = raw_currency_int
                if value is not None:
                    body[field] = _preserve_wire_value(field, value)
                continue
            if field not in raw:
                continue
            value = raw[field]
            if value is None:
                continue
            body[field] = _preserve_wire_value(field, value)

        await self._ensure_currencies(api_key)
        state = await self._get_company_state(api_key)
        currencies = self._currencies_by_id.get(self._state_key(api_key), {})
        if derived_currency:
            target_currency = raw_currency_int
        else:
            target_currency = (
                supplied_currency
                if supplied_currency not in (None, "")
                else raw_currency_int
            )
        target_precision = (
            self._get_precision(target_currency, currencies, int(state.get("precision", 2)))
            if target_currency is not None
            else int(state.get("precision", 2))
        )
        changes = _normalize_changes(supplied)
        conv_changes = copy.deepcopy(changes)
        if (
            "discount_val" in conv_changes
            and "discount_type" not in conv_changes
            and raw.get("discount_type") == "fixed"
        ):
            conv_changes["discount_type"] = "fixed"
        self._outbound_money_convert(conv_changes, target_precision, currencies)
        if conv_changes.get("discount_type") == "fixed" and "discount_type" not in changes:
            conv_changes.pop("discount_type", None)
        for key, value in conv_changes.items():
            body[key] = value

        data = await self.put(path, api_key, json=body)
        return self._apply(data, api_key, include_all_fields, resource_key)

    # =========================================================================
    # Customers
    # =========================================================================

    async def list_all_customers(self, api_key: Optional[str] = None, include_all_fields: bool = False, page: int = 0, page_size: int = 10) -> Any:
        params = _pagination_params(page, page_size)
        data = await self.get(f"{PREFIX}/customers", api_key, params=params or None)
        return self._apply(data, api_key, include_all_fields, "customer")

    async def get_customer_by_id(self, customer_id: int, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/customers/{customer_id}", api_key)
        return self._apply(data, api_key, include_all_fields, "customer")

    async def create_customer(self, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.post(f"{PREFIX}/customers", api_key, json=await self._normalize_payload(payload, api_key))
        return self._apply(data, api_key, include_all_fields, "customer")

    async def update_customer(self, customer_id: int, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        return await self._put_preserving(f"{PREFIX}/customers/{customer_id}", payload, api_key, include_all_fields, "customer", currency_change_requires=())

    async def delete_customers(self, ids: list[int], api_key: Optional[str] = None) -> Any:
        return await self.post(f"{PREFIX}/customers/delete", api_key, json={"ids": ids})

    async def get_customer_stats(self, customer_id: int, api_key: Optional[str] = None, previous_year: bool = False, include_all_fields: bool = False) -> Any:
        params = {"previous_year": "true" if previous_year else "false"}
        data = await self.get(f"{PREFIX}/customers/{customer_id}/stats", api_key, params=params)
        unwrapped = self._unwrap(data)
        # The backend returns the stats in the top-level "meta" (chartData)
        # alongside the customer resource "data". Preserve meta so the tool
        # actually returns the statistics, not just the customer profile.
        if isinstance(data, dict) and isinstance(unwrapped, dict) and "meta" in data:
            result = {**unwrapped, "meta": data["meta"]}
        else:
            result = unwrapped if isinstance(unwrapped, dict) else {}
        if not include_all_fields:
            meta = result.get("meta")
            result = {k: v for k, v in result.items() if k in COMMON_FIELDS["customer"]}
            if meta is not None:
                result["meta"] = meta
        return _denormalize_response(result)

    async def get_customer_roles_by_id(self, customer_id: int, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/customers/{customer_id}", api_key, keep_roles=True, convert_money=False)
        unwrapped = self._unwrap(data)
        roles = []
        if isinstance(unwrapped, dict):
            top_level = unwrapped.get("roles")
            if isinstance(top_level, list) and top_level:
                roles = top_level
            else:
                company = unwrapped.get("company")
                if isinstance(company, dict) and isinstance(company.get("roles"), list):
                    roles = company["roles"]
        if not include_all_fields:
            roles = _filter_fields(roles, COMMON_FIELDS["role"])
        return _denormalize_response({"roles": roles})

    # =========================================================================
    # Items
    # =========================================================================

    async def list_all_items(self, api_key: Optional[str] = None, include_all_fields: bool = False, page: int = 0, page_size: int = 10) -> Any:
        params = _pagination_params(page, page_size)
        data = await self.get(f"{PREFIX}/items", api_key, params=params or None)
        return self._apply(data, api_key, include_all_fields, "item")

    async def get_item_by_id(self, item_id: int, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/items/{item_id}", api_key)
        return self._apply(data, api_key, include_all_fields, "item")

    async def create_item(self, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.post(f"{PREFIX}/items", api_key, json=await self._normalize_payload(payload, api_key))
        return self._apply(data, api_key, include_all_fields, "item")

    async def update_item(self, item_id: int, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        return await self._put_preserving(f"{PREFIX}/items/{item_id}", payload, api_key, include_all_fields, "item")

    async def delete_items(self, ids: list[int], api_key: Optional[str] = None) -> Any:
        return await self.post(f"{PREFIX}/items/delete", api_key, json={"ids": ids})

    # =========================================================================
    # Units
    # =========================================================================

    async def list_all_units(self, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/units", api_key)
        return self._apply(data, api_key, include_all_fields, "unit")

    async def get_unit_by_id(self, unit_id: int, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/units/{unit_id}", api_key)
        return self._apply(data, api_key, include_all_fields, "unit")

    async def create_unit(self, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.post(f"{PREFIX}/units", api_key, json=payload)
        return self._apply(data, api_key, include_all_fields, "unit")

    async def update_unit(self, unit_id: int, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        return await self._put_preserving(f"{PREFIX}/units/{unit_id}", payload, api_key, include_all_fields, "unit")

    async def delete_unit_by_id(self, unit_id: int, api_key: Optional[str] = None) -> Any:
        return await self.delete(f"{PREFIX}/units/{unit_id}", api_key)

    # =========================================================================
    # Invoices
    # =========================================================================

    async def list_all_invoices(self, api_key: Optional[str] = None, include_all_fields: bool = False, page: int = 0, page_size: int = 10) -> Any:
        params = _pagination_params(page, page_size)
        data = await self.get(f"{PREFIX}/invoices", api_key, params=params or None)
        return self._apply(data, api_key, include_all_fields, "invoice")

    async def get_invoice_by_id(self, invoice_id: int, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/invoices/{invoice_id}", api_key)
        return self._apply(data, api_key, include_all_fields, "invoice")

    async def create_invoice(self, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.post(f"{PREFIX}/invoices", api_key, json=await self._normalize_payload(payload, api_key))
        return self._apply(data, api_key, include_all_fields, "invoice")

    async def update_invoice(self, invoice_id: int, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        return await self._put_preserving(f"{PREFIX}/invoices/{invoice_id}", payload, api_key, include_all_fields, "invoice", ("total", "exchange_rate"), derived_currency=True)

    async def delete_invoices(self, ids: list[int], api_key: Optional[str] = None) -> Any:
        return await self.post(f"{PREFIX}/invoices/delete", api_key, json={"ids": ids})

    async def send_invoice(self, invoice_id: int, payload: dict[str, Any], api_key: Optional[str] = None) -> Any:
        data = await self.post(f"{PREFIX}/invoices/{invoice_id}/send", api_key, json=payload)
        return self._unwrap(data)

    async def clone_invoice(self, invoice_id: int, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.post(f"{PREFIX}/invoices/{invoice_id}/clone", api_key)
        return self._apply(data, api_key, include_all_fields, "invoice")

    async def change_invoice_status(self, invoice_id: int, payload: dict[str, Any], api_key: Optional[str] = None) -> Any:
        data = await self.post(f"{PREFIX}/invoices/{invoice_id}/status", api_key, json=payload)
        return self._unwrap(data)

    async def list_invoice_templates(self, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/invoices/templates", api_key)
        result = self._unwrap(data)
        if not include_all_fields and isinstance(result, dict) and isinstance(result.get("invoiceTemplates"), list):
            result["invoiceTemplates"] = _filter_fields(result["invoiceTemplates"], COMMON_FIELDS["invoice_template"])
        return result

    async def get_invoice_send_preview(self, invoice_id: int, payload: dict[str, Any], api_key: Optional[str] = None) -> Any:
        params = {k: v for k, v in payload.items() if v}
        data = await self.get(f"{PREFIX}/invoices/{invoice_id}/send/preview", api_key, params=params)
        return {"html": data.get("text", "") if isinstance(data, dict) else str(data)}

    # =========================================================================
    # Estimates
    # =========================================================================

    async def list_all_estimates(self, api_key: Optional[str] = None, include_all_fields: bool = False, page: int = 0, page_size: int = 10) -> Any:
        params = _pagination_params(page, page_size)
        data = await self.get(f"{PREFIX}/estimates", api_key, params=params or None)
        return self._apply(data, api_key, include_all_fields, "estimate")

    async def get_estimate_by_id(self, estimate_id: int, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/estimates/{estimate_id}", api_key)
        return self._apply(data, api_key, include_all_fields, "estimate")

    async def create_estimate(self, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.post(f"{PREFIX}/estimates", api_key, json=await self._normalize_payload(payload, api_key))
        return self._apply(data, api_key, include_all_fields, "estimate")

    async def update_estimate(self, estimate_id: int, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        return await self._put_preserving(f"{PREFIX}/estimates/{estimate_id}", payload, api_key, include_all_fields, "estimate", ("total", "exchange_rate"), derived_currency=True)

    async def delete_estimates(self, ids: list[int], api_key: Optional[str] = None) -> Any:
        return await self.post(f"{PREFIX}/estimates/delete", api_key, json={"ids": ids})

    async def send_estimate(self, estimate_id: int, payload: dict[str, Any], api_key: Optional[str] = None) -> Any:
        data = await self.post(f"{PREFIX}/estimates/{estimate_id}/send", api_key, json=payload)
        return self._unwrap(data)

    async def clone_estimate(self, estimate_id: int, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.post(f"{PREFIX}/estimates/{estimate_id}/clone", api_key)
        return self._apply(data, api_key, include_all_fields, "estimate")

    async def change_estimate_status(self, estimate_id: int, payload: dict[str, Any], api_key: Optional[str] = None) -> Any:
        data = await self.post(f"{PREFIX}/estimates/{estimate_id}/status", api_key, json=payload)
        return self._unwrap(data)

    async def convert_estimate_to_invoice(self, estimate_id: int, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.post(f"{PREFIX}/estimates/{estimate_id}/convert-to-invoice", api_key)
        return self._apply(data, api_key, include_all_fields, "invoice")

    async def list_estimate_templates(self, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/estimates/templates", api_key)
        result = self._unwrap(data)
        if not include_all_fields and isinstance(result, dict) and isinstance(result.get("estimateTemplates"), list):
            result["estimateTemplates"] = _filter_fields(result["estimateTemplates"], COMMON_FIELDS["estimate_template"])
        return result

    async def get_estimate_send_preview(self, estimate_id: int, payload: dict[str, Any], api_key: Optional[str] = None) -> Any:
        params = {k: v for k, v in payload.items() if v}
        data = await self.get(f"{PREFIX}/estimates/{estimate_id}/send/preview", api_key, params=params)
        return {"html": data.get("text", "") if isinstance(data, dict) else str(data)}

    # =========================================================================
    # Expenses
    # =========================================================================

    async def list_all_expenses(self, api_key: Optional[str] = None, include_all_fields: bool = False, page: int = 0, page_size: int = 10) -> Any:
        params = _pagination_params(page, page_size)
        data = await self.get(f"{PREFIX}/expenses", api_key, params=params or None)
        return self._apply(data, api_key, include_all_fields, "expense")

    async def get_expense_by_id(self, expense_id: int, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/expenses/{expense_id}", api_key)
        return self._apply(data, api_key, include_all_fields, "expense")

    async def create_expense(self, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.post(f"{PREFIX}/expenses", api_key, json=await self._normalize_payload(payload, api_key))
        return self._apply(data, api_key, include_all_fields, "expense")

    async def update_expense(self, expense_id: int, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        return await self._put_preserving(f"{PREFIX}/expenses/{expense_id}", payload, api_key, include_all_fields, "expense")

    async def delete_expenses(self, ids: list[int], api_key: Optional[str] = None) -> Any:
        return await self.post(f"{PREFIX}/expenses/delete", api_key, json={"ids": ids})

    async def duplicate_expense(self, expense_id: int, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.post(f"{PREFIX}/expenses/{expense_id}/duplicate", api_key, json=await self._normalize_payload(payload, api_key))
        return self._apply(data, api_key, include_all_fields, "expense")

    # =========================================================================
    # Expense Categories
    # =========================================================================

    async def list_all_expense_categories(self, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/categories", api_key)
        return self._apply(data, api_key, include_all_fields, "expense_category")

    async def get_expense_category_by_id(self, category_id: int, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/categories/{category_id}", api_key)
        return self._apply(data, api_key, include_all_fields, "expense_category")

    async def create_expense_category(self, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.post(f"{PREFIX}/categories", api_key, json=payload)
        return self._apply(data, api_key, include_all_fields, "expense_category")

    async def update_expense_category(self, category_id: int, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        return await self._put_preserving(f"{PREFIX}/categories/{category_id}", payload, api_key, include_all_fields, "expense_category")

    async def delete_expense_category_by_id(self, category_id: int, api_key: Optional[str] = None) -> Any:
        return await self.delete(f"{PREFIX}/categories/{category_id}", api_key)

    # =========================================================================
    # Payments
    # =========================================================================

    async def list_all_payments(self, api_key: Optional[str] = None, include_all_fields: bool = False, page: int = 0, page_size: int = 10) -> Any:
        params = _pagination_params(page, page_size)
        data = await self.get(f"{PREFIX}/payments", api_key, params=params or None)
        return self._apply(data, api_key, include_all_fields, "payment")

    async def get_payment_by_id(self, payment_id: int, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/payments/{payment_id}", api_key)
        return self._apply(data, api_key, include_all_fields, "payment")

    async def create_payment(self, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.post(f"{PREFIX}/payments", api_key, json=await self._normalize_payload(payload, api_key))
        return self._apply(data, api_key, include_all_fields, "payment")

    async def update_payment(self, payment_id: int, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        return await self._put_preserving(f"{PREFIX}/payments/{payment_id}", payload, api_key, include_all_fields, "payment", derived_currency=True)

    async def delete_payments(self, ids: list[int], api_key: Optional[str] = None) -> Any:
        return await self.post(f"{PREFIX}/payments/delete", api_key, json={"ids": ids})

    async def send_payment(self, payment_id: int, payload: dict[str, Any], api_key: Optional[str] = None) -> Any:
        data = await self.post(f"{PREFIX}/payments/{payment_id}/send", api_key, json=payload)
        return self._unwrap(data)

    async def get_payment_send_preview(self, payment_id: int, payload: dict[str, Any], api_key: Optional[str] = None) -> Any:
        params = {k: v for k, v in payload.items() if v}
        data = await self.get(f"{PREFIX}/payments/{payment_id}/send/preview", api_key, params=params)
        return {"html": data.get("text", "") if isinstance(data, dict) else str(data)}

    # =========================================================================
    # Payment Methods
    # =========================================================================

    async def list_all_payment_methods(self, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/payment-methods", api_key)
        return self._apply(data, api_key, include_all_fields, "payment_method")

    async def get_payment_method_by_id(self, method_id: int, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/payment-methods/{method_id}", api_key)
        return self._apply(data, api_key, include_all_fields, "payment_method")

    async def create_payment_method(self, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.post(f"{PREFIX}/payment-methods", api_key, json=payload)
        return self._apply(data, api_key, include_all_fields, "payment_method")

    async def update_payment_method(self, method_id: int, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        return await self._put_preserving(f"{PREFIX}/payment-methods/{method_id}", payload, api_key, include_all_fields, "payment_method")

    async def delete_payment_method_by_id(self, method_id: int, api_key: Optional[str] = None) -> Any:
        return await self.delete(f"{PREFIX}/payment-methods/{method_id}", api_key)

    # =========================================================================
    # Custom Fields
    # =========================================================================

    async def list_all_custom_fields(self, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/custom-fields", api_key)
        return self._apply(data, api_key, include_all_fields, "custom_field")

    async def get_custom_field_by_id(self, field_id: int, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/custom-fields/{field_id}", api_key)
        return self._apply(data, api_key, include_all_fields, "custom_field")

    async def create_custom_field(self, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.post(f"{PREFIX}/custom-fields", api_key, json=payload)
        return self._apply(data, api_key, include_all_fields, "custom_field")

    async def update_custom_field(self, field_id: int, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        return await self._put_preserving(f"{PREFIX}/custom-fields/{field_id}", payload, api_key, include_all_fields, "custom_field")

    async def delete_custom_field_by_id(self, field_id: int, api_key: Optional[str] = None) -> Any:
        return await self.delete(f"{PREFIX}/custom-fields/{field_id}", api_key)

    # =========================================================================
    # Tax Types
    # =========================================================================

    async def list_all_tax_types(self, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/tax-types", api_key)
        return self._apply(data, api_key, include_all_fields, "tax_type")

    async def get_tax_type_by_id(self, tax_id: int, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/tax-types/{tax_id}", api_key)
        return self._apply(data, api_key, include_all_fields, "tax_type")

    async def create_tax_type(self, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.post(f"{PREFIX}/tax-types", api_key, json=payload)
        return self._apply(data, api_key, include_all_fields, "tax_type")

    async def update_tax_type(self, tax_id: int, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        return await self._put_preserving(f"{PREFIX}/tax-types/{tax_id}", payload, api_key, include_all_fields, "tax_type")

    async def delete_tax_type_by_id(self, tax_id: int, api_key: Optional[str] = None) -> Any:
        return await self.delete(f"{PREFIX}/tax-types/{tax_id}", api_key)

    # =========================================================================
    # Notes
    # =========================================================================

    async def list_all_notes(self, api_key: Optional[str] = None, include_all_fields: bool = False, page: int = 0, page_size: int = 10) -> Any:
        _pagination_params(page, page_size)
        if page_size == 0:
            items: list[Any] = []
            page_no = 1
            while page_no <= 500:
                raw = await self.get(
                    f"{PREFIX}/notes", api_key,
                    params={"limit": 100, "page": page_no},
                )
                page_items = self._unwrap(raw)
                if not isinstance(page_items, list):
                    page_items = []
                items.extend(page_items)
                meta = raw.get("meta") if isinstance(raw, dict) else None
                last_page = meta.get("last_page") if isinstance(meta, dict) else None
                if not page_items:
                    break
                if isinstance(last_page, int):
                    if page_no >= last_page:
                        break
                elif len(page_items) < 100:
                    break
                page_no += 1
            result = items
            if not include_all_fields:
                result = _filter_fields(result, COMMON_FIELDS["note"])
            return _denormalize_response(result)
        params = _pagination_params(page, page_size)
        data = await self.get(f"{PREFIX}/notes", api_key, params=params)
        return self._apply(data, api_key, include_all_fields, "note")

    async def get_note_by_id(self, note_id: int, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/notes/{note_id}", api_key)
        return self._apply(data, api_key, include_all_fields, "note")

    async def create_note(self, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.post(f"{PREFIX}/notes", api_key, json=payload)
        return self._apply(data, api_key, include_all_fields, "note")

    async def update_note(self, note_id: int, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        return await self._put_preserving(f"{PREFIX}/notes/{note_id}", payload, api_key, include_all_fields, "note")

    async def delete_note_by_id(self, note_id: int, api_key: Optional[str] = None) -> Any:
        return await self.delete(f"{PREFIX}/notes/{note_id}", api_key)

    # =========================================================================
    # Recurring Invoices
    # =========================================================================

    async def list_all_recurring_invoices(self, api_key: Optional[str] = None, include_all_fields: bool = False, page: int = 0, page_size: int = 10) -> Any:
        params = _pagination_params(page, page_size)
        data = await self.get(f"{PREFIX}/recurring-invoices", api_key, params=params or None)
        return self._apply(data, api_key, include_all_fields, "recurring_invoice")

    async def get_recurring_invoice_by_id(self, ri_id: int, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/recurring-invoices/{ri_id}", api_key)
        return self._apply(data, api_key, include_all_fields, "recurring_invoice")

    async def create_recurring_invoice(self, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.post(f"{PREFIX}/recurring-invoices", api_key, json=await self._normalize_payload(payload, api_key))
        return self._apply(data, api_key, include_all_fields, "recurring_invoice")

    async def update_recurring_invoice(self, ri_id: int, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        return await self._put_preserving(f"{PREFIX}/recurring-invoices/{ri_id}", payload, api_key, include_all_fields, "recurring_invoice", ("total", "exchange_rate"), derived_currency=True)

    async def delete_recurring_invoices(self, ids: list[int], api_key: Optional[str] = None) -> Any:
        return await self.post(f"{PREFIX}/recurring-invoices/delete", api_key, json={"ids": ids})

    # =========================================================================
    # Roles
    # =========================================================================

    async def list_all_roles(self, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/roles", api_key)
        return self._apply(data, api_key, include_all_fields, "role")

    async def get_role_by_id(self, role_id: int, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/roles/{role_id}", api_key)
        return self._apply(data, api_key, include_all_fields, "role")

    async def create_role(self, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.post(f"{PREFIX}/roles", api_key, json=payload)
        return self._apply(data, api_key, include_all_fields, "role")

    async def update_role(self, role_id: int, payload: dict[str, Any], api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        return await self._put_preserving(f"{PREFIX}/roles/{role_id}", payload, api_key, include_all_fields, "role")

    async def delete_role_by_id(self, role_id: int, api_key: Optional[str] = None) -> Any:
        return await self.delete(f"{PREFIX}/roles/{role_id}", api_key)

    # =========================================================================
    # Domain / Read Tools
    # =========================================================================

    async def check_server_status(self, api_key: Optional[str] = None) -> Any:
        ping = await self.get("/api/ping", api_key)
        try:
            ver = await self.get(f"{PREFIX}/app/version", api_key)
            return {**ping, **ver}
        except Exception:
            return ping

    async def get_dashboard(self, api_key: Optional[str] = None, previous_year: bool = False) -> Any:
        params = {"previous_year": "true" if previous_year else "false"}
        data = await self.get(f"{PREFIX}/dashboard", api_key, params=params)
        return self._unwrap(data)

    async def get_bootstrap(self, api_key: Optional[str] = None) -> Any:
        data = await self.get(f"{PREFIX}/bootstrap", api_key)
        return self._unwrap(data)

    async def search_customers_and_users(self, api_key: Optional[str] = None, search: str = "", include_all_fields: bool = False) -> Any:
        params = {"search": search} if search else None
        data = await self.get(f"{PREFIX}/search", api_key, params=params)
        result = self._unwrap(data)
        if not include_all_fields and isinstance(result, dict):
            result = dict(result)
            if "customers" in result:
                result["customers"] = _filter_paginator(result["customers"], COMMON_FIELDS["customer"])
            if "users" in result:
                result["users"] = _filter_paginator(result["users"], COMMON_FIELDS["user"])
        return _denormalize_response(result)

    async def search_users(self, api_key: Optional[str] = None, email: str = "", include_all_fields: bool = False) -> Any:
        params = {"email": email} if email else None
        data = await self.get(f"{PREFIX}/search/user", api_key, params=params)
        result = self._unwrap(data)
        if not include_all_fields and isinstance(result, dict) and "users" in result:
            result = dict(result)
            result["users"] = _filter_paginator(result["users"], COMMON_FIELDS["user"])
        return _denormalize_response(result)

    async def list_all_currencies(self, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/currencies", api_key)
        result = self._unwrap(data)
        if not include_all_fields:
            result = _filter_fields(result, COMMON_FIELDS["currency"])
        return _denormalize_response(result)

    async def list_used_currencies(self, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/currencies/used", api_key)
        result = self._unwrap(data)
        if not include_all_fields and isinstance(result, dict) and isinstance(result.get("currencies"), list):
            result["currencies"] = _filter_fields(result["currencies"], COMMON_FIELDS["currency"])
        return result

    async def list_all_countries(self, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/countries", api_key)
        result = self._unwrap(data)
        if not include_all_fields:
            result = _filter_fields(result, COMMON_FIELDS["country"])
        return _denormalize_response(result)

    async def list_timezones(self, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/timezones", api_key)
        result = self._unwrap(data)
        if not include_all_fields and isinstance(result, dict) and isinstance(result.get("time_zones"), list):
            result["time_zones"] = _filter_fields(result["time_zones"], COMMON_FIELDS["timezone"])
        return result

    async def list_date_formats(self, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/date/formats", api_key)
        result = self._unwrap(data)
        if not include_all_fields and isinstance(result, dict) and isinstance(result.get("date_formats"), list):
            result["date_formats"] = _filter_fields(result["date_formats"], COMMON_FIELDS["date_format"])
        return result

    async def list_time_formats(self, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/time/formats", api_key)
        result = self._unwrap(data)
        if not include_all_fields and isinstance(result, dict) and isinstance(result.get("time_formats"), list):
            result["time_formats"] = _filter_fields(result["time_formats"], COMMON_FIELDS["time_format"])
        return result

    async def get_next_number(self, api_key: Optional[str] = None, key: str = "", user_id: str = "", model_id: str = "") -> Any:
        params = {"key": key}
        if user_id:
            params["user_id"] = user_id
        if model_id:
            params["model_id"] = model_id
        data = await self.get(f"{PREFIX}/next-number", api_key, params=params)
        return self._unwrap(data)

    async def get_number_placeholders(self, api_key: Optional[str] = None, format_str: str = "") -> Any:
        params = {"format": format_str} if format_str else None
        data = await self.get(f"{PREFIX}/number-placeholders", api_key, params=params)
        return self._unwrap(data)

    async def get_current_company(self, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/current-company", api_key)
        result = self._unwrap(data)
        if not include_all_fields:
            result = _filter_fields(result, COMMON_FIELDS["company"])
        return _denormalize_response(result)

    async def get_company_roles_by_id(self, company_id: int, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        target_id = int(company_id)
        await self._validate_company_access(api_key, target_id)
        data = await self.get(f"{PREFIX}/companies", api_key, keep_roles=True, convert_money=False)
        companies = self._unwrap(data)
        for company in companies if isinstance(companies, list) else []:
            if isinstance(company, dict) and str(company.get("id")) == str(company_id):
                roles = company.get("roles", [])
                if not include_all_fields:
                    roles = _filter_fields(roles, COMMON_FIELDS["role"])
                return _denormalize_response({"id": company_id, "roles": roles})
        raise ValueError(
            f"company_id {company_id} is not accessible for the authenticated user"
        )

    async def get_current_user_roles(self, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/bootstrap", api_key, keep_roles=True, convert_money=False)
        unwrapped = self._unwrap(data)
        current_user = unwrapped.get("current_user", {}) if isinstance(unwrapped, dict) else {}
        if not isinstance(current_user, dict):
            current_user = {}
        roles = current_user.get("roles", [])
        if not include_all_fields:
            roles = _filter_fields(roles, COMMON_FIELDS["role"])
        return _denormalize_response({"roles": roles})

    async def list_all_companies(self, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/companies", api_key)
        result = self._unwrap(data)
        if not include_all_fields:
            result = _filter_fields(result, COMMON_FIELDS["company"])
        return _denormalize_response(result)

    async def list_abilities(self, api_key: Optional[str] = None, include_all_fields: bool = False) -> Any:
        data = await self.get(f"{PREFIX}/abilities", api_key)
        result = self._unwrap(data)
        if not include_all_fields and isinstance(result, dict) and isinstance(result.get("abilities"), list):
            result["abilities"] = _filter_fields(result["abilities"], COMMON_FIELDS["ability"])
        return result

    async def get_recurring_invoice_frequency(self, api_key: Optional[str] = None, frequency: str = "", starts_at: str = "") -> Any:
        wire_starts = _normalize_datetime(starts_at) if starts_at else starts_at
        params = {"frequency": frequency, "starts_at": wire_starts}
        data = await self.get(f"{PREFIX}/recurring-invoice-frequency", api_key, params=params)
        return _denormalize_response(self._unwrap(data))

    async def get_exchange_rate(self, currency_id: int, api_key: Optional[str] = None) -> Any:
        data = await self.get(f"{PREFIX}/currencies/{currency_id}/exchange-rate", api_key)
        return self._unwrap(data)

    async def get_active_exchange_rate_provider(self, currency_id: int, api_key: Optional[str] = None) -> Any:
        data = await self.get(f"{PREFIX}/currencies/{currency_id}/active-provider", api_key)
        return self._unwrap(data)

    async def list_used_currencies_for_exchange(self, api_key: Optional[str] = None, include_all_fields: bool = False, provider_id: str = "") -> Any:
        params = {"provider_id": provider_id} if provider_id else None
        data = await self.get(f"{PREFIX}/used-currencies", api_key, params=params)
        result = self._unwrap(data)
        if not include_all_fields and isinstance(result, dict):
            common = COMMON_FIELDS["currency"]
            for k in ("allUsedCurrencies", "activeUsedCurrencies"):
                if isinstance(result.get(k), list):
                    result[k] = _filter_fields(result[k], common)
        return result

    async def list_supported_currencies(self, api_key: Optional[str] = None, include_all_fields: bool = False, driver: str = "", key: str = "") -> Any:
        params = {"driver": driver, "key": key}
        data = await self.get(f"{PREFIX}/supported-currencies", api_key, params=params)
        result = self._unwrap(data)
        if not include_all_fields and isinstance(result, list):
            result = _filter_fields(result, COMMON_FIELDS["currency"])
        return result

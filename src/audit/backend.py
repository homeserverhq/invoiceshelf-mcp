"""Backend truth/snapshot/tenant helper for the InvoiceShelf semantic audit.

Direct REST calls are used ONLY for independent truth checks, pre/post
snapshots, disposable tenant setup/teardown, residue scans, and fixture
cleanup where the MCP surface cannot perform them. They never replace an MCP
call whose behavior is under test.
"""

from __future__ import annotations

import os
import secrets
import time
from typing import Any

import httpx

from .mcp_client import AuditError

SNAPSHOT_RESOURCES: dict[str, str] = {
    "customers": "/api/v1/customers",
    "items": "/api/v1/items",
    "units": "/api/v1/units",
    "invoices": "/api/v1/invoices",
    "estimates": "/api/v1/estimates",
    "expenses": "/api/v1/expenses",
    "expense_categories": "/api/v1/categories",
    "payments": "/api/v1/payments",
    "payment_methods": "/api/v1/payment-methods",
    "custom_fields": "/api/v1/custom-fields",
    "tax_types": "/api/v1/tax-types",
    "notes": "/api/v1/notes",
    "recurring_invoices": "/api/v1/recurring-invoices",
    "roles": "/api/v1/roles",
    "users": "/api/v1/users",
    "companies": "/api/v1/companies",
}

SENSITIVE_KEYS = {
    "password", "token", "secret", "api_key", "access_token",
    "refresh_token", "authorization",
}


def extract_objects(data: Any) -> list[dict[str, Any]]:
    """Normalize InvoiceShelf list shapes (bare list, data list, paginator)."""
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for key in ("data", "items", "results", "records", "payload"):
            value = data.get(key)
            if isinstance(value, list):
                return [x for x in value if isinstance(x, dict)]
            if isinstance(value, dict) and isinstance(value.get("data"), list):
                return [x for x in value["data"] if isinstance(x, dict)]
    raise AuditError(f"unexpected list shape: {type(data).__name__}")


class InvoiceShelfAdapter:
    def __init__(self, api_key: str, base_url: str | None = None):
        self.api_key = api_key or (os.getenv("API_KEY") or "").strip()
        self.base_url = (
            base_url or os.getenv("INVOICESHELF_BASE_URL") or ""
        ).rstrip("/")
        if not self.base_url:
            raise AuditError(
                "INVOICESHELF_BASE_URL is required for snapshot/residue checks"
            )
        self.public_url = (os.getenv("INVOICESHELF_PUBLIC_URL") or "").strip().rstrip("/")
        self.client = httpx.Client(
            timeout=120.0,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        self.own_user_id = ""
        self.own_company_id = ""
        self.own_email = ""
        self.is_admin = False
        self.company_currency_id: int | None = None
        self.company_currency_precision: int = 2
        self.currencies: dict[int, dict[str, Any]] = {}
        self.foreign_currency_id: int | None = None
        self.foreign_currency_precision: int | None = None
        self.second_company_id: str = ""
        self.second_company_currency_id: int | None = None
        self.second_company_currency_precision: int | None = None
        self.multi_company_error: str = ""
        self._created_second_company: dict[str, str] | None = None
        self.country_id: str = "1"
        self.snapshot_before: dict[str, dict[str, Any]] = {}
        self.snapshot_errors: dict[str, str] = {}
        self.tenant: dict[str, Any] | None = None
        self.tenant_token = ""
        self.tenant_error = ""
        self._tenant_password = ""
        self._partial_tenant: dict[str, Any] = {}
        self._cleanup_handles: dict[str, str] = {}
        self.allowed_mutation_ids: set[str] = set()
        self.reference_ids: dict[str, set[str]] = {}

    # -- low level ---------------------------------------------------------

    def _request(self, method: str, path: str, headers: dict[str, str] | None = None,
                 **kwargs: Any) -> Any:
        req_headers = httpx.Headers(self.client.headers)
        if headers:
            for key, value in headers.items():
                if value is None:
                    req_headers.pop(key, None)
                else:
                    req_headers[key] = value
        response = self.client.request(
            method, f"{self.base_url}{path}", headers=req_headers, **kwargs
        )
        attempt = 0
        while response.status_code == 429 and attempt < 3:
            attempt += 1
            try:
                delay = min(65.0, max(1.0, float(response.headers.get("retry-after", ""))))
            except ValueError:
                delay = min(65.0, float(10 * attempt))
            time.sleep(delay)
            response = self.client.request(
                method, f"{self.base_url}{path}", headers=req_headers, **kwargs
            )
        if response.status_code == 204:
            return {}
        if response.status_code >= 400:
            raise AuditError(
                f"backend {method} {path} failed: "
                f"{response.status_code} {response.text[:400]}"
            )
        if not response.content:
            return {}
        try:
            return response.json()
        except ValueError:
            return {"text": response.text[:1000]}

    def _request_status(self, method: str, path: str,
                        headers: dict[str, str] | None = None,
                        **kwargs: Any) -> tuple[int, Any]:
        req_headers = httpx.Headers(self.client.headers)
        if headers:
            for key, value in headers.items():
                if value is None:
                    req_headers.pop(key, None)
                else:
                    req_headers[key] = value
        response = self.client.request(
            method, f"{self.base_url}{path}", headers=req_headers, **kwargs
        )
        attempt = 0
        while response.status_code == 429 and attempt < 3:
            attempt += 1
            try:
                delay = min(65.0, max(1.0, float(response.headers.get("retry-after", ""))))
            except ValueError:
                delay = min(65.0, float(10 * attempt))
            time.sleep(delay)
            response = self.client.request(
                method, f"{self.base_url}{path}", headers=req_headers, **kwargs
            )
        if response.status_code == 204 or not response.content:
            return response.status_code, {}
        try:
            return response.status_code, response.json()
        except ValueError:
            return response.status_code, {"text": response.text[:500]}

    def _get(self, path: str, params: dict[str, Any] | None = None,
             headers: dict[str, str] | None = None) -> Any:
        return self._request("GET", path, headers=headers, params=params)

    # -- resource discovery / snapshot ------------------------------------

    def _fetch_path(self, path: str, label: str,
                    headers: dict[str, str] | None = None) -> tuple[list[dict[str, Any]], int]:
        raw = self._get(path, {"limit": 100, "page": 1}, headers=headers)
        objects = extract_objects(raw)
        seen = {str(obj.get("id")) for obj in objects if obj.get("id") is not None}
        last_page = 1
        if isinstance(raw, dict) and isinstance(raw.get("meta"), dict):
            lp = raw["meta"].get("last_page")
            if isinstance(lp, int) and lp > last_page:
                last_page = lp
        page = 2
        while page <= min(last_page, 500):
            raw_page = self._get(path, {"limit": 100, "page": page}, headers=headers)
            for obj in extract_objects(raw_page):
                key = str(obj.get("id"))
                if key not in seen:
                    seen.add(key)
                    objects.append(obj)
            page += 1
        return objects, len(objects)

    def _fetch_objects(self, resource: str,
                       headers: dict[str, str] | None = None) -> tuple[list[dict[str, Any]], int]:
        template = SNAPSHOT_RESOURCES.get(resource)
        if not template:
            raise AuditError(f"unknown snapshot resource {resource!r}")
        return self._fetch_path(template, resource, headers=headers)

    def _object_ident(self, resource: str, obj: dict[str, Any]) -> str | None:
        ident = obj.get("id")
        if ident is None:
            ident = obj.get("slug")
        if ident is None:
            return None
        return str(ident)

    def resource_objects(self, resource: str) -> list[dict[str, Any]]:
        objects, _ = self._fetch_objects(resource)
        return objects

    def resource_ids(self, resource: str) -> set[str]:
        result: set[str] = set()
        for obj in self.resource_objects(resource):
            ident = self._object_ident(resource, obj)
            if ident is not None:
                result.add(ident)
        return result

    def _snapshot_one(self, resource: str) -> dict[str, Any]:
        try:
            objects, count = self._fetch_objects(resource)
            ids = {
                ident for ident in
                (self._object_ident(resource, obj) for obj in objects)
                if ident is not None
            }
            return {
                "ids": ids,
                "count": count,
                "walked": len(objects),
                "error": None,
            }
        except Exception as exc:
            return {
                "ids": set(),
                "count": 0,
                "walked": 0,
                "error": f"{type(exc).__name__}: {exc}",
            }

    def snapshot(self) -> dict[str, dict[str, Any]]:
        return {
            resource: self._snapshot_one(resource)
            for resource in SNAPSHOT_RESOURCES
        }

    def live_count_probe(self, resource: str) -> dict[str, Any]:
        objects, count = self._fetch_objects(resource)
        if count != len(objects):
            raise AuditError(
                f"{resource}: live-count probe mismatch count={count} items={len(objects)}"
            )
        if count == 0:
            # Prove the walk can distinguish empty results from a shape error
            # by re-walking with the same normalizer.
            raw = self._get(SNAPSHOT_RESOURCES[resource], {"limit": 100, "page": 1})
            extracted = extract_objects(raw)
            if len(extracted) != 0:
                raise AuditError(
                    f"{resource}: live-count probe zero mismatch "
                    f"(raw extracted {len(extracted)})."
                )
        return {"count": count, "walked": len(objects)}

    # -- preflight / tenant ------------------------------------------------

    def preflight(self, run_id: str, full: bool = True) -> list[str]:
        warnings: list[str] = []
        try:
            bootstrap = self._get("/api/v1/bootstrap")
            current_user = bootstrap.get("current_user") or {}
            current_company = bootstrap.get("current_company") or {}
            self.own_user_id = str(current_user.get("id") or "")
            self.own_email = str(current_user.get("email") or "")
            self.own_company_id = str(current_company.get("id") or "")
            self.is_admin = str(current_user.get("role") or "") in (
                "super admin", "admin",
            )
            ccc = bootstrap.get("current_company_currency") or {}
            if ccc.get("id") is not None:
                self.company_currency_id = int(ccc["id"])
            if ccc.get("precision") is not None:
                self.company_currency_precision = int(ccc["precision"])
            if self.own_user_id:
                self.allowed_mutation_ids.add(self.own_user_id)
            countries = extract_objects(self._get("/api/v1/countries"))
            if countries:
                self.country_id = str(countries[0].get("id") or "1")
            currencies = extract_objects(self._get("/api/v1/currencies"))
            self.currencies = {
                int(x["id"]): x for x in currencies
                if x.get("id") is not None
            }
            for cid, currency in sorted(self.currencies.items()):
                precision = int(currency.get("precision", 2) or 2)
                if (
                    cid != self.company_currency_id
                    and precision != self.company_currency_precision
                ):
                    self.foreign_currency_id = cid
                    self.foreign_currency_precision = precision
                    break
            if self.foreign_currency_id is None:
                for cid in sorted(self.currencies):
                    if cid != self.company_currency_id:
                        self.foreign_currency_id = cid
                        self.foreign_currency_precision = int(
                            self.currencies[cid].get("precision", 2) or 2
                        )
                        break
            self.reference_ids["countries"] = {
                str(x.get("id")) for x in countries if x.get("id") is not None
            }
            self.reference_ids["currencies"] = {
                str(x.get("id")) for x in currencies if x.get("id") is not None
            }
            companies = extract_objects(self._get("/api/v1/companies"))
            self.reference_ids["companies"] = {
                str(x.get("id")) for x in companies if x.get("id") is not None
            }
            self.reference_ids["users"] = (
                {self.own_user_id} if self.own_user_id else set()
            )
        except Exception as exc:
            warnings.append(f"bootstrap/country lookup failed: {exc}")
        if full:
            self.snapshot_before = self.snapshot()
            for resource, obj in self.snapshot_before.items():
                if obj.get("error"):
                    self.snapshot_errors[resource] = obj["error"]
        try:
            self._setup_multi_company(run_id)
        except Exception as exc:
            self.multi_company_error = f"{type(exc).__name__}: {exc}"
        tenant_enabled = os.getenv("AUDIT_TENANT", "true").lower() not in (
            "false", "0", "no",
        )
        if tenant_enabled:
            try:
                self._setup_tenant(run_id)
            except Exception as exc:
                self.tenant = None
                self.tenant_error = f"{type(exc).__name__}: {exc}"
        return warnings

    def _setup_multi_company(self, run_id: str) -> None:
        companies = extract_objects(self._get("/api/v1/companies"))
        existing = [
            obj for obj in companies
            if str(obj.get("id")) not in ("", self.own_company_id)
        ]
        if existing:
            chosen = existing[0]
            second_id = str(chosen.get("id"))
            boot = self._get(
                "/api/v1/bootstrap", headers={"company": second_id}
            )
            ccc = boot.get("current_company_currency") or {}
            currency_id = int(ccc["id"]) if ccc.get("id") is not None else None
            if currency_id is None:
                currency_id = self.foreign_currency_id or self.company_currency_id
            precision = (
                int(ccc["precision"]) if ccc.get("precision") is not None
                else int(self.currencies.get(currency_id, {}).get("precision", 2) or 2)
            )
            boot_company = (boot.get("current_company") or {}).get("id")
            if str(boot_company) != second_id:
                raise AuditError(
                    f"second company bootstrap resolved to {boot_company!r}, "
                    f"expected {second_id!r}"
                )
            self.second_company_id = second_id
            self.second_company_currency_id = currency_id
            self.second_company_currency_precision = precision
            return
        currency_id = self.foreign_currency_id or self.company_currency_id
        if currency_id is None:
            raise AuditError("no currency available for second company fixture")
        name = f"MCPAudit-{run_id}-second"
        company_resp = self._request(
            "POST", "/api/v1/companies",
            json={
                "name": name,
                "currency": int(currency_id),
                "address": {"country_id": int(self.country_id)},
            },
        )
        company = (
            company_resp.get("data", company_resp)
            if isinstance(company_resp, dict) else {}
        )
        second_id = str(company.get("id") or "")
        if not second_id:
            raise AuditError("second company creation returned no id")
        self._created_second_company = {
            "company_id": second_id, "company_name": name,
        }
        self.second_company_id = second_id
        self.second_company_currency_id = int(currency_id)
        self.second_company_currency_precision = int(
            self.currencies.get(int(currency_id), {}).get("precision", 2) or 2
        )

    def teardown_multi_company(self) -> list[str]:
        errors: list[str] = []
        created = self._created_second_company
        if not created:
            return errors
        company_id = created.get("company_id", "")
        company_name = created.get("company_name", "")
        try:
            self._request(
                "POST", "/api/v1/companies/delete",
                headers={"company": company_id},
                json={"name": company_name},
            )
        except AuditError as exc:
            if "404" not in str(exc):
                errors.append(f"second company delete failed: {exc}")
        try:
            companies = extract_objects(self._get("/api/v1/companies"))
            if any(str(item.get("id")) == company_id for item in companies):
                errors.append(f"second company {company_id} still listed")
        except Exception as exc:
            errors.append(f"second company absence verification failed: {exc}")
        if not errors:
            self._created_second_company = None
            self.second_company_id = ""
            self.second_company_currency_id = None
            self.second_company_currency_precision = None
        return errors

    def _setup_tenant(self, run_id: str) -> None:
        name = f"MCPAudit-{run_id}-tenant"
        email = f"mcpaudit-{run_id}@example.test"
        password = secrets.token_urlsafe(20) + "!Aa1"
        self._tenant_password = password
        if not self.company_currency_id:
            raise AuditError("company currency id unavailable for tenant setup")
        company_resp = self._request(
            "POST", "/api/v1/companies",
            json={
                "name": name,
                "currency": self.company_currency_id,
                "address": {"country_id": self.country_id},
            },
        )
        company = company_resp.get("data", company_resp) if isinstance(company_resp, dict) else {}
        company_id = str(company.get("id") or "")
        if not company_id:
            raise AuditError("tenant company creation returned no id")
        self._partial_tenant = {
            "company_id": company_id, "company_name": name, "name": name,
            "email": email,
        }
        self._cleanup_handles["company"] = company_id
        self._cleanup_handles["company_name"] = name
        user_resp = self._request(
            "POST", "/api/v1/users",
            headers={"company": company_id},
            json={
                "name": name,
                "email": email,
                "password": password,
                "companies": [{"id": int(company_id), "role": "super admin"}],
            },
        )
        user = user_resp.get("data", user_resp) if isinstance(user_resp, dict) else {}
        user_id = str(user.get("id") or "")
        if not user_id:
            raise AuditError("tenant user creation returned no id")
        self._partial_tenant["user_id"] = user_id
        self._cleanup_handles["user"] = user_id
        login = self._request(
            "POST", "/api/v1/auth/login",
            headers={"Authorization": None},
            json={"username": email, "password": password, "device_name": "audit-tenant"},
        )
        token = str(login.get("token") or "")
        if not token:
            raise AuditError("tenant login returned no token")
        status, boot = self._request_status(
            "GET", "/api/v1/bootstrap",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            },
        )
        if status >= 400:
            raise AuditError(
                f"tenant token verification failed: {status} {str(boot)[:300]}"
            )
        boot_company = (boot.get("current_company") or {}).get("id")
        if str(boot_company) != company_id:
            raise AuditError(
                f"tenant token resolved to company {boot_company!r}, expected {company_id!r}"
            )
        self.tenant = {
            "company_id": company_id,
            "company_name": name,
            "user_id": user_id,
            "name": name,
            "email": email,
            "created": True,
        }
        self.tenant_token = token
        self._partial_tenant = {}

    def teardown_tenant(self) -> list[str]:
        errors: list[str] = []
        tenant = self.tenant or {}
        partial = self._partial_tenant or {}
        handles = dict(self._cleanup_handles)
        for source in (tenant, partial):
            if source.get("company_id") and "company" not in handles:
                handles["company"] = str(source["company_id"])
                handles["company_name"] = str(source.get("company_name") or source.get("name") or "")
            if source.get("user_id") and "user" not in handles:
                handles["user"] = str(source["user_id"])
        company_id = handles.get("company")
        company_name = handles.get("company_name") or tenant.get("company_name") or partial.get("company_name") or ""
        user_id = handles.get("user")
        if not company_id and not user_id and not self.tenant_token:
            self.tenant = None
            self._partial_tenant = {}
            self._cleanup_handles = {}
            return errors
        if user_id and company_id:
            try:
                self._request(
                    "POST", "/api/v1/users/delete",
                    headers={"company": company_id},
                    json={"users": [int(user_id)]},
                )
            except AuditError as exc:
                if "404" not in str(exc):
                    errors.append(f"tenant user delete failed: {exc}")
        if company_id:
            try:
                self._request(
                    "POST", "/api/v1/companies/delete",
                    headers={"company": company_id},
                    json={"name": company_name},
                )
            except AuditError as exc:
                if "404" not in str(exc):
                    errors.append(f"tenant company delete failed: {exc}")
        if self.tenant_token:
            try:
                status, _ = self._request_status(
                    "GET", "/api/v1/bootstrap",
                    headers={
                        "Authorization": f"Bearer {self.tenant_token}",
                        "Accept": "application/json",
                    },
                )
                if status < 400:
                    errors.append("tenant token still valid after teardown")
            except Exception as exc:
                errors.append(f"tenant token verification failed: {exc}")
        if company_id:
            try:
                companies = extract_objects(self._get("/api/v1/companies"))
                if any(str(item.get("id")) == company_id for item in companies):
                    errors.append(f"tenant company {company_id} still listed")
            except Exception as exc:
                errors.append(f"tenant company absence verification failed: {exc}")
        if tenant.get("created") and tenant.get("email") and self._tenant_password:
            try:
                status, _ = self._request_status(
                    "POST", "/api/v1/auth/login",
                    headers={"Authorization": None},
                    json={
                        "username": tenant["email"],
                        "password": self._tenant_password,
                        "device_name": "audit-teardown-probe",
                    },
                )
                if status < 400:
                    errors.append("tenant login still succeeds after teardown")
            except Exception as exc:
                errors.append(f"tenant login absence verification failed: {exc}")
        if errors:
            return errors
        self.tenant = None
        self.tenant_token = ""
        self._tenant_password = ""
        self._partial_tenant = {}
        self._cleanup_handles = {}
        return errors

    # -- residue -----------------------------------------------------------

    def _scan_prefix(self, objects: list[dict[str, Any]], prefix: str) -> list[str]:
        matches: list[str] = []

        def scan(node: Any) -> bool:
            if isinstance(node, dict):
                for key, value in node.items():
                    if str(key).lower() in SENSITIVE_KEYS:
                        continue
                    if scan(value):
                        return True
            elif isinstance(node, list):
                return any(scan(v) for v in node)
            elif isinstance(node, str):
                return prefix.lower() in node.lower()
            return False

        for item in objects:
            if scan(item):
                identifier = item.get("id") or item.get("slug") or item.get("name")
                if identifier is not None:
                    matches.append(str(identifier))
        return sorted(set(matches))

    def residue(self, run_id: str,
                deleted_ids: dict[str, set[str]] | None = None) -> dict[str, Any]:
        prefix = f"MCPAudit-{run_id}-"
        after = self.snapshot()
        before = self.snapshot_before or {}
        errors: dict[str, str] = {}
        counts: dict[str, int] = {}
        examples: dict[str, list[str]] = {}
        deleted_present: dict[str, list[str]] = {}
        for resource, obj in after.items():
            if obj.get("error"):
                errors[resource] = obj["error"]
                continue
            try:
                objects = self.resource_objects(resource)
            except Exception as exc:
                errors[resource] = f"{type(exc).__name__}: {exc}"
                continue
            matches = self._scan_prefix(objects, prefix)
            counts[resource] = len(matches)
            if matches:
                examples[resource] = matches[:5]
            if deleted_ids and resource in deleted_ids:
                current_ids = {
                    self._object_ident(resource, item)
                    for item in objects if isinstance(item, dict)
                }
                still = sorted(str(x) for x in deleted_ids[resource] if str(x) in current_ids)
                if still:
                    deleted_present[resource] = still[:10]
        missing_pre_existing: dict[str, list[str]] = {}
        preserved: dict[str, dict[str, int]] = {}
        for resource, obj in after.items():
            prev = before.get(resource)
            if not prev or obj.get("error") or prev.get("error"):
                continue
            missing = sorted(prev.get("ids", set()) - obj.get("ids", set()))
            if missing:
                missing_pre_existing[resource] = missing[:10]
            preserved[resource] = {
                "before": prev.get("count", 0),
                "after": obj.get("count", 0),
                "pre_existing": len(prev.get("ids", set())),
            }
        return {
            "prefix": prefix,
            "counts": counts,
            "examples": examples,
            "errors": errors,
            "deleted_present": deleted_present,
            "missing_pre_existing": missing_pre_existing,
            "preserved": preserved,
            "side_effects": {},
        }

    def close(self) -> None:
        self.client.close()

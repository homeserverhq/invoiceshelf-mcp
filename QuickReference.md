# Quick Reference — InvoiceShelf MCP Server

> Committed project quickstart notes. Contains NO secrets. Never paste API
> keys, tokens, or passwords here; use `$API_KEY`/env vars.

## Durable Facts
| Item | Value |
|------|-------|
| MCP port | 9831 (example; set via `MCP_SERVER_PORT`) |
| Internal base URL | `INVOICESHELF_BASE_URL` (e.g. `http://invoiceshelf-app:8080`) — base path `/api/v1` is added by `src/client.py`; use the app root without `/api/v1` |
| Public URL | `INVOICESHELF_PUBLIC_URL` (e.g. `https://invoiceshelf.example.com`); falls back to `INVOICESHELF_BASE_URL` when unset |
| Auth scheme | Inbound gateway extracts `Authorization: Bearer <token>` and forwards it unchanged to InvoiceShelf. Tokens are Sanctum personal access tokens minted by `POST /api/v1/auth/login` (numeric id, `|`, secret) — pass the whole token as `API_KEY`. |
| API quirks | Backend image is `invoiceshelf/invoiceshelf:2.4.9` (nginx + PHP-FPM + built-in scheduler; SQLite file at `/var/www/html/storage/app/database.sqlite`). Official image starts with no schema; initialize with `php artisan migrate --seed --force`. Seeded default admin is created by `database/seeders/UsersTableSeeder.php`; rotate its email/password immediately (`PUT /api/v1/me`) and mint a fresh token. API throttle is 180 requests/min (`CacheStore=file`); the MCP client retries HTTP 429 with `Retry-After` and bounded backoff. List endpoints return `{"data": [...], "meta": ...}` or `{"data": [...]}`; `limit=all` is unsupported on `/notes` and `/users` (500), so snapshot helpers paginate with `limit=100&page=N`; `list_all_notes` accepts `page`/`page_size` and walks `limit=100&page=N` pages for `page_size=0`. Pagination fields `page` (>= 0, 0 = default) and `page_size` (0 = all, 1-500; default 10) are validated. |
| Money & projection | API stores money in minor units; `client.py` converts to/from major units using currency precision (default company currency). Default projections use `COMMON_FIELDS`; full objects via `include_all_fields`. Token-heavy nested `roles` are stripped recursively from responses. Search tools return paginators (`customers.data`, `users.data`) and project their records. |
| Dates | `invoice_date`, `starts_at` are datetime parameters: require ISO 8601 with explicit offset or `Z`, reject naive/space/epoch/date-only, normalize to UTC backend `YYYY-MM-DD HH:MM:SS`, and return `YYYY-MM-DDTHH:MM:SS+00:00`. `due_date`, `estimate_date`, `expiry_date`, `expense_date`, `payment_date`, `limit_date` are date-only: require `YYYY-MM-DD`, reject datetimes/space/epoch, return `YYYY-MM-DD`. Returned backend timestamps (space or `Z`) normalize to explicit `+00:00`. |
| Derived URLs | Response strings containing the internal origin are rewritten to `INVOICESHELF_PUBLIC_URL` (or `INVOICESHELF_BASE_URL` when unset) with an origin-boundary anchor (`internal(?=$|[/?#\"'\\s<])`), once per response; lookalike hosts `<internal>.evil.example` are untouched. When `INVOICESHELF_PUBLIC_URL` is set, the client also forwards `Host`/`X-Forwarded-Proto`/`X-Forwarded-Port` so InvoiceShelf builds public URLs directly. Server-owned URL-typed fields: `invoice_pdf_url`, `estimate_pdf_url`, `payment_pdf_url`, and search paginator URLs (`first_page_url`, `last_page_url`, `path`, `links[].url`). External URL-typed field `config.base_url` (`https://invoiceshelf.com`) is untouched. Free-text fields such as invoice `notes` and customer `website` are scanned and rewritten only at the internal origin boundary; the lookalike stays unchanged. Both origins are validated as `http`/`https` with a host. |
| Company scoping | Every company-scoped tool exposes optional `company_id` in its schema and forwards it as the InvoiceShelf `company` header per call via a reset `ContextVar` (concurrency safe). `company_id` is schema-optional and runtime-required for all company-scoped tools unless `INVOICESHELF_DEFAULT_COMPANY_ID` is set (accepted pattern, spec v2.34); `list_all_companies` and `check_server_status` are exempt. `get_company_roles_by_id(company_id, ...)` keeps its required own `company_id` (not popped/overwritten), runs the membership guard, scopes the header to that company, and returns a clear tool error for foreign/nonexistent company IDs while valid member companies return roles. A client membership guard checks `GET /api/v1/companies` and refuses inaccessible/foreign company IDs instead of relying on InvoiceShelf's silent first-company fallback; concurrent requests for the same `(api_key, company_id)` await the in-flight validation (no early-return concurrency bypass), membership/bootstrap errors propagate clearly, and failed bootstrap lookups are never negatively cached. Missing `company_id` without the default env fails with a tool error before any backend call (zero API calls). Bootstrap/currency/precision caches are keyed by `(api_key, company_id)`; no shared mutable currency state crosses companies. Multi-company row/currency precision differs per company. |
| Partial update payloads | Centralized client `_put_preserving` helper: update_* tools GET the raw current record with `convert_money=False` (minor units), preserve ALL editable fields (including optional notes/expense_number/payment_method_id/customer_id/addresses/line items/taxes), overlay supplied changes converted once using the target currency precision, and PUT the full body. No currency or exchange_rate "1" defaults are injected on update. Backend-derived currency semantics: InvoiceShelf derives payment/invoice/estimate/recurring currency from the customer and ignores supplied `currency_id`. `update_payment`, `update_invoice`, `update_estimate`, and `update_recurring_invoice` therefore REJECT any explicit `currency_id` differing from the record's current currency with a clear tool error ("currency is derived from the customer's currency"; update the customer's currency instead) and ZERO PUT calls; supplying the current currency allows normal edits without mismatched conversion. `update_expense` may change currency and requires explicit `amount` + `exchange_rate` (zero PUT when missing). `update_customer` may change `currency_id` without `amount`/`exchange_rate` while preserving all other fields. Non-currency edits preserve exact raw minor units with no rounding loss. Residual: backend uses GET→PUT (no PATCH/optimistic lock), so concurrent writers can race between read and write. |
| Delete idempotence | `delete_recurring_invoices_by_id` succeeds/no-ops on repeat (`idempotentHint=True`). Every other delete tool errors on repeat (404, 422, or 500 depending on endpoint) and is annotated `idempotentHint=False`. |
| ID scoping | InvoiceShelf IDs are numeric and globally unique per resource table; the API has no nested parent containers, so the audit owned-target guard scopes by `(account, resource_type, empty container)` and still refuses cross-resource numeric IDs. Link-field titles are mapped from the live tool schema (`customer_id`, `tax_type_id`, `custom_field_id`, `expense_category_id`, `payment_method_id`, `invoice_id`, `currency_id`, `country_id`, `company_id`, `user_id`). InvoiceShelf exposes no distinct field-ID link metadata, so field-ID mapping is absent/not claimed (alias registration is self-tested). No MCP tool exposes JSON-string payload parameters; JSON numeric ID-like scalars are classified like strings. |
| Reference IDs | `currency_id`, `country_id`, `company_id`, and the caller's user ID are seeded/allowlisted reference targets for the guard; all other link IDs must be created in the run (or allowlisted tenant/company/user IDs). |
| Model params | `InvoiceLineItem`, `TaxItem`, `CustomFieldItem`, `CustomerAddress`, `RoleAbility` are last-resort list/object inputs; every field and full example is documented in the owning tool docstrings. `custom_fields` tool input uses `custom_field_id` while the backend invoice/estimate payload expects `customFields: [{"id": ..., "value": ...}]` (mapped in `main.py`). |
| External capabilities | `send_invoice`, `send_estimate`, `send_payment` are exercised for their `{"success": true}` response; actual SMTP delivery is not verified (no mail sink). `list_supported_currencies` success calls a paid external provider; its live error contract is asserted and the success path is an explicit reasoned SKIP. `get_exchange_rate` may query the configured external provider when active. |
| Tenant isolation | The audit creates a disposable second company + super-admin user via backend REST (`POST /api/v1/companies`, `POST /api/v1/users`) and verifies login/token isolation, then deletes user + company and verifies token 401, company absence, and login failure. Setup failure is a fail-closed FAIL unless `AUDIT_TENANT=false`/`--no-tenant`; partial setup leaves cleanup handles and teardown removes them fail-closed. |
| Multi-company fixture | Runbook creates a second company with a different default currency (`POST /api/v1/companies` with `currency` KWD/precision 3) using the primary admin token; the same admin then belongs to both companies and can switch via `company_id`/header. Tests and audit assert per-company bootstrap currency/precision, same-token list/get/create isolation, inaccessible-company refusal, default-env-free missing `company_id` zero-call error, and per-company minor-unit conversion; smoke/audit also create a temporary second company if the fixture is absent (and clean it up). |
| Key API paths | `/api/ping`, `/api/v1/auth/login`, `/api/v1/bootstrap`, `/api/v1/dashboard`, `/api/v1/search`, `/api/v1/search/user`, `/api/v1/customers`, `/api/v1/items`, `/api/v1/units`, `/api/v1/invoices`, `/api/v1/estimates`, `/api/v1/recurring-invoices`, `/api/v1/expenses`, `/api/v1/categories`, `/api/v1/payments`, `/api/v1/payment-methods`, `/api/v1/custom-fields`, `/api/v1/tax-types`, `/api/v1/notes`, `/api/v1/roles`, `/api/v1/companies`, `/api/v1/users`, `/api/v1/countries`, `/api/v1/currencies`, `/api/v1/timezones`, `/api/v1/date/formats`, `/api/v1/time/formats`, `/api/v1/abilities`, `/api/v1/next-number`, `/api/v1/number-placeholders`, `/api/v1/recurring-invoice-frequency`, `/api/v1/countries/{id}/exchange-rate` |
| Smoke / audit commands | see below |

## Disposable Dev Stack (dind — §3M)
```bash
export DOCKER_HOST="${DOCKER_HOST:-tcp://paperclip-docker:2375}"
export TASK_ID="<short-id>"
export OWNER="<agent>"
export NET="mcpdev-invoiceshelf-${TASK_ID}"
export SB="/repos/.mcpdev/${TASK_ID}"
mkdir -p "$SB" && chmod 700 "$SB"
docker network create --label "mcpdev.task=${TASK_ID}" --label "mcpdev.owner=${OWNER}" "$NET"
docker volume create --label "mcpdev.task=${TASK_ID}" --label "mcpdev.owner=${OWNER}" "mcpdev-invoiceshelf-${TASK_ID}-storage"
docker volume create --label "mcpdev.task=${TASK_ID}" --label "mcpdev.owner=${OWNER}" "mcpdev-invoiceshelf-${TASK_ID}-modules"
# Backend image: invoiceshelf/invoiceshelf:2.4.9 (see runbook for digest).
# Single container (SQLite built in); no separate DB/cache service.
# Generate APP_KEY and admin credentials at runtime into $SB/sandbox.env (mode 600);
# start app with APP_URL=http://invoiceshelf-app:8080, DB_CONNECTION=sqlite,
# DB_DATABASE=/var/www/html/storage/app/database.sqlite, CACHE_STORE=file,
# SESSION_DRIVER=file, PHP_TZ=UTC, SCHEDULER_ENABLED=false:
#   docker run -d --name "mcpdev-invoiceshelf-${TASK_ID}-app" --network "$NET" \
#     --network-alias invoiceshelf-app ... invoiceshelf/invoiceshelf:2.4.9
# Initialize schema: docker exec <app> sh -lc 'cd /var/www/html && php artisan migrate --seed --force'
# Rotate seeded admin via PUT /api/v1/me (login with seeded credentials from seeder),
# then mint API_KEY with POST /api/v1/auth/login (username/password/device_name).
# Generated values go ONLY to /repos/.mcpdev/${TASK_ID}/sandbox.env (chmod 600).
```

## Build & Run MCP Server (task network)
```bash
docker build --label "mcpdev.task=${TASK_ID}" --label "mcpdev.owner=${OWNER}" \
  -t "invoiceshelf-mcp:${TASK_ID}" /repos/invoiceshelf-mcp
MCP_CONTAINER="mcpdev-invoiceshelf-${TASK_ID}-mcp"
docker rm -f "$MCP_CONTAINER" 2>/dev/null
docker run -d --name "$MCP_CONTAINER" --network "$NET" \
  --label "mcpdev.task=${TASK_ID}" --label "mcpdev.owner=${OWNER}" \
  -e INVOICESHELF_BASE_URL="http://invoiceshelf-app:8080" \
  -e INVOICESHELF_PUBLIC_URL="https://invoiceshelf.example.com" \
  -e MCP_SERVER_PORT=9831 \
  -e ALLOW_ALL_AGGREGATE=false \
  -e IS_STATEFUL=false \
  "invoiceshelf-mcp:${TASK_ID}"
# Bounded readiness after EVERY MCP (re)creation: GET /mcp returns 405 (or 406).
```

## Run Tests and Semantic Audit
```bash
docker exec "$MCP_CONTAINER" \
  env API_KEY="$API_KEY" MCP_URL="http://${MCP_CONTAINER}:9831/mcp" \
      INVOICESHELF_BASE_URL="http://invoiceshelf-app:8080" \
      INVOICESHELF_PUBLIC_URL="https://invoiceshelf.example.com" \
  python -m src.test_runner
# Invalid key must exit non-zero (1):
docker exec "$MCP_CONTAINER" \
  env API_KEY="invalid_key_probe" MCP_URL="http://${MCP_CONTAINER}:9831/mcp" \
      INVOICESHELF_BASE_URL="http://invoiceshelf-app:8080" \
      INVOICESHELF_PUBLIC_URL="https://invoiceshelf.example.com" \
  python -m src.test_runner >/dev/null 2>&1; test $? -ne 0
# Canonical MCP container runs WITHOUT INVOICESHELF_DEFAULT_COMPANY_ID; every
# company-scoped tool call supplies company_id (test_runner/audit discover the
# primary and second company ids from the stack). Escape-hatch validation is a
# separate container run with -e INVOICESHELF_DEFAULT_COMPANY_ID=<primary_id>:
# get_bootstrap without company_id succeeds and explicit company_id overrides.
# Gate-off audit (server ALLOW_ALL_AGGREGATE=false and audit env false):
docker exec "$MCP_CONTAINER" \
  env API_KEY="$API_KEY" MCP_URL="http://${MCP_CONTAINER}:9831/mcp" \
      INVOICESHELF_BASE_URL="http://invoiceshelf-app:8080" \
      INVOICESHELF_PUBLIC_URL="https://invoiceshelf.example.com" \
      ALLOW_ALL_AGGREGATE=false \
  python -m src.audit.runner --all \
      --report /tmp/invoiceshelf-audit.md --json /tmp/invoiceshelf-audit.json
# Gate-on: recreate MCP with -e ALLOW_ALL_AGGREGATE=true and pass true to audit.
# Fallback: recreate MCP without INVOICESHELF_PUBLIC_URL and omit it from env;
# both smoke and audit assert real base-origin values.
docker exec "$MCP_CONTAINER" env MCP_URL="http://${MCP_CONTAINER}:9831/mcp" \
  python -m src.audit.runner --l0 --quiet
docker exec "$MCP_CONTAINER" python -m src.audit.selftest
```

## Teardown
```bash
docker ps -aq --filter "label=mcpdev.task=${TASK_ID}" | xargs -r docker rm -f
docker network rm "$NET" 2>/dev/null || true
docker volume ls -q --filter "label=mcpdev.task=${TASK_ID}" | xargs -r docker volume rm 2>/dev/null || true
docker images -q --filter "label=mcpdev.task=${TASK_ID}" | xargs -r docker rmi 2>/dev/null || true
rm -rf "/repos/.mcpdev/${TASK_ID}"
```

## Files
- `src/main.py` — Tool definitions, Pydantic input models, MCP entrypoint
- `src/client.py` — InvoiceShelf API client (projection, money conversion, dates, PUBLIC_URL)
- `src/test_runner.py` — Smoke test harness
- `src/audit/` — Semantic audit suite

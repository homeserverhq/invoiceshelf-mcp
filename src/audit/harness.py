"""Scenario registration, result collection, safety guards and cleanup."""

from __future__ import annotations

import re
import traceback
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from .expect import find_record_id, require
from .guard import (
    RESPONSE_RESOURCE_OVERRIDES,
    MutationGuard,
    container_for,
    resource_for_tool,
    target_resource_for_tool,
)
from .mcp_client import AuditClient, AuditError, ToolCall

REGISTRY: list["ScenarioDef"] = []

BENIGN_CLEANUP_PHRASES = (
    "404", "not found", "does not exist", "already deleted",
    "matches the given query", "no such", "no query results",
)


def is_benign_cleanup_error(text: str) -> bool:
    """Cleanup tolerates only not-found-family errors; validation errors fail."""
    lowered = (text or "").lower()
    if not any(phrase in lowered for phrase in BENIGN_CLEANUP_PHRASES):
        return False
    return not any(
        phrase in lowered
        for phrase in ("validation", "invalid", "bad request", "unprocessable",
                       "malformed", "must ")
    )


DOMAIN_ORDER = {
    "schema": 0,
    "crud": 10,
    "domains": 15,
    "projection": 20,
    "errors": 30,
    "dates": 40,
    "urls": 50,
    "deletion": 60,
    "isolation": 70,
}


@dataclass
class ScenarioDef:
    domain: str
    name: str
    tools: tuple[str, ...]
    fn: Callable[["Scenario"], None]


def scenario(domain: str, name: str, tools: list[str] | tuple[str, ...]):
    def decorator(fn: Callable[["Scenario"], None]):
        REGISTRY.append(ScenarioDef(domain, name, tuple(tools), fn))
        return fn

    return decorator


@dataclass
class Result:
    domain: str
    scenario: str
    label: str
    tool: str
    status: str
    detail: str = ""
    elapsed: float = 0.0
    args: dict[str, Any] = field(default_factory=dict)


class Run:
    def __init__(self, clients: dict[str, AuditClient], adapter: Any,
                 domains: set[str] | None = None,
                 run_id: str | None = None,
                 guard: MutationGuard | None = None):
        self.clients = clients
        self.adapter = adapter
        self.domains = domains
        self.run_id = run_id or uuid.uuid4().hex[:8]
        self.prefix = f"MCPAudit-{self.run_id}"
        self.results: list[Result] = []
        self.failures = 0
        self.skips = 0
        self.tools_called: set[str] = set()
        self.declared_tools: set[str] = set()
        self.skipped_tools: dict[str, str] = {}
        self.warnings: list[str] = []
        self.tenant_opted_out = False
        self.tenant: dict[str, Any] = {}
        self.gate_asserted: set[str] = set()
        self.gate_probes: dict[str, dict[str, Any]] = {}
        self.guard = guard or MutationGuard()
        self.observed_responses: dict[str, list[Any]] = {}
        self.deleted_ids: dict[str, set[str]] = {}

    @property
    def client(self) -> AuditClient:
        return self.clients["primary"]

    def observe_response(self, tool: str, data: Any) -> None:
        self.observed_responses.setdefault(tool, []).append(data)

    def record_deleted(self, resource: str, ident: Any) -> None:
        if resource and ident not in (None, ""):
            self.deleted_ids.setdefault(resource, set()).add(str(ident))

    def own(self, account: str, resource: str, value: Any,
            container: str = "") -> str:
        return self.guard.own(account, resource, value, container)

    def allow(self, account: str, resource: str, value: Any,
              container: str = "") -> None:
        self.guard.allow(account, resource, value, container)

    def record(self, domain: str, scenario_name: str, label: str,
               tool: str, status: str, detail: str = "", elapsed: float = 0.0,
               args: dict[str, Any] | None = None) -> None:
        self.results.append(Result(
            domain=domain, scenario=scenario_name, label=label, tool=tool,
            status=status, detail=detail, elapsed=elapsed, args=args or {},
        ))
        if status == "FAIL":
            self.failures += 1
        elif status == "SKIP":
            self.skips += 1

    def scenarios(self) -> list[ScenarioDef]:
        selected = [
            sc for sc in REGISTRY
            if self.domains is None or sc.domain in self.domains
        ]
        selected.sort(
            key=lambda sc: (DOMAIN_ORDER.get(sc.domain, 999), sc.domain, sc.name)
        )
        return selected

    def run(self) -> None:
        for definition in self.scenarios():
            self.declared_tools.update(definition.tools)
            scenario = Scenario(self, definition)
            try:
                with scenario:
                    definition.fn(scenario)
            except Exception as exc:
                self.record(
                    definition.domain, definition.name, "scenario aborted",
                    "", "FAIL",
                    f"{type(exc).__name__}: {exc}\n"
                    f"{traceback.format_exc(limit=4)}",
                )


class Scenario:
    def __init__(self, run: Run, definition: ScenarioDef):
        self.run = run
        self.definition = definition
        safe = re.sub(r"[^A-Za-z0-9_-]+", "-", f"{definition.domain}-{definition.name}")
        self.prefix = f"MCPAudit-{run.run_id}-{safe[:16]}"
        self.cleanups: list[tuple[str, dict[str, Any], str, str]] = []
        self.cleanup_fns: list[Callable[[], Any]] = []
        self.failed = False
        self.calls: dict[str, ToolCall] = {}

    def __enter__(self) -> "Scenario":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self._run_cleanups()
        return False

    def _record(self, label: str, tool: str, status: str,
                detail: str = "", elapsed: float = 0.0,
                args: dict[str, Any] | None = None) -> None:
        if status == "FAIL":
            self.failed = True
        self.run.record(
            self.definition.domain, self.definition.name, label, tool,
            status, detail, elapsed, args,
        )

    def fixture(self, suffix: str = "") -> str:
        value = f"{self.prefix}-{suffix}" if suffix else self.prefix
        return value[:200]

    def own(self, resource: str, value: Any, account: str = "primary",
            container: str = "") -> str:
        return self.run.own(account, resource, value, container)

    def allow(self, resource: str, value: Any, account: str = "primary",
              container: str = "") -> None:
        self.run.allow(account, resource, value, container)

    def _client(self, account: str) -> AuditClient:
        client = self.run.clients.get(account)
        if client is None:
            raise AuditError(f"no audit client for account {account!r}")
        return client

    def _mark_deleted(self, tool: str, args: dict[str, Any]) -> None:
        resource = target_resource_for_tool(tool)
        if not resource or not tool.startswith("delete_"):
            return
        for key in ("id",):
            if args.get(key) is not None:
                self.run.record_deleted(resource, args[key])
        for item in args.get("ids") or []:
            self.run.record_deleted(resource, item)

    def _already_deleted(self, tool: str, args: dict[str, Any]) -> bool:
        resource = target_resource_for_tool(tool)
        if not resource or not tool.startswith("delete_"):
            return False
        ids = []
        if args.get("id") is not None:
            ids.append(str(args["id"]))
        for item in args.get("ids") or []:
            ids.append(str(item))
        deleted = self.run.deleted_ids.get(resource, set())
        return bool(ids) and all(ident in deleted for ident in ids)

    def _auto_own(self, tool: str, args: dict[str, Any], call: ToolCall,
                  account: str) -> None:
        if not self.run.guard.is_mutating(tool):
            return
        if tool.startswith("delete_"):
            self._mark_deleted(tool, args)
            return
        resource = RESPONSE_RESOURCE_OVERRIDES.get(tool) or resource_for_tool(tool)
        if not resource or not isinstance(call.data, dict):
            return
        container = container_for(tool, args, resource)
        record_id = find_record_id(call.data, tool)
        if record_id is not None:
            self.own(resource, record_id, account, container)

    def call(self, label: str, tool: str, args: dict[str, Any] | None = None,
             required: bool = True, account: str = "primary") -> ToolCall:
        args = args or {}
        try:
            self.run.guard.check(tool, args, account)
        except AuditError as exc:
            self._record(label, tool, "FAIL", str(exc), 0.0, args)
            raise
        call = self._client(account).call(tool, args)
        self.run.tools_called.add(tool)
        self.calls[label] = call
        if call.is_error:
            if required:
                self._record(label, tool, "FAIL", call.error, call.elapsed, args)
                raise AuditError(f"{tool}: {call.error}")
            self._record(label, tool, "FAIL", call.error, call.elapsed, args)
        else:
            self._auto_own(tool, args, call, account)
            self.run.observe_response(tool, call.data)
            from .gate_enumeration import capture_call
            capture_call(self.run, tool, args, call, account)
            self._record(label, tool, "PASS", "", call.elapsed, args)
        return call

    def call_any(self, label: str, tool: str,
                 args: dict[str, Any] | None = None,
                 account: str = "primary") -> ToolCall:
        return self.call(label, tool, args, required=False, account=account)

    def expect_error(self, label: str, tool: str,
                     args: dict[str, Any] | None = None,
                     contains: tuple[str, ...] = (
                         "404", "not found", "does not exist",
                         "matches the given query", "400", "422",
                         "must be", "Validation", "validation", "Invalid",
                         "403", "forbidden", "unauthorized", "unauthorised",
                         "This action is unauthorized", "error",
                     ),
                     account: str = "primary") -> ToolCall:
        args = args or {}
        try:
            self.run.guard.check(tool, args, account)
        except AuditError as exc:
            self._record(label, tool, "PASS", f"guard refused foreign target: {exc}",
                         0.0, args)
            return ToolCall(tool, args, {"isError": True, "content": [{
                "type": "text", "text": str(exc),
            }]}, 0.0)
        call = self._client(account).call(tool, args)
        self.run.tools_called.add(tool)
        lowered = call.error.lower()
        needles = tuple(needle.lower() for needle in contains)
        ok = call.is_error and any(needle in lowered for needle in needles)
        self._record(
            label, tool, "PASS" if ok else "FAIL",
            "" if ok else (
                f"expected error containing {contains}, got is_error={call.is_error} "
                f"text={call.error[:500]}"
            ),
            call.elapsed, args,
        )
        return call

    def expect_guard_refusal(self, label: str, tool: str,
                             args: dict[str, Any] | None = None,
                             account: str = "primary") -> bool:
        args = args or {}
        try:
            self.run.guard.check(tool, args, account)
        except AuditError as exc:
            self._record(label, tool, "PASS",
                         f"guard refused and no tool call was made: {exc}", 0.0, args)
            return True
        self._record(label, tool, "FAIL",
                     "guard did not refuse a foreign/foreign-container target", 0.0, args)
        return False

    def check(self, label: str, fn: Callable[[], Any],
              tool: str = "assert") -> Any:
        try:
            value = fn()
        except Exception as exc:
            self._record(label, tool, "FAIL", str(exc))
            return None
        self._record(label, tool, "PASS")
        return value

    def require(self, label: str, condition: Any, detail: str = "") -> bool:
        return bool(self.check(
            label,
            lambda: require(condition, detail or f"condition failed: {label}"),
        ))

    def items(self, label: str, call: ToolCall, field: str = "items") -> list[Any]:
        holder: dict[str, list[Any]] = {}

        def _decode():
            holder["items"] = call.items(field)
            return holder["items"]

        self.check(label, _decode, tool=call.name)
        return holder.get("items", [])

    def skip(self, label: str, tool: str, reason: str) -> None:
        if tool:
            self.run.skipped_tools[tool] = reason
        self._record(label, tool, "SKIP", reason)

    # -- cleanup -----------------------------------------------------------

    def cleanup(self, tool: str, args: dict[str, Any],
                label: str | None = None, account: str = "primary") -> None:
        self.cleanups.append((
            tool, dict(args), label or f"cleanup {tool}", account,
        ))

    def cleanup_fn(self, fn: Callable[[], Any]) -> None:
        self.cleanup_fns.append(fn)

    def _run_cleanups(self) -> None:
        for fn in reversed(self.cleanup_fns):
            try:
                fn()
            except Exception as exc:
                self._record("cleanup failed", "", "FAIL",
                             f"{type(exc).__name__}: {exc}")
        for tool, args, label, account in reversed(self.cleanups):
            if self._already_deleted(tool, args):
                self._record(label, tool, "PASS",
                             "fixture already deleted during scenario")
                continue
            try:
                self.run.guard.check(tool, args, account)
                call = self._client(account).call(tool, args)
            except Exception as exc:
                self._record(label, tool, "FAIL",
                             f"{type(exc).__name__}: {exc}", 0.0, args)
                continue
            self.run.tools_called.add(tool)
            if call.is_error:
                benign = is_benign_cleanup_error(call.error)
                self._record(label, tool, "PASS" if benign else "FAIL",
                             call.error, call.elapsed, args)
            else:
                self._mark_deleted(tool, args)
                self._record(label, tool, "PASS", "", call.elapsed, args)

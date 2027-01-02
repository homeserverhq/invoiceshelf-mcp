"""Markdown and JSON reporting for the InvoiceShelf MCP semantic audit."""

from __future__ import annotations

import datetime as dt
import json
import os
from collections import defaultdict
from typing import Any

from .harness import Run

STATUS_ORDER = ("FAIL", "WARN", "SKIP", "PASS")
SENSITIVE_KEYS = (
    "password", "secret", "token", "authorization", "api_key", "apikey",
    "access_token", "accesstoken", "refreshtoken", "email", "username",
    "user", "tenant_id", "company_id", "user_id",
)


def redact(value: Any, key: str = "") -> Any:
    low = key.lower()
    if any(word in low for word in SENSITIVE_KEYS):
        return "***"
    if isinstance(value, dict):
        return {k: redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, key) for v in value]
    if isinstance(value, str):
        return value if len(value) <= 300 else value[:300] + "...<truncated>"
    return value


def summarize(run: Run) -> dict[str, dict[str, int]]:
    summary: dict[str, dict[str, int]] = defaultdict(
        lambda: {status: 0 for status in STATUS_ORDER}
    )
    for result in run.results:
        summary[result.domain][result.status] += 1
    return dict(summary)


def _is_nested_spec(spec: Any) -> bool:
    if not isinstance(spec, dict):
        return False
    if spec.get("type") == "object" or "properties" in spec:
        return True
    if spec.get("type") == "array":
        return _is_nested_spec(spec.get("items") or {})
    for variant in spec.get("anyOf") or []:
        if _is_nested_spec(variant):
            return True
    return False


def _nested_property_paths(spec: Any, prefix: list[str]) -> list[str]:
    paths: list[str] = []
    if not isinstance(spec, dict):
        return paths
    if isinstance(spec.get("properties"), dict):
        for name, prop in spec["properties"].items():
            path = prefix + [name]
            if _is_nested_spec(prop):
                paths.append(".".join(path))
            paths.extend(_nested_property_paths(prop, path))
    if isinstance(spec.get("items"), dict):
        paths.extend(_nested_property_paths(spec["items"], prefix))
    for variant in spec.get("anyOf") or []:
        paths.extend(_nested_property_paths(variant, prefix))
    return paths


def nested_parameters(tools: list[dict[str, Any]]) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for tool in tools:
        name = str(tool.get("name") or "")
        props = (tool.get("inputSchema") or {}).get("properties") or {}
        paths: list[str] = []
        for prop, spec in props.items():
            if _is_nested_spec(spec):
                paths.append(prop)
            paths.extend(_nested_property_paths(spec, [prop]))
        if paths:
            result[name] = sorted(set(paths))
    return result


def _has_nonempty_path(value: Any, path: list[str]) -> bool:
    if not path:
        return value not in (None, "", [], {})
    if isinstance(value, list):
        return any(_has_nonempty_path(item, path) for item in value)
    if isinstance(value, dict):
        if path[0] not in value:
            return False
        return _has_nonempty_path(value[path[0]], path[1:])
    return False


def unexercised_nested(run: Run, nested: dict[str, list[str]]) -> list[str]:
    if run.domains is not None:
        return []
    missing: list[str] = []
    for tool, props in nested.items():
        if tool not in run.tools_called:
            continue
        for prop in props:
            path = prop.split(".")
            hit = any(
                result.tool == tool
                and _has_nonempty_path(result.args, path)
                for result in run.results
            )
            if not hit:
                missing.append(f"{tool}.{prop}")
    return sorted(missing)


def coverage(run: Run, live_tools: set[str]) -> dict[str, Any]:
    nested = nested_parameters(run.client.tools())
    skipped = set(run.skipped_tools)
    called_effective = run.tools_called | skipped
    return {
        "live": len(live_tools),
        "declared": len(run.declared_tools),
        "called": len(run.tools_called),
        "skipped": len(skipped),
        "skip_checks": sum(1 for result in run.results if result.status == "SKIP"),
        "missing_contracts": sorted(live_tools - run.declared_tools),
        "unknown_contract_tools": sorted(run.declared_tools - live_tools),
        "uncalled": sorted(run.declared_tools - called_effective),
        "skipped_tools": dict(sorted(run.skipped_tools.items())),
        "nested_parameter_count": sum(len(v) for v in nested.values()),
        "unexercised_nested": unexercised_nested(run, nested),
    }


def failures(run: Run) -> list[dict[str, Any]]:
    return [
        {
            "domain": r.domain,
            "scenario": r.scenario,
            "label": r.label,
            "tool": r.tool,
            "detail": r.detail,
            "args": redact(r.args),
        }
        for r in run.results
        if r.status == "FAIL"
    ]


def _metadata(run: Run, live_tools: set[str], metadata: dict[str, Any]) -> dict[str, Any]:
    return {
        "run_id": run.run_id,
        "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
        "endpoint": run.client.url,
        "live_tools": len(live_tools),
        "summary": summarize(run),
        "coverage": coverage(run, live_tools),
        "failures": failures(run),
        "skips": [
            {"domain": r.domain, "scenario": r.scenario, "label": r.label,
             "tool": r.tool, "reason": r.detail}
            for r in run.results if r.status == "SKIP"
        ],
        "warnings": list(run.warnings),
        **metadata,
    }


def write_json(run: Run, live_tools: set[str], path: str,
               metadata: dict[str, Any] | None = None) -> None:
    payload = _metadata(run, live_tools, metadata or {})
    payload["results"] = [
        {
            "domain": r.domain,
            "scenario": r.scenario,
            "label": r.label,
            "tool": r.tool,
            "status": r.status,
            "detail": r.detail,
            "elapsed": r.elapsed,
            "args": redact(r.args),
        }
        for r in run.results
    ]
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2, sort_keys=True, ensure_ascii=False)
        fh.write("\n")


def write_markdown(run: Run, live_tools: set[str], path: str,
                   metadata: dict[str, Any] | None = None,
                   domains: list[str] | None = None) -> None:
    meta = _metadata(run, live_tools, metadata or {})
    lines = [
        "# InvoiceShelf MCP Semantic Audit",
        "",
        f"- Run ID: `{run.run_id}`",
        f"- UTC: {meta['timestamp']}",
        f"- Endpoint: `{meta['endpoint']}`",
        f"- Live tools: {len(live_tools)}",
        f"- Environment: `{json.dumps(meta.get('fingerprint', {}), sort_keys=True)}`",
        f"- Identity: `{json.dumps(meta.get('identity', {}), sort_keys=True)}`",
        f"- Tenant: `{json.dumps(meta.get('tenant', {}), sort_keys=True)}`",
        "",
        "## Summary",
        "",
        "| Domain | PASS | FAIL | SKIP | WARN |",
        "|---|---:|---:|---:|---:|",
    ]
    for domain in sorted(meta["summary"]):
        row = meta["summary"][domain]
        lines.append(
            f"| {domain} | {row['PASS']} | {row['FAIL']} | "
            f"{row['SKIP']} | {row['WARN']} |"
        )
    lines += [
        "",
        "## Coverage",
        "",
        f"- Live: {meta['coverage']['live']}",
        f"- Declared: {meta['coverage']['declared']}",
        f"- Called: {meta['coverage']['called']}",
        f"- Explicitly skipped tools: {meta['coverage']['skipped']}",
        f"- Missing contracts: {meta['coverage']['missing_contracts']}",
        f"- Unknown contract tools: {meta['coverage']['unknown_contract_tools']}",
        f"- Declared but uncalled: {meta['coverage']['uncalled']}",
        f"- Nested parameters: {meta['coverage']['nested_parameter_count']}",
        f"- Unexercised nested parameters: {meta['coverage']['unexercised_nested']}",
        "",
        "## Failures",
        "",
    ]
    if meta["failures"]:
        for failure in meta["failures"]:
            lines.append(
                f"- `{failure['tool']}` — {failure['domain']}/{failure['scenario']} "
                f"{failure['label']}: {failure['detail'][:1000]}"
            )
    else:
        lines.append("None.")
    lines += ["", "## Skips", ""]
    if meta["skips"]:
        for item in meta["skips"]:
            lines.append(
                f"- `{item['tool'] or 'n/a'}` — {item['domain']}/{item['scenario']} "
                f"{item['label']}: {item['reason']}"
            )
    else:
        lines.append("None.")
    notes = meta.get("notes") or []
    if notes:
        lines += ["", "## Notes", ""]
        for note in notes:
            lines.append(f"- {note}")
    lines += ["", "## Checks", ""]
    for result in run.results:
        status = result.status
        lines.append(
            f"- **{status}** `{result.domain}/{result.scenario}` "
            f"{result.label}"
            + (f" (`{result.tool}`)" if result.tool else "")
            + (f": {result.detail[:500]}" if result.detail else "")
        )
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")

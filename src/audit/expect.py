"""Assertion helpers for the Chatwoot semantic audit suite."""

from __future__ import annotations

import datetime as dt
import re
from typing import Any, Iterable

from .mcp_client import AuditError, decode_value, normalize_records

ISO_DATETIME_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[+-]\d{2}:\d{2}|Z)$"
)
DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DURATION_RE = re.compile(r"^P(?:T|\d)")


def require(condition: Any, message: str) -> None:
    if not condition:
        raise AuditError(message)


def as_dict(value: Any, label: str = "") -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    raise AuditError(f"{label}: expected dict, got {type(value).__name__}")


def check_keys_subset(default: dict[str, Any], full: dict[str, Any],
                      label: str) -> None:
    extra = set(default) - set(full)
    require(not extra,
            f"{label}: default keys not present in full response: {sorted(extra)}")


def items_of(call, field: str = "items") -> list[Any]:
    return call.items(field)


def records_of(value: Any, label: str = "") -> list[Any]:
    try:
        return normalize_records(value, label)
    except AuditError as exc:
        raise AuditError(f"{label}: {exc}") from exc


def find_item(items: Iterable[Any], **fields: Any) -> dict[str, Any]:
    items = list(items)
    for item in items:
        if isinstance(item, dict):
            if all(item.get(key) == value for key, value in fields.items()):
                return item
    sample = []
    for item in items[:3]:
        if isinstance(item, dict):
            sample.append({k: item.get(k) for k in fields})
    raise AuditError(f"no item matched {fields}; first matches: {sample!r}")


def require_contains(items: list[Any], label: str, **fields: Any) -> dict[str, Any]:
    try:
        return find_item(items, **fields)
    except AuditError as exc:
        raise AuditError(f"{label}: {exc}") from exc


def require_not_contains(items: list[Any], label: str, **fields: Any) -> None:
    for item in items:
        if isinstance(item, dict) and all(item.get(k) == v for k, v in fields.items()):
            raise AuditError(f"{label}: unexpectedly found item matching {fields}")


def require_keys(data: dict[str, Any], *keys: str) -> None:
    require(isinstance(data, dict),
            f"expected a dict response, got {type(data).__name__}")
    missing = [key for key in keys if key not in data]
    require(not missing,
            f"response is missing keys {missing}; got {sorted(data)}")


def is_iso_datetime(value: Any) -> bool:
    if not isinstance(value, str) or not ISO_DATETIME_RE.match(value):
        return False
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.tzinfo is not None and parsed.utcoffset() is not None


def is_date_only(value: Any) -> bool:
    if not isinstance(value, str) or not DATE_ONLY_RE.match(value):
        return False
    try:
        dt.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def is_duration(value: Any) -> bool:
    return isinstance(value, str) and bool(DURATION_RE.match(value))


def require_iso_datetime(value: Any, field: str) -> str:
    require(is_iso_datetime(value),
            f"{field} is not ISO 8601 with explicit offset: {value!r}")
    return value


def require_date_only(value: Any, field: str) -> str:
    require(is_date_only(value), f"{field} is not YYYY-MM-DD date-only: {value!r}")
    return value


def all_strings(value: Any) -> list[str]:
    out: list[str] = []
    if isinstance(value, dict):
        for item in value.values():
            out.extend(all_strings(item))
    elif isinstance(value, list):
        for item in value:
            out.extend(all_strings(item))
    elif isinstance(value, str):
        out.append(value)
    return out


def find_record_id(value: Any, label: str = "") -> Any:
    """Find the first record id in a create response (handles wrappers)."""
    decoded = decode_value(value)
    if isinstance(decoded, dict):
        if decoded.get("id") is not None:
            return decoded["id"]
        for key in ("payload", "contact", "webhook", "company", "data", "result"):
            if key in decoded:
                found = find_record_id(decoded[key], label)
                if found is not None:
                    return found
        for item in decoded.values():
            found = find_record_id(item, label)
            if found is not None:
                return found
    elif isinstance(decoded, list):
        for item in decoded:
            found = find_record_id(item, label)
            if found is not None:
                return found
    return None

"""Small structured creative-query planner (no LLM, no new service).

Agents may supply a primary query, structured intent fields and explicit
query variants.  The planner keeps the original query and produces at most
three bounded, deduplicated search strings; online providers use at most two
so quota/rate limits are respected while local search may use all three.
"""
from __future__ import annotations

from typing import Any

from vidcraft.providers.contracts import SearchRequest, provider_schema_error

MAX_QUERIES = 3
MAX_ONLINE_QUERIES = 2
_INTENT_ORDER = (
    "subject",
    "action",
    "environment",
    "camera",
    "lighting",
    "mood",
    "time_of_day",
)


def _flag(filters: dict[str, Any], key: str, default: bool) -> bool:
    if key not in filters or filters.get(key) is None:
        return default
    value = filters[key]
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "1", "yes", "on"):
            return True
        if lowered in ("false", "0", "no", "off"):
            return False
    if isinstance(value, int) and not isinstance(value, bool):
        return bool(value)
    raise provider_schema_error(
        f"Discovery filter {key!r} must be a boolean", details={"filter": key})


def _clean(value: Any, limit: int = 200) -> str:
    text = " ".join(str(value or "").strip().split())
    return text[:limit]


def compose_intent(intent: dict[str, Any] | None) -> str:
    """Compose a bounded search string from structured creative intent."""
    if not isinstance(intent, dict):
        return ""
    parts = [_clean(intent.get(key)) for key in _INTENT_ORDER]
    return _clean(" ".join(part for part in parts if part))


def plan_queries(request: SearchRequest) -> list[str]:
    """Return the original query first, then bounded intent/variant queries."""
    filters = request.filters if isinstance(request.filters, dict) else {}
    raw: list[str] = []
    primary = _clean(request.query)
    if primary:
        raw.append(primary)
    intent_query = compose_intent(request.intent)
    if intent_query and (not primary or _flag(filters, "expand_intent", True)):
        raw.append(intent_query)
    for variant in request.query_variants or []:
        cleaned = _clean(variant)
        if cleaned:
            raw.append(cleaned)
    if not raw and request.asset_role:
        raw.append(_clean(request.asset_role.replace("_", " ")))
    queries: list[str] = []
    seen: set[str] = set()
    for query in raw:
        folded = query.casefold()
        if folded in seen:
            continue
        seen.add(folded)
        queries.append(query)
        if len(queries) >= MAX_QUERIES:
            break
    return queries


def provider_queries(request: SearchRequest, provider: str) -> list[str]:
    """Queries to execute for one provider, bounded by provider class."""
    queries = plan_queries(request)
    if provider == "local_library":
        return queries
    if not queries:
        return [""]
    return queries[:MAX_ONLINE_QUERIES]


def intent_metadata(request: SearchRequest) -> dict[str, Any]:
    """Secret-free provenance of the structured query plan."""
    return {
        "original_query": _clean(request.query),
        "intent": {k: _clean(v) for k, v in (request.intent or {}).items() if _clean(v)},
        "variants": [q for q in plan_queries(request)[1:]],
    }


__all__ = [
    "MAX_ONLINE_QUERIES",
    "MAX_QUERIES",
    "compose_intent",
    "intent_metadata",
    "plan_queries",
    "provider_queries",
]

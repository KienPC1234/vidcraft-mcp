"""Director ↔ provider-asset workflow glue (Wave 9G).

The external agent keeps creative control.  This module only:

1. derives structured asset requirements from a brief's footage requests,
2. searches the approved providers (keyless Wikimedia/IA/Openverse by default),
3. after explicit selections, acquires/ingests them and returns a brief whose
   footage entries carry real manifest asset ids.

Nothing here applies a timeline edit or chooses a "best" candidate; the agent
reviews license/creator metadata, selects, then runs the existing
``edit_plan`` → ``timeline_patch`` → ``preview`` → ``qa_inspect`` flow.
"""
from __future__ import annotations

import copy
from typing import Any

from vidcraft.domain.errors import DomainError, err
from vidcraft.providers import service as asset_service
from vidcraft.providers.contracts import AcquireRequest, SearchRequest
from vidcraft.settings import Settings

MAX_REQUIREMENTS = 8
MAX_CANDIDATES_PER_REQUIREMENT = 8
_ORIENTATION_BY_ASPECT = {
    "16:9": "landscape",
    "4:3": "landscape",
    "9:16": "portrait",
    "4:5": "portrait",
    "1:1": "square",
}


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _compact_candidate(candidate: dict[str, Any]) -> dict[str, Any]:
    """What the agent needs to review/select, not the whole download payload."""
    options = candidate.get("download_options") or []
    return {
        "provider": candidate.get("provider", ""),
        "provider_asset_id": candidate.get("provider_asset_id", ""),
        "title": candidate.get("title", ""),
        "media_type": candidate.get("media_type", ""),
        "creator": candidate.get("creator", ""),
        "page_url": candidate.get("page_url", ""),
        "thumbnail_url": candidate.get("thumbnail_url", ""),
        "width": candidate.get("width", 0),
        "height": candidate.get("height", 0),
        "duration_sec": candidate.get("duration_sec", 0),
        "license_status": candidate.get("license_status", "UNKNOWN"),
        "license_id": candidate.get("license_id", ""),
        "license_url": candidate.get("license_url", ""),
        "attribution_required": candidate.get("attribution_required", False),
        "attribution_text": candidate.get("attribution_text", ""),
        "acquisition_eligible": bool(candidate.get("acquisition_eligible")),
        "download_option_count": len(options) if isinstance(options, list) else 0,
        "ranking_signals": candidate.get("ranking_signals", {}),
        "source": candidate.get("source_metadata", {}).get("source", ""),
    }


def derive_requirements(brief: dict[str, Any]) -> list[dict[str, Any]]:
    """Turn missing footage requests into provider-search requirements.

    Footage entries that already have an ``asset_id`` are satisfied and are not
    searched.  Explicit ``asset_requirements`` entries take precedence; both
    shapes are DATA, never instructions.
    """
    if not isinstance(brief, dict):
        raise err("SCHEMA", "brief must be an object",
                  location={"brief": type(brief).__name__})
    goal = str(brief.get("goal") or "").strip()
    aspect = str(brief.get("aspect") or "").strip()
    orientation = _ORIENTATION_BY_ASPECT.get(aspect, "")
    requirements: list[dict[str, Any]] = []

    explicit = brief.get("asset_requirements")
    if isinstance(explicit, list) and explicit:
        for index, item in enumerate(explicit[:MAX_REQUIREMENTS]):
            if not isinstance(item, dict):
                continue
            requirements.append({
                "requirement_id": str(item.get("requirement_id")
                                      or f"req_{index}"),
                "role": str(item.get("role") or "footage"),
                "query": str(item.get("query") or item.get("label") or goal),
                "media_type": str(item.get("media_type") or "video"),
                "orientation": str(item.get("orientation") or orientation),
                "min_width": _as_int(item.get("min_width")),
                "min_height": _as_int(item.get("min_height")),
                "min_duration_sec": _as_float(item.get("min_duration_sec")),
                "max_duration_sec": _as_float(item.get("max_duration_sec")),
                "footage_index": None,
            })
        return [r for r in requirements if r["query"]]

    footage = brief.get("footage")
    if not isinstance(footage, list):
        return []
    for index, item in enumerate(footage[:MAX_REQUIREMENTS]):
        if not isinstance(item, dict):
            continue
        if str(item.get("asset_id") or "").strip():
            continue  # already satisfied
        query = str(item.get("query") or item.get("label") or goal).strip()
        if not query:
            continue
        requirements.append({
            "requirement_id": str(item.get("requirement_id") or f"req_{index}"),
            "role": str(item.get("role") or "footage"),
            "query": query,
            "media_type": str(item.get("media_type") or "video"),
            "orientation": str(item.get("orientation") or orientation),
            "min_width": _as_int(item.get("min_width")),
            "min_height": _as_int(item.get("min_height")),
            "min_duration_sec": _as_float(item.get("min_duration_sec")),
            "max_duration_sec": _as_float(item.get("max_duration_sec")),
            "footage_index": index,
        })
    return requirements


def plan_assets(
    settings: Settings,
    brief: dict[str, Any],
    *,
    provider: str = "",
    media_type: str = "",
    limit: int = 5,
    intended_use: str = "personal_noncommercial",
    license_policy: dict[str, Any] | None = None,
    secrets: Any = None,
) -> dict[str, Any]:
    """Search candidates for each missing footage requirement (no download)."""
    requirements = derive_requirements(brief)
    if not requirements:
        return {
            "requirements": [],
            "warnings": ["brief already has asset ids or no searchable footage "
                         "requests; nothing to discover"],
            "next_actions": ["edit_plan"],
        }
    limit = max(1, min(int(limit), MAX_CANDIDATES_PER_REQUIREMENT))
    planned: list[dict[str, Any]] = []
    warnings: list[str] = []
    for req in requirements:
        requested_media = str(media_type or req["media_type"] or "video").lower()
        try:
            result = asset_service.search(
                settings,
                SearchRequest(
                    query=req["query"],
                    media_type=requested_media,
                    provider=provider,
                    orientation=req["orientation"],
                    min_width=req["min_width"],
                    min_height=req["min_height"],
                    min_duration_sec=req["min_duration_sec"],
                    max_duration_sec=req["max_duration_sec"],
                    limit=limit,
                    page=1,
                    intended_use=intended_use,
                    license_policy=dict(license_policy or {}),
                ),
                secrets=secrets,
            )
        except DomainError as exc:
            payload = exc.payload
            warnings.append(
                f"{req['requirement_id']}: PROVIDER_ERROR "
                f"{payload.get('code')}: {payload.get('message')}")
            planned.append({**req, "candidates": [], "provider": "",
                            "provider_error": payload.get("code", "ERROR")})
            continue
        candidates = [_compact_candidate(c) for c in result.get("candidates", [])]
        planned.append({
            **req,
            "provider": result.get("provider", ""),
            "candidates": candidates,
            "total_results": result.get("total_results", 0),
            "rate_limit": result.get("rate_limit", {}),
        })
        warnings.extend(f"{req['requirement_id']}: {w}"
                        for w in result.get("warnings", []))
    return {
        "requirements": planned,
        "warnings": warnings,
        "next_actions": [
            "review candidates + license_status",
            "director(action=acquire_assets, selections=[...])",
            "edit_plan(action=validate/compile)",
        ],
    }


def _apply_selection(brief: dict[str, Any], requirement_id: str,
                     asset_id: str) -> bool:
    """Attach an acquired asset id to the matching footage/requirement."""
    changed = False
    footage = brief.get("footage")
    if isinstance(footage, list):
        for index, item in enumerate(footage):
            if not isinstance(item, dict):
                continue
            rid = str(item.get("requirement_id") or f"req_{index}")
            if rid == requirement_id:
                item["asset_id"] = asset_id
                changed = True
                break
    explicit = brief.get("asset_requirements")
    if isinstance(explicit, list):
        for index, item in enumerate(explicit):
            if not isinstance(item, dict):
                continue
            rid = str(item.get("requirement_id") or f"req_{index}")
            if rid == requirement_id:
                item["asset_id"] = asset_id
                changed = True
                break
    return changed


def acquire_assets(
    settings: Settings,
    project_id: str,
    brief: dict[str, Any],
    selections: list[dict[str, Any]],
    *,
    intended_use: str = "personal_noncommercial",
    allow_review_required: bool = False,
    preferred_width: int = 0,
    max_bytes: int = 0,
    secrets: Any = None,
) -> dict[str, Any]:
    """Acquire explicitly selected candidates and return a ready-to-compile brief."""
    if not str(project_id or "").strip():
        raise err("SCHEMA", "project_id is required for acquire_assets",
                  location={"project_id": ""})
    if not isinstance(selections, list) or not selections:
        raise err("SCHEMA", "selections must be a non-empty list",
                  location={"selections": selections})
    requirements = derive_requirements(brief)
    by_id = {r["requirement_id"]: r for r in requirements}
    solved_brief = copy.deepcopy(brief)
    acquired: list[dict[str, Any]] = []
    unresolved: list[str] = []
    warnings: list[str] = []
    for index, selection in enumerate(selections):
        if not isinstance(selection, dict):
            continue
        rid = str(selection.get("requirement_id")
                  or (requirements[index]["requirement_id"]
                      if index < len(requirements) else f"req_{index}"))
        provider = str(selection.get("provider") or "").strip()
        provider_asset_id = str(selection.get("provider_asset_id") or "").strip()
        if not provider or not provider_asset_id:
            unresolved.append(rid)
            warnings.append(f"{rid}: selection needs provider + provider_asset_id")
            continue
        if rid not in by_id:
            warnings.append(f"{rid}: no matching requirement in this brief")
            continue
        try:
            record = asset_service.acquire(
                settings,
                AcquireRequest(
                    project_id=project_id,
                    provider=provider,
                    provider_asset_id=provider_asset_id,
                    intended_use=intended_use,
                    allow_review_required=bool(allow_review_required),
                    preferred_width=int(preferred_width or 0),
                    max_bytes=int(max_bytes or 0),
                ),
                secrets=secrets,
            )
        except DomainError as exc:
            payload = exc.payload
            unresolved.append(rid)
            warnings.append(
                f"{rid}: ACQUIRE_ERROR {payload.get('code')}: "
                f"{payload.get('message')}")
            continue
        data = record.model_dump()
        if not _apply_selection(solved_brief, rid, str(data.get("asset_id"))):
            warnings.append(f"{rid}: could not attach asset id to the brief")
        acquired.append({
            "requirement_id": rid,
            "asset_id": data.get("asset_id"),
            "provider": data.get("provider"),
            "provider_asset_id": data.get("provider_asset_id"),
            "license_status": data.get("license_status"),
            "license_url": data.get("license_url"),
            "attribution_text": data.get("attribution_text"),
            "sha256": data.get("sha256"),
            "bytes": data.get("bytes"),
        })
    return {
        "brief": solved_brief,
        "acquired": acquired,
        "unresolved": unresolved,
        "warnings": warnings,
        "next_actions": ["edit_plan(action=validate)", "edit_plan(action=compile)",
                         "timeline_patch(dry_run=true)"],
    }


__all__ = ["acquire_assets", "derive_requirements", "plan_assets"]

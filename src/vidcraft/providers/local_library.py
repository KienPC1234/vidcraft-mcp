"""Local project-media "provider" adapter for footage discovery.

This adapter is not a download source: it searches already-authorized assets
inside a project (or explicitly requested workspace projects) and returns
project-compatible asset references and source-time segments.  Acquisition is
disabled at the registry level; use the returned asset_id with existing
timeline operations.
"""
from __future__ import annotations

from typing import Any

from vidcraft.media import local_search
from vidcraft.providers.contracts import (
    AssetCandidate,
    SearchRequest,
    SearchResult,
    provider_not_found,
    provider_schema_error,
)
from vidcraft.providers.query import provider_queries
from vidcraft.settings import Settings

PROVIDER = "local_library"
DOWNLOAD_HOSTS: frozenset[str] = frozenset()
API_HOSTS: frozenset[str] = frozenset()
MAX_RESULTS = 50


def _candidate_from_hit(hit: dict[str, Any]) -> AssetCandidate:
    project_id = str(hit.get("project_id") or "")
    asset_id = str(hit.get("asset_id") or "")
    source_meta = {
        "source": "local_library",
        "project_id": project_id,
        "asset_id": asset_id,
        "collection": hit.get("collection", project_id),
        "filename": hit.get("filename", ""),
        "match_type": hit.get("match_type", ""),
        "matched_terms": list(hit.get("matched_terms") or []),
        "matched_query": hit.get("matched_query", ""),
        "snippets": list(hit.get("snippets") or []),
        "language": hit.get("lang", ""),
        "fps_num": int(hit.get("fps_num") or 30),
        "fps_den": int(hit.get("fps_den") or 1),
        "orientation": hit.get("orientation", ""),
        "has_audio": hit.get("has_audio"),
        "timestamps_available": bool(hit.get("timestamps_available", False)),
        "available": hit.get("available"),
        "source_rel": hit.get("source_rel", ""),
        "tags": list(hit.get("tags") or []),
    }
    warnings: list[str] = []
    if hit.get("available") is False:
        warnings.append("asset file is offline or outside approved roots")
    raw_license_status = str(hit.get("license_status") or "UNKNOWN")
    if raw_license_status not in ("ALLOWED", "REVIEW_REQUIRED", "DENIED", "UNKNOWN"):
        raw_license_status = "UNKNOWN"
    return AssetCandidate(
        provider=PROVIDER,
        provider_asset_id=f"{project_id}:{asset_id}",
        title=str(hit.get("title") or hit.get("filename") or asset_id)[:300],
        media_type=str(hit.get("kind") or "video"),  # type: ignore[arg-type]
        asset_role="footage" if hit.get("kind") == "video" else "",
        creator=str(hit.get("creator") or ""),
        page_url=str(hit.get("page_url") or ""),
        preview_url="",
        thumbnail_url="",
        width=int(hit.get("width") or 0),
        height=int(hit.get("height") or 0),
        duration_sec=float(hit.get("duration_sec") or 0.0),
        license_id=str(hit.get("license_id") or ""),
        license_url=str(hit.get("license_url") or ""),
        license_status=raw_license_status,  # type: ignore[arg-type]
        attribution_required=bool(hit.get("attribution_required") or False),
        attribution_text=str(hit.get("attribution_text") or ""),
        source_metadata=source_meta,
        acquisition_eligible=False,
        reference_only=False,
        start_ms=int(hit.get("start_ms") or 0),
        end_ms=int(hit.get("end_ms") or 0),
        start_frame=int(hit.get("start_frame") or 0),
        end_frame=int(hit.get("end_frame") or 0),
        match_type=str(hit.get("match_type") or ""),
        relevance=float(hit.get("relevance") or 0.0),
        reason=str(hit.get("reason") or ""),
        reasons=[str(hit.get("reason") or "")] if hit.get("reason") else [],
        warnings=warnings,
        ranking_signals={
            "score": float(hit.get("score") or 0.0),
            "relevance": float(hit.get("relevance") or 0.0),
            "source": "local_library",
        },
        download_options=[],
    )


def search(settings: Settings, request: SearchRequest, key: str) -> SearchResult:
    _ = key
    project_id = str(request.project_id or "").strip()
    filters = dict(request.filters if isinstance(request.filters, dict) else {})
    for key in ("orientation", "min_width", "min_height",
                "min_duration_sec", "max_duration_sec"):
        value = getattr(request, key, None)
        if value not in (None, "", 0, 0.0) and key not in filters:
            filters[key] = value
    scope = str(filters.get("scope") or "project").strip().lower()
    if not project_id and scope != "workspace":
        raise provider_schema_error(
            "local_library search requires project_id (or filters.scope=workspace)",
            provider=PROVIDER,
            location={"project_id": project_id},
        )
    queries = provider_queries(request, PROVIDER)
    limit = max(1, min(int(request.limit), MAX_RESULTS))
    page = max(1, int(request.page))
    if page > 1:
        raise provider_schema_error(
            "local_library does not support page > 1; refine query/filters or raise limit",
            provider=PROVIDER,
            location={"page": page},
        )
    result = local_search.search(
        settings,
        project_id,
        request.query,
        media_type=request.media_type,
        filters=filters,
        queries=queries,
        limit=limit * page,
    )
    hits = list(result.get("hits", []))
    page_hits = hits[(page - 1) * limit: page * limit]
    candidates = [_candidate_from_hit(hit) for hit in page_hits]
    warnings = list(result.get("warnings") or [])
    warnings.extend(
        f"{d.get('code')}: {d.get('message')}"
        for d in result.get("diagnostics", [])
        if str(d.get("stage") or "").startswith("semantic")
    )
    if not candidates and result.get("returned", 0) == 0:
        warnings.append("No local assets matched the query and filters.")
    source_meta_queries = list(result.get("queries_used") or [])
    return SearchResult(
        provider=PROVIDER,
        query=request.query,
        candidates=candidates,
        page=page,
        per_page=limit,
        total_results=int(result.get("returned") or len(hits)),
        rate_limit={"limited": False, "local": True},
        cached=False,
        warnings=list(dict.fromkeys(warnings)),
        reference_only=False,
        queries_used=source_meta_queries,
        diagnostics=list(result.get("diagnostics") or []),
        filter_report=dict(result.get("filter_report") or {}),
        unsupported_filters=list(result.get("unsupported_filters") or []),
    )


def resolve(settings: Settings, provider_asset_id: str, key: str) -> AssetCandidate:
    _ = key
    raw = str(provider_asset_id or "").strip()
    if ":" not in raw:
        raise provider_schema_error(
            "local_library asset id must be project_id:asset_id",
            provider=PROVIDER,
            location={"provider_asset_id": provider_asset_id},
        )
    project_id, _, asset_id = raw.partition(":")
    if not project_id or not asset_id:
        raise provider_schema_error(
            "local_library asset id must be project_id:asset_id",
            provider=PROVIDER,
            location={"provider_asset_id": provider_asset_id},
        )
    from vidcraft.app.assets import get_assets_manifest

    try:
        raw_info = get_assets_manifest(settings, project_id).get(asset_id)
    except Exception:  # noqa: BLE001
        raw_info = None
    if not isinstance(raw_info, dict):
        raise provider_not_found(
            "Local project asset was not found",
            provider=PROVIDER,
            location={"provider_asset_id": provider_asset_id},
        )
    info: dict[str, Any] = raw_info
    kind = str(info.get("kind") or "video")
    prov_raw = info.get("provenance")
    prov: dict[str, Any] = prov_raw if isinstance(prov_raw, dict) else {}
    sm_raw = prov.get("source_metadata")
    sm: dict[str, Any] = sm_raw if isinstance(sm_raw, dict) else {}
    filename = str(info.get("rel") or info.get("path") or "").replace("\\", "/").rsplit("/", 1)[-1]
    hit = {
        "project_id": project_id,
        "asset_id": asset_id,
        "collection": project_id,
        "kind": kind,
        "title": str(info.get("title") or prov.get("title") or sm.get("title") or filename),
        "filename": filename,
        "creator": str(prov.get("creator") or ""),
        "width": int(info.get("width") or 0),
        "height": int(info.get("height") or 0),
        "duration_sec": float(info.get("duration") or info.get("duration_sec") or 0.0),
        "orientation": "",
        "has_audio": info.get("has_audio"),
        "license_id": str(prov.get("license_id") or ""),
        "license_url": str(prov.get("license_url") or ""),
        "license_status": (
            str(prov.get("license_status") or "UNKNOWN")
            if str(prov.get("license_status") or "UNKNOWN")
            in ("ALLOWED", "REVIEW_REQUIRED", "DENIED", "UNKNOWN")
            else "UNKNOWN"
        ),
        "attribution_required": bool(prov.get("attribution_required") or False),
        "attribution_text": str(prov.get("attribution_text") or ""),
        "page_url": str(prov.get("page_url") or ""),
        "match_type": "resolve",
        "relevance": 1.0,
        "score": 1.0,
        "reason": "resolved local project asset",
        "source_rel": str(info.get("rel") or ""),
        "tags": list(info.get("tags") or sm.get("tags") or []) if isinstance(info.get("tags") or sm.get("tags"), list) else [],
        "available": None,
    }
    return _candidate_from_hit(hit)


__all__ = ["API_HOSTS", "DOWNLOAD_HOSTS", "PROVIDER", "resolve", "search"]

"""YouTube Data API v3 reference-discovery provider.

This adapter is deliberately **reference-only**: it discovers YouTube videos
as visual references and never downloads video streams, audio, or thumbnails.
``DOWNLOAD_HOSTS`` is empty and every candidate has
``acquisition_eligible=False``, ``reference_only=True`` and no download
options or fetchable preview URLs.

The API key travels in the query string.  It is never echoed in errors,
warnings, candidates, or metadata; upstream error bodies are parsed for a
bounded reason/status only and raw payloads are never stored.
"""
from __future__ import annotations

import json
import re
import time
import urllib.parse
from typing import Any

from vidcraft.domain.errors import DomainError, scrub_secrets
from vidcraft.providers.contracts import (
    AssetCandidate,
    SearchRequest,
    SearchResult,
    provider_not_configured,
    provider_not_found,
    provider_quota_exceeded,
    provider_rate_limited,
    provider_schema_error,
    provider_unavailable,
    provider_unsupported,
    rate_limit_from_headers,
)
from vidcraft.providers.http import safe_fetch
from vidcraft.settings import Settings

PROVIDER = "youtube"
API_HOSTS = frozenset({"www.googleapis.com"})
DOWNLOAD_HOSTS: frozenset[str] = frozenset()
ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
MAX_API_BYTES = 4 * 1024 * 1024
LICENSE_ID = "youtube-reference"
LICENSE_URL = "https://www.youtube.com/t/terms"

_API_BASE = "https://www.googleapis.com/youtube/v3"
_SEARCH_URL = f"{_API_BASE}/search"
_VIDEOS_URL = f"{_API_BASE}/videos"
_MAX_IDS = 50
_DURATION_RE = re.compile(
    r"^P(?:(?P<days>\d+)D)?"
    r"(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+(?:\.\d+)?)S)?)?$"
)
_QUOTA_REASONS = frozenset({"quotaexceeded", "dailylimitexceeded"})
_RATE_REASONS = frozenset({"ratelimitexceeded", "userratelimitexceeded"})
_SAFE_SEARCH = frozenset({"strict", "moderate", "none"})
_ORDER_VALUES = {
    "date": "date",
    "rating": "rating",
    "relevance": "relevance",
    "title": "title",
    "videocount": "videoCount",
    "viewcount": "viewCount",
}


def _text(value: Any, limit: int, *, secret: str = "") -> str:
    raw = str(value or "")
    if secret:
        raw = raw.replace(secret, "[redacted]")
    return scrub_secrets(raw).strip()[:limit]


def _token(value: Any, *, secret: str = "", limit: int = 64) -> str:
    raw = _text(value, max(limit * 2, 128), secret=secret)
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw).strip("_")
    return cleaned[:limit]


def _optional_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered == "true":
            return True
        if lowered == "false":
            return False
    return None


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return False


def _filter_str(filters: dict[str, Any], *names: str) -> str:
    for name in names:
        if name not in filters:
            continue
        value = filters.get(name)
        if value is None:
            continue
        text = str(value).strip()
        if text:
            return text
    return ""


def _filter_flag(filters: dict[str, Any], *names: str) -> bool:
    return any(_truthy(filters.get(name)) for name in names if name in filters)


def _parse_iso_duration(value: Any) -> float:
    text = str(value or "").strip()
    if not text:
        return 0.0
    match = _DURATION_RE.fullmatch(text)
    if match is None:
        return 0.0
    if not any(match.group(name) for name in ("days", "hours", "minutes", "seconds")):
        return 0.0
    try:
        days = float(match.group("days") or 0)
        hours = float(match.group("hours") or 0)
        minutes = float(match.group("minutes") or 0)
        seconds = float(match.group("seconds") or 0)
    except (TypeError, ValueError):
        return 0.0
    total = days * 86400 + hours * 3600 + minutes * 60 + seconds
    return total if total > 0 else 0.0


def _video_duration_param(min_sec: Any, max_sec: Any) -> str:
    """Map a duration range to YouTube's coarse videoDuration filter.

    Only an unambiguous range is mapped; ranges crossing YouTube's
    short/medium/long buckets are filtered post-hoc instead.
    """
    try:
        min_s = max(0.0, float(min_sec or 0))
    except (TypeError, ValueError):
        min_s = 0.0
    try:
        max_s = max(0.0, float(max_sec or 0))
    except (TypeError, ValueError):
        max_s = 0.0
    if min_s <= 0 and max_s <= 0:
        return ""
    if max_s > 0 and max_s <= 240 and min_s < 240:
        return "short"
    if min_s >= 1200:
        return "long"
    if min_s >= 240 and max_s > 0 and max_s <= 1200:
        return "medium"
    return ""


def _decode_json(body: bytes, *, action: str) -> dict[str, Any]:
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise provider_unavailable(
            "YouTube returned invalid JSON",
            provider=PROVIDER,
            details={"action": action},
        ) from None
    if not isinstance(payload, dict):
        raise provider_unavailable(
            "YouTube returned a non-object JSON payload",
            provider=PROVIDER,
            details={"action": action},
        )
    return payload


def _error_info(body: bytes) -> tuple[str, str]:
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return "", ""
    if not isinstance(payload, dict):
        return "", ""
    error = payload.get("error")
    if not isinstance(error, dict):
        return "", ""
    reason = ""
    errors = error.get("errors")
    if isinstance(errors, list) and errors and isinstance(errors[0], dict):
        reason = str(errors[0].get("reason") or "").strip()
    status = str(error.get("status") or "").strip()
    return reason, status


def _safe_get(url: str, key: str) -> tuple[int, dict[str, str], bytes]:
    try:
        status, headers, body, _final_url = safe_fetch(
            url,
            allowed_hosts=API_HOSTS,
            headers={"Accept": "application/json"},
            max_bytes=MAX_API_BYTES,
            timeout=20,
        )
    except DomainError as exc:
        message = str(exc)
        if key:
            message = message.replace(key, "[redacted]")
        raise provider_unavailable(
            f"YouTube API request failed: {scrub_secrets(message)}",
            provider=PROVIDER,
            details={"error": type(exc).__name__},
        ) from None
    return status, headers, body


def _status_error(
    status: int,
    headers: dict[str, str],
    body: bytes,
    *,
    key: str,
    action: str,
) -> DomainError:
    reason, api_status = _error_info(body)
    reason_l = reason.lower()
    api_status_u = api_status.upper()
    details: dict[str, Any] = {"status": int(status), "action": action}
    if reason:
        details["reason"] = _token(reason, secret=key)
    if api_status:
        details["api_status"] = _token(api_status, secret=key)

    if status in (400, 401, 403):
        if status == 400 and reason_l in ("keyinvalid", "iprefererblocked",
                                          "accessnotconfigured", "servicedisabled"):
            return provider_not_configured(
                "YouTube API key is invalid or the YouTube Data API is not available",
                provider=PROVIDER,
                details=details,
                suggestions=[
                    {"hint": "Configure a valid YouTube Data API v3 key in the local Settings GUI."}
                ],
            )
        if status == 400:
            return provider_unavailable(
                f"YouTube rejected the {action} request (HTTP 400)",
                provider=PROVIDER,
                details=details,
            )
        if status == 403 and reason_l in _QUOTA_REASONS:
            return provider_quota_exceeded(
                f"YouTube API quota exceeded during {action}",
                provider=PROVIDER,
                details=details,
            )
        if status == 403 and reason_l in _RATE_REASONS:
            rate_info = rate_limit_from_headers(status, headers)
            details.update(rate_info)
            return provider_rate_limited(
                f"YouTube API rate limit reached during {action}",
                provider=PROVIDER,
                details=details,
            )
        if status == 403 and not reason_l and api_status_u == "RESOURCE_EXHAUSTED":
            return provider_quota_exceeded(
                f"YouTube API quota exceeded during {action}",
                provider=PROVIDER,
                details=details,
            )
        return provider_not_configured(
            "YouTube API key is not configured or the YouTube Data API is disabled",
            provider=PROVIDER,
            details=details,
            suggestions=[
                {"hint": "Configure a valid YouTube Data API v3 key in the local Settings GUI."}
            ],
        )
    if status == 429:
        rate_info = rate_limit_from_headers(status, headers)
        details.update(rate_info)
        return provider_rate_limited(
            f"YouTube API rate limit reached during {action}",
            provider=PROVIDER,
            details=details,
        )
    if status == 404:
        return provider_not_found(
            f"YouTube {action} resource was not found",
            provider=PROVIDER,
            details=details,
        )
    return provider_unavailable(
        f"YouTube returned HTTP {status} during {action}",
        provider=PROVIDER,
        details=details,
    )


def _get_json(url: str, key: str, *, action: str) -> tuple[dict[str, Any], dict[str, str]]:
    status, headers, body = _safe_get(url, key)
    if status != 200:
        raise _status_error(status, headers, body, key=key, action=action)
    return _decode_json(body, action=action), headers


def _extract_video_id(item: dict[str, Any]) -> str:
    raw = item.get("id")
    if isinstance(raw, dict):
        candidate = str(raw.get("videoId") or "").strip()
    elif isinstance(raw, str):
        candidate = raw.strip()
    else:
        candidate = ""
    return candidate if ID_RE.fullmatch(candidate) else ""


def _region_restriction(value: Any) -> dict[str, list[str]]:
    if not isinstance(value, dict):
        return {}
    out: dict[str, list[str]] = {}
    for name in ("allowed", "blocked"):
        raw = value.get(name)
        if not isinstance(raw, list):
            continue
        entries = []
        for entry in raw:
            code = re.sub(r"[^A-Za-z0-9_-]+", "", str(entry or ""))[:8]
            if code:
                entries.append(code)
        if entries:
            out[name] = entries[:50]
    return out


def _snippet_field(
    snippet: dict[str, Any], fallback: dict[str, Any], name: str
) -> Any:
    value = snippet.get(name)
    if value not in (None, ""):
        return value
    if fallback:
        return fallback.get(name)
    return None


def _normalize_video(
    video_id: str,
    video: dict[str, Any],
    fallback_snippet: dict[str, Any],
    query: str,
    *,
    key: str = "",
) -> AssetCandidate:
    snippet = video.get("snippet")
    if not isinstance(snippet, dict):
        snippet = {}
    details = video.get("contentDetails")
    if not isinstance(details, dict):
        details = {}
    status = video.get("status")
    if not isinstance(status, dict):
        status = {}

    title_raw = _snippet_field(snippet, fallback_snippet, "title")
    title = _text(title_raw, 200, secret=key) or f"YouTube video {video_id}"
    channel_title = _text(
        _snippet_field(snippet, fallback_snippet, "channelTitle"), 200, secret=key
    )
    channel_id = _text(
        _snippet_field(snippet, fallback_snippet, "channelId"), 64, secret=key
    )
    published_at = _text(
        _snippet_field(snippet, fallback_snippet, "publishedAt"), 64, secret=key
    )
    description = _text(
        _snippet_field(snippet, fallback_snippet, "description"), 500, secret=key
    )
    live_broadcast = _text(
        _snippet_field(snippet, fallback_snippet, "liveBroadcastContent"),
        32,
        secret=key,
    )
    duration_iso = _text(details.get("duration"), 32, secret=key)
    definition = _text(details.get("definition"), 16, secret=key)
    embeddable = _optional_bool(status.get("embeddable"))
    if embeddable is None:
        embeddable = _optional_bool(details.get("embeddable"))
    licensed_content = _optional_bool(details.get("licensedContent"))
    if licensed_content is None:
        licensed_content = _optional_bool(status.get("licensedContent"))
    privacy_status = _text(status.get("privacyStatus"), 32, secret=key)

    return AssetCandidate(
        provider=PROVIDER,
        provider_asset_id=video_id,
        title=title,
        media_type="video",
        creator=channel_title,
        page_url=f"https://www.youtube.com/watch?v={video_id}",
        preview_url="",
        thumbnail_url="",
        width=0,
        height=0,
        duration_sec=_parse_iso_duration(duration_iso),
        license_id=LICENSE_ID,
        license_url=LICENSE_URL,
        license_status="UNKNOWN",
        attribution_required=False,
        attribution_text="",
        source_metadata={
            "source": "youtube",
            "channel_id": channel_id,
            "channel_title": channel_title,
            "published_at": published_at,
            "description": description,
            "duration_iso8601": duration_iso,
            "definition": definition,
            "embeddable": embeddable,
            "privacy_status": privacy_status,
            "live_broadcast_content": live_broadcast,
            "licensed_content": licensed_content,
            "region_restriction": _region_restriction(details.get("regionRestriction")),
            "matched_query": _text(query, 200, secret=key),
        },
        acquisition_eligible=False,
        ranking_signals={},
        cached_at=time.time(),
        download_options=[],
        reference_only=True,
    )


def search(settings: Settings, request: SearchRequest, key: str) -> SearchResult:
    """Search YouTube videos as reference-only candidates.  Never echoes the key."""
    _ = settings
    api_key = str(key or "").strip()
    if not api_key:
        raise provider_not_configured(
            "YouTube API key is not configured",
            provider=PROVIDER,
            suggestions=[
                {"hint": "Configure a YouTube Data API v3 key in the local Settings GUI."}
            ],
        )
    media = str(request.media_type or "").strip().lower()
    if media and media != "video":
        raise provider_unsupported(
            "YouTube provides reference videos only", provider=PROVIDER
        )

    filters = request.filters if isinstance(request.filters, dict) else {}
    page = max(1, int(request.page))
    limit = max(1, min(int(request.limit), 50))
    page_token = _filter_str(filters, "page_token")
    if page > 1 and not page_token:
        raise provider_schema_error(
            "YouTube pagination requires filters.page_token from next_page_token",
            provider=PROVIDER,
            details={"page": page},
        )

    safe_search = _filter_str(filters, "safe_search", "youtube_safe_search").lower()
    if not safe_search:
        safe_search = "strict"
    if safe_search not in _SAFE_SEARCH:
        raise provider_schema_error(
            "YouTube safe_search must be one of strict, moderate, none",
            provider=PROVIDER,
            details={"filter": "safe_search"},
        )

    order_raw = _filter_str(filters, "order", "youtube_order") or "relevance"
    order = _ORDER_VALUES.get(order_raw.lower())
    if order is None:
        raise provider_schema_error(
            "YouTube order must be one of date, rating, relevance, title, videoCount, viewCount",
            provider=PROVIDER,
            details={"filter": "order"},
        )

    params: dict[str, Any] = {
        "part": "snippet",
        "type": "video",
        "q": request.query,
        "maxResults": str(limit),
        "key": api_key,
        "safeSearch": safe_search,
        "order": order,
    }
    if page_token:
        params["pageToken"] = page_token
    channel_id = _filter_str(filters, "youtube_channel_id", "channel_id")
    if channel_id:
        params["channelId"] = channel_id
    region = _filter_str(filters, "region", "youtube_region")
    if region:
        params["regionCode"] = region
    language = _filter_str(filters, "language", "youtube_language")
    if language:
        params["relevanceLanguage"] = language
    definition = _filter_str(filters, "definition", "youtube_definition").lower()
    if definition in ("high", "standard"):
        params["videoDefinition"] = definition
    if _filter_flag(filters, "embeddable_only", "youtube_embeddable_only"):
        params["videoEmbeddable"] = "true"
    license_filter = _filter_str(
        filters, "youtube_license", "license"
    ).lower().replace("_", "")
    if license_filter == "creativecommon":
        params["videoLicense"] = "creativeCommon"
    published_after = _filter_str(filters, "youtube_published_after")
    if published_after:
        params["publishedAfter"] = published_after
    published_before = _filter_str(filters, "youtube_published_before")
    if published_before:
        params["publishedBefore"] = published_before
    duration_param = _video_duration_param(
        request.min_duration_sec, request.max_duration_sec
    )
    if duration_param:
        params["videoDuration"] = duration_param

    search_url = f"{_SEARCH_URL}?{urllib.parse.urlencode(params)}"
    payload, headers = _get_json(search_url, api_key, action="search")

    raw_items = payload.get("items")
    if not isinstance(raw_items, list):
        raw_items = []
    entries: list[tuple[str, dict[str, Any]]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        video_id = _extract_video_id(item)
        if not video_id:
            continue
        snippet = item.get("snippet")
        entries.append((video_id, snippet if isinstance(snippet, dict) else {}))

    enriched: dict[str, dict[str, Any]] = {}
    ids: list[str] = []
    for video_id, _snippet in entries:
        if video_id not in ids:
            ids.append(video_id)
        if len(ids) >= _MAX_IDS:
            break
    if ids:
        videos_params = {
            "part": "snippet,contentDetails,status",
            "id": ",".join(ids),
            "key": api_key,
        }
        videos_url = f"{_VIDEOS_URL}?{urllib.parse.urlencode(videos_params)}"
        videos_payload, _videos_headers = _get_json(
            videos_url, api_key, action="videos.list"
        )
        video_items = videos_payload.get("items")
        if isinstance(video_items, list):
            for video in video_items:
                if not isinstance(video, dict):
                    continue
                vid = str(video.get("id") or "").strip()
                if ID_RE.fullmatch(vid):
                    enriched[vid] = video

    embeddable_only = _filter_flag(
        filters, "embeddable_only", "youtube_embeddable_only"
    )
    min_duration = float(request.min_duration_sec or 0)
    max_duration = float(request.max_duration_sec or 0)
    constrained_duration = min_duration > 0 or max_duration > 0

    candidates: list[AssetCandidate] = []
    skipped_unavailable = 0
    skipped_nonpublic = 0
    skipped_unembeddable = 0
    dropped_unknown_duration = 0

    for video_id, fallback_snippet in entries:
        video = enriched.get(video_id)
        if video is None:
            skipped_unavailable += 1
            continue
        status = video.get("status")
        if not isinstance(status, dict):
            status = {}
        privacy = str(status.get("privacyStatus") or "").strip()
        if privacy != "public":
            skipped_nonpublic += 1
            continue
        details = video.get("contentDetails")
        if not isinstance(details, dict):
            details = {}
        embeddable = _optional_bool(status.get("embeddable"))
        if embeddable is None:
            embeddable = _optional_bool(details.get("embeddable"))
        if embeddable_only and embeddable is False:
            skipped_unembeddable += 1
            continue
        candidate = _normalize_video(
            video_id, video, fallback_snippet, request.query, key=api_key
        )
        if constrained_duration:
            duration = candidate.duration_sec
            if duration <= 0:
                dropped_unknown_duration += 1
                continue
            if min_duration > 0 and duration < min_duration:
                continue
            if max_duration > 0 and duration > max_duration:
                continue
        candidates.append(candidate)

    warnings: list[str] = []
    if skipped_unavailable:
        warnings.append(
            f"Excluded {skipped_unavailable} unavailable or deleted YouTube video(s)."
        )
    if skipped_nonpublic:
        warnings.append(
            f"Excluded {skipped_nonpublic} non-public YouTube video(s)."
        )
    if skipped_unembeddable:
        warnings.append(
            f"Excluded {skipped_unembeddable} YouTube video(s) that do not allow embedding."
        )
    if dropped_unknown_duration:
        warnings.append(
            f"Excluded {dropped_unknown_duration} candidate(s) with unknown duration "
            "because a duration range was requested."
        )
    if not candidates:
        warnings.append("YouTube returned no matching reference videos.")

    page_info = payload.get("pageInfo")
    total_results = 0
    if isinstance(page_info, dict):
        try:
            total_results = max(0, int(page_info.get("totalResults") or 0))
        except (TypeError, ValueError):
            total_results = 0
    next_page_token = str(payload.get("nextPageToken") or "").strip()

    return SearchResult(
        provider=PROVIDER,
        query=request.query,
        candidates=candidates,
        page=page,
        per_page=limit,
        total_results=total_results,
        rate_limit={"limited": False},
        cached=False,
        warnings=warnings,
        reference_only=True,
        queries_used=[request.query],
        next_page_token=next_page_token,
    )


def resolve(settings: Settings, provider_asset_id: str, key: str) -> AssetCandidate:
    """Resolve one YouTube video as a reference-only candidate."""
    _ = settings
    aid = str(provider_asset_id or "").strip()
    if not ID_RE.fullmatch(aid):
        raise provider_schema_error(
            "YouTube asset id must be an 11-character video id",
            provider=PROVIDER,
            location={"provider_asset_id": provider_asset_id},
        )
    api_key = str(key or "").strip()
    if not api_key:
        raise provider_not_configured(
            "YouTube API key is not configured",
            provider=PROVIDER,
            suggestions=[
                {"hint": "Configure a YouTube Data API v3 key in the local Settings GUI."}
            ],
        )
    params = {
        "part": "snippet,contentDetails,status",
        "id": aid,
        "key": api_key,
    }
    url = f"{_VIDEOS_URL}?{urllib.parse.urlencode(params)}"
    payload, _headers = _get_json(url, api_key, action="resolve")
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        raise provider_not_found(
            f"YouTube video {aid} was not found or is unavailable",
            provider=PROVIDER,
            location={"provider_asset_id": aid},
        )
    video: dict[str, Any] | None = None
    for item in items:
        if not isinstance(item, dict):
            continue
        item_id = str(item.get("id") or "").strip()
        if item_id == aid:
            video = item
            break
    if video is None:
        raise provider_not_found(
            f"YouTube video {aid} was not found or is unavailable",
            provider=PROVIDER,
            location={"provider_asset_id": aid},
        )
    status = video.get("status")
    if isinstance(status, dict):
        privacy = str(status.get("privacyStatus") or "").strip()
        if privacy and privacy != "public":
            raise provider_not_found(
                f"YouTube video {aid} was not found or is unavailable",
                provider=PROVIDER,
                location={"provider_asset_id": aid},
            )
    return _normalize_video(aid, video, {}, "", key=api_key)


__all__ = [
    "API_HOSTS",
    "DOWNLOAD_HOSTS",
    "ID_RE",
    "LICENSE_ID",
    "LICENSE_URL",
    "MAX_API_BYTES",
    "PROVIDER",
    "resolve",
    "search",
]

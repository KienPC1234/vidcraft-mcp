"""Pexels provider adapter (mocked contract in CI; live API not claimed).

Endpoints:
  * images: ``https://api.pexels.com/v1/search``
  * videos: ``https://api.pexels.com/videos/search``
  * single video: ``https://api.pexels.com/videos/videos/{id}``
  * single photo: ``https://api.pexels.com/v1/photos/{id}``

Pexels' license does not require attribution, but it does not grant a blank
cheque either: identifiable people, trademarks and endorsement contexts need
review.  Normalization therefore emits ``REVIEW_REQUIRED`` and
``attribution_required=False`` with explanatory text.  The acquisition layer
still requires explicit approval for review-required assets.
"""
from __future__ import annotations

import json
import re
import time
import urllib.parse
from typing import Any

from vidcraft.providers.contracts import (
    AssetCandidate,
    SearchRequest,
    SearchResult,
    provider_media_error,
    provider_not_found,
    provider_policy_error,
    provider_schema_error,
    provider_unsupported,
    rate_limit_from_headers,
)
from vidcraft.providers.http import safe_fetch
from vidcraft.settings import Settings

PROVIDER = "pexels"
API_HOSTS = frozenset({"api.pexels.com"})
# Hosts Pexels itself returns for media.  Vimeo is used by Pexels for some
# externally hosted videos (the API includes player.vimeo.com links).
DOWNLOAD_HOSTS = frozenset(
    {"images.pexels.com", "videos.pexels.com", "player.vimeo.com"}
)
LICENSE_ID = "pexels-license"
LICENSE_URL = "https://www.pexels.com/license/"
ATTRIBUTION_TEXT = (
    "Pexels license: credit not required; review identifiable people/trademarks."
)
MAX_API_BYTES = 2 * 1024 * 1024
_ID_RE = re.compile(r"^[0-9]{1,20}$")


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _float(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _option(
    url: Any, *, width: Any = 0, height: Any = 0, mime: str = "", size_bytes: Any = 0
) -> dict[str, Any] | None:
    text = str(url or "").strip()
    if not text.startswith("https://"):
        return None
    return {
        "url": text,
        "width": _int(width),
        "height": _int(height),
        "mime": mime,
        "size_bytes": _int(size_bytes),
    }


def _decode_json(body: bytes, provider: str = PROVIDER) -> dict[str, Any]:
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise provider_media_error(
            f"{provider} returned invalid JSON", provider=provider
        ) from None
    if not isinstance(payload, dict):
        raise provider_media_error(
            f"{provider} returned a non-object JSON payload", provider=provider
        )
    return payload


def _rate_limited(request: SearchRequest, headers: dict[str, str]) -> SearchResult:
    info = rate_limit_from_headers(429, headers)
    retry = info.get("retry_after_sec")
    note = (
        f"Pexels rate limit reached; retry after {retry}s"
        if retry is not None
        else "Pexels rate limit reached; retry later"
    )
    return SearchResult(
        provider=PROVIDER,
        query=request.query,
        candidates=[],
        page=request.page,
        per_page=request.limit,
        total_results=0,
        rate_limit=info,
        cached=False,
        warnings=[note],
    )


def _status_error(
    status: int, headers: dict[str, str], *, action: str
) -> Exception:
    if status == 429:
        return provider_policy_error(
            f"Pexels rate limit reached during {action}",
            provider=PROVIDER,
            details=rate_limit_from_headers(status, headers),
        )
    if status in (401, 403):
        return provider_policy_error(
            "Pexels rejected the API key; verify it in Settings",
            provider=PROVIDER,
            details={"status": status},
            suggestions=[
                {"hint": "Keys are configured in the local Settings GUI, never in tool arguments."}
            ],
        )
    if status == 404:
        return provider_not_found(
            f"Pexels {action} endpoint or asset was not found",
            provider=PROVIDER,
            details={"status": status},
        )
    return provider_media_error(
        f"Pexels returned HTTP {status} during {action}",
        provider=PROVIDER,
        details={"status": status},
    )


def _api_get(url: str, key: str) -> tuple[int, dict[str, str], bytes]:
    status, headers, body, _final_url = safe_fetch(
        url,
        allowed_hosts=API_HOSTS,
        headers={
            "Authorization": str(key).strip(),
            "Accept": "application/json",
        },
        max_bytes=MAX_API_BYTES,
        timeout=20,
    )
    return status, headers, body


def _orientation(value: str) -> str:
    mapping = {
        "landscape": "landscape",
        "horizontal": "landscape",
        "portrait": "portrait",
        "vertical": "portrait",
        "square": "square",
    }
    return mapping.get(str(value or "").strip().lower(), "")


def _normalize_video(item: dict[str, Any]) -> AssetCandidate | None:
    raw_id = item.get("id")
    if raw_id is None:
        return None
    vid = str(raw_id)
    if not _ID_RE.fullmatch(vid):
        return None

    options: list[dict[str, Any]] = []
    qualities: list[str] = []
    for vf in item.get("video_files") or []:
        if not isinstance(vf, dict):
            continue
        option = _option(
            vf.get("link"),
            width=vf.get("width"),
            height=vf.get("height"),
            mime=str(vf.get("file_type") or "video/mp4"),
            size_bytes=vf.get("size"),
        )
        if option is not None:
            options.append(option)
        quality = str(vf.get("quality") or "")
        if quality:
            qualities.append(quality)

    preview = str(item.get("image") or "")
    if not preview:
        pictures = item.get("video_pictures") or []
        if isinstance(pictures, list) and pictures and isinstance(pictures[0], dict):
            preview = str(pictures[0].get("picture") or "")

    user = item.get("user") or {}
    creator = str(user.get("name") or "") if isinstance(user, dict) else ""
    width = _int(item.get("width"))
    height = _int(item.get("height"))
    return AssetCandidate(
        provider=PROVIDER,
        provider_asset_id=vid,
        title=str(item.get("alt") or f"Pexels video {vid}"),
        media_type="video",
        creator=creator,
        page_url=str(item.get("url") or ""),
        preview_url=preview,
        thumbnail_url=preview,
        width=width,
        height=height,
        duration_sec=_float(item.get("duration")),
        license_id=LICENSE_ID,
        license_url=LICENSE_URL,
        license_status="REVIEW_REQUIRED",
        attribution_required=False,
        attribution_text=ATTRIBUTION_TEXT,
        source_metadata={
            "provider": PROVIDER,
            "kind": "video",
            "video_file_qualities": sorted(set(qualities)),
            "download_option_count": len(options),
        },
        acquisition_eligible=bool(options),
        ranking_signals={},
        cached_at=time.time(),
        download_options=options,
    )


def _normalize_photo(item: dict[str, Any]) -> AssetCandidate | None:
    raw_id = item.get("id")
    if raw_id is None:
        return None
    pid = str(raw_id)
    if not _ID_RE.fullmatch(pid):
        return None

    src = item.get("src") or {}
    if not isinstance(src, dict):
        src = {}
    width = _int(item.get("width"))
    height = _int(item.get("height"))
    options: list[dict[str, Any]] = []
    for name in (
        "original",
        "large2x",
        "large",
        "medium",
        "small",
        "portrait",
        "landscape",
        "tiny",
    ):
        option = _option(
            src.get(name),
            width=width if name == "original" else 0,
            height=height if name == "original" else 0,
            mime="image/jpeg",
        )
        if option is not None:
            options.append(option)

    preview = str(src.get("large") or src.get("medium") or src.get("original") or "")
    thumb = str(src.get("medium") or src.get("small") or preview)
    creator = str(item.get("photographer") or "")
    return AssetCandidate(
        provider=PROVIDER,
        provider_asset_id=pid,
        title=str(item.get("alt") or f"Pexels photo {pid}"),
        media_type="image",
        creator=creator,
        page_url=str(item.get("url") or ""),
        preview_url=preview,
        thumbnail_url=thumb,
        width=width,
        height=height,
        duration_sec=0,
        license_id=LICENSE_ID,
        license_url=LICENSE_URL,
        license_status="REVIEW_REQUIRED",
        attribution_required=False,
        attribution_text=ATTRIBUTION_TEXT,
        source_metadata={
            "provider": PROVIDER,
            "kind": "photo",
            "avg_color": str(item.get("avg_color") or ""),
            "src_variants": sorted(str(k) for k in src),
            "download_option_count": len(options),
        },
        acquisition_eligible=bool(options),
        ranking_signals={},
        cached_at=time.time(),
        download_options=options,
    )


def search(settings: Settings, request: SearchRequest, key: str) -> SearchResult:
    """Search Pexels images or videos.  Never echoes the API key."""
    _ = settings
    if not (key or "").strip():
        raise provider_policy_error(
            "Pexels API key is not configured",
            provider=PROVIDER,
            suggestions=[{"hint": "Configure the key in the local Settings GUI."}],
        )
    media = str(request.media_type or "").strip().lower()
    if media == "audio":
        raise provider_unsupported(
            "Pexels does not provide audio assets", provider=PROVIDER
        )
    if media not in ("image", "video"):
        raise provider_schema_error(
            f"Unsupported media_type {request.media_type!r}", provider=PROVIDER
        )

    endpoint = (
        "https://api.pexels.com/videos/search"
        if media == "video"
        else "https://api.pexels.com/v1/search"
    )
    params: dict[str, Any] = {
        "query": request.query,
        "per_page": int(request.limit),
        "page": int(request.page),
    }
    orientation = _orientation(request.orientation)
    if orientation:
        params["orientation"] = orientation
    url = f"{endpoint}?{urllib.parse.urlencode(params)}"

    status, headers, body = _api_get(url, key)
    if status == 429:
        return _rate_limited(request, headers)
    if status != 200:
        raise _status_error(status, headers, action="search")
    payload = _decode_json(body)

    raw_items = payload.get("videos" if media == "video" else "photos") or []
    candidates: list[AssetCandidate] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        candidate = (
            _normalize_video(item) if media == "video" else _normalize_photo(item)
        )
        if candidate is not None:
            candidates.append(candidate)

    return SearchResult(
        provider=PROVIDER,
        query=request.query,
        candidates=candidates,
        page=_int(payload.get("page")) or request.page,
        per_page=_int(payload.get("per_page")) or request.limit,
        total_results=_int(payload.get("total_results")),
        rate_limit={},
        cached=False,
        warnings=[],
    )


def resolve(settings: Settings, provider_asset_id: str, key: str) -> AssetCandidate:
    """Resolve one Pexels video (preferred) or photo by id."""
    _ = settings
    if not (key or "").strip():
        raise provider_policy_error(
            "Pexels API key is not configured",
            provider=PROVIDER,
            suggestions=[{"hint": "Configure the key in the local Settings GUI."}],
        )
    aid = str(provider_asset_id or "").strip()
    if not _ID_RE.fullmatch(aid):
        raise provider_schema_error(
            "Pexels asset id must be numeric",
            provider=PROVIDER,
            location={"provider_asset_id": provider_asset_id},
        )

    video_url = f"https://api.pexels.com/videos/videos/{aid}"
    status, headers, body = _api_get(video_url, key)
    if status == 200:
        payload = _decode_json(body)
        if str(payload.get("id", "")) != aid:
            raise provider_media_error(
                "Pexels returned a mismatched video id", provider=PROVIDER
            )
        candidate = _normalize_video(payload)
        if candidate is None:
            raise provider_media_error(
                "Pexels video payload is missing required fields", provider=PROVIDER
            )
        return candidate
    if status != 404:
        raise _status_error(status, headers, action="resolve")

    photo_url = f"https://api.pexels.com/v1/photos/{aid}"
    status, headers, body = _api_get(photo_url, key)
    if status == 200:
        payload = _decode_json(body)
        if str(payload.get("id", "")) != aid:
            raise provider_media_error(
                "Pexels returned a mismatched photo id", provider=PROVIDER
            )
        candidate = _normalize_photo(payload)
        if candidate is None:
            raise provider_media_error(
                "Pexels photo payload is missing required fields", provider=PROVIDER
            )
        return candidate
    raise _status_error(status, headers, action="resolve")


__all__ = [
    "API_HOSTS",
    "DOWNLOAD_HOSTS",
    "LICENSE_ID",
    "LICENSE_URL",
    "PROVIDER",
    "resolve",
    "search",
]

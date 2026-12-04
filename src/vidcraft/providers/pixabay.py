"""Pixabay provider adapter (mocked contract in CI; live API not claimed).

Endpoints:
  * images: ``https://pixabay.com/api/``
  * videos: ``https://pixabay.com/api/videos/``

Pixabay's API key travels in the query string.  This module never puts that
URL into an error, warning, cache value or candidate.  Download URLs returned
by Pixabay live on ``cdn.pixabay.com``.

Pixabay has no documented single-item lookup endpoint, so ``resolve`` reads a
bounded, atomic on-disk item cache written by a prior ``search``.  It never
invents an endpoint.
"""
from __future__ import annotations

import json
import re
import time
import urllib.parse
from pathlib import Path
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
from vidcraft.storage.store import write_json

PROVIDER = "pixabay"
API_HOSTS = frozenset({"pixabay.com"})
DOWNLOAD_HOSTS = frozenset({"pixabay.com", "cdn.pixabay.com"})
LICENSE_ID = "pixabay-content-license"
LICENSE_URL = "https://pixabay.com/service/license-summary/"
ATTRIBUTION_TEXT = (
    "Pixabay Content License: review the full terms; credit is not required "
    "but appreciated; identifiable people/trademarks and sensitive uses need review."
)
MAX_API_BYTES = 2 * 1024 * 1024
MAX_ITEMS = 2048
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


def _tags(value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        raw = [str(v) for v in value]
    else:
        raw = str(value or "").split(",")
    return [t.strip() for t in raw if t.strip()]


def _title(prefix: str, aid: str, tags: list[str]) -> str:
    return ", ".join(tags) if tags else f"Pixabay {prefix} {aid}"


def _decode_json(body: bytes) -> dict[str, Any]:
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise provider_media_error(
            "Pixabay returned invalid JSON", provider=PROVIDER
        ) from None
    if not isinstance(payload, dict):
        raise provider_media_error(
            "Pixabay returned a non-object JSON payload", provider=PROVIDER
        )
    return payload


def _rate_limited(request: SearchRequest, headers: dict[str, str]) -> SearchResult:
    info = rate_limit_from_headers(429, headers)
    retry = info.get("retry_after_sec")
    note = (
        f"Pixabay rate limit reached; retry after {retry}s"
        if retry is not None
        else "Pixabay rate limit reached; retry later"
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
            f"Pixabay rate limit reached during {action}",
            provider=PROVIDER,
            details=rate_limit_from_headers(status, headers),
        )
    if status in (400, 401, 403):
        return provider_policy_error(
            "Pixabay rejected the request; verify the API key and query in Settings",
            provider=PROVIDER,
            details={"status": status},
            suggestions=[
                {"hint": "Keys are configured in the local Settings GUI, never in tool arguments."}
            ],
        )
    if status == 404:
        return provider_not_found(
            f"Pixabay {action} endpoint or asset was not found",
            provider=PROVIDER,
            details={"status": status},
        )
    return provider_media_error(
        f"Pixabay returned HTTP {status} during {action}",
        provider=PROVIDER,
        details={"status": status},
    )


def _api_get(url: str) -> tuple[int, dict[str, str], bytes]:
    # The URL contains the key in its query.  safe_fetch never echoes query
    # strings in errors, and callers never store the URL.
    status, headers, body, _final_url = safe_fetch(
        url,
        allowed_hosts=API_HOSTS,
        headers={"Accept": "application/json"},
        max_bytes=MAX_API_BYTES,
        timeout=20,
    )
    return status, headers, body


def _normalize_image(hit: dict[str, Any]) -> AssetCandidate | None:
    raw_id = hit.get("id")
    if raw_id is None:
        return None
    aid = str(raw_id)
    if not _ID_RE.fullmatch(aid):
        return None

    tags = _tags(hit.get("tags"))
    width = _int(hit.get("imageWidth"))
    height = _int(hit.get("imageHeight"))
    options: list[dict[str, Any]] = []
    # Provider order is quality order.  Pixabay documents largeImageURL as
    # capped at 1280px wide; derive that documented cap instead of guessing
    # a height.  If imageWidth is absent, leave 0 (unknown) rather than invent.
    large_width = min(width, 1280) if width > 0 else 0
    for url, w, h in (
        (hit.get("largeImageURL"), large_width, 0),
        (
            hit.get("webformatURL"),
            hit.get("webformatWidth"),
            hit.get("webformatHeight"),
        ),
        (hit.get("previewURL"), hit.get("previewWidth"), hit.get("previewHeight")),
    ):
        option = _option(url, width=w, height=h, mime="image/jpeg")
        if option is not None:
            options.append(option)

    preview = str(hit.get("webformatURL") or hit.get("previewURL") or "")
    thumb = str(hit.get("previewURL") or preview)
    return AssetCandidate(
        provider=PROVIDER,
        provider_asset_id=aid,
        title=_title("photo", aid, tags),
        media_type="image",
        creator=str(hit.get("user") or ""),
        page_url=str(hit.get("pageURL") or ""),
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
            "type": str(hit.get("type") or ""),
            "tags": tags,
            "likes": _int(hit.get("likes")),
            "downloads": _int(hit.get("downloads")),
            "views": _int(hit.get("views")),
            "collections": _int(hit.get("collections")),
            "comments": _int(hit.get("comments")),
            "download_option_count": len(options),
        },
        acquisition_eligible=bool(options),
        ranking_signals={},
        cached_at=time.time(),
        download_options=options,
    )


def _normalize_video(hit: dict[str, Any]) -> AssetCandidate | None:
    raw_id = hit.get("id")
    if raw_id is None:
        return None
    aid = str(raw_id)
    if not _ID_RE.fullmatch(aid):
        return None

    videos = hit.get("videos") or {}
    if not isinstance(videos, dict):
        videos = {}
    options: list[dict[str, Any]] = []
    preview = ""
    thumb = ""
    best_w = 0
    best_h = 0
    for name in ("large", "medium", "small", "tiny"):
        variant = videos.get(name)
        if not isinstance(variant, dict):
            continue
        option = _option(
            variant.get("url"),
            width=variant.get("width"),
            height=variant.get("height"),
            mime="video/mp4",
            size_bytes=variant.get("size"),
        )
        if option is not None:
            options.append(option)
        thumbnail = str(variant.get("thumbnail") or "")
        if not preview and thumbnail:
            preview = thumbnail
        if name == "tiny" and thumbnail:
            thumb = thumbnail
        if option is not None:
            best_w = max(best_w, int(option["width"]))
            best_h = max(best_h, int(option["height"]))
    if not thumb:
        thumb = preview

    tags = _tags(hit.get("tags"))
    return AssetCandidate(
        provider=PROVIDER,
        provider_asset_id=aid,
        title=_title("video", aid, tags),
        media_type="video",
        creator=str(hit.get("user") or ""),
        page_url=str(hit.get("pageURL") or ""),
        preview_url=preview,
        thumbnail_url=thumb,
        width=best_w,
        height=best_h,
        duration_sec=_float(hit.get("duration")),
        license_id=LICENSE_ID,
        license_url=LICENSE_URL,
        license_status="REVIEW_REQUIRED",
        attribution_required=False,
        attribution_text=ATTRIBUTION_TEXT,
        source_metadata={
            "provider": PROVIDER,
            "kind": "video",
            "type": str(hit.get("type") or ""),
            "tags": tags,
            "likes": _int(hit.get("likes")),
            "downloads": _int(hit.get("downloads")),
            "views": _int(hit.get("views")),
            "collections": _int(hit.get("collections")),
            "comments": _int(hit.get("comments")),
            "download_option_count": len(options),
        },
        acquisition_eligible=bool(options),
        ranking_signals={},
        cached_at=time.time(),
        download_options=options,
    )


def _item_dir(settings: Settings) -> Path:
    return settings.shared_cache_dir / "providers" / "pixabay_items"


def _item_path(settings: Settings, aid: str) -> Path:
    if not _ID_RE.fullmatch(str(aid)):
        raise provider_schema_error(
            "Pixabay asset id must be numeric",
            provider=PROVIDER,
            location={"provider_asset_id": aid},
        )
    return _item_dir(settings) / f"{aid}.json"


def _prune_items(settings: Settings) -> None:
    root = _item_dir(settings)
    if not root.exists():
        return
    entries = sorted(
        (p for p in root.glob("*.json") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
    )
    while len(entries) > MAX_ITEMS:
        oldest = entries.pop(0)
        try:
            oldest.unlink(missing_ok=True)
        except OSError:
            break


def _write_item(settings: Settings, candidate: AssetCandidate) -> None:
    write_json(_item_path(settings, candidate.provider_asset_id), candidate.model_dump())
    _prune_items(settings)


def _read_item(settings: Settings, aid: str) -> AssetCandidate | None:
    path = _item_path(settings, aid)
    if not path.exists():
        return None
    try:
        stat = path.stat()
        if stat.st_size > 4 * 1024 * 1024:
            return None
        # Match the service item TTL: signed download URLs and license
        # metadata go stale; a stale item must be re-searched, not reused.
        if time.time() - stat.st_mtime > 3600:
            path.unlink(missing_ok=True)
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — corrupt cache = miss, never a crash
        return None
    if not isinstance(payload, dict):
        return None
    try:
        candidate = AssetCandidate.model_validate(payload)
    except Exception:  # noqa: BLE001
        return None
    if candidate.provider != PROVIDER or candidate.provider_asset_id != str(aid):
        return None
    return candidate


def search(settings: Settings, request: SearchRequest, key: str) -> SearchResult:
    """Search Pixabay images or videos; write a bounded item cache for resolve."""
    if not (key or "").strip():
        raise provider_policy_error(
            "Pixabay API key is not configured",
            provider=PROVIDER,
            suggestions=[{"hint": "Configure the key in the local Settings GUI."}],
        )
    media = str(request.media_type or "").strip().lower()
    if media == "audio":
        raise provider_unsupported(
            "Pixabay audio search is not implemented in this provider contract",
            provider=PROVIDER,
        )
    if media not in ("image", "video"):
        raise provider_schema_error(
            f"Unsupported media_type {request.media_type!r}", provider=PROVIDER
        )

    endpoint = (
        "https://pixabay.com/api/videos/"
        if media == "video"
        else "https://pixabay.com/api/"
    )
    params: dict[str, Any] = {
        "key": str(key).strip(),
        "q": request.query,
        "per_page": int(request.limit),
        "page": int(request.page),
        "safesearch": "true",
    }
    if media == "image":
        orientation = str(request.orientation or "").strip().lower()
        mapped = {
            "landscape": "horizontal",
            "horizontal": "horizontal",
            "portrait": "vertical",
            "vertical": "vertical",
        }.get(orientation, "")
        if mapped:
            params["orientation"] = mapped
        if request.min_width > 0:
            params["min_width"] = int(request.min_width)
        if request.min_height > 0:
            params["min_height"] = int(request.min_height)
    url = f"{endpoint}?{urllib.parse.urlencode(params)}"

    status, headers, body = _api_get(url)
    if status == 429:
        return _rate_limited(request, headers)
    if status != 200:
        raise _status_error(status, headers, action="search")
    payload = _decode_json(body)

    raw_items = payload.get("hits") or []
    candidates: list[AssetCandidate] = []
    for hit in raw_items:
        if not isinstance(hit, dict):
            continue
        candidate = (
            _normalize_video(hit) if media == "video" else _normalize_image(hit)
        )
        if candidate is None:
            continue
        candidates.append(candidate)
        try:
            _write_item(settings, candidate)
        except (OSError, TypeError, ValueError):
            # Search remains useful even on a read-only/full cache disk.
            pass

    total = payload.get("totalHits")
    if total is None:
        total = payload.get("total")
    return SearchResult(
        provider=PROVIDER,
        query=request.query,
        candidates=candidates,
        page=request.page,
        per_page=request.limit,
        total_results=_int(total),
        rate_limit={},
        cached=False,
        warnings=[],
    )


def resolve(settings: Settings, provider_asset_id: str, key: str) -> AssetCandidate:
    """Resolve from the bounded item cache written by ``search``.

    Pixabay exposes no single-item lookup endpoint; we do not fabricate one.
    """
    _ = key
    aid = str(provider_asset_id or "").strip()
    if not _ID_RE.fullmatch(aid):
        raise provider_schema_error(
            "Pixabay asset id must be numeric",
            provider=PROVIDER,
            location={"provider_asset_id": provider_asset_id},
        )
    candidate = _read_item(settings, aid)
    if candidate is None:
        raise provider_not_found(
            f"Pixabay asset {aid} is not in the local search cache",
            provider=PROVIDER,
            location={"provider_asset_id": aid},
            suggestions=[
                {"hint": "Run a Pixabay search first; the API has no single-item lookup endpoint."}
            ],
        )
    return candidate


__all__ = [
    "API_HOSTS",
    "DOWNLOAD_HOSTS",
    "LICENSE_ID",
    "LICENSE_URL",
    "PROVIDER",
    "resolve",
    "search",
]

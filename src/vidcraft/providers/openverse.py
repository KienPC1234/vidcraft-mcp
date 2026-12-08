"""Openverse provider (keyless search for openly licensed images/audio).

API: ``https://api.openverse.org/v1/images/`` and ``/v1/audio/`` (anonymous
requests are rate-limited, no key).  Openverse aggregates many upstream
sources, so a result's media URL can live on many hosts.  Acquisition is
therefore **discovery + bounded source-host download**: only URLs on the
explicit allow-list (Wikimedia upload / Flickr static) become acquisition
options; everything else is searchable metadata but not auto-downloaded.

Resolve uses the local item cache written by search (the public API shape is
search-oriented); it does not invent an undocumented detail endpoint.
"""
from __future__ import annotations

import html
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
from vidcraft.providers.http import safe_fetch, validate_download_url
from vidcraft.settings import Settings

PROVIDER = "openverse"
API_HOSTS = frozenset({"api.openverse.org"})
#: Explicit upstream hosts we are willing to download from.  Leading dots are
#: suffix matches (Flickr serves farm*.staticflickr.com).
DOWNLOAD_HOSTS = frozenset({"upload.wikimedia.org", ".staticflickr.com"})
MAX_API_BYTES = 4 * 1024 * 1024
_ITEM_TTL_SEC = 3600
_TAG_RE = re.compile(r"<[^>]+>")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{7,127}$")
_MIME = {
    "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
    "webp": "image/webp", "gif": "image/gif", "svg": "image/svg+xml",
    "mp3": "audio/mpeg", "ogg": "audio/ogg", "wav": "audio/wav",
    "flac": "audio/flac", "opus": "audio/opus", "m4a": "audio/mp4",
}


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _text(value: Any, limit: int = 400) -> str:
    raw = html.unescape(str(value or ""))
    return _TAG_RE.sub(" ", raw).strip()[:limit]


def _license(data: dict[str, Any]) -> tuple[str, str, bool, str]:
    license_name = str(data.get("license") or "").strip().lower()
    version = str(data.get("license_version") or "").strip()
    license_url = str(data.get("license_url") or "").strip()
    license_id = f"{license_name.upper()} {version}".strip()
    if license_name in ("cc0", "pdm", "publicdomain", "public-domain"):
        return "ALLOWED", license_id or "CC0/PDM", False, license_url
    if license_name in ("by", "cc-by", "attribution"):
        return "ALLOWED", license_id or "CC-BY", True, license_url
    if license_name in ("by-sa", "cc-by-sa", "share-alike"):
        return "REVIEW_REQUIRED", license_id or "CC-BY-SA", True, license_url
    if license_name.startswith("by-nc") or license_name.startswith("by-nd") \
            or "nc" in license_name.split("-") or "nd" in license_name.split("-"):
        return "DENIED", license_id or license_name, True, license_url
    if not license_name:
        return "UNKNOWN", "unknown", True, license_url
    return "REVIEW_REQUIRED", license_id or license_name, True, license_url


def _mime(data: dict[str, Any]) -> str:
    filetype = str(data.get("filetype") or "").lower()
    if filetype in _MIME:
        return _MIME[filetype]
    url = str(data.get("url") or "").lower().split("?", 1)[0]
    ext = url.rsplit(".", 1)[-1] if "." in url else ""
    return _MIME.get(ext, "")


def _option(data: dict[str, Any]) -> dict[str, Any] | None:
    url = str(data.get("url") or "").strip()
    if not url.startswith("https://"):
        return None
    mime = _mime(data)
    if mime == "image/svg+xml":
        return None
    try:
        validate_download_url(url, DOWNLOAD_HOSTS, resolve=False)
    except Exception:  # noqa: BLE001 — discovery-only result, not acquisition
        return None
    return {
        "url": url,
        "width": _int(data.get("width")),
        "height": _int(data.get("height")),
        "mime": mime,
        "size_bytes": _int(data.get("filesize")),
    }


def _candidate(data: dict[str, Any], media_type: str) -> AssetCandidate | None:
    if not isinstance(data, dict):
        return None
    aid = str(data.get("id") or "").strip()
    if not _ID_RE.fullmatch(aid):
        return None
    status, license_id, attribution, license_url = _license(data)
    creator = _text(data.get("creator"), 200)
    title = _text(data.get("title"), 200) or f"Openverse {aid}"
    preview = str(data.get("thumbnail") or data.get("url") or "")
    option = _option(data)
    options = [option] if option is not None else []
    duration_ms = _int(data.get("duration"))
    attribution_text = _text(data.get("attribution"), 600) or (
        f"Openverse: {title}"
        + (f" by {creator}" if creator else "")
        + f"; license {license_id}"
        + (f" ({license_url})" if license_url else "")
    )
    return AssetCandidate(
        provider=PROVIDER,
        provider_asset_id=aid,
        title=title,
        media_type=media_type,  # type: ignore[arg-type]
        creator=creator,
        page_url=str(data.get("foreign_landing_url") or ""),
        preview_url=preview,
        thumbnail_url=str(data.get("thumbnail") or preview),
        width=_int(data.get("width")),
        height=_int(data.get("height")),
        duration_sec=(duration_ms / 1000.0) if duration_ms > 0 else 0.0,
        license_id=license_id,
        license_url=license_url or "https://openverse.org/",
        license_status=status,  # type: ignore[arg-type]
        attribution_required=attribution,
        attribution_text=attribution_text,
        source_metadata={
            "provider": PROVIDER,
            "kind": media_type,
            "source": str(data.get("source") or ""),
            "source_name": str(data.get("source_name") or ""),
            "foreign_landing_url": str(data.get("foreign_landing_url") or ""),
            "filetype": str(data.get("filetype") or ""),
            "filesize": _int(data.get("filesize")),
            "license": str(data.get("license") or ""),
            "license_version": str(data.get("license_version") or ""),
            "acquisition_note": (
                "download host allow-listed" if options
                else "discovery only: source host is outside the download allow-list"
            ),
        },
        acquisition_eligible=bool(options),
        ranking_signals={},
        cached_at=time.time(),
        download_options=options,
    )


def _api(url: str) -> tuple[dict[str, Any], dict[str, str]]:
    status, headers, body, _ = safe_fetch(
        url, allowed_hosts=API_HOSTS,
        headers={"Accept": "application/json"},
        max_bytes=MAX_API_BYTES, timeout=25)
    if status == 429:
        raise provider_policy_error(
            "Openverse rate limit reached", provider=PROVIDER,
            details=rate_limit_from_headers(status, headers))
    if status != 200:
        raise provider_media_error(
            f"Openverse returned HTTP {status}", provider=PROVIDER,
            details={"status": status})
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise provider_media_error(
            "Openverse returned invalid JSON", provider=PROVIDER) from None
    if not isinstance(payload, dict):
        raise provider_media_error(
            "Openverse returned a non-object payload", provider=PROVIDER)
    return payload, headers


def _item_path(settings: Settings, aid: str):
    return settings.shared_cache_dir / "providers" / "items" / PROVIDER / f"{aid}.json"


def search(settings: Settings, request: SearchRequest, key: str) -> SearchResult:
    _ = key
    media = str(request.media_type or "image").strip().lower()
    if media == "video":
        raise provider_unsupported(
            "Openverse does not provide a video endpoint; use Wikimedia "
            "Commons or Internet Archive for video", provider=PROVIDER)
    if media not in ("image", "audio"):
        raise provider_schema_error(
            f"Unsupported media_type {request.media_type!r}", provider=PROVIDER)
    limit = max(1, min(int(request.limit), 50))
    page = max(1, int(request.page))
    collection = "images" if media == "image" else "audio"
    endpoint = f"https://api.openverse.org/v1/{collection}/"
    params = {"q": request.query, "page": str(page), "page_size": str(limit)}
    url = f"{endpoint}?{urllib.parse.urlencode(params)}"
    payload, headers = _api(url)
    results = payload.get("results") or []
    candidates: list[AssetCandidate] = []
    for data in results:
        candidate = _candidate(data, media)
        if candidate is not None:
            candidates.append(candidate)
    return SearchResult(
        provider=PROVIDER, query=request.query, candidates=candidates,
        page=_int(payload.get("page")) or page,
        per_page=_int(payload.get("page_size")) or limit,
        total_results=_int(payload.get("result_count")),
        rate_limit=rate_limit_from_headers(200, headers),
        cached=False,
        warnings=[] if candidates else [
            "Openverse returned no results for this media type."])


def resolve(settings: Settings, provider_asset_id: str, key: str) -> AssetCandidate:
    _ = key
    aid = str(provider_asset_id or "").strip()
    if not _ID_RE.fullmatch(aid):
        raise provider_schema_error(
            "Openverse asset id is invalid", provider=PROVIDER,
            location={"provider_asset_id": provider_asset_id})
    path = _item_path(settings, aid)
    if not path.exists():
        raise provider_not_found(
            "Openverse item is not in the local search cache; search first",
            provider=PROVIDER, location={"provider_asset_id": aid},
            suggestions=[{"action": "asset_provider",
                          "params": {"action": "search",
                                     "provider": "openverse"}}])
    try:
        stat = path.stat()
        if stat.st_size > 4 * 1024 * 1024:
            raise ValueError("oversize item cache")
        if time.time() - stat.st_mtime > _ITEM_TTL_SEC:
            path.unlink(missing_ok=True)
            raise FileNotFoundError("stale item cache")
        payload = json.loads(path.read_text(encoding="utf-8"))
        candidate = AssetCandidate.model_validate(payload)
    except Exception:  # noqa: BLE001
        raise provider_not_found(
            "Openverse item cache is missing or stale; search again",
            provider=PROVIDER, location={"provider_asset_id": aid}) from None
    if candidate.provider != PROVIDER or candidate.provider_asset_id != aid:
        raise provider_not_found(
            "Openverse item cache does not match the requested id",
            provider=PROVIDER, location={"provider_asset_id": aid})
    return candidate


__all__ = ["API_HOSTS", "DOWNLOAD_HOSTS", "PROVIDER", "resolve", "search"]

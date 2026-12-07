"""Wikimedia Commons provider (keyless, license metadata per file).

API: ``https://commons.wikimedia.org/w/api.php`` (MediaWiki, no key).
Only File-namespace results are used.  The file page + ``extmetadata`` carry
the license short name, license URL, artist, attribution requirement and
usage terms; we never treat a missing license as ALLOWED.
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
    rate_limit_from_headers,
    restricted_cc_license,
)
from vidcraft.providers.http import safe_fetch
from vidcraft.settings import Settings

PROVIDER = "wikimedia"
API_HOSTS = frozenset({"commons.wikimedia.org"})
DOWNLOAD_HOSTS = frozenset({"upload.wikimedia.org", "commons.wikimedia.org"})
LICENSE_URL = "https://commons.wikimedia.org/wiki/Commons:Licensing"
MAX_API_BYTES = 4 * 1024 * 1024
_API = "https://commons.wikimedia.org/w/api.php"
_TAG_RE = re.compile(r"<[^>]+>")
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


def _text(value: Any, limit: int = 500) -> str:
    raw = html.unescape(str(value or ""))
    return _TAG_RE.sub(" ", raw).strip()[:limit]


def _ext_value(ext: dict[str, Any], key: str) -> str:
    item = ext.get(key)
    if isinstance(item, dict):
        return _text(item.get("value"))
    return _text(item)


def _license(ext: dict[str, Any]) -> tuple[str, str, bool, str]:
    """Return (status, license_id, attribution_required, attribution_text)."""
    short = _ext_value(ext, "LicenseShortName")
    url = _ext_value(ext, "LicenseUrl")
    usage = _ext_value(ext, "UsageTerms")
    blob = f"{short} {usage} {url}".lower()
    attribution_flag = _ext_value(ext, "AttributionRequired").lower()
    if restricted_cc_license(blob):
        return "DENIED", short or usage or "CC restricted", True, ""
    if "cc0" in blob or "public domain" in blob or "pd-" in blob or "pd " in blob:
        return "ALLOWED", short or "PD/CC0", False, ""
    if "fair use" in blob or "non-free" in blob or "nonfree" in blob:
        return "DENIED", short or "non-free", True, ""
    if "cc by-sa" in blob or "cc-by-sa" in blob or "share-alike" in blob:
        status = "REVIEW_REQUIRED"
    elif "cc by" in blob or "cc-by" in blob:
        status = "ALLOWED"
    elif "gfdl" in blob or "gnu free" in blob:
        status = "REVIEW_REQUIRED"
    else:
        status = "UNKNOWN"
    attribution = True
    if attribution_flag in ("true", "yes", "1"):
        attribution = True
    elif attribution_flag in ("false", "no", "0"):
        attribution = False
    return status, short or usage or "Wikimedia", attribution, ""


def _media_type(info: dict[str, Any]) -> str:
    mediatype = str(info.get("mediatype") or "").upper()
    mime = str(info.get("mime") or "").lower()
    if mediatype in ("BITMAP", "DRAWING") or mime.startswith("image/"):
        return "image"
    if mediatype == "AUDIO" or mime.startswith("audio/"):
        return "audio"
    if mediatype == "VIDEO" or mime.startswith("video/"):
        return "video"
    return ""


def _option(url: Any, *, width: Any = 0, height: Any = 0, mime: str = "",
            size_bytes: Any = 0) -> dict[str, Any] | None:
    text = str(url or "").strip()
    if not text.startswith("https://"):
        return None
    # The engine's image pipeline is raster (Pillow/FFmpeg); an SVG is a valid
    # Commons file but not a usable video-project image.  Keep it searchable,
    # never auto-download it as an image.
    if mime.lower() == "image/svg+xml":
        return None
    return {"url": text, "width": _int(width), "height": _int(height),
            "mime": mime, "size_bytes": _int(size_bytes)}


def _candidate(page: dict[str, Any]) -> AssetCandidate | None:
    pageid = page.get("pageid")
    if pageid is None:
        return None
    aid = str(pageid)
    if not _ID_RE.fullmatch(aid):
        return None
    infos = page.get("imageinfo") or []
    if not isinstance(infos, list) or not infos or not isinstance(infos[0], dict):
        return None
    info = infos[0]
    media = _media_type(info)
    if not media:
        return None
    ext = info.get("extmetadata") or {}
    if not isinstance(ext, dict):
        ext = {}
    status, license_id, attribution, _ = _license(ext)
    title = str(page.get("title") or f"File:{aid}")
    url = str(info.get("url") or "")
    description_url = str(info.get("descriptionurl") or
                          f"https://commons.wikimedia.org/wiki/{urllib.parse.quote(title)}")
    thumb = str(info.get("thumburl") or url)
    artist = _ext_value(ext, "Artist")
    license_url = _ext_value(ext, "LicenseUrl") or LICENSE_URL
    description = _ext_value(ext, "ImageDescription")
    options: list[dict[str, Any]] = []
    option = _option(url, width=info.get("width"), height=info.get("height"),
                     mime=str(info.get("mime") or ""), size_bytes=info.get("size"))
    if option is not None:
        options.append(option)
    attribution_text = (
        f"Wikimedia Commons: {title}"
        + (f" by {artist}" if artist else "")
        + f"; license {license_id}"
        + (f" ({license_url})" if license_url else "")
    )
    return AssetCandidate(
        provider=PROVIDER,
        provider_asset_id=aid,
        title=title.removeprefix("File:"),
        media_type=media,  # type: ignore[arg-type]
        creator=artist,
        page_url=description_url,
        preview_url=thumb,
        thumbnail_url=thumb,
        width=_int(info.get("width")),
        height=_int(info.get("height")),
        duration_sec=_float(info.get("duration")),
        license_id=license_id,
        license_url=license_url,
        license_status=status,  # type: ignore[arg-type]
        attribution_required=attribution,
        attribution_text=attribution_text,
        source_metadata={
            "provider": PROVIDER,
            "kind": "commons_file",
            "pageid": aid,
            "mediatype": str(info.get("mediatype") or ""),
            "mime": str(info.get("mime") or ""),
            "description": description,
            "sha1": str(info.get("sha1") or ""),
            "usage_terms": _ext_value(ext, "UsageTerms"),
        },
        acquisition_eligible=bool(options),
        ranking_signals={},
        cached_at=time.time(),
        download_options=options,
    )


def _api(params: dict[str, Any]) -> dict[str, Any]:
    url = f"{_API}?{urllib.parse.urlencode(params)}"
    status, headers, body, _ = safe_fetch(
        url, allowed_hosts=API_HOSTS,
        headers={"Accept": "application/json"},
        max_bytes=MAX_API_BYTES, timeout=20)
    if status == 429:
        raise provider_policy_error(
            "Wikimedia Commons rate limit reached", provider=PROVIDER,
            details=rate_limit_from_headers(status, headers))
    if status != 200:
        raise provider_media_error(
            f"Wikimedia Commons returned HTTP {status}", provider=PROVIDER,
            details={"status": status})
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise provider_media_error(
            "Wikimedia Commons returned invalid JSON", provider=PROVIDER) from None
    if not isinstance(payload, dict):
        raise provider_media_error(
            "Wikimedia Commons returned a non-object payload", provider=PROVIDER)
    return payload


def search(settings: Settings, request: SearchRequest, key: str) -> SearchResult:
    _ = (settings, key)
    media = str(request.media_type or "video").strip().lower()
    if media not in ("image", "video", "audio"):
        raise provider_schema_error(
            f"Unsupported media_type {request.media_type!r}", provider=PROVIDER)
    limit = max(1, min(int(request.limit), 50))
    page = max(1, int(request.page))
    params = {
        "action": "query", "format": "json", "formatversion": "2",
        "generator": "search", "gsrsearch": request.query,
        "gsrnamespace": "6", "gsrlimit": str(limit),
        "gsroffset": str((page - 1) * limit),
        "prop": "imageinfo",
        "iiprop": "url|size|mime|mediatype|sha1|extmetadata",
        "iiurlwidth": "640",
    }
    payload = _api(params)
    pages = ((payload.get("query") or {}).get("pages") or [])
    candidates: list[AssetCandidate] = []
    for page_data in pages:
        if not isinstance(page_data, dict):
            continue
        candidate = _candidate(page_data)
        if candidate is not None and candidate.media_type == media:
            candidates.append(candidate)
    return SearchResult(
        provider=PROVIDER, query=request.query, candidates=candidates,
        page=page, per_page=limit, total_results=len(candidates),
        rate_limit={}, cached=False,
        warnings=[] if candidates else [
            "Wikimedia Commons returned no files of the requested media type."])


def resolve(settings: Settings, provider_asset_id: str, key: str) -> AssetCandidate:
    _ = (settings, key)
    aid = str(provider_asset_id or "").strip()
    if not _ID_RE.fullmatch(aid):
        raise provider_schema_error(
            "Wikimedia Commons asset id must be a numeric page id",
            provider=PROVIDER, location={"provider_asset_id": provider_asset_id})
    payload = _api({
        "action": "query", "format": "json", "formatversion": "2",
        "pageids": aid, "prop": "imageinfo",
        "iiprop": "url|size|mime|mediatype|sha1|extmetadata",
        "iiurlwidth": "640",
    })
    pages = ((payload.get("query") or {}).get("pages") or [])
    for page_data in pages:
        if isinstance(page_data, dict):
            candidate = _candidate(page_data)
            if candidate is not None and candidate.provider_asset_id == aid:
                return candidate
    raise provider_not_found(
        "Wikimedia Commons file was not found", provider=PROVIDER,
        location={"provider_asset_id": aid})


__all__ = ["API_HOSTS", "DOWNLOAD_HOSTS", "PROVIDER", "resolve", "search"]

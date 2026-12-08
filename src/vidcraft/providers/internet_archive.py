"""Internet Archive provider (keyless; licence metadata per item).

Search: ``https://archive.org/advancedsearch.php`` (no key).
Metadata/files: ``https://archive.org/metadata/<identifier>``.
Downloads: ``https://archive.org/download/<identifier>/<file>``; IA redirects
to numbered ``*.archive.org`` nodes, so the download allow-list includes the
explicit ``.archive.org`` suffix (still DNS-validated and byte-capped).

Most IA items are not licensed uniformly: absent/ambiguous rights stay
``UNKNOWN``/``REVIEW_REQUIRED`` and cannot be acquired without explicit
review.  Only clear public-domain/CC0/CC-BY metadata becomes ``ALLOWED``.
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

PROVIDER = "internet_archive"
API_HOSTS = frozenset({"archive.org"})
DOWNLOAD_HOSTS = frozenset({"archive.org", ".archive.org"})
MAX_API_BYTES = 4 * 1024 * 1024
_SEARCH = "https://archive.org/advancedsearch.php"
_METADATA = "https://archive.org/metadata/"
_TAG_RE = re.compile(r"<[^>]+>")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SKIP_SUFFIX = (".xml", ".sqlite", ".torrent", ".zip", ".gz", ".bz2", ".7z")


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _text(value: Any, limit: int = 500) -> str:
    if isinstance(value, (list, tuple)):
        value = ", ".join(str(v) for v in value[:4])
    raw = html.unescape(str(value or ""))
    return _TAG_RE.sub(" ", raw).strip()[:limit]


def _duration(value: Any) -> float:
    raw = str(value or "").strip()
    if not raw:
        return 0.0
    try:
        if ":" in raw:
            parts = [float(p) for p in raw.split(":")]
            total = 0.0
            for part in parts:
                total = total * 60.0 + part
            return total
        return float(raw)
    except (TypeError, ValueError):
        return 0.0


def _license(meta: dict[str, Any]) -> tuple[str, str, bool]:
    license_url = _text(meta.get("licenseurl"), 300)
    rights = _text(meta.get("rights"), 300)
    blob = f"{license_url} {rights}".lower()
    if restricted_cc_license(blob):
        return "DENIED", "CC restricted", True
    if "publicdomain/zero" in blob or "publicdomain/mark" in blob \
            or "public domain" in blob:
        return "ALLOWED", "public-domain/cc0", False
    if "licenses/by-sa" in blob or "share-alike" in blob:
        return "REVIEW_REQUIRED", "CC-BY-SA", True
    if "licenses/by" in blob or "cc-by" in blob or "creative commons attribution" in blob:
        return "ALLOWED", "CC-BY", True
    if "gnu.org/licenses" in blob or "gfdl" in blob:
        return "REVIEW_REQUIRED", "GFDL", True
    if "copyright" in blob or "all rights reserved" in blob:
        return "REVIEW_REQUIRED", "copyright-review", True
    return "UNKNOWN", "unknown", True


def _media_type(meta: dict[str, Any], files: list[dict[str, Any]]) -> str:
    mediatype = str(meta.get("mediatype") or "").lower()
    if mediatype in ("audio", "etree"):
        return "audio"
    if mediatype == "movies":
        return "video"
    if mediatype == "image":
        return "image"
    for item in files:
        mime = _mime_for(item)
        if mime.startswith("audio/"):
            return "audio"
        if mime.startswith("video/"):
            return "video"
        if mime.startswith("image/"):
            return "image"
    return ""


def _mime_for(item: dict[str, Any]) -> str:
    name = str(item.get("name") or "").lower()
    fmt = str(item.get("format") or "").lower()
    blob = f"{name} {fmt}"
    if any(token in blob for token in ("vbr mp3", "mp3", "mpeg audio")):
        return "audio/mpeg"
    if "ogg vorbis" in blob:
        return "audio/ogg"
    if "flac" in blob:
        return "audio/flac"
    if "wave" in blob or name.endswith(".wav"):
        return "audio/wav"
    if "aac" in blob or name.endswith(".m4a"):
        return "audio/mp4"
    if "h.264" in blob or "mpeg4" in blob or name.endswith(".mp4"):
        return "video/mp4"
    if "webm" in blob:
        return "video/webm"
    if "ogg video" in blob or name.endswith(".ogv"):
        return "video/ogg"
    if "mpeg2" in blob:
        return "video/mpeg"
    if "jpeg" in blob or name.endswith((".jpg", ".jpeg")):
        return "image/jpeg"
    if "png" in blob or name.endswith(".png"):
        return "image/png"
    return ""


def _file_name(item: dict[str, Any]) -> str:
    name = str(item.get("name") or "").strip()
    if not name or name.startswith("__") or name.lower().endswith(_SKIP_SUFFIX):
        return ""
    return name


def _download_options(identifier: str, files: list[dict[str, Any]],
                      media_type: str) -> list[dict[str, Any]]:
    options: list[dict[str, Any]] = []
    for item in files:
        if not isinstance(item, dict):
            continue
        if str(item.get("private") or "").lower() == "true":
            continue
        name = _file_name(item)
        if not name:
            continue
        mime = _mime_for(item)
        if not mime.startswith(f"{media_type}/"):
            continue
        quoted = urllib.parse.quote(name, safe="/")
        options.append({
            "url": f"https://archive.org/download/{identifier}/{quoted}",
            "width": _int(item.get("width")),
            "height": _int(item.get("height")),
            "mime": mime,
            "size_bytes": _int(item.get("size")),
        })
    # Prefer larger/known-quality files, but keep all so preferred_width can
    # select a smaller variant.
    options.sort(key=lambda o: (o["width"], o["size_bytes"]), reverse=True)
    return options


def _candidate(identifier: str, meta: dict[str, Any],
               files: list[dict[str, Any]] | None = None,
               *, with_options: bool = False) -> AssetCandidate | None:
    ident = str(identifier or "").strip()
    if not _ID_RE.fullmatch(ident):
        return None
    meta = meta if isinstance(meta, dict) else {}
    files = files or []
    media = _media_type(meta, files)
    if not media:
        return None
    status, license_id, attribution = _license(meta)
    creator = _text(meta.get("creator"), 200)
    title = _text(meta.get("title"), 200) or ident
    license_url = _text(meta.get("licenseurl"), 300)
    rights = _text(meta.get("rights"), 300)
    options = (_download_options(ident, files, media) if with_options else [])
    duration = _duration(meta.get("length"))
    if not duration and files:
        duration = _duration(files[0].get("length"))
    return AssetCandidate(
        provider=PROVIDER,
        provider_asset_id=ident,
        title=title,
        media_type=media,  # type: ignore[arg-type]
        creator=creator,
        page_url=f"https://archive.org/details/{ident}",
        preview_url=f"https://archive.org/services/img/{ident}",
        thumbnail_url=f"https://archive.org/services/img/{ident}",
        width=0, height=0, duration_sec=duration,
        license_id=license_id,
        license_url=license_url or "https://archive.org/about/terms.php",
        license_status=status,  # type: ignore[arg-type]
        attribution_required=attribution,
        attribution_text=(
            f"Internet Archive item {ident}"
            + (f" by {creator}" if creator else "")
            + f"; license {license_id}"
            + (f" ({license_url})" if license_url else "")
            + (f"; rights: {rights}" if rights else "")
        ),
        source_metadata={
            "provider": PROVIDER,
            "kind": "archive_item",
            "identifier": ident,
            "mediatype": str(meta.get("mediatype") or ""),
            "downloads": _int(meta.get("downloads")),
            "rights": rights,
            "license_url": license_url,
            "file_count": len(files),
        },
        acquisition_eligible=bool(options),
        ranking_signals={},
        cached_at=time.time(),
        download_options=options,
    )


def _json_get(url: str) -> tuple[dict[str, Any], dict[str, str]]:
    status, headers, body, _ = safe_fetch(
        url, allowed_hosts=API_HOSTS,
        headers={"Accept": "application/json"},
        max_bytes=MAX_API_BYTES, timeout=30)
    if status == 429:
        raise provider_policy_error(
            "Internet Archive rate limit reached", provider=PROVIDER,
            details=rate_limit_from_headers(status, headers))
    if status != 200:
        raise provider_media_error(
            f"Internet Archive returned HTTP {status}", provider=PROVIDER,
            details={"status": status})
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise provider_media_error(
            "Internet Archive returned invalid JSON", provider=PROVIDER) from None
    if not isinstance(payload, dict):
        raise provider_media_error(
            "Internet Archive returned a non-object payload", provider=PROVIDER)
    return payload, headers


def search(settings: Settings, request: SearchRequest, key: str) -> SearchResult:
    _ = (settings, key)
    media = str(request.media_type or "video").strip().lower()
    if media not in ("image", "video", "audio"):
        raise provider_schema_error(
            f"Unsupported media_type {request.media_type!r}", provider=PROVIDER)
    limit = max(1, min(int(request.limit), 50))
    page = max(1, int(request.page))
    mediatype = {"audio": "audio", "video": "movies", "image": "image"}[media]
    query = f"({request.query}) AND mediatype:({mediatype})"
    params: list[tuple[str, str]] = [
        ("q", query),
        ("rows", str(limit)),
        ("page", str(page)),
        ("output", "json"),
    ]
    for field in ("identifier", "title", "creator", "licenseurl", "rights",
                  "mediatype", "description", "downloads", "length"):
        params.append(("fl[]", field))
    url = f"{_SEARCH}?{urllib.parse.urlencode(params)}"
    payload, _headers = _json_get(url)
    response = payload.get("response") or {}
    docs = response.get("docs") or []
    candidates: list[AssetCandidate] = []
    for doc in docs:
        if not isinstance(doc, dict):
            continue
        candidate = _candidate(str(doc.get("identifier") or ""), doc,
                               with_options=False)
        if candidate is not None:
            candidates.append(candidate)
    return SearchResult(
        provider=PROVIDER, query=request.query, candidates=candidates,
        page=page, per_page=limit,
        total_results=_int(response.get("numFound")),
        rate_limit={}, cached=False,
        warnings=[] if candidates else [
            "Internet Archive returned no items for the requested media type."])


def resolve(settings: Settings, provider_asset_id: str, key: str) -> AssetCandidate:
    _ = (settings, key)
    ident = str(provider_asset_id or "").strip()
    if not _ID_RE.fullmatch(ident):
        raise provider_schema_error(
            "Internet Archive asset id is invalid", provider=PROVIDER,
            location={"provider_asset_id": provider_asset_id})
    payload, _headers = _json_get(f"{_METADATA}{urllib.parse.quote(ident)}")
    meta = payload.get("metadata") or {}
    files = payload.get("files") or []
    if not isinstance(meta, dict) or not isinstance(files, list):
        raise provider_media_error(
            "Internet Archive metadata payload is invalid", provider=PROVIDER)
    candidate = _candidate(ident, meta, files, with_options=True)
    if candidate is None:
        raise provider_not_found(
            "Internet Archive item has no usable media files",
            provider=PROVIDER, location={"provider_asset_id": ident})
    return candidate


__all__ = ["API_HOSTS", "DOWNLOAD_HOSTS", "PROVIDER", "resolve", "search"]

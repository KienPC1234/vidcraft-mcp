"""NASA Image and Video Library provider (keyless, conservative rights).

Search: ``https://images-api.nasa.gov/search`` (no key).
Item lookup: ``https://images-api.nasa.gov/search?nasa_id=<id>``.
Asset manifest: ``https://images-api.nasa.gov/asset/<id>``.
Downloads: ``https://images-assets.nasa.gov/...`` only.

NASA media is generally usable under the NASA Media Usage Guidelines, but
metadata can describe third-party or restricted material.  Rights therefore
stay ``REVIEW_REQUIRED`` unless the item metadata explicitly says public
domain/CC0 and contains no copyright/third-party marker.  Explicit
noncommercial/no-derivatives terms are ``DENIED``.
"""
from __future__ import annotations

import html
import json
import posixpath
import re
import time
import urllib.parse
from typing import Any

from vidcraft.domain.errors import DomainError
from vidcraft.providers.contracts import (
    AssetCandidate,
    SearchRequest,
    SearchResult,
    provider_media_error,
    provider_not_found,
    provider_rate_limited,
    provider_schema_error,
    provider_unavailable,
    provider_unsupported,
    rate_limit_from_headers,
    restricted_cc_license,
)
from vidcraft.providers.http import safe_fetch, validate_download_url
from vidcraft.settings import Settings

PROVIDER = "nasa"
API_HOSTS = frozenset({"images-api.nasa.gov"})
DOWNLOAD_HOSTS = frozenset({"images-assets.nasa.gov"})
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
LICENSE_ID = "NASA-MEDIA-USAGE-GUIDELINES"
LICENSE_URL = "https://www.nasa.gov/nasa-brand-center/images-and-media/"
MAX_API_BYTES = 4 * 1024 * 1024

_SEARCH = "https://images-api.nasa.gov/search"
_ASSET = "https://images-api.nasa.gov/asset/"
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_PD_RE = re.compile(
    r"\bpublic\s+domain\b|\bcc0\b|\bcc-0\b|\bcreative\s+commons\s+zero\b",
    re.IGNORECASE,
)
_PD_NEGATION_RE = re.compile(
    r"\b(?:not|no|never|isn't|is\s+not|non)\b[^.;]{0,32}"
    r"\b(?:public\s+domain|cc-?0|creative\s+commons\s+zero)\b"
    r"|\b(?:public\s+domain|cc-?0|creative\s+commons\s+zero)\b[^.;]{0,32}"
    r"\b(?:not|no|never)\b",
    re.IGNORECASE,
)
_THIRD_PARTY_MARKERS = (
    "all rights reserved",
    "©",
    "copyright",
    "third-party",
    "third party",
    "used with permission",
    "getty",
    "associated press",
)
_PREVIEW_EXTS = frozenset(
    {".jpg", ".jpeg", ".png", ".gif", ".webp", ".tif", ".tiff", ".bmp"}
)
_MIME_BY_EXT = {
    ".jpg": ("image", "image/jpeg"),
    ".jpeg": ("image", "image/jpeg"),
    ".png": ("image", "image/png"),
    ".tiff": ("image", "image/tiff"),
    ".tif": ("image", "image/tiff"),
    ".webp": ("image", "image/webp"),
    ".mp4": ("video", "video/mp4"),
    ".mov": ("video", "video/quicktime"),
    ".webm": ("video", "video/webm"),
    ".m4v": ("video", "video/x-m4v"),
    ".mpg": ("video", "video/mpeg"),
    ".mpeg": ("video", "video/mpeg"),
}
_VARIANT_ORDER = {"orig": 0, "large": 1, "medium": 2, "small": 3, "other": 4, "thumb": 5}
_VARIANT_RE = re.compile(
    r"(?:^|[~_-])(orig|original|large|medium|small|thumb)(?=[~_.-]|$)",
    re.IGNORECASE,
)


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _text(value: Any, limit: int = 500) -> str:
    if isinstance(value, (list, tuple)):
        value = ", ".join(str(v) for v in value[:16])
    raw = html.unescape(str(value or ""))
    raw = _TAG_RE.sub(" ", raw)
    raw = _WS_RE.sub(" ", raw).strip()
    return raw[:limit]


def _preview_url(links: Any) -> str:
    """Return the first link href only when it is a safe NASA image URL."""
    if not isinstance(links, list) or not links:
        return ""
    first = links[0]
    if not isinstance(first, dict):
        return ""
    href = first.get("href")
    if not isinstance(href, str):
        return ""
    raw = href.strip()
    if not raw:
        return ""
    try:
        validate_download_url(raw, DOWNLOAD_HOSTS, resolve=False)
    except DomainError:
        return ""
    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError:
        return ""
    if (parsed.scheme or "").lower() != "https":
        return ""
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return ""
    if parsed.query or parsed.fragment:
        return ""
    try:
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError:
        return ""
    if host != "images-assets.nasa.gov" or port not in (None, 443):
        return ""
    ext = posixpath.splitext(parsed.path)[1].lower()
    if ext not in _PREVIEW_EXTS:
        return ""
    return raw


def _rights(data: dict[str, Any]) -> tuple[str, str]:
    """Return (license_status, license_id) from item metadata, conservatively."""
    raw_values: list[Any] = [
        data.get("title"),
        data.get("description"),
        data.get("keywords"),
        data.get("photographer"),
        data.get("secondary_creator"),
        data.get("center"),
    ]
    parts: list[str] = []
    for value in raw_values:
        if isinstance(value, (list, tuple)):
            parts.extend(_text(v, 2000) for v in value[:32])
        elif isinstance(value, dict):
            continue
        else:
            parts.append(_text(value, 2000))
    blob = " ".join(parts).casefold()
    if restricted_cc_license(blob):
        return "DENIED", "CC restricted"
    if any(marker in blob for marker in _THIRD_PARTY_MARKERS):
        return "REVIEW_REQUIRED", "NASA-THIRD-PARTY-REVIEW"
    if _PD_RE.search(blob) and not _PD_NEGATION_RE.search(blob):
        return "ALLOWED", "Public Domain/CC0 (NASA metadata)"
    return "REVIEW_REQUIRED", LICENSE_ID


def _keywords(data: dict[str, Any]) -> list[str]:
    raw = data.get("keywords")
    values: list[Any]
    if isinstance(raw, (list, tuple)):
        values = list(raw[:32])
    elif isinstance(raw, str):
        values = raw.split(",")[:32]
    else:
        return []
    out: list[str] = []
    for value in values:
        if not isinstance(value, str):
            continue
        text = _text(value, 100)
        if text:
            out.append(text)
        if len(out) >= 16:
            break
    return out


def _source_metadata(
    data: dict[str, Any], nasa_id: str, matched_query: str
) -> dict[str, Any]:
    return {
        "source": "nasa",
        "nasa_id": nasa_id,
        "center": _text(data.get("center"), 200),
        "date_created": _text(data.get("date_created"), 100),
        "description": _text(data.get("description"), 1000),
        "keywords": _keywords(data),
        "photographer": _text(data.get("photographer"), 200),
        "secondary_creator": _text(data.get("secondary_creator"), 200),
        "location": _text(data.get("location"), 200),
        "rights_note": "Review NASA media guidelines; third-party content may be present",
        "matched_query": _text(matched_query, 200),
    }


def _candidate(
    data: dict[str, Any],
    links: Any,
    *,
    query: str = "",
    options: list[dict[str, Any]] | None = None,
) -> AssetCandidate | None:
    nasa_id = str(data.get("nasa_id") or "").strip()
    if not ID_RE.fullmatch(nasa_id):
        return None
    media = str(data.get("media_type") or "").strip().lower()
    if media not in ("image", "video"):
        return None
    title = _text(data.get("title"), 200) or nasa_id
    photographer = _text(data.get("photographer"), 200)
    secondary = _text(data.get("secondary_creator"), 200)
    center = _text(data.get("center"), 200)
    creator = photographer or secondary or center or "NASA"
    status, license_id = _rights(data)
    preview = _preview_url(links)
    attribution = (
        f"{creator} (NASA): {title} [{nasa_id}]; "
        "NASA Media Usage Guidelines; do not imply NASA endorsement"
    )[:500]
    opts = list(options) if options else []
    resolved = options is not None
    return AssetCandidate(
        provider=PROVIDER,
        provider_asset_id=nasa_id,
        title=title,
        media_type=media,  # type: ignore[arg-type]
        creator=creator,
        page_url=f"https://images.nasa.gov/details/{urllib.parse.quote(nasa_id, safe='')}",
        preview_url=preview,
        thumbnail_url=preview,
        width=0,
        height=0,
        duration_sec=0,
        license_id=license_id,
        license_url=LICENSE_URL,
        license_status=status,  # type: ignore[arg-type]
        attribution_required=True,
        attribution_text=attribution,
        source_metadata=_source_metadata(data, nasa_id, query),
        acquisition_eligible=True if not resolved else bool(opts),
        reference_only=False,
        ranking_signals={},
        cached_at=time.time(),
        download_options=opts,
    )


def _get_json(url: str) -> dict[str, Any]:
    try:
        status, headers, body, _final = safe_fetch(
            url,
            allowed_hosts=API_HOSTS,
            headers={"Accept": "application/json"},
            max_bytes=MAX_API_BYTES,
            timeout=20,
        )
    except DomainError as exc:
        raise provider_unavailable(
            f"NASA Image and Video Library request failed: {exc}",
            provider=PROVIDER,
        ) from None
    if status == 404:
        raise provider_not_found(
            "NASA Image and Video Library asset was not found",
            provider=PROVIDER,
            details={"status": status},
        )
    if status == 429:
        raise provider_rate_limited(
            "NASA Image and Video Library rate limit reached",
            provider=PROVIDER,
            details=rate_limit_from_headers(status, headers),
        )
    if status != 200:
        raise provider_unavailable(
            f"NASA Image and Video Library returned HTTP {status}",
            provider=PROVIDER,
            details={"status": status},
        )
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise provider_media_error(
            "NASA Image and Video Library returned invalid JSON",
            provider=PROVIDER,
        ) from None
    if not isinstance(payload, dict):
        raise provider_media_error(
            "NASA Image and Video Library returned a non-object payload",
            provider=PROVIDER,
        )
    return payload


def _collection(payload: dict[str, Any]) -> tuple[list[Any], dict[str, Any]]:
    collection = payload.get("collection")
    if not isinstance(collection, dict):
        raise provider_media_error(
            "NASA Image and Video Library returned an invalid collection",
            provider=PROVIDER,
        )
    items = collection.get("items", [])
    if items is None:
        items = []
    if not isinstance(items, list):
        raise provider_media_error(
            "NASA Image and Video Library returned invalid items",
            provider=PROVIDER,
        )
    metadata = collection.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
    return items, metadata


def _filter_text(filters: dict[str, Any], key: str) -> str:
    value = filters.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise provider_schema_error(
            f"NASA search filter {key!r} must be a string",
            provider=PROVIDER,
        )
    text = value.strip()
    if not text:
        return ""
    if len(text) > 100 or any(ord(c) < 32 or ord(c) == 127 for c in text):
        raise provider_schema_error(
            f"NASA search filter {key!r} is invalid",
            provider=PROVIDER,
        )
    return text


def _filter_year(filters: dict[str, Any], key: str) -> str:
    value = filters.get(key)
    if value is None or value == "":
        return ""
    if isinstance(value, bool):
        raise provider_schema_error(
            f"NASA search filter {key!r} must be a year", provider=PROVIDER
        )
    if isinstance(value, int):
        year = value
    elif isinstance(value, str) and value.strip():
        raw = value.strip()
        if not raw.isdigit():
            raise provider_schema_error(
                f"NASA search filter {key!r} must be a year", provider=PROVIDER
            )
        year = int(raw)
    else:
        raise provider_schema_error(
            f"NASA search filter {key!r} must be a year", provider=PROVIDER
        )
    if year < 0 or year > 9999:
        raise provider_schema_error(
            f"NASA search filter {key!r} must be a year", provider=PROVIDER
        )
    return str(year)


def _filter_params(request: SearchRequest) -> list[tuple[str, str]]:
    filters = request.filters if isinstance(request.filters, dict) else {}
    params: list[tuple[str, str]] = []
    center = _filter_text(filters, "nasa_center") or _filter_text(filters, "center")
    if center:
        params.append(("center", center))
    for key in ("year_start", "year_end"):
        year = _filter_year(filters, key)
        if year:
            params.append((key, year))
    for key in ("location", "photographer", "secondary_creator"):
        value = _filter_text(filters, key)
        if value:
            params.append((key, value))
    return params


def search(settings: Settings, request: SearchRequest, key: str) -> SearchResult:
    _ = (settings, key)
    media = str(request.media_type or "video").strip().lower()
    if media not in ("image", "video"):
        raise provider_unsupported(
            f"NASA Image and Video Library does not support {request.media_type!r} search",
            provider=PROVIDER,
            details={"media_type": str(request.media_type or "")},
        )
    limit = max(1, min(int(request.limit), 50))
    page = max(1, int(request.page))
    params: list[tuple[str, str]] = []
    query = str(request.query or "").strip()
    if query:
        params.append(("q", query))
    params.extend([
        ("media_type", media),
        ("page", str(page)),
        ("page_size", str(limit)),
    ])
    params.extend(_filter_params(request))
    url = f"{_SEARCH}?{urllib.parse.urlencode(params)}"
    payload = _get_json(url)
    items, metadata = _collection(payload)
    candidates: list[AssetCandidate] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        data_list = item.get("data")
        if (
            not isinstance(data_list, list)
            or not data_list
            or not isinstance(data_list[0], dict)
        ):
            continue
        data = data_list[0]
        if str(data.get("media_type") or "").strip().lower() != media:
            continue
        links = item.get("links")
        if not isinstance(links, list):
            links = []
        candidate = _candidate(data, links, query=request.query)
        if candidate is not None:
            candidates.append(candidate)
    total = _int(metadata.get("total_hits"))
    return SearchResult(
        provider=PROVIDER,
        query=request.query,
        candidates=candidates,
        page=page,
        per_page=limit,
        total_results=total,
        rate_limit={},
        cached=False,
        warnings=[]
        if candidates
        else ["NASA Image and Video Library returned no media for the query."],
    )


def _variant_for(path: str) -> str:
    name = posixpath.basename(path)
    stem = posixpath.splitext(name)[0]
    matches = [m.group(1).lower() for m in _VARIANT_RE.finditer(stem)]
    if not matches:
        return "other"
    token = matches[-1]
    if token == "original":
        return "orig"
    return token if token in _VARIANT_ORDER else "other"


def _https_asset_href(raw: str) -> str:
    """Upgrade official NASA asset-manifest links to HTTPS.

    NASA's asset manifest returns ``http://images-assets.nasa.gov/...`` URLs
    which redirect to HTTPS.  Only that exact host/path form is upgraded;
    userinfo, explicit ports, queries, fragments and other hosts are rejected.
    """
    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError:
        return ""
    if (parsed.scheme or "").lower() not in ("http", "https"):
        return ""
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return ""
    if parsed.query or parsed.fragment:
        return ""
    try:
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError:
        return ""
    if host != "images-assets.nasa.gov" or port is not None:
        return ""
    path = parsed.path or ""
    if not path.startswith("/") or "\\" in path:
        return ""
    return urllib.parse.urlunsplit(("https", host, path, "", ""))


def _download_options(
    items: list[Any], media_type: str
) -> list[dict[str, Any]]:
    ranked: list[tuple[int, int, dict[str, Any]]] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        href = item.get("href")
        if not isinstance(href, str):
            continue
        raw = _https_asset_href(href.strip())
        if not raw:
            continue
        try:
            validate_download_url(raw, DOWNLOAD_HOSTS, resolve=False)
        except DomainError:
            continue
        try:
            parsed = urllib.parse.urlsplit(raw)
        except ValueError:
            continue
        ext = posixpath.splitext(parsed.path)[1].lower()
        info = _MIME_BY_EXT.get(ext)
        if info is None:
            continue
        kind, mime = info
        if kind != media_type:
            continue
        if raw in seen:
            continue
        seen.add(raw)
        variant = _variant_for(parsed.path)
        option = {
            "url": raw,
            "width": 0,
            "height": 0,
            "mime": mime,
            "size_bytes": 0,
            "variant": variant,
        }
        ranked.append((_VARIANT_ORDER[variant], len(ranked), option))
    ranked.sort(key=lambda entry: (entry[0], entry[1]))
    return [option for _rank, _idx, option in ranked]


def resolve(settings: Settings, provider_asset_id: str, key: str) -> AssetCandidate:
    _ = (settings, key)
    aid = str(provider_asset_id or "").strip()
    if not ID_RE.fullmatch(aid):
        raise provider_schema_error(
            "NASA Image and Video Library asset id is invalid",
            provider=PROVIDER,
            location={"provider_asset_id": provider_asset_id},
        )
    search_url = f"{_SEARCH}?{urllib.parse.urlencode({'nasa_id': aid})}"
    payload = _get_json(search_url)
    items, _metadata = _collection(payload)
    candidate: AssetCandidate | None = None
    for item in items:
        if not isinstance(item, dict):
            continue
        data_list = item.get("data")
        if (
            not isinstance(data_list, list)
            or not data_list
            or not isinstance(data_list[0], dict)
        ):
            continue
        data = data_list[0]
        if str(data.get("nasa_id") or "").strip() != aid:
            continue
        links = item.get("links")
        if not isinstance(links, list):
            links = []
        candidate = _candidate(data, links, query="")
        if candidate is not None:
            break
    if candidate is None:
        raise provider_not_found(
            "NASA Image and Video Library asset was not found",
            provider=PROVIDER,
            location={"provider_asset_id": aid},
        )
    manifest_url = f"{_ASSET}{urllib.parse.quote(aid, safe='')}"
    manifest = _get_json(manifest_url)
    collection = manifest.get("collection")
    if not isinstance(collection, dict) or not isinstance(collection.get("items"), list):
        raise provider_media_error(
            "NASA asset manifest is invalid",
            provider=PROVIDER,
            location={"provider_asset_id": aid},
        )
    options = _download_options(collection["items"], candidate.media_type)
    if not options:
        raise provider_unsupported(
            "NASA asset has no downloadable media variants on images-assets.nasa.gov",
            provider=PROVIDER,
            location={"provider_asset_id": aid},
        )
    return candidate.model_copy(
        update={"download_options": options, "acquisition_eligible": True}
    )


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

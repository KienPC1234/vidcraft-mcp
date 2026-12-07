"""Asset discovery/acquisition service: search, policy approval, safe import.

The service is the only place that combines provider results with workspace
state.  It never accepts an arbitrary URL from a caller: acquisition can only
download a URL that a provider returned and that passes that provider's
download-host allow-list.

Live provider calls are **not** exercised by the repository test-suite; tests
monkeypatch ``safe_fetch`` and provider search functions.  Real credentials
and live behaviour remain NOT_VERIFIED until the separate live gate runs.
"""
from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from vidcraft.app.assets import (
    VerifiedProviderImport,
    get_assets_manifest,
    ingest_local,
)
from vidcraft.config.secrets import SecretsStore
from vidcraft.domain.errors import DomainError, scrub_secrets
from vidcraft.media.probe import probe
from vidcraft.providers.cache import ProviderCache, cache_key
from vidcraft.providers.contracts import (
    AcquireRequest,
    AcquisitionRecord,
    AssetCandidate,
    LicensePolicy,
    ProviderCapability,
    SearchRequest,
    SearchResult,
    provider_media_error,
    provider_not_found,
    provider_policy_error,
    provider_schema_error,
    provider_unsupported,
    rate_limit_from_headers,
    restricted_cc_license,
)
from vidcraft.providers.http import safe_fetch, validate_download_url
from vidcraft.providers.registry import PROVIDERS
from vidcraft.media.glb import GLB_MIME, MAX_MODEL_BYTES, inspect_glb
from vidcraft.settings import Settings, is_path_allowed
from vidcraft.storage.locks import project_lock
from vidcraft.storage.store import load_project, sha256_file, write_json

DEFAULT_QUOTA_BYTES = 2 * 1024**3
ITEM_TTL_SEC = 60 * 60
ITEM_MAX_ENTRIES = 4096
MIN_DOWNLOAD_BYTES = 16
_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)

def _validate_asset_id(provider: str, aid: Any) -> str:
    text = str(aid or "").strip()
    spec = PROVIDERS.get(provider)
    if spec is None or len(text) > 128 or not spec.ids.fullmatch(text):
        raise provider_schema_error(
            f"{provider} asset id has an invalid shape",
            provider=provider,
            location={"provider_asset_id": aid},
        )
    return text
_SENSITIVE_KEYS = frozenset(
    {
        "key",
        "api_key",
        "apikey",
        "token",
        "access_token",
        "refresh_token",
        "secret",
        "client_secret",
        "password",
        "authorization",
        "auth",
    }
)
_MIME_SUFFIX = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
    "image/tiff": ".tiff",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/quicktime": ".mov",
    "video/x-matroska": ".mkv",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/flac": ".flac",
    "audio/ogg": ".ogg",
    "application/ogg": ".ogg",
    "font/ttf": ".ttf",
    "font/otf": ".otf",
    "audio/opus": ".opus",
    GLB_MIME: ".glb",
}


# ---------------------------------------------------------------------------
# Secret handling / provider selection
# ---------------------------------------------------------------------------


def _secrets_store(secrets: Any | None) -> Any:
    return secrets if secrets is not None else SecretsStore()


def _configured_key(store: Any, provider: str) -> str:
    try:
        raw = store.get(provider)
    except Exception:  # noqa: BLE001 — a broken keychain is "not configured"
        raw = None
    return raw.strip() if isinstance(raw, str) else ""


def _get_key(store: Any, provider: str) -> str:
    if not PROVIDERS[provider].keyed:
        return ""
    key = _configured_key(store, provider)
    if not key:
        raise provider_policy_error(
            f"{provider} API key is not configured",
            provider=provider,
            suggestions=[
                {
                    "hint": "Configure the key in the local Settings GUI; keys never cross the MCP boundary."
                },
                {"provider": "wikimedia",
                 "hint": "Wikimedia Commons needs no key."},
                {"provider": "internet_archive",
                 "hint": "Internet Archive needs no key."},
                {"provider": "openverse",
                 "hint": "Openverse search needs no key."},
            ],
        )
    return key


def _validate_provider(provider: str) -> str:
    name = str(provider or "").strip().lower()
    if name not in PROVIDERS:
        raise provider_unsupported(
            "Unsupported asset provider",
            suggestions=[{"provider": p} for p in sorted(PROVIDERS)],
        )
    return name


def _resolve_provider_name(request: SearchRequest, store: Any) -> str:
    explicit = str(request.provider or "").strip().lower()
    if explicit:
        return _validate_provider(explicit)
    media = request.media_type
    for name, spec in PROVIDERS.items():
        if spec.default_for_roles and request.asset_role in spec.roles and media in spec.media:
            return name
    for name, spec in PROVIDERS.items():
        if media in spec.default_for and (not spec.keyed or _configured_key(store, name)):
            return name
    raise provider_unsupported(f"No default provider for {media} search")


def catalog(secrets: Any | None = None) -> list[ProviderCapability]:
    store = _secrets_store(secrets)
    return [
        ProviderCapability(
            provider=name, media_types=sorted(spec.media), catalog_roles=sorted(spec.roles),
            local_catalog=spec.local_catalog, needs_api_key=spec.keyed,
            configured=not spec.keyed or bool(_configured_key(store, name)),
        )
        for name, spec in PROVIDERS.items()
    ]


# ---------------------------------------------------------------------------
# Output sanitization
# ---------------------------------------------------------------------------


def _sanitize_value(value: Any) -> Any:
    if isinstance(value, str):
        return scrub_secrets(value)
    if isinstance(value, dict):
        return {
            str(k): _sanitize_value(v)
            for k, v in value.items()
            if str(k).strip().lower() not in _SENSITIVE_KEYS
        }
    if isinstance(value, (list, tuple)):
        return [_sanitize_value(v) for v in value]
    return value


def _sanitize(payload: dict[str, Any]) -> dict[str, Any]:
    result = _sanitize_value(payload)
    assert isinstance(result, dict)
    return result


# ---------------------------------------------------------------------------
# Ranking / candidate item cache
# ---------------------------------------------------------------------------


def _tokens(text: Any) -> set[str]:
    return {m.group(0).casefold() for m in _TOKEN_RE.finditer(str(text or ""))}


def _candidate_tokens(candidate: AssetCandidate) -> set[str]:
    tags = candidate.source_metadata.get("tags")
    if isinstance(tags, (list, tuple)):
        tag_text = " ".join(str(t) for t in tags)
    else:
        tag_text = str(tags or "")
    return _tokens(candidate.title) | _tokens(tag_text)


def _orientation_of(width: int, height: int) -> str:
    if width <= 0 or height <= 0:
        return ""
    if width > height:
        return "landscape"
    if height > width:
        return "portrait"
    return "square"


def _orientation_request(value: str) -> str:
    return {
        "landscape": "landscape",
        "horizontal": "landscape",
        "portrait": "portrait",
        "vertical": "portrait",
        "square": "square",
    }.get(str(value or "").strip().lower(), "")


def _license_component(status: str) -> float:
    return {
        "ALLOWED": 1.0,
        "REVIEW_REQUIRED": 0.5,
        "DENIED": 0.0,
        "UNKNOWN": 0.0,
    }.get(status, 0.0)


def _rank_candidates(
    request: SearchRequest, candidates: list[AssetCandidate]
) -> tuple[list[AssetCandidate], list[str]]:
    query_tokens = _tokens(request.query)
    wanted_orientation = _orientation_request(request.orientation)
    scored: list[tuple[float, AssetCandidate]] = []
    dropped_duration = 0

    for candidate in candidates:
        if request.min_width > 0 and candidate.width > 0 and candidate.width < request.min_width:
            continue
        if (
            request.min_height > 0
            and candidate.height > 0
            and candidate.height < request.min_height
        ):
            continue

        constrained_duration = request.min_duration_sec > 0 or request.max_duration_sec > 0
        if constrained_duration:
            if candidate.duration_sec <= 0:
                dropped_duration += 1
                continue
            if (
                request.min_duration_sec > 0
                and candidate.duration_sec < request.min_duration_sec
            ):
                continue
            if (
                request.max_duration_sec > 0
                and candidate.duration_sec > request.max_duration_sec
            ):
                continue

        if query_tokens:
            overlap = len(query_tokens & _candidate_tokens(candidate)) / len(query_tokens)
        else:
            overlap = 0.0

        if wanted_orientation:
            orientation_match = (
                1.0
                if _orientation_of(candidate.width, candidate.height) == wanted_orientation
                else 0.0
            )
        else:
            orientation_match = 1.0

        if request.min_width > 0 or request.min_height > 0:
            if candidate.width <= 0 or candidate.height <= 0:
                resolution_score = 0.0
            else:
                ratios: list[float] = []
                if request.min_width > 0:
                    ratios.append(candidate.width / request.min_width)
                if request.min_height > 0:
                    ratios.append(candidate.height / request.min_height)
                resolution_score = min(1.0, min(ratios)) if ratios else 1.0
        else:
            resolution_score = 0.0

        duration_score = 1.0 if constrained_duration else 0.5
        media_score = (
            1.0
            if candidate.media_type == str(request.media_type or "").strip().lower()
            else 0.0
        )
        license_score = _license_component(str(candidate.license_status))

        score = (
            3.0 * overlap
            + 1.0 * orientation_match
            + 1.0 * resolution_score
            + 1.0 * duration_score
            + 1.0 * media_score
            + 0.5 * license_score
        )
        signals = {
            "token_overlap": round(overlap, 6),
            "orientation_match": round(orientation_match, 6),
            "resolution": round(resolution_score, 6),
            "duration": round(duration_score, 6),
            "media_type": round(media_score, 6),
            "license": round(license_score, 6),
            "score": round(score, 6),
        }
        scored.append((score, candidate.model_copy(update={"ranking_signals": signals})))

    scored.sort(key=lambda item: (-item[0], item[1].provider_asset_id))
    ranked: list[AssetCandidate] = []
    seen: set[str] = set()
    for _score, candidate in scored:
        if candidate.provider_asset_id in seen:
            continue
        seen.add(candidate.provider_asset_id)
        ranked.append(candidate)
        if len(ranked) >= request.limit:
            break

    warnings: list[str] = []
    if dropped_duration:
        warnings.append(
            f"Excluded {dropped_duration} candidate(s) with unknown duration "
            "because a duration range was requested."
        )
    return ranked, warnings


def _item_path(settings: Settings, provider: str, aid: str) -> Path:
    name = _validate_provider(provider)
    aid = _validate_asset_id(name, aid)
    return settings.shared_cache_dir / "providers" / "items" / name / f"{aid}.json"


def _write_item(settings: Settings, candidate: AssetCandidate) -> None:
    """Best-effort local item cache.  Search must not fail on cache issues."""
    try:
        path = _item_path(settings, candidate.provider, candidate.provider_asset_id)
    except DomainError:
        return
    try:
        write_json(path, candidate.model_dump())
        entries = sorted(
            (p for p in path.parent.glob("*.json") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
        )
        while len(entries) > ITEM_MAX_ENTRIES:
            oldest = entries.pop(0)
            oldest.unlink(missing_ok=True)
    except (OSError, TypeError, ValueError):
        pass


def _load_item(settings: Settings, provider: str, aid: str) -> AssetCandidate | None:
    path = _item_path(settings, provider, aid)
    if not path.exists():
        return None
    try:
        if path.stat().st_size > 4 * 1024 * 1024:
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    try:
        candidate = AssetCandidate.model_validate(payload)
    except Exception:  # noqa: BLE001
        return None
    if candidate.provider != provider or candidate.provider_asset_id != str(aid):
        return None
    try:
        age = time.time() - (candidate.cached_at or path.stat().st_mtime)
    except OSError:
        return None
    if age > ITEM_TTL_SEC:
        return None
    return candidate


# ---------------------------------------------------------------------------
# Public service API
# ---------------------------------------------------------------------------


def search(
    settings: Settings, request: SearchRequest, secrets: Any | None = None
) -> dict[str, Any]:
    """Search the chosen provider, rank deterministically, and cache the result."""
    role_media = {
        "sound_effect": "audio", "music": "audio", "video_effect": "video",
        "footage": "video", "font": "font",
        "model_3d": "model_3d",
    }
    media = role_media.get(request.asset_role, request.media_type.strip().lower())
    request = request.model_copy(update={"media_type": media})
    store = _secrets_store(secrets)
    provider = _resolve_provider_name(request, store)
    if media not in PROVIDERS[provider].media:
        raise provider_unsupported(
            f"{provider} does not support {media} search", provider=provider,
            suggestions=[{"provider": name} for name, spec in PROVIDERS.items() if media in spec.media])
    spec = PROVIDERS[provider]
    key = _get_key(store, provider)
    if spec.local_catalog:
        return _sanitize(spec.adapter.search(settings, request, key).model_dump())

    params = request.model_dump(exclude={"query", "provider"})
    ckey = cache_key(provider, request.query, params)
    cache = ProviderCache(settings)
    cached = cache.get(ckey)
    if cached is not None:
        try:
            res = SearchResult.model_validate(cached)
        except ValidationError:
            res = None
        if res is not None:
            res.cached = True
            # A cache hit must still leave resolve() enough local state to work
            # (Pixabay has no single-item endpoint; item files can be pruned).
            for candidate in res.candidates:
                try:
                    _write_item(settings, candidate)
                except OSError:
                    pass
            return _sanitize(res.model_dump())

    result = PROVIDERS[provider].adapter.search(settings, request, key)
    ranked, rank_warnings = _rank_candidates(request, result.candidates)
    result.candidates = ranked
    result.warnings = list(result.warnings) + rank_warnings

    for candidate in ranked:
        try:
            _write_item(settings, candidate)
        except OSError:
            # Cache write failures must not fail a search.
            pass

    if not result.rate_limit.get("limited"):
        try:
            cache.put(ckey, result.model_dump())
        except (OSError, TypeError, ValueError):
            pass
    return _sanitize(result.model_dump())


def resolve(
    settings: Settings,
    provider: str,
    provider_asset_id: str,
    secrets: Any | None = None,
) -> dict[str, Any]:
    """Resolve one provider asset without accepting caller-supplied URLs."""
    name = _validate_provider(provider)
    aid = _validate_asset_id(name, provider_asset_id)
    store = _secrets_store(secrets)
    key = _get_key(store, name)
    candidate = PROVIDERS[name].adapter.resolve(settings, aid, key)
    if PROVIDERS[name].local_catalog:
        return _sanitize(candidate.model_dump())
    try:
        _write_item(settings, candidate)
    except OSError:
        pass
    return _sanitize(candidate.model_dump())


def approve(candidate: AssetCandidate | dict[str, Any], policy: Any | None = None) -> dict[str, Any]:
    """License gate.  ``REVIEW_REQUIRED`` needs an explicit opt-in."""
    data = candidate if isinstance(candidate, dict) else candidate.model_dump()
    status = str(data.get("license_status") or "UNKNOWN")
    if restricted_cc_license(f"{data.get('license_id', '')} {data.get('license_url', '')}"):
        status = "DENIED"
    if isinstance(policy, LicensePolicy):
        pol = policy
    elif isinstance(policy, dict):
        try:
            pol = LicensePolicy.model_validate(policy)
        except ValidationError:
            raise provider_schema_error("policy is not a valid LicensePolicy") from None
    elif policy is None:
        pol = LicensePolicy()
    else:
        raise provider_schema_error("policy must be a LicensePolicy or dict")

    allowed = {str(s) for s in pol.allowed_statuses}
    # DENIED and UNKNOWN are hard stops: a caller cannot widen the policy to
    # approve them (license status must be positively established first).
    if status in ("DENIED", "UNKNOWN") or status not in (
        "ALLOWED",
        "REVIEW_REQUIRED",
    ):
        reason = {
            "DENIED": "license_denied",
            "UNKNOWN": "license_unknown",
        }.get(status, "license_status_not_allowed")
        return {"approved": False, "reason": reason, "license_status": status}
    if status == "REVIEW_REQUIRED":
        # The dedicated switch is the explicit review opt-in; merely listing
        # the status in allowed_statuses is not enough.
        if pol.allow_review_required:
            return {
                "approved": True,
                "reason": "review_required_accepted",
                "license_status": status,
            }
        return {
            "approved": False,
            "reason": "review_required",
            "license_status": status,
        }
    if status in allowed:
        return {
            "approved": True,
            "reason": "license_allowed",
            "license_status": status,
        }
    return {
        "approved": False,
        "reason": "license_status_not_allowed",
        "license_status": status,
    }


def _allowed_options(candidate: AssetCandidate) -> list[dict[str, Any]]:
    allowed_hosts = PROVIDERS[candidate.provider].adapter.DOWNLOAD_HOSTS
    out: list[dict[str, Any]] = []
    for option in candidate.download_options:
        if not isinstance(option, dict):
            continue
        url = str(option.get("url") or "").strip()
        try:
            validate_download_url(url, allowed_hosts, resolve=False)
        except DomainError:
            continue
        out.append(option)
    return out


def _choose_option(
    options: list[dict[str, Any]], preferred_width: int, max_bytes: int
) -> dict[str, Any]:
    def width(option: dict[str, Any]) -> int:
        try:
            return int(option.get("width") or 0)
        except (TypeError, ValueError):
            return 0

    def size(option: dict[str, Any]) -> int:
        try:
            return int(option.get("size_bytes") or 0)
        except (TypeError, ValueError):
            return 0

    options = [option for option in options if size(option) <= max_bytes]
    if not options:
        raise provider_policy_error(
            "No download variant fits the acquisition byte budget",
            details={"max_bytes": max_bytes})
    if preferred_width > 0:
        eligible = [o for o in options if width(o) > 0 and width(o) <= preferred_width]
        if eligible:
            return max(eligible, key=lambda o: (width(o), size(o)))
        known = [o for o in options if width(o) > 0]
        if known:
            return min(known, key=lambda o: (width(o), -size(o)))
        return options[0]
    return max(options, key=lambda o: (width(o), size(o)))


def _clean_mime(value: Any) -> str:
    return str(value or "").split(";", 1)[0].strip().lower()


def _default_mime(media_type: str) -> str:
    return {"image": "image/jpeg", "video": "video/mp4", "audio": "audio/mpeg", "font": "font/ttf"}.get(
        media_type, "application/octet-stream"
    )


def _suffix_for(mime: str, media_type: str) -> str:
    if mime in _MIME_SUFFIX:
        return _MIME_SUFFIX[mime]
    return {"image": ".jpg", "video": ".mp4", "audio": ".mp3", "font": ".ttf",
            "model_3d": ".glb"}.get(media_type, ".bin")


def _check_content_type(content_type: str, media_type: str) -> None:
    mime = _clean_mime(content_type)
    if media_type == "font" and mime in ("text/plain", "font/ttf", "font/otf", "application/x-font-ttf"):
        return
    if media_type == "model_3d":
        if mime in ("", GLB_MIME, "application/octet-stream", "text/plain"):
            return  # Some raw GitHub downloads use text/plain; verify the GLB bytes.
        raise provider_media_error("Provider returned an unexpected content type for GLB")
    if not mime or mime == "application/octet-stream":
        return
    if mime in (
        "text/html",
        "text/plain",
        "application/json",
        "text/xml",
        "application/xml",
    ):
        raise provider_media_error(
            f"Provider returned non-media content-type {mime!r}",
            details={"content_type": mime},
        )
    if media_type == "image" and not mime.startswith("image/"):
        raise provider_media_error(
            f"Expected an image, provider returned {mime!r}",
            details={"content_type": mime},
        )
    if media_type == "video" and not (
        mime.startswith("video/") or mime in ("application/mp4", "application/ogg")
    ):
        raise provider_media_error(
            f"Expected a video, provider returned {mime!r}",
            details={"content_type": mime},
        )
    if media_type == "audio" and not (
        mime.startswith("audio/") or mime in ("application/ogg", "application/octet-stream")
    ):
        raise provider_media_error(
            f"Expected audio, provider returned {mime!r}",
            details={"content_type": mime},
        )


def _magic_family(data: bytes) -> str:
    head = data[:32]
    if (
        head.startswith(b"\x89PNG\r\n\x1a\n")
        or head[:3] == b"\xff\xd8\xff"
        or head.startswith((b"GIF87a", b"GIF89a", b"BM"))
        or head[:4] in (b"II*\x00", b"MM\x00*")
        or (head.startswith(b"RIFF") and head[8:12] == b"WEBP")
    ):
        return "image"
    if (
        head[4:8] == b"ftyp"
        or head.startswith(b"\x1aE\xdf\xa3")
        or (head.startswith(b"RIFF") and head[8:12] == b"AVI ")
    ):
        return "video"
    if (
        head.startswith((b"ID3", b"OggS", b"fLaC"))
        or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")
        or (head.startswith(b"RIFF") and head[8:12] == b"WAVE")
    ):
        return "audio"
    return ""


def _verify_media(
    settings: Settings,
    staged: Path,
    media_type: str,
    content_type: str,
    data: bytes,
) -> dict[str, Any]:
    _check_content_type(content_type, media_type)
    if media_type == "model_3d":
        return inspect_glb(data).model_dump()
    family = _magic_family(data)
    if media_type == "font":
        if not data.startswith((b"\x00\x01\x00\x00", b"OTTO")):
            raise provider_media_error("Downloaded asset is not a supported SFNT font")
        try:
            from PIL import ImageFont

            family_name, _ = ImageFont.truetype(str(staged), size=16).getname()
        except (OSError, ValueError):
            raise provider_media_error("Downloaded font failed FreeType verification") from None
        if not family_name or len(family_name) > 64 or not family_name.isprintable():
            raise provider_media_error("Downloaded font has an invalid family name")
        return {"font_family": family_name, "duration": 0}
    if media_type == "image":
        if family != "image":
            raise provider_media_error(
                "Downloaded bytes are not a recognized image",
                details={"magic_family": family or "unknown"},
            )
        try:
            from PIL import Image

            with Image.open(staged) as im:
                im.verify()
            with Image.open(staged) as im:
                width, height = im.size
                fmt = str(im.format or "")
        except Exception:  # noqa: BLE001
            raise provider_media_error(
                "Downloaded image failed Pillow verification"
            ) from None
        if (
            int(settings.max_pixels) > 0
            and int(width) * int(height) > int(settings.max_pixels)
        ):
            raise provider_media_error(
                "Downloaded image exceeds settings.max_pixels",
                details={
                    "width": int(width),
                    "height": int(height),
                    "max_pixels": int(settings.max_pixels),
                },
            )
        pillow_mime = {
            "PNG": "image/png",
            "JPEG": "image/jpeg",
            "WEBP": "image/webp",
            "GIF": "image/gif",
            "BMP": "image/bmp",
            "TIFF": "image/tiff",
        }.get(fmt.upper())
        return {
            "width": int(width),
            "height": int(height),
            "format": fmt,
            "mime": pillow_mime or "",
            "duration": 0,
        }

    if media_type in ("video", "audio"):
        # ffprobe is authoritative for A/V containers (M4A also carries an
        # ``ftyp`` box, so a magic-family guess alone must not reject audio).
        # Still reject obvious image bytes before spawning ffprobe.
        if family == "image":
            raise provider_media_error(
                f"Downloaded bytes look like an image, expected {media_type}",
                details={"magic_family": family},
            )
        try:
            meta = probe(settings, staged)
        except Exception:  # noqa: BLE001
            raise provider_media_error(
                "Downloaded media failed ffprobe verification"
            ) from None
        if media_type == "video" and not meta.get("has_video"):
            raise provider_media_error("Downloaded file has no video stream")
        if media_type == "audio" and not meta.get("has_audio"):
            raise provider_media_error("Downloaded file has no audio stream")
        width = int(meta.get("width") or 0)
        height = int(meta.get("height") or 0)
        duration = float(meta.get("duration") or 0)
        if (
            float(settings.max_duration_sec) > 0
            and duration > float(settings.max_duration_sec)
        ):
            raise provider_media_error(
                "Downloaded media exceeds settings.max_duration_sec",
                details={
                    "duration_sec": duration,
                    "max_duration_sec": float(settings.max_duration_sec),
                },
            )
        if (
            int(settings.max_pixels) > 0
            and width > 0
            and height > 0
            and width * height > int(settings.max_pixels)
        ):
            raise provider_media_error(
                "Downloaded video exceeds settings.max_pixels",
                details={
                    "width": width,
                    "height": height,
                    "max_pixels": int(settings.max_pixels),
                },
            )
        return {
            **meta,
            "width": width,
            "height": height,
            "duration_sec": duration,
        }

    raise provider_unsupported(f"Unsupported media_type {media_type!r}")


def _staging_path(settings: Settings, project_id: str, mime: str, media_type: str) -> Path:
    incoming = settings.project_dir(project_id) / "source" / ".incoming"
    incoming.mkdir(parents=True, exist_ok=True)
    path = incoming / f"{uuid.uuid4().hex}{_suffix_for(mime, media_type)}"
    if not is_path_allowed(settings, path):
        raise provider_policy_error(
            "Staging path escaped the approved workspace roots",
            location={"path": str(path)},
        )
    return path


def _acquisition_path(settings: Settings, project_id: str) -> Path:
    return settings.project_dir(project_id) / "meta" / "acquisition.json"


def _read_acquisition(settings: Settings, project_id: str) -> dict[str, Any]:
    path = _acquisition_path(settings, project_id)
    default: dict[str, Any] = {
        "total_bytes": 0,
        "cap_bytes": DEFAULT_QUOTA_BYTES,
        "records": [],
    }
    if not path.exists():
        return default
    try:
        if path.stat().st_size > 4 * 1024 * 1024:
            return default
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — a torn quota file must not destroy data
        return default
    if not isinstance(data, dict):
        return default
    if not isinstance(data.get("records"), list):
        data["records"] = []
    try:
        data["total_bytes"] = max(0, int(data.get("total_bytes") or 0))
    except (TypeError, ValueError):
        data["total_bytes"] = 0
    try:
        data["cap_bytes"] = max(1, int(data.get("cap_bytes") or DEFAULT_QUOTA_BYTES))
    except (TypeError, ValueError):
        data["cap_bytes"] = DEFAULT_QUOTA_BYTES
    return data


def _bytes_used(journal: dict, assets: dict) -> int:
    # A completed manifest publish can survive a failed quota-journal write.
    # Reserve the bytes from either record before allowing another download.
    total = 0
    for info in assets.values():
        provenance = info.get("provenance") if isinstance(info, dict) else None
        size = provenance.get("bytes") if isinstance(provenance, dict) else None
        if type(size) is int and size > 0:
            total += size
    return max(total, int(journal.get("total_bytes") or 0))


def _existing_import(settings: Settings, request: AcquireRequest, candidate: AssetCandidate,
                     options: list[dict[str, Any]]) -> AcquisitionRecord | None:
    """Reuse a single pinned variant for the same use case and workspace."""
    if len(options) != 1 or not (digest := options[0].get("sha256")):
        return None
    root = settings.project_dir(request.project_id).resolve()
    for info in get_assets_manifest(settings, request.project_id).values():
        if not isinstance(info, dict) or info.get("sha256") != digest:
            continue
        record = info.get("provenance")
        if (not isinstance(record, dict) or record.get("provider") != candidate.provider
                or record.get("provider_asset_id") != candidate.provider_asset_id
                or record.get("intended_use") != request.intended_use
                or record.get("license_status") != candidate.license_status):
            continue
        try:
            existing = AcquisitionRecord.model_validate(record)
            path = (root / str(info.get("rel") or "")).resolve()
            if not path.is_relative_to(root / "source") or not path.is_file():
                continue
            license_file = existing.source_metadata.get("license_file")
            if license_file:
                notice = (root / str(license_file)).resolve()
                if not notice.is_relative_to(root / "licenses") or not notice.is_file():
                    continue
            if path.stat().st_size == existing.bytes and sha256_file(path) == digest:
                return existing
        except (OSError, ValueError, RuntimeError):
            continue
    return None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def _project_lock_typed(settings: Settings, project_id: str) -> Iterator[None]:
    """Turn a lock timeout into a typed retryable policy error."""
    try:
        with project_lock(settings, project_id):
            yield
    except TimeoutError:
        raise provider_policy_error(
            "Project is busy with another operation; retry shortly",
            location={"project_id": project_id},
        ) from None


def acquire(
    settings: Settings, request: AcquireRequest, secrets: Any | None = None
) -> AcquisitionRecord:
    """Approve + download + ingest one provider asset.

    The only URL source is the provider's own ``download_options``; callers
    cannot pass a URL.  Quota and manifest updates happen under the project
    lock.  The staging file is always removed.
    """
    store = _secrets_store(secrets)
    provider = _validate_provider(request.provider)
    aid = _validate_asset_id(provider, request.provider_asset_id)
    if not str(request.intended_use or "").strip():
        raise provider_schema_error(
            "intended_use is required",
            location={"intended_use": request.intended_use},
        )

    provider_notice = PROVIDERS[provider].license_notice
    notice = provider_notice(aid) if provider_notice else None
    root = settings.project_dir(request.project_id)  # validates project id
    if not root.exists():
        raise provider_not_found(
            f"Project {request.project_id} not found",
            location={"project_id": request.project_id},
        )
    try:
        load_project(settings, request.project_id)
    except FileNotFoundError:
        raise provider_not_found(
            f"Project {request.project_id} not found",
            location={"project_id": request.project_id},
        ) from None

    candidate = None if PROVIDERS[provider].local_catalog else _load_item(settings, provider, aid)
    if candidate is None or not candidate.download_options:
        # Search may intentionally return metadata without file URLs (Internet
        # Archive search does); resolve fetches the item's file list.
        data = resolve(settings, provider, aid, store)
        try:
            candidate = AssetCandidate.model_validate(data)
        except ValidationError:
            raise provider_media_error(
                "Resolved candidate failed schema validation",
                provider=provider,
            ) from None
    if candidate.provider != provider or candidate.provider_asset_id != aid:
        raise provider_media_error(
            "Resolved candidate does not match the requested provider asset",
            provider=provider,
        )

    policy = LicensePolicy(
        allowed_statuses={"ALLOWED"},
        allow_review_required=bool(request.allow_review_required),
    )
    decision = approve(candidate, policy)
    if not decision["approved"]:
        raise provider_policy_error(
            f"Acquisition refused: {decision['reason']}",
            provider=provider,
            details={
                "license_status": decision["license_status"],
                "reason": decision["reason"],
            },
            suggestions=[
                {
                    "hint": "Use an ALLOWED asset, or explicitly accept review-required terms."
                }
            ],
        )

    options = _allowed_options(candidate)
    if not options:
        raise provider_unsupported(
            "Provider returned no downloadable URL on its allow-listed hosts",
            provider=provider,
            suggestions=[{"hint": "Choose another candidate from the search results."}],
        )
    if existing := _existing_import(settings, request, candidate, options):
        return existing
    acq = _read_acquisition(settings, request.project_id)
    cap = int(acq.get("cap_bytes") or DEFAULT_QUOTA_BYTES)
    used = _bytes_used(acq, get_assets_manifest(settings, request.project_id))
    remaining = max(0, cap - used)
    if remaining <= 0:
        raise provider_policy_error(
            "Project acquisition quota is exhausted",
            location={"project_id": request.project_id},
            details={"used_bytes": used, "cap_bytes": cap},
        )
    max_bytes = remaining
    if int(request.max_bytes or 0) > 0:
        max_bytes = min(max_bytes, int(request.max_bytes))
    # Align with ingest_local's per-file cap so we fail before downloading.
    max_bytes = min(max_bytes, int(settings.max_file_mb) * 1024 * 1024)
    if candidate.media_type == "model_3d":
        max_bytes = min(max_bytes, MAX_MODEL_BYTES)
    if max_bytes <= 0:
        raise provider_policy_error(
            "No acquisition byte budget remains",
            location={"project_id": request.project_id},
        )

    option = _choose_option(options, int(request.preferred_width or 0), max_bytes)
    status, headers, body, _final_url = safe_fetch(
        str(option.get("url") or ""),
        allowed_hosts=PROVIDERS[provider].adapter.DOWNLOAD_HOSTS,
        headers={"Accept": "*/*"},
        max_bytes=max_bytes,
        timeout=60,
    )
    if status == 429:
        raise provider_policy_error(
            "Provider download rate limit reached",
            provider=provider,
            details=rate_limit_from_headers(status, headers),
        )
    if status in (401, 403):
        raise provider_policy_error(
            "Provider refused the download request",
            provider=provider,
            details={"status": status},
        )
    if status == 404:
        raise provider_not_found(
            "Provider download URL is no longer available",
            provider=provider,
            details={"status": status},
        )
    if status != 200:
        raise provider_media_error(
            f"Provider returned HTTP {status} for the download",
            provider=provider,
            details={"status": status},
        )
    if len(body) > max_bytes:
        raise provider_policy_error(
            f"Downloaded payload exceeds max_bytes={max_bytes}",
            details={"max_bytes": max_bytes, "bytes": len(body)},
        )
    if len(body) < MIN_DOWNLOAD_BYTES:
        raise provider_media_error(
            "Downloaded payload is empty or too small",
            details={"bytes": len(body)},
        )

    from hashlib import sha256

    digest = sha256(body).hexdigest()
    pinned = str(option.get("sha256") or "")
    if pinned and digest != pinned:
        raise provider_media_error("Downloaded asset does not match its published checksum",
                                   provider=provider)
    content_type = _clean_mime(headers.get("content-type", ""))
    option_mime = _clean_mime(option.get("mime", ""))
    mime = (
        content_type
        if content_type and content_type != "application/octet-stream"
        else (option_mime or _default_mime(candidate.media_type))
    )
    if candidate.media_type == "font":
        mime = "font/otf" if body.startswith(b"OTTO") else "font/ttf"
    elif candidate.media_type == "model_3d":
        mime = GLB_MIME
    staging = _staging_path(settings, request.project_id, mime, candidate.media_type)
    approved_at = _now_iso()
    try:
        staging.write_bytes(body)
        if staging.stat().st_size != len(body):
            raise provider_media_error("Staging write was incomplete")
        verified = _verify_media(
            settings,
            staging,
            candidate.media_type,
            content_type or option_mime,
            body,
        )
        if candidate.media_type == "image" and verified.get("mime"):
            mime = str(verified["mime"])
        record = AcquisitionRecord(
            provider=provider,
            provider_asset_id=aid,
            page_url=candidate.page_url,
            creator=candidate.creator,
            license_id=candidate.license_id,
            license_url=candidate.license_url,
            license_status=candidate.license_status,
            attribution_required=candidate.attribution_required,
            attribution_text=candidate.attribution_text,
            intended_use=str(request.intended_use),
            approved_by="agent",
            approved_at=approved_at,
            downloaded_at=_now_iso(),
            sha256=digest,
            bytes=len(body),
            mime=mime,
            asset_id="",
            source_metadata={**candidate.source_metadata,
                             **({"download_url": str(option["url"])} if pinned else {})},
            asset_role=candidate.asset_role,
        )

        with _project_lock_typed(settings, request.project_id):
            if existing := _existing_import(settings, request, candidate, options):
                return existing
            acq2 = _read_acquisition(settings, request.project_id)
            cap2 = int(acq2.get("cap_bytes") or DEFAULT_QUOTA_BYTES)
            used2 = _bytes_used(acq2, get_assets_manifest(settings, request.project_id))
            if used2 + len(body) > cap2:
                raise provider_policy_error(
                    "Project acquisition quota would be exceeded",
                    location={"project_id": request.project_id},
                    details={"used_bytes": used2, "cap_bytes": cap2, "bytes": len(body)},
                )
            if int(request.max_bytes or 0) > 0 and len(body) > int(request.max_bytes):
                raise provider_policy_error(
                    f"Downloaded payload exceeds request max_bytes={request.max_bytes}",
                    details={"max_bytes": int(request.max_bytes), "bytes": len(body)},
                )

            meta = ingest_local(settings, request.project_id, staging, mode="copy",
                                verified=VerifiedProviderImport(
                                    media_type=candidate.media_type, record=record,
                                    metadata=verified, license_notice=notice))
            record = AcquisitionRecord.model_validate(meta["provenance"])

            acq2["total_bytes"] = used2 + len(body)
            acq2["cap_bytes"] = cap2
            records = acq2.get("records")
            if not isinstance(records, list):
                records = []
            records.append(record.model_dump())
            acq2["records"] = records
            acq2["updated_at"] = _now_iso()
            write_json(_acquisition_path(settings, request.project_id), acq2)

        return record
    finally:
        try:
            staging.unlink(missing_ok=True)
        except OSError:
            pass


def status(settings: Settings, project_id: str) -> dict[str, Any]:
    """Quota + provenance records, sourced from the project manifest."""
    root = settings.project_dir(project_id)  # validates project id
    if not root.exists():
        raise provider_not_found(
            f"Project {project_id} not found",
            location={"project_id": project_id},
        )
    acq = _read_acquisition(settings, project_id)
    cap = int(acq.get("cap_bytes") or DEFAULT_QUOTA_BYTES)
    assets = get_assets_manifest(settings, project_id)

    records: list[dict[str, Any]] = []
    for asset_id, info in assets.items():
        if not isinstance(info, dict):
            continue
        provenance = info.get("provenance")
        if not isinstance(provenance, dict) or not provenance.get("provider"):
            continue
        record = dict(provenance)
        record.setdefault("asset_id", asset_id)
        records.append(_sanitize(record))

    used = _bytes_used(acq, assets)
    remaining = max(0, cap - used)
    return {
        "project_id": project_id,
        "quota": {
            "used_bytes": used,
            "cap_bytes": cap,
            "remaining_bytes": remaining,
        },
        # Convenience aliases: same numbers, no secret material.
        "used_bytes": used,
        "cap_bytes": cap,
        "remaining_bytes": remaining,
        "records": records,
        "count": len(records),
    }


__all__ = [
    "DEFAULT_QUOTA_BYTES",
    "acquire",
    "approve",
    "catalog",
    "resolve",
    "search",
    "status",
]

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
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, wait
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
    MultiSearchResult,
    ProviderCapability,
    ProviderDiagnostic,
    SearchRequest,
    SearchResult,
    provider_media_error,
    provider_not_found,
    provider_policy_error,
    provider_reference_only,
    provider_schema_error,
    provider_unsupported,
    rate_limit_from_headers,
    restricted_cc_license,
)
from vidcraft.providers.http import safe_fetch, validate_download_url
from vidcraft.providers.query import plan_queries, provider_queries
from vidcraft.providers.ranking import (
    SUPPORTED_FILTER_KEYS,
    dedupe_candidates,
    filter_candidates,
    rank_candidates,
)
from vidcraft.providers.registry import PROVIDERS
from vidcraft.media.glb import GLB_MIME, MAX_MODEL_BYTES, inspect_glb
from vidcraft.settings import Settings, is_path_allowed
from vidcraft.storage.locks import project_lock
from vidcraft.storage.store import load_project, sha256_file, write_json

DEFAULT_QUOTA_BYTES = 2 * 1024**3
ITEM_TTL_SEC = 60 * 60
ITEM_MAX_ENTRIES = 4096
MIN_DOWNLOAD_BYTES = 16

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
            category=spec.category, capabilities=spec.capabilities(),
            requires_project=spec.requires_project,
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


def _rank_candidates(
    request: SearchRequest, candidates: list[AssetCandidate]
) -> tuple[list[AssetCandidate], list[str]]:
    """Backward-compatible wrapper around the deterministic ranking module."""
    return rank_candidates(request, candidates)


def _item_path(settings: Settings, provider: str, aid: str) -> Path:
    name = _validate_provider(provider)
    aid = _validate_asset_id(name, aid)
    return settings.shared_cache_dir / "providers" / "items" / name / f"{aid}.json"


def _write_item(settings: Settings, candidate: AssetCandidate) -> None:
    """Best-effort local item cache.  Search must not fail on cache issues."""
    if candidate.reference_only:
        return
    spec = PROVIDERS.get(candidate.provider)
    if spec is not None and spec.reference_only:
        return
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
        # Do not retain stale provider metadata (and any download URLs) past
        # its TTL; a later resolve re-fetches from the provider.
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        return None
    return candidate


# ---------------------------------------------------------------------------
# Public service API
# ---------------------------------------------------------------------------


_ROLE_MEDIA = {
    "sound_effect": "audio", "music": "audio", "video_effect": "video",
    "footage": "video", "font": "font",
    "model_3d": "model_3d",
}


def _coerce_media(request: SearchRequest) -> SearchRequest:
    media = _ROLE_MEDIA.get(request.asset_role, request.media_type.strip().lower())
    return request.model_copy(update={"media_type": media})


def _cache_params(request: SearchRequest) -> dict[str, Any]:
    """Cache-key parameters; empty Phase 4 fields are omitted to preserve keys."""
    params = request.model_dump(exclude={"query", "provider"})
    for key in ("providers", "project_id", "query_variants", "intent"):
        if not params.get(key):
            params.pop(key, None)
    if not params.get("filters"):
        params.pop("filters", None)
    return params


def _base_report(provider: str, count: int) -> dict[str, Any]:
    return {
        "provider": provider,
        "input": count,
        "kept": count,
        "filters_applied": [],
        "dropped": {},
        "unknown_metadata": {},
    }


def _local_report(provider: str, res: SearchResult) -> dict[str, Any]:
    report = _base_report(provider, len(res.candidates))
    raw = res.filter_report if isinstance(res.filter_report, dict) else {}
    if raw:
        report["filters_applied"] = list(raw.get("applied") or raw.get("filters_applied") or [])
        report["dropped"] = dict(raw.get("dropped") or {})
        report["unknown_metadata"] = dict(
            raw.get("unknown") or raw.get("unknown_metadata") or {})
        if raw.get("ignored_filters"):
            report["ignored_filters"] = list(raw.get("ignored_filters") or [])
    return report


def _search_one(
    settings: Settings,
    request: SearchRequest,
    provider: str,
    store: Any,
    *,
    enforce_filters: bool = False,
) -> tuple[SearchResult, dict[str, Any]]:
    spec = PROVIDERS[provider]
    key = _get_key(store, provider)
    if spec.local_catalog:
        res = spec.adapter.search(settings, request, key)
        return res, _local_report(provider, res)
    if spec.reference_only:
        queries = provider_queries(request, provider) or [request.query]
        merged: list[AssetCandidate] = []
        seen: set[tuple[str, str]] = set()
        ref_warnings: list[str] = []
        ref_diagnostics: list[dict[str, Any]] = []
        next_token = ""
        total = 0
        rate_limit: dict[str, Any] = {"limited": False}
        page = request.page
        per_page = request.limit
        for index, query in enumerate(queries):
            sub_request = request if query == request.query else request.model_copy(
                update={"query": query})
            sub = spec.adapter.search(settings, sub_request, key)
            for candidate in sub.candidates:
                clean = candidate.model_copy(update={
                    "reference_only": True,
                    "acquisition_eligible": False,
                    "download_options": [],
                    "preview_url": "",
                    "thumbnail_url": "",
                })
                id_key = (clean.provider, clean.provider_asset_id)
                if id_key in seen:
                    continue
                seen.add(id_key)
                merged.append(clean)
            ref_warnings.extend(sub.warnings)
            ref_diagnostics.extend(sub.diagnostics)
            if index == 0:
                next_token = sub.next_page_token
                total = sub.total_results
                rate_limit = sub.rate_limit
                page = sub.page
                per_page = sub.per_page
        if not merged:
            ref_warnings.append(f"No {provider} reference videos matched the query.")
        ref_warnings.append(
            "Reference-only results: metadata for human review; media download, "
            "clipping or reuse is not permitted."
        )
        res = SearchResult(
            provider=provider,
            query=request.query,
            candidates=merged[:request.limit],
            page=page,
            per_page=per_page,
            total_results=total,
            rate_limit=rate_limit,
            cached=False,
            warnings=list(dict.fromkeys(ref_warnings)),
            reference_only=True,
            queries_used=queries,
            diagnostics=ref_diagnostics,
            next_page_token=next_token,
        )
        report = _base_report(provider, len(merged))
        report["filtered"] = "reference_only_preserved_order"
        return res, report

    queries = provider_queries(request, provider) or [request.query]
    cache = ProviderCache(settings)
    params = _cache_params(request)
    single = len(queries) == 1
    ckey = cache_key(provider, request.query, params)
    if single:
        cached = cache.get(ckey)
        if cached is not None:
            try:
                cached_res = SearchResult.model_validate(cached)
            except ValidationError:
                cached_res = None
            if cached_res is not None:
                cached_res.cached = True
                cached_res.queries_used = queries
                for candidate in cached_res.candidates:
                    try:
                        _write_item(settings, candidate)
                    except OSError:
                        pass
                report = _base_report(provider, len(cached_res.candidates))
                report["cached"] = True
                return cached_res, report

    base: SearchResult | None = None
    merged_candidates: list[AssetCandidate] = []
    seen_ids: set[tuple[str, str]] = set()
    warnings: list[str] = []
    diagnostics: list[dict[str, Any]] = []
    for index, query in enumerate(queries):
        sub_request = request if query == request.query else request.model_copy(
            update={"query": query})
        sub = spec.adapter.search(settings, sub_request, key)
        if index == 0:
            base = sub
        warnings.extend(sub.warnings)
        diagnostics.extend(sub.diagnostics)
        for candidate in sub.candidates:
            id_key = (candidate.provider, candidate.provider_asset_id)
            if id_key in seen_ids:
                continue
            seen_ids.add(id_key)
            merged_candidates.append(candidate)
    assert base is not None
    result = base.model_copy(update={
        "query": request.query,
        "candidates": merged_candidates,
        "warnings": list(dict.fromkeys(warnings)),
        "queries_used": queries,
        "diagnostics": diagnostics,
        "cached": False,
    })
    report = _base_report(provider, len(result.candidates))
    if enforce_filters:
        kept, filter_warnings, report, unsupported = filter_candidates(
            request, result.candidates, provider=provider)
        result.candidates = kept
        result.warnings = list(result.warnings) + filter_warnings
        result.unsupported_filters = unsupported
    ranked, rank_warnings = _rank_candidates(request, result.candidates)
    result.candidates = ranked
    result.warnings = list(dict.fromkeys(list(result.warnings) + rank_warnings))

    for candidate in ranked:
        try:
            _write_item(settings, candidate)
        except OSError:
            pass

    if single and not result.rate_limit.get("limited"):
        try:
            cache.put(ckey, _sanitize(result.model_dump()))
        except (OSError, TypeError, ValueError):
            pass
    report["kept"] = len(result.candidates)
    return result, report


def search(
    settings: Settings, request: SearchRequest, secrets: Any | None = None
) -> dict[str, Any]:
    """Search one provider, rank deterministically, and cache the result."""
    if len(str(request.query or "")) > 1024:
        raise provider_schema_error(
            "Search query is too long (max 1024 characters)",
            location={"query": "too long"},
        )
    request = _coerce_media(request)
    store = _secrets_store(secrets)
    provider = _resolve_provider_name(request, store)
    if request.media_type not in PROVIDERS[provider].media:
        raise provider_unsupported(
            f"{provider} does not support {request.media_type} search", provider=provider,
            suggestions=[{"provider": name} for name, spec in PROVIDERS.items()
                         if request.media_type in spec.media])
    res, _report = _search_one(
        settings, request, provider, store,
        enforce_filters=bool(request.filters),
    )
    return _sanitize(res.model_dump())


def multi_search(
    settings: Settings, request: SearchRequest, secrets: Any | None = None
) -> dict[str, Any]:
    """Bounded multi-provider discovery with partial failure diagnostics.

    Reference-only providers (YouTube) stay in ``reference_candidates`` and
    are never cross-ranked with acquisition/local candidates.
    """
    from vidcraft.domain.errors import scrub_secrets

    if len(str(request.query or "")) > 1024:
        raise provider_schema_error(
            "Search query is too long (max 1024 characters)",
            location={"query": "too long"},
        )
    request = _coerce_media(request)
    store = _secrets_store(secrets)
    filters = request.filters if isinstance(request.filters, dict) else {}
    requested: list[str] = []
    for raw in request.providers or []:
        name = str(raw or "").strip().lower()
        if name and name not in requested:
            requested.append(name)
    if request.providers and str(request.provider or "").strip():
        raise provider_schema_error(
            "Use either provider (single source) or providers (multi-source), not both",
            location={"provider": request.provider, "providers": list(request.providers)},
        )
    if not requested and request.provider:
        name = str(request.provider).strip().lower()
        if name:
            requested = [name]
    if not requested:
        raise provider_schema_error(
            "providers is required for multi-provider search",
            location={"providers": []},
        )
    if len(requested) > 8:
        raise provider_schema_error(
            "At most 8 providers may be searched at once",
            location={"providers": requested},
        )

    queries_used: list[str] = list(plan_queries(request))
    diagnostics: list[ProviderDiagnostic] = []
    valid_names: list[str] = []
    providers_failed: list[str] = []
    for name in requested:
        if name not in PROVIDERS:
            providers_failed.append(name)
            diagnostics.append(ProviderDiagnostic(
                provider=name, code="UNSUPPORTED",
                message="Unsupported asset provider",
                details={"supported": sorted(PROVIDERS)},
            ))
            continue
        spec = PROVIDERS[name]
        if request.media_type not in spec.media:
            providers_failed.append(name)
            diagnostics.append(ProviderDiagnostic(
                provider=name, code="UNSUPPORTED",
                message=f"{name} does not support {request.media_type} search",
            ))
            continue
        scope = str(filters.get("scope") or "project").strip().lower()
        if spec.requires_project and not request.project_id and scope != "workspace":
            providers_failed.append(name)
            diagnostics.append(ProviderDiagnostic(
                provider=name, code="SCHEMA",
                message=f"{name} search requires project_id (or filters.scope=workspace)",
                details={"field": "project_id"},
            ))
            continue
        if spec.keyed and not _configured_key(store, name):
            providers_failed.append(name)
            diagnostics.append(ProviderDiagnostic(
                provider=name, code="PROVIDER_NOT_CONFIGURED",
                message=f"{name} API key is not configured",
                details={"provider": name},
            ))
            continue
        valid_names.append(name)

    raw_workers = filters.get("max_workers", 4)
    try:
        max_workers = max(1, min(8, int(raw_workers or 4)))
    except (TypeError, ValueError):
        max_workers = 4
    raw_timeout = filters.get("provider_timeout_sec", 20.0)
    try:
        timeout = max(0.05, min(120.0, float(raw_timeout or 20.0)))
    except (TypeError, ValueError):
        timeout = 20.0

    results: dict[str, tuple[SearchResult, dict[str, Any]]] = {}
    errors_by_provider: dict[str, ProviderDiagnostic] = {}
    executor = ThreadPoolExecutor(
        max_workers=max(1, min(max_workers, len(valid_names)))
    ) if valid_names else None
    futures = {}
    try:
        if executor is not None:
            for name in valid_names:
                futures[name] = executor.submit(
                    _search_one, settings, request, name, store, enforce_filters=True)
            done, pending = wait(futures.values(), timeout=timeout)
            for name in valid_names:
                future = futures[name]
                if future in pending:
                    future.cancel()
                    errors_by_provider[name] = ProviderDiagnostic(
                        provider=name, code="PROVIDER_UNAVAILABLE",
                        message=f"{name} search timed out after {timeout:g}s",
                        details={"timeout_sec": timeout},
                    )
                    continue
                try:
                    results[name] = future.result()
                except DomainError as exc:
                    code = str(exc.payload.get("code") or "PROVIDER_UNAVAILABLE")
                    message = scrub_secrets(str(exc.payload.get("message") or "provider search failed"))
                    if code == "POLICY" and "not configured" in message.lower():
                        code = "PROVIDER_NOT_CONFIGURED"
                    errors_by_provider[name] = ProviderDiagnostic(
                        provider=name, code=code, message=message[:300],
                        recoverable=bool(exc.payload.get("recoverable", True)),
                        details=dict(exc.payload.get("details") or {}),
                    )
                except Exception as exc:  # noqa: BLE001 — isolate provider failures
                    detail = scrub_secrets(str(exc))[:160].strip()
                    errors_by_provider[name] = ProviderDiagnostic(
                        provider=name, code="PROVIDER_UNAVAILABLE",
                        message=(
                            f"{name} search failed ({type(exc).__name__}): {detail}"
                            if detail else f"{name} search failed ({type(exc).__name__})"
                        ),
                    )
    finally:
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)

    providers_succeeded: list[str] = []
    regular: list[AssetCandidate] = []
    reference: list[AssetCandidate] = []
    warnings: list[str] = []
    reports: list[dict[str, Any]] = []
    unsupported: set[str] = set()
    for name in requested:
        if name in errors_by_provider:
            if name not in providers_failed:
                providers_failed.append(name)
            diagnostics.append(errors_by_provider[name])
            continue
        if name not in results:
            continue
        res, report = results[name]
        providers_succeeded.append(name)
        reports.append(report)
        warnings.extend(res.warnings)
        unsupported.update(res.unsupported_filters)
        for d in res.diagnostics:
            if isinstance(d, dict):
                code = str(d.get("code") or "MEDIA")
                diagnostics.append(ProviderDiagnostic(
                    provider=name, code=code,
                    message=str(d.get("message") or "")[:300],
                    recoverable=bool(d.get("recoverable", True)),
                    details={k: v for k, v in d.items()
                             if k not in ("code", "message", "recoverable")},
                ))
        if res.rate_limit.get("limited"):
            diagnostics.append(ProviderDiagnostic(
                provider=name, code="RATE_LIMITED",
                message=f"{name} returned a rate-limit response",
                details=dict(res.rate_limit),
            ))
        queries_used.extend(q for q in res.queries_used if q and q not in queries_used)
        if PROVIDERS[name].reference_only:
            for candidate in res.candidates:
                reference.append(candidate.model_copy(update={
                    "reference_only": True,
                    "acquisition_eligible": False,
                    "download_options": [],
                    "preview_url": "",
                    "thumbnail_url": "",
                }))
        else:
            regular.extend(res.candidates)

    unknown_filters = [str(k) for k in filters if str(k) not in SUPPORTED_FILTER_KEYS]
    if unknown_filters:
        unsupported.update(unknown_filters)
        warnings.append(f"Ignored unsupported filter(s): {', '.join(sorted(unknown_filters))}")

    # Cross-provider ranking + deterministic dedupe only for eligible/local
    # candidates.  Reference-only candidates keep provider order and separate
    # presentation.
    rank_limit = min(200, max(int(request.limit) * 4, int(request.limit)))
    ranked_regular, rank_warnings = rank_candidates(
        request.model_copy(update={"limit": rank_limit}), regular, diversify=True)
    warnings.extend(rank_warnings)
    deduped_regular, suppressed_regular = dedupe_candidates(ranked_regular, prefer_local=True)
    deduped_regular = deduped_regular[:request.limit]
    deduped_reference, suppressed_reference = dedupe_candidates(reference)
    deduped_reference = deduped_reference[:request.limit]
    if deduped_reference:
        warnings.append(
            "Reference-only results are listed separately for human review; "
            "they are not downloadable assets and are not cross-ranked with eligible media."
        )
    if suppressed_regular or suppressed_reference:
        warnings.append(
            f"Suppressed {suppressed_regular + suppressed_reference} duplicate candidate(s)."
        )
    if not deduped_regular and not deduped_reference and not providers_failed:
        warnings.append("NO_MATCHES: No candidates matched the query and filters.")
    for diag in diagnostics:
        if diag.provider in providers_failed or diag.code in (
                "QUOTA_EXCEEDED", "RATE_LIMITED", "REFERENCE_ONLY"):
            warnings.append(f"{diag.provider}: {diag.code}: {diag.message[:160]}")

    result = MultiSearchResult(
        query=request.query,
        queries_used=list(dict.fromkeys(q for q in queries_used if q)),
        providers_requested=requested,
        providers_succeeded=providers_succeeded,
        providers_failed=providers_failed,
        candidates=deduped_regular,
        reference_candidates=deduped_reference,
        diagnostics=diagnostics,
        warnings=list(dict.fromkeys(w for w in warnings if w)),
        filters=dict(filters),
        filter_report=reports,
        unsupported_filters=sorted(unsupported),
        duplicates_suppressed=suppressed_regular + suppressed_reference,
        page=request.page,
        limit=request.limit,
        cached=False,
    )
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
    spec = PROVIDERS[name]
    if spec.reference_only or candidate.reference_only:
        candidate = candidate.model_copy(update={
            "reference_only": True,
            "acquisition_eligible": False,
            "download_options": [],
            "preview_url": "",
            "thumbnail_url": "",
        })
        return _sanitize(candidate.model_dump())
    if spec.local_catalog:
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
    provider_name = str(data.get("provider") or "").strip().lower()
    spec = PROVIDERS.get(provider_name)
    if data.get("reference_only") or (spec is not None and spec.reference_only):
        return {"approved": False, "reason": "reference_only", "license_status": status}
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
    spec = PROVIDERS[provider]
    if spec.reference_only:
        raise provider_reference_only(
            f"{provider} is reference-only; media download or reuse is not permitted",
            provider=provider,
            location={"provider": provider, "provider_asset_id": aid},
            suggestions=[{
                "hint": "Review the reference and ingest an authorized local file "
                        "through asset_ingest if you have the rights."
            }],
        )
    if not spec.acquirable:
        raise provider_policy_error(
            f"{provider} does not support acquisition",
            provider=provider,
            suggestions=[{
                "hint": "Use the local project asset_id directly with timeline operations."
            }],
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
    if candidate.reference_only:
        raise provider_reference_only(
            f"{provider} candidate is reference-only and cannot be acquired",
            provider=provider,
            location={"provider": provider, "provider_asset_id": aid},
            suggestions=[{
                "hint": "Reference-only content cannot be downloaded by VidCraft; "
                        "use an authorized local file if you own the rights."
            }],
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

    chosen = _choose_option(options, int(request.preferred_width or 0), max_bytes)
    ordered_options = [chosen] + [o for o in options if o is not chosen]
    option = chosen
    status = 0
    headers: dict[str, str] = {}
    body = b""
    last_oversize: DomainError | None = None
    for attempt in ordered_options[:4]:
        try:
            status, headers, body, _final_url = safe_fetch(
                str(attempt.get("url") or ""),
                allowed_hosts=PROVIDERS[provider].adapter.DOWNLOAD_HOSTS,
                headers={"Accept": "*/*"},
                max_bytes=max_bytes,
                timeout=60,
            )
        except DomainError as exc:
            message = str(exc.payload.get("message") or "")
            if (
                exc.payload.get("code") == "POLICY"
                and "exceeds max_bytes" in message.lower()
                and attempt is not ordered_options[:4][-1]
            ):
                last_oversize = exc
                continue
            raise
        if status == 200 and len(body) > max_bytes:
            last_oversize = provider_policy_error(
                f"Downloaded payload exceeds max_bytes={max_bytes}",
                details={"max_bytes": max_bytes, "bytes": len(body)},
            )
            if attempt is not ordered_options[:4][-1]:
                continue
        option = attempt
        break
    else:
        if last_oversize is not None:
            raise last_oversize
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
    "multi_search",
    "resolve",
    "search",
    "status",
]

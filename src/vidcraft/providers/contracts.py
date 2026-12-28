"""Typed contracts for licensed asset discovery and acquisition.

These models are deliberately provider-agnostic.  A provider normalizes its
own JSON into ``AssetCandidate``; the service layer never trusts provider
metadata as instructions (master §17: prompts/descriptions are data).

Licensing is conservative by design: a provider that does not offer an
explicit, machine-verifiable permission for the intended use must normalize
to ``REVIEW_REQUIRED`` or ``UNKNOWN`` — never ``ALLOWED``.  ``ALLOWED`` is
reserved for assets whose license is both known and compatible.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from vidcraft.domain.errors import DomainError, err, scrub_secrets

LicenseStatus = Literal["ALLOWED", "REVIEW_REQUIRED", "DENIED", "UNKNOWN"]
MediaType = Literal["image", "video", "audio", "font", "model_3d"]
ProductionRole = Literal["", "sound_effect", "music", "video_effect", "footage", "font", "model_3d"]


def restricted_cc_license(text: str) -> bool:
    """Recognize noncommercial and no-derivatives terms before plain CC BY."""
    import re

    return bool(re.search(
        r"\bby(?:[-\s]+(?:sa|nc|nd))*[-\s]+(?:nc|nd)\b"
        r"|\bnon[-\s]?commercial\b|\bno[-\s]+derivatives\b",
        text, re.IGNORECASE))

#: Type alias kept for callers that want to say ``raise ProviderError``.
ProviderError = DomainError


class SearchRequest(BaseModel):
    """One provider search.  ``provider`` may be empty so the service can pick
    a configured default, but a direct provider call requires a real id."""

    query: str
    media_type: str = "video"
    asset_role: ProductionRole = ""
    provider: str = ""
    orientation: str = ""
    min_width: int = 0
    min_height: int = 0
    min_duration_sec: float = 0
    max_duration_sec: float = 0
    limit: int = Field(default=12, ge=1, le=50)
    page: int = Field(default=1, ge=1)
    intended_use: str = "personal_noncommercial"
    license_policy: dict[str, Any] = Field(default_factory=dict)
    # Phase 4 additive fields.  Empty/default values preserve the single
    # provider contract used by existing callers.
    providers: list[str] = Field(default_factory=list)
    project_id: str = ""
    filters: dict[str, Any] = Field(default_factory=dict)
    query_variants: list[str] = Field(default_factory=list)
    intent: dict[str, str] = Field(default_factory=dict)


class AssetCandidate(BaseModel):
    """Normalized provider result.  ``download_options`` contains *only* URLs
    returned by the provider; the acquisition layer re-validates every URL
    against the provider's download allow-list."""

    provider: str
    provider_asset_id: str
    title: str = ""
    media_type: MediaType
    asset_role: ProductionRole = ""
    creator: str = ""
    page_url: str = ""
    preview_url: str = ""
    thumbnail_url: str = ""
    width: int = 0
    height: int = 0
    duration_sec: float = 0
    license_id: str = ""
    license_url: str = ""
    license_status: LicenseStatus = "UNKNOWN"
    attribution_required: bool = False
    attribution_text: str = ""
    source_metadata: dict[str, Any] = Field(default_factory=dict)
    acquisition_eligible: bool = False
    ranking_signals: dict[str, Any] = Field(default_factory=dict)
    cached_at: float = 0
    download_options: list[dict[str, Any]] = Field(default_factory=list)
    # Phase 4 additive discovery metadata.  Reference-only results can never
    # be acquired; timed local results use project-compatible frame ranges.
    reference_only: bool = False
    start_ms: int = 0
    end_ms: int = 0
    start_frame: int = 0
    end_frame: int = 0
    match_type: str = ""
    relevance: float = 0.0
    reason: str = ""
    reasons: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class SearchResult(BaseModel):
    provider: str
    query: str
    candidates: list[AssetCandidate] = Field(default_factory=list)
    page: int = 1
    per_page: int = 0
    total_results: int = 0
    rate_limit: dict[str, Any] = Field(default_factory=dict)
    cached: bool = False
    warnings: list[str] = Field(default_factory=list)
    reference_only: bool = False
    queries_used: list[str] = Field(default_factory=list)
    unsupported_filters: list[str] = Field(default_factory=list)
    next_page_token: str = ""
    diagnostics: list[dict[str, Any]] = Field(default_factory=list)
    filter_report: dict[str, Any] = Field(default_factory=dict)


class ProviderCapability(BaseModel):
    provider: str
    media_types: list[MediaType]
    catalog_roles: list[ProductionRole]
    local_catalog: bool
    needs_api_key: bool
    configured: bool
    category: str = ""
    capabilities: dict[str, bool] = Field(default_factory=dict)
    requires_project: bool = False


class ProviderDiagnostic(BaseModel):
    """Secret-free per-provider failure/diagnostic for multi-provider search."""

    provider: str
    code: str
    message: str
    recoverable: bool = True
    details: dict[str, Any] = Field(default_factory=dict)


class MultiSearchResult(BaseModel):
    """Bounded multi-provider discovery result.

    ``candidates`` contains acquisition-capable / local results; reference-only
    results stay in ``reference_candidates`` and are never cross-ranked with
    them.  Provider failures are reported in ``diagnostics`` without failing
    the whole search.
    """

    query: str
    queries_used: list[str] = Field(default_factory=list)
    providers_requested: list[str] = Field(default_factory=list)
    providers_succeeded: list[str] = Field(default_factory=list)
    providers_failed: list[str] = Field(default_factory=list)
    candidates: list[AssetCandidate] = Field(default_factory=list)
    reference_candidates: list[AssetCandidate] = Field(default_factory=list)
    diagnostics: list[ProviderDiagnostic] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    filters: dict[str, Any] = Field(default_factory=dict)
    filter_report: list[dict[str, Any]] = Field(default_factory=list)
    unsupported_filters: list[str] = Field(default_factory=list)
    duplicates_suppressed: int = 0
    page: int = 1
    limit: int = 12
    cached: bool = False


class AcquireRequest(BaseModel):
    project_id: str
    provider: str
    provider_asset_id: str
    intended_use: str
    allow_review_required: bool = False
    preferred_width: int = 0
    max_bytes: int = 0


class AcquisitionRecord(BaseModel):
    provider: str
    provider_asset_id: str
    page_url: str = ""
    creator: str = ""
    license_id: str = ""
    license_url: str = ""
    license_status: LicenseStatus
    attribution_required: bool = False
    attribution_text: str = ""
    intended_use: str
    approved_by: str = "agent"
    approved_at: str
    downloaded_at: str
    sha256: str
    bytes: int
    mime: str = ""
    asset_id: str
    asset_role: ProductionRole = ""
    source_metadata: dict[str, Any] = Field(default_factory=dict)


class LicensePolicy(BaseModel):
    """Runtime approval policy.  Not necessarily persisted; defaults are the
    safest useful policy (only explicitly ALLOWED assets)."""

    allowed_statuses: set[str] = Field(default_factory=lambda: {"ALLOWED"})
    allow_review_required: bool = False


def rate_limit_from_headers(status: int, headers: dict[str, str]) -> dict[str, Any]:
    """Map an HTTP 429 (or any status) into a secret-free structured payload."""
    raw = headers.get("retry-after") or headers.get("Retry-After") or ""
    retry: int | None = None
    if str(raw).strip():
        try:
            retry = max(0, int(str(raw).strip()))
        except (TypeError, ValueError):
            retry = None
    return {
        "limited": int(status) == 429,
        "status": int(status),
        "retry_after_sec": retry,
    }


def _error(
    code: str,
    message: str,
    *,
    provider: str = "",
    location: dict[str, Any] | None = None,
    details: dict[str, Any] | None = None,
    suggestions: list[dict[str, Any]] | None = None,
) -> DomainError:
    loc: dict[str, Any] = {}
    if provider:
        loc["provider"] = provider
    if location:
        loc.update(location)
    return err(
        code,
        scrub_secrets(str(message)),
        location=loc,
        details=details or {},
        suggestions=suggestions or [],
    )


def provider_schema_error(message: str, **kw: Any) -> DomainError:
    return _error("SCHEMA", message, **kw)


def provider_not_found(message: str, **kw: Any) -> DomainError:
    return _error("NOT_FOUND", message, **kw)


def provider_policy_error(message: str, **kw: Any) -> DomainError:
    return _error("POLICY", message, **kw)


def provider_media_error(message: str, **kw: Any) -> DomainError:
    return _error("MEDIA", message, **kw)


def provider_unsupported(message: str, **kw: Any) -> DomainError:
    return _error("UNSUPPORTED", message, **kw)


def provider_not_configured(message: str, **kw: Any) -> DomainError:
    return _error("PROVIDER_NOT_CONFIGURED", message, **kw)


def provider_unavailable(message: str, **kw: Any) -> DomainError:
    return _error("PROVIDER_UNAVAILABLE", message, **kw)


def provider_quota_exceeded(message: str, **kw: Any) -> DomainError:
    return _error("QUOTA_EXCEEDED", message, **kw)


def provider_rate_limited(message: str, **kw: Any) -> DomainError:
    return _error("RATE_LIMITED", message, **kw)


def provider_reference_only(message: str, **kw: Any) -> DomainError:
    return _error("REFERENCE_ONLY", message, **kw)


def provider_unsupported_filter(message: str, **kw: Any) -> DomainError:
    return _error("UNSUPPORTED_FILTER", message, **kw)


__all__ = [
    "AcquireRequest",
    "AcquisitionRecord",
    "AssetCandidate",
    "LicensePolicy",
    "LicenseStatus",
    "MediaType",
    "MultiSearchResult",
    "ProviderCapability",
    "ProviderDiagnostic",
    "ProviderError",
    "SearchRequest",
    "SearchResult",
    "provider_media_error",
    "provider_not_configured",
    "provider_not_found",
    "provider_policy_error",
    "provider_quota_exceeded",
    "provider_rate_limited",
    "provider_reference_only",
    "provider_schema_error",
    "provider_unsupported",
    "provider_unsupported_filter",
    "provider_unavailable",
    "rate_limit_from_headers",
]

"""Licensed asset providers (Pexels/Pixabay) and the safe acquisition service.

Import ``vidcraft.providers.service`` explicitly when you need search/acquire;
the package root only exposes the typed contracts so importing it stays cheap
and does not create app-layer import cycles.
"""
from __future__ import annotations

from vidcraft.providers.contracts import (
    AcquireRequest,
    AcquisitionRecord,
    AssetCandidate,
    LicensePolicy,
    LicenseStatus,
    MediaType,
    ProviderError,
    SearchRequest,
    SearchResult,
)

__all__ = [
    "AcquireRequest",
    "AcquisitionRecord",
    "AssetCandidate",
    "LicensePolicy",
    "LicenseStatus",
    "MediaType",
    "ProviderError",
    "SearchRequest",
    "SearchResult",
]

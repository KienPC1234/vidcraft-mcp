"""Capabilities and routing metadata for licensed asset adapters."""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from vidcraft.providers import (
    google_fonts,
    internet_archive,
    khronos_models,
    local_library,
    nasa,
    openverse,
    pexels,
    pixabay,
    production_library,
    wikimedia,
    youtube,
)
from vidcraft.providers.contracts import AssetCandidate, MediaType, ProductionRole, SearchRequest, SearchResult
from vidcraft.settings import Settings


class Adapter(Protocol):
    DOWNLOAD_HOSTS: frozenset[str]

    def search(self, settings: Settings, request: SearchRequest, key: str) -> SearchResult: ...
    def resolve(self, settings: Settings, provider_asset_id: str, key: str) -> AssetCandidate: ...


@dataclass(frozen=True)
class Provider:
    adapter: Adapter
    media: frozenset[MediaType]
    ids: re.Pattern[str]
    keyed: bool = False
    local_catalog: bool = False
    license_notice: Callable[[str], str | None] | None = None
    roles: frozenset[ProductionRole] = frozenset()
    default_for: frozenset[MediaType] = frozenset()
    default_for_roles: bool = False
    category: str = "OPEN_MEDIA"
    reference_only: bool = False
    acquirable: bool = True
    requires_project: bool = False
    pagination: bool = True
    preview: bool = True

    def capabilities(self) -> dict[str, bool]:
        supports_download = bool(self.adapter.DOWNLOAD_HOSTS)
        return {
            "search": True,
            "resolve": True,
            "preview": bool(self.preview and not self.reference_only),
            "acquire": bool(
                self.acquirable and not self.reference_only and supports_download
            ),
            "reference_only": bool(self.reference_only),
            "local_search": self.category == "LOCAL_LIBRARY",
            "pagination": bool(self.pagination),
            "offline": bool(self.local_catalog),
            "requires_project": bool(self.requires_project),
        }


_numeric = re.compile(r"[0-9]{1,20}")
_slug = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_local_id = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,190}")
_visual: frozenset[MediaType] = frozenset({"image", "video"})
_av: frozenset[MediaType] = frozenset({"image", "video", "audio"})
# Default candidates are tried in registry order. An explicitly named
# provider is still selected even if its media or credentials later refuse.
# Reference-only providers (YouTube) and the local-library adapter are never
# chosen as automatic defaults.
PROVIDERS = {
    "pexels": Provider(pexels, _visual, _numeric, keyed=True, default_for=_visual,
                       category="STOCK_MEDIA"),
    "pixabay": Provider(pixabay, _visual, _numeric, keyed=True, default_for=_visual,
                        category="STOCK_MEDIA"),
    "wikimedia": Provider(wikimedia, _av, _numeric, category="OPEN_MEDIA"),
    "internet_archive": Provider(internet_archive, _av, _slug,
                                 default_for=frozenset({"video", "audio"}),
                                 category="OPEN_MEDIA"),
    "openverse": Provider(openverse, frozenset({"image", "audio"}),
                          re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{7,127}"),
                          default_for=frozenset({"image"}), category="OPEN_MEDIA"),
    "production_library": Provider(production_library, frozenset({"audio", "video", "font"}),
                                   _slug, local_catalog=True,
                                   license_notice=production_library.license_notice,
                                   roles=frozenset({"sound_effect", "music", "video_effect", "font"}),
                                   default_for=frozenset({"font"}), default_for_roles=True,
                                   category="CURATED_CATALOG", pagination=False),
    google_fonts.PROVIDER: Provider(
        google_fonts, frozenset({"font"}), google_fonts.ASSET_ID, local_catalog=True,
        license_notice=google_fonts.license_notice, roles=frozenset({"font"}),
        category="CURATED_CATALOG", pagination=False,
    ),
    khronos_models.PROVIDER: Provider(
        khronos_models, frozenset({"model_3d"}), _slug, local_catalog=True,
        roles=frozenset({"model_3d"}), default_for=frozenset({"model_3d"}),
        category="CURATED_CATALOG", pagination=False,
    ),
    "nasa": Provider(nasa, _visual, _slug, category="SCIENTIFIC_MEDIA"),
    "local_library": Provider(
        local_library, _av, _local_id, local_catalog=True,
        roles=frozenset({"footage"}), category="LOCAL_LIBRARY",
        acquirable=False, requires_project=True, pagination=False, preview=False,
    ),
    youtube.PROVIDER: Provider(
        youtube, frozenset({"video"}), youtube.ID_RE, keyed=True,
        category="REFERENCE_ONLY", reference_only=True, acquirable=False,
    ),
}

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
    openverse,
    pexels,
    pixabay,
    production_library,
    wikimedia,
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


_numeric = re.compile(r"[0-9]{1,20}")
_slug = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_visual: frozenset[MediaType] = frozenset({"image", "video"})
_av: frozenset[MediaType] = frozenset({"image", "video", "audio"})
# Default candidates are tried in registry order. An explicitly named
# provider is still selected even if its media or credentials later refuse.
PROVIDERS = {
    "pexels": Provider(pexels, _visual, _numeric, keyed=True, default_for=_visual),
    "pixabay": Provider(pixabay, _visual, _numeric, keyed=True, default_for=_visual),
    "wikimedia": Provider(wikimedia, _av, _numeric),
    "internet_archive": Provider(internet_archive, _av, _slug,
                                 default_for=frozenset({"video", "audio"})),
    "openverse": Provider(openverse, frozenset({"image", "audio"}),
                          re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{7,127}"),
                          default_for=frozenset({"image"})),
    "production_library": Provider(production_library, frozenset({"audio", "video", "font"}),
                                   _slug, local_catalog=True,
                                   license_notice=production_library.license_notice,
                                   roles=frozenset({"sound_effect", "music", "video_effect", "font"}),
                                   default_for=frozenset({"font"}), default_for_roles=True),
    google_fonts.PROVIDER: Provider(
        google_fonts, frozenset({"font"}), google_fonts.ASSET_ID, local_catalog=True,
        license_notice=google_fonts.license_notice, roles=frozenset({"font"}),
    ),
    khronos_models.PROVIDER: Provider(
        khronos_models, frozenset({"model_3d"}), _slug, local_catalog=True,
        roles=frozenset({"model_3d"}), default_for=frozenset({"model_3d"}),
    ),
}

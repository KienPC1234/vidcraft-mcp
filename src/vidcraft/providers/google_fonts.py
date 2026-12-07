"""Offline index of verified OFL fonts from a pinned Google Fonts revision."""
from __future__ import annotations

import re
from functools import lru_cache
from importlib.resources import files
from urllib.parse import quote

from pydantic import BaseModel, Field

from vidcraft.providers.contracts import (
    AssetCandidate,
    SearchRequest,
    SearchResult,
    provider_not_found,
)
from vidcraft.settings import Settings

PROVIDER = "google_fonts"
DOWNLOAD_HOSTS = frozenset({"raw.githubusercontent.com"})
ASSET_ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_SHA256 = r"^[0-9a-f]{64}$"


class Font(BaseModel, frozen=True):
    id: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=128)
    folder: str = Field(pattern=r"^[a-z0-9]+$")
    file: str = Field(pattern=r"^[A-Za-z0-9_.,\[\]-]+\.ttf$")
    family: str
    creator: str
    category: str
    subsets: tuple[str, ...]
    bytes: int = Field(gt=0)
    sha256: str = Field(pattern=_SHA256)

    def candidate(self, revision: str) -> AssetCandidate:
        upstream = f"google/fonts/{revision}/ofl/{self.folder}"
        source = f"https://github.com/google/fonts/blob/{revision}/ofl/{self.folder}"
        return AssetCandidate(
            provider=PROVIDER, provider_asset_id=self.id, title=self.family,
            media_type="font", asset_role="font", creator=self.creator,
            page_url=f"{source}/METADATA.pb", license_id="OFL-1.1",
            license_url=f"{source}/OFL.txt", license_status="ALLOWED",
            acquisition_eligible=True,
            source_metadata={"category": self.category, "subsets": list(self.subsets),
                             "variable": "[" in self.file, "revision": revision},
            download_options=[{
                "url": f"https://raw.githubusercontent.com/{upstream}/{quote(self.file)}",
                "mime": "font/ttf", "size_bytes": self.bytes, "sha256": self.sha256,
            }],
        )


class Catalog(BaseModel, frozen=True):
    revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    fonts: tuple[Font, ...]


@lru_cache(maxsize=1)
def _catalog() -> tuple[str, dict[str, Font]]:
    resource = files(__package__).joinpath("google_fonts_catalog.json")
    catalog = Catalog.model_validate_json(resource.read_text(encoding="utf-8"))
    return catalog.revision, {font.id: font for font in catalog.fonts}


def search(settings: Settings, request: SearchRequest, key: str) -> SearchResult:
    revision, fonts = _catalog()
    terms = request.query.casefold().split()
    matches = []
    for font in fonts.values():
        text = " ".join((font.id, font.family, font.creator, font.category,
                         *font.subsets)).casefold()
        if all(term in text for term in terms):
            matches.append(font)
    offset = (request.page - 1) * request.limit
    return SearchResult(
        provider=PROVIDER, query=request.query, page=request.page,
        per_page=request.limit, total_results=len(matches),
        candidates=[font.candidate(revision) for font in matches[offset:offset + request.limit]],
    )


def resolve(settings: Settings, provider_asset_id: str, key: str) -> AssetCandidate:
    revision, fonts = _catalog()
    if (font := fonts.get(provider_asset_id)) is None:
        raise provider_not_found("Font is missing from the pinned Google Fonts catalog",
                                 provider=PROVIDER)
    return font.candidate(revision)


def license_notice(asset_id: str) -> str | None:
    if asset_id not in _catalog()[1]:
        return None
    return files(__package__).joinpath(
        "notices", PROVIDER, f"{asset_id}.OFL.txt",
    ).read_text(encoding="utf-8")

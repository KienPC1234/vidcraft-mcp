"""Small, curated catalog of pinned open media and fonts.

Search is local. The shared acquisition service downloads and verifies the
exact catalog bytes from the original publisher before importing them.
"""
from __future__ import annotations

from importlib.resources import files
from urllib.parse import quote

from pydantic import BaseModel

from vidcraft.providers.contracts import (
    AssetCandidate,
    MediaType,
    ProductionRole,
    SearchRequest,
    SearchResult,
    provider_not_found,
)
from vidcraft.settings import Settings

PROVIDER = "production_library"
DOWNLOAD_HOSTS = frozenset({"upload.wikimedia.org", "archive.org", ".archive.org",
                           "raw.githubusercontent.com"})
_CC0 = "https://creativecommons.org/publicdomain/zero/1.0/"
_COMMONS = "https://commons.wikimedia.org/wiki/File:"
_UPLOAD = "https://upload.wikimedia.org/wikipedia/commons/"
_FONTS_REVISION = "4662aa00aa3cbe69de11428b65ead922c2ab9683"


class Entry(BaseModel, frozen=True):
    id: str
    title: str
    role: ProductionRole
    kind: MediaType
    creator: str
    page: str
    url: str
    mime: str
    sha256: str
    bytes: int
    tags: tuple[str, ...]
    width: int = 0
    height: int = 0
    duration: float = 0
    license: str = "CC0-1.0"
    license_url: str = _CC0

    def candidate(self) -> AssetCandidate:
        return AssetCandidate(
            provider=PROVIDER, provider_asset_id=self.id, title=self.title,
            media_type=self.kind, asset_role=self.role, creator=self.creator,
            page_url=self.page, width=self.width, height=self.height, duration_sec=self.duration,
            license_id=self.license, license_url=self.license_url,
            license_status="ALLOWED", acquisition_eligible=True,
            source_metadata={"tags": list(self.tags)},
            download_options=[{"url": self.url, "mime": self.mime,
                               "width": self.width, "height": self.height,
                               "size_bytes": self.bytes, "sha256": self.sha256}],
        )


def _font(slug: str, folder: str, family: str, file: str, creator: str,
          size: int, digest: str) -> Entry:
    upstream = f"ofl/{folder}"
    github = f"https://github.com/google/fonts/blob/{_FONTS_REVISION}/{upstream}"
    return Entry(id=slug, title=family, role="font", kind="font", creator=creator,
                 page=f"{github}/METADATA.pb", license="OFL-1.1",
                 license_url=f"{github}/OFL.txt", mime="font/ttf",
                 url=f"https://raw.githubusercontent.com/google/fonts/{_FONTS_REVISION}/{upstream}/{quote(file)}",
                 bytes=size, sha256=digest, tags=("caption", "subtitle", "sans", "vietnamese"))


_CATALOG = {entry.id: entry for entry in (
    Entry(id="clicker", title="Clicker sound", role="sound_effect", kind="audio", creator="Maddy",
          page=f"{_COMMONS}Clicker_sound.ogg", url=f"{_UPLOAD}b/bd/Clicker_sound.ogg",
          mime="audio/ogg", duration=2.32, bytes=54475,
          sha256="109abfa5f24bd0b37c96398baa79956d2f3ed64fa110dc5845151c7ade49fb47",
          tags=("click", "pop", "ui", "sfx")),
    Entry(id="bright-bgm", title="WinAAA Bright background music", role="music", kind="audio",
          creator="WinAAA", page="https://archive.org/details/winaaa-bgm-cc0",
          url="https://archive.org/download/winaaa-bgm-cc0/winaaa_bgm_bright_v1.mp3",
          mime="audio/mpeg", duration=132.414, bytes=1859835,
          sha256="457d93630934ea04acb698e247ca8c3d8f5a0bc86030330257521be63dc16bba",
          tags=("background", "music", "instrumental", "bright", "loop")),
    Entry(id="light-speckles", title="Incoherent sum of speckles", role="video_effect", kind="video",
          creator="Jacopo Bertolotti", page=f"{_COMMONS}Incoherent_sum_of_speckles.webm",
          url=f"{_UPLOAD}c/c3/Incoherent_sum_of_speckles.webm",
          mime="video/webm", width=480, height=534, duration=12.534, bytes=200047,
          sha256="951d5cf71efbdcb0930bd9b840fc05d039061760fe145f98079984bc34fde7a3",
          tags=("lights", "texture", "overlay", "speckles", "vfx")),
    Entry(id="particle-sphere", title="Particle-emitting sphere", role="video_effect", kind="video",
          creator="PantheraLeo1359531", page=f"{_COMMONS}Particle_emitting_sphere_4500p60_20220611.webm",
          url=f"{_UPLOAD}transcoded/9/99/Particle_emitting_sphere_4500p60_20220611.webm/"
              "Particle_emitting_sphere_4500p60_20220611.webm.720p.vp9.webm",
          mime="video/webm", width=1280, height=720, duration=15.0, bytes=4792830,
          sha256="625b739c01adea793c85b20b82193af5a78a9a429a121b57f8b149a810e6bdf4",
          tags=("particles", "animation", "vfx", "video sfx")),
    _font("noto-sans", "notosans", "Noto Sans", "NotoSans[wdth,wght].ttf",
          "The Noto Project Authors", 2049096,
          "bfb7bb691513f12e734dc346c03a03f784912432d7e3fa8e56efcf906fe86b3d"),
    _font("open-sans", "opensans", "Open Sans", "OpenSans[wdth,wght].ttf",
          "The Open Sans Project Authors", 532636,
          "36643644f318a812aab2d2ed3bb98f8cf0872527f835fe9398d95fe6b9adb878"),
)}


def search(settings: Settings, request: SearchRequest, key: str) -> SearchResult:
    terms = request.query.casefold().split()
    candidates = []
    for entry in _CATALOG.values():
        haystack = " ".join((entry.title, entry.creator, *entry.tags)).casefold()
        if (entry.kind == request.media_type and (not request.asset_role or entry.role == request.asset_role)
                and all(term in haystack for term in terms)):
            candidates.append(entry.candidate())
    offset = (request.page - 1) * request.limit
    return SearchResult(provider=PROVIDER, query=request.query, page=request.page,
                        per_page=request.limit, total_results=len(candidates),
                        candidates=candidates[offset:offset + request.limit])


def resolve(settings: Settings, provider_asset_id: str, key: str) -> AssetCandidate:
    entry = _CATALOG.get(provider_asset_id)
    if entry is None:
        raise provider_not_found("Asset is missing from the production library",
                                 provider=PROVIDER)
    return entry.candidate()


def license_notice(asset_id: str) -> str | None:
    entry = _CATALOG.get(asset_id)
    if entry is None or entry.kind != "font":
        return None
    return files(__package__).joinpath("notices", f"{entry.id}.OFL.txt").read_text(encoding="utf-8")

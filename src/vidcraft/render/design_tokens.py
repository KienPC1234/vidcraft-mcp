"""Shared design tokens: color, typography, spacing, canvas profiles.

One design system for every design-facing module (Wave 1 thumbnails, Wave 5
overlays, future motion components). Thumbnail, caption and overlay code must
import these tokens instead of defining a second palette or font stack.

Multilingual by design (AGENTS.md rule 12): no font family is assumed to be
the default for any language. Every text operation takes an explicit ordered
``font_stack``; measurement uses the first resolvable face and reports which
face was used so callers can audit Vietnamese/combining-mark coverage.
``lang`` tags are plain BCP-47 strings carried through, never interpreted.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from vidcraft.domain.errors import err

#: Canvas presets. 1280x720 is the YouTube thumbnail canonical size.
CANVAS_PRESETS: dict[str, dict[str, int]] = {
    "youtube_thumbnail": {"width": 1280, "height": 720},
    "youtube_thumbnail_hidpi": {"width": 2560, "height": 1440},
    "square_social": {"width": 1080, "height": 1080},
    "short_vertical": {"width": 1080, "height": 1920},
    "landscape_full": {"width": 1920, "height": 1080},
}

#: Safe margins in pixels per preset (mirrors ``resources/formats.yaml``).
SAFE_MARGINS: dict[str, dict[str, int]] = {
    "youtube_thumbnail": {"top": 40, "bottom": 60, "left": 60, "right": 60},
    "youtube_thumbnail_hidpi": {"top": 80, "bottom": 120,
                                "left": 120, "right": 120},
    "square_social": {"width": 1080, "height": 1080,
                      "top": 80, "bottom": 80, "left": 80, "right": 80},
    "short_vertical": {"top": 150, "bottom": 350, "left": 60, "right": 60},
    "landscape_full": {"top": 60, "bottom": 80, "left": 60, "right": 60},
}

_HEX_COLOR = re.compile(r"^#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")

_FONT_WEIGHTS = frozenset({"regular", "medium", "semibold", "bold",
                           "extrabold", "black"})

#: Well-known system faces probed in order when a stack entry is a family
#: name rather than a file path. Never treated as exhaustive.
_KNOWN_FONT_FILES = (
    "DejaVuSans-Bold.ttf",
    "DejaVuSans.ttf",
    "LiberationSans-Bold.ttf",
    "LiberationSans-Regular.ttf",
    "Arial Bold.ttf",
    "Arial.ttf",
    "arialbd.ttf",
    "arial.ttf",
)

def _font_search_dirs() -> tuple[str, ...]:
    """Platform font directories (lookup only, never written).

    Linux keeps the historical search roots; Windows resolves
    ``%SystemRoot%\\Fonts`` (no hardcoded drive letter) plus the per-user
    font directory; macOS covers the system, local and user libraries.
    All entries are probed with :meth:`Path.is_dir` by the caller, so
    missing roots are simply skipped.
    """
    dirs: list[str] = [
        "/usr/share/fonts",
        "/usr/local/share/fonts",
        "/data/fonts",
        str(Path.home() / ".fonts"),
        str(Path.home() / ".local" / "share" / "fonts"),
    ]
    if sys.platform == "win32":
        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        dirs.append(str(Path(system_root) / "Fonts"))
        local_app = os.environ.get("LOCALAPPDATA", "")
        if local_app:
            dirs.append(str(Path(local_app) / "Microsoft" / "Windows" / "Fonts"))
    elif sys.platform == "darwin":
        dirs.extend([
            "/System/Library/Fonts",
            "/Library/Fonts",
            str(Path.home() / "Library" / "Fonts"),
        ])
    return tuple(dict.fromkeys(dirs))  # dedupe, keep order


_FONT_SEARCH_DIRS = (
    "/usr/share/fonts",
    "/usr/local/share/fonts",
    "/data/fonts",
)


def _schema(message: str, location: dict[str, Any], hint: str):
    return err("SCHEMA", message, location=location,
               suggestions=[{"hint": hint}])


class Color(BaseModel):
    """An sRGB hex color, ``#RRGGBB`` or ``#RRGGBBAA``."""

    hex: str = Field(min_length=7, max_length=9)

    @field_validator("hex")
    @classmethod
    def _hex_shape(cls, value: str) -> str:
        if not _HEX_COLOR.match(value):
            raise ValueError("color must be #RRGGBB or #RRGGBBAA")
        return value

    def rgb(self) -> tuple[int, int, int]:
        h = self.hex.lstrip("#")
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)

    def rgba(self) -> tuple[int, int, int, int]:
        h = self.hex.lstrip("#")
        alpha = int(h[6:8], 16) if len(h) == 8 else 255
        r, g, b = self.rgb()
        return r, g, b, alpha


class TextStyle(BaseModel):
    """One headline/body treatment: size, weight, outline, shadow, gradient."""

    font_stack: list[str] = Field(default_factory=lambda: ["DejaVu Sans"],
                                  min_length=1, max_length=8)
    size_px: int = Field(default=96, ge=12, le=640)
    weight: Literal["regular", "medium", "semibold", "bold",
                    "extrabold", "black"] = "extrabold"
    fill: Color = Field(default_factory=lambda: Color(hex="#FFFFFF"))
    gradient_to: Color | None = None
    outline_px: int = Field(default=0, ge=0, le=24)
    outline: Color = Field(default_factory=lambda: Color(hex="#000000"))
    shadow_px: int = Field(default=0, ge=0, le=48)
    shadow: Color = Field(default_factory=lambda: Color(hex="#000000CC"))
    align: Literal["left", "center", "right"] = "center"
    line_height: float = Field(default=1.08, ge=0.8, le=2.5)
    letter_spacing_px: int = Field(default=0, ge=-8, le=32)
    max_width_px: int | None = Field(default=None, ge=64, le=8192)
    lang: str = Field(default="en", min_length=2, max_length=35)

    @field_validator("font_stack")
    @classmethod
    def _stack_entries(cls, value: list[str]) -> list[str]:
        cleaned = [entry.strip() for entry in value if entry.strip()]
        if not cleaned:
            raise ValueError("font_stack needs at least one named face")
        if len(cleaned) > 8:
            raise ValueError("font_stack holds at most 8 faces")
        return cleaned


class BrandKit(BaseModel):
    """Named palette + type ramp reused across thumbnails and overlays."""

    name: str = Field(min_length=1, max_length=80)
    colors: dict[str, Color] = Field(default_factory=dict)
    text_styles: dict[str, TextStyle] = Field(default_factory=dict)
    spacing_px: int = Field(default=24, ge=0, le=256)

    @field_validator("colors")
    @classmethod
    def _bounded_palette(cls, value: dict[str, Color]) -> dict[str, Color]:
        if len(value) > 32:
            raise ValueError("brand palette holds at most 32 colors")
        return value


class CanvasSpec(BaseModel):
    """Explicit pixel canvas plus safe margins for text-critical layout."""

    width: int = Field(default=1280, ge=16, le=4096)
    height: int = Field(default=720, ge=16, le=4096)
    safe_top: int = Field(default=40, ge=0)
    safe_bottom: int = Field(default=60, ge=0)
    safe_left: int = Field(default=60, ge=0)
    safe_right: int = Field(default=60, ge=0)

    @classmethod
    def from_preset(cls, preset: str) -> "CanvasSpec":
        try:
            dims = CANVAS_PRESETS[preset]
        except KeyError:
            raise _schema(
                f"unknown canvas preset {preset!r}",
                {"preset": preset},
                f"use one of {sorted(CANVAS_PRESETS)}",
            ) from None
        margins = SAFE_MARGINS.get(preset, {})
        return cls(width=dims["width"], height=dims["height"],
                   safe_top=margins.get("top", 0),
                   safe_bottom=margins.get("bottom", 0),
                   safe_left=margins.get("left", 0),
                   safe_right=margins.get("right", 0))

    def safe_box(self) -> tuple[int, int, int, int]:
        """Return (left, top, right, bottom) of the title-safe region."""
        return (self.safe_left, self.safe_top,
                self.width - self.safe_right, self.height - self.safe_bottom)


def canvas_spec(width: int, height: int, preset: str = "") -> CanvasSpec:
    """Build a canvas: preset dimensions/safe area, or explicit dimensions."""
    if preset:
        spec = CanvasSpec.from_preset(preset)
        if width > 0 and (width, height) != (spec.width, spec.height):
            raise _schema(
                "pass either a preset or explicit dimensions, not both",
                {"preset": preset, "width": width, "height": height},
                "omit preset for custom sizes",
            )
        return spec
    return CanvasSpec(width=width, height=height)


def resolve_font(face: str) -> Path | None:
    """Resolve a font family name or file path to a TTF/OTF file, if any.

    Pure lookup (no downloads, no installs). Returns ``None`` when the face
    cannot be found so callers fall back explicitly instead of guessing.
    """
    candidate = Path(face.strip()).expanduser()
    if candidate.suffix.lower() in (".ttf", ".otf", ".ttc"):
        return candidate if candidate.is_file() else None
    lowered = face.strip().lower()
    if not lowered:
        return None
    lowered_nospace = lowered.replace(" ", "")
    for search in _font_search_dirs():
        root = Path(search)
        if not root.is_dir():
            continue
        try:
            candidates = list(root.rglob("*.ttf")) + list(root.rglob("*.otf"))
        except OSError:
            continue
        for match in candidates:
            if match.stem.lower().replace(" ", "") == lowered_nospace:
                return match
    return None


def resolve_font_stack(stack: list[str]) -> tuple[Path | None, str]:
    """Return (first resolvable face, face name) for an ordered stack."""
    for face in stack:
        found = resolve_font(face)
        if found is not None:
            return found, face
    return None, stack[0] if stack else ""

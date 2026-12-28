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

import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from vidcraft.domain.errors import err
from vidcraft.platforms import system_font_dirs

#: Canvas presets. 1280x720 is the YouTube thumbnail canonical size.
CANVAS_PRESETS: dict[str, dict[str, int]] = {
    "youtube_thumbnail": {"width": 1280, "height": 720},
    "youtube_thumbnail_hidpi": {"width": 2560, "height": 1440},
    "square_social": {"width": 1080, "height": 1080},
    "short_vertical": {"width": 1080, "height": 1920},
    "landscape_full": {"width": 1920, "height": 1080},
}

def formats_safe_margins() -> dict[str, dict[str, int]]:
    """Safe margins from the single canonical ``resources/formats.yaml``.

    Returns an empty mapping only when the packaged resource is unavailable;
    callers then fall back to the documented defaults below.
    """
    try:
        from vidcraft.resources import load_yaml_resource

        formats = load_yaml_resource("formats.yaml")
        out: dict[str, dict[str, int]] = {}
        if isinstance(formats, dict):
            for key, row in formats.items():
                if isinstance(row, dict) and isinstance(row.get("safe"), dict):
                    safe = row["safe"]
                    out[str(key)] = {
                        side: int(safe.get(side, 0))
                        for side in ("top", "bottom", "left", "right")
                    }
        return out
    except Exception:  # noqa: BLE001 — token loading never blocks on resources
        return {}


_FORMATS_SAFE = formats_safe_margins()


def _safe_for(profile: str, fallback: dict[str, int]) -> dict[str, int]:
    return dict(_FORMATS_SAFE.get(profile) or fallback)


#: Safe margins in pixels per preset. Project profiles come from the single
#: ``resources/formats.yaml`` source; thumbnail presets are token-only and
#: documented here because they are not project profiles.
SAFE_MARGINS: dict[str, dict[str, int]] = {
    "youtube_thumbnail": {"top": 40, "bottom": 60, "left": 60, "right": 60},
    "youtube_thumbnail_hidpi": {"top": 80, "bottom": 120,
                                "left": 120, "right": 120},
    "square_social": _safe_for("square_social", {
        "top": 80, "bottom": 120, "left": 60, "right": 60}),
    "short_vertical": _safe_for("short_vertical", {
        "top": 150, "bottom": 350, "left": 60, "right": 60}),
    "landscape_full": _safe_for("youtube_landscape", {
        "top": 60, "bottom": 80, "left": 60, "right": 60}),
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


#: Ordered Vietnamese-capable fallback chain used when a template/brand kit
#: does not specify an explicit stack. DejaVu Sans ships on minimal Linux;
#: Noto Sans / Be Vietnam Pro cover fuller Vietnamese typography on hosts
#: where the user installed them. Pure lookup — never downloads a font.
VIETNAMESE_FONT_FALLBACK_CHAIN: tuple[str, ...] = (
    "DejaVu Sans",
    "Noto Sans",
    "Be Vietnam Pro",
    "Liberation Sans",
    "Arial",
)
_VIETNAMESE_FONT_FAMILIES = frozenset({
    "dejavu sans", "noto sans", "noto serif", "be vietnam pro",
    "liberation sans", "arial", "tahoma", "segoe ui", "roboto",
})

def _aspect_preset(aspect: str, profile: str, width: int, height: int,
                   fallback: dict[str, int]) -> dict[str, int]:
    safe = _safe_for(profile, fallback)
    return {
        "width": width, "height": height,
        "safe_top": safe["top"], "safe_bottom": safe["bottom"],
        "safe_left": safe["left"], "safe_right": safe["right"],
    }


#: Aspect-ratio canvas defaults used by the P04 template previewer/compiler.
#: Margins derive from the same formats.yaml profiles as creative QA.
ASPECT_CANVAS_PRESETS: dict[str, dict[str, int]] = {
    "9:16": _aspect_preset("9:16", "short_vertical", 1080, 1920,
                           {"top": 150, "bottom": 350, "left": 60, "right": 60}),
    "16:9": _aspect_preset("16:9", "youtube_landscape", 1920, 1080,
                           {"top": 60, "bottom": 80, "left": 60, "right": 60}),
    "1:1": _aspect_preset("1:1", "square_social", 1080, 1080,
                          {"top": 80, "bottom": 120, "left": 60, "right": 60}),
}


class BrandOverlay(BaseModel):
    """Logo or watermark overlay wiring resolved by templates."""

    asset_id: str = Field(default="", max_length=128)
    position: Literal["top_left", "top_right", "bottom_left",
                      "bottom_right", "center"] = "top_right"
    width_ratio: float = Field(default=0.12, ge=0.02, le=0.5)
    opacity: float = Field(default=1.0, ge=0.1, le=1.0)
    margin_px: int = Field(default=32, ge=0, le=512)
    start_frame: int = Field(default=0, ge=0)
    duration_frames: int = Field(default=0, ge=0)  # 0 = full timeline


class BrandKit(BaseModel):
    """Named palette + type ramp reused across thumbnails and templates/overlays."""

    name: str = Field(min_length=1, max_length=80)
    colors: dict[str, Color] = Field(default_factory=dict)
    fonts: list[str] = Field(default_factory=list, max_length=8)
    text_styles: dict[str, TextStyle] = Field(default_factory=dict)
    spacing_px: int = Field(default=24, ge=0, le=256)
    logo: BrandOverlay | None = None
    watermark: BrandOverlay | None = None

    @field_validator("colors")
    @classmethod
    def _bounded_palette(cls, value: dict[str, Color]) -> dict[str, Color]:
        if len(value) > 32:
            raise ValueError("brand palette holds at most 32 colors")
        return value

    @field_validator("fonts")
    @classmethod
    def _clean_fonts(cls, value: list[str]) -> list[str]:
        cleaned = [entry.strip() for entry in value if entry and entry.strip()]
        if any(any(ord(ch) < 32 for ch in entry) for entry in cleaned):
            raise ValueError("font family must not contain control characters")
        return cleaned


class FontFallbackResult(BaseModel):
    """Outcome of validating an ordered Vietnamese font fallback chain."""

    requested_stack: list[str]
    effective_stack: list[str]
    resolved_face: str = ""
    resolved_path: str = ""
    status: Literal["ready", "fallback", "missing"] = "missing"
    vietnamese_known: bool = False
    warnings: list[str] = Field(default_factory=list)


def aspect_of_dimensions(width: int, height: int) -> str:
    """Map a canvas size to the closest supported template aspect."""
    if width <= 0 or height <= 0:
        return "16:9"
    ratio = width / height
    candidates = {
        "9:16": 9 / 16,
        "16:9": 16 / 9,
        "1:1": 1.0,
    }
    return min(candidates, key=lambda name: abs(ratio - candidates[name]))


def canvas_spec_for_dimensions(width: int, height: int) -> CanvasSpec:
    """Build a CanvasSpec with safe margins scaled from the aspect preset."""
    aspect = aspect_of_dimensions(width, height)
    preset = ASPECT_CANVAS_PRESETS[aspect]
    sx = width / float(preset["width"])
    sy = height / float(preset["height"])
    return CanvasSpec(
        width=max(16, min(4096, int(width))),
        height=max(16, min(4096, int(height))),
        safe_top=max(0, int(round(preset["safe_top"] * sy))),
        safe_bottom=max(0, int(round(preset["safe_bottom"] * sy))),
        safe_left=max(0, int(round(preset["safe_left"] * sx))),
        safe_right=max(0, int(round(preset["safe_right"] * sx))),
    )


def canvas_spec_for_aspect(aspect: str) -> CanvasSpec:
    try:
        preset = ASPECT_CANVAS_PRESETS[aspect]
    except KeyError:
        raise _schema(f"unknown aspect {aspect!r}", {"aspect": aspect},
                      f"use one of {sorted(ASPECT_CANVAS_PRESETS)}") from None
    return CanvasSpec(
        width=int(preset["width"]), height=int(preset["height"]),
        safe_top=int(preset["safe_top"]),
        safe_bottom=int(preset["safe_bottom"]),
        safe_left=int(preset["safe_left"]),
        safe_right=int(preset["safe_right"]),
    )


def validate_vietnamese_font_chain(
    stack: list[str] | tuple[str, ...] | str | None = None,
    *,
    max_faces: int = 8,
) -> FontFallbackResult:
    """Validate an ordered font stack and guarantee Vietnamese fallbacks.

    No font is downloaded or installed. The effective chain keeps the user's
    explicit order, then appends known Vietnamese-capable fallbacks up to
    ``max_faces`` when none of the explicit entries is known to cover
    Vietnamese. Resolution is reported honestly (``ready`` / ``fallback`` /
    ``missing``) so QA can warn instead of silently substituting.
    """
    if stack is None:
        requested: list[str] = list(VIETNAMESE_FONT_FALLBACK_CHAIN)
    elif isinstance(stack, str):
        requested = [part.strip() for part in stack.split(",") if part.strip()]
        if not requested:
            requested = list(VIETNAMESE_FONT_FALLBACK_CHAIN)
    else:
        requested = [str(part).strip() for part in stack if str(part).strip()]
    if not requested:
        raise _schema("font_stack needs at least one named face",
                      {"font_stack": list(stack) if isinstance(stack, (list, tuple)) else stack},
                      "use DejaVu Sans, Noto Sans, Be Vietnam Pro, or a font file path")
    if len(requested) > max_faces:
        raise _schema(f"font_stack holds at most {max_faces} faces",
                      {"font_stack": requested},
                      "keep the primary faces and let the default fallback chain append")
    for face in requested:
        if len(face) > 80 or any(ord(ch) < 32 for ch in face):
            raise _schema("font_stack contains an invalid face name",
                          {"font_stack": requested},
                          "use printable family names or TTF/OTF paths")
    known = any(face.lower() in _VIETNAMESE_FONT_FAMILIES for face in requested)
    effective = list(requested)
    warnings: list[str] = []
    if not known:
        for fallback in VIETNAMESE_FONT_FALLBACK_CHAIN:
            if fallback.lower() in {face.lower() for face in effective}:
                continue
            if len(effective) >= max_faces:
                break
            effective.append(fallback)
        if len(effective) > len(requested):
            warnings.append(
                "FONT_VI_FALLBACK: no known Vietnamese-capable family in stack; "
                f"appended {effective[len(requested):]}"
            )
    path, face = resolve_font_stack(effective)
    if path is None:
        warnings.append(
            f"FONT_MISSING: none of {effective} resolved on this host; "
            "renderer will substitute or warn"
        )
        return FontFallbackResult(
            requested_stack=requested, effective_stack=effective,
            status="missing", vietnamese_known=known, warnings=warnings,
        )
    status: Literal["ready", "fallback", "missing"] = "ready"
    if face.lower() != effective[0].lower():
        status = "fallback"
        warnings.append(
            f"FONT_FALLBACK: {effective[0]!r} not found; using {face!r}"
        )
    return FontFallbackResult(
        requested_stack=requested, effective_stack=effective,
        resolved_face=face, resolved_path=str(path),
        status=status, vietnamese_known=known, warnings=warnings,
    )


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


@lru_cache(maxsize=16)
def _system_font_index(roots: tuple[str, ...]) -> dict[str, str]:
    index: dict[str, str] = {}
    for search in roots:
        root = Path(search)
        if not root.is_dir():
            continue
        try:
            candidates = list(root.rglob("*.ttf")) + list(root.rglob("*.otf"))
        except OSError:
            continue
        for match in sorted(candidates):
            key = match.stem.lower().replace(" ", "")
            index.setdefault(key, str(match))
    return index


@lru_cache(maxsize=8)
def _native_font_families(roots: tuple[str, ...]) -> frozenset[str]:
    """Read actual family names from font files without fontconfig.

    Windows and macOS do not ship ``fc-list``. PIL is already a core
    dependency, so reading the font name table is a small, dependency-free
    way to verify that a required family is installed. Failures on individual
    malformed files are ignored; an empty result means "unverifiable".
    """
    from PIL import ImageFont

    families: set[str] = set()
    for search in roots:
        root = Path(search)
        if not root.is_dir():
            continue
        candidates: list[Path] = []
        for pattern in ("*.ttf", "*.otf", "*.ttc"):
            try:
                candidates.extend(root.rglob(pattern))
            except OSError:
                continue
        for match in sorted(candidates):
            try:
                font = ImageFont.truetype(str(match), 12)
                family = str(font.getname()[0] or "").strip().casefold()
            except Exception:  # noqa: BLE001 - unreadable/corrupt font file
                continue
            if family:
                families.add(family)
    return frozenset(families)


def native_system_font_families() -> frozenset[str] | None:
    """Return installed system font families, or ``None`` when unverifiable.

    Used as the strict-QA fallback when ``fc-list`` is unavailable. Returns
    ``None`` rather than an empty set so callers keep emitting
    ``FONT_UNVERIFIED`` instead of guessing that nothing is installed.
    """
    roots = tuple(str(p) for p in system_font_dirs())
    families = _native_font_families(roots)
    return families or None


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
    roots = tuple(str(p) for p in system_font_dirs())
    found = _system_font_index(roots).get(lowered_nospace)
    if found:
        p = Path(found)
        if p.is_file():
            return p
    # Legacy fallback for dynamically changing font dirs (e.g. new user installs).
    for search in roots:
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

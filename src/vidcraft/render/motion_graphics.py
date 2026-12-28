"""Wave 6 creative pack: kinetic titles, track mattes, zone layouts, presets.

Additive capability set (no MCP wiring here — the architect wires tools):

* :class:`KineticTitleSpec` — reusable frame-driven kinetic typography.
  Per-character slide/fade/rise is a pure function of the integer local
  frame (deterministic, random-access, wall-clock free).
  :func:`kinetic_snippet` renders the inline HTML snippet;
  :func:`stage_kinetic_page` stages a standalone page for
  :class:`BrowserExecutor`.
* :func:`apply_matte` — luma/alpha track-matte compositing on
  caller-supplied Pillow frames (straight-alpha contract).
* :class:`ZoneLayoutSpec` — multi-zone compositors beyond ``layouts.py``
  ``split_2x2`` (feature+stack, spotlight row, dual-PiP), same cover-fit
  semantics as :mod:`vidcraft.render.layouts`.
* Thumbnail preset pack built on :class:`ThumbnailSpec`
  (:func:`lower_third_thumbnail`, :func:`logo_bug_thumbnail`,
  :func:`headline_lockup_thumbnail`) with title-safe placement.

Determinism: integer frames/pixels, LANCZOS resampling, no timestamps, no
randomness. Same-spec re-renders are byte-identical (PNG).

Multilingual: text travels with a BCP-47 ``lang`` tag (default ``"en"``
means "tag unset", never "content is English"); snippet generation uses
HTML escaping only and passes Unicode through untouched.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
from pathlib import Path
from typing import Any, Literal

from PIL import Image
from pydantic import BaseModel, Field, field_validator

from vidcraft.domain.errors import err
from vidcraft.render import thumbnail as _thumbnail
from vidcraft.render.design_tokens import CanvasSpec, Color

__all__ = [
    "KINETIC_PRESETS",
    "KineticChar",
    "KineticTitleSpec",
    "MatteMode",
    "ZoneGridSpec",
    "ZoneKind",
    "ZoneLayoutSpec",
    "apply_matte",
    "compose_zones",
    "headline_lockup_thumbnail",
    "kinetic_cache_key",
    "kinetic_char_state",
    "kinetic_section_html",
    "kinetic_snippet",
    "kinetic_staged_key",
    "logo_bug_thumbnail",
    "lower_third_thumbnail",
    "stage_kinetic_page",
    "zone_cells",
]

#: Hard caps (security rule: bounded work before compose/render).
MAX_TEXT_CHARS = 140
MAX_DURATION_FRAMES = 7200
MAX_STAGGER_FRAMES = 240
MAX_RISE_PX = 1080
MAX_IN_FRAMES = 7200
MAX_DIMENSION = 4096
MAX_MATTE_PIXELS = 4096 * 4096
MAX_ZONES = 6


def _schema(message: str, location: dict[str, Any], hint: str):
    return err("SCHEMA", message, location=location,
               suggestions=[{"hint": hint}])


#: Background allow-list: strict hex (staged into an attribute/style).
_HEX_BG = re.compile(r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?")


def _safe_background(raw: object, *, scene_id: str) -> str:
    """Backgrounds must be #RRGGBB[AA] (or the keyword transparent).

    Anything else is SCHEMA: an unvalidated string would land inside a
    ``style``/attribute context in the staged page.
    """
    bg = str(raw or "#000000")
    if bg == "transparent":
        return bg
    if _HEX_BG.fullmatch(bg):
        return bg
    raise _schema(f"scene {scene_id!r} background {bg!r} is not "
                  "#RRGGBB[AA] or transparent",
                  {"scene_id": scene_id, "background": bg},
                  "use a hex color such as #101828")


# ---------------------------------------------------------------------------
# 1. Kinetic typography
# ---------------------------------------------------------------------------

KineticPresetName = Literal["fade", "slide_up", "rise", "stagger_rise"]

#: Named presets: per-character intro length, stagger step, travel distance.
#: Values are defaults; callers may override per spec field.
KINETIC_PRESETS: dict[str, dict[str, int]] = {
    "fade": {"in_frames": 12, "stagger_frames": 2, "rise_px": 0},
    "slide_up": {"in_frames": 18, "stagger_frames": 2, "rise_px": 48},
    "rise": {"in_frames": 24, "stagger_frames": 3, "rise_px": 96},
    "stagger_rise": {"in_frames": 20, "stagger_frames": 6, "rise_px": 72},
}


class KineticTitleSpec(BaseModel):
    """One reusable kinetic title: text + timing as integer frames."""

    text: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)
    preset: KineticPresetName = "slide_up"
    #: Total title duration (frames). Past the end the title holds settled.
    duration_frames: int = Field(default=90, ge=1, le=MAX_DURATION_FRAMES)
    #: Per-character intro length (frames); ``None`` uses the preset default.
    in_frames: int | None = Field(default=None, ge=1, le=MAX_IN_FRAMES)
    #: Stagger step between consecutive characters (frames).
    stagger_frames: int | None = Field(default=None, ge=0,
                                       le=MAX_STAGGER_FRAMES)
    #: Vertical travel distance in px (0 = pure fade for the fade preset).
    rise_px: int | None = Field(default=None, ge=0, le=MAX_RISE_PX)
    lang: str = Field(default="en", min_length=2, max_length=35)

    @field_validator("text")
    @classmethod
    def _text_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("kinetic title text must not be blank")
        return value

    def resolved(self) -> tuple[int, int, int]:
        """Return ``(in_frames, stagger_frames, rise_px)`` with defaults."""
        defaults = KINETIC_PRESETS[self.preset]
        in_frames = self.in_frames if self.in_frames is not None \
            else int(defaults["in_frames"])
        stagger = self.stagger_frames if self.stagger_frames is not None \
            else int(defaults["stagger_frames"])
        rise = self.rise_px if self.rise_px is not None \
            else int(defaults["rise_px"])
        return in_frames, stagger, rise


class KineticChar(BaseModel):
    """Per-character state at one local frame (pixels + opacity)."""

    model_config = {"frozen": True}

    char: str
    index: int
    x_px: float = 0.0
    y_px: float = 0.0
    opacity: float = Field(ge=0.0, le=1.0)
    scale: float = Field(default=1.0, ge=0.0)


def _ease_out_cubic(t: float) -> float:
    """Deterministic ease-out; ``t`` clamped to ``[0, 1]`` by callers."""
    clamped = min(1.0, max(0.0, t))
    return 1.0 - (1.0 - clamped) ** 3


def kinetic_char_state(spec: KineticTitleSpec, local_frame: int) -> list[KineticChar]:
    """Pure function of ``local_frame``: state of every character.

    Character ``i`` starts at ``i * stagger`` frames and settles over
    ``in_frames`` with ease-out-cubic rise+fade. Negative frames are
    ``SCHEMA``; frames at/past ``duration_frames`` hold the settled state
    (titles hold their last frame — composable with scene windows).
    """
    if isinstance(local_frame, bool) or not isinstance(local_frame, int):
        raise _schema("local_frame must be an integer",
                      {"local_frame": local_frame},
                      "seek with integer project frames only")
    if local_frame < 0:
        raise _schema(f"local_frame {local_frame} is negative",
                      {"local_frame": local_frame},
                      "seek within 0..duration_frames (hold applies past end)")
    in_frames, stagger, rise_px = spec.resolved()
    states: list[KineticChar] = []
    for index, char in enumerate(spec.text):
        start = index * stagger
        if in_frames <= 0:
            progress = 1.0 if local_frame >= start else 0.0
        else:
            progress = (local_frame - start) / in_frames
        eased = _ease_out_cubic(progress)
        states.append(KineticChar(
            char=char, index=index, x_px=0.0,
            y_px=round(rise_px * (1.0 - eased), 3),
            opacity=round(eased, 6), scale=1.0))
    return states


def _attr(value: object) -> str:
    return html.escape(str(value), quote=True)


def kinetic_snippet(spec: KineticTitleSpec) -> str:
    """HTML snippet: one ``<span data-i>`` per character (escaped, Unicode-safe).

    The wrapper carries the resolved timing as ``data-`` attributes so the
    staged seek script (or :func:`stage_kinetic_page`) animates it as a pure
    function of the local frame — no wall-clock timers. Deterministic:
    same spec → byte-identical markup.
    """
    in_frames, stagger, rise_px = spec.resolved()
    chars = "".join(
        f'<span class="kch" data-i="{n}">{html.escape(c)}</span>'
        for n, c in enumerate(spec.text))
    return (
        f'<div class="kinetic-title" data-preset="{_attr(spec.preset)}" '
        f'data-in="{in_frames}" data-stagger="{stagger}" '
        f'data-rise="{rise_px}" data-n="{len(spec.text)}" '
        f'data-lang="{_attr(spec.lang)}" '
        f'style="width:100%;height:100%;display:flex;align-items:center;'
        f'justify-content:center;color:#fff;'
        f'font-size:96px;font-weight:800;">{chars}</div>')


#: Generic per-character applier. Reads timing from the wrapper's ``data-``
#: attributes and sets ``translateY``/``opacity`` per span from the integer
#: local frame using the same ease-out-cubic as :func:`kinetic_char_state`.
KINETIC_APPLY_JS = """
window.VidCraftKinetic = {
  apply: function (root, local) {
    local = local | 0;
    var intro = parseInt(root.getAttribute("data-in") || "18", 10);
    var stagger = parseInt(root.getAttribute("data-stagger") || "2", 10);
    var rise = parseFloat(root.getAttribute("data-rise") || "48");
    var spans = root.querySelectorAll("span.kch");
    for (var i = 0; i < spans.length; i++) {
      var start = i * stagger;
      var t = intro > 0 ? (local - start) / intro : (local >= start ? 1 : 0);
      if (t < 0) { t = 0; } else if (t > 1) { t = 1; }
      var eased = 1 - Math.pow(1 - t, 3);
      spans[i].style.transform = "translateY(" + (rise * (1 - eased)) + "px)";
      spans[i].style.opacity = eased.toFixed(6);
      spans[i].style.display = "inline-block";
    }
    return local;
  }
};
"""


def kinetic_section_html(spec: KineticTitleSpec) -> str:
    """Section-ready wrapper for staged kinetic title pages.

    Drop the returned ``<section>`` alongside staged scene sections and call
    ``VidCraftKinetic.apply(section.querySelector('.kinetic-title'), local)``
    from the page seek function. The snippet itself carries no ``<script>``
    so it composes with any host seek contract.
    """
    return (f'<section class="scene kinetic" data-scene="kinetic-title" '
            f'style="position:absolute;inset:0">'
            f"{kinetic_snippet(spec)}</section>")


def stage_kinetic_page(stage: str | Path, spec: KineticTitleSpec,
                       width: int = 1280, height: int = 720,
                       background: str = "#000000") -> dict[str, Any]:
    """Stage a standalone ``entry.html`` rendering ``spec`` via BrowserExecutor.

    ``stage`` must be an absolute caller-owned directory (never MCP-exposed).
    The page exposes the required ``window.VidCraft.seek(frame)`` contract:
    seek clamps to ``[0, duration)`` and applies per-character state as a
    pure function of the frame. Returns ``{"entry", "key"}`` where ``key``
    is the content signature for caching.
    """
    candidate = Path(stage)
    if not candidate.is_absolute():
        raise _schema("stage must be an absolute path",
                      {"stage": str(stage)},
                      "pass an absolute caller-owned directory")
    if not (16 <= width <= MAX_DIMENSION) or not (16 <= height <= MAX_DIMENSION):
        raise _schema(f"canvas {width}x{height} is outside 16..{MAX_DIMENSION}",
                      {"width": width, "height": height},
                      "use a canvas within the still cap")
    bg = _safe_background(background, scene_id="kinetic-title")
    resolved = candidate.resolve()
    resolved.mkdir(parents=True, exist_ok=True)
    snippet = kinetic_snippet(spec)
    page = (
        "<!doctype html><html><head><meta charset=\"utf-8\">"
        "<style>html,body{margin:0;width:100%;height:100%;overflow:hidden}"
        ".kch{display:inline-block;will-change:transform,opacity}</style>"
        f"<script>{KINETIC_APPLY_JS}\n"
        "window.VidCraft = {\n"
        "  seek: function (frame) {\n"
        "    frame = frame | 0;\n"
        f"    var dur = {spec.duration_frames};\n"
        "    var local = frame < 0 ? 0 : (frame >= dur ? dur - 1 : frame);\n"
        "    window.__VCM_FRAME__ = local;\n"
        f"    document.body.style.background = \"{_attr(bg)}\";\n"
        "    var root = document.querySelector('.kinetic-title');\n"
        "    if (root) { window.VidCraftKinetic.apply(root, local); }\n"
        "    return frame;\n"
        "  }\n"
        "};\n"
        "</script></head>"
        f"<body>{snippet}"
        "<script>window.VidCraft.seek(0);</script></body></html>")
    entry = resolved / "entry.html"
    entry.write_text(page, encoding="utf-8")
    return {"entry": str(entry), "key": kinetic_staged_key(spec, width, height, bg)}


def kinetic_staged_key(spec: KineticTitleSpec, width: int, height: int,
                       background: str) -> str:
    """Content signature for a staged kinetic page (cache identity)."""
    canonical = json.dumps({
        "renderer": "vidcraft-motion-graphics/1",
        "spec": spec.model_dump(mode="json"),
        "width": width, "height": height, "background": background,
        "apply_js": KINETIC_APPLY_JS,
    }, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def kinetic_cache_key(spec: KineticTitleSpec, width: int, height: int) -> str:
    """Short alias kept for callers that only track spec + canvas."""
    return kinetic_staged_key(spec, width, height, "#000000")


# ---------------------------------------------------------------------------
# 2. Track mattes
# ---------------------------------------------------------------------------

MatteMode = Literal["luma", "alpha"]


def apply_matte(fill: Image.Image, matte: Image.Image,
                mode: MatteMode = "luma") -> Image.Image:
    """Composite ``fill`` through ``matte`` → RGBA with straight alpha.

    Straight-alpha contract (documented, tested): output **RGB channels are
    the fill's RGB unchanged**; the matte only writes the **alpha channel**.
    ``luma`` uses the matte's luminance (0 = transparent, 255 = opaque);
    ``alpha`` uses the matte's alpha channel (RGB mattes with no alpha read
    as fully opaque). Callers premultiply at encode time if a delivery
    codec needs it.

    Both frames must match in size exactly (no silent resampling — a matte
    pair that disagrees is ``SCHEMA``). Deterministic: same inputs →
    byte-identical output.
    """
    if mode not in ("luma", "alpha"):
        raise _schema(f"matte mode {mode!r} must be luma|alpha",
                      {"mode": mode}, "use mode='luma' or mode='alpha'")
    if not isinstance(fill, Image.Image) or not isinstance(matte, Image.Image):
        raise _schema("fill and matte must be PIL images",
                      {"fill": type(fill).__name__,
                       "matte": type(matte).__name__},
                      "pass caller-loaded PIL.Image frames")
    if fill.size != matte.size:
        raise _schema(f"matte size {matte.size} != fill size {fill.size}",
                      {"fill": list(fill.size), "matte": list(matte.size)},
                      "resample the matte to the fill size before compositing")
    width, height = fill.size
    if width <= 0 or height <= 0 or width * height > MAX_MATTE_PIXELS:
        raise _schema(f"matte frame {width}x{height} exceeds the pixel cap",
                      {"width": width, "height": height},
                      "keep frames within 4096x4096")
    base = fill.convert("RGBA")
    if mode == "luma":
        alpha = matte.convert("L")
    else:
        alpha = matte.convert("RGBA").getchannel("A")
    out = base.copy()
    out.putalpha(alpha)
    return out


# ---------------------------------------------------------------------------
# 3. Advanced zone layouts
# ---------------------------------------------------------------------------

ZoneKind = Literal["feature_stack", "spotlight_row", "pip_duo"]

#: Frames required per zone kind (exact — never silently dropped/padded).
ZONE_COUNTS: dict[str, int] = {
    "feature_stack": 3,  # feature left (2/3) + two stacked right
    "spotlight_row": 4,  # feature top + three thumbs below
    "pip_duo": 3,  # full-bleed base + two corner insets
}


class ZoneGridSpec(BaseModel):
    """Canvas + zone geometry (fractions resolved to integer pixels)."""

    kind: ZoneKind = "feature_stack"
    width: int = Field(default=1280, gt=0, le=8192)
    height: int = Field(default=720, gt=0, le=8192)
    margin_px: int = Field(default=0, ge=0, le=256)
    background: str = Field(default="#000000")


class ZoneLayoutSpec(BaseModel):
    """Which frame goes where: ordered ids matching the frames list."""

    grid: ZoneGridSpec = Field(default_factory=ZoneGridSpec)
    order: list[str] = Field(default_factory=list)


def _cover_fit(img: Image.Image, width: int, height: int) -> Image.Image:
    """Center-crop cover fit (same LANCZOS semantics as ``layouts.py``)."""
    frame = img.convert("RGBA")
    ratio = max(width / frame.width, height / frame.height)
    resized = frame.resize((max(1, int(frame.width * ratio)),
                            max(1, int(frame.height * ratio))),
                           Image.Resampling.LANCZOS)
    left = (resized.width - width) // 2
    top = (resized.height - height) // 2
    return resized.crop((left, top, left + width, top + height))


def _zone_bg(spec: ZoneGridSpec) -> Image.Image:
    return Image.new("RGBA", (spec.width, spec.height),
                     Color(hex=spec.background).rgba())


def zone_cells(spec: ZoneGridSpec) -> list[tuple[int, int, int, int]]:
    """Cell boxes ``(x, y, w, h)`` for the zone kind (integers, in-bounds)."""
    width, height, margin = spec.width, spec.height, spec.margin_px
    if spec.kind == "feature_stack":
        feat_w = (width * 2 - margin) // 3
        side_w = width - feat_w - margin
        side_h = (height - margin) // 2
        return [(0, 0, feat_w, height),
                (feat_w + margin, 0, side_w, side_h),
                (feat_w + margin, side_h + margin,
                 side_w, height - side_h - margin)]
    if spec.kind == "spotlight_row":
        feat_h = (height * 2 - margin) // 3
        row_h = height - feat_h - margin
        cell_w = (width - 2 * margin) // 3
        widths = [cell_w, cell_w, width - 2 * cell_w - 2 * margin]
        cells = [(0, 0, width, feat_h)]
        cursor = 0
        for w in widths:
            cells.append((cursor, feat_h + margin, w, row_h))
            cursor += w + margin
        return cells
    # pip_duo: full-bleed base + two 16:9 corner insets.
    inset_w = int(width * 0.25)
    inset_h = int(inset_w * 9 / 16)
    return [(0, 0, width, height),
            (margin, height - inset_h - margin, inset_w, inset_h),
            (width - inset_w - margin, height - inset_h - margin,
             inset_w, inset_h)]


def compose_zones(frames: list[Image.Image], spec: ZoneLayoutSpec) -> Image.Image:
    """Tile ``frames`` into the zone cells (cover-fit, deterministic).

    Needs exactly ``ZONE_COUNTS[kind]`` frames — anything else is ``SCHEMA``.
    """
    need = ZONE_COUNTS[spec.grid.kind]
    if len(frames) != need:
        raise _schema(
            f"zone layout {spec.grid.kind} needs {need} frames, "
            f"got {len(frames)}",
            {"kind": spec.grid.kind, "got": len(frames)},
            f"pass exactly {need} frames")
    cells = zone_cells(spec.grid)
    base = _zone_bg(spec.grid)
    if spec.grid.kind == "pip_duo":
        x, y, w, h = cells[0]
        base.alpha_composite(_cover_fit(frames[0], w, h), (x, y))
        for (x, y, w, h), frame in zip(cells[1:], frames[1:], strict=True):
            tile = Image.new("RGBA", base.size, (0, 0, 0, 0))
            tile.paste(_cover_fit(frame, w, h), (x, y))
            base = Image.alpha_composite(base, tile)
        return base
    for (x, y, w, h), frame in zip(cells, frames, strict=True):
        base.alpha_composite(_cover_fit(frame, w, h), (x, y))
    return base


# ---------------------------------------------------------------------------
# 4. Thumbnail preset pack (built on ThumbnailSpec — no new engine)
# ---------------------------------------------------------------------------

_THUMB_HEX_HINT = "use #RRGGBB[AA] colors"


def _preset_canvas(preset: str) -> CanvasSpec:
    try:
        return CanvasSpec.from_preset(preset)
    except Exception as exc:  # typed below (never raw traceback to callers)
        raise _schema(f"unknown canvas preset {preset!r}",
                      {"preset": preset},
                      "use a design_tokens CANVAS_PRESETS name") from exc


def lower_third_thumbnail(headline: str, name: str = "", *,
                          accent: str = "#4DA3FF",
                          background: str = "#101828",
                          canvas_preset: str = "youtube_thumbnail",
                          lang: str = "en") -> _thumbnail.ThumbnailSpec:
    """Lower-third lockup: bar + headline (+ optional name) inside safe area."""
    canvas = _preset_canvas(canvas_preset)
    try:
        _accent = Color(hex=accent)
        _background = Color(hex=background)
    except ValueError as exc:
        raise _schema(f"invalid color: {exc}",
                      {"accent": accent, "background": background},
                      _THUMB_HEX_HINT) from exc
    if not headline or not headline.strip():
        raise _schema("headline must not be blank", {"headline": headline},
                      "pass a non-empty headline")
    if len(headline) > _thumbnail.MAX_TEXT_CHARS:
        raise _schema("headline exceeds the text cap",
                      {"chars": len(headline)}, "keep headlines ≤280 chars")
    from vidcraft.render.thumbnail import RectLayer, TextLayer
    from vidcraft.render.design_tokens import TextStyle

    left, top, right, bottom = canvas.safe_box()
    width, height = canvas.width, canvas.height
    bar_h = (bottom - top) // 4
    bar_y = bottom - bar_h - (bottom - top) // 12
    headline_cx = (left + (right - left) * 0.32) / width
    headline_cy = (bar_y + bar_h / 2) / height
    layers: list = [
        RectLayer(color=_accent,
                  box=(left / width, bar_y / height,
                       0.012, bar_h / height)),
        TextLayer(
            text=headline,
            style=TextStyle(size_px=76, lang=lang),
            center_x=headline_cx,
            center_y=headline_cy,
            box_width=0.55),
    ]
    if name.strip():
        layers.append(TextLayer(
            text=name,
            style=TextStyle(size_px=60, lang=lang),
            center_x=headline_cx,
            center_y=(bar_y + bar_h / 2 - bar_h * 0.28) / height,
            box_width=0.4))
    for layer in layers:
        if isinstance(layer, TextLayer):
            layer.style = layer.style.model_copy(update={"lang": lang})
    return _thumbnail.ThumbnailSpec(
        canvas=canvas,
        background=_thumbnail.ColorBackground(color=_background),
        layers=layers)


def logo_bug_thumbnail(headline: str, bug_text: str, *,
                       accent: str = "#FFD34D",
                       background: str = "#0B1526",
                       canvas_preset: str = "youtube_thumbnail",
                       lang: str = "en") -> _thumbnail.ThumbnailSpec:
    """Headline lockup + logo bug (badge rect + label, top-right in safe)."""
    canvas = _preset_canvas(canvas_preset)
    try:
        _accent = Color(hex=accent)
        _background = Color(hex=background)
    except ValueError as exc:
        raise _schema(f"invalid color: {exc}",
                      {"accent": accent, "background": background},
                      _THUMB_HEX_HINT) from exc
    if not headline or not headline.strip():
        raise _schema("headline must not be blank", {"headline": headline},
                      "pass a non-empty headline")
    if not bug_text or not bug_text.strip():
        raise _schema("bug_text must not be blank", {"bug_text": bug_text},
                      "pass a short bug label (e.g. channel name)")
    from vidcraft.render.thumbnail import RectLayer, TextLayer
    from vidcraft.render.design_tokens import TextStyle

    left, top, right, bottom = canvas.safe_box()
    width, height = canvas.width, canvas.height
    bug_w, bug_h = 0.16, 0.085
    bug_x = (right / width) - bug_w - 0.01
    bug_y = top / height + 0.02
    spec = _thumbnail.ThumbnailSpec(
        canvas=canvas,
        background=_thumbnail.ColorBackground(color=_background),
        layers=[
            RectLayer(color=_accent,
                      box=(bug_x, bug_y, bug_w, bug_h), radius_px=12),
            TextLayer(text=bug_text,
                      style=TextStyle(size_px=36, lang=lang),
                      center_x=bug_x + bug_w / 2,
                      center_y=bug_y + bug_h / 2,
                      box_width=bug_w * 0.95),
            TextLayer(text=headline, center_x=0.5,
                      center_y=(top + (bottom - top) * 0.62) / height,
                      box_width=0.8),
        ])
    for layer in spec.layers:
        if isinstance(layer, TextLayer):
            layer.style = layer.style.model_copy(update={"lang": lang})
    return spec


def headline_lockup_thumbnail(kicker: str, headline: str, *,
                              accent: str = "#7CFFB2",
                              background: str = "#111111",
                              canvas_preset: str = "youtube_thumbnail",
                              lang: str = "en") -> _thumbnail.ThumbnailSpec:
    """Kicker-over-headline editorial lockup, vertically centered in safe."""
    canvas = _preset_canvas(canvas_preset)
    try:
        _accent = Color(hex=accent)
        _background = Color(hex=background)
    except ValueError as exc:
        raise _schema(f"invalid color: {exc}",
                      {"accent": accent, "background": background},
                      _THUMB_HEX_HINT) from exc
    if not headline or not headline.strip():
        raise _schema("headline must not be blank", {"headline": headline},
                      "pass a non-empty headline")
    if not kicker or not kicker.strip():
        raise _schema("kicker must not be blank", {"kicker": kicker},
                      "pass a short kicker line")
    from vidcraft.render.thumbnail import RectLayer, TextLayer

    left, top, right, bottom = canvas.safe_box()
    height = canvas.height
    mid_y = (top + bottom) / 2 / height
    spec = _thumbnail.ThumbnailSpec(
        canvas=canvas,
        background=_thumbnail.ColorBackground(color=_background),
        layers=[
            RectLayer(color=_accent,
                      box=(0.5 - 0.03, mid_y - 0.155, 0.06, 0.012)),
            TextLayer(text=kicker, center_x=0.5, center_y=mid_y - 0.10,
                      box_width=0.7),
            TextLayer(text=headline, center_x=0.5, center_y=mid_y + 0.08,
                      box_width=0.8),
        ])
    for layer in spec.layers:
        if isinstance(layer, TextLayer):
            layer.style = layer.style.model_copy(update={"lang": lang})
    return spec

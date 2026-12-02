"""HTML-free static thumbnail composition + Pillow renderer (EXP-02/03/04).

Scope
-----
Deterministic, offline thumbnail stills from an editable JSON-serializable
spec: canvas, background (solid color or a caller-supplied footage frame),
solid rectangles, and multilingual text layers with outline / shadow /
vertical-gradient fill. PNG, JPEG and WebP output through
``image_dsp.export_image``.

Deliberate non-goals (honest boundaries):

* No browser/Chromium path here. When a VCM HTML composition must be captured,
  use ``render/browser_executor.py`` on a host where ``probe_render()`` is
  configured; this module stays dependency-free (Pillow only).
* No segmentation / subject cut-out: ``fit`` modes only crop and scale the
  supplied frame. Heavy ML stays an optional later slice, never mandatory.
* This module never touches disk for inputs: footage frames arrive as
  caller-loaded ``PIL.Image`` objects keyed by id, so path containment stays
  with the caller and originals are never modified.

Determinism: integer pixels, LANCZOS resampling, no timestamps, no random
seeds. Re-rendering the same spec with the same inputs yields identical bytes
(PNG); JPEG/WebP are byte-stable for fixed quality on one Pillow build.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from PIL import Image, ImageDraw, ImageFont
from pydantic import BaseModel, Field, field_validator

from vidcraft.domain.errors import err
from vidcraft.render import image_dsp
from vidcraft.render.design_tokens import (
    CanvasSpec,
    Color,
    TextStyle,
    resolve_font,
    resolve_font_stack,
)

#: Hard caps (security rule: bounded work before decode/compose).
MAX_LAYERS = 16
MAX_TEXT_CHARS = 280
MAX_DIMENSION = 4096

#: Pillow weight faces tried when the resolved regular face has a bold sibling.
_BOLD_SUFFIXES = ("Bold", "Black", "ExtraBold", "SemiBold")


def _schema(message: str, location: dict[str, Any], hint: str):
    return err("SCHEMA", message, location=location,
               suggestions=[{"hint": hint}])


class FootageBackground(BaseModel):
    """Use a caller-supplied frame as the canvas background."""

    kind: Literal["footage"] = "footage"
    frame_id: str = Field(min_length=1, max_length=120)
    #: `cover` crops to fill, `fit` letterboxes on the background color.
    fit: Literal["cover", "fit"] = "cover"
    #: Exposure/color lift applied non-destructively (-1.0..1.0 brightness,
    #: 0.0..2.0 contrast factor).
    brightness: float = Field(default=0.0, ge=-1.0, le=1.0)
    contrast: float = Field(default=1.0, ge=0.0, le=2.0)


class ColorBackground(BaseModel):
    kind: Literal["solid"] = "solid"
    color: Color = Field(default_factory=lambda: Color(hex="#111111"))


class TextLayer(BaseModel):
    kind: Literal["text"] = "text"
    text: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)
    style: TextStyle = Field(default_factory=TextStyle)
    #: Center of the text box as fractions of canvas (0..1).
    center_x: float = Field(default=0.5, ge=0.0, le=1.0)
    center_y: float = Field(default=0.5, ge=0.0, le=1.0)
    #: Max box width as a fraction of canvas width (wrapping).
    box_width: float = Field(default=0.86, ge=0.1, le=1.0)

    @field_validator("text")
    @classmethod
    def _text_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("text layer must not be blank")
        return value


class RectLayer(BaseModel):
    kind: Literal["rect"] = "rect"
    color: Color = Field(default_factory=lambda: Color(hex="#00000099"))
    #: Fractions of canvas: x, y (top-left), w, h.
    box: tuple[float, float, float, float] = (0.05, 0.62, 0.9, 0.3)
    radius_px: int = Field(default=0, ge=0, le=512)

    @field_validator("box")
    @classmethod
    def _box_unit(cls, value: tuple[float, float, float, float]):
        if len(value) != 4 or not all(0.0 <= v <= 1.0 for v in value):
            raise ValueError("box must be four 0..1 fractions (x, y, w, h)")
        return value


class ThumbnailSpec(BaseModel):
    """Editable thumbnail composition: canvas + background + layer stack."""

    canvas: CanvasSpec = Field(default_factory=lambda: CanvasSpec())
    background: ColorBackground | FootageBackground = Field(
        default_factory=ColorBackground)
    layers: list[TextLayer | RectLayer] = Field(default_factory=list)
    render_scale: float = Field(default=1.0, ge=1.0, le=3.0)
    output_format: Literal["PNG", "JPEG", "WEBP"] = "PNG"
    quality: int = Field(default=90, ge=1, le=100)

    @field_validator("layers")
    @classmethod
    def _layer_cap(cls, value: list) -> list:
        if len(value) > MAX_LAYERS:
            raise ValueError(f"at most {MAX_LAYERS} layers")
        return value

    @classmethod
    def youtube(cls, headline: str, **kwargs: Any) -> "ThumbnailSpec":
        """Convenience: 1280x720 canvas with one centered headline."""
        spec = cls(canvas=CanvasSpec(width=1280, height=720),
                   **kwargs)
        if headline:
            spec.layers.append(TextLayer(text=headline))
        return spec


class ThumbnailResult(BaseModel):
    """Rendered still plus non-fatal layout observations."""

    model_config = {"arbitrary_types_allowed": True}

    image: Any = Field(repr=False)
    width: int
    height: int
    warnings: list[dict[str, Any]] = Field(default_factory=list)
    font_faces: list[str] = Field(default_factory=list)


def _weight_is_bold(weight: str) -> bool:
    return weight in ("semibold", "bold", "extrabold", "black")


def _load_font(face_path: Path | None, size_px: int) -> Any:
    if face_path is not None:
        try:
            return ImageFont.truetype(str(face_path), size_px)
        except OSError:
            pass
    return ImageFont.load_default(size=size_px)


def _select_font_file(stack: list[str], weight: str) -> tuple[Path | None, str]:
    """Pick the first resolvable stack face, preferring a bold sibling."""
    for face in stack:
        base = resolve_font(face)
        if base is None:
            continue
        if _weight_is_bold(weight):
            stem, suffix = base.stem, base.suffix
            for variant in _BOLD_SUFFIXES:
                sibling = base.with_name(f"{stem.split('-')[0]}-{variant}{suffix}")
                if sibling.is_file():
                    return sibling, face
                sibling2 = base.with_name(f"{stem}{variant}{suffix}")
                if sibling2.is_file():
                    return sibling2, face
        return base, face
    path, name = resolve_font_stack(stack)
    return path, name


def _wrap_lines(draw: ImageDraw.ImageDraw, text: str, font: Any,
                max_width: int, spacing: int) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        trial = f"{current} {word}".strip()
        box = draw.multiline_textbbox((0, 0), trial, font=font,
                                      stroke_width=0, spacing=spacing)
        if box[2] - box[0] <= max_width or not current:
            current = trial
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def _raster_block_masks(draw: ImageDraw.ImageDraw, lines: list[str], font: Any,
                      style: TextStyle, spacing: int
                      ) -> tuple[list[int], int, Image.Image, Image.Image]:
    """Return (line widths, block height, stroke mask, core mask)."""
    widths: list[int] = []
    total_h = 0
    for line in lines:
        box = draw.multiline_textbbox((0, 0), line, font=font,
                                      stroke_width=style.outline_px,
                                      spacing=spacing)
        widths.append(int(box[2] - box[0]))
        total_h += int(box[3] - box[1]) + spacing
    total_h = max(0, total_h - (spacing or 0))
    block_w = max(widths) if widths else 0
    pad = style.outline_px + 8
    size = (block_w + 2 * pad, total_h + 2 * pad)
    stroke_mask = Image.new("L", size, 0)
    core_mask = Image.new("L", size, 0)
    sdraw = ImageDraw.Draw(stroke_mask)
    cdraw = ImageDraw.Draw(core_mask)
    my = pad
    for line in lines:
        box = draw.multiline_textbbox((0, 0), line, font=font,
                                      stroke_width=style.outline_px,
                                      spacing=spacing)
        line_h = int(box[3] - box[1])
        cbox = draw.multiline_textbbox((0, 0), line, font=font,
                                       stroke_width=0, spacing=spacing)
        core_w = int(cbox[2] - cbox[0])
        # Center each line; core mask is inset by the stroke width so the
        # outline ring stays visible around the fill.
        lx_core = (size[0] - core_w) // 2
        lx_stroke = (size[0] - int(box[2] - box[0])) // 2
        sdraw.multiline_text((lx_stroke, my), line, font=font, fill=255,
                             stroke_width=style.outline_px, spacing=spacing)
        cdraw.multiline_text((lx_core, my + style.outline_px), line, font=font,
                             fill=255, stroke_width=0, spacing=spacing)
        my += line_h + spacing
    return widths, total_h, stroke_mask, core_mask


def _apply_grade(frame: Image.Image, bg: FootageBackground) -> Image.Image:
    from PIL import ImageEnhance
    if bg.brightness:
        frame = ImageEnhance.Brightness(frame).enhance(1.0 + bg.brightness)
    if bg.contrast != 1.0:
        frame = ImageEnhance.Contrast(frame).enhance(bg.contrast)
    return frame


def render_thumbnail(spec: ThumbnailSpec,
                     frames: dict[str, Image.Image] | None = None
                     ) -> ThumbnailResult:
    """Compose the still. ``frames`` maps ``frame_id`` → caller-loaded image."""
    warnings: list[dict[str, Any]] = []
    faces: list[str] = []
    scale = spec.render_scale
    width = int(spec.canvas.width * scale)
    height = int(spec.canvas.height * scale)
    if width > MAX_DIMENSION * 3 or height > MAX_DIMENSION * 3:
        raise _schema(
            f"rendered size {width}x{height} exceeds the still cap",
            {"width": width, "height": height},
            "lower render_scale (≤3.0) or the canvas size",
        )

    if isinstance(spec.background, ColorBackground):
        base = Image.new("RGBA", (width, height),
                         spec.background.color.rgba())
    else:
        supplied = (frames or {}).get(spec.background.frame_id)
        if supplied is None:
            raise _schema(
                f"frame_id {spec.background.frame_id!r} was not supplied",
                {"frame_id": spec.background.frame_id},
                "pass the extracted footage frame in `frames`",
            )
        frame = supplied.convert("RGBA")
        if spec.background.fit == "cover":
            ratio = max(width / frame.width, height / frame.height)
            resized = frame.resize((max(1, int(frame.width * ratio)),
                                    max(1, int(frame.height * ratio))),
                                   Image.Resampling.LANCZOS)
            left = (resized.width - width) // 2
            top = (resized.height - height) // 2
            base = resized.crop((left, top, left + width, top + height))
        else:
            ratio = min(width / frame.width, height / frame.height)
            resized = frame.resize((max(1, int(frame.width * ratio)),
                                    max(1, int(frame.height * ratio))),
                                   Image.Resampling.LANCZOS)
            base = Image.new("RGBA", (width, height), (0, 0, 0, 255))
            base.alpha_composite(resized,
                                 ((width - resized.width) // 2,
                                  (height - resized.height) // 2))
        base = _apply_grade(base, spec.background)

    layer_scale = scale
    for layer in spec.layers:
        if isinstance(layer, RectLayer):
            x, y, w, h = layer.box
            box = (int(x * width), int(y * height),
                   int((x + w) * width), int((y + h) * height))
            overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
            draw = ImageDraw.Draw(overlay)
            radius = int(layer.radius_px * layer_scale)
            draw.rounded_rectangle(box, radius=radius, fill=layer.color.rgba())
            base = Image.alpha_composite(base, overlay)
        else:
            # Scale text geometry by rendering on a scaled spec copy.
            scaled = layer.model_copy(deep=True)
            scaled.style = layer.style.model_copy(
                update={"size_px": max(1, int(layer.style.size_px * layer_scale)),
                        "outline_px": int(layer.style.outline_px * layer_scale),
                        "shadow_px": int(layer.style.shadow_px * layer_scale)})
            if layer.style.max_width_px is not None:
                scaled.style = scaled.style.model_copy(
                    update={"max_width_px": int(layer.style.max_width_px
                                                * layer_scale)})
            _raster_text(base, scaled, spec.canvas, scale, warnings, faces)

    return ThumbnailResult(image=base, width=width, height=height,
                           warnings=warnings, font_faces=faces)


def _stamp(base: Image.Image, tile: Image.Image,
           mask: Image.Image, pos: tuple[int, int]) -> None:
    """Composite ``tile`` through ``mask`` onto ``base`` in place."""
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    layer.paste(tile, pos, mask)
    base.alpha_composite(layer)


def _stamp_color(base: Image.Image, color: tuple[int, ...],
                 mask: Image.Image, pos: tuple[int, int]) -> None:
    """Composite a solid-color tile through ``mask`` onto ``base``."""
    _stamp(base, Image.new("RGBA", mask.size, color), mask, pos)


def _raster_text(base: Image.Image, layer: TextLayer, canvas: CanvasSpec,
                 spec_scale: float,
                 warnings: list[dict[str, Any]],
                 faces: list[str]) -> None:
    style = layer.style
    font_path, face_name = _select_font_file(style.font_stack, style.weight)
    if font_path is None:
        warnings.append({"code": "FONT_FALLBACK", "severity": "warn",
                         "message": f"no stack face found {style.font_stack}; "
                                    "bitmap fallback used"})
    faces.append(face_name)
    font = _load_font(font_path, style.size_px)
    spacing = int(style.size_px * (style.line_height - 1.0))
    probe = ImageDraw.Draw(base)
    max_w = int(base.width * layer.box_width)
    if style.max_width_px is not None:
        max_w = min(max_w, style.max_width_px)
    lines = _wrap_lines(probe, layer.text, font, max_w, spacing)
    widths, total_h, stroke_mask, core_mask = _raster_block_masks(
        probe, lines, font, style, spacing)

    pad = style.outline_px + 8
    block_w = stroke_mask.width - 2 * pad
    if style.align == "left":
        x0 = int(base.width * layer.center_x - max_w / 2
                 + (max_w - block_w) / 2)
    elif style.align == "right":
        x0 = int(base.width * layer.center_x + max_w / 2
                 - (max_w + block_w) / 2)
    else:
        x0 = int(base.width * layer.center_x - block_w / 2)
    y0 = int(base.height * layer.center_y - total_h / 2)
    ox, oy = x0 - pad, y0 - pad

    mask_size = stroke_mask.size
    grad_top = style.fill.rgba()
    grad_bottom = (style.gradient_to.rgba()
                   if style.gradient_to is not None else grad_top)
    if style.shadow_px > 0:
        _stamp_color(base, style.shadow.rgba(), stroke_mask,
                     (ox + style.shadow_px // 2, oy + style.shadow_px // 2))
    if style.outline_px > 0:
        # Outline ring first (stroke mask covers the core); the fill core
        # goes on top so the ring stays a ring instead of burying the fill.
        _stamp_color(base, style.outline.rgba(), stroke_mask, (ox, oy))
    if style.gradient_to is not None:
        grad = Image.new("RGBA", mask_size)
        gdraw = ImageDraw.Draw(grad)
        height = max(1, mask_size[1])
        for row in range(mask_size[1]):
            t = row / (height - 1) if height > 1 else 0.0
            gdraw.line([(0, row), (mask_size[0], row)],
                       fill=tuple(int(a + (b - a) * t)
                                  for a, b in zip(grad_top, grad_bottom,
                                                  strict=True)))
        _stamp(base, grad, core_mask, (ox, oy))
    else:
        _stamp_color(base, style.fill.rgba(), core_mask, (ox, oy))

    # Title-safe validation against the real raster block bounds.
    sleft, stop, sright, sbottom = canvas.safe_box()
    s = spec_scale
    safe = (int(sleft * s), int(stop * s),
            int(sright * s), int(sbottom * s))
    if ox < safe[0] or oy < safe[1] or ox + mask_size[0] > safe[2] \
            or oy + mask_size[1] > safe[3]:
        warnings.append({"code": "OUTSIDE_SAFE_AREA", "severity": "warn",
                         "message": "text block crosses the title-safe "
                                    "region; tighten box_width or move center"})


def export_thumbnail(result: ThumbnailResult, dest: str | Path,
                     fmt: str | None = None,
                     quality: int | None = None) -> Path:
    """Write the still; returns the destination path (never the source)."""
    out = Path(dest)
    image: Image.Image = result.image
    return image_dsp.export_image(image, out, fmt=fmt or "PNG",
                                  quality=quality or 90)


def render_and_export(spec: ThumbnailSpec, dest: str | Path,
                      frames: dict[str, Image.Image] | None = None) -> Path:
    """One-call deterministic still: compose then write to ``dest``."""
    result = render_thumbnail(spec, frames)
    return export_thumbnail(result, dest, fmt=spec.output_format,
                            quality=spec.quality)

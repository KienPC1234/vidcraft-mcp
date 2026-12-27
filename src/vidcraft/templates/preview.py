"""Deterministic offline template preview rasterizer (P04, Pillow only)."""
from __future__ import annotations

import io
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from vidcraft.render.design_tokens import (
    canvas_spec_for_aspect,
    resolve_font,
)
from vidcraft.templates.compiler import compile_template
from vidcraft.templates.schema import CompilationResult, CompileContext, TemplateSpec


def _font(size: int, face_path: str = "") -> Any:
    candidates = [face_path] if face_path else []
    candidates.extend(["DejaVu Sans", "Liberation Sans", "Arial"])
    for candidate in candidates:
        path = None
        if candidate and candidate.endswith((".ttf", ".otf")):
            from pathlib import Path

            p = Path(candidate)
            if p.is_file():
                path = p
        if path is None:
            path = resolve_font(candidate)
        if path is not None:
            try:
                return ImageFont.truetype(str(path), max(8, int(size)))
            except Exception:  # noqa: BLE001
                continue
    return ImageFont.load_default()


def render_template_preview(
    template_id_or_spec: str | TemplateSpec,
    *,
    aspect: str = "9:16",
    overrides: dict[str, Any] | None = None,
    brand_kit: Any | None = None,
    captions: list[Any] | None = None,
    long_edge: int = 480,
    compilation: CompilationResult | None = None,
) -> bytes:
    """Render a template's deterministic preview card to PNG bytes."""
    if compilation is None:
        canvas = canvas_spec_for_aspect(aspect)
        from vidcraft.templates.registry import get_template

        spec = (
            template_id_or_spec if isinstance(template_id_or_spec, TemplateSpec)
            else get_template(template_id_or_spec)
        )
        compilation = compile_template(
            spec,
            CompileContext(
                canvas_width=canvas.width, canvas_height=canvas.height,
                duration_frames=90, aspect=aspect,
                overrides=dict(overrides or {}),
                brand_kit=brand_kit,
                captions=list(captions or spec.example_inputs.get("captions") or []),
            ),
        )
    preview = compilation.preview
    cw = int(preview["canvas"]["width"])
    ch = int(preview["canvas"]["height"])
    scale = float(long_edge) / float(max(cw, ch))
    out_w = max(64, int(round(cw * scale)))
    out_h = max(64, int(round(ch * scale)))
    palette = preview.get("palette") or {}
    bg = str(palette.get("background") or "#0B0F17")
    surface = str(palette.get("surface") or "#151B26")
    accent = str(palette.get("accent") or "#FFB020")
    text_color = str(palette.get("text") or "#FFFFFF")
    outline = str(palette.get("outline") or "#000000")

    image = Image.new("RGB", (out_w, out_h), bg)
    draw = ImageDraw.Draw(image)
    # Subtle surface panel + accent strip.
    draw.rectangle([0, int(out_h * 0.42), out_w, out_h], fill=surface)
    strip_h = max(2, int(out_h * 0.012))
    draw.rectangle([0, 0, out_w, strip_h], fill=accent)
    # Safe-zone guide (thin, low contrast; intentionally deterministic).
    safe = preview.get("safe_box") or [0, 0, cw, ch]
    sx0 = int(round(float(safe[0]) * scale))
    sy0 = int(round(float(safe[1]) * scale))
    sx1 = int(round(float(safe[2]) * scale))
    sy1 = int(round(float(safe[3]) * scale))
    draw.rectangle([sx0, sy0, sx1, sy1], outline=accent, width=1)

    font_info = preview.get("font") or {}
    face_path = str(font_info.get("resolved_path") or "")

    def _draw_layout(layout: dict[str, Any] | None, *, fill_key: str) -> None:
        if not layout:
            return
        size = max(8, int(round(float(layout.get("font_size", 48)) * scale)))
        fnt = _font(size, face_path)
        x = int(round(float(layout.get("x", 0)) * scale))
        y = int(round(float(layout.get("y", 0)) * scale))
        lines = list(layout.get("lines") or [])
        line_h = max(1, int(round(size * float(layout.get("line_height", 1.15)))))
        fill = str(palette.get(fill_key) or text_color)
        for i, line in enumerate(lines):
            try:
                w = draw.textlength(line, font=fnt)
            except Exception:  # noqa: BLE001
                w = len(line) * size * 0.6
            draw.text(
                (x + max(0, (int(round(float(layout.get("width", 0)) * scale)) - int(w)) // 2),
                 y + i * line_h),
                line, font=fnt, fill=fill,
                stroke_width=max(1, int(round(size * 0.05))),
                stroke_fill=outline,
            )

    _draw_layout(preview.get("title"), fill_key="text")
    for caption in preview.get("captions") or []:
        _draw_layout(caption, fill_key="text")

    for overlay in preview.get("brand_overlays") or []:
        lw = max(12, int(round(cw * 0.12 * scale)))
        lh = max(8, int(round(lw * 9 / 16)))
        ox = int(round(float(overlay.get("x", 0)) * scale))
        oy = int(round(float(overlay.get("y", 0)) * scale))
        if overlay.get("role") == "watermark":
            draw.text((ox, oy), "WATERMARK", font=_font(max(8, lw // 4), face_path),
                      fill=accent)
        else:
            draw.rounded_rectangle([ox, oy, ox + lw, oy + lh], radius=max(2, lw // 8),
                                   fill=accent)
            draw.text((ox + max(2, lw // 6), oy + max(2, lh // 5)), "LOGO",
                      font=_font(max(8, lw // 4), face_path), fill=bg)

    # Footer label: template name + version + aspect.
    label = f"{compilation.template_name} v{compilation.template_version} · {compilation.aspect}"
    draw.text((max(6, int(out_w * 0.03)), max(4, out_h - max(14, int(out_h * 0.045)))),
              label, font=_font(max(8, int(out_h * 0.024)), face_path),
              fill=text_color)
    buf = io.BytesIO()
    image.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


__all__ = ["render_template_preview"]

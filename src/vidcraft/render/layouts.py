"""CPU layout compositors for multi-frame grids and PiP (EXP-17).

Reference implementations of the advanced compositing layouts (split
screens, grids, picture-in-picture) on caller-supplied ``PIL`` frames.
Same cover-fit semantics as the thumbnail pipeline; deterministic output.
The v1 overlay path remains the delivery renderer for timeline overlays —
these helpers serve previews, the hybrid demo, and CPU verification.
"""
from __future__ import annotations

from typing import Literal

from PIL import Image
from pydantic import BaseModel, Field

from vidcraft.domain.errors import err

GridKind = Literal["split_2h", "split_2v", "grid_2x2", "pip"]
Corner = Literal["bottom_right", "bottom_left", "top_right", "top_left"]


def _cover(img: Image.Image, w: int, h: int) -> Image.Image:
    frame = img.convert("RGBA")
    ratio = max(w / frame.width, h / frame.height)
    resized = frame.resize((max(1, int(frame.width * ratio)),
                            max(1, int(frame.height * ratio))),
                           Image.Resampling.LANCZOS)
    left = (resized.width - w) // 2
    top = (resized.height - h) // 2
    return resized.crop((left, top, left + w, top + h))


class GridSpec(BaseModel):
    """Typed grid/pip layout: cells tile the canvas, PiP floats a corner."""

    kind: GridKind = "split_2h"
    width: int = Field(default=1280, gt=0, le=8192)
    height: int = Field(default=720, gt=0, le=8192)
    margin_px: int = Field(default=0, ge=0, le=256)
    pip_scale: float = Field(default=0.25, ge=0.05, le=0.9)
    pip_corner: Corner = "bottom_right"
    background: str = Field(default="#000000")


class LayoutSpec(BaseModel):
    """Which frame goes where: ordered ids matching the frames list."""

    grid: GridSpec = Field(default_factory=GridSpec)
    order: list[str] = Field(default_factory=list)


def _cells(spec: GridSpec) -> list[tuple[int, int, int, int]]:
    """Cell boxes (x, y, w, h) for the grid kind."""
    w, h, m = spec.width, spec.height, spec.margin_px
    if spec.kind == "split_2h":
        cw = (w - m) // 2
        return [(0, 0, cw, h), (cw + m, 0, w - cw - m, h)]
    if spec.kind == "split_2v":
        ch = (h - m) // 2
        return [(0, 0, w, ch), (0, ch + m, w, h - ch - m)]
    if spec.kind == "grid_2x2":
        cw, ch = (w - m) // 2, (h - m) // 2
        return [(0, 0, cw, ch), (cw + m, 0, w - cw - m, ch),
                (0, ch + m, cw, h - ch - m),
                (cw + m, ch + m, w - cw - m, h - ch - m)]
    # pip: full-bleed base + corner box.
    pw, ph = int(w * spec.pip_scale), int(w * spec.pip_scale * 9 / 16)
    if spec.pip_corner == "bottom_right":
        box = (w - pw - m, h - ph - m, pw, ph)
    elif spec.pip_corner == "bottom_left":
        box = (m, h - ph - m, pw, ph)
    elif spec.pip_corner == "top_right":
        box = (w - pw - m, m, pw, ph)
    else:
        box = (m, m, pw, ph)
    return [(0, 0, w, h), box]


def _bg(spec: GridSpec) -> Image.Image:
    from vidcraft.render.design_tokens import Color
    return Image.new("RGBA", (spec.width, spec.height),
                     Color(hex=spec.background).rgba())


def compose_layout(frames: list[Image.Image], spec: LayoutSpec) -> Image.Image:
    """Tile ``frames`` into the layout cells (cover-fit, deterministic).

    Grid kinds need exactly len(cells) frames; pip needs exactly 2
    (base + inset). Raises ``SCHEMA`` otherwise — never silently drops.
    """
    cells = _cells(spec.grid)
    need = len(cells)
    if len(frames) != need:
        raise err("SCHEMA",
                  f"layout {spec.grid.kind} needs {need} frames, "
                  f"got {len(frames)}",
                  location={"kind": spec.grid.kind, "got": len(frames)},
                  suggestions=[{"hint": f"pass exactly {need} frames"}])
    base = _bg(spec.grid)
    if spec.grid.kind == "pip":
        x, y, w, h = cells[0]
        base.alpha_composite(_cover(frames[0], w, h), (x, y))
        x, y, w, h = cells[1]
        tile = Image.new("RGBA", base.size, (0, 0, 0, 0))
        tile.paste(_cover(frames[1], w, h), (x, y))
        return Image.alpha_composite(base, tile)
    for (x, y, w, h), frame in zip(cells, frames, strict=True):
        base.alpha_composite(_cover(frame, w, h), (x, y))
    return base


def pip_over(base: Image.Image, inset: Image.Image,
             corner: Corner = "bottom_right",
             scale: float = 0.25, margin_px: int = 40) -> Image.Image:
    """One-call PiP: base full-bleed, inset 16:9 box at a corner."""
    spec = LayoutSpec(grid=GridSpec(kind="pip", width=base.width,
                                    height=base.height,
                                    pip_scale=scale, pip_corner=corner,
                                    margin_px=margin_px))
    return compose_layout([base, inset], spec)

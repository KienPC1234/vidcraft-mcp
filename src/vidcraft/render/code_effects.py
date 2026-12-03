"""Deterministic CPU code-effects and two-input transitions (EXP-13/14).

A small, honest registry of source-frame effects (A->A) and transitions
(A+B+progress->output) executed on CPU with Pillow/NumPy. Every entry is a
pure function of (pixels, typed params): no wall-clock, no GPU, no browser.

Scope boundary: these are *code-effect* implementations in the ``fx.*`` /
``tx.*`` namespace for the v2 still/motion executor. Arbitrary VCM
``effect``/``transition`` roles (user JS/HTML) remain ``UNSUPPORTED`` until
the frame-input browser backend lands; the executor maps only registered ids
and refuses anything else by name.
"""
from __future__ import annotations

from typing import Any

import numpy as np
from PIL import Image, ImageFilter
from pydantic import BaseModel, Field, field_validator

from vidcraft.domain.errors import err
from vidcraft.render import compositing as comp


def _schema(message: str, location: dict[str, Any], hint: str):
    return err("SCHEMA", message, location=location,
               suggestions=[{"hint": hint}])


def _arr(img: Image.Image) -> np.ndarray:
    return np.asarray(img.convert("RGBA"))


def _img(a: np.ndarray) -> Image.Image:
    return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8), "RGBA")


# ---------------------------------------------------------------- effects


class PixelateParams(BaseModel):
    block_px: int = Field(default=16, ge=2, le=128)


def fx_pixelate(img: Image.Image, p: PixelateParams) -> Image.Image:
    small = img.resize((max(1, img.width // p.block_px),
                        max(1, img.height // p.block_px)),
                       Image.Resampling.BOX)
    return small.resize(img.size, Image.Resampling.NEAREST)


class RgbShiftParams(BaseModel):
    dx_px: int = Field(default=8, ge=0, le=64)
    dy_px: int = Field(default=0, ge=-64, le=64)


def fx_rgb_shift(img: Image.Image, p: RgbShiftParams) -> Image.Image:
    from PIL import ImageChops
    r, g, b, a = img.convert("RGBA").split()
    r = ImageChops.offset(r, p.dx_px, p.dy_px)
    b = ImageChops.offset(b, -p.dx_px, -p.dy_px)
    return Image.merge("RGBA", (r, g, b, a))


class ScanlinesParams(BaseModel):
    gap_px: int = Field(default=4, ge=2, le=16)
    strength: float = Field(default=0.35, ge=0.0, le=1.0)


def fx_scanlines(img: Image.Image, p: ScanlinesParams) -> Image.Image:
    a = _arr(img).astype(np.float32)
    rows = np.arange(img.height) % p.gap_px == 0
    a[rows, :, 0:3] *= (1.0 - p.strength)
    return _img(a)


class GlowParams(BaseModel):
    radius: float = Field(default=8.0, ge=1.0, le=32.0)
    strength: float = Field(default=0.5, ge=0.0, le=1.0)


def fx_glow(img: Image.Image, p: GlowParams) -> Image.Image:
    blurred = img.filter(ImageFilter.GaussianBlur(p.radius))
    return comp.blend(img, blurred, mode="screen", opacity=p.strength)


class PosterizeParams(BaseModel):
    bits: int = Field(default=3, ge=1, le=7)


def fx_posterize(img: Image.Image, p: PosterizeParams) -> Image.Image:
    from PIL import ImageOps
    rgb = ImageOps.posterize(img.convert("RGB"), p.bits)
    out = rgb.convert("RGBA")
    out.putalpha(img.convert("RGBA").getchannel("A"))
    return out


EFFECTS: dict[str, tuple[type[BaseModel], Any]] = {
    "fx.pixelate": (PixelateParams, fx_pixelate),
    "fx.rgb_shift": (RgbShiftParams, fx_rgb_shift),
    "fx.scanlines": (ScanlinesParams, fx_scanlines),
    "fx.glow": (GlowParams, fx_glow),
    "fx.posterize": (PosterizeParams, fx_posterize),
}


def apply_effect(effect_id: str, img: Image.Image,
                 params: dict[str, Any] | None = None) -> Image.Image:
    """Run a registered code effect; unknown ids raise ``UNSUPPORTED``."""
    entry = EFFECTS.get(effect_id)
    if entry is None:
        raise err("UNSUPPORTED",
                  f"code effect {effect_id!r} is not implemented",
                  location={"effect_id": effect_id},
                  suggestions=[{"hint": f"use one of {sorted(EFFECTS)}"}])
    model, fn = entry
    try:
        parsed = model(**(params or {}))
    except Exception as exc:
        raise _schema(f"invalid params for {effect_id}: {exc}",
                      {"effect_id": effect_id, "params": params or {}},
                      "check the param ranges in code_effects.EFFECTS") from exc
    return fn(img, parsed)


# ------------------------------------------------------------ transitions


class WipeParams(BaseModel):
    direction: str = Field(default="left")
    feather_px: int = Field(default=0, ge=0, le=256)

    @field_validator("direction")
    @classmethod
    def _check_dir(cls, v: str) -> str:
        if v not in ("left", "right", "up", "down"):
            raise ValueError("direction must be left|right|up|down")
        return v


def _wipe_mask(size: tuple[int, int], progress: float, direction: str,
               feather_px: int) -> Image.Image:
    w, h = size
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    if direction == "left":
        pos = xx / max(1, w)
    elif direction == "right":
        pos = 1.0 - xx / max(1, w)
    elif direction == "up":
        pos = yy / max(1, h)
    else:
        pos = 1.0 - yy / max(1, h)
    feather = max(0.0, feather_px / max(1, max(w, h)))
    edge = progress
    # Contract (see apply_transition): progress 0 = all A, 1 = all B, so the
    # mask selects B where the sweep has already passed (pos <= edge).
    m = np.clip((edge - pos) / max(1e-6, feather or 1e-6), 0, 1) \
        if feather else (pos <= edge).astype(np.float32)
    return Image.fromarray((m * 255).astype(np.uint8), "L")


def tx_crossfade(a: Image.Image, b: Image.Image, progress: float,
                 params: dict[str, Any]) -> Image.Image:
    return comp.blend(a, b, mode="normal", opacity=progress)


def tx_wipe(a: Image.Image, b: Image.Image, progress: float,
            params: dict[str, Any]) -> Image.Image:
    # Exact endpoints (no 1px boundary seam): 0 = all A, 1 = all B.
    if progress <= 0.0:
        return a.convert("RGBA")
    if progress >= 1.0:
        return b.convert("RGBA")
    p = WipeParams(**params)
    mask = _wipe_mask(a.size, progress, p.direction, p.feather_px)
    base = a.convert("RGBA")
    tile = Image.new("RGBA", base.size, (0, 0, 0, 0))
    tile.paste(b.convert("RGBA"), (0, 0), mask)
    return Image.alpha_composite(base, tile)


def tx_dip_black(a: Image.Image, b: Image.Image, progress: float,
                 params: dict[str, Any]) -> Image.Image:
    black = Image.new("RGBA", a.size, (0, 0, 0, 255))
    if progress < 0.5:
        return comp.blend(a.convert("RGBA"), black, opacity=progress * 2.0)
    return comp.blend(black, b.convert("RGBA"),
                      opacity=(progress - 0.5) * 2.0)


TRANSITIONS: dict[str, Any] = {
    "tx.crossfade": tx_crossfade,
    "tx.wipe": tx_wipe,
    "tx.dip_black": tx_dip_black,
}


def apply_transition(transition_id: str, a: Image.Image, b: Image.Image,
                     progress: float,
                     params: dict[str, Any] | None = None) -> Image.Image:
    """Run a registered two-input transition; unknown ids -> ``UNSUPPORTED``."""
    fn = TRANSITIONS.get(transition_id)
    if fn is None:
        raise err("UNSUPPORTED",
                  f"code transition {transition_id!r} is not implemented",
                  location={"transition_id": transition_id},
                  suggestions=[{"hint": f"use one of {sorted(TRANSITIONS)}"}])
    if not 0.0 <= progress <= 1.0:
        raise _schema(f"progress {progress} out of 0..1",
                      {"progress": progress},
                      "progress runs 0 (all A) to 1 (all B)")
    aa, bb = a.convert("RGBA"), b.convert("RGBA")
    if aa.size != bb.size:
        raise _schema(f"A/B size mismatch {aa.size} vs {bb.size}",
                      {"a": list(aa.size), "b": list(bb.size)},
                      "fit both inputs to one canvas first")
    return fn(aa, bb, progress, dict(params or {}))

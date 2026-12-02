"""Alpha + color compositing contracts (EXP-15).

Straight vs premultiplied alpha, six blend modes, and track-matte
application — one module shared by the thumbnail renderer, the v2 still
executor, and the hybrid demo. sRGB-direct blending is documented as
gamma-approximate (see `frame_ports`); linear-light blending stays a
future slice and is never silently substituted.

All functions take and return ``RGBA`` ``PIL`` images; ``apply_matte``
interprets a ``gray8`` matte (white = keep).
"""
from __future__ import annotations

from typing import Literal

import numpy as np
from PIL import Image

BlendMode = Literal["normal", "multiply", "screen", "overlay",
                    "darken", "lighten", "add"]


def _f32(img: Image.Image) -> np.ndarray:
    return np.asarray(img.convert("RGBA"), dtype=np.float32) / 255.0


def _u8(arr: "np.ndarray") -> Image.Image:
    return Image.fromarray(
        (np.clip(arr, 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8), "RGBA")


def to_premultiplied(img: Image.Image) -> Image.Image:
    """Straight -> premultiplied (RGB already scaled by alpha)."""
    a = _f32(img)
    a[..., 0:3] *= a[..., 3:4]
    return _u8(a)


def from_premultiplied(img: Image.Image) -> Image.Image:
    """Premultiplied -> straight (divides by alpha; 0-alpha stays black)."""
    a = _f32(img)
    alpha = a[..., 3:4]
    rgb = np.where(alpha > 1e-6, a[..., 0:3] / np.maximum(alpha, 1e-6), 0.0)
    out = np.dstack([rgb, a[..., 3]])
    return _u8(out)


def blend(base: Image.Image, over: Image.Image, mode: BlendMode = "normal",
          opacity: float = 1.0) -> Image.Image:
    """Composite ``over`` onto ``base`` (straight alpha, sRGB-direct).

    Sizes must match; opacity scales the over layer's alpha. Unknown modes
    raise ``ValueError`` so callers map it to ``UNSUPPORTED`` — never a
    silent fade.
    """
    if mode not in ("normal", "multiply", "screen", "overlay",
                    "darken", "lighten", "add"):
        raise ValueError(f"blend mode {mode!r} is not implemented")
    if not 0.0 <= opacity <= 1.0:
        raise ValueError(f"opacity {opacity} out of 0..1")
    b = _f32(base.convert("RGBA"))
    o = _f32(over.convert("RGBA"))
    if o.shape != b.shape:
        raise ValueError(f"size mismatch {o.shape} vs {b.shape}; fit first")
    ob, og = b[..., 0:3], o[..., 0:3]
    if mode == "normal":
        blended = og
    elif mode == "multiply":
        blended = ob * og
    elif mode == "screen":
        blended = 1.0 - (1.0 - ob) * (1.0 - og)
    elif mode == "overlay":
        blended = np.where(ob <= 0.5, 2 * ob * og,
                           1.0 - 2 * (1.0 - ob) * (1.0 - og))
    elif mode == "darken":
        blended = np.minimum(ob, og)
    elif mode == "lighten":
        blended = np.maximum(ob, og)
    else:  # add
        blended = np.clip(ob + og, 0.0, 1.0)
    alpha_o = (o[..., 3:4] * opacity)
    out_rgb = blended * alpha_o + ob * (1.0 - alpha_o)
    out_a = alpha_o[..., 0] + b[..., 3] * (1.0 - alpha_o[..., 0])
    return _u8(np.dstack([out_rgb, out_a]))


def apply_matte(image: Image.Image, matte: Image.Image,
                invert: bool = False) -> Image.Image:
    """Apply a gray8 track matte as the image alpha (white = keep)."""
    m = np.asarray(matte.convert("L"), dtype=np.float32) / 255.0
    if invert:
        m = 1.0 - m
    arr = _f32(image)
    if m.shape != arr.shape[:2]:
        raise ValueError("matte size must match the image size")
    arr[..., 3] *= m
    return _u8(arr)


def matte_from_luma(image: Image.Image) -> Image.Image:
    """Derive a keep-matte from luma (helper for luma-matte transitions)."""
    return image.convert("L")

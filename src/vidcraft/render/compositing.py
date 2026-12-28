"""Alpha + color compositing contracts (EXP-15 / W12-03).

Straight vs premultiplied alpha normalization, six blend modes, and track-matte
application — one module shared by the thumbnail renderer, the v2 still
executor, and the hybrid compositor.

Alpha convention
----------------
Canonical compositing in VIDCraft uses **straight** (unpremultiplied /
unassociated) RGBA in sRGB. Captures or assets encoded with **premultiplied**
(associated) alpha already have their RGB channels scaled by alpha; blending
them directly as straight alpha multiplies RGB by alpha a second time and
creates a dark halo on translucent pixels. Callers with premultiplied inputs
must pass ``alpha_mode="premultiplied"`` to :func:`composite_rgba` (or call
:func:`from_premultiplied` explicitly) before compositing.

sRGB-direct blending is gamma-approximate (documented in the straight-alpha
rendering contract); linear-light blending stays a future slice and is never
silently substituted.

All functions take and return ``RGBA`` ``PIL`` images; ``apply_matte``
interprets a ``gray8`` matte (white = keep).
"""
from __future__ import annotations

from typing import Literal

import numpy as np
from PIL import Image, ImageFilter, ImageOps

AlphaMode = Literal["straight", "premultiplied"]
BlendMode = Literal["normal", "multiply", "screen", "overlay",
                    "darken", "lighten", "add"]
MatteMode = Literal["alpha", "alpha_inv", "luma", "luma_inv"]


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


def _blend_rgba(base: Image.Image, over: Image.Image, mode: BlendMode = "normal",
                opacity: float = 1.0) -> Image.Image:
    """Shared straight-alpha RGBA compositor."""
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


def blend(base: Image.Image, over: Image.Image, mode: BlendMode = "normal",
          opacity: float = 1.0) -> Image.Image:
    """Composite ``over`` onto ``base`` (straight alpha, sRGB-direct).

    Sizes must match; opacity scales the over layer's alpha. Unknown modes
    raise ``ValueError`` so callers map it to ``UNSUPPORTED`` — never a
    silent fade.
    """
    return _blend_rgba(base, over, mode=mode, opacity=opacity)


def composite_rgba(
    base: Image.Image,
    over: Image.Image,
    *,
    alpha_mode: AlphaMode = "straight",
    blend: BlendMode = "normal",
    opacity: float = 1.0,
) -> Image.Image:
    """Composite ``over`` onto ``base`` with explicit alpha-mode normalization.

    Converts ``premultiplied`` overlays via :func:`from_premultiplied` into
    canonical straight RGBA before blending so zero double-premultiplication or
    black halo occurs on translucent edges.
    """
    if alpha_mode not in ("straight", "premultiplied"):
        raise ValueError(f"alpha_mode {alpha_mode!r} must be 'straight' or 'premultiplied'")
    normalized = from_premultiplied(over) if alpha_mode == "premultiplied" else over
    return _blend_rgba(base, normalized, mode=blend, opacity=opacity)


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


def apply_track_matte(
    image: Image.Image,
    matte: Image.Image,
    *,
    mode: MatteMode = "luma",
    feather_px: float = 0.0,
) -> Image.Image:
    """Apply an alpha/luma track matte (optional inversion & Gaussian feather).

    ``alpha`` and ``alpha_inv`` extract the alpha channel of ``matte``;
    ``luma`` and ``luma_inv`` convert ``matte`` to 8-bit luma. When
    ``feather_px > 0``, ``ImageFilter.GaussianBlur(feather_px)`` softens the
    extracted mask before multiplying it into ``image``'s alpha channel.
    """
    if mode not in ("alpha", "alpha_inv", "luma", "luma_inv"):
        raise ValueError(f"matte mode {mode!r} must be alpha|alpha_inv|luma|luma_inv")
    feather = float(feather_px)
    if feather < 0.0:
        raise ValueError(f"feather_px {feather} must be >= 0")
    if matte.size != image.size:
        raise ValueError("matte size must match the image size")
    if mode in ("alpha", "alpha_inv"):
        mask_img = matte.convert("RGBA").getchannel("A")
    else:
        mask_img = matte.convert("L")
    if mode in ("alpha_inv", "luma_inv"):
        mask_img = ImageOps.invert(mask_img)
    if feather > 0.0:
        mask_img = mask_img.filter(ImageFilter.GaussianBlur(radius=feather))
    m = np.asarray(mask_img, dtype=np.float32) / 255.0
    arr = _f32(image)
    arr[..., 3] *= m
    return _u8(arr)


def matte_from_luma(image: Image.Image) -> Image.Image:
    """Derive a keep-matte from luma (helper for luma-matte transitions)."""
    return image.convert("L")

"""Pillow/NumPy image executor: the still-photo twin of the ffmpeg segment path.

The SAME validated edit stack (domain.image_edits) drives both executors:
ffmpeg filters for video timeline segments, Pillow here for standalone photo
export, batch jobs, and before/after reviews (v3.4 §5). No ML, no segmentation
models — manual masks and histogram statistics only.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image, ImageEnhance


def apply_stack(img: Image.Image, stack: list[dict]) -> Image.Image:
    """Apply a validated + normalized stack. Geometry first (already ordered)."""
    for item in stack:
        name, p = item["op"], item["params"]
        if name == "crop_rect":
            x, y, w, h = p["rect_norm"]
            W, H = img.size
            img = img.crop((int(x * W), int(y * H),
                            int((x + w) * W), int((y + h) * H)))
        elif name == "rotate":
            img = _straighten(img, p["degrees"], bool(p.get("auto_crop", False)))
        elif name == "sharpen":
            from PIL import ImageFilter as _IF

            img = img.filter(_IF.UnsharpMask(radius=max(0.1, p["radius"]),
                                             percent=int(max(0.0, p["amount"]) * 100),
                                             threshold=0))
        elif name == "denoise":
            from PIL import ImageFilter as _IF

            r = max(0.0, min(1.0, p["strength"])) * 2.0
            if r > 0:
                img = img.filter(_IF.GaussianBlur(r))
        elif name == "vignette":
            img = _vignette(img, p["strength"])
        elif name == "grain":
            img = _grain(img, p["amount"])
        elif name == "flip":
            d = p.get("direction", "h")
            if d in ("h", "hv"):
                img = img.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            if d in ("v", "hv"):
                img = img.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        elif name == "exposure":
            img = ImageEnhance.Brightness(img).enhance(1.0 + p["ev"] / 3.0)
        elif name == "brightness":
            img = ImageEnhance.Brightness(img).enhance(1.0 + p["value"])
        elif name == "contrast":
            img = ImageEnhance.Contrast(img).enhance(max(0.0, p["value"]))
        elif name == "saturation":
            img = ImageEnhance.Color(img).enhance(max(0.0, p["value"]))
        elif name == "grayscale":
            img = img.convert("L").convert("RGB")
        elif name == "warm":
            img = _warm(img, p["value"])
        elif name == "white_balance":
            img = _white_balance(img, p["temp"], p.get("tint", 0.0))
        elif name == "hsl":
            img = _hsl(img, p["hue_deg"], p["saturation"], p["lightness"])
        elif name == "levels":
            img = _levels(img, p["black"], p["white"], p["gamma"])
        elif name == "curves":
            img = _apply_curves(img, p["channel"], p["points"])
        elif name == "masked_tone":
            img = _apply_masked_tone(img, p)
        elif name == "sharpen":
            from PIL import ImageFilter as _IF

            img = img.filter(_IF.UnsharpMask(radius=max(0.5, p.get("radius", 2.0)),
                                             percent=int(max(0.0, p.get("amount", 1.0)) * 100),
                                             threshold=0))
        elif name == "denoise":
            from PIL import ImageFilter as _IF

            r = max(0.0, min(1.0, p.get("strength", 0.0))) * 2.0
            if r > 0:
                img = img.filter(_IF.GaussianBlur(r))
        elif name == "vignette":
            img = _apply_masked_tone(img, {"shape": "ellipse",
                                           "rect_norm": [0.0, 0.0, 1.0, 1.0],
                                           "feather_px": 60,
                                           "invert": True, "effect": "darken",
                                           "value": 1.4 * max(0.0, min(1.0, p.get("strength", 0.5)))})
        elif name == "grain":
            img = _grain(img, p.get("amount", 0.3))
    return img


def _straighten(img: Image.Image, degrees: float, auto_crop: bool) -> Image.Image:
    """Rotate (Pillow is CCW-positive, so negate to match ffmpeg's CW sense)
    and optionally crop away the empty corners (straighten)."""
    out = img.rotate(-degrees, expand=True, resample=Image.Resampling.BICUBIC, fillcolor=(0, 0, 0))
    if not auto_crop or abs(degrees) < 1e-9:
        return out
    from vidcraft.domain.image_edits import inscribed_scale

    s = inscribed_scale(*img.size, degrees)
    W, H = out.size
    cw, ch = max(1, int(img.size[0] * s) - 2), max(1, int(img.size[1] * s) - 2)
    left, top = (W - cw) // 2, (H - ch) // 2
    return out.crop((left, top, left + cw, top + ch))


def _vignette(img: Image.Image, strength: float) -> Image.Image:
    """Darken the corners with a smooth radial falloff (0 = off)."""
    if strength <= 0:
        return img
    import math

    base = img.convert("RGB")
    W, H = base.size
    ys, xs = np.mgrid[0:H, 0:W].astype(np.float32)
    dx = (xs - W / 2.0) / (W / 2.0)
    dy = (ys - H / 2.0) / (H / 2.0)
    dist = np.sqrt(dx * dx + dy * dy) / math.sqrt(2.0)
    shade = np.clip(1.0 - np.clip(dist, 0.0, 1.0) ** 2 * min(1.0, max(0.0, strength)), 0.0, 1.0)
    a = (np.asarray(base).astype(np.float32) * shade[:, :, None]).astype(np.uint8)
    return Image.fromarray(a, "RGB")


def _grain(img: Image.Image, amount: float) -> Image.Image:
    """Monochrome film grain. amount in [0, 1]; deterministic seed per size
    so previews and exports match."""
    if amount <= 0:
        return img
    rng = np.random.default_rng(1234)
    a = np.asarray(img.convert("RGB")).astype(np.float32)
    noise = rng.normal(0.0, 1.0, a.shape[:2])[..., None]
    a = np.clip(a + noise * 18.0 * min(1.0, max(0.0, amount)), 0, 255)
    return Image.fromarray(a.astype(np.uint8), "RGB")


def _warm(img: Image.Image, w: float) -> Image.Image:
    """Normalized warm/cool shift. Documented UI delta, NOT Kelvin."""
    a = np.asarray(img.convert("RGB")).astype(np.float32)
    a[:, :, 0] = np.clip(a[:, :, 0] * (1.0 + 0.10 * w), 0, 255)
    a[:, :, 2] = np.clip(a[:, :, 2] * (1.0 - 0.10 * w), 0, 255)
    return Image.fromarray(a.astype(np.uint8), "RGB")


def _white_balance(img: Image.Image, temp: float, tint: float) -> Image.Image:
    """Two-axis balance: temp warms/cools (R/B), tint shifts green/magenta.

    Normalized UI deltas, NOT Kelvin. temp reuses the warm gain so stacks
    combining warm + white_balance stay predictable.
    """
    a = np.asarray(img.convert("RGB")).astype(np.float32)
    a[:, :, 0] = np.clip(a[:, :, 0] * (1.0 + 0.10 * temp), 0, 255)
    a[:, :, 2] = np.clip(a[:, :, 2] * (1.0 - 0.10 * temp), 0, 255)
    a[:, :, 1] = np.clip(a[:, :, 1] * (1.0 + 0.10 * tint), 0, 255)
    return Image.fromarray(a.astype(np.uint8), "RGB")


def _hsl(img: Image.Image, hue_deg: float, saturation: float,
         lightness: float) -> Image.Image:
    """Hue rotate (degrees) + saturation scale + lightness lift, via HSV.

    Pillow HSV hue spans 0..255 (= 0..360 deg); S/V span 0..255.
    """
    hsv = img.convert("RGB").convert("HSV")
    h, s, v = hsv.split()
    ha = (np.asarray(h, dtype=np.int16)
          + round(hue_deg / 360.0 * 255)) % 256
    sa = np.clip(np.asarray(s, dtype=np.float32) * saturation, 0, 255)
    va = np.clip(np.asarray(v, dtype=np.float32)
                 + lightness * 255.0, 0, 255)
    out = Image.merge("HSV", (Image.fromarray(ha.astype(np.uint8), "L"),
                              Image.fromarray(sa.astype(np.uint8), "L"),
                              Image.fromarray(va.astype(np.uint8), "L")))
    rgb = out.convert("RGB")
    if img.mode == "RGBA":
        rgb = rgb.convert("RGBA")
        rgb.putalpha(img.getchannel("A"))
    return rgb


def _levels(img: Image.Image, black: float, white: float,
            gamma: float) -> Image.Image:
    """Black/white point + gamma via an interpolated LUT (all channels)."""
    xs = np.array([black, white]) * 255.0
    lut = np.interp(np.arange(256), xs, [0.0, 255.0]) / 255.0
    lut = np.clip(lut, 0.0, 1.0) ** (1.0 / max(0.1, gamma)) * 255.0
    lut = lut.astype(np.uint8)
    a = np.array(img.convert("RGB"))  # writable copy (asarray may be read-only)
    for ch in range(3):
        a[:, :, ch] = lut[a[:, :, ch]]
    rgb = Image.fromarray(a, "RGB")
    if img.mode == "RGBA":
        out = rgb.convert("RGBA")
        out.putalpha(img.getchannel("A"))
        return out
    return rgb


def _apply_curves(img: Image.Image, channel: str, points: list) -> Image.Image:
    """Per-channel tone curve via interpolated LUT. Monotonic x enforced."""
    xs = np.array([p[0] for p in points]) * 255.0
    ys = np.array([p[1] for p in points]) * 255.0
    lut = np.interp(np.arange(256), xs, ys).astype(np.uint8)
    a = np.asarray(img.convert("RGB"))
    chans = {"r": 0, "g": 1, "b": 2}
    if channel == "rgb":
        for ch in range(3):
            a[:, :, ch] = lut[a[:, :, ch]]
    else:
        ch = chans[channel]
        a[:, :, ch] = lut[a[:, :, ch]]
    return Image.fromarray(a, "RGB")


def _mask_layer(img: Image.Image, p: dict) -> Image.Image:
    """Feathered selection mask (L mode). White = effect applies."""
    from PIL import ImageDraw, ImageFilter

    W, H = img.size
    mask = Image.new("L", (W, H), 0)
    d = ImageDraw.Draw(mask)
    shape = p["shape"]
    if shape == "linear":
        import math

        ang = math.radians(p.get("angle_deg", 0.0))
        ys, xs = np.mgrid[0:H, 0:W].astype(np.float32)
        proj = xs * math.cos(ang) + ys * math.sin(ang)
        lo, hi = float(proj.min()), float(proj.max())
        ramp = ((proj - lo) / (hi - lo or 1.0) * 255.0).astype(np.uint8)
        mask = Image.fromarray(ramp, "L")
    elif shape == "polygon":
        pts = [(float(q[0]) * W, float(q[1]) * H) for q in p.get("points", [])]
        if len(pts) >= 3:
            d.polygon(pts, fill=255)
    else:
        x, y, w, h = p["rect_norm"]
        box = [int(x * W), int(y * H), int((x + w) * W), int((y + h) * H)]
        if shape == "ellipse":
            d.ellipse(box, fill=255)
        elif shape == "polygon":
            pts = [(int(q[0] * W), int(q[1] * H)) for q in p.get("points", [])]
            if len(pts) >= 3:
                d.polygon(pts, fill=255)
        else:
            d.rectangle(box, fill=255)
    feather = int(p.get("feather_px", 20))
    if feather > 0:
        mask = mask.filter(ImageFilter.GaussianBlur(min(feather, 100)))
    if p.get("invert"):
        mask = Image.eval(mask, lambda v: 255 - v)
    return mask


def _apply_masked_tone(img: Image.Image, p: dict) -> Image.Image:
    """Local adjustment: full-frame effect composited through a feathered mask.
    The base feedback loop is base -> masked -> next op, matching the
    ffmpeg path semantics (same stack, same order)."""
    from PIL import ImageFilter

    base = img.convert("RGB")
    effect, value = p["effect"], float(p["value"])
    if effect == "blur":
        adjusted = base.filter(ImageFilter.GaussianBlur(min(max(value, 0.0), 50.0)))
    else:
        ev = value if effect == "brighten" else -value
        adjusted = ImageEnhance.Brightness(base).enhance(max(0.05, 2.0 ** max(-2.0, min(2.0, ev))))
    mask = _mask_layer(base, p)
    return Image.composite(adjusted, base, mask)


def match_reference(src: Image.Image, ref: Image.Image) -> Image.Image:
    """Non-ML color match (Reinhard mean/std transfer in LAB).

    Matches overall exposure/WB mood between shots. It cannot know skin tone
    or brand colors — callers must offer manual lock regions and review
    (v3.4 §6.4). Both images are downscaled internally for speed.
    """
    import cv2

    a = np.asarray(src.convert("RGB").resize((256, 256)))
    b = np.asarray(ref.convert("RGB").resize((256, 256)))
    la = cv2.cvtColor(a, cv2.COLOR_RGB2LAB).astype(np.float32)
    lb = cv2.cvtColor(b, cv2.COLOR_RGB2LAB).astype(np.float32)
    out = np.empty_like(la)
    for ch in range(3):
        ma, sa = la[:, :, ch].mean(), la[:, :, ch].std() + 1e-6
        mb, sb = lb[:, :, ch].mean(), lb[:, :, ch].std()
        out[:, :, ch] = (la[:, :, ch] - ma) * (sb / sa) + mb
    out = np.clip(out, 0, 255).astype(np.uint8)
    matched_small = Image.fromarray(cv2.cvtColor(out, cv2.COLOR_LAB2RGB), "RGB")
    # transfer the look, not the pixels: per-channel LUT from small pair
    lut = _channel_luts(a, np.asarray(matched_small))
    full = np.asarray(src.convert("RGB"))
    return Image.fromarray(_apply_luts(full, lut), "RGB")


def _channel_luts(src_small: np.ndarray, dst_small: np.ndarray) -> list[np.ndarray]:
    luts = []
    for ch in range(3):
        hist_src, _ = np.histogram(src_small[:, :, ch], bins=256, range=(0, 255))
        hist_dst, _ = np.histogram(dst_small[:, :, ch], bins=256, range=(0, 255))
        cdf_src = np.cumsum(hist_src).astype(np.float64)
        cdf_src /= cdf_src[-1] + 1e-9
        cdf_dst = np.cumsum(hist_dst).astype(np.float64)
        cdf_dst /= cdf_dst[-1] + 1e-9
        luts.append(np.searchsorted(cdf_dst, cdf_src).astype(np.uint8))
    return luts


def _apply_luts(full: np.ndarray, luts: list[np.ndarray]) -> np.ndarray:
    out = np.empty_like(full)
    for ch in range(3):
        out[:, :, ch] = luts[ch][full[:, :, ch]]
    return out


def before_after(src: Image.Image, edited: Image.Image) -> Image.Image:
    """Side-by-side comparison at a common height for agent/UI review."""
    h = min(src.height, edited.height, 720)
    left = _fit_height(src, h)
    right = _fit_height(edited, h)
    sheet = Image.new("RGB", (left.width + right.width + 8, h), (16, 16, 16))
    sheet.paste(left, (0, (h - left.height) // 2))
    sheet.paste(right, (left.width + 8, (h - right.height) // 2))
    return sheet


def _fit_height(img: Image.Image, h: int) -> Image.Image:
    w = max(1, int(img.width * h / max(1, img.height)))
    return img.resize((w, h), Image.Resampling.LANCZOS)


def export_image(img: Image.Image, dest: Path, fmt: str = "JPEG",
                 quality: int = 85) -> Path:
    """Write a standalone edited photo. Never overwrites the source by design
    (callers pass an explicit new path). Strips GPS on share."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fmt = fmt.upper()
    if fmt in ("JPG", "JPEG"):
        rgb = img.convert("RGB")
        exif = rgb.getexif()
        for tag in ("GPSInfo",):
            tid = {v: k for k, v in Image.ExifTags.TAGS.items()}.get(tag)
            if tid is not None and tid in exif:
                del exif[tid]
        rgb.save(dest, "JPEG", quality=max(1, min(100, quality)), exif=exif)
    elif fmt == "PNG":
        img.save(dest, "PNG")
    elif fmt == "WEBP":
        img.save(dest, "WEBP", quality=max(1, min(100, quality)))
    else:
        raise ValueError(f"unsupported export format: {fmt}")
    return dest

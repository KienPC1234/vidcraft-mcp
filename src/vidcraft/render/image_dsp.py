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
            img = img.rotate(-p["degrees"], expand=True,
                             resample=Image.BICUBIC, fillcolor=(0, 0, 0))
        elif name == "flip":
            d = p.get("direction", "h")
            if d in ("h", "hv"):
                img = img.transpose(Image.FLIP_LEFT_RIGHT)
            if d in ("v", "hv"):
                img = img.transpose(Image.FLIP_TOP_BOTTOM)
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
    return img


def _warm(img: Image.Image, w: float) -> Image.Image:
    """Normalized warm/cool shift. Documented UI delta, NOT Kelvin."""
    a = np.asarray(img.convert("RGB")).astype(np.float32)
    a[:, :, 0] = np.clip(a[:, :, 0] * (1.0 + 0.10 * w), 0, 255)
    a[:, :, 2] = np.clip(a[:, :, 2] * (1.0 - 0.10 * w), 0, 255)
    return Image.fromarray(a.astype(np.uint8), "RGB")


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
    return img.resize((w, h), Image.LANCZOS)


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
            if tid in exif:
                del exif[tid]
        rgb.save(dest, "JPEG", quality=max(1, min(100, quality)), exif=exif)
    elif fmt == "PNG":
        img.save(dest, "PNG")
    elif fmt == "WEBP":
        img.save(dest, "WEBP", quality=max(1, min(100, quality)))
    else:
        raise ValueError(f"unsupported export format: {fmt}")
    return dest

"""Bounded image-sequence inspection and lossless FFmpeg handoff.

External animation tools commonly export a numbered PNG sequence instead of a
movie.  This module validates frame ordering/geometry without decoding every
frame into memory, then hands the sequence to FFmpeg (QTRLE/ARGB ``.mov``) so
the existing video timeline/render path can consume it.  EXR is intentionally
out of scope for this phase (no new colour pipeline).
"""
from __future__ import annotations

import re
from fractions import Fraction
from pathlib import Path
from typing import Any

from vidcraft.domain.errors import err
from vidcraft.settings import Settings, is_path_allowed

MAX_SEQUENCE_FRAMES = 10_000
MAX_SEQUENCE_SIDE = 8192
SEQUENCE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")
_UNSUPPORTED_SEQUENCE_EXTENSIONS = frozenset({".exr", ".dpx", ".tif", ".tiff"})
_TRAILING_DIGITS = re.compile(r"^(?P<prefix>.*?)(?P<num>\d+)$")


def parse_fps(text: str) -> tuple[int, int]:
    """Parse an explicit rational/decimal frame rate into (num, den)."""
    raw = str(text or "").strip()
    if not raw:
        raise err("SCHEMA", "Image sequences need an explicit fps (for example '24' or '24/1')",
                  location={"fps": text},
                  suggestions=[{"hint": "pass fps as a rational string like '30000/1001'"}])
    try:
        rate = Fraction(raw)
    except (ValueError, ZeroDivisionError):
        raise err("SCHEMA", f"Invalid sequence fps: {text!r}",
                  location={"fps": text},
                  suggestions=[{"hint": "use an integer ('24') or rational ('24/1') frame rate"}]) from None
    if rate <= 0 or rate > 240:
        raise err("SCHEMA", f"Sequence fps out of range: {text!r}",
                  location={"fps": text},
                  details={"fps": raw, "max_fps": 240})
    return rate.numerator, rate.denominator


def _check_cancelled(is_cancelled) -> None:
    if is_cancelled is not None and is_cancelled():
        from vidcraft.storage.jobs import Cancelled

        raise Cancelled("cancelled during image sequence inspection")


def scan_image_sequence(
    s: Settings,
    directory: Path,
    *,
    fps: str,
    start_frame: int,
    max_frames: int = MAX_SEQUENCE_FRAMES,
    is_cancelled=None,
) -> dict[str, Any]:
    """Validate a numbered image sequence and return a compact description.

    Frames are inspected one at a time (headers verified, never retained as
    decoded images).  Missing/duplicate numbers, mixed extensions, symlinks,
    inconsistent dimensions and oversized side/frame counts are rejected with
    actionable detail instead of being silently padded or reordered.
    """
    fps_num, fps_den = parse_fps(fps)
    if start_frame is None or int(start_frame) < 0:
        raise err("SCHEMA", "Image sequences need an explicit non-negative start_frame",
                  location={"start_frame": start_frame})
    start = int(start_frame)
    if int(max_frames) <= 0:
        raise err("SCHEMA", "max_frames must be > 0", location={"max_frames": max_frames})
    try:
        root = Path(directory).expanduser().resolve()
    except Exception:  # noqa: BLE001
        raise err("POLICY", f"Sequence path is not valid: {directory}",
                  location={"path": str(directory)}) from None
    if not is_path_allowed(s, root):
        raise err("POLICY", f"Sequence directory outside approved roots: {directory}",
                  location={"path": str(directory)},
                  suggestions=[{"hint": "place frames inside the workspace or set VIDCRAFT_ALLOWED_ROOTS"}])
    if not root.is_dir():
        raise err("NOT_FOUND", f"Sequence directory not found: {directory}",
                  location={"path": str(directory)})
    all_image_exts = {p.suffix.lower() for p in root.iterdir()
                      if p.is_file() and p.suffix.lower() in set(SEQUENCE_EXTENSIONS) | _UNSUPPORTED_SEQUENCE_EXTENSIONS}
    if all_image_exts & _UNSUPPORTED_SEQUENCE_EXTENSIONS:
        raise err("UNSUPPORTED",
                  "EXR/TIFF image sequences are not supported in this phase",
                  location={"path": str(directory)},
                  details={"unsupported_extensions": sorted(all_image_exts & _UNSUPPORTED_SEQUENCE_EXTENSIONS)},
                  suggestions=[{"hint": "export a PNG sequence (alpha preserved) and retry"}])
    if len(all_image_exts) > 1:
        raise err("MEDIA", "Sequence directory mixes image extensions",
                  location={"path": str(directory)},
                  details={"reason": "SEQUENCE_MIXED_EXTENSIONS",
                           "extensions": sorted(all_image_exts)})
    if not all_image_exts:
        raise err("NOT_FOUND", "No supported image frames found in directory",
                  location={"path": str(directory)},
                  details={"supported_extensions": list(SEQUENCE_EXTENSIONS)})
    ext = next(iter(all_image_exts))
    entries: list[tuple[int, int, Path, str, str]] = []
    prefixes: set[str] = set()
    paddings: set[int] = set()
    seen_numbers: dict[int, str] = {}
    duplicates: list[dict[str, Any]] = []
    for p in sorted(root.iterdir(), key=lambda x: x.name):
        if p.suffix.lower() != ext:
            continue
        if p.is_symlink():
            raise err("POLICY", f"Sequence frame must not be a symlink: {p.name}",
                      location={"path": str(p)},
                      suggestions=[{"hint": "copy real frame files into the sequence directory"}])
        if not p.is_file():
            raise err("MEDIA", f"Sequence frame is not a regular file: {p.name}",
                      location={"path": str(p)},
                      details={"reason": "SEQUENCE_FRAME_NOT_REGULAR"})
        if not p.resolve().is_relative_to(root):
            raise err("POLICY", f"Sequence frame escapes the sequence directory: {p.name}",
                      location={"path": str(p)})
        stem = p.stem
        match = _TRAILING_DIGITS.match(stem)
        if not match:
            raise err("MEDIA", f"Frame filename has no trailing frame number: {p.name}",
                      location={"path": str(p)},
                      details={"reason": "SEQUENCE_FRAME_NAME"})
        prefix = match.group("prefix")
        digits = match.group("num")
        number = int(digits)
        prefixes.add(prefix)
        paddings.add(len(digits))
        if number in seen_numbers:
            duplicates.append({"frame": number,
                               "files": [seen_numbers[number], p.name]})
            continue
        seen_numbers[number] = p.name
        entries.append((number, len(digits), p, prefix, p.name))
        _check_cancelled(is_cancelled)
    if len(prefixes) > 1:
        raise err("MEDIA", "Sequence frames use different filename prefixes",
                  location={"path": str(directory)},
                  details={"reason": "SEQUENCE_PREFIX_MISMATCH",
                           "prefixes": sorted(prefixes)[:10]})
    if any("%" in prefix for prefix in prefixes):
        raise err("MEDIA", "Sequence filename prefix must not contain '%'",
                  location={"path": str(directory)},
                  details={"reason": "SEQUENCE_PREFIX_INVALID",
                           "prefixes": sorted(prefixes)[:10]})
    if duplicates:
        raise err("MEDIA", "Sequence contains duplicate frame numbers",
                  location={"path": str(directory)},
                  details={"reason": "SEQUENCE_DUPLICATE_FRAMES",
                           "duplicates": duplicates[:20]})
    if not entries:
        raise err("NOT_FOUND", "No numbered image frames found in directory",
                  location={"path": str(directory)})
    if len(entries) > int(max_frames):
        raise err("POLICY", f"Image sequence exceeds max_frames ({len(entries)} > {max_frames})",
                  location={"path": str(directory)},
                  details={"frame_count": len(entries), "max_frames": int(max_frames)})
    entries.sort(key=lambda item: item[0])
    numbers = [item[0] for item in entries]
    first, last = numbers[0], numbers[-1]
    if first < start:
        raise err("MEDIA", "Sequence contains frames earlier than start_frame",
                  location={"path": str(directory)},
                  details={"reason": "SEQUENCE_START_FRAME_MISMATCH",
                           "start_frame": start, "first_frame": first})
    span = last - start + 1
    if span > int(max_frames):
        raise err("POLICY",
                  f"Image sequence frame span exceeds max_frames ({span} > {max_frames})",
                  location={"path": str(directory)},
                  details={"reason": "SEQUENCE_FRAME_SPAN_TOO_LARGE",
                           "start_frame": start, "end_frame": last, "span": span,
                           "frame_count": len(entries), "max_frames": int(max_frames)})
    missing: list[int] = []
    missing_count = 0
    prev = start - 1
    for number in numbers:
        if number > prev + 1:
            gap = number - prev - 1
            missing_count += gap
            if len(missing) < 100:
                take = min(gap, 100 - len(missing))
                missing.extend(range(prev + 1, prev + 1 + take))
        prev = number
    if missing_count:
        raise err("MEDIA", f"Image sequence is missing {missing_count} frame(s)",
                  location={"path": str(directory)},
                  details={"reason": "SEQUENCE_MISSING_FRAMES",
                           "start_frame": start, "end_frame": last,
                           "missing_frames": missing,
                           "missing_count": missing_count},
                  suggestions=[{"hint": "fix the source export or render a contiguous sequence; "
                                       "missing frames are never duplicated automatically"}])
    prefix = entries[0][3]
    padding = entries[0][1]
    if len(paddings) > 1:
        # Filenames such as frame_1.png and frame_02.png are ambiguous for one
        # FFmpeg printf pattern; reject instead of reordering.
        raise err("MEDIA", "Sequence frame numbers use inconsistent zero padding",
                  location={"path": str(directory)},
                  details={"reason": "SEQUENCE_PADDING_MISMATCH",
                           "paddings": sorted(paddings)})
    from PIL import Image

    width = height = 0
    modes: set[str] = set()
    seen_alpha = False
    seen_opaque = False
    total_bytes = 0
    for idx, (number, _digits, p, _prefix, _name) in enumerate(entries):
        _check_cancelled(is_cancelled)
        try:
            with Image.open(p) as im:
                w, h = im.size
                mode = im.mode
                alpha = mode in ("RGBA", "LA", "PA") or (
                    mode == "P" and "transparency" in im.info)
                if getattr(im, "is_animated", False):
                    raise ValueError("animated single-file image in sequence")
                im.verify()
        except Exception as exc:  # noqa: BLE001
            raise err("MEDIA", f"Unreadable sequence frame {p.name}: {str(exc)[:200]}",
                      location={"path": str(p)},
                      details={"reason": "SEQUENCE_FRAME_UNREADABLE"}) from exc
        if max(w, h) > MAX_SEQUENCE_SIDE or w <= 0 or h <= 0:
            raise err("MEDIA", f"Sequence frame dimensions out of bounds: {p.name} ({w}x{h})",
                      location={"path": str(p)},
                      details={"reason": "SEQUENCE_DIMENSIONS", "width": w, "height": h,
                               "max_side": MAX_SEQUENCE_SIDE})
        if idx == 0:
            width, height = w, h
        elif (w, h) != (width, height):
            raise err("MEDIA", "Sequence frames have inconsistent dimensions",
                      location={"path": str(p)},
                      details={"reason": "SEQUENCE_INCONSISTENT_DIMENSIONS",
                               "expected": [width, height], "actual": [w, h],
                               "frame": number})
        modes.add(mode)
        if alpha:
            seen_alpha = True
        else:
            seen_opaque = True
        total_bytes += p.stat().st_size
    has_alpha = seen_alpha
    mixed_alpha = seen_alpha and seen_opaque
    pattern = f"{prefix}%0{padding}d{ext}" if padding > 1 else f"{prefix}%d{ext}"
    return {
        "directory": str(root),
        "prefix": prefix,
        "extension": ext,
        "padding": padding,
        "pattern": pattern,
        "start_frame": start,
        "end_frame": last,
        "frame_count": len(entries),
        "fps_num": fps_num,
        "fps_den": fps_den,
        "width": width,
        "height": height,
        "has_alpha": has_alpha,
        "mixed_alpha": mixed_alpha,
        "modes": sorted(modes),
        "total_bytes": total_bytes,
    }


def encode_image_sequence(
    s: Settings,
    info: dict[str, Any],
    out: Path,
    *,
    timeout: int = 900,
    is_cancelled=None,
) -> Path:
    """Encode a validated sequence to a lossless QTRLE/ARGB ``.mov``."""
    from vidcraft.render import ffmpeg_backend

    directory = Path(str(info["directory"]))
    try:
        return ffmpeg_backend.encode_alpha_png_sequence(
            s,
            directory,
            str(info["pattern"]),
            int(info["fps_num"]),
            int(info["fps_den"]),
            Path(out),
            timeout=timeout,
            is_cancelled=is_cancelled,
            start_number=int(info["start_frame"]),
            frame_count=int(info["frame_count"]),
            pix_fmt="argb" if info.get("has_alpha") else "rgb24",
        )
    except Exception as exc:  # noqa: BLE001 — keep Cancelled/job semantics intact
        from vidcraft.storage.jobs import Cancelled

        if isinstance(exc, Cancelled):
            raise
        raise err("MEDIA", f"Image sequence encode failed: {str(exc)[-240:]}",
                  location={"path": str(directory)},
                  details={"reason": "SEQUENCE_ENCODE_FAILED"}) from exc

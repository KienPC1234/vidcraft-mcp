"""Classical computer vision for footage understanding. No learned models.

Shot boundaries via ffmpeg scene detection, sharpness via Laplacian variance,
exposure via luma histograms, motion via Farneback optical flow on downscaled
frames, near-duplicates via dHash. Every number is a measurement, never a
taste judgment: a blurry or shaky shot can still be the right shot.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import cv2
import numpy as np

from vidcraft.settings import Settings

_SCENE_PTS = re.compile(r"pts_time:([0-9.]+)")


def detect_shots(s: Settings, path: Path, threshold: float = 0.4,
                 timeout: int = 300) -> list[dict]:
    """Shot boundaries [(start,end)] from ffmpeg scene detection.

    Falls back to a single whole-file shot when the filter finds nothing
    (e.g. one continuous take) or the file has no video stream.
    """
    from vidcraft.media import probe as _probe

    try:
        meta = _probe.probe(s, path)
        duration = float(meta.get("duration", 0) or 0)
    except Exception:  # noqa: BLE001
        duration = 0.0
    cuts: list[float] = []
    try:
        cmd = [s.ffmpeg_bin, "-hide_banner", "-i", str(path),
               "-vf", f"select='gt(scene\\,{threshold})',showinfo",
               "-f", "null", "-"]
        r = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=timeout, shell=False)
        cuts = sorted({round(float(m.group(1)), 3)
                       for m in _SCENE_PTS.finditer(r.stderr or "")})
    except Exception:  # noqa: BLE001 — scene detection is advisory
        cuts = []
    bounds = [0.0] + [c for c in cuts if 0.0 < c] + [round(duration, 3)]
    shots = []
    for a, b in zip(bounds, bounds[1:]):
        if b - a >= 0.04:
            shots.append({"start": round(a, 3), "end": round(b, 3)})
    return shots or [{"start": 0.0, "end": round(duration, 3)}]


def sample_times(start: float, end: float, n: int) -> list[float]:
    """Evenly spaced sample times in [start, end). n >= 1."""
    n = max(1, n)
    if n == 1 or end <= start:
        return [round(start, 3)]
    return [round(start + (end - start) * i / n, 3) for i in range(n)]


def sharpness(frame: np.ndarray) -> float:
    from vidcraft.render import frames as _frames

    return _frames.sharpness_laplacian(frame)


def exposure(frame: np.ndarray) -> dict:
    """Mean luma + clipped ends. Flags, not verdicts."""
    from vidcraft.render import frames as _frames

    hist = _frames.luma_histogram(frame, bins=64)
    mean = sum((i * 4.0 + 2.0) * v for i, v in enumerate(hist))
    return {"mean_luma": round(mean, 1),
            "black_pct": round(hist[0] * 100, 2),
            "white_pct": round(hist[-1] * 100, 2),
            "dark": mean < 25, "bright": mean > 230}


def motion_between(prev: np.ndarray, cur: np.ndarray, width: int = 160) -> float:
    """Mean optical-flow magnitude between two BGR frames (downscaled).

    Returns pixels/frame at the downscaled resolution — a relative intensity,
    comparable within one asset, not across cameras.
    """
    def _small(f: np.ndarray) -> np.ndarray:
        h, w = f.shape[:2]
        sc = width / max(w, 1)
        return cv2.cvtColor(cv2.resize(f, (width, max(1, int(h * sc)))),
                            cv2.COLOR_BGR2GRAY)

    g0, g1 = _small(prev), _small(cur)
    flow = cv2.calcOpticalFlowFarneback(g0, g1, None, 0.5, 3, 15, 3, 5, 1.2, 0)
    mag, _ = cv2.cartToPolar(flow[..., 0], flow[..., 1])
    return round(float(np.mean(mag)), 3)


def dhash(frame: np.ndarray) -> str:
    """Difference hash (64 bit hex) for near-duplicate detection."""
    import PIL.Image

    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    small = np.asarray(PIL.Image.fromarray(gray).resize((9, 8), PIL.Image.Resampling.LANCZOS))
    bits = (small[:, 1:] > small[:, :-1]).flatten()
    val = 0
    for b in bits:
        val = (val << 1) | int(b)
    return f"{val:016x}"


def hamming(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def representative(cands: list[dict]) -> dict:
    """Pick the technically strongest candidate: sharpest, penalize
    under/over-exposure. Returns the candidate dict itself."""
    def _score(c: dict) -> float:
        s = c.get("sharpness", 0.0)
        ex = c.get("exposure", {})
        if ex.get("dark") or ex.get("bright"):
            s *= 0.5
        return s

    return max(cands, key=_score)

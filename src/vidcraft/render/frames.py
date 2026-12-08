"""OpenCV frame sampling for storyboards and QA. Headless-safe (no GUI calls).

cv2 is used for decoding/tiling only. Encoding stays with the pinned
ffmpeg binary (backend), so output codecs remain deterministic.
"""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import cv2
import numpy as np

from vidcraft.media.probe import probe as _ffprobe
from vidcraft.settings import SETTINGS as _DEFAULT_SETTINGS


def duration_sec(path: Path) -> float:
    cap = cv2.VideoCapture(str(path))
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 0
        count = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
        if fps > 0 and count > 0:
            return count / fps
    finally:
        cap.release()
    # Fallback for codecs that hide frame count: ffprobe (pinned binary).
    try:
        return float(_ffprobe(_DEFAULT_SETTINGS, path).get("duration", 0) or 0)
    except Exception:  # noqa: BLE001
        return 0.0


def grab_frames(path: Path, times: list[float]) -> list[np.ndarray]:
    """Grab one BGR frame per timestamp (seconds). Missing frames skipped."""
    return [frame for _, frame in grab_samples(path, times)]


def grab_samples(path: Path, times: list[float], *,
                 max_edge: int = 0) -> list[tuple[int, np.ndarray]]:
    """Return decoded frames with their original request indices."""
    return list(iter_samples(path, times, max_edge=max_edge))


def iter_samples(path: Path, times: list[float], *,
                 max_edge: int = 0) -> Iterator[tuple[int, np.ndarray]]:
    """Keep one decoder open while visiting sample positions in request order."""
    cap = cv2.VideoCapture(str(path))
    try:
        for index, t in enumerate(times):
            if not cap.set(cv2.CAP_PROP_POS_MSEC, max(t, 0) * 1000.0) and (index or t > 0):
                continue
            ok, frame = cap.read()
            if ok and frame is not None:
                h, w = frame.shape[:2]
                if max_edge and max(h, w) > max_edge:
                    scale = max_edge / max(h, w)
                    frame = cv2.resize(frame, (max(1, round(w * scale)), max(1, round(h * scale))),
                                       interpolation=cv2.INTER_AREA)
                yield index, frame
    finally:
        cap.release()


def contact_sheet(frames: list[np.ndarray], cols: int = 3) -> np.ndarray:
    """Tile same-size BGR frames into a grid; pad the last row with black."""
    if not frames:
        raise ValueError("no frames for contact sheet")
    h, w = frames[0].shape[:2]
    rows = (len(frames) + cols - 1) // cols
    black = np.zeros_like(frames[0])
    padded = frames + [black] * (rows * cols - len(frames))
    grid = [np.hstack(padded[r * cols:(r + 1) * cols]) for r in range(rows)]
    return np.vstack(grid)


def black_ratio(frame: np.ndarray) -> float:
    """Fraction of near-black pixels (luma < 16). For QA gates, not taste."""
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    return float(np.mean(gray < 16))


def sharpness_laplacian(frame: np.ndarray) -> float:
    """Variance of Laplacian (focus proxy). Compares shots relatively;
    never an absolute aesthetic score."""
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    return round(float(cv2.Laplacian(gray, cv2.CV_64F).var()), 2)


def luma_histogram(frame: np.ndarray, bins: int = 64) -> list[float]:
    """Normalized luma histogram for exposure/clipping review (v3.4 §13.3)."""
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    hist, _ = np.histogram(gray, bins=bins, range=(0, 255))
    total = hist.sum() or 1
    return [round(float(v) / float(total), 5) for v in hist]

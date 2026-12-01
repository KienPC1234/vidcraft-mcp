"""Professional video scope measurements (waveform, parade, vectorscope).

Pure numpy on a BGR uint8 frame: no models, no verdicts. Every value is a
measurement the reviewing agent interprets; nothing here says a frame is
"good" or "bad" (AGENTS.md rule 11).

Luma uses BT.601 weights, matching cv2.COLOR_BGR2GRAY used elsewhere in
render/frames.py. Cb/Cr use the full-swing BT.601 matrix (as
cv2.COLOR_BGR2YCrCb), so neutral gray lands exactly on the vectorscope
center. Scope traces are normalized histograms, not display bitmaps: the
MCP payload stays small and the consumer can draw its own graticule.
"""
from __future__ import annotations

import numpy as np

# Clipping thresholds in 8-bit code values. Same 16/235 broadcast band that
# frames.black_ratio treats as "black"; highlights mirror it.
_SHADOW_CLIP = 16.0
_HIGHLIGHT_CLIP = 235.0
_CHROMA_MAX = 128.0

_LUMA_WEIGHTS = np.array([0.114, 0.587, 0.299], dtype=np.float32)  # B, G, R


def _check_frame(frame: np.ndarray) -> None:
    """Reject empty/non-BGR frames with a clear error, never an IndexError."""
    if not isinstance(frame, np.ndarray):
        raise ValueError(f"expected a numpy array, got {type(frame).__name__}")
    if frame.ndim != 3 or frame.shape[2] != 3:
        raise ValueError(
            f"expected an HxWx3 BGR frame, got shape {tuple(frame.shape)}")
    if frame.shape[0] == 0 or frame.shape[1] == 0:
        raise ValueError(f"empty frame: shape {tuple(frame.shape)}")
    if frame.dtype != np.uint8:
        raise ValueError(f"expected uint8 BGR frame, got dtype {frame.dtype}")


def _check_bins(bins: int) -> int:
    try:
        n = int(bins)
    except (TypeError, ValueError) as e:
        raise ValueError(f"bins must be a positive integer, got {bins!r}") from e
    if n < 1:
        raise ValueError(f"bins must be a positive integer, got {bins!r}")
    return n


def _luma(frame: np.ndarray) -> np.ndarray:
    # BT.601: 0.299R + 0.587G + 0.114B on a BGR plane.
    return frame.astype(np.float32) @ _LUMA_WEIGHTS


def _normalized_hist(values: np.ndarray, bins: int) -> list[float]:
    hist, _ = np.histogram(values, bins=bins, range=(0.0, 255.0))
    total = float(hist.sum()) or 1.0
    return [round(float(v) / total, 5) for v in hist]


def waveform(frame: np.ndarray, bins: int = 64) -> dict:
    """Luma waveform measurements: distribution, per-column trace, clipping.

    column_mean_luma holds one mean per source column (the waveform trace at
    full horizontal resolution); shadow/highlight percentages count pixels
    in the broadcast clip bands. No judgement is attached.
    """
    n = _check_bins(bins)
    _check_frame(frame)
    luma = _luma(frame)
    return {
        "luma_hist": _normalized_hist(luma, n),
        "column_mean_luma": [round(float(v), 2) for v in luma.mean(axis=0)],
        "shadow_clip_pct": round(float(np.mean(luma <= _SHADOW_CLIP)) * 100.0, 2),
        "highlight_clip_pct": round(float(np.mean(luma >= _HIGHLIGHT_CLIP)) * 100.0, 2),
        "mean_luma": round(float(luma.mean()), 2),
    }


def parade(frame: np.ndarray, bins: int = 64) -> dict:
    """RGB parade: one normalized histogram per channel (BGR input)."""
    n = _check_bins(bins)
    _check_frame(frame)
    bgr = frame
    return {
        "r": _normalized_hist(bgr[..., 2].astype(np.float32), n),
        "g": _normalized_hist(bgr[..., 1].astype(np.float32), n),
        "b": _normalized_hist(bgr[..., 0].astype(np.float32), n),
    }


def vectorscope(frame: np.ndarray, size: int = 64) -> dict:
    """Cb/Cr 2D histogram measurements (full-swing BT.601, neutral at center).

    peak_cell is [cb_index, cr_index] on the size x size grid, indices
    increasing with the axis value. mean_saturation is mean chroma magnitude
    normalized to the 128-code maximum and clipped to [0, 1].
    """
    _check_frame(frame)
    try:
        n = int(size)
    except (TypeError, ValueError) as e:
        raise ValueError(f"size must be a positive integer, got {size!r}") from e
    if n < 1:
        raise ValueError(f"size must be a positive integer, got {size!r}")

    bgr = frame.astype(np.float32)
    b, g, r = bgr[..., 0], bgr[..., 1], bgr[..., 2]
    cb = -0.168736 * r - 0.331264 * g + 0.5 * b
    cr = 0.5 * r - 0.418688 * g - 0.081312 * b

    ix = np.clip(((cb + 128.0) / 256.0 * n).astype(np.int64), 0, n - 1)
    iy = np.clip(((cr + 128.0) / 256.0 * n).astype(np.int64), 0, n - 1)
    cells = np.bincount((ix * n + iy).ravel(),
                        minlength=n * n).reshape(n, n)

    peak = int(np.argmax(cells))
    chroma = np.hypot(cb, cr)
    return {
        "size": n,
        "occupied_cells": int(np.count_nonzero(cells)),
        "peak_cell": [peak // n, peak % n],
        "mean_chroma": round(float(chroma.mean()), 2),
        "mean_saturation": round(
            float(np.clip(chroma / _CHROMA_MAX, 0.0, 1.0).mean()), 4),
    }


def scopes_bundle(frame: np.ndarray) -> dict:
    """All three scope readings for one frame."""
    _check_frame(frame)
    return {
        "waveform": waveform(frame),
        "parade": parade(frame),
        "vectorscope": vectorscope(frame),
    }

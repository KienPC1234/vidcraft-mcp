"""Audio DSP: peaks, silence, clipping, DC offset. NumPy + soundfile only.

No ML, no spectral magic — classical signal checks used for edit suggestions
and QA gates (v3.4 §11.4, §13.3). Decoding goes through the pinned ffmpeg
binary piped as f32 mono; containers ffmpeg cannot read fail loudly.
Analysis is bounded (default 10 min); longer inputs should use render.scan
(ffmpeg filter path) instead of loading everything into RAM.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np
import soundfile as sf

from vidcraft.settings import Settings

MAX_ANALYZE_SEC = 600.0
SR = 48000


def decode_mono(s: Settings, path: Path, sr: int = SR,
                max_sec: float = MAX_ANALYZE_SEC) -> tuple[np.ndarray, int]:
    """Decode to mono float32 numpy. Direct read for wav, ffmpeg pipe otherwise."""
    if path.suffix.lower() == ".wav":
        try:
            data, file_sr = sf.read(str(path), dtype="float32", always_2d=False)
            if data.ndim > 1:
                data = data.mean(axis=1, dtype=np.float32)
            if file_sr != sr:
                data = _resample_linear(data, file_sr, sr)
            _guard_len(data, sr, max_sec)
            return np.ascontiguousarray(data, dtype=np.float32), sr
        except Exception:  # noqa: BLE001 — fall through to ffmpeg pipe
            pass
    cmd = [s.ffmpeg_bin, "-hide_banner", "-v", "error", "-i", str(path),
           "-map", "a:0?", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=120, shell=False)
    except FileNotFoundError as e:
        raise RuntimeError("ffmpeg not found") from e
    if r.returncode != 0 or not r.stdout:
        raise RuntimeError(f"audio decode failed: {(r.stderr or b'')[:300]!r}")
    data = np.frombuffer(r.stdout, dtype=np.float32).copy()
    _guard_len(data, sr, max_sec)
    return data, sr


def _guard_len(data: np.ndarray, sr: int, max_sec: float) -> None:
    if data.size / sr > max_sec:
        from vidcraft.domain.errors import err as _err

        raise _err("POLICY",
                   f"Audio too long for in-RAM DSP ({data.size / sr:.0f}s > {max_sec:.0f}s)",
                   location={"seconds": round(data.size / sr, 1)},
                   suggestions=[{"hint": "use media.scan (streaming ffmpeg filters) instead"}])


def _resample_linear(data: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    if src_sr == dst_sr:
        return data
    n_out = int(len(data) * dst_sr / src_sr)
    idx = np.linspace(0, len(data) - 1, n_out)
    base = idx.astype(np.int64)
    frac = (idx - base).astype(np.float32)
    nxt = np.clip(base + 1, 0, len(data) - 1)
    return ((1.0 - frac) * data[base] + frac * data[nxt]).astype(np.float32)


def peak_envelope(data: np.ndarray, sr: int, window_ms: float = 50.0) -> list[float]:
    """Peak amplitude per window, 0..1+. Downsampled for MCP responses."""
    w = max(1, int(sr * window_ms / 1000.0))
    n = max(1, len(data) // w)
    trimmed = data[:n * w].reshape(n, w)
    return [round(float(v), 4) for v in np.abs(trimmed).max(axis=1)]


def silence_ranges(data: np.ndarray, sr: int, threshold_db: float = -35.0,
                   min_sec: float = 0.4) -> list[dict]:
    """Sample-accurate silence ranges from RMS gate. Suggestions only, never auto-cut."""
    thr = 10.0 ** (threshold_db / 20.0)
    w = max(1, int(sr * 0.02))  # 20 ms windows
    n = max(1, len(data) // w)
    rms = np.sqrt(np.mean(data[:n * w].reshape(n, w).astype(np.float64) ** 2, axis=1))
    quiet = rms < thr
    min_w = max(1, int(min_sec / 0.02))
    out, start = [], -1
    for i, q in enumerate(quiet):
        if q and start < 0:
            start = i
        elif not q and start >= 0:
            if i - start >= min_w:
                out.append({"start": round(start * 0.02, 3),
                            "end": round(i * 0.02, 3),
                            "duration": round((i - start) * 0.02, 3)})
            start = -1
    if start >= 0 and len(quiet) - start >= min_w:
        out.append({"start": round(start * 0.02, 3),
                    "end": round(len(quiet) * 0.02, 3),
                    "duration": round((len(quiet) - start) * 0.02, 3)})
    return out


def clipping_report(data: np.ndarray, sr: int) -> dict:
    """Clipped samples (|x| >= 0 dBFS), DC offset, peak dBFS. Measurement, not judgment."""
    peak = float(np.abs(data).max()) if data.size else 0.0
    clipped = int(np.count_nonzero(np.abs(data) >= 1.0))
    dc = float(np.mean(data)) if data.size else 0.0
    peak_db = round(20.0 * float(np.log10(peak)) if peak > 0 else -99.0, 1)
    return {"peak_dbfs": peak_db, "clipped_samples": clipped,
            "dc_offset": round(dc, 6),
            "clipping": clipped > 0}


def analyze(s: Settings, path: Path, threshold_db: float = -35.0) -> dict:
    """One-shot file report for QA and edit suggestions."""
    data, sr = decode_mono(s, path)
    return {"sample_rate": sr, "seconds": round(len(data) / sr, 3),
            "silence": silence_ranges(data, sr, threshold_db),
            **clipping_report(data, sr)}

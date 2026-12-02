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
# Minimum summed positive log-magnitude flux for a frame to count as an onset
# candidate (measured on 4096/2048-hop STFT). Steady tones stay well below it;
# real transients clear it by one to three orders of magnitude.
ABS_ONSET_FLUX = 1.0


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


def beats(data: np.ndarray, sr: int, min_bpm: float = 60.0,
          max_bpm: float = 200.0) -> dict:
    """Tempo + beat grid from spectral-flux onsets (classical, no models).

    Bounded streaming STFT (float32, chunked) so long files never blow RAM.
    The grid is approximate: snapped beats sit on real onsets, interpolated
    ones hold the tempo through soft passages — verify by ear before cutting.
    """
    x = np.ascontiguousarray(data, dtype=np.float32).ravel()
    if x.size < sr:
        return {"bpm": 0.0, "period_sec": 0.0, "beats": [], "confidence": "low",
                "note": "too short for tempo (< 1s of audio)"}
    win, hop = 4096, 2048
    hann = np.hanning(win).astype(np.float32)
    n_frames = max(1, (x.size - win) // hop + 1)
    flux = np.zeros(n_frames, dtype=np.float32)
    prev = None
    chunk = 2000
    for c0 in range(0, n_frames, chunk):
        c1 = min(n_frames, c0 + chunk)
        idx = (np.arange(c1 - c0)[:, None] * hop + c0 * hop
               + np.arange(win)[None, :])
        idx = np.clip(idx, 0, x.size - 1)
        spec = np.abs(np.fft.rfft(x[idx] * hann, axis=1)).astype(np.float32)
        mag = np.log1p(spec, out=spec)
        if prev is not None:
            d = mag[1:] - mag[:-1]
            np.maximum(d, 0, out=d)
            flux[c0 + 1:c1] = d.sum(axis=1)
            d0 = mag[0] - prev
            np.maximum(d0, 0, out=d0)
            flux[c0] = d0.sum()
        else:
            d = mag[1:] - mag[:-1]
            np.maximum(d, 0, out=d)
            flux[c0 + 1:c1] = d.sum(axis=1)
        prev = mag[-1]
    mx = float(np.max(flux))
    # Absolute floor BEFORE normalizing by max. A steady tone only wobbles by
    # spectral leakage (max flux ~0.1 on a 440 Hz sine at full scale), yet
    # dividing by that tiny max would turn the wobble into "onsets". Real
    # broadband transients are orders of magnitude larger (a click track is
    # ~700, a -34 dBFS click still ~40), so this floor is level-safe and
    # rejects pure tones without hiding quiet real beats.
    if mx < ABS_ONSET_FLUX:
        return {"bpm": 0.0, "period_sec": 0.0, "beats": [], "confidence": "low",
                "note": "no onsets detected (silence or pure tone?)"}
    flux = flux / mx
    # peak-pick onsets: local max above adaptive floor AND an absolute floor
    # (kills spectral-leakage wobble on steady tones), min spacing 0.2 s
    min_gap = max(1, int(0.2 * sr / hop))
    thr = max(0.12, float(np.median(flux)) + 0.35 * float(flux.std()))
    peaks: list[int] = []
    for i in range(1, n_frames - 1):
        if flux[i] > thr and flux[i] >= flux[i - 1] and flux[i] >= flux[i + 1]:
            if not peaks or i - peaks[-1] >= min_gap:
                peaks.append(i)
            elif flux[i] > flux[peaks[-1]]:
                peaks[-1] = i
    if len(peaks) < 4:
        return {"bpm": 0.0, "period_sec": 0.0, "beats": [], "confidence": "low",
                "note": f"too few onsets ({len(peaks)}) for tempo"}
    # tempo: autocorrelate zero-mean novelty over the BPM band
    nov = flux - float(flux.mean())
    lo_lag = max(2, int(round(60.0 / max_bpm * sr / hop)))
    hi_lag = min(n_frames - 1, int(round(60.0 / min_bpm * sr / hop)))
    best_lag, best_val = lo_lag, -1.0
    denom = float(np.dot(nov, nov)) + 1e-9
    ac = {}
    for lag in range(lo_lag, hi_lag + 1):
        v = float(np.dot(nov[:n_frames - lag], nov[lag:])) / denom
        ac[lag] = v
        if v > best_val:
            best_lag, best_val = lag, v
    # parabolic interpolation around the peak for sub-frame period accuracy
    # (frame grid alone quantizes 120 BPM to 117 at 48k/hop-2048)
    frac_lag = float(best_lag)
    if best_lag - 1 in ac and best_lag + 1 in ac:
        y0, y1, y2 = ac[best_lag - 1], ac[best_lag], ac[best_lag + 1]
        denom_p = (y0 - 2 * y1 + y2)
        if abs(denom_p) > 1e-9:
            frac_lag += 0.5 * (y0 - y2) / denom_p
            frac_lag = min(max(frac_lag, float(best_lag) - 1.0),
                           float(best_lag) + 1.0)
    period = frac_lag * hop / sr
    bpm = 60.0 / period
    confidence = ("high" if best_val > 0.35 else
                  "medium" if best_val > 0.15 else "low")
    # grid: anchor on the strongest onset, snap neighbours within ±25% period
    anchor = max(peaks, key=lambda i: flux[i])
    anchor_t = anchor * hop / sr
    dur = len(x) / sr
    k = 0
    while anchor_t + (k + 1) * period < dur - 0.05:
        k += 1
    k_max = k
    k_min = 0
    while anchor_t + (k_min - 1) * period >= 0.05:
        k_min -= 1
    peak_set = set(peaks)
    window = int(0.25 * period * sr / hop)
    beats_out = []
    for k in range(k_min, k_max + 1):
        gt = anchor_t + k * period
        if gt < 0.05 or gt > dur - 0.05:
            continue
        center = int(round(gt * sr / hop))
        lo, hi = max(0, center - window), min(n_frames - 1, center + window)
        cand = [i for i in range(lo, hi + 1) if i in peak_set]
        if cand:
            pick = max(cand, key=lambda i: flux[i])
            beats_out.append({"t": round(pick * hop / sr, 3), "snapped": True})
        else:
            beats_out.append({"t": round(gt, 3), "snapped": False})
    beats_out.sort(key=lambda b: b["t"])
    return {"bpm": round(bpm, 1), "period_sec": round(period, 3),
            "beats": beats_out, "count": len(beats_out),
            "confidence": confidence,
            "note": "classical onset grid — snapped beats sit on real onsets; "
                    "verify by ear before cutting on interpolated ones"}


def beats_report(s: Settings, path: Path) -> dict:
    """Decode (bounded) + tempo/beat grid for edit suggestions."""
    data, sr = decode_mono(s, path, sr=48000)
    rep = beats(data, sr)
    rep["seconds"] = round(len(data) / sr, 3)
    return rep

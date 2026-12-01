"""Classical beat grid: synthetic click track + edge cases (no ML, no ffmpeg)."""
import numpy as np

from vidcraft.media import audio_dsp as D


def _clicks(bpm=120.0, seconds=8.0, sr=48000):
    period = 60.0 / bpm
    n = int(seconds * sr)
    x = np.zeros(n, dtype=np.float32)
    burst = (np.sin(2 * np.pi * 1000.0 * np.arange(480) / sr)
             * np.exp(-np.arange(480) / 90.0)).astype(np.float32)
    t = 0.0
    while t < seconds - 0.05:
        i = int(t * sr)
        x[i:i + 480] = np.maximum(x[i:i + 480], burst[:max(0, min(480, n - i))])
        t += period
    return x, sr


def test_beats_click_track():
    x, sr = _clicks()
    rep = D.beats(x, sr)
    assert 118.0 <= rep["bpm"] <= 122.0, rep
    assert rep["confidence"] in ("high", "medium"), rep
    assert 15 <= rep["count"] <= 17, rep
    ts = [b["t"] for b in rep["beats"]]
    gaps = np.diff(np.asarray(ts))
    assert abs(float(np.median(gaps)) - 0.5) < 0.03, gaps
    assert sum(1 for b in rep["beats"] if b["snapped"]) >= 10


def test_beats_edge_cases():
    sr = 48000
    short = D.beats(np.zeros(1000, dtype=np.float32), sr)
    assert short["beats"] == [] and short["confidence"] == "low"
    silent = D.beats(np.zeros(4 * sr, dtype=np.float32), sr)
    assert silent["beats"] == [] and "no onsets" in silent["note"]
    tone = (0.5 * np.sin(2 * np.pi * 440.0 * np.arange(4 * sr) / sr)).astype(np.float32)
    pure = D.beats(tone, sr)
    assert pure["beats"] == []  # steady tone: no onsets, honest empty

"""Scope measurements on synthetic frames. No ffmpeg, no models, no verdicts."""

from __future__ import annotations

import numpy as np
import pytest

from vidcraft.render import scopes


def solid(b: int, g: int, r: int, h: int = 32, w: int = 32) -> np.ndarray:
    return np.full((h, w, 3), (b, g, r), dtype=np.uint8)


def test_black_frame_shadow_clipped():
    wf = scopes.waveform(solid(0, 0, 0))
    assert wf["shadow_clip_pct"] == 100.0
    assert wf["highlight_clip_pct"] == 0.0
    assert wf["mean_luma"] == 0.0


def test_white_frame_highlight_clipped():
    wf = scopes.waveform(solid(255, 255, 255))
    assert wf["highlight_clip_pct"] == 100.0
    assert wf["shadow_clip_pct"] == 0.0
    assert wf["mean_luma"] == 255.0


def test_waveform_trace_and_normalization():
    frame = np.zeros((16, 40, 3), dtype=np.uint8)
    frame[:, :20] = 255  # left half white, right half black
    wf = scopes.waveform(frame, bins=64)
    assert len(wf["column_mean_luma"]) == frame.shape[1]
    assert wf["column_mean_luma"][:20] == [255.0] * 20
    assert wf["column_mean_luma"][20:] == [0.0] * 20
    assert sum(wf["luma_hist"]) == pytest.approx(1.0, abs=1e-4)


@pytest.mark.parametrize(
    ("bgr", "channel"),
    [((0, 0, 255), "r"), ((0, 255, 0), "g"), ((255, 0, 0), "b")],
)
def test_parade_energy_in_channel(bgr, channel):
    p = scopes.parade(solid(*bgr))
    for name in ("r", "g", "b"):
        hist = p[name]
        energy = hist[-1] if name == channel else hist[0]
        assert energy == pytest.approx(1.0)
        assert sum(hist) == pytest.approx(1.0, abs=1e-4)


def test_gray_gradient_vectorscope_no_chroma():
    ramp = np.tile(np.arange(256, dtype=np.uint8), (8, 1))
    frame = np.stack([ramp, ramp, ramp], axis=-1)  # neutral B=G=R
    vs = scopes.vectorscope(frame, size=64)
    assert vs["mean_saturation"] == 0.0
    assert vs["mean_chroma"] == 0.0
    assert vs["occupied_cells"] == 1
    assert vs["size"] == 64


def test_vectorscope_keys_and_range():
    vs = scopes.vectorscope(solid(0, 0, 255, h=8, w=8), size=32)
    assert set(vs) == {"size", "occupied_cells", "peak_cell",
                       "mean_chroma", "mean_saturation"}
    assert vs["occupied_cells"] == 1
    assert len(vs["peak_cell"]) == 2
    assert all(0 <= i < 32 for i in vs["peak_cell"])
    assert 0.0 <= vs["mean_saturation"] <= 1.0


@pytest.mark.parametrize(
    "frame",
    [
        np.zeros((0, 0, 3), dtype=np.uint8),
        np.zeros((10, 10), dtype=np.uint8),
        np.zeros((10, 10, 4), dtype=np.uint8),
        np.zeros((10, 10, 3), dtype=np.float32),
    ],
)
def test_bad_frames_raise_value_error(frame):
    with pytest.raises(ValueError):
        scopes.waveform(frame)
    with pytest.raises(ValueError):
        scopes.parade(frame)
    with pytest.raises(ValueError):
        scopes.vectorscope(frame)
    with pytest.raises(ValueError):
        scopes.scopes_bundle(frame)


def test_bad_params_raise_value_error():
    frame = solid(0, 0, 0)
    with pytest.raises(ValueError):
        scopes.waveform(frame, bins=0)
    with pytest.raises(ValueError):
        scopes.vectorscope(frame, size=0)


def test_scopes_bundle_keys():
    bundle = scopes.scopes_bundle(solid(30, 60, 90))
    assert set(bundle) == {"waveform", "parade", "vectorscope"}
    assert set(bundle["waveform"]) == {
        "luma_hist", "column_mean_luma", "shadow_clip_pct",
        "highlight_clip_pct", "mean_luma"}
    assert set(bundle["parade"]) == {"r", "g", "b"}
    assert set(bundle["vectorscope"]) == {
        "size", "occupied_cells", "peak_cell", "mean_chroma", "mean_saturation"}

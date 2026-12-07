"""W5-04: frame-input effect/transition runtime — real browser, real frames.

Two distinct frames are extracted from an ffmpeg lavfi-generated MP4 via
``render.frames.grab_frames``; an inline Canvas effect (channel-shift +
wave) and an inline two-input Canvas transition (wipe) run them through
managed Chromium under the ``window.VidCraftFx.render(progress)`` contract.
CPU ``fx.*``/``tx.*`` code effects appear only as the explicit,
labeled ``cpu_fallback`` escape hatch — never silently.

Tolerances (same host, Chromium raster + PNG round-trip):
* ``ENDPOINT_TOL`` (mean abs per-channel diff): effect/transition
  endpoints (progress 0 ~= A, 1 ~= B) must match within 4.0.
* ``DIFFER_TOL``: an effect/transition output must differ from its
  input(s) by more than 5.0 mean abs to count as "real work".
* Same-spec re-renders must be byte-identical PNG (tolerance 0).
"""
from __future__ import annotations

import io
import subprocess
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from vidcraft.codevideo import runtime
from vidcraft.domain.errors import DomainError
from vidcraft.render import frames as _frames
from vidcraft.render.browser_executor import BrowserExecutor, Rational
from vidcraft.render.vcm_frame_fx import (
    FrameEffectSpec,
    FrameInput,
    FrameTransitionSpec,
    clear_frame_fx_cache,
    cpu_effect_fallback,
    cpu_transition_fallback,
    frame_fx_sequence,
    render_frame_effect,
    render_frame_transition,
)
from vidcraft.settings import Settings

pytestmark = pytest.mark.skipif(
    not runtime.probe_render()["configured"],
    reason="Playwright's managed Chromium is not configured",
)

W, H = 320, 180

#: Endpoint equivalence: progress 0 ~= A, progress 1 ~= B (mean abs/channel).
ENDPOINT_TOL = 4.0
#: Minimum mean abs/channel change to count an output as "different".
DIFFER_TOL = 5.0

#: Custom Canvas effect: red-channel shift (+8 px) then a progress-driven
#: horizontal wave resample. Deterministic, no wall-clock, no network.
EFFECT_JS = """
window.VidCraftFx = {
  render: function (progress) {
    var canvas = document.getElementById("vc-fx");
    var ctx = canvas.getContext("2d");
    var img = document.querySelector('[data-vc-slot="a"]');
    var W = canvas.width, H = canvas.height;
    var tmp = document.createElement("canvas");
    tmp.width = W; tmp.height = H;
    var t = tmp.getContext("2d");
    t.drawImage(img, 0, 0, W, H);
    var src = t.getImageData(0, 0, W, H);
    var shifted = t.createImageData(W, H);
    var dx = 8;
    for (var y = 0; y < H; y += 1) {
      for (var x = 0; x < W; x += 1) {
        var d = (y * W + x) * 4;
        var sx = x - dx; if (sx < 0) { sx = 0; }
        var s = (y * W + sx) * 4;
        shifted.data[d] = src.data[s];
        shifted.data[d + 1] = src.data[d + 1];
        shifted.data[d + 2] = src.data[d + 2];
        shifted.data[d + 3] = src.data[d + 3];
      }
    }
    var wave = document.createElement("canvas");
    wave.width = W; wave.height = H;
    wave.getContext("2d").putImageData(shifted, 0, 0);
    ctx.clearRect(0, 0, W, H);
    var amp = 3 + 9 * progress;
    for (var yy = 0; yy < H; yy += 4) {
      var off = Math.round(amp * Math.sin(yy * 0.35 + progress * 6.2831));
      ctx.drawImage(wave, 0, yy, W, 4, off, yy, W, 4);
    }
    return 0;
  }
};
"""

#: Custom two-input Canvas transition: left-to-right wipe A -> B.
TRANSITION_JS = """
window.VidCraftFx = {
  render: function (progress) {
    var canvas = document.getElementById("vc-fx");
    var ctx = canvas.getContext("2d");
    var a = document.querySelector('[data-vc-slot="a"]');
    var b = document.querySelector('[data-vc-slot="b"]');
    var W = canvas.width, H = canvas.height;
    var p = Math.min(1, Math.max(0, progress));
    ctx.clearRect(0, 0, W, H);
    ctx.drawImage(a, 0, 0, W, H);
    ctx.save();
    ctx.beginPath();
    ctx.rect(0, 0, W * p, H);
    ctx.clip();
    ctx.drawImage(b, 0, 0, W, H);
    ctx.restore();
    return 0;
  }
};
"""


def _fixture_mp4(dest: Path) -> Path:
    s = Settings()
    cmd = [s.ffmpeg_bin, "-y", "-v", "error",
           "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30:duration=4",
           "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast",
           str(dest)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                          shell=False)
    assert proc.returncode == 0, proc.stderr[-500:]
    return dest


def _to_frame(bgr: np.ndarray) -> FrameInput:
    rgb = bgr[:, :, ::-1]
    rgba = np.dstack([rgb, np.full(rgb.shape[:2], 255, dtype=np.uint8)])
    assert (rgba.shape[1], rgba.shape[0]) == (W, H)
    return FrameInput(rgba=rgba.tobytes(), width=W, height=H,
                      fps_num=30, fps_den=1)


def _mean_abs_diff(a: bytes, b: bytes) -> float:
    x = np.frombuffer(a, dtype=np.uint8).astype(np.int16)
    y = np.frombuffer(b, dtype=np.uint8).astype(np.int16)
    return float(np.abs(x - y).mean())


@pytest.fixture()
def two_frames(tmp_path: Path) -> tuple[FrameInput, FrameInput]:
    mp4 = _fixture_mp4(tmp_path / "fixture.mp4")
    early, late = _frames.grab_frames(mp4, [0.5, 3.0])
    assert len(early) and len(late)
    assert not np.array_equal(early, late)  # time-varying source, honest check
    return _to_frame(early), _to_frame(late)


def test_effect_renders_and_differs(two_frames: tuple[FrameInput, FrameInput]):
    clear_frame_fx_cache()
    (frame_a, _) = two_frames
    out = render_frame_effect(FrameEffectSpec(frame=frame_a, author_js=EFFECT_JS,
                                              progress=1.0))
    assert (out.width, out.height) == (W, H)
    assert len(out.rgba) == W * H * 4
    assert not out.fallback_used and out.fallback_id is None
    assert _mean_abs_diff(out.rgba, frame_a.rgba) > DIFFER_TOL
    # Output is opaque paint, not blank/transparent.
    alpha = np.frombuffer(out.rgba, dtype=np.uint8).reshape(H, W, 4)[..., 3]
    assert (alpha > 0).sum() > W * H * 0.9


def test_effect_deterministic_and_cached(
        two_frames: tuple[FrameInput, FrameInput]):
    clear_frame_fx_cache()
    (frame_a, _) = two_frames
    spec = FrameEffectSpec(frame=frame_a, author_js=EFFECT_JS, progress=1.0)
    first = render_frame_effect(spec)
    assert not first.cache_hit
    second = render_frame_effect(spec)
    assert second.cache_hit
    assert second.png == first.png  # byte-identical re-render
    assert second.rgba == first.rgba
    assert second.source_sha256 == first.source_sha256


def test_transition_endpoints_and_midpoint(
        two_frames: tuple[FrameInput, FrameInput]):
    clear_frame_fx_cache()
    frame_a, frame_b = two_frames
    at_a = render_frame_transition(FrameTransitionSpec(
        a=frame_a, b=frame_b, progress=0.0, author_js=TRANSITION_JS))
    at_b = render_frame_transition(FrameTransitionSpec(
        a=frame_a, b=frame_b, progress=1.0, author_js=TRANSITION_JS))
    assert _mean_abs_diff(at_a.rgba, frame_a.rgba) < ENDPOINT_TOL
    assert _mean_abs_diff(at_b.rgba, frame_b.rgba) < ENDPOINT_TOL
    mid = render_frame_transition(FrameTransitionSpec(
        a=frame_a, b=frame_b, progress=0.5, author_js=TRANSITION_JS))
    assert _mean_abs_diff(mid.rgba, frame_a.rgba) > DIFFER_TOL
    assert _mean_abs_diff(mid.rgba, frame_b.rgba) > DIFFER_TOL
    # Midpoint is deterministic and cached.
    again = render_frame_transition(FrameTransitionSpec(
        a=frame_a, b=frame_b, progress=0.5, author_js=TRANSITION_JS))
    assert again.cache_hit and again.png == mid.png


def test_transition_rejects_size_mismatch(
        two_frames: tuple[FrameInput, FrameInput]):
    frame_a, frame_b = two_frames
    small = FrameInput(rgba=frame_b.rgba[:160 * 90 * 4], width=160, height=90)
    with pytest.raises(DomainError) as exc:
        render_frame_transition(FrameTransitionSpec(
            a=frame_a, b=small, progress=0.5, author_js=TRANSITION_JS))
    assert exc.value.payload["code"] == "SCHEMA"


def test_transition_rejects_bad_progress(
        two_frames: tuple[FrameInput, FrameInput]):
    frame_a, frame_b = two_frames
    for bad in (-0.5, 1.5):
        with pytest.raises(DomainError) as exc:
            render_frame_transition(FrameTransitionSpec(
                a=frame_a, b=frame_b, progress=bad, author_js=TRANSITION_JS))
        assert exc.value.payload["code"] == "SCHEMA"


def test_effect_rejects_missing_contract(
        two_frames: tuple[FrameInput, FrameInput]):
    clear_frame_fx_cache()
    (frame_a, _) = two_frames
    with pytest.raises(DomainError) as exc:
        render_frame_effect(FrameEffectSpec(frame=frame_a,
                                            author_js="window.__noop = 1;",
                                            progress=0.0))
    assert exc.value.payload["code"] == "BROWSER_CONTRACT_MISSING"


def test_cpu_fallback_requires_registry_id(
        two_frames: tuple[FrameInput, FrameInput]):
    (frame_a, _) = two_frames
    _, frame_b = two_frames
    with pytest.raises(DomainError) as exc:
        render_frame_effect(FrameEffectSpec(
            frame=frame_a, author_js=EFFECT_JS, cpu_fallback="fx.nope"))
    assert exc.value.payload["code"] == "UNSUPPORTED"
    with pytest.raises(DomainError) as exc2:
        render_frame_transition(FrameTransitionSpec(
            a=frame_a, b=frame_b, progress=0.5,
            author_js=TRANSITION_JS, cpu_fallback="tx.nope"))
    assert exc2.value.payload["code"] == "UNSUPPORTED"


def test_cpu_fallback_helpers_run_offline(
        two_frames: tuple[FrameInput, FrameInput]):
    """Explicit CPU path works without a browser and is always labeled."""
    frame_a, frame_b = two_frames
    fx = cpu_effect_fallback(frame_a, "fx.rgb_shift")
    assert fx.fallback_used and fx.fallback_id == "fx.rgb_shift"
    assert _mean_abs_diff(fx.rgba, frame_a.rgba) > DIFFER_TOL
    # NOTE (fixed 2026-12-03 in code_effects.py): CPU tx.wipe used to be
    # endpoint-inverted; it now honors 0 -> A / 1 -> B like crossfade, so
    # endpoints are asserted on wipe directly.
    tx0 = cpu_transition_fallback(frame_a, frame_b, 0.0, "tx.wipe")
    tx1 = cpu_transition_fallback(frame_a, frame_b, 1.0, "tx.wipe")
    assert _mean_abs_diff(tx0.rgba, frame_a.rgba) < ENDPOINT_TOL
    assert _mean_abs_diff(tx1.rgba, frame_b.rgba) < ENDPOINT_TOL
    assert _mean_abs_diff(tx0.rgba, frame_a.rgba) < ENDPOINT_TOL
    assert _mean_abs_diff(tx1.rgba, frame_b.rgba) < ENDPOINT_TOL
    mid = cpu_transition_fallback(frame_a, frame_b, 0.5, "tx.wipe")
    assert _mean_abs_diff(mid.rgba, frame_a.rgba) > DIFFER_TOL
    assert _mean_abs_diff(mid.rgba, frame_b.rgba) > DIFFER_TOL
    with pytest.raises(DomainError) as exc:
        cpu_effect_fallback(frame_a, "fx.nope")
    assert exc.value.payload["code"] == "UNSUPPORTED"


def test_valid_cpu_fallback_stays_on_browser(
        two_frames: tuple[FrameInput, FrameInput]):
    """A named fallback does not divert a healthy browser render."""
    clear_frame_fx_cache()
    (frame_a, _) = two_frames
    out = render_frame_effect(FrameEffectSpec(
        frame=frame_a, author_js=EFFECT_JS, progress=1.0,
        cpu_fallback="fx.rgb_shift"))
    assert not out.fallback_used and out.fallback_id is None
    assert _mean_abs_diff(out.rgba, frame_a.rgba) > DIFFER_TOL


def test_output_png_decodes(two_frames: tuple[FrameInput, FrameInput]):
    clear_frame_fx_cache()
    frame_a, frame_b = two_frames
    out = render_frame_transition(FrameTransitionSpec(
        a=frame_a, b=frame_b, progress=0.5, author_js=TRANSITION_JS))
    img = Image.open(io.BytesIO(out.png)).convert("RGBA")
    assert img.size == (W, H)


def test_frame_fx_sequence_reuses_browser_and_resets_author_state(monkeypatch):
    starts = 0
    original = BrowserExecutor.start

    def start(executor):
        nonlocal starts
        starts += 1
        return original(executor)

    monkeypatch.setattr(BrowserExecutor, "start", start)
    js = '''
let calls = 0;
window.VidCraftFx = { render(progress) {
    const ctx = document.getElementById('vc-fx').getContext('2d');
    ctx.fillStyle = (++calls === 1 && !localStorage.getItem('seen')) ? '#00ff00' : '#ff0000';
    localStorage.setItem('seen', 'yes');
    ctx.fillRect(0, 0, 8, 8);
}};
'''
    with frame_fx_sequence(8, 8, Rational(num=30, den=1), js, ("a",), {}) as render:
        pixels = bytes(8 * 8 * 4)
        assert render((pixels,), 0).rgba[:4] == bytes((0, 255, 0, 255))
        assert render((pixels,), 1).rgba[:4] == bytes((0, 255, 0, 255))
    assert starts == 1

"""Wave 6 phase 3 (Worker B): v2 video parity extensions.

Covers ``render.executor_v2_video`` only (v1 untouched — no edits outside
this file's target module): partial overlays (dx/dy/opacity/sub-canvas),
crossfade through the existing CPU ``tx.crossfade`` with the registry
endpoint contract, constant rational source speed, per-clip audio
gain/mute, and VCM placement spanning source boundaries. Ducking/loudnorm,
float speeds/ramps, non-crossfade transitions and blend modes stay loud
``UNSUPPORTED``/``SCHEMA``. Differentials run the same editorial through
v1 (``compiler`` + ``ffmpeg_backend``) and assert agreement; v1 output is
never changed to match v2.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest
from PIL import Image

from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import (
    Canvas,
    Clip,
    Project,
    Timebase,
    Track,
    Transition,
)
from vidcraft.render import code_effects as _fx
from vidcraft.render import executor_v2_video as v2v
from vidcraft.render import ffmpeg_backend as v1
from vidcraft.settings import Settings

needs_ffmpeg = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
    reason="needs real ffmpeg/ffprobe",
)

W, H = 160, 90


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws")


def _png(path: Path, color=(200, 60, 60), size=(160, 90)) -> Path:
    Image.new("RGB", size, color).save(path)
    return path


def _fixture_video(s: Settings, path: Path, dur: float = 2.0) -> Path:
    cmd = [s.ffmpeg_bin, "-y", "-v", "error",
           "-f", "lavfi", "-i",
           f"testsrc2=size={W}x{H}:rate=30:duration={dur}",
           "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast",
           str(path)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                          shell=False)
    assert proc.returncode == 0, proc.stderr[-500:]
    return path


def _sine_wav(s: Settings, path: Path, dur: float = 2.0) -> Path:
    proc = subprocess.run(
        [s.ffmpeg_bin, "-hide_banner", "-v", "error",
         "-f", "lavfi", "-i", f"sine=frequency=440:duration={dur}",
         "-ar", "48000", "-ac", "1", str(path)],
        capture_output=True, text=True, timeout=60, shell=False)
    assert proc.returncode == 0, proc.stderr[:200]
    return path


def _slice(**kw) -> v2v.VideoSliceSpec:
    kw.setdefault("width", W)
    kw.setdefault("height", H)
    kw.setdefault("fps_num", 30)
    kw.setdefault("fps_den", 1)
    if "sources" not in kw:
        kw["sources"] = [v2v.SliceSource(kind="color", duration_frames=30,
                                          params={"color": "#112233"})]
    return v2v.VideoSliceSpec(**kw)


def _mean_volume_db(s: Settings, path: Path) -> float:
    proc = subprocess.run(
        [s.ffmpeg_bin, "-hide_banner", "-i", str(path),
         "-af", "volumedetect", "-f", "null", "-"],
        capture_output=True, text=True, timeout=60, shell=False)
    match = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", proc.stderr)
    assert match, proc.stderr[-500:]
    return float(match.group(1))


def _grab_mean(path: Path, at: float):
    from vidcraft.render import frames as _frames

    (grab,) = _frames.grab_frames(path, [at])
    import numpy as np

    return np.asarray(grab).astype(float)


# ---------------------------------------------------------------------------
# rational speed mapping: exact, no float as source of truth
# ---------------------------------------------------------------------------


def test_map_source_frame_at_speed_exact() -> None:
    # Identity parity with the speed-1 mapper on matched rates.
    for f in range(30):
        assert v2v.map_source_frame_at_speed(30, 30, 1, 30, 1, 1, 1) \
            == v2v.map_source_frame(30, 30, 1, 30, 1) == 30
        assert v2v.map_source_frame_at_speed(f, 30, 1, 30, 1) == f
    # Constant rates: output frame 15 @2x consumes source frame 30.
    assert v2v.map_source_frame_at_speed(15, 30, 1, 30, 1, 2, 1) == 30
    assert v2v.map_source_frame_at_speed(15, 30, 1, 30, 1, 1, 2) == 7
    # Mixed rates + speed in one exact integer step: 30 fps project frame
    # 15 @2x on a 25 fps source -> floor(0.5 * 2 * 25) = 25.
    assert v2v.map_source_frame_at_speed(15, 25, 1, 30, 1, 2, 1) == 25
    # NTSC project frame 30 (t = 1.001 s) @1x on a 30 fps source -> 30.
    assert v2v.map_source_frame_at_speed(30, 30, 1, 30000, 1001) == 30
    with pytest.raises(DomainError):
        v2v.map_source_frame_at_speed(-1, 30, 1, 30, 1)
    with pytest.raises(DomainError):
        v2v.map_source_frame_at_speed(5, 30, 1, 30, 1, 0, 1)


# ---------------------------------------------------------------------------
# parity matrix: new supported keys, old blocks intact
# ---------------------------------------------------------------------------


def test_parity_matrix_wave6() -> None:
    for feature in ("partial-windows", "transition-crossfade",
                    "constant-speed", "audio-gain-mute", "vcm-placement"):
        assert v2v.PARITY_V2VIDEO[feature] == "supported", feature
    for feature in ("speed-curves", "audio-duck", "audio-loudness",
                    "complex-transitions", "blend-modes",
                    "motion-masks-fx", "vcm-render"):
        assert v2v.PARITY_V2VIDEO[feature] == "unsupported", feature
    report = v2v.check_support(_slice())
    assert report["executable"] is True
    assert report["total_frames"] == 30


def _code(spec: v2v.VideoSliceSpec) -> str:
    with pytest.raises(DomainError) as exc:
        v2v.ensure_supported(spec)
    return exc.value.payload["code"]


def test_blocks_unsupported() -> None:
    vid = str(Path("x.mp4"))
    cases = [
        # float speed (rational speed_num/speed_den is the supported path)
        _slice(sources=[v2v.SliceSource(
            kind="video", duration_frames=10,
            params={"path": vid, "speed": 2.0})]),
        # ramps and time effects
        _slice(sources=[v2v.SliceSource(
            kind="video", duration_frames=10,
            params={"path": vid, "speed_curve": [{"frame": 0}]})]),
        _slice(sources=[v2v.SliceSource(
            kind="video", duration_frames=10,
            params={"path": vid, "effects": [{"id": "time.reverse"}]})]),
        _slice(sources=[v2v.SliceSource(
            kind="video", duration_frames=10,
            params={"path": vid, "effects": [{"id": "time.freeze"}]})]),
        # rational speed on stills (stills have no time axis in either path)
        _slice(sources=[v2v.SliceSource(
            kind="image", duration_frames=10,
            params={"path": vid, "speed_num": 2, "speed_den": 1})]),
        _slice(sources=[v2v.SliceSource(
            kind="color", duration_frames=10,
            params={"color": "#000000", "speed_num": 1, "speed_den": 2})]),
        # non-crossfade transitions, and crossfade without a duration entry
        _slice(sources=[v2v.SliceSource(kind="color", duration_frames=10,
                                        params={"color": "#000000"}),
                        v2v.SliceSource(kind="color", duration_frames=10,
                                        params={"color": "#112233"})],
               transitions=["transition.wipe_left"],
               transition_durations=[5]),
        _slice(sources=[v2v.SliceSource(kind="color", duration_frames=10,
                                        params={"color": "#000000"}),
                        v2v.SliceSource(kind="color", duration_frames=10,
                                        params={"color": "#112233"})],
               transitions=["transition.slide_left"],
               transition_durations=[5]),
        _slice(sources=[v2v.SliceSource(kind="color", duration_frames=10,
                                        params={"color": "#000000"}),
                        v2v.SliceSource(kind="color", duration_frames=10,
                                        params={"color": "#112233"})],
               transitions=["transition.crossfade"]),
        _slice(sources=[v2v.SliceSource(kind="color", duration_frames=10,
                                        params={"color": "#000000"}),
                        v2v.SliceSource(kind="color", duration_frames=10,
                                        params={"color": "#112233"})],
               transitions=["crossfade"], transition_durations=[0]),
        # v1-only audio policies raise explicitly instead of being ignored
        _slice(audio_duck={"voice_track": "A1"}),
        _slice(audio_loudness={"target_lufs": -14.0}),
        # gain outside the v1 set_gain range is refused
        _slice(sources=[v2v.SliceSource(kind="color", duration_frames=60,
                                        params={"color": "#223344"})],
               audio=[v2v.SliceAudio(asset=Path("b.wav"), start_frame=0,
                                      duration_frames=60, gain_db=30.0)]),
    ]
    for spec in cases:
        assert _code(spec) == "UNSUPPORTED"


def test_blocks_schema() -> None:
    base = [v2v.SliceSource(kind="color", duration_frames=30,
                            params={"color": "#000000"}),
            v2v.SliceSource(kind="color", duration_frames=30,
                            params={"color": "#112233"})]
    # cut with an overlap duration is contradictory input
    assert _code(_slice(sources=base, transitions=["cut"],
                        transition_durations=[4])) == "SCHEMA"
    # crossfade longer than either side's handles (v1 would cut silently)
    assert _code(_slice(sources=base, transitions=["crossfade"],
                        transition_durations=[30])) == "SCHEMA"
    assert _code(_slice(sources=base, transitions=["crossfade"],
                        transition_durations=[31])) == "SCHEMA"
    # length / value validation
    assert _code(_slice(sources=base, transitions=["cut", "cut", "cut"])
                 ) == "SCHEMA"
    assert _code(_slice(sources=base, transition_durations=[1, 2, 3])
                 ) == "SCHEMA"
    assert _code(_slice(sources=base, transitions=["crossfade"],
                        transition_durations=[-2])) == "SCHEMA"
    assert _code(_slice(
        sources=[v2v.SliceSource(kind="color", duration_frames=10,
                                 params={"color": "#000000"},
                                 vcm_fit="stretch")])) == "SCHEMA"


def test_crossfade_endpoint_contract_cpu() -> None:
    a = Image.new("RGBA", (32, 18), (200, 60, 60, 255))
    b = Image.new("RGBA", (32, 18), (60, 200, 60, 255))
    first = _fx.apply_transition("tx.crossfade", a, b, 0.0, {})
    last = _fx.apply_transition("tx.crossfade", a, b, 1.0, {})
    import numpy as np

    assert np.array_equal(np.asarray(first), np.asarray(a))
    assert np.array_equal(np.asarray(last), np.asarray(b))
    mid = _fx.apply_transition("tx.crossfade", a, b, 0.5, {})
    mean = np.asarray(mid).astype(float).mean(axis=(0, 1))
    assert abs(mean[0] - mean[1]) < 30  # even mix, neither side dominates
    with pytest.raises(DomainError):
        _fx.apply_transition("tx.nope", a, b, 0.5, {})


# ---------------------------------------------------------------------------
# partial overlays: placement, opacity, clipping (exact, no encode drift)
# ---------------------------------------------------------------------------


def test_partial_overlay_pixels_exact() -> None:
    base = Image.new("RGBA", (W, H), (10, 20, 30, 255))
    red = Image.new("RGBA", (40, 40), (255, 0, 0, 255))
    spec = _slice(overlays=[v2v.SliceOverlay(image=red, dx=10, dy=10)])
    out = v2v.compose_frame(base, spec, 0, {})
    assert out.getpixel((0, 0)) == (10, 20, 30, 255)  # outside untouched
    assert out.getpixel((15, 15)) == (255, 0, 0, 255)  # inside lands
    # half opacity blends against the base
    spec_half = _slice(overlays=[v2v.SliceOverlay(image=red, dx=10, dy=10,
                                                  opacity=0.5)])
    half = v2v.compose_frame(base, spec_half, 0, {})
    px = half.getpixel((15, 15))
    assert px == (132, 10, 15, 255)
    # negative offsets clip instead of raising; visible part still lands
    spec_neg = _slice(overlays=[v2v.SliceOverlay(image=red, dx=-20, dy=-20)])
    neg = v2v.compose_frame(base, spec_neg, 0, {})
    assert neg.getpixel((0, 0)) == (255, 0, 0, 255)
    assert neg.getpixel((30, 30)) == (10, 20, 30, 255)
    # oversize overlays clip to the canvas
    big = Image.new("RGBA", (W * 2, H * 2), (0, 255, 0, 255))
    spec_big = _slice(overlays=[v2v.SliceOverlay(image=big)])
    assert v2v.compose_frame(base, spec_big, 0, {}).size == (W, H)


# ---------------------------------------------------------------------------
# crossfade render: shrink model, endpoint purity, interior blend
# ---------------------------------------------------------------------------


@needs_ffmpeg
def test_crossfade_render_shrinks_and_blends(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    a = _png(tmp_path / "a.png", color=(200, 60, 60))
    b = _png(tmp_path / "b.png", color=(60, 200, 60))
    spec = _slice(sources=[
        v2v.SliceSource(kind="image", duration_frames=30,
                        params={"path": str(a)}),
        v2v.SliceSource(kind="image", duration_frames=30,
                        params={"path": str(b)}),
    ], transitions=["crossfade"], transition_durations=[10])
    assert v2v.check_support(spec)["total_frames"] == 50
    out = tmp_path / "x.mp4"
    result = v2v.render_slice(spec, out, settings=s)
    assert result.frame_count == 50
    info = v2v.probe_streams(s, out)
    assert abs(info["video_duration"] - 50 / 30) < 0.25
    early = _grab_mean(out, 0.05)[:, :, 2].mean()  # pure A: red (BGR)
    late = _grab_mean(out, info["video_duration"] - 0.05)[:, :, 1].mean()
    assert early > 150
    assert late > 150
    mid = _grab_mean(out, 0.82)  # output frame 24: overlap k=4, p=5/11
    r, g = mid[:, :, 2].mean(), mid[:, :, 1].mean()
    assert abs(r - g) < 60
    assert min(r, g) > 80
    # interior matches the linear blend model, not either endpoint
    p = 5 / 11
    for channel, va, vb in ((2, 200.0, 60.0), (1, 60.0, 200.0)):
        assert abs(mid[:, :, channel].mean() - (va * (1 - p) + vb * p)) < 25


@needs_ffmpeg
def test_differential_v1_crossfade(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    a = _png(tmp_path / "a.png", color=(200, 60, 60))
    b = _png(tmp_path / "b.png", color=(60, 200, 60))
    project = Project(
        project_id="w6-xf", timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=W, height=H),
        tracks=[Track(id="V1", type="video", clips=[
            Clip(id="c1", asset_id="img_a", track_id="V1",
                 start_frame=0, duration_frames=30, src_in=0, src_out=30),
            Clip(id="c2", asset_id="img_b", track_id="V1",
                 start_frame=30, duration_frames=30, src_in=0, src_out=30),
        ])],
        transitions=[Transition(id="transition.crossfade",
                                left_clip_id="c1", right_clip_id="c2",
                                duration_frames=10)])
    v1_out = tmp_path / "v1x.mp4"
    v1.render_project(s, project, {"img_a": a, "img_b": b}, v1_out,
                      crf=30, preset="ultrafast", asset_meta={})
    spec = _slice(sources=[
        v2v.SliceSource(kind="image", duration_frames=30,
                        params={"path": str(a)}),
        v2v.SliceSource(kind="image", duration_frames=30,
                        params={"path": str(b)}),
    ], transitions=["transition.crossfade"], transition_durations=[10])
    v2_out = tmp_path / "v2x.mp4"
    v2v.render_slice(spec, v2_out, settings=s)
    i1, i2 = v2v.probe_streams(s, v1_out), v2v.probe_streams(s, v2_out)
    # Same editorial window (v1's xfade filter emits one rounding frame).
    assert abs(i1["video_duration"] - i2["video_duration"]) < 0.30
    from vidcraft.render import frames as _frames

    import numpy as np

    for at in (0.5, 1.5):  # outside the overlap: identical picture
        (f1,) = _frames.grab_frames(v1_out, [at])
        (f2,) = _frames.grab_frames(v2_out, [at])
        diff = np.abs(np.asarray(f1).astype(int) - np.asarray(f2).astype(int))
        assert diff.mean() < 8.0
    # NOTE (master state): v1 still feeds a trimmed tail into xfade with the
    # historical da-d offset, so a still-image overlap renders as a cut while
    # v2 blends through tx.crossfade — interiors differ by construction;
    # endpoints agree. The honest-offset v1 fix and its parity test exist
    # only on the unmerged Wave 8 branches (not on master). Interior pixel
    # parity stays sampled, not exhaustive.


@needs_ffmpeg
def test_differential_v1_partial_overlay(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    a = _png(tmp_path / "a.png", color=(200, 60, 60))
    red = Image.new("RGBA", (40, 40), (255, 0, 0, 255))
    red_path = tmp_path / "red40.png"
    red.save(red_path)
    project = Project(
        project_id="w6-ov", timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=W, height=H),
        tracks=[
            Track(id="V1", type="video", clips=[
                Clip(id="c1", asset_id="img_a", track_id="V1",
                     start_frame=0, duration_frames=60,
                     src_in=0, src_out=60)]),
            Track(id="O1", type="overlay", clips=[
                Clip(id="ov1", asset_id="ov", track_id="O1",
                     start_frame=0, duration_frames=60, src_in=0, src_out=60,
                     transform={"x": 10, "y": 10, "scale": 40 / 480})]),
        ])
    v1_out = tmp_path / "v1ov.mp4"
    v1.render_project(s, project, {"img_a": a, "ov": red_path}, v1_out,
                      crf=30, preset="ultrafast", asset_meta={})
    spec = _slice(sources=[v2v.SliceSource(
        kind="image", duration_frames=60, params={"path": str(a)})],
        overlays=[v2v.SliceOverlay(image=red, dx=10, dy=10)])
    v2_out = tmp_path / "v2ov.mp4"
    v2v.render_slice(spec, v2_out, settings=s)
    i1, i2 = v2v.probe_streams(s, v1_out), v2v.probe_streams(s, v2_out)
    assert abs(i1["video_duration"] - i2["video_duration"]) < 0.25
    from vidcraft.render import frames as _frames

    import numpy as np

    (f1,) = _frames.grab_frames(v1_out, [0.5])
    (f2,) = _frames.grab_frames(v2_out, [0.5])
    diff = np.abs(np.asarray(f1).astype(int) - np.asarray(f2).astype(int))
    assert diff.mean() < 8.0


# ---------------------------------------------------------------------------
# constant rational speed (+ src_in windows)
# ---------------------------------------------------------------------------


@needs_ffmpeg
def test_constant_speed_render(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    src = _fixture_video(s, tmp_path / "src.mp4", dur=2.0)
    spec = _slice(sources=[v2v.SliceSource(
        kind="video", duration_frames=30,
        params={"path": str(src), "speed_num": 2, "speed_den": 1})])
    out = tmp_path / "fast.mp4"
    result = v2v.render_slice(spec, out, settings=s)
    assert result.frame_count == 30  # timeline duration unchanged
    assert abs(v2v.probe_streams(s, out)["video_duration"] - 1.0) < 0.25
    # first output frame decodes source frame 0 in both paths (BGR grab)
    first = _grab_mean(out, 0.02)
    ref = v2v.decode_video_frame(src, 0, W, H)
    import numpy as np

    ref_bgr = np.asarray(ref.convert("RGB")).astype(float)[:, :, ::-1]
    diff = np.abs(first - ref_bgr)
    assert diff.mean() < 20.0
    # a shifted window renders visibly different content
    shifted = _slice(sources=[v2v.SliceSource(
        kind="video", duration_frames=15,
        params={"path": str(src), "src_in": 30,
                "speed_num": 2, "speed_den": 1})])
    p0, p1 = tmp_path / "w0.mp4", tmp_path / "w1.mp4"
    v2v.render_slice(spec, p0, settings=s)
    v2v.render_slice(shifted, p1, settings=s)
    from vidcraft.render import frames as _frames

    (g0,) = _frames.grab_frames(p0, [0.5])
    (g1,) = _frames.grab_frames(p1, [0.25])
    assert not np.array_equal(np.asarray(g0), np.asarray(g1))


@needs_ffmpeg
def test_differential_v1_constant_speed(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    src = _fixture_video(s, tmp_path / "src.mp4", dur=2.0)
    project = Project(
        project_id="w6-sp", timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=W, height=H),
        tracks=[Track(id="V1", type="video", clips=[
            Clip(id="c1", asset_id="vid", track_id="V1",
                 start_frame=0, duration_frames=30,
                 src_in=0, src_out=60, speed=2.0)])])
    v1_out = tmp_path / "v1s.mp4"
    v1.render_project(s, project, {"vid": src}, v1_out,
                      crf=30, preset="ultrafast", asset_meta={})
    spec = _slice(sources=[v2v.SliceSource(
        kind="video", duration_frames=30,
        params={"path": str(src), "speed_num": 2, "speed_den": 1})])
    v2_out = tmp_path / "v2s.mp4"
    result = v2v.render_slice(spec, v2_out, settings=s)
    i1 = v2v.probe_streams(s, v1_out)
    assert result.frame_count == 30
    assert abs(i1["video_duration"] - 1.0) < 0.25
    from vidcraft.render import frames as _frames

    import numpy as np

    (f1,) = _frames.grab_frames(v1_out, [0.5])
    (f2,) = _frames.grab_frames(v2_out, [0.5])
    diff = np.abs(np.asarray(f1).astype(int) - np.asarray(f2).astype(int))
    # same 2x window through independent resamplers; 1-frame selection
    # differences on the high-motion synthetic source dominate the mean.
    assert diff.mean() < 20.0


@needs_ffmpeg
def test_half_speed_covers_half_window(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    src = _fixture_video(s, tmp_path / "src.mp4", dur=2.0)
    spec = _slice(sources=[v2v.SliceSource(
        kind="video", duration_frames=30,
        params={"path": str(src), "speed_num": 1, "speed_den": 2})])
    out = tmp_path / "slow.mp4"
    result = v2v.render_slice(spec, out, settings=s)
    assert result.frame_count == 30
    assert abs(v2v.probe_streams(s, out)["video_duration"] - 1.0) < 0.25
    assert v2v.map_source_frame_at_speed(29, 30, 1, 30, 1, 1, 2) == 14


# ---------------------------------------------------------------------------
# audio gain/mute (+ v1 differential, duck/loudnorm already blocked above)
# ---------------------------------------------------------------------------


@needs_ffmpeg
def test_audio_gain_exact_and_mute(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    wav = _sine_wav(s, tmp_path / "bed.wav", dur=2.0)

    def _render(gain: float, name: str, muted: bool = False) -> Path:
        spec = _slice(
            sources=[v2v.SliceSource(kind="color", duration_frames=60,
                                     params={"color": "#223344"})],
            audio=[v2v.SliceAudio(asset=wav, start_frame=0,
                                   duration_frames=60, gain_db=gain,
                                   muted=muted)])
        out = tmp_path / name
        v2v.render_slice(spec, out, settings=s)
        return out

    p0, p6 = _render(0.0, "g0.mp4"), _render(6.0, "g6.mp4")
    assert abs(_mean_volume_db(s, p6) - _mean_volume_db(s, p0) - 6.0) < 1.0
    for p in (p0, p6):
        info = v2v.probe_streams(s, p)
        assert info["has_audio"] is True
        assert abs(info["audio_duration"] - info["video_duration"]) < 0.15
    pm = _render(0.0, "muted.mp4", muted=True)
    assert v2v.probe_streams(s, pm)["has_audio"] is False


@needs_ffmpeg
def test_differential_v1_audio_gain(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    a = _png(tmp_path / "a.png", color=(200, 60, 60))
    wav = _sine_wav(s, tmp_path / "bed.wav", dur=2.0)
    project = Project(
        project_id="w6-au", timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=W, height=H),
        tracks=[
            Track(id="V1", type="video", clips=[
                Clip(id="c1", asset_id="img_a", track_id="V1",
                     start_frame=0, duration_frames=60,
                     src_in=0, src_out=60)]),
            Track(id="A1", type="audio", clips=[
                Clip(id="a1", asset_id="aud", track_id="A1",
                     start_frame=0, duration_frames=60,
                     src_in=0, src_out=60, gain_db=6.0)]),
        ])
    v1_out = tmp_path / "v1a.mp4"
    v1.render_project(s, project, {"img_a": a, "aud": wav}, v1_out,
                      crf=30, preset="ultrafast", asset_meta={})
    spec = _slice(
        sources=[v2v.SliceSource(kind="image", duration_frames=60,
                                 params={"path": str(a)})],
        audio=[v2v.SliceAudio(asset=wav, start_frame=0,
                              duration_frames=60, gain_db=6.0)])
    v2_out = tmp_path / "v2a.mp4"
    v2v.render_slice(spec, v2_out, settings=s)
    i1, i2 = v2v.probe_streams(s, v1_out), v2v.probe_streams(s, v2_out)
    assert abs(i1["video_duration"] - i2["video_duration"]) < 0.25
    assert abs(i1["audio_duration"] - i2["audio_duration"]) < 0.15
    # same policy direction on both paths (v1's bed limiter adds makeup
    # gain, so only the direction — not the absolute level — is asserted).
    ref = _slice(
        sources=[v2v.SliceSource(kind="color", duration_frames=60,
                                 params={"color": "#223344"})],
        audio=[v2v.SliceAudio(asset=wav, start_frame=0,
                              duration_frames=60, gain_db=0.0)])
    pref = tmp_path / "ref0.mp4"
    v2v.render_slice(ref, pref, settings=s)
    assert _mean_volume_db(s, v1_out) > _mean_volume_db(s, pref)
    assert _mean_volume_db(s, v2_out) > _mean_volume_db(s, pref)


# ---------------------------------------------------------------------------
# VCM placement: native-size ingest + spans across source boundaries
# ---------------------------------------------------------------------------


def test_vcm_placement_cover_and_none(tmp_path: Path) -> None:
    base = Image.new("RGBA", (W, H), (10, 20, 30, 255))
    small = Image.new("RGB", (40, 30), (200, 40, 40))
    small_path = tmp_path / "vcm_small.png"
    small.save(small_path)
    raw = small_path.read_bytes()
    # legacy cover: stretched to the full canvas
    cover = _slice(sources=[v2v.SliceSource(
        kind="color", duration_frames=5, params={"color": "#000000"},
        vcm_frames={0: raw})])
    assert v2v.compose_frame(base, cover, 0, {}).getpixel((150, 80))[0] > 150
    # none: native-size paste at (dx, dy); base shows through elsewhere
    placed = _slice(sources=[v2v.SliceSource(
        kind="color", duration_frames=5, params={"color": "#000000"},
        vcm_frames={0: raw}, vcm_dx=10, vcm_dy=10, vcm_fit="none")])
    frame = v2v.compose_frame(base, placed, 0, {})
    assert frame.getpixel((15, 15))[0] > 150
    assert frame.getpixel((150, 80)) == (10, 20, 30, 255)


@needs_ffmpeg
def test_vcm_spans_sources_in_output_order(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    reds = {i: _frame_png((220, 40, 40), i) for i in range(10)}
    blues = {i: _frame_png((40, 40, 220), i) for i in range(40, 50)}
    spec = _slice(sources=[
        v2v.SliceSource(kind="color", duration_frames=30,
                        params={"color": "#000000"}, vcm_frames=reds),
        v2v.SliceSource(kind="color", duration_frames=30,
                        params={"color": "#000000"}, vcm_frames=blues),
    ], transitions=["crossfade"], transition_durations=[10])
    out = tmp_path / "span.mp4"
    result = v2v.render_slice(spec, out, settings=s)
    assert result.frame_count == 50  # VCM keyed by output frame: no shift
    from vidcraft.render import frames as _frames

    import numpy as np

    (early,) = _frames.grab_frames(out, [0.1])   # output frame ~5: red
    (late,) = _frames.grab_frames(out, [1.5])    # output frame ~45: blue
    early_b = np.asarray(early)[:, :, 0].mean()  # BGR: channel 0 is blue
    late_b = np.asarray(late)[:, :, 0].mean()
    assert early_b < 100 < late_b


def _frame_png(color: tuple[int, int, int], seed: int) -> bytes:
    import io

    img = Image.new("RGB", (W, H), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    _ = seed
    return buf.getvalue()


# ---------------------------------------------------------------------------
# cache keys cover the new axes
# ---------------------------------------------------------------------------


def test_cache_keys_cover_new_axes(tmp_path: Path) -> None:
    a = _png(tmp_path / "a.png")

    def key(**kw) -> str:
        kw.setdefault("width", W)
        kw.setdefault("height", H)
        kw.setdefault("fps_num", 30)
        kw.setdefault("fps_den", 1)
        kw.setdefault("sources", [v2v.SliceSource(
            kind="image", duration_frames=30, params={"path": str(a)})])
        return v2v.composition_cache_key(v2v.VideoSliceSpec(**kw))

    base = key()
    assert key() == base
    red = Image.new("RGBA", (40, 40), (255, 0, 0, 255))
    assert key(overlays=[v2v.SliceOverlay(image=red, dx=10, dy=10)]) != \
        key(overlays=[v2v.SliceOverlay(image=red, dx=11, dy=10)])
    assert key(transition_durations=[]) != key(
        sources=[v2v.SliceSource(kind="color", duration_frames=15,
                                 params={"color": "#000000"}),
                 v2v.SliceSource(kind="color", duration_frames=15,
                                 params={"color": "#112233"})],
        transitions=["crossfade"], transition_durations=[5])
    wav = tmp_path / "b.wav"
    wav.write_bytes(b"\x00" * 64)
    assert key(audio=[v2v.SliceAudio(asset=wav, start_frame=0,
                                     duration_frames=30,
                                     gain_db=0.0)]) != \
        key(audio=[v2v.SliceAudio(asset=wav, start_frame=0,
                                  duration_frames=30, gain_db=6.0)])
    assert key(audio=[v2v.SliceAudio(asset=wav, start_frame=0,
                                     duration_frames=30,
                                     muted=False)]) != \
        key(audio=[v2v.SliceAudio(asset=wav, start_frame=0,
                                  duration_frames=30, muted=True)])
    assert key() != key(sources=[v2v.SliceSource(
        kind="image", duration_frames=30,
        params={"path": str(a), "speed_num": 2, "speed_den": 1})])


def test_check_support_total_shrinks_with_crossfade(tmp_path: Path) -> None:
    _ = tmp_path
    spec = _slice(sources=[
        v2v.SliceSource(kind="color", duration_frames=30,
                        params={"color": "#000000"}),
        v2v.SliceSource(kind="color", duration_frames=30,
                        params={"color": "#112233"}),
    ], transitions=["crossfade"], transition_durations=[10])
    report = v2v.check_support(spec)
    assert report["executable"] is True
    assert report["total_frames"] == 50
    assert v2v.ensure_supported(spec) == 50
    assert Fraction(50, 30) == v2v.frame_timestamp(50, 30, 1) - \
        v2v.frame_timestamp(0, 30, 1)

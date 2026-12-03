"""W5-05: minimal honest v2 video path — scheduler, decode, compose, encode.

Covers ``render.executor_v2_video`` only (new files; v1 untouched): rational
frame scheduling as pure-timing unit tests (no browser), host-side source
decode, still-stage grading + Pillow overlays + cuts + VCM ingest, audio
passthrough muxed with apad/atrim (A/V sync asserted with ffprobe stream
durations), content-addressed caching, cancel/failure cleanup, differentials
vs V1 on the SUPPORTED subset, and the explicit parity matrix where every
unsupported feature raises typed UNSUPPORTED instead of rendering wrong.
"""

from __future__ import annotations

import shutil
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest
from PIL import Image

from vidcraft.codevideo import runtime as _codevideo_runtime
from vidcraft.domain.errors import DomainError
from vidcraft.render import executor_v2, executor_v2_video as v2v
from vidcraft.settings import Settings
from vidcraft.storage.jobs import Cancelled

needs_ffmpeg = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
    reason="needs real ffmpeg/ffprobe",
)
needs_browser = pytest.mark.skipif(
    not _codevideo_runtime.probe_render()["configured"],
    reason="Playwright's managed Chromium is not configured",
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


# ---------------------------------------------------------------------------
# scheduler: pure rational timing (no browser, no ffmpeg)
# ---------------------------------------------------------------------------


def test_schedule_counts_24_25_30fps() -> None:
    for num, den in ((24, 1), (25, 1), (30, 1)):
        stamps = v2v.schedule_frames(num, den, 2 * num)
        assert len(stamps) == 2 * num
        assert stamps[0] == Fraction(0, 1)
        assert stamps[-1] == Fraction((2 * num - 1) * den, num)
        # exact total duration: 2 seconds for every rate
        assert stamps[-1] + Fraction(den, num) == Fraction(2, 1)


def test_schedule_ntsc_30000_1001_exact() -> None:
    stamps = v2v.schedule_frames(30000, 1001, 30000)
    assert len(stamps) == 30000
    total = stamps[-1] + Fraction(1001, 30000)
    assert total == Fraction(1001, 1)  # 30000 frames @ 30000/1001 = 1001 s
    assert v2v.frame_timestamp(30000, 30000, 1001) == Fraction(1001, 1)


def test_schedule_rejects_nonpositive() -> None:
    with pytest.raises(DomainError):
        v2v.schedule_frames(0, 1, 10)
    with pytest.raises(DomainError):
        v2v.schedule_frames(30, 1, 0)


def test_mixed_source_rates_floor_map() -> None:
    # 30 fps project frame 15 sits at t=0.5 s -> 25 fps source frame 12.
    assert v2v.map_source_frame(15, 25, 1, 30, 1) == 12
    # NTSC project frame at t=1.001 s maps onto 30 fps source frame 30.
    assert v2v.map_source_frame(30, 30, 1, 30000, 1001) == 30
    # identity on matched rates
    assert v2v.map_source_frame(7, 30, 1, 30, 1) == 7


def test_vfr_stamps_prior_rule_pure_timing() -> None:
    stamps = [Fraction(i, 10) for i in range(20)]  # 10 fps irregular source
    assert v2v.map_vfr_stamps(stamps, Fraction(0, 1)) == 0
    assert v2v.map_vfr_stamps(stamps, Fraction(15, 100)) == 1
    assert v2v.map_vfr_stamps(stamps, Fraction(19, 10)) == 19
    with pytest.raises(DomainError):
        v2v.map_vfr_stamps([], Fraction(0, 1))
    with pytest.raises(DomainError):
        v2v.map_vfr_stamps(stamps, Fraction(-1, 10))


# ---------------------------------------------------------------------------
# decode: images + silent video (host-side, no browser)
# ---------------------------------------------------------------------------


@needs_ffmpeg
def test_decode_image_cover_fit(tmp_path: Path) -> None:
    src = _png(tmp_path / "wide.png", size=(320, 90))
    frame = v2v.decode_image(src, W, H)
    assert frame.size == (W, H)


@needs_ffmpeg
def test_decode_video_frame_host_side(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    mp4 = _fixture_video(s, tmp_path / "src.mp4")
    frame = v2v.decode_video_frame(mp4, 10, W, H)
    assert frame.size == (W, H)
    assert frame.convert("RGB").getbbox() is not None
    with pytest.raises(DomainError):
        v2v.decode_video_frame(mp4, 10_000, W, H)  # past EOF: loud, not blank


@needs_ffmpeg
def test_silent_video_has_no_audio(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    mp4 = _fixture_video(s, tmp_path / "silent.mp4")
    info = v2v.probe_streams(s, mp4)
    assert info["has_audio"] is False
    assert info["video_duration"] > 0


# ---------------------------------------------------------------------------
# round-trip: cut + overlay + grade + VCM ingest (synthetic PNGs, no browser)
# ---------------------------------------------------------------------------


@needs_ffmpeg
def test_roundtrip_cut_images_gap(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    a = _png(tmp_path / "a.png", color=(200, 60, 60))
    b = _png(tmp_path / "b.png", color=(60, 200, 60))
    spec = _slice(sources=[
        v2v.SliceSource(kind="image", duration_frames=30,
                        params={"path": str(a)}),
        v2v.SliceSource(kind="color", duration_frames=15,
                        params={"color": "#000000"}),
        v2v.SliceSource(kind="image", duration_frames=30,
                        params={"path": str(b)}),
    ], transitions=["cut", "cut"])
    out = tmp_path / "cut.mp4"
    result = v2v.render_slice(spec, out, settings=s)
    assert out.is_file() and out.stat().st_size > 0
    assert result.frame_count == 75
    info = v2v.probe_streams(s, out)
    assert abs(info["video_duration"] - 75 / 30) < 0.25


@needs_ffmpeg
def test_overlay_changes_pixels(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    plain = _slice()
    over_img = Image.new("RGBA", (40, 40), (255, 0, 0, 255))
    overlaid = _slice(overlays=[v2v.SliceOverlay(image=over_img,
                                                 dx=10, dy=10)])
    p0 = tmp_path / "plain.mp4"
    p1 = tmp_path / "over.mp4"
    v2v.render_slice(plain, p0, settings=s)
    v2v.render_slice(overlaid, p1, settings=s)
    from vidcraft.render import frames as _frames

    (f0,) = _frames.grab_frames(p0, [0.5])
    (f1,) = _frames.grab_frames(p1, [0.5])
    import numpy as np

    assert not np.array_equal(np.asarray(f0), np.asarray(f1))


@needs_ffmpeg
def test_still_grade_delegates_and_changes_pixels(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    a = _png(tmp_path / "a.png", color=(128, 128, 128))
    base = [v2v.SliceSource(kind="image", duration_frames=15,
                            params={"path": str(a)})]
    graded = [v2v.SliceSource(kind="image", duration_frames=15,
                              params={"path": str(a)},
                              grade={"brightness": 0.4})]
    p0, p1 = tmp_path / "g0.mp4", tmp_path / "g1.mp4"
    v2v.render_slice(_slice(sources=base), p0, settings=s)
    v2v.render_slice(_slice(sources=graded), p1, settings=s)
    from vidcraft.render import frames as _frames

    (f0,) = _frames.grab_frames(p0, [0.25])
    (f1,) = _frames.grab_frames(p1, [0.25])
    import numpy as np

    assert np.asarray(f1).mean() > np.asarray(f0).mean() + 5


@needs_ffmpeg
def test_vcm_ingest_synthetic_png(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    buf_path = tmp_path / "vcm.png"
    Image.new("RGB", (W, H), (10, 20, 200)).save(buf_path)
    raw = buf_path.read_bytes()
    spec = _slice(sources=[v2v.SliceSource(
        kind="color", duration_frames=15, params={"color": "#000000"},
        vcm_frames={i: raw for i in range(15)})])
    out = tmp_path / "vcm.mp4"
    result = v2v.render_slice(spec, out, settings=s)
    assert result.frame_count == 15
    from vidcraft.render import frames as _frames

    (grab,) = _frames.grab_frames(out, [0.25])
    import numpy as np

    blue = np.asarray(grab)[:, :, 0].mean()  # BGR: channel 0 is blue
    assert blue > 100  # VCM pixels land on the composed frame


@needs_ffmpeg
@needs_browser
def test_vcm_ingest_from_scene_runtime(tmp_path: Path) -> None:
    from vidcraft.codevideo.composition import Composition, Layer, Scene
    from vidcraft.render.scene_runtime import (
        CompositionSession,
        SceneRenderContext,
    )

    s = _settings(tmp_path)
    comp = Composition(
        id="v2v-demo", width=W, height=H,
        scenes=[Scene(id="only", duration_frames=10, background="#101828",
                      layers=[Layer(id="t", kind="component", ref="TitleCard",
                                    start_frame=0, duration_frames=10,
                                    params={"headline": "V2 VIDEO",
                                            "subline": "vcm ingest"})])])
    with CompositionSession(comp, SceneRenderContext()) as session:
        assert session.total_frames == 10
        pngs = {i: session.render_frame(i).frame.png for i in range(10)}
    spec = _slice(sources=[v2v.SliceSource(
        kind="color", duration_frames=10, params={"color": "#000000"},
        vcm_frames=pngs)])
    out = tmp_path / "vcm_real.mp4"
    result = v2v.render_slice(spec, out, settings=s)
    assert result.frame_count == 10
    info = v2v.probe_streams(s, out)
    assert abs(info["video_duration"] - 10 / 30) < 0.25


# ---------------------------------------------------------------------------
# audio: passthrough mux, A/V sync exact by construction
# ---------------------------------------------------------------------------


@needs_ffmpeg
def test_audio_passthrough_sync(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    wav = _sine_wav(s, tmp_path / "bed.wav", dur=2.0)
    spec = _slice(
        sources=[v2v.SliceSource(kind="color", duration_frames=60,
                                 params={"color": "#223344"})],
        audio=[v2v.SliceAudio(asset=wav, start_frame=0,
                              duration_frames=60, src_in_sec=0.0)])
    out = tmp_path / "av.mp4"
    v2v.render_slice(spec, out, settings=s)
    info = v2v.probe_streams(s, out)
    assert info["has_audio"] is True
    assert info["audio_duration"] is not None
    assert abs(info["audio_duration"] - info["video_duration"]) < 0.15
    assert abs(info["video_duration"] - 2.0) < 0.25


@needs_ffmpeg
def test_audio_delayed_bed_still_exact(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    wav = _sine_wav(s, tmp_path / "bed.wav", dur=2.0)
    spec = _slice(
        sources=[v2v.SliceSource(kind="color", duration_frames=60,
                                 params={"color": "#223344"})],
        audio=[v2v.SliceAudio(asset=wav, start_frame=30,
                              duration_frames=30, src_in_sec=0.0)])
    out = tmp_path / "av_delay.mp4"
    v2v.render_slice(spec, out, settings=s)
    info = v2v.probe_streams(s, out)
    assert info["has_audio"] is True
    assert abs(info["audio_duration"] - info["video_duration"]) < 0.15


# ---------------------------------------------------------------------------
# cache + cancel + failure cleanup
# ---------------------------------------------------------------------------


@needs_ffmpeg
def test_cache_hit_and_invalidation(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    a = _png(tmp_path / "a.png")
    spec = _slice(sources=[v2v.SliceSource(kind="image", duration_frames=15,
                                          params={"path": str(a)})])
    cache = tmp_path / "cache"
    first = v2v.render_slice_cached(spec, cache, settings=s)
    assert first.cache_hit is False
    second = v2v.render_slice_cached(spec, cache, settings=s)
    assert second.cache_hit is True
    assert second.path == first.path
    key_before = v2v.composition_cache_key(spec)
    b = _png(tmp_path / "b.png", color=(10, 200, 10))
    changed = _slice(sources=[v2v.SliceSource(
        kind="image", duration_frames=15, params={"path": str(b)})])
    assert v2v.composition_cache_key(changed) != key_before
    third = v2v.render_slice_cached(changed, cache, settings=s)
    assert third.cache_hit is False


@needs_ffmpeg
def test_cancel_leaves_no_output(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    spec = _slice(sources=[v2v.SliceSource(kind="color", duration_frames=30,
                                          params={"color": "#112233"})])
    out = tmp_path / "cancelled.mp4"
    with pytest.raises(Cancelled):
        v2v.render_slice(spec, out, settings=s, cancel=lambda: True)
    assert not out.exists()


@needs_ffmpeg
def test_failure_leaves_no_output(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    spec = _slice(sources=[v2v.SliceSource(
        kind="image", duration_frames=15,
        params={"path": str(tmp_path / "missing.png")})])
    out = tmp_path / "failed.mp4"
    with pytest.raises(DomainError):
        v2v.render_slice(spec, out, settings=s)
    assert not out.exists()


# ---------------------------------------------------------------------------
# parity matrix: supported executes, everything else raises UNSUPPORTED
# ---------------------------------------------------------------------------


def test_parity_matrix_supported_subset_executes() -> None:
    for feature in ("rational-schedule", "image-decode", "video-decode",
                    "color-source", "still-grade", "overlay-full-plan", "cut",
                    "vcm-ingest", "audio-passthrough", "cache",
                    "cancel-cleanup"):
        assert v2v.PARITY_V2VIDEO[feature] == "supported"
    report = v2v.check_support(_slice(transitions=[]))
    assert report["executable"] is True
    assert report["total_frames"] == 30


def test_parity_matrix_unsupported_raise() -> None:
    cases = [
        _slice(sources=[v2v.SliceSource(
            kind="video", duration_frames=10,
            params={"path": "x.mp4", "speed": 2.0})]),            # speed-curves
        _slice(sources=[v2v.SliceSource(
            kind="video", duration_frames=10,
            params={"path": "x.mp4", "speed_curve": [{"frame": 0}]})]),
        _slice(sources=[v2v.SliceSource(
            kind="color", duration_frames=10,
            params={"color": "#000000", "motion": {"x": []}})]),   # motion
        _slice(sources=[v2v.SliceSource(
            kind="color", duration_frames=10, params={"color": "#000000"},
            grade={"hue_deg": 10.0})]),                            # fx beyond grade
        _slice(sources=[v2v.SliceSource(kind="color", duration_frames=10,
                                        params={"color": "#000000"}),
                        v2v.SliceSource(kind="color", duration_frames=10,
                                        params={"color": "#112233"})],
               transitions=["transition.crossfade"]),              # overlap
    ]
    for spec in cases:
        with pytest.raises(DomainError) as exc:
            v2v.ensure_supported(spec)
        assert exc.value.payload["code"] == "UNSUPPORTED"


def test_v1_stays_default_path_untouched() -> None:
    # Our module imports the still stage but changes none of its behavior:
    # transition.cut is still honestly absent, still kinds unchanged.
    assert "transition.cut" not in executor_v2.TRANSITION_MAP
    assert "concat" not in executor_v2.STILL_KINDS
    assert "mux" not in executor_v2.STILL_KINDS


# ---------------------------------------------------------------------------
# differential vs V1 on the SUPPORTED subset (tiny canvas, ultrafast)
# ---------------------------------------------------------------------------


@needs_ffmpeg
def test_differential_v1_base_cuts(tmp_path: Path) -> None:
    from vidcraft.domain.models import Canvas, Clip, Project, Timebase, Track
    from vidcraft.render import ffmpeg_backend as v1

    s = _settings(tmp_path)
    a = _png(tmp_path / "a.png", color=(200, 60, 60))
    b = _png(tmp_path / "b.png", color=(60, 200, 60))
    assets = {"img_a": a, "img_b": b}
    meta = {"img_a": {"kind": "image"}, "img_b": {"kind": "image"}}
    project = Project(
        project_id="v2v-diff", timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=W, height=H),
        tracks=[Track(id="V1", type="video", clips=[
            Clip(id="c1", asset_id="img_a", track_id="V1",
                 start_frame=0, duration_frames=30, src_in=0, src_out=30),
            Clip(id="c2", asset_id="img_b", track_id="V1",
                 start_frame=45, duration_frames=30, src_in=0, src_out=30),
        ])])
    v1_out = tmp_path / "v1.mp4"
    v1.render_project(s, project, assets, v1_out, crf=30, preset="ultrafast",
                      asset_meta=meta)
    spec = _slice(sources=[
        v2v.SliceSource(kind="image", duration_frames=30,
                        params={"path": str(a)}),
        v2v.SliceSource(kind="color", duration_frames=15,
                        params={"color": "#000000"}),
        v2v.SliceSource(kind="image", duration_frames=30,
                        params={"path": str(b)}),
    ], transitions=["cut", "cut"])
    v2_out = tmp_path / "v2.mp4"
    v2v.render_slice(spec, v2_out, settings=s)
    v1_info = v2v.probe_streams(s, v1_out)
    v2_info = v2v.probe_streams(s, v2_out)
    # same editorial: 75 frames / 2.5 s, decodable on both paths
    assert abs(v1_info["video_duration"] - v2_info["video_duration"]) < 0.25
    assert abs(v2_info["video_duration"] - 75 / 30) < 0.25
    from vidcraft.render import frames as _frames

    import numpy as np

    (f1,) = _frames.grab_frames(v1_out, [0.5])
    (f2,) = _frames.grab_frames(v2_out, [0.5])
    diff = np.abs(np.asarray(f1).astype(int) - np.asarray(f2).astype(int))
    assert diff.mean() < 12.0  # same pixels, independent encodes

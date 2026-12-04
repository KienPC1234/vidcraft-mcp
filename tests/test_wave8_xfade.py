"""W8-04: frame-by-frame crossfade semantics (V1 honest xfade vs v2 slice).

Covers the first, interior and last overlap frames (not just endpoints),
multiple/chained transitions, mixed-rate mapping, and the short-middle
validation. Uses solid-colour stills so the expected blend is computable.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import numpy as np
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
from vidcraft.render import executor_v2_video as v2v
from vidcraft.render import ffmpeg_backend as v1
from vidcraft.settings import Settings

needs_ffmpeg = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
    reason="needs real ffmpeg/ffprobe")

W, H = 160, 90
A_RGB = (200, 60, 60)
B_RGB = (60, 200, 60)
C_RGB = (60, 60, 200)


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws")


def _png(path: Path, rgb) -> Path:
    Image.new("RGB", (W, H), rgb).save(path)
    return path


def _project(clips: int = 2) -> Project:
    colours = ["img_a", "img_b", "img_c"][:clips]
    clip_objs = [
        Clip(id=f"c{i + 1}", asset_id=asset, track_id="V1",
             start_frame=i * 30, duration_frames=30, src_in=0, src_out=30)
        for i, asset in enumerate(colours)
    ]
    transitions = [
        Transition(id="transition.crossfade",
                   left_clip_id=f"c{i + 1}", right_clip_id=f"c{i + 2}",
                   duration_frames=10)
        for i in range(clips - 1)
    ]
    return Project(
        project_id="w8-xf", timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=W, height=H),
        tracks=[Track(id="V1", type="video", clips=clip_objs)],
        transitions=transitions)


def _slice(sources: list[v2v.SliceSource], durations: list[int]) -> v2v.VideoSliceSpec:
    return v2v.VideoSliceSpec(
        width=W, height=H, fps_num=30, fps_den=1, sources=sources,
        transitions=["transition.crossfade"] * len(durations),
        transition_durations=durations)


def _frames(path: Path) -> np.ndarray:
    """Decode every frame sequentially (never timestamp seeking)."""
    import cv2

    cap = cv2.VideoCapture(str(path))
    frames = []
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            frames.append(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
    finally:
        cap.release()
    return np.asarray(frames)


def _near(frame: np.ndarray, rgb, tol: float = 12.0) -> bool:
    mean = frame.reshape(-1, 3).mean(axis=0)
    return bool(np.abs(mean - np.asarray(rgb)).max() <= tol)


# ---------------------------------------------------------------------------
# Plan + exact CPU blend (no encoder)
# ---------------------------------------------------------------------------


def test_frame_plan_chained_overlap_uses_k_over_d(tmp_path: Path) -> None:
    spec = _slice([
        v2v.SliceSource(kind="color", duration_frames=30,
                        params={"color": "#C83C3C"}),
        v2v.SliceSource(kind="color", duration_frames=30,
                        params={"color": "#3CC83C"}),
        v2v.SliceSource(kind="color", duration_frames=30,
                        params={"color": "#3C3CC8"}),
    ], [10, 10])
    assert v2v.ensure_supported(spec) == 70
    plan = v2v._frame_plan(spec)
    assert len(plan) == 70
    # First overlap: A local 20, B local 0. Second: merged-local 40, C local 0.
    assert plan[20] == ("xfade", 0, 1, 20, 0, 10)
    assert plan[29] == ("xfade", 0, 1, 29, 9, 10)
    assert plan[40] == ("xfade", 1, 2, 20, 0, 10)
    assert plan[49] == ("xfade", 1, 2, 29, 9, 10)


def test_v2_first_interior_last_exact_blend(tmp_path: Path) -> None:
    spec = v2v.VideoSliceSpec(
        width=W, height=H, fps_num=30, fps_den=1,
        sources=[v2v.SliceSource(kind="color", duration_frames=30,
                                 params={"color": "#C83C3C"}),
                 v2v.SliceSource(kind="color", duration_frames=30,
                                 params={"color": "#3CC83C"})],
        transitions=["transition.crossfade"], transition_durations=[10])
    for k, expected in (
        (0, A_RGB),
        (4, (144, 116, 60)),
        (9, (74, 186, 60)),
    ):
        frame = v2v._compose_output_frame(
            spec, 20 + k, ("xfade", 0, 1, 20 + k, k, 10))
        pixel = frame.convert("RGB").getpixel((0, 0))
        assert np.abs(np.asarray(pixel) - np.asarray(expected)).max() <= 2, (
            k, pixel, expected)


def test_short_middle_source_is_refused(tmp_path: Path) -> None:
    spec = _slice([
        v2v.SliceSource(kind="color", duration_frames=30,
                        params={"color": "#C83C3C"}),
        v2v.SliceSource(kind="color", duration_frames=15,
                        params={"color": "#3CC83C"}),
        v2v.SliceSource(kind="color", duration_frames=30,
                        params={"color": "#3C3CC8"}),
    ], [10, 10])
    with pytest.raises(DomainError) as excinfo:
        v2v.ensure_supported(spec)
    assert excinfo.value.payload["code"] == "SCHEMA"
    assert "head+tail" in excinfo.value.payload["message"]


# ---------------------------------------------------------------------------
# Real V1 vs V2 frame-by-frame agreement
# ---------------------------------------------------------------------------


@needs_ffmpeg
def test_v1_v2_overlap_frames_agree_pointwise(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    a = _png(tmp_path / "a.png", A_RGB)
    b = _png(tmp_path / "b.png", B_RGB)
    v1_out = tmp_path / "v1.mp4"
    v1.render_project(s, _project(2), {"img_a": a, "img_b": b}, v1_out,
                      crf=30, preset="ultrafast", asset_meta={})
    v2_out = tmp_path / "v2.mp4"
    v2v.render_slice(_slice([
        v2v.SliceSource(kind="image", duration_frames=30,
                        params={"path": str(a)}),
        v2v.SliceSource(kind="image", duration_frames=30,
                        params={"path": str(b)}),
    ], [10]), v2_out, settings=s)

    f1, f2 = _frames(v1_out), _frames(v2_out)
    assert len(f2) == 50
    assert 50 <= len(f1) <= 51
    # outside the overlap: pure A, then pure B
    assert _near(f1[19], A_RGB) and _near(f2[19], A_RGB)
    assert _near(f1[30], B_RGB) and _near(f2[30], B_RGB)
    # every overlap frame matches within encode noise; first = all A,
    # last = 90% toward B, both honest (no cut, no endpoints-only check).
    for k in range(10):
        diff = np.abs(f1[20 + k].astype(int) - f2[20 + k].astype(int)).mean()
        assert diff < 12.0, (k, diff)
    assert _near(f1[20], A_RGB) and _near(f2[20], A_RGB)
    assert not _near(f1[29], A_RGB, 30) and not _near(f2[29], A_RGB, 30)
    assert _near(f1[29], (74, 186, 60), 20)
    assert _near(f2[29], (74, 186, 60), 20)


@needs_ffmpeg
def test_v1_chained_transitions_both_blend(tmp_path: Path) -> None:
    """A B>C transition after A>B must fold, not silently become a cut."""
    s = _settings(tmp_path)
    a = _png(tmp_path / "a.png", A_RGB)
    b = _png(tmp_path / "b.png", B_RGB)
    c = _png(tmp_path / "c.png", C_RGB)
    out = tmp_path / "chain.mp4"
    v1.render_project(s, _project(3),
                      {"img_a": a, "img_b": b, "img_c": c}, out,
                      crf=30, preset="ultrafast", asset_meta={})
    frames = _frames(out)
    assert 70 <= len(frames) <= 71
    # first fold: frames 20..29 blend A->B
    assert _near(frames[20], A_RGB)
    mid1 = frames[24].reshape(-1, 3).mean(axis=0)
    assert mid1[0] < 190 and mid1[1] > 70  # neither pure A nor pure B
    assert _near(frames[30], B_RGB)
    # second fold: frames 40..49 blend B->C (the old code cut here)
    assert _near(frames[40], B_RGB)
    mid2 = frames[44].reshape(-1, 3).mean(axis=0)
    assert mid2[1] < 190 and mid2[2] > 70
    assert _near(frames[50], C_RGB)


def test_audio_clock_shifts_with_folded_transition(tmp_path: Path) -> None:
    spec = _slice([
        v2v.SliceSource(kind="color", duration_frames=30,
                        params={"color": "#C83C3C"}),
        v2v.SliceSource(kind="color", duration_frames=30,
                        params={"color": "#3CC83C"}),
    ], [10])
    # Content authored at the second clip start (frame 30) plays at 20.
    assert v2v.audio_start_shift(spec, 30) == 10
    assert v2v.audio_start_shift(spec, 29) == 0
    assert v2v.audio_start_shift(spec, 0) == 0


@needs_ffmpeg
def test_audio_bed_starts_when_the_picture_does(tmp_path: Path) -> None:
    """A bed authored at B's start must follow B after the overlap shrink."""
    s = _settings(tmp_path)
    tone = tmp_path / "bed.wav"
    subprocess_run = __import__("subprocess").run
    subprocess_run(
        [s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi", "-i",
         "sine=frequency=440:duration=0.8", "-ar", "48000", "-ac", "2",
         str(tone)], check=True, capture_output=True, shell=False, timeout=60)
    spec = v2v.VideoSliceSpec(
        width=W, height=H, fps_num=30, fps_den=1,
        sources=[
            v2v.SliceSource(kind="color", duration_frames=30,
                            params={"color": "#C83C3C"}),
            v2v.SliceSource(kind="color", duration_frames=30,
                            params={"color": "#3CC83C"}),
        ],
        transitions=["transition.crossfade"], transition_durations=[10],
        audio=[v2v.SliceAudio(asset=tone, start_frame=30,
                              duration_frames=30)])
    out = tmp_path / "av.mp4"
    v2v.render_slice(spec, out, settings=s)
    raw = tmp_path / "a.f32"
    subprocess_run(
        [s.ffmpeg_bin, "-y", "-v", "error", "-i", str(out), "-vn",
         "-ac", "1", "-ar", "48000", "-f", "f32le", str(raw)],
        check=True, capture_output=True, shell=False, timeout=120)
    import numpy as np

    pcm = np.fromfile(raw, dtype="<f4")
    assert pcm.size > 24000
    onset = int(np.argmax(np.abs(pcm) > 0.02)) / 48000.0
    assert abs(onset - 20 / 30) < 0.06, onset
    info = v2v.probe_streams(s, out)
    assert info["has_audio"]
    assert abs(info["audio_duration"] - info["video_duration"]) < 0.1


def test_middle_equal_to_head_plus_tail_is_supported() -> None:
    """Two disjoint overlaps may exactly consume a middle source (V1 does)."""
    spec = _slice([
        v2v.SliceSource(kind="color", duration_frames=20,
                        params={"color": "#C83C3C"}),
        v2v.SliceSource(kind="color", duration_frames=20,
                        params={"color": "#3CC83C"}),
        v2v.SliceSource(kind="color", duration_frames=20,
                        params={"color": "#3C3CC8"}),
    ], [10, 10])
    assert v2v.ensure_supported(spec) == 40
    assert len(v2v._frame_plan(spec)) == 40

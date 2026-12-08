"""W8-01: streaming v2 video render — bounded frame memory, backpressure.

The pre-Wave-8 slice composed every output frame into a list before encoding
and refused timelines whose frame list would exceed 2 GiB. These tests pin
the streaming contract: frames are composed and piped one at a time, memory
does not grow with timeline length, cancellation/encoder failure never
publishes a partial file, and a 1080p timeline longer than 30 s renders.
"""

from __future__ import annotations

import os
import subprocess
import sys
import weakref
from pathlib import Path

import pytest

from vidcraft.render import executor_v2_video as v2v
from vidcraft.settings import Settings
from vidcraft.storage.jobs import Cancelled

W, H = 160, 90
REPO = Path(__file__).resolve().parents[1]


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws")


def _slice(frames: int, *, width: int = W, height: int = H,
           **kw) -> v2v.VideoSliceSpec:
    kw.setdefault("fps_num", 30)
    kw.setdefault("fps_den", 1)
    if "sources" not in kw:
        kw["sources"] = [v2v.SliceSource(
            kind="color", duration_frames=frames,
            params={"color": "#204060"})]
    return v2v.VideoSliceSpec(width=width, height=height, **kw)


def _frame_count(path: Path, s: Settings) -> int:
    proc = subprocess.run(
        [s.ffprobe_bin, "-v", "error", "-select_streams", "v:0",
         "-count_frames", "-show_entries", "stream=nb_read_frames",
         "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True, text=True, timeout=120, shell=False)
    assert proc.returncode == 0, proc.stderr[-400:]
    return int(proc.stdout.strip())


def test_compose_frames_are_not_retained(tmp_path: Path,
                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """Live composed frames stay O(1) while the timeline is long (streaming)."""
    original = v2v._compose_output_frame
    refs: list[weakref.ReferenceType] = []
    max_live = 0

    def spy(spec, out_frame, entry):
        nonlocal max_live
        image = original(spec, out_frame, entry)
        refs.append(weakref.ref(image))
        alive = sum(1 for ref in refs if ref() is not None)
        max_live = max(max_live, alive)
        return image

    monkeypatch.setattr(v2v, "_compose_output_frame", spy)
    out = tmp_path / "stream.mp4"
    result = v2v.render_slice(_slice(120), out, settings=_settings(tmp_path))
    assert result.frame_count == 120
    assert out.is_file()
    # At most the frame being composed is alive: nothing like 120 frames.
    assert max_live <= 2, f"{max_live} composed frames alive at once"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux ru_maxrss benchmark")
def test_peak_rss_constant_in_timeline_length(tmp_path: Path) -> None:
    """Peak RSS for 5 s vs 30 s at 640x360 must not scale with the frame list.

    The old in-RAM list retained ~0.88 MiB per 640x360 RGBA frame, i.e.
    ~230 MiB extra at 30 s (and would have hit its 2 GiB cap around 4 min).
    Streaming keeps the difference small; 160 MiB is a generous bound.
    """
    script = r"""
import resource, sys
from pathlib import Path
from vidcraft.render import executor_v2_video as v2v
from vidcraft.settings import Settings

frames = int(sys.argv[1])
out = Path(sys.argv[2])
s = Settings(data_dir=out.parent / "ws")
spec = v2v.VideoSliceSpec(
    width=640, height=360, fps_num=30, fps_den=1,
    sources=[v2v.SliceSource(kind="color", duration_frames=frames,
                             params={"color": "#204060"})])
v2v.render_slice(spec, out, settings=s)
print(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
"""
    peaks: dict[int, int] = {}
    for frames in (150, 900):
        out = tmp_path / f"rss_{frames}.mp4"
        proc = subprocess.run(
            [sys.executable, "-c", script, str(frames), str(out)],
            capture_output=True, text=True, timeout=600, shell=False,
            cwd=str(REPO),
            env={**os.environ, "VIDCRAFT_WORKSPACE": str(tmp_path / "ws")})
        assert proc.returncode == 0, proc.stderr[-1200:]
        peaks[frames] = int(proc.stdout.strip().splitlines()[-1])
    # ru_maxrss is KiB on Linux; allow 160 MiB of growth for GPU/driver noise.
    growth_mib = (peaks[900] - peaks[150]) / 1024.0
    assert growth_mib < 160, (
        f"peak RSS grew {growth_mib:.1f} MiB from 5 s to 30 s "
        f"({peaks[150]} KiB -> {peaks[900]} KiB)")


def test_cancel_mid_stream_leaves_no_output(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cancel after 20 composed frames: no output, no encoder partial."""
    state = {"frames": 0}
    original = v2v._compose_output_frame

    def spy(spec, out_frame, entry):
        state["frames"] += 1
        return original(spec, out_frame, entry)

    monkeypatch.setattr(v2v, "_compose_output_frame", spy)
    out = tmp_path / "cancelled.mp4"
    work = tmp_path / "work"
    with pytest.raises(Cancelled):
        v2v.render_slice(_slice(240), out, settings=_settings(tmp_path),
                         cancel=lambda: state["frames"] >= 20,
                         work_dir=work)
    assert state["frames"] == 20
    assert not out.exists()
    # ffmpeg has definitely created its output by frame 20 on this fixture.
    assert not list(work.glob("silent-*.mp4"))
    assert not list(work.glob("final-*.mp4"))


def test_default_work_dir_is_private_and_removed(tmp_path: Path) -> None:
    out = tmp_path / "private.mp4"
    v2v.render_slice(_slice(12), out, settings=_settings(tmp_path))
    assert out.is_file()
    assert not list(tmp_path.glob("_v2video_*"))


def test_encoder_failure_propagates_and_publishes_nothing(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A dying encoder surfaces a RuntimeError and leaves no output file."""
    original = v2v._encoder_cmd

    def invalid_encoder(s, spec, dest):
        cmd = original(s, spec, dest)
        cmd[cmd.index("-c:v") + 1] = "vidcraft_fixture_unknown_codec"
        return cmd

    monkeypatch.setattr(v2v, "_encoder_cmd", invalid_encoder)
    s = _settings(tmp_path)
    out = tmp_path / "broken.mp4"
    with pytest.raises(RuntimeError, match="ffmpeg"):
        v2v.render_slice(_slice(60, width=640, height=360), out, settings=s)
    assert not out.exists()


def test_frame_plan_covers_expected_count_streaming(tmp_path: Path) -> None:
    """Streaming preserves cut + crossfade frame counts exactly."""
    a = v2v.SliceSource(kind="color", duration_frames=45,
                        params={"color": "#FF0000"})
    b = v2v.SliceSource(kind="color", duration_frames=45,
                        params={"color": "#0000FF"})
    spec = _slice(0, sources=[a, b], transitions=["crossfade"],
                  transition_durations=[15])
    out = tmp_path / "xfade.mp4"
    result = v2v.render_slice(spec, out, settings=_settings(tmp_path))
    # 45 + 45 - 15 overlap = 75 frames (the v1 xfade model).
    assert result.frame_count == 75
    assert _frame_count(out, _settings(tmp_path)) == 75


@pytest.mark.skipif(os.environ.get("VIDCRAFT_SLOW_TESTS") != "1",
                    reason="30 s 1080p render; set VIDCRAFT_SLOW_TESTS=1")
def test_1080p_30s_streaming_render(tmp_path: Path) -> None:
    """Acceptance: real 1080p video longer than 30 s renders to a valid mp4."""
    s = _settings(tmp_path)
    out = tmp_path / "long1080p.mp4"
    result = v2v.render_slice(_slice(900, width=1920, height=1080), out,
                              settings=s)
    assert result.frame_count == 900
    assert abs(result.duration_sec - 30.0) < 1e-9
    assert _frame_count(out, s) == 900
    info = v2v.probe_streams(s, out)
    assert abs(float(info["video_duration"]) - 30.0) < 0.1

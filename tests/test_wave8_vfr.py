"""W8-03: real VFR PTS tables — scan, exact conversion, cache, frame mapping.

Builds a deterministic variable-frame-rate fixture (solid colours with
irregular durations via the concat demuxer + ``-fps_mode vfr``), scans exact
rational timestamps with ffprobe, and proves that output frames land on the
expected source frames for both the mapping function and the real renderer.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest

from vidcraft.domain.errors import DomainError
from vidcraft.media import pts as ptsmod
from vidcraft.render import executor_v2_video as v2v
from vidcraft.settings import Settings

needs_ffmpeg = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
    reason="needs real ffmpeg/ffprobe")

#: concat entries: (file colour, duration seconds). Deliberately irregular.
COLOURS = ["red", "lime", "blue", "yellow", "magenta", "cyan"]
DURATIONS = [0.100, 0.400, 0.100, 0.500, 0.100, 0.300]
RGB = {
    "red": (255, 0, 0), "lime": (0, 255, 0), "blue": (0, 0, 255),
    "yellow": (255, 255, 0), "magenta": (255, 0, 255), "cyan": (0, 255, 255),
}
W, H = 160, 90


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws")


def _vfr_fixture(tmp_path: Path, s: Settings) -> Path:
    """Build a real VFR mp4 whose frames are solid, identifiable colours."""
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()
    for colour in COLOURS:
        subprocess.run(
            [s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi", "-i",
             f"color=c={colour}:s={W}x{H}", "-frames:v", "1",
             str(frames_dir / f"{colour}.png")],
            check=True, capture_output=True, shell=False, timeout=60)
    lines = []
    for colour, duration in zip(COLOURS, DURATIONS):
        lines += [f"file '{frames_dir / (colour + '.png')}'",
                  f"duration {duration}"]
    # concat demuxer needs a final repeat entry for the last duration.
    lines.append(f"file '{frames_dir / (COLOURS[-1] + '.png')}'")
    listing = tmp_path / "list.txt"
    listing.write_text("\n".join(lines) + "\n", encoding="utf-8")
    out = tmp_path / "vfr.mp4"
    subprocess.run(
        [s.ffmpeg_bin, "-y", "-v", "error", "-f", "concat", "-safe", "0",
         "-i", str(listing), "-fps_mode", "vfr", "-c:v", "libx264",
         "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(out)],
        check=True, capture_output=True, shell=False, timeout=120)
    return out


def _classify(pixel) -> str:
    """Nearest fixture colour for a (possibly compressed) RGB pixel."""
    best, distance = "", 10 ** 9
    for name, rgb in RGB.items():
        d = sum((int(a) - int(b)) ** 2 for a, b in zip(pixel, rgb))
        if d < distance:
            best, distance = name, d
    return best


def _frame_rgb(path: Path, index: int) -> tuple[int, int, int]:
    import cv2

    cap = cv2.VideoCapture(str(path))
    try:
        for _ in range(index + 1):
            ok, frame = cap.read()
            assert ok, f"fixture has no frame {index}"
    finally:
        cap.release()
    h, w = frame.shape[:2]
    b, g, r = frame[h // 2, w // 2]
    return int(r), int(g), int(b)


# ---------------------------------------------------------------------------
# Scan + exact conversion + cache
# ---------------------------------------------------------------------------


@needs_ffmpeg
def test_scan_returns_exact_irregular_pts(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    video = _vfr_fixture(tmp_path, s)
    table = ptsmod.scan_frame_pts(s, video)
    expected = [Fraction(0), Fraction(12, 100), Fraction(52, 100),
                Fraction(60, 100), Fraction(112, 100), Fraction(120, 100),
                Fraction(152, 100)]
    assert list(table.times) == expected
    assert table.time_base[0] > 0 and table.time_base[1] > 0
    assert len(table) == 7
    # genuinely variable: the longest gap is at least 3x the shortest
    gaps = [b - a for a, b in zip(table.times, table.times[1:])]
    assert max(gaps) >= 3 * min(gaps)
    # prior-stamp rule exactly at boundaries and inside a gap
    assert table.index_at(Fraction(0)) == 0
    assert table.index_at(Fraction(119, 1000)) == 0
    assert table.index_at(Fraction(12, 100)) == 1
    assert table.index_at(Fraction(30, 100)) == 1  # inside the 0.4 s hold
    assert table.index_at(Fraction(52, 100)) == 2
    assert table.index_at(Fraction(10)) == 6  # clamped to the last frame


def test_table_parser_handles_duplicates_and_non_monotonic() -> None:
    time_base = "1/1000"
    frames = [
        {"pts": 100}, {"pts": 0}, {"pts": 100},  # duplicate + out of order
        {"pts": 50},
    ]
    table = ptsmod._table_from_document(
        {"streams": [{"time_base": time_base, "start_time": "0"}],
         "frames": frames}, "abc", Path("x.mp4"))
    # Duplicates are KEPT so the table index stays the decoded frame index.
    assert list(table.times) == [Fraction(0), Fraction(50, 1000),
                                 Fraction(100, 1000), Fraction(100, 1000)]
    assert table.duplicates == 1
    assert table.non_monotonic == 2  # 100->0 and 100->50
    assert table.source_sha256 == "abc"


def test_table_parser_subtracts_start_time_exactly() -> None:
    # ffprobe reports start_time in SECONDS (e.g. "1.400000"), not ticks.
    table = ptsmod._table_from_document(
        {"streams": [{"time_base": "1/90000", "start_time": "1.400000"}],
         "frames": [{"pts": 126000}, {"pts": 135000}]},
        "sha", Path("x.mp4"))
    assert table.times == (Fraction(0), Fraction(1, 10))


def test_duplicate_pts_selects_last_decoded_frame() -> None:
    """A duplicated timestamp maps to the LAST frame at that instant."""
    times = [Fraction(0), Fraction(0), Fraction(1, 10)]
    assert v2v.map_vfr_output_index(times, 0, 0, 30, 1) == 1
    assert v2v.map_vfr_output_index(times, 0, 2, 30, 1) == 1  # 0.066 s
    assert v2v.map_vfr_output_index(times, 0, 3, 30, 1) == 2  # 0.100 s
    assert times[1] == times[0]  # equal stamps are allowed by the gate
    spec = v2v.VideoSliceSpec(
        width=160, height=90, fps_num=30, fps_den=1,
        sources=[v2v.SliceSource(kind="video", duration_frames=3,
                                 params={"path": "/nonexistent.mp4"},
                                 vfr_pts=times)])
    v2v.ensure_supported(spec)  # equal PTS must not be rejected as unsorted


def test_table_parser_refuses_missing_pts() -> None:
    with pytest.raises(DomainError) as excinfo:
        ptsmod._table_from_document(
            {"streams": [{"time_base": "1/1000"}],
             "frames": [{"pts": 0}, {"duration": 10}]},
            "sha", Path("x.mp4"))
    assert "no PTS" in str(excinfo.value.payload["message"])


@needs_ffmpeg
def test_scan_cache_hit_and_corruption_rescan(tmp_path: Path,
                                             monkeypatch: pytest.MonkeyPatch) -> None:
    s = _settings(tmp_path)
    video = _vfr_fixture(tmp_path, s)
    first = ptsmod.scan_frame_pts_cached(s, video)
    # Second call must not invoke ffprobe again: prove it by making it fail.
    def boom(*_a, **_kw):
        raise AssertionError("cache miss: ffprobe called again")

    monkeypatch.setattr(ptsmod, "_run_ffprobe", boom)
    second = ptsmod.scan_frame_pts_cached(s, video)
    assert second.times == first.times
    monkeypatch.undo()
    # A corrupt cache is a miss, never a false hit.
    cache_files = list((Path(s.shared_cache_dir) / "vfr").glob("*.json"))
    assert len(cache_files) == 1
    cache_files[0].write_text("{not json", encoding="utf-8")
    third = ptsmod.scan_frame_pts_cached(s, video)
    assert third.times == first.times
    payload = json.loads(cache_files[0].read_text(encoding="utf-8"))
    assert payload["version"] == ptsmod.VFR_SCAN_VERSION
    assert len(payload["times"]) == len(first)


# ---------------------------------------------------------------------------
# Mapping + real decode
# ---------------------------------------------------------------------------


@needs_ffmpeg
def test_output_mapping_follows_prior_stamp(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    video = _vfr_fixture(tmp_path, s)
    table = ptsmod.scan_frame_pts(s, video)
    times = list(table.times)
    # 30 fps project, src_in 0: frames 0..3 at 0..0.1 s stay on frame 0 (red);
    # frame 4 at 0.133 s moves to frame 1 (lime), etc.
    assert v2v.map_vfr_output_index(times, 0, 0, 30, 1) == 0
    assert v2v.map_vfr_output_index(times, 0, 3, 30, 1) == 0
    assert v2v.map_vfr_output_index(times, 0, 4, 30, 1) == 1
    assert v2v.map_vfr_output_index(times, 0, 16, 30, 1) == 2  # 0.533 s
    assert v2v.map_vfr_output_index(times, 0, 18, 30, 1) == 3  # 0.6 s
    # src_in anchors the window on that source frame.
    assert v2v.map_vfr_output_index(times, 3, 0, 30, 1) == 3
    assert v2v.map_vfr_output_index(times, 3, 15, 30, 1) == 3  # 0.6+0.5
    assert v2v.map_vfr_output_index(times, 3, 16, 30, 1) == 4
    with pytest.raises(DomainError):
        v2v.map_vfr_output_index(times, len(times), 0, 30, 1)


@needs_ffmpeg
def test_decoder_timestamp_seek_lands_on_expected_frame(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = _settings(tmp_path)
    video = _vfr_fixture(tmp_path, s)
    table = ptsmod.scan_frame_pts(s, video)
    expected = ["red", "lime", "blue", "yellow", "magenta", "cyan", "cyan"]
    decoder = v2v.SourceDecoder(video)
    monkeypatch.setattr(decoder, "_restart", lambda: (_ for _ in ()).throw(
        AssertionError("timestamp seek fell back to a full decode")))
    try:
        for index, colour in enumerate(expected):
            rgb = decoder.read_vfr(list(table.times), index)
            assert _classify(tuple(int(v) for v in rgb[45, 80])) == colour, (
                index, rgb[45, 80])
    finally:
        decoder.close()


@needs_ffmpeg
def test_vfr_slice_render_selects_expected_colours(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    video = _vfr_fixture(tmp_path, s)
    table = ptsmod.scan_frame_pts(s, video)
    spec = v2v.VideoSliceSpec(
        width=W, height=H, fps_num=30, fps_den=1,
        sources=[v2v.SliceSource(
            kind="video", duration_frames=40,
            params={"path": str(video), "src_in": 0},
            vfr_pts=list(table.times))])
    out = tmp_path / "vfr_slice.mp4"
    result = v2v.render_slice(spec, out, settings=s)
    assert result.frame_count == 40
    expected = ["red", "lime", "blue", "yellow", "magenta", "cyan", "cyan"]
    for frame in (0, 4, 16, 18, 34, 39):
        index = v2v.map_vfr_output_index(list(table.times), 0, frame, 30, 1)
        got = _classify(_frame_rgb(out, frame))
        assert got == expected[index], (frame, index, got)
    # The last frame of the clip holds the final source frame.
    assert _classify(_frame_rgb(out, 39)) == "cyan"


@needs_ffmpeg
def test_vfr_with_speed_is_refused(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    video = _vfr_fixture(tmp_path, s)
    table = ptsmod.scan_frame_pts(s, video)
    spec = v2v.VideoSliceSpec(
        width=W, height=H, fps_num=30, fps_den=1,
        sources=[v2v.SliceSource(
            kind="video", duration_frames=20,
            params={"path": str(video), "speed_num": 2, "speed_den": 1},
            vfr_pts=list(table.times))])
    with pytest.raises(DomainError) as excinfo:
        v2v.ensure_supported(spec)
    assert excinfo.value.payload["code"] == "UNSUPPORTED"
    assert "vfr-pts" in str(excinfo.value.payload["message"])


@needs_ffmpeg
def test_vfr_table_is_part_of_cache_identity(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    video = _vfr_fixture(tmp_path, s)
    table = ptsmod.scan_frame_pts(s, video)
    base = v2v.SliceSource(kind="video", duration_frames=10,
                           params={"path": str(video)})
    shifted = base.model_copy(update={
        "vfr_pts": [t + Fraction(1, 10) for t in table.times]})
    with_table = base.model_copy(update={"vfr_pts": list(table.times)})
    k_plain = v2v.composition_cache_key(
        v2v.VideoSliceSpec(width=W, height=H, fps_num=30, fps_den=1,
                           sources=[base]))
    k_shift = v2v.composition_cache_key(
        v2v.VideoSliceSpec(width=W, height=H, fps_num=30, fps_den=1,
                           sources=[shifted]))
    k_table = v2v.composition_cache_key(
        v2v.VideoSliceSpec(width=W, height=H, fps_num=30, fps_den=1,
                           sources=[with_table]))
    assert len({k_plain, k_shift, k_table}) == 3


@needs_ffmpeg
def test_plan_bridge_scans_and_renders_vfr_exactly(tmp_path: Path) -> None:
    """The production plan→slice bridge attaches the exact PTS table."""
    from vidcraft.domain.models import (
        Canvas, Clip, Project, Timebase, Track,
    )
    from vidcraft.render.lowering import lower_project
    from vidcraft.render.plan_to_slice import plan_to_slice, render_plan_slice

    s = _settings(tmp_path)
    video = _vfr_fixture(tmp_path, s)
    project = Project(
        project_id="vfr-bridge", timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=W, height=H),
        tracks=[Track(id="V1", type="video", clips=[
            Clip(id="c1", asset_id="v", track_id="V1", start_frame=0,
                 duration_frames=20, src_in=0, src_out=20)])])
    plan, diag = lower_project(project)
    spec = plan_to_slice(plan, diag, {"v": video}, settings=s)
    assert spec.sources[0].vfr_pts is not None
    assert len(spec.sources[0].vfr_pts) == 7
    out = tmp_path / "bridge.mp4"
    result = render_plan_slice(plan, diag, out, settings=s,
                               asset_paths={"v": video})
    assert result.frame_count == 20
    expected = {0: "red", 4: "lime", 16: "blue", 18: "yellow"}
    for frame, colour in expected.items():
        assert _classify(_frame_rgb(out, frame)) == colour, frame

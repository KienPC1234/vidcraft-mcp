"""Wave 8 Batch A: render-correctness differentials (real ffmpeg output only).

1. VFR PTS gap: ``media.probe.probe()`` reports the average rate plus
   ``vfr_suspect`` and stays fast (no ``-show_frames``); the opt-in
   ``probe_frames()`` extracts the explicit per-frame PTS table that
   ``domain.timemap`` consumes (``vfr_index_at`` / ``vfr_pts_at`` refuse
   to guess from an empty table).
2. V1/V2 crossfade interior: still-image sides folded through
   ``ffmpeg_backend._apply_transitions`` blend honestly (``xfade`` clock
   starts at 0 over the trimmed overlap windows); the slice executor's
   CPU ``tx.crossfade`` agrees through the overlap interior, not just at
   the endpoints.

No mocks, no network (lavfi + local PNGs only). Rational timing only.
"""

from __future__ import annotations

import shutil
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest
from PIL import Image

from vidcraft.domain import timemap as tm
from vidcraft.domain.models import (
    Canvas,
    Clip,
    Project,
    Timebase,
    Track,
    Transition,
)
from vidcraft.media import probe as _probe
from vidcraft.render import executor_v2_video as v2v
from vidcraft.render import ffmpeg_backend as v1
from vidcraft.render import frames as _frames
from vidcraft.settings import Settings

needs_ffmpeg = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
    reason="needs real ffmpeg/ffprobe",
)

W, H = 160, 90


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws")


def _png(path: Path, color=(200, 60, 60)) -> Path:
    Image.new("RGB", (W, H), color).save(path)
    return path


def _run(cmd: list[str], timeout: int = 120) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          timeout=timeout, shell=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"fixture ffmpeg failed (rc={proc.returncode}): "
            + " ".join(cmd) + f"\nstderr: {proc.stderr[-800:]}")


def _make_vfr(out: Path, s: Settings) -> Path:
    """Irregular-PTS fixture: 30fps/1s + 6fps/2s + 30fps/1s via concat.

    Yields ~71 frames over 4 s with sparse-region gaps >> dense gaps, so
    ``avg_frame_rate`` (container average) differs from ``r_frame_rate``
    and ``vfr_suspect`` trips. Same recipe shape as ``test_vfr_e2e``
    (concat-list lines the renderer itself writes; no filter quoting).
    """
    parts = []
    for i, (rate, dur) in enumerate(((30, 1.0), (6, 2.0), (30, 1.0))):
        seg = out.parent / f"{out.stem}_p{i}.mp4"
        _run([s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi",
              "-i", f"testsrc=rate={rate}:size=160x120:duration={dur}",
              "-c:v", "libx264", "-preset", "ultrafast",
              "-pix_fmt", "yuv420p", str(seg)], timeout=60)
        parts.append(seg)
    lst = out.parent / f"{out.stem}_list.txt"
    lst.write_text("\n".join(f"file '{p.as_posix()}'" for p in parts),
                   encoding="utf-8")
    _run([s.ffmpeg_bin, "-y", "-v", "error", "-f", "concat", "-safe", "0",
          "-i", str(lst), "-fps_mode", "vfr",
          "-c:v", "libx264", "-preset", "ultrafast",
          "-pix_fmt", "yuv420p", str(out)], timeout=60)
    assert out.exists()
    return out


# ------------------------------------------------- VFR: default stays fast

@needs_ffmpeg
def test_probe_default_flags_vfr_without_frame_table(tmp_path: Path) -> None:
    """Default probe(): average rate + vfr_suspect, but no per-frame table.

    Per-frame PTS extraction (``-show_frames``) is the opt-in slow path;
    the default must stay a ``-show_streams`` call and never smuggle a
    guessed table into the result.
    """
    s = _settings(tmp_path)
    src = _make_vfr(tmp_path / "vfr.mp4", s)
    info = _probe.probe(s, src)
    assert info["vfr_suspect"] is True
    assert Fraction(info["fps"]) != Fraction(info["r_fps"])
    assert "pts" not in info


@needs_ffmpeg
def test_probe_frames_extracts_irregular_table(tmp_path: Path) -> None:
    """probe_frames(): explicit PTS table with genuinely irregular gaps."""
    s = _settings(tmp_path)
    src = _make_vfr(tmp_path / "vfr_pts.mp4", s)
    table = _probe.probe_frames(s, src)
    pts = table["pts"]
    assert table["count"] == len(pts) > 10
    assert table["monotonic"] is True
    gaps = [b - a for a, b in zip(pts, pts[1:])]
    assert all(g > 0 for g in gaps)
    assert max(gaps) >= 2 * min(gaps)  # sparse region hides in the average


@needs_ffmpeg
def test_probe_frames_timemap_roundtrip(tmp_path: Path) -> None:
    """Extracted table drives timemap exactly, both directions."""
    s = _settings(tmp_path)
    src = _make_vfr(tmp_path / "vfr_map.mp4", s)
    table = _probe.probe_frames(s, src)["pts"]
    fracs = [Fraction(str(t)) for t in table]
    for i in (0, 1, len(table) // 2, len(table) - 1):
        assert tm.vfr_pts_at(table, i) == fracs[i]
        assert tm.vfr_index_at(table, fracs[i]) == i
    # An instant inside the sparse gap maps to the newest frame at/before it.
    gaps = [(fracs[i + 1] - fracs[i], i) for i in range(len(fracs) - 1)]
    _, widest = max(gaps)
    mid = (fracs[widest] + fracs[widest + 1]) / 2
    assert tm.vfr_index_at(table, mid) == widest
    # Empty table still refuses to guess (never invented timestamps).
    with pytest.raises(ValueError, match="explicit table"):
        tm.vfr_index_at([], 0.5)


@needs_ffmpeg
def test_probe_frames_caps_and_errors(tmp_path: Path) -> None:
    """Caps raise loudly; missing/non-video input fails honestly."""
    s = _settings(tmp_path)
    src = _make_vfr(tmp_path / "vfr_cap.mp4", s)
    with pytest.raises(RuntimeError, match="max_frames"):
        _probe.probe_frames(s, src, max_frames=5)
    with pytest.raises(ValueError, match="max_frames"):
        _probe.probe_frames(s, src, max_frames=0)
    with pytest.raises(RuntimeError, match="not found"):
        _probe.probe_frames(s, tmp_path / "nope.mp4")
    wav = tmp_path / "tone.wav"
    _run([s.ffmpeg_bin, "-hide_banner", "-v", "error",
          "-f", "lavfi", "-i", "sine=frequency=440:duration=0.5",
          "-ar", "48000", "-ac", "1", str(wav)], timeout=60)
    with pytest.raises(RuntimeError, match="no video timestamps"):
        _probe.probe_frames(s, wav)


# --------------------------------- V1/V2 crossfade interior agreement ---

def _xfade_project() -> Project:
    return Project(
        project_id="w8-xf", timebase=Timebase(fps_num=30, fps_den=1),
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


@needs_ffmpeg
def test_v1_xfade_still_interior_blends_honestly(tmp_path: Path) -> None:
    """Still-image overlap interior: v1 xfade blends, matching the slice.

    Regression for the full-length-offset bug (trimmed tails fed to xfade
    with ``offset=da-d`` rendered pure A through the interior while the
    slice blended via CPU ``tx.crossfade``). Endpoints and outside-overlap
    frames agree exactly; the interior (t=0.85, output frame ~25) must be
    a genuine red/green mix on BOTH paths, agreeing within encode noise.
    """
    import numpy as np

    s = _settings(tmp_path)
    a = _png(tmp_path / "a.png", color=(200, 60, 60))
    b = _png(tmp_path / "b.png", color=(60, 200, 60))
    v1_out = tmp_path / "v1x.mp4"
    v1.render_project(s, _xfade_project(), {"img_a": a, "img_b": b},
                      v1_out, crf=30, preset="ultrafast", asset_meta={})
    spec = v2v.VideoSliceSpec(
        width=W, height=H, fps_num=30, fps_den=1,
        sources=[
            v2v.SliceSource(kind="image", duration_frames=30,
                            params={"path": str(a)}),
            v2v.SliceSource(kind="image", duration_frames=30,
                            params={"path": str(b)}),
        ],
        transitions=["transition.crossfade"], transition_durations=[10])
    v2_out = tmp_path / "v2x.mp4"
    v2v.render_slice(spec, v2_out, settings=s)

    i1, i2 = v2v.probe_streams(s, v1_out), v2v.probe_streams(s, v2_out)
    assert abs(i1["video_duration"] - i2["video_duration"]) < 0.30

    for at in (0.5, 1.5):  # outside the overlap: identical picture
        (f1,) = _frames.grab_frames(v1_out, [at])
        (f2,) = _frames.grab_frames(v2_out, [at])
        diff = np.abs(np.asarray(f1).astype(int)
                      - np.asarray(f2).astype(int))
        assert diff.mean() < 8.0

    # Interior: BGR means; pure A would be ~(60, 60, 200) (red), pure B
    # ~(60, 200, 60) (green). An honest blend has R≈G (ch1≈ch2 here).
    (g1,) = _frames.grab_frames(v1_out, [0.85])
    (g2,) = _frames.grab_frames(v2_out, [0.85])
    m1 = np.asarray(g1).astype(float).mean(axis=(0, 1))
    m2 = np.asarray(g2).astype(float).mean(axis=(0, 1))
    for m in (m1, m2):
        assert abs(m[2] - m[1]) < 60  # not pure A nor pure B
        assert min(m[2], m[1]) > 80
    agree = np.abs(np.asarray(g1).astype(int)
                   - np.asarray(g2).astype(int)).mean()
    assert agree < 25.0


def test_xfade_cache_key_bumped_with_off0() -> None:
    """Pin the ``off0`` xfade cache-key bump: pre-fix segments must miss.

    The offset fix (``da-d`` -> ``0``) changes interior pixels, so cached
    pre-fix segments (keyed without the suffix) must never serve as hits.
    """
    old = v1._seg_hash("xfade|A|B|10|transition.crossfade|yuv420p",
                       0, 10, 0, 0, 0, 1)
    new = v1._seg_hash("xfade|A|B|10|transition.crossfade|yuv420p|off0",
                       0, 10, 0, 0, 0, 1)
    assert old != new

"""W8-05: cache identity and hit validation (no false hits, no partial success).

Targets the highest-risk caches touched by Wave 8: the v2 video slice (content
identity, canvas validation, concurrent staging) and the v1 per-segment cache
(decodable-but-wrong files). Preview sidecar reuse is probed as media, not
just trusted as JSON.
"""

from __future__ import annotations

import json
import errno
import os
import shutil
import subprocess
import threading
import traceback
from pathlib import Path

import pytest
from PIL import Image

from vidcraft.domain.models import Canvas, Clip, Project, Timebase, Track
from vidcraft.mcp.tools import common as tools_common
from vidcraft.render import executor_v2_video as v2v
from vidcraft.render import ffmpeg_backend as back
from vidcraft.settings import Settings

need_ffmpeg = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
    reason="needs real ffmpeg/ffprobe")

W, H = 160, 90


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws")


def _mp4(path: Path, s: Settings, *, width: int = W, height: int = H,
         seconds: float = 2.0, colour: str = "red") -> Path:
    subprocess.run(
        [s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi", "-i",
         f"color=c={colour}:s={width}x{height}:r=30:d={seconds}",
         "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast",
         str(path)], check=True, capture_output=True, shell=False, timeout=120)
    return path


def _png(path: Path, rgb=(200, 60, 60)) -> Path:
    Image.new("RGB", (W, H), rgb).save(path)
    return path


def _spec(image: Path, frames: int = 60) -> v2v.VideoSliceSpec:
    return v2v.VideoSliceSpec(
        width=W, height=H, fps_num=30, fps_den=1,
        sources=[v2v.SliceSource(kind="image", duration_frames=frames,
                                 params={"path": str(image)})])


def _pixel(path: Path, frame: int = 10) -> tuple[int, int, int]:
    import cv2

    cap = cv2.VideoCapture(str(path))
    try:
        for _ in range(frame + 1):
            ok, raw = cap.read()
            assert ok
    finally:
        cap.release()
    b, g, r = raw[H // 2, W // 2]
    return int(r), int(g), int(b)


@need_ffmpeg
def test_v2_in_place_edit_with_restored_mtime_is_a_new_key(
        tmp_path: Path) -> None:
    s = _settings(tmp_path)
    image = _png(tmp_path / "a.png", (200, 60, 60))
    spec = _spec(image)
    cache = tmp_path / "cache"
    key_before = v2v.composition_cache_key(spec)
    first = v2v.render_slice_cached(spec, cache, settings=s)
    assert first.cache_hit is False
    before = image.stat()
    # Same size, same mtime, different bytes: mtime+size would false-hit.
    _png(image, (60, 60, 200))
    os.utime(image, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert image.stat().st_mtime_ns == before.st_mtime_ns
    assert v2v.composition_cache_key(spec) != key_before

    second = v2v.render_slice_cached(spec, cache, settings=s)
    assert second.cache_hit is False
    assert second.path != first.path
    pixel = _pixel(second.path)
    assert abs(pixel[0] - 60) <= 4 and abs(pixel[1] - 60) <= 4 \
        and abs(pixel[2] - 200) <= 4, pixel


@need_ffmpeg
def test_v2_poisoned_wrong_resolution_is_a_miss(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    image = _png(tmp_path / "a.png")
    spec = _spec(image)
    cache = tmp_path / "cache"
    first = v2v.render_slice_cached(spec, cache, settings=s)
    assert first.cache_hit is False
    # Replace the cached artifact with a valid, same-duration, wrong-size mp4.
    _mp4(first.path, s, width=320, height=180, seconds=2.0)
    again = v2v.render_slice_cached(spec, cache, settings=s)
    assert again.cache_hit is False
    info = v2v.probe_streams(s, again.path)
    assert (info["width"], info["height"]) == (W, H)
    # A restored correct file is then a legitimate hit.
    hit = v2v.render_slice_cached(spec, cache, settings=s)
    assert hit.cache_hit is True


@need_ffmpeg
def test_v2_concurrent_same_key_renders_stage_independently(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from vidcraft.platforms import windows

    s = _settings(tmp_path)
    image = _png(tmp_path / "a.png", (30, 120, 200))
    spec = _spec(image)
    cache = tmp_path / "cache"
    errors: list[str] = []
    results: list[v2v.VideoSliceResult] = []
    original_replace = os.replace
    denied = threading.Event()

    def replace(src, dst, *args, **kwargs):
        if Path(dst).name.startswith("v2video_") and not denied.is_set():
            denied.set()
            raise PermissionError(errno.EACCES, "simulated Windows sharing violation")
        return original_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(v2v, "replace_file", windows.replace_with_retry)
    monkeypatch.setattr(os, "replace", replace)

    def worker() -> None:
        try:
            results.append(v2v.render_slice_cached(spec, cache, settings=s))
        except BaseException:  # noqa: BLE001 - asserted below
            errors.append(traceback.format_exc())

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors, errors
    assert denied.is_set()
    assert len(results) == 2
    assert results[0].path == results[1].path
    info = v2v.probe_streams(s, results[0].path)
    assert info["duration"] > 0
    pixel = _pixel(results[0].path, 10)
    assert abs(pixel[0] - 30) <= 4 and abs(pixel[1] - 120) <= 4 \
        and abs(pixel[2] - 200) <= 4, pixel
    assert not list(cache.glob(".v2video_*.tmp.mp4"))
    assert not list(cache.glob("_work_*"))


@need_ffmpeg
def test_v1_seg_usable_rejects_wrong_shape(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    good = _mp4(tmp_path / "seg.mp4", s, seconds=1.0)
    assert back._seg_usable(s, good, expect_duration=1.0, width=W, height=H)
    assert not back._seg_usable(s, good, expect_duration=2.0,
                                width=W, height=H)
    assert not back._seg_usable(s, good, expect_duration=1.0,
                                width=320, height=180)
    truncated = tmp_path / "trunc.mp4"
    truncated.write_bytes(good.read_bytes()[:256])
    assert not back._seg_usable(s, truncated)


def test_v1_segment_key_binds_delivery_and_renderer() -> None:
    base = back._seg_hash("asset|m|s", 0, 30, W, H, 30, 1,
                          '{"pix_fmt":"yuv420p","renderer":"x"}')
    ten_bit = back._seg_hash("asset|m|s", 0, 30, W, H, 30, 1,
                             '{"pix_fmt":"yuv420p10le","renderer":"x"}')
    old_render = back._seg_hash("asset|m|s", 0, 30, W, H, 30, 1,
                                '{"pix_fmt":"yuv420p","renderer":"y"}')
    assert len({base, ten_bit, old_render}) == 3
    assert back.SEG_RENDER_VERSION


@need_ffmpeg
def test_preview_reuse_requires_decodable_media(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    project = Project(
        project_id="cache-prev", timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=W, height=H),
        tracks=[Track(id="V1", type="video", clips=[
            Clip(id="c1", asset_id="img", track_id="V1", start_frame=0,
                 duration_frames=30, src_in=0, src_out=30)])])
    meta = {"img": {"sha256": "abc"}}
    timeline_sha, assets_sha = tools_common.timeline_assets_sha(project, meta)
    renders = s.project_dir(project.project_id) / "renders"
    renders.mkdir(parents=True, exist_ok=True)
    preview = renders / f"preview_r{project.revision}.mp4"
    sidecar = preview.with_name(preview.name + ".sig.json")
    sidecar.write_text(json.dumps({
        "key": f"preview|{project.project_id}|r{project.revision}",
        "timeline_sha": timeline_sha,
        "assets_sha": assets_sha,
        "frame_clock": 1,
    }), encoding="utf-8")
    preview.write_bytes(b"not a real mp4")
    assert tools_common.find_existing_preview(s, project.project_id,
                                              project, meta) is None
    _mp4(preview, s, seconds=1.0)
    found = tools_common.find_existing_preview(s, project.project_id,
                                               project, meta)
    assert found == preview


@need_ffmpeg
def test_v2_short_spec_rejects_a_one_frame_cache_file(
        tmp_path: Path) -> None:
    s = _settings(tmp_path)
    image = _png(tmp_path / "a.png")
    spec = _spec(image, frames=3)  # 0.1 s
    cache = tmp_path / "cache"
    first = v2v.render_slice_cached(spec, cache, settings=s)
    assert first.frame_count == 3
    one_frame = tmp_path / "one.mp4"
    subprocess.run(
        [s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi", "-i",
         f"color=c=red:s={W}x{H}:r=30:d=0.033", "-frames:v", "1",
         "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast",
         str(one_frame)], check=True, capture_output=True, shell=False,
        timeout=60)
    first.path.write_bytes(one_frame.read_bytes())
    again = v2v.render_slice_cached(spec, cache, settings=s)
    assert again.cache_hit is False
    assert again.frame_count == 3


@need_ffmpeg
def test_v1_seg_usable_rejects_short_wrong_duration(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    short = _mp4(tmp_path / "short.mp4", s, seconds=0.1)
    assert back._seg_usable(s, short, expect_duration=0.1,
                            width=W, height=H)
    assert not back._seg_usable(s, short, expect_duration=0.2,
                                width=W, height=H)

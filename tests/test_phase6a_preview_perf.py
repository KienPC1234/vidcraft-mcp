"""Phase 6A preview/rendering performance and correctness regressions."""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess

import pytest
from PIL import Image

from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import Clip, Project, Timebase, Track
from vidcraft.preview.cache import CACHE_VERSION, PreviewFrameCache
from vidcraft.preview.signature import reference_preview_signature
from vidcraft.render.executor_v2_video import (
    SliceSource,
    VideoSliceSpec,
    _cover_fit,
    frame_plan_entry,
    slice_frame_plan,
)

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _png_bytes(color=(10, 20, 30), size=(64, 36)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _seed_entry(cache: PreviewFrameCache, key: str, png: bytes, index: int) -> None:
    from vidcraft.preview.contracts import FrameCacheEntry

    (cache.root / f"{key}.png").write_bytes(png)
    entry = FrameCacheEntry(
        key=key, project_id="p", revision=1, frame_index=index, quality="standard",
        width=64, height=36, render_backend="v2-slice", content_signature="sig",
        png_sha256=hashlib.sha256(png).hexdigest(), bytes=len(png),
        created_at=1000.0 + index)
    (cache.root / f"{key}.json").write_text(json.dumps({
        "cache_version": CACHE_VERSION, "entry": entry.model_dump(mode="json"),
    }), encoding="utf-8")


def test_cache_put_skips_full_sidecar_scan_under_budget(tmp_path, monkeypatch):
    cache = PreviewFrameCache(None, root=tmp_path / "frames", max_entries=100,
                              max_bytes=10 * 1024 * 1024)  # type: ignore[arg-type]
    png = _png_bytes()
    for i in range(40):
        _seed_entry(cache, f"seed{i:03d}", png, i)
    # An orphan PNG and an interrupted temp file are cleaned by the cheap scan.
    (cache.root / "orphan.png").write_bytes(png)
    (cache.root / ".dead.tmp").write_bytes(b"partial")

    def forbidden():
        raise AssertionError("put() must not parse every sidecar while under budget")

    monkeypatch.setattr(cache, "_iter_meta", forbidden)
    cache.put("fresh", png, project_id="p", revision=1, frame_index=99,
              quality="standard", render_backend="v2-slice",
              content_signature="sig", width=64, height=36)
    assert (cache.root / "fresh.png").is_file()
    assert not (cache.root / "orphan.png").exists()
    assert not (cache.root / ".dead.tmp").exists()


def test_cache_eviction_stays_bounded_and_dims_fast_path(tmp_path, monkeypatch):
    cache = PreviewFrameCache(None, root=tmp_path / "frames", max_entries=3,
                              max_bytes=10 * 1024 * 1024)  # type: ignore[arg-type]
    png = _png_bytes()
    for i in range(9):
        cache.put(f"k{i}", png, project_id="p", revision=1, frame_index=i,
                  quality="standard", render_backend="v2-slice",
                  content_signature="sig", width=64, height=36)
    stats = cache.stats()
    assert stats.entries <= 3 and stats.bytes <= 10 * 1024 * 1024
    assert stats.evicted >= 1
    # Newest entries survive batch eviction; oldest go first.
    assert cache.png_path("k8").is_file()
    assert not cache.png_path("k0").exists()
    # With explicit width/height the cache skip the redundant PNG decode.
    import vidcraft.preview.cache as cache_mod

    def fail_open(*a, **k):
        raise AssertionError("Image.open must be skipped when dims are supplied")

    monkeypatch.setattr(cache_mod.Image, "open", fail_open)
    cache.put("fast", png, project_id="p", revision=1, frame_index=9,
              quality="standard", render_backend="v2-slice",
              content_signature="sig", width=64, height=36)
    with pytest.raises(AssertionError):
        cache.put("slow", png, project_id="p", revision=1, frame_index=10,
                  quality="standard", render_backend="v2-slice",
                  content_signature="sig")


def test_frame_plan_entry_matches_full_schedule_with_xfades():
    spec = VideoSliceSpec(
        width=64, height=36, fps_num=30, fps_den=1,
        sources=[SliceSource(kind="color", duration_frames=n, params={"color": "#000000"})
                 for n in (60, 45, 90, 30)],
        transitions=["transition.crossfade", "cut", "transition.crossfade"],
        transition_durations=[10, 0, 8],
    )
    full = slice_frame_plan(spec)
    assert len(full) == 60 + 45 + 90 + 30 - 10 - 8
    assert all(frame_plan_entry(spec, f) == full[f] for f in range(len(full)))
    with pytest.raises(DomainError):
        frame_plan_entry(spec, -1)
    with pytest.raises(DomainError):
        frame_plan_entry(spec, len(full))


def test_cover_fit_exact_size_and_native_image_cache(tmp_path):
    from vidcraft.render.plan_to_slice import _decode_native_image

    img = Image.new("RGBA", (64, 36), (1, 2, 3, 255))
    same = _cover_fit(img, 64, 36)
    assert same is img
    resized = _cover_fit(img, 128, 72)
    assert resized.size == (128, 72)
    path = tmp_path / "overlay.png"
    Image.new("RGBA", (64, 36), (200, 10, 10, 255)).save(path)
    a = _decode_native_image(path)
    b = _decode_native_image(path)
    assert a is not b and a.tobytes() == b.tobytes()
    a.putpixel((0, 0), (0, 0, 0, 255))
    assert _decode_native_image(path).getpixel((0, 0)) == (200, 10, 10, 255)
    # Changing the file (different content and size) invalidates the cache.
    Image.new("RGBA", (32, 18), (10, 220, 30, 255)).save(path)
    changed = _decode_native_image(path)
    assert changed.size == (32, 18)
    assert changed.getpixel((0, 0)) == (10, 220, 30, 255)


def test_reference_signature_ignores_audio_params_but_not_timing_or_visuals():
    project = Project(
        project_id="p", timebase=Timebase(fps_num=30, fps_den=1),
        tracks=[
            Track(id="V1", type="video", clips=[
                Clip(id="v1", asset_id="vid_a", track_id="V1",
                     start_frame=0, duration_frames=60, src_out=60)]),
            Track(id="A1", type="audio", clips=[
                Clip(id="a1", asset_id="aud_a", track_id="A1",
                     start_frame=0, duration_frames=60)]),
        ])
    base = reference_preview_signature(project, {}, {}, delivery_tag="d")
    edited = project.model_copy(deep=True)
    edited.revision += 1  # real audio-only commits bump the project revision
    edited.tracks[0].clips[0].gain_db = -9.0
    edited.tracks[0].clips[0].audio_clean = {"engine": "spectral"}
    edited.tracks[0].clips[0].fade_in_frames = 12
    edited.tracks[1].clips[0].gain_db = -20.0
    edited.audio_duck = {"voice_track": "A1", "music_tracks": ["A1"]}
    edited.audio_loudness = {"target_lufs": -16.0}
    assert reference_preview_signature(edited, {}, {}, delivery_tag="d") == base
    # Audio CLIP TIMING still participates (it can change project duration).
    moved = project.model_copy(deep=True)
    moved.revision += 1
    moved.tracks[1].clips[0].duration_frames = 90
    assert reference_preview_signature(moved, {}, {}, delivery_tag="d") != base
    # Visual edits invalidate.
    visual = project.model_copy(deep=True)
    visual.revision += 1
    visual.tracks[0].clips[0].start_frame = 5
    assert reference_preview_signature(visual, {}, {}, delivery_tag="d") != base


@pytest.mark.skipif(not HAS_FFMPEG, reason="FFmpeg required for media fixtures")
@pytest.mark.skipif(os.name == "nt", reason="verification memo is disabled on Windows")
def test_ref_usable_verification_memo_skips_rehash_and_probe(tmp_path, monkeypatch):
    from vidcraft.preview import evaluator
    from vidcraft.preview.evaluator import V1_REFERENCE_VERSION, _ref_usable
    from vidcraft.media.probe import probe
    from vidcraft.settings import Settings
    from vidcraft.storage.store import sha256_file

    s = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))
    video = tmp_path / "ref.mp4"
    subprocess.run([
        s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi", "-i",
        "color=c=red:size=64x36:rate=30:duration=0.5", "-c:v", "libx264",
        "-pix_fmt", "yuv420p", str(video)], check=True, timeout=60)
    info = probe(s, video)
    st = video.stat()
    meta = {
        "version": V1_REFERENCE_VERSION, "signature": "sig", "project_id": "p",
        "revision": 1, "width": 64, "height": 36, "fps_num": 30, "fps_den": 1,
        "duration_sec": float(info.get("duration") or 0.5), "frame_count": 15,
        "bytes": st.st_size, "mtime_ns": st.st_mtime_ns,
        "sha256": sha256_file(video), "codevideo": {"isolation": {"enforced": True}},
    }
    sidecar = tmp_path / "ref.mp4.json"
    sidecar.write_text(json.dumps(meta), encoding="utf-8")
    assert _ref_usable(s, video, sidecar, "sig") is not None

    def boom(*a, **k):
        raise AssertionError("memoized verification must not re-hash/re-probe")

    monkeypatch.setattr("vidcraft.storage.store.sha256_file", boom)
    monkeypatch.setattr(evaluator, "_video_probe", boom)
    again = _ref_usable(s, video, sidecar, "sig")
    assert again is not None and again["signature"] == "sig"
    monkeypatch.undo()
    # Sidecar signature changes are still misses (memo is keyed by content too).
    meta["signature"] = "other"
    sidecar.write_text(json.dumps(meta), encoding="utf-8")
    assert _ref_usable(s, video, sidecar, "sig") is None


@pytest.mark.skipif(not HAS_FFMPEG, reason="FFmpeg required for media fixtures")
def test_incremental_verify_keeps_probe_cache_key_stable(tmp_path, monkeypatch):
    from vidcraft.render.incremental import verify_cached_artifact, write_artifact_meta
    from vidcraft.settings import Settings

    s = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))
    artifact = tmp_path / "chunk.mp4"
    subprocess.run([
        s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi", "-i",
        "color=c=blue:size=64x36:rate=30:duration=0.5", "-c:v", "libx264",
        "-pix_fmt", "yuv420p", str(artifact)], check=True, timeout=60)
    meta_path = tmp_path / "chunk.mp4.meta.json"
    write_artifact_meta(artifact, meta_path, key="k", version="v", frame_count=15,
                        width=64, height=36, fps_num=30, fps_den=1, duration_sec=0.5)
    calls = {"n": 0}
    real_run = subprocess.run

    def spy(cmd, *a, **k):
        if isinstance(cmd, (list, tuple)) and cmd and str(cmd[0]) == s.ffprobe_bin:
            calls["n"] += 1
        return real_run(cmd, *a, **k)

    monkeypatch.setattr(subprocess, "run", spy)
    kwargs = dict(expected_key="k", expected_version="v", fps=30.0,
                  expect_frames=15, expect_width=64, expect_height=36,
                  expect_duration=0.5)
    before_mtime = artifact.stat().st_mtime_ns
    assert verify_cached_artifact(s, artifact, meta_path, **kwargs) is True
    first_calls = calls["n"]
    assert artifact.stat().st_mtime_ns == before_mtime  # fresh file: no LRU churn
    assert verify_cached_artifact(s, artifact, meta_path, **kwargs) is True
    # Second verification reuses the probe cache (same stable mtime/ctime/size).
    assert calls["n"] == first_calls


def test_cache_dims_fast_path_validates_png_header(tmp_path):
    cache = PreviewFrameCache(None, root=tmp_path / "frames")  # type: ignore[arg-type]
    good = _png_bytes()
    with pytest.raises(ValueError):
        cache.put("bad", b"NOT A PNG" * 8, project_id="p", revision=1,
                  frame_index=0, quality="standard", render_backend="v2-slice",
                  content_signature="sig", width=64, height=36)
    with pytest.raises(ValueError):
        cache.put("wrongdims", good, project_id="p", revision=1, frame_index=0,
                  quality="standard", render_backend="v2-slice",
                  content_signature="sig", width=32, height=36)
    cache.put("ok", good, project_id="p", revision=1, frame_index=0,
              quality="standard", render_backend="v2-slice",
              content_signature="sig", width=64, height=36)
    assert cache.png_path("ok").is_file()


def test_vfr_manifest_metadata_trust_requires_matching_stat(tmp_path, monkeypatch):
    from fractions import Fraction

    from vidcraft.media import probe as probe_mod
    from vidcraft.media import pts as pts_mod
    from vidcraft.render.plan_to_slice import SliceSource, _attach_vfr_table
    from vidcraft.settings import Settings

    s = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))
    video = tmp_path / "src.mp4"
    video.write_bytes(b"fake-video-bytes")
    st = video.stat()
    source = SliceSource(kind="video", duration_frames=30,
                         params={"path": str(video), "src_in": 0})
    calls = {"probe": 0, "pts": 0}

    def fake_probe(settings, path, timeout=30):
        calls["probe"] += 1
        return {"vfr_suspect": False}

    class _Table:
        times = [Fraction(0), Fraction(1, 30), Fraction(2, 30)]

    def fake_pts(settings, path):
        calls["pts"] += 1
        return _Table()

    monkeypatch.setattr(probe_mod, "probe", fake_probe)
    monkeypatch.setattr(pts_mod, "scan_frame_pts_cached", fake_pts)
    # Matching ingest stat + recorded False: no probe needed.
    fresh = {"vfr_suspect": False, "file_mtime_ns": st.st_mtime_ns,
             "file_ctime_ns": st.st_ctime_ns, "file_dev": st.st_dev,
             "file_ino": st.st_ino, "size": st.st_size}
    out = _attach_vfr_table(source, "n1", s, asset_id="a1", infos={"a1": fresh})
    if os.name != "nt":
        assert out.vfr_pts is None and calls["probe"] == 0
    else:  # manifest stat trust is disabled on Windows
        assert calls["probe"] == 1
    # Legacy manifest without file_mtime_ns falls back to probing.
    legacy = {"vfr_suspect": False, "size": st.st_size}
    _attach_vfr_table(source, "n2", s, asset_id="a1", infos={"a1": legacy})
    assert calls["probe"] == 2 if os.name == "nt" else calls["probe"] == 1
    # Out-of-band replacement (mtime/size mismatch) probes and honours the live
    # VFR flag -> exact PTS table attached, never average-mapped.
    stale = {"vfr_suspect": False, "file_mtime_ns": st.st_mtime_ns - 1,
             "file_ctime_ns": st.st_ctime_ns, "file_dev": st.st_dev,
             "file_ino": st.st_ino, "size": st.st_size}
    monkeypatch.setattr(probe_mod, "probe", lambda *a, **k: {"vfr_suspect": True})
    out2 = _attach_vfr_table(source, "n3", s, asset_id="a1", infos={"a1": stale})
    assert calls["pts"] == 1 and out2.vfr_pts is not None and len(out2.vfr_pts) == 3
    # Recorded True with matching stat uses the exact PTS scan directly.
    truth = {"vfr_suspect": True, "file_mtime_ns": st.st_mtime_ns,
             "file_ctime_ns": st.st_ctime_ns, "file_dev": st.st_dev,
             "file_ino": st.st_ino, "size": st.st_size}
    out3 = _attach_vfr_table(source, "n4", s, asset_id="a1", infos={"a1": truth})
    assert calls["pts"] == 2 and out3.vfr_pts is not None


def test_windows_style_memo_and_image_cache_can_be_disabled(tmp_path, monkeypatch):
    from vidcraft.preview import evaluator
    from vidcraft.render import plan_to_slice

    assert evaluator._REF_VERIFY_MEMO_ENABLED == (os.name != "nt")
    assert plan_to_slice._NATIVE_IMAGE_CACHE_ENABLED == (os.name != "nt")
    # Disabled caches still decode/return copies correctly.
    original = plan_to_slice._NATIVE_IMAGE_CACHE_ENABLED
    plan_to_slice._NATIVE_IMAGE_CACHE_ENABLED = False
    try:
        path = tmp_path / "img.png"
        Image.new("RGBA", (8, 8), (1, 2, 3, 255)).save(path)
        a = plan_to_slice._decode_native_image(path)
        b = plan_to_slice._decode_native_image(path)
        assert a is not b and a.size == (8, 8)
    finally:
        plan_to_slice._NATIVE_IMAGE_CACHE_ENABLED = original


def test_frame_signature_tracks_effective_duration_but_not_audio_mute():
    project = Project(
        project_id="p", timebase=Timebase(fps_num=30, fps_den=1),
        tracks=[
            Track(id="V1", type="video", clips=[
                Clip(id="v1", asset_id="vid_a", track_id="V1",
                     start_frame=0, duration_frames=60, src_out=60)]),
            Track(id="A1", type="audio", clips=[
                Clip(id="a1", asset_id="aud_a", track_id="A1",
                     start_frame=0, duration_frames=90)]),
        ])
    from vidcraft.preview.signature import frame_dependency_signature

    base = frame_dependency_signature(project, {}, 75)
    # Trimming the audio clip below the video end shrinks project duration:
    # previously valid frame 75 must invalidate (v1 reference bounds changed).
    shorter = project.model_copy(deep=True)
    shorter.tracks[1].clips[0].duration_frames = 30
    assert frame_dependency_signature(shorter, {}, 75) != base
    # Muting audio or changing audio playback params does not move video pixels.
    muted = project.model_copy(deep=True)
    muted.tracks[1].muted = True
    muted.tracks[1].clips[0].gain_db = -12.0
    muted.tracks[1].clips[0].speed = 1.25
    assert frame_dependency_signature(muted, {}, 75) == base


def test_cache_fast_path_rejects_corrupt_truncated_png(tmp_path):
    cache = PreviewFrameCache(None, root=tmp_path / "frames", max_entries=10,
                              max_bytes=10 * 1024 * 1024)  # type: ignore[arg-type]
    good = _png_bytes()
    for bad in (good[:24], good[:-8], good[:len(good) // 2],
                good[:30] + bytes([good[30] ^ 0xFF]) + good[31:]):
        with pytest.raises(ValueError):
            cache.put("bad", bad, project_id="p", revision=1, frame_index=0,
                      quality="standard", render_backend="v2-slice",
                      content_signature="sig", width=64, height=36)
    assert cache.get("bad", expected_signature="sig") is None
    cache.put("ok", good, project_id="p", revision=1, frame_index=0,
              quality="standard", render_backend="v2-slice",
              content_signature="sig", width=64, height=36)
    assert cache.get("ok", expected_signature="sig") is not None


def test_cache_stats_uses_actual_png_bytes(tmp_path):
    cache = PreviewFrameCache(None, root=tmp_path / "frames", max_entries=10,
                              max_bytes=10 * 1024 * 1024)  # type: ignore[arg-type]
    _seed_entry(cache, "forged", _png_bytes(), 0)
    meta_path = cache.meta_path("forged")
    raw = json.loads(meta_path.read_text(encoding="utf-8"))
    raw["entry"]["bytes"] = 1
    meta_path.write_text(json.dumps(raw), encoding="utf-8")
    stats = cache.stats()
    assert stats.bytes >= cache.png_path("forged").stat().st_size > 1


def test_asset_stamp_detects_same_size_mtime_restored_rewrite(tmp_path):
    if os.name == "nt":
        pytest.skip("POSIX ctime semantics required")
    from vidcraft.preview.signature import frame_dependency_signature

    path = tmp_path / "asset.bin"
    path.write_bytes(b"A" * 64)
    st = path.stat()
    meta = {"a1": {"sha256": "declared", "kind": "video"}}
    assets = {"a1": path}
    project = Project(project_id="p", tracks=[
        Track(id="V1", type="video", clips=[Clip(
            id="c1", asset_id="a1", track_id="V1", start_frame=0,
            duration_frames=10)])])
    sig_before = frame_dependency_signature(project, meta, 0, assets=assets)
    # Same-size in-place rewrite with restored mtime leaves size/mtime/inode
    # unchanged; ctime must still invalidate the cached frame.
    path.write_bytes(b"B" * 64)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    sig_after = frame_dependency_signature(project, meta, 0, assets=assets)
    assert sig_after != sig_before


def test_nested_audio_only_edit_does_not_invalidate_parent_frame(tmp_path):
    from vidcraft.preview.signature import frame_dependency_signature

    path = tmp_path / "a.bin"
    path.write_bytes(b"x" * 16)
    meta = {"a1": {"sha256": "declared", "kind": "audio"}}
    assets = {"a1": path}
    parent = Project(project_id="p", tracks=[
        Track(id="V1", type="video", clips=[Clip(
            id="v1", asset_id="", track_id="V1", start_frame=0,
            duration_frames=30)])])
    def seq(rev: int, gain: float):
        return Project(project_id="s", revision=rev, tracks=[
            Track(id="A1", type="audio", clips=[Clip(
                id="a", asset_id="a1", track_id="A1", start_frame=0,
                duration_frames=30, gain_db=gain)])])
    sig1 = frame_dependency_signature(parent, meta, 0, sequences={"s": seq(1, 0.0)},
                                      assets=assets)
    sig2 = frame_dependency_signature(parent, meta, 0, sequences={"s": seq(2, -9.0)},
                                      assets=assets)
    assert sig1 == sig2

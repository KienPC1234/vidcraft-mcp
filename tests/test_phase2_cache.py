"""Phase 2 cache reliability: malformed sidecars, replacement races, quota."""
from __future__ import annotations

import io
import os
from pathlib import Path

import pytest
from PIL import Image

from vidcraft.preview.cache import PreviewFrameCache


def _png(color=(255, 0, 0), size=(64, 36)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _cache(tmp_path: Path, **kwargs) -> PreviewFrameCache:
    return PreviewFrameCache(None, root=tmp_path / "frames", **kwargs)  # type: ignore[arg-type]


def test_malformed_sidecar_never_breaks_cache_maintenance(tmp_path):
    cache = _cache(tmp_path)
    png = _png()
    cache.put("ok", png, project_id="p", revision=1, frame_index=0,
              quality="full", render_backend="v2-slice", content_signature="sig")
    # Schema-shaped but invalid numeric values used to abort every put/stats.
    cache.meta_path("bad").write_text(
        '{"cache_version": "preview-frame-cache/1", "entry": '
        '{"key": "bad", "project_id": "p", "revision": 1, "frame_index": 0, '
        '"quality": "full", "width": 64, "height": 36, '
        '"render_backend": "v2-slice", "content_signature": "s", '
        '"png_sha256": "x", "bytes": "not-an-int", "created_at": "nope"}}',
        encoding="utf-8",
    )
    # A mismatched key must not protect/delete an unrelated PNG.
    cache.meta_path("mismatch").write_text(
        '{"cache_version": "preview-frame-cache/1", "entry": '
        '{"key": "other", "project_id": "p", "revision": 1, "frame_index": 0, '
        '"quality": "full", "width": 64, "height": 36, '
        '"render_backend": "v2-slice", "content_signature": "s", '
        '"png_sha256": "x", "bytes": 1, "created_at": 1}}',
        encoding="utf-8",
    )
    assert cache.get("mismatch") is None
    stats = cache.stats("p")
    assert stats.entries == 1
    cache.put("k2", _png((0, 255, 0)), project_id="p", revision=1,
              frame_index=1, quality="full", render_backend="v2-slice",
              content_signature="sig2")
    assert cache.get("k2", expected_signature="sig2") is not None


def test_disk_hit_returns_a_copy_not_the_cached_instance(tmp_path):
    cache = _cache(tmp_path)
    png = _png()
    cache.put("k", png, project_id="p", revision=1, frame_index=0,
              quality="full", render_backend="v2-slice", content_signature="sig")
    fresh = _cache(tmp_path)
    hit = fresh.get("k", expected_signature="sig")
    assert hit is not None
    hit.width = 999
    again = fresh.get("k", expected_signature="sig")
    assert again is not None and again.width == 64


def test_stale_reader_cannot_quarantine_a_replaced_new_generation(tmp_path):
    cache = _cache(tmp_path)
    cache.put("k", _png((10, 0, 0)), project_id="p", revision=1,
              frame_index=0, quality="full", render_backend="v2-slice",
              content_signature="sig")
    old_entry = cache.get("k", expected_signature="sig")
    assert old_entry is not None
    new_png = _png((0, 200, 0))
    cache.put("k", new_png, project_id="p", revision=2, frame_index=0,
              quality="full", render_backend="v2-slice", content_signature="sig")
    # Simulate a reader that observed the previous generation and failed its
    # digest check after the publisher replaced both files.
    cache._quarantine_if_stale("k", old_entry)
    assert cache.png_path("k").is_file() and cache.meta_path("k").is_file()
    fresh = _cache(tmp_path)
    hit = fresh.get("k", expected_signature="sig")
    assert hit is not None and hit.revision == 2
    assert fresh.read_png("k") == new_png


def test_corrupt_still_pair_is_still_quarantined(tmp_path):
    cache = _cache(tmp_path)
    png = _png()
    cache.put("k", png, project_id="p", revision=1, frame_index=0,
              quality="full", render_backend="v2-slice", content_signature="sig")
    raw = bytearray(png)
    raw[-1] ^= 0xFF
    cache.png_path("k").write_bytes(bytes(raw))
    fresh = _cache(tmp_path)
    assert fresh.get("k", expected_signature="sig") is None
    assert not fresh.png_path("k").exists()


def test_memory_cache_is_bounded_by_bytes(tmp_path):
    cache = _cache(tmp_path, memory_entries=64, memory_bytes=2000)
    for i in range(6):
        cache.put(f"big{i}", _png((i * 30, 0, 0), size=(200, 200)),
                  project_id="p", revision=1, frame_index=i,
                  quality="full", render_backend="v2-slice",
                  content_signature=f"s{i}")
    assert len(cache._mem) >= 1
    assert cache._mem_bytes <= 2000
    stats = cache.stats()
    assert stats.memory_entries == len(cache._mem)


@pytest.mark.skipif(os.name != "posix", reason="shared advisory leases are POSIX-only")
def test_chunk_quota_skips_chunks_leased_by_a_concurrent_job(tmp_path):
    from vidcraft.render.incremental import (
        _ChunkLeases,
        enforce_chunk_cache_quota,
    )

    chunks_dir = tmp_path / "chunks"
    chunks_dir.mkdir()
    leased = chunks_dir / "chunk_leased.mp4"
    leased_meta = chunks_dir / "chunk_leased.mp4.meta.json"
    old = chunks_dir / "chunk_old.mp4"
    old_meta = chunks_dir / "chunk_old.mp4.meta.json"
    leased.write_bytes(b"a" * 2048)
    leased_meta.write_text("{}")
    old.write_bytes(b"b" * 2048)
    old_meta.write_text("{}")
    os.utime(leased, (1000, 1000))
    os.utime(old, (2000, 2000))
    leases = _ChunkLeases()
    leases.acquire(leased)
    try:
        remaining = enforce_chunk_cache_quota(
            chunks_dir, max_bytes=2500, protected_paths=set())
        assert leased.exists() and leased_meta.exists()
        assert not old.exists() and not old_meta.exists()
        assert remaining > 0
    finally:
        leases.release()
    # Once released, the same file becomes evictable again.
    enforce_chunk_cache_quota(chunks_dir, max_bytes=10, protected_paths=set())
    assert not leased.exists()


def test_remotion_movie_cache_rejects_same_size_corruption(tmp_path):
    from vidcraft.remotion.timeline import _cache_dir, _cached_movie

    class _S:
        shared_cache_dir = tmp_path / "cache"

    key = "a" * 64
    directory = _cache_dir(_S(), key)  # type: ignore[arg-type]
    directory.mkdir(parents=True)
    movie = directory / "clip.mp4"
    movie.write_bytes(b"valid-movie-bytes")
    import hashlib
    import json

    meta = {
        "key": key, "bytes": movie.stat().st_size,
        "sha256": hashlib.sha256(movie.read_bytes()).hexdigest(),
        "adapter": {"sandbox": "bwrap"},
    }
    (directory / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    assert _cached_movie(_S(), key, "clip.mp4") == movie  # type: ignore[arg-type]
    corrupted = bytearray(movie.read_bytes())
    corrupted[0] ^= 0xFF
    movie.write_bytes(bytes(corrupted))
    assert _cached_movie(_S(), key, "clip.mp4") is None  # type: ignore[arg-type]
    (directory / "meta.json").write_text("[]", encoding="utf-8")
    assert _cached_movie(_S(), key, "clip.mp4") is None  # type: ignore[arg-type]


def test_vcm_movie_cache_rejects_same_size_corruption(tmp_path):
    import hashlib
    import json

    from vidcraft.render.codevideo_render import _cached_movie

    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    movie = cache_dir / "overlay.mov"
    movie.write_bytes(b"valid-overlay")
    meta = {
        "key": "k", "movie_bytes": movie.stat().st_size,
        "movie_sha256": hashlib.sha256(movie.read_bytes()).hexdigest(),
    }
    (cache_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    assert _cached_movie(cache_dir, "k", "overlay.mov") == movie
    corrupted = bytearray(movie.read_bytes())
    corrupted[-1] ^= 0xFF
    movie.write_bytes(bytes(corrupted))
    assert _cached_movie(cache_dir, "k", "overlay.mov") is None
    (cache_dir / "meta.json").write_text("not-json", encoding="utf-8")
    assert _cached_movie(cache_dir, "k", "overlay.mov") is None


def test_probe_cache_key_includes_binary_identity(tmp_path):
    from vidcraft.media import probe as probe_mod
    from vidcraft.settings import Settings

    ffprobe = tmp_path / "ffprobe"
    ffprobe.write_text("#!/bin/sh\necho '{}'\n", encoding="utf-8")
    ffprobe.chmod(0o755)
    media = tmp_path / "clip.mp4"
    media.write_bytes(b"not-real-media")
    s = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),),
                 ffprobe_bin=str(ffprobe))
    probe_mod.clear_probe_cache()
    calls = {"n": 0}
    result = {"format": {"duration": "1.0"}, "streams": []}

    def fake_run(cmd, **kwargs):
        calls["n"] += 1

        class _Done:
            returncode = 0
            stdout = __import__("json").dumps(result)
            stderr = ""

        return _Done()

    original = probe_mod.subprocess.run
    probe_mod.subprocess.run = fake_run  # type: ignore[assignment]
    try:
        probe_mod.probe(s, media)
        probe_mod.probe(s, media)
        assert calls["n"] == 1
        # Same path/size/mtime replacement of the binary itself is a new key.
        stat = ffprobe.stat()
        os.utime(ffprobe, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
        probe_mod.probe(s, media)
        assert calls["n"] == 2
    finally:
        probe_mod.subprocess.run = original  # type: ignore[assignment]
        probe_mod.clear_probe_cache()


def test_preview_signature_detects_unmanifested_asset_replacement(tmp_path):
    from vidcraft.app.projects import create_project
    from vidcraft.app.service import ingest_local
    from vidcraft.preview.signature import (
        frame_dependency_signature,
        reference_preview_signature,
    )
    from vidcraft.settings import Settings
    from vidcraft.storage.store import load_project
    from vidcraft.timeline.transaction import apply_ops
    from vidcraft.storage.store import save_revision

    s = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))
    project = create_project(s, "sig", "youtube_landscape")
    src = tmp_path / "pic.png"
    src.write_bytes(_png((10, 20, 30)))
    aid = ingest_local(s, project.project_id, src)["asset_id"]
    assets = {aid: src}
    project = load_project(s, project.project_id)
    nxt, _ = apply_ops(project, [{"op": "insert_clip", "track_id": "V1",
                                  "asset_id": aid, "duration_frames": 30}])
    nxt.revision = project.revision + 1
    save_revision(s, nxt)
    meta = {aid: {"kind": "image", "sha256": "stale-sha",
                  "width": 64, "height": 36}}
    sig_before = frame_dependency_signature(nxt, meta, 0, assets=assets)
    ref_before = reference_preview_signature(nxt, assets, meta)
    # Replace bytes without touching assets.json (same content size too).
    src.write_bytes(_png((10, 20, 30)))
    st = src.stat()
    os.utime(src, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    src.write_bytes(_png((200, 10, 10)))
    assert frame_dependency_signature(nxt, meta, 0, assets=assets) != sig_before
    assert reference_preview_signature(nxt, assets, meta) != ref_before


def test_preview_memory_byte_cap_is_hard_and_put_returns_copy(tmp_path):
    cache = _cache(tmp_path, memory_entries=8, memory_bytes=100)
    noisy = Image.frombytes("RGB", (64, 64), os.urandom(64 * 64 * 3))
    buf = io.BytesIO()
    noisy.save(buf, format="PNG")
    png = buf.getvalue()
    assert len(png) > 100
    cache.put("huge", png, project_id="p", revision=1, frame_index=0,
              quality="full", render_backend="v2-slice", content_signature="sig")
    assert cache._mem_bytes == 0

    normal = _cache(tmp_path / "normal")
    entry = normal.put("copy", _png(), project_id="p", revision=1, frame_index=0,
                       quality="full", render_backend="v2-slice", content_signature="sig")
    entry.width = 999
    got = normal.get("copy")
    assert got is not None and got.width == 64


def test_malformed_remotion_adapter_metadata_is_a_miss(tmp_path):
    import hashlib
    import json

    from vidcraft.remotion.timeline import _cache_dir, _cached_movie

    class _S:
        shared_cache_dir = tmp_path / "cache"

    key = "b" * 64
    directory = _cache_dir(_S(), key)  # type: ignore[arg-type]
    directory.mkdir(parents=True)
    movie = directory / "clip.mp4"
    movie.write_bytes(b"valid-movie-bytes")
    meta = {
        "key": key, "bytes": movie.stat().st_size,
        "sha256": hashlib.sha256(movie.read_bytes()).hexdigest(),
        "adapter": "not-a-dict",
    }
    (directory / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    assert _cached_movie(_S(), key, "clip.mp4", require_bwrap=True) is None  # type: ignore[arg-type]


def test_v1_reference_sidecar_malformed_shapes_are_misses(tmp_path):
    import json

    from vidcraft.preview.evaluator import V1_REFERENCE_VERSION, _ref_usable
    from vidcraft.settings import Settings

    s = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))
    video = tmp_path / "ref.mp4"
    video.write_bytes(b"not-a-video")
    sidecar = tmp_path / "ref.mp4.json"
    sidecar.write_text("[]", encoding="utf-8")
    assert _ref_usable(s, video, sidecar, "sig") is None
    sidecar.write_text(json.dumps({
        "version": V1_REFERENCE_VERSION, "signature": "sig",
        "bytes": "abc", "sha256": "x", "width": 1, "height": 1,
    }), encoding="utf-8")
    assert _ref_usable(s, video, sidecar, "sig") is None
    sidecar.write_text(json.dumps({
        "version": V1_REFERENCE_VERSION, "signature": "sig",
        "codevideo": "not-a-dict",
    }), encoding="utf-8")
    assert _ref_usable(s, video, sidecar, "sig", require_isolated=True) is None


@pytest.mark.skipif(os.name != "posix", reason="advisory leases are POSIX-only")
def test_chunk_lease_release_allows_corrupt_purge(tmp_path):
    from vidcraft.render.incremental import _ChunkLeases, _purge_artifact

    artifact = tmp_path / "chunk.mp4"
    meta = tmp_path / "chunk.mp4.meta.json"
    artifact.write_bytes(b"corrupt")
    meta.write_text("{}", encoding="utf-8")
    leases = _ChunkLeases()
    leases.acquire(artifact)
    # Self-held shared lease blocks the exclusive purge (expected).
    assert _purge_artifact(artifact, meta) is False
    leases.release_artifact(artifact)
    assert _purge_artifact(artifact, meta) is True
    assert not artifact.exists() and not meta.exists()
    leases.release()


@pytest.mark.skipif(os.name != "posix", reason="shared advisory leases are POSIX-only")
def test_chunk_lease_retries_contention_and_releases_by_path(tmp_path):
    import threading
    import time

    from vidcraft.render.incremental import (
        _ChunkLeases,
        _lock_path,
        _purge_artifact,
        _release_flock,
        _try_flock,
    )

    artifact = tmp_path / "chunk_retry.mp4"
    meta = tmp_path / "chunk_retry.mp4.meta.json"
    artifact.write_bytes(b"chunk")
    meta.write_text("{}", encoding="utf-8")
    exclusive = _try_flock(_lock_path(artifact), shared=False)
    assert exclusive is not None
    released = threading.Event()

    def _release_shortly() -> None:
        time.sleep(0.08)
        _release_flock(exclusive)
        released.set()

    releaser = threading.Thread(target=_release_shortly)
    releaser.start()
    leases = _ChunkLeases(acquire_timeout_s=1.0)
    try:
        leases.acquire(artifact)
        assert released.wait(1.0)
        assert list(leases._handles) == [str(_lock_path(artifact))]
        assert all(handle is not None for handle in leases._handles.values())
        # Duplicate acquisition is idempotent and keeps one handle.
        leases.acquire(artifact)
        assert len(leases._handles) == 1
        assert _purge_artifact(artifact, meta) is False
        leases.release_artifact(artifact)
        leases.release_artifact(artifact)  # idempotent by artifact path
        assert leases._handles == {}
        assert _purge_artifact(artifact, meta) is True
    finally:
        leases.release()
        releaser.join(timeout=2.0)


@pytest.mark.skipif(os.name != "posix", reason="shared advisory leases are POSIX-only")
def test_chunk_lease_persistent_failure_raises_conflict_and_records_nothing(tmp_path):
    from vidcraft.domain.errors import DomainError
    from vidcraft.render.incremental import (
        _ChunkLeases,
        _lock_path,
        _release_flock,
        _try_flock,
    )

    artifact = tmp_path / "chunk_busy.mp4"
    artifact.write_bytes(b"chunk")
    exclusive = _try_flock(_lock_path(artifact), shared=False)
    assert exclusive is not None
    try:
        leases = _ChunkLeases(acquire_timeout_s=0.05)
        for _ in range(2):
            with pytest.raises(DomainError) as exc:
                leases.acquire(artifact)
            assert exc.value.payload["code"] == "CONFLICT"
            assert leases._handles == {}
        _release_flock(exclusive)
        exclusive = None
        leases.acquire(artifact)
        assert list(leases._handles) == [str(_lock_path(artifact))]
        leases.release()
        assert leases._handles == {}
    finally:
        _release_flock(exclusive)


def test_chunk_leases_unsupported_platform_is_explicit_noop(tmp_path, monkeypatch):
    from vidcraft.render import incremental
    from vidcraft.render.incremental import _ChunkLeases, _purge_artifact

    monkeypatch.setattr(incremental, "_flock_backend", lambda: None)
    artifact = tmp_path / "chunk_no_lease.mp4"
    meta = tmp_path / "chunk_no_lease.mp4.meta.json"
    artifact.write_bytes(b"chunk")
    meta.write_text("{}", encoding="utf-8")
    leases = _ChunkLeases()
    leases.acquire(artifact)
    assert leases._handles == {}
    leases.release_artifact(artifact)
    leases.release()
    # Without advisory locks purge keeps its unguarded best-effort behavior.
    assert _purge_artifact(artifact, meta) is True
    assert not artifact.exists() and not meta.exists()

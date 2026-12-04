"""Wave 9B: bounded, validated, content-addressed preview frame cache."""
from __future__ import annotations

import io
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


def test_put_get_validate_and_stats(tmp_path):
    cache = _cache(tmp_path)
    png = _png()
    entry = cache.put("k1", png, project_id="p1", revision=3, frame_index=7,
                      quality="standard", render_backend="v2-slice",
                      content_signature="sig-a")
    assert entry.width == 64 and entry.height == 36
    got = cache.get("k1", expected_signature="sig-a", expected_quality="standard",
                    expected_width=64, expected_height=36, project_id="p1")
    assert got is not None and got.png_sha256 == entry.png_sha256
    assert cache.read_png("k1") == png
    stats = cache.stats("p1")
    assert stats.entries == 1 and stats.bytes == len(png)
    assert stats.hits >= 1 and stats.project_entries == 1
    assert cache.get("k1", expected_signature="other") is None


def test_signature_is_content_identity_not_revision_number(tmp_path):
    cache = _cache(tmp_path)
    png = _png()
    cache.put("k", png, project_id="p", revision=10, frame_index=0,
              quality="full", render_backend="v2-slice",
              content_signature="same")
    # A revision bump with identical visible content must still hit.
    hit = cache.get("k", expected_signature="same", project_id="p")
    assert hit is not None and hit.revision == 10


def test_corrupt_payload_and_sidecar_are_misses(tmp_path):
    cache = _cache(tmp_path)
    png = _png()
    cache.put("k", png, project_id="p", revision=1, frame_index=1,
              quality="full", render_backend="v2-slice",
              content_signature="sig")
    # Flip one byte -> SHA-256 mismatch -> quarantine + miss.
    raw = bytearray(png)
    raw[-1] ^= 0xFF
    cache.png_path("k").write_bytes(bytes(raw))
    # A fresh process has no trusted in-memory copy: it must validate disk.
    fresh = _cache(tmp_path)
    assert fresh.get("k", expected_signature="sig") is None
    assert not fresh.png_path("k").exists()  # invalidated, never served

    cache.put("k2", png, project_id="p", revision=1, frame_index=2,
              quality="full", render_backend="v2-slice",
              content_signature="sig2")
    cache.meta_path("k2").write_text("{not json", encoding="utf-8")
    assert _cache(tmp_path).get("k2") is None


def test_rejects_non_png_and_empty(tmp_path):
    cache = _cache(tmp_path)
    with pytest.raises(ValueError):
        cache.put("x", b"", project_id="p", revision=1, frame_index=0,
                  quality="full", render_backend="v2-slice",
                  content_signature="s")
    jpeg = io.BytesIO()
    Image.new("RGB", (8, 8), (1, 2, 3)).save(jpeg, format="JPEG")
    with pytest.raises(ValueError):
        cache.put("y", jpeg.getvalue(), project_id="p", revision=1,
                  frame_index=0, quality="full", render_backend="v2-slice",
                  content_signature="s")


def test_eviction_is_bounded_and_atomic(tmp_path):
    cache = _cache(tmp_path, max_bytes=500, max_entries=2)
    for i in range(6):
        cache.put(f"k{i}", _png((i * 20, 0, 0)), project_id="p",
                  revision=1, frame_index=i, quality="full",
                  render_backend="v2-slice", content_signature=f"s{i}")
    stats = cache.stats()
    assert stats.entries <= 2
    assert stats.bytes <= 500
    assert stats.evicted >= 1
    # No staging leftovers under the cache root.
    assert not [p for p in cache.root.iterdir() if p.name.startswith(".")]


def test_invalidate_project_only_removes_that_project(tmp_path):
    cache = _cache(tmp_path)
    for i in range(3):
        cache.put(f"a{i}", _png(), project_id="a", revision=1, frame_index=i,
                  quality="full", render_backend="v2-slice",
                  content_signature=f"sa{i}")
        cache.put(f"b{i}", _png(), project_id="b", revision=1, frame_index=i,
                  quality="full", render_backend="v2-slice",
                  content_signature=f"sb{i}")
    removed = cache.invalidate_project("a")
    assert removed >= 3
    assert cache.stats("a").project_entries == 0
    assert cache.stats("b").project_entries == 3

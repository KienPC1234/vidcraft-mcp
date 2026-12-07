"""Content-addressed cache store tests (master plan v3.6 §28, §41)."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from vidcraft.domain.errors import DomainError
from vidcraft.render.cache_store import CacheStore

KEY = "a" * 64
OTHER_KEY = "b" * 64


def _expect_schema(call, *args, **kwargs) -> DomainError:
    with pytest.raises(DomainError) as caught:
        call(*args, **kwargs)
    assert caught.value.payload["code"] == "SCHEMA"
    return caught.value


def _set_mtime(path: Path, value: int) -> None:
    os.utime(path, (value, value))


# --------------------------------------------------------------------- keys
@pytest.mark.parametrize("key", [
    KEY.upper(),
    "a" * 63,
    "a" * 65,
    "g" * 64,
    "a" * 63 + "/",
    "../" + "a" * 61,
    "a" * 32 + "/" + "a" * 31,
    "",
])
def test_key_path_rejects_invalid_keys(tmp_path, key):
    store = CacheStore(tmp_path / "render")
    _expect_schema(store.key_path, key)
    _expect_schema(store.get, key)
    _expect_schema(store.has, key)
    assert not (tmp_path / "render").exists()


def test_key_path_two_level_fanout(tmp_path):
    store = CacheStore(tmp_path / "render")
    path = store.key_path(KEY)
    assert path == tmp_path / "render" / "aa" / ("a" * 62)
    assert not path.parent.exists()  # pure path, no I/O


# -------------------------------------------------------------- file names
@pytest.mark.parametrize("name", [
    "../x",
    "/abs",
    "C:\\x",
    "a\\b",
    "",
    "a//b",
    "./x",
    "a/../b",
    "a/.",
    "meta.json",
    "nested/meta.json",
])
def test_put_rejects_unsafe_file_names_atomically(tmp_path, name):
    store = CacheStore(tmp_path / "render")
    _expect_schema(store.put, KEY, {name: b"x"})
    assert not store.key_path(KEY).exists()
    assert not (tmp_path / "render").exists()


def test_put_rejects_non_bytes_content(tmp_path):
    store = CacheStore(tmp_path / "render")
    _expect_schema(store.put, KEY, {"frame.bin": "not bytes"})
    assert not store.key_path(KEY).exists()


def test_failed_put_leaves_no_temp_directory(tmp_path, monkeypatch):
    store = CacheStore(tmp_path / "render")

    def boom(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("vidcraft.render.cache_store.os.replace", boom)
    _expect_schema(store.put, KEY, {"frame.bin": b"x"})
    assert not store.key_path(KEY).exists()
    assert list((tmp_path / "render").glob(".tmp-*")) == []


# ------------------------------------------------------------ roundtrip
def test_put_get_roundtrip_and_meta(tmp_path):
    store = CacheStore(tmp_path / "render")
    files = {"frames/0001.bin": b"abc", "audio/mix.wav": b"xy"}
    out = store.put(KEY, files, {"producer": "unit-test", "note": "đ ơ ư"})

    assert out == store.key_path(KEY)
    assert store.get(KEY) == out
    assert store.has(KEY) is True
    assert (out / "frames" / "0001.bin").read_bytes() == b"abc"
    assert (out / "audio" / "mix.wav").read_bytes() == b"xy"

    meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
    assert meta["key"] == KEY
    assert meta["total_bytes"] == 5
    assert meta["files"] == {"frames/0001.bin": 3, "audio/mix.wav": 2}
    assert meta["producer"] == "unit-test"
    assert meta["note"] == "đ ơ ư"
    assert str(tmp_path) not in json.dumps(meta)


def test_missing_key_is_a_miss(tmp_path):
    store = CacheStore(tmp_path / "render")
    assert store.get(KEY) is None
    assert store.has(KEY) is False
    assert not (tmp_path / "render").exists()


def test_get_requires_matching_meta_key(tmp_path):
    store = CacheStore(tmp_path / "render")
    directory = store.key_path(KEY)
    directory.mkdir(parents=True)
    (directory / "meta.json").write_text(
        json.dumps({"key": OTHER_KEY, "files": {}, "total_bytes": 0}),
        encoding="utf-8",
    )
    assert store.get(KEY) is None
    assert store.has(KEY) is False


def test_overwrite_same_key_is_idempotent(tmp_path):
    store = CacheStore(tmp_path / "render")
    first = store.put(KEY, {"frame.bin": b"first"})
    second = store.put(KEY, {"frame.bin": b"first"}, {"producer": "again"})

    assert first == second
    assert (second / "frame.bin").read_bytes() == b"first"
    assert store.stats()["entries"] == 1


def test_put_replaces_a_corrupt_same_key_directory(tmp_path):
    store = CacheStore(tmp_path / "render")
    directory = store.key_path(KEY)
    directory.mkdir(parents=True)
    (directory / "stale.bin").write_bytes(b"old")

    out = store.put(KEY, {"fresh.bin": b"new"})
    assert out == directory
    assert not (out / "stale.bin").exists()
    assert (out / "fresh.bin").read_bytes() == b"new"
    assert store.has(KEY) is True


def test_metadata_rejects_absolute_paths_and_secrets(tmp_path):
    store = CacheStore(tmp_path / "render")
    _expect_schema(store.put, KEY, {"x": b"1"}, {"source": str(tmp_path / "a.mov")})
    _expect_schema(store.put, KEY, {"x": b"1"}, {"api_key": "sk-test"})
    _expect_schema(store.put, KEY, {"x": b"1"}, {"nested": {"token": "x"}})
    assert not store.key_path(KEY).exists()


# ------------------------------------------------------------------ stats
def test_stats_counts_only_valid_entries_and_hides_host_paths(tmp_path):
    store = CacheStore(tmp_path / "render")
    assert store.stats() == {"entries": 0, "total_bytes": 0}
    assert not (tmp_path / "render").exists()

    store.put(KEY, {"a.bin": b"12345"})
    store.put(OTHER_KEY, {"b.bin": b"123"})

    stats = store.stats()
    assert stats == {"entries": 2, "total_bytes": 8}
    assert set(stats) == {"entries", "total_bytes"}
    assert str(tmp_path) not in json.dumps(stats)


# --------------------------------------------------------------------- gc
def test_gc_removes_lru_directories_until_under_budget(tmp_path):
    store = CacheStore(tmp_path / "render")
    keys = ["1" * 64, "2" * 64, "3" * 64]
    for offset, key in enumerate(keys):
        path = store.put(key, {"seg.bin": b"x" * 10})
        _set_mtime(path, 1_000 + offset)

    result = store.gc(15)

    assert result["removed"] == sorted(keys[:2])  # oldest two
    assert result["kept"] == [keys[2]]
    assert result["freed_bytes"] == 20
    assert result["total_bytes"] == 10
    assert store.has(keys[0]) is False
    assert store.has(keys[1]) is False
    assert store.has(keys[2]) is True
    assert str(tmp_path) not in json.dumps(result)


def test_gc_honours_keep_even_over_budget(tmp_path):
    store = CacheStore(tmp_path / "render")
    keys = ["1" * 64, "2" * 64, "3" * 64]
    for offset, key in enumerate(keys):
        path = store.put(key, {"seg.bin": b"x" * 10})
        _set_mtime(path, 1_000 + offset)

    result = store.gc(0, keep=[keys[0]])

    assert result["removed"] == sorted(keys[1:])
    assert result["kept"] == [keys[0]]
    assert result["total_bytes"] == 10
    assert store.has(keys[0]) is True


def test_gc_ignores_malformed_directories(tmp_path):
    store = CacheStore(tmp_path / "render")
    valid = store.put(KEY, {"seg.bin": b"x" * 5})

    malformed = [
        store.root / "zz" / "whatever",
        store.root / "ab" / "short",
        store.root / "ab" / ("c" * 61),
        store.root / "not-a-fanout",
    ]
    for path in malformed:
        path.mkdir(parents=True, exist_ok=True)
        (path / "keep.txt").write_bytes(b"keep")

    result = store.gc(0)

    assert result["removed"] == [KEY]
    assert not valid.exists()
    for path in malformed:
        assert (path / "keep.txt").read_bytes() == b"keep"


def test_gc_never_follows_symlinks_out_of_root(tmp_path):
    store = CacheStore(tmp_path / "render")
    store.put(KEY, {"seg.bin": b"x" * 5})
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "marker.txt"
    marker.write_bytes(b"do not delete")

    link = store.root / "cd"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available on this platform")

    store.gc(0)

    assert marker.read_bytes() == b"do not delete"
    assert link.is_symlink()


def test_truncated_or_corrupt_payload_is_a_cache_miss(tmp_path):
    store = CacheStore(tmp_path / "render")
    out = store.put(KEY, {"frames/frame.bin": b"good"})
    frame = out / "frames" / "frame.bin"
    frame.write_bytes(b"evil")  # same size, different checksum
    assert store.get(KEY) is None
    frame.write_bytes(b"")
    assert store.get(KEY) is None
    assert store.put(KEY, {"frames/frame.bin": b"good"}) == out
    assert store.has(KEY)

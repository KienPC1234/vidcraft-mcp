"""Relink verifies bytes, not names (audit P3)."""

from __future__ import annotations

from pathlib import Path

from vidcraft.app.maintain import relink_project
from vidcraft.app.projects import create_project
from vidcraft.app.service import get_assets_manifest, ingest_local
from vidcraft.settings import Settings
from vidcraft.storage.store import sha256_file


def _link_project(tmp_path):
    s = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))
    p = create_project(s, "relinkhash", "square_social", media_mode="link")
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"REAL-FOOTAGE-BYTES-0123456789")
    aid = ingest_local(s, p.project_id, src, mode="link")["asset_id"]
    assert get_assets_manifest(s, p.project_id)[aid]["sha256"] == sha256_file(src)
    return s, p, src, aid


def test_same_name_same_size_wrong_bytes_is_refused(tmp_path):
    s, p, src, aid = _link_project(tmp_path)
    # Remove the real file, drop a same-name/same-size decoy elsewhere.
    real_bytes = src.read_bytes()
    src.unlink()
    other = tmp_path / "elsewhere"
    other.mkdir()
    decoy = other / "clip.mp4"
    decoy.write_bytes(b"FAKE-FOOTAGE-BYTES-0123456789"[: len(real_bytes)].ljust(
        len(real_bytes), b"x"))
    assert decoy.stat().st_size == len(real_bytes)

    rep = relink_project(s, p.project_id, [str(other)])
    assert aid in rep["still_missing"]
    assert rep.get("hash_mismatch") == [aid]
    # Manifest untouched: never point at unverified bytes.
    info = get_assets_manifest(s, p.project_id)[aid]
    assert str(decoy) not in info.get("path", "")
    assert info["sha256"] == sha256_file_bytes(real_bytes)


def test_correct_bytes_relink_and_reverify(tmp_path):
    s, p, src, aid = _link_project(tmp_path)
    real = src.read_bytes()
    src.unlink()
    moved = tmp_path / "moved"
    moved.mkdir()
    (moved / "clip.mp4").write_bytes(real)

    rep = relink_project(s, p.project_id, [str(moved)])
    assert rep["relinked"] == [aid]
    info = get_assets_manifest(s, p.project_id)[aid]
    assert Path(info["path"]).exists()
    assert sha256_file(Path(info["path"])) == info["sha256"]


def sha256_file_bytes(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()

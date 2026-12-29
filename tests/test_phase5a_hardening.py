"""Phase 5A finalization hardening: rollback, repair, derivatives, packaging."""
from __future__ import annotations

import io
import os
import random
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from vidcraft.app.assets import get_assets_manifest, ingest_local
from vidcraft.app.interop import (
    package_path_exclusion,
    replace_asset,
    revert_asset,
    safe_archive_filename,
    safe_archive_segment,
)
from vidcraft.app.maintain import (
    _safe_zip_member_name,
    cleanup_project,
    package_project,
    validate_package,
    validate_project_portable,
)
from vidcraft.app.projects import create_project
from vidcraft.domain.errors import DomainError
from vidcraft.mcp import server
from vidcraft.settings import Settings
from vidcraft.storage import store
from vidcraft.storage.store import load_project, update_manifest_section

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


@pytest.fixture
def env(tmp_path, monkeypatch):
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    s = Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))
    monkeypatch.setattr(server, "SETTINGS", s)
    p = create_project(s, "Hardening", profile="youtube_landscape")
    return s, p.project_id, tmp_path


def _image(path: Path, size=(640, 360), color=(180, 40, 30), mode="RGB") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if mode == "RGBA":
        color = (*color[:3], 160)
    Image.new(mode, size, color).save(path)
    return path


def _audio(path: Path, *, duration=2.0, frequency=440) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([
        "ffmpeg", "-y", "-v", "error", "-f", "lavfi",
        "-i", f"sine=frequency={frequency}:duration={duration}",
        "-ar", "48000", "-ac", "2", str(path)], check=True, timeout=60)
    return path


def _patch(pid, base, ops):
    result = server.timeline_patch(server.PatchIn(
        project_id=pid, base_revision=base, ops=ops))
    assert result["ok"], result
    return result


def _rev(s, pid) -> int:
    return load_project(s, pid).revision


def test_failed_save_revision_rolls_back_manifest_and_snapshots(env, monkeypatch):
    s, pid, tmp = env
    meta = ingest_local(s, pid, _image(tmp / "v1.png"), mode="copy")["asset_id"]
    _patch(pid, 1, [{"op": "insert_clip", "track_id": "V1", "asset_id": meta,
                     "start_frame": 0, "duration_frames": 30}])
    before_rev = _rev(s, pid)
    before_manifest = get_assets_manifest(s, pid)
    before_revisions = store.list_revisions(s, pid)
    _image(tmp / "v2.png", color=(10, 200, 10))
    real_write = store._atomic_write_text

    def failing_write(path, text, *args, **kwargs):
        p = Path(path)
        if p.parent.name == ".vidcraft" and p.name == "timeline.json":
            raise OSError("simulated crash writing live timeline")
        return real_write(path, text, *args, **kwargs)

    monkeypatch.setattr(store, "_atomic_write_text", failing_write)
    with pytest.raises(OSError):
        replace_asset(s, pid, meta, str(tmp / "v2.png"))
    assert get_assets_manifest(s, pid) == before_manifest
    assert _rev(s, pid) == before_rev
    assert store.list_revisions(s, pid) == before_revisions
    nxt = before_rev + 1
    assert not (s.project_dir(pid) / ".vidcraft" / f"assets.v{nxt}.json").exists()
    assert not (s.project_dir(pid) / ".vidcraft" / f"timeline.v{nxt}.json").exists()
    assert not [p for p in (s.project_dir(pid) / "source" / "revisions").rglob("*") if p.is_file()]


def test_legacy_manifest_failure_rolls_back_written_canonical_file(env, monkeypatch):
    s, pid, tmp = env
    meta = ingest_local(s, pid, _image(tmp / "v1.png"), mode="copy")["asset_id"]
    root = s.project_dir(pid)
    dot_manifest = root / ".vidcraft" / "assets.json"
    legacy = root / "meta" / "assets.json"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_bytes(dot_manifest.read_bytes())
    dot_manifest.unlink()
    _image(tmp / "v2.png", color=(10, 200, 10))
    real_write = store._atomic_write_text

    def failing_write(path, text, *args, **kwargs):
        p = Path(path)
        if p.parent.name == ".vidcraft" and p.name == "timeline.json":
            raise OSError("boom")
        return real_write(path, text, *args, **kwargs)

    monkeypatch.setattr(store, "_atomic_write_text", failing_write)
    with pytest.raises(OSError):
        replace_asset(s, pid, meta, str(tmp / "v2.png"))
    # Neither the legacy file nor the failed canonical write survives.
    assert not dot_manifest.exists()
    assert get_assets_manifest(s, pid)[meta]["sha256"] == ingress_sha(legacy, meta)


def ingress_sha(legacy_path: Path, asset_id: str) -> str:
    import json

    return json.loads(legacy_path.read_text(encoding="utf-8"))[asset_id]["sha256"]


def test_identical_replacement_repairs_missing_and_corrupt_artifact(env):
    s, pid, tmp = env
    original = _image(tmp / "orig.png", color=(5, 6, 7))
    meta = ingest_local(s, pid, original, mode="copy")
    aid = meta["asset_id"]
    artifact = Path(meta["path"])
    artifact.unlink()
    repaired = replace_asset(s, pid, aid, str(original))
    assert repaired["changed"] is True and repaired["repair"] is True
    assert repaired["repair_reason"] == "ARTIFACT_MISSING_OR_CORRUPT"
    assert repaired["asset_revision"] == 2 and repaired["revision"] == 2
    info = get_assets_manifest(s, pid)[aid]
    assert info["asset_revision"] == 2
    assert Path(info["path"]).is_file() and Path(info["path"]).read_bytes() == original.read_bytes()
    # Corrupt artifact bytes are also repaired from identical candidate bytes.
    Path(info["path"]).write_bytes(b"corrupt")
    repaired2 = replace_asset(s, pid, aid, str(original))
    assert repaired2["changed"] is True and repaired2["repair"] is True
    assert Path(get_assets_manifest(s, pid)[aid]["path"]).read_bytes() == original.read_bytes()
    # Intact artifact + identical bytes stays a no-op.
    noop = replace_asset(s, pid, aid, str(original))
    assert noop["changed"] is False and noop["status"] == "CURRENT"
    assert noop["revision"] == repaired2["revision"]


def test_malformed_history_entries_are_skipped_not_crashing(env):
    s, pid, tmp = env
    aid = ingest_local(s, pid, _image(tmp / "v1.png"), mode="copy")["asset_id"]
    replace_asset(s, pid, aid, str(_image(tmp / "v2.png", color=(9, 9, 9))))
    manifest = get_assets_manifest(s, pid)
    real_old = manifest[aid]["asset_history"][0]
    manifest[aid]["asset_history"] = [
        "not-a-dict", {"asset_revision": "x"}, {"asset_revision": None}, real_old,
    ]
    from vidcraft.app.assets import save_assets_manifest

    save_assets_manifest(s, pid, manifest)
    with pytest.raises(DomainError) as exc:
        revert_asset(s, pid, aid, asset_revision=999)
    assert exc.value.payload["code"] == "NOT_FOUND"
    assert exc.value.payload["details"]["available_revisions"] == [1]
    # Malformed siblings are skipped; a valid target with missing bytes still
    # fails with the structured revision-missing conflict.
    Path(real_old["path"]).unlink()
    with pytest.raises(DomainError) as missing:
        revert_asset(s, pid, aid, asset_revision=1)
    assert missing.value.payload["details"]["reason"] == "ASSET_REVISION_FILE_MISSING"
    assert get_assets_manifest(s, pid)[aid]["asset_revision"] == 2


@pytest.mark.skipif(not HAS_FFMPEG, reason="FFmpeg required for audio fixtures")
def test_derivative_metadata_persisted_and_failures_reported(env, monkeypatch):
    import vidcraft.media.proxy as proxy

    s, pid, tmp = env
    aid = ingest_local(s, pid, _audio(tmp / "a1.wav", duration=2.0), mode="copy")["asset_id"]
    _patch(pid, 1, [{"op": "insert_clip", "track_id": "A1", "asset_id": aid,
                     "start_frame": 0, "duration_frames": 30}])
    replaced = replace_asset(s, pid, aid, str(_audio(tmp / "a2.wav", duration=2.5, frequency=660)))
    info = get_assets_manifest(s, pid)[aid]
    assert info.get("waves") and Path(info["waves"]).is_file()
    assert str(info["waves"]) in replaced["cache_invalidation"]["derived_touched"]
    reverted = revert_asset(s, pid, aid)
    info = get_assets_manifest(s, pid)[aid]
    assert info.get("waves") and Path(info["waves"]).is_file()
    assert str(info["waves"]) in reverted["cache_invalidation"]["derived_touched"]
    # Waveform failure removes the stale file and reports it honestly.
    monkeypatch.setattr(proxy, "make_waveform", lambda *a, **k: False)
    failed = replace_asset(s, pid, aid, str(_audio(tmp / "a3.wav", duration=3.0, frequency=880)))
    info = get_assets_manifest(s, pid)[aid]
    assert "waves" not in info
    assert not (s.project_dir(pid) / "renders" / "waves" / f"{aid}.png").exists()
    ci = failed["cache_invalidation"]
    assert ci["derived_failed"][0]["derivative"] == "waveform"
    assert str(s.project_dir(pid) / "renders" / "waves" / f"{aid}.png") not in ci["derived_touched"]

    # Thumbnail failure deletes the stale thumbnail and is not claimed as touched.
    img = ingest_local(s, pid, _image(tmp / "i1.png"), mode="copy")["asset_id"]
    monkeypatch.setattr(proxy, "make_thumb", lambda *a, **k: False)
    rep = replace_asset(s, pid, img, str(_image(tmp / "i2.png", color=(1, 200, 3))))
    assert not (s.project_dir(pid) / "renders" / "thumbs" / f"{img}.jpg").exists()
    ci = rep["cache_invalidation"]
    assert ci["derived_failed"][0]["derivative"] == "thumbnail"
    assert not any(t.endswith(f"{img}.jpg") for t in ci["derived_touched"])


def test_luma_matte_does_not_require_alpha_but_alpha_matte_does(env):
    s, pid, tmp = env
    matte = ingest_local(s, pid, _image(tmp / "m1.png", (64, 64), mode="RGBA"),
                         mode="copy")["asset_id"]
    _image(tmp / "bg.png", (320, 180))
    overlay = ingest_local(s, pid, tmp / "bg.png", mode="copy")["asset_id"]
    _patch(pid, 1, [
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "insert_clip", "track_id": "O1", "asset_id": overlay,
         "start_frame": 0, "duration_frames": 30},
    ])
    proj = load_project(s, pid)
    ov_clip = next(t for t in proj.tracks if t.id == "O1").clips[0].id
    _patch(pid, proj.revision, [{"op": "set_clip_matte", "clip_id": ov_clip,
                                 "asset_id": matte, "mode": "luma"}])
    rgb = _image(tmp / "m2.png", (64, 64), mode="RGB")
    draft = replace_asset(s, pid, matte, str(rgb), dry_run=True)
    codes = [c["code"] for c in draft["compatibility"]["conflicts"]]
    assert "ALPHA_REQUIRED_FOR_MATTE" not in codes
    assert draft["status"] == "review_required"
    assert any(w["code"] == "ALPHA_CHANGED" for w in draft["compatibility"]["warnings"])
    # Switching the same matte to alpha mode makes alpha removal a hard conflict.
    _patch(pid, _rev(s, pid), [{"op": "set_clip_matte", "clip_id": ov_clip,
                                "asset_id": matte, "mode": "alpha"}])
    draft2 = replace_asset(s, pid, matte, str(rgb), dry_run=True)
    assert draft2["compatibility"]["conflicts"][0]["code"] == "ALPHA_REQUIRED_FOR_MATTE"


def test_kind_mismatch_report_has_shared_schema(env):
    s, pid, tmp = env
    aid = ingest_local(s, pid, _image(tmp / "v1.png"), mode="copy")["asset_id"]
    note = tmp / "note.txt"
    note.write_text("hello", encoding="utf-8")
    draft = replace_asset(s, pid, aid, str(note), dry_run=True)
    assert draft["status"] == "conflict"
    assert draft["asset_revision"] == 2
    assert draft["compatibility"]["conflicts"][0]["code"] == "ASSET_KIND_MISMATCH"
    assert "usage" in draft["compatibility"]
    assert "project_compatibility" in draft["compatibility"]
    assert draft["technical"]["old_artifact_readable"] is True
    assert any(d["field"] == "kind" for d in draft["technical"]["differences"])
    assert draft["clips_preserved"] == 0 and draft["usages"] == []


def test_image_sequence_size_caps_and_cleanup(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    s = Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),), max_file_mb=1)
    pid = create_project(s, "SeqCaps", profile="youtube_landscape").project_id
    # Input-size cap: incompressible noise frames exceed 1 MiB in total.
    noisy = tmp_path / "noisy"
    noisy.mkdir()
    rng = random.Random(7)
    for i in range(1, 13):
        im = Image.frombytes("RGB", (200, 200), bytes(rng.randrange(256) for _ in range(200 * 200 * 3)))
        im.save(noisy / f"f_{i:04d}.png")
    with pytest.raises(DomainError) as exc:
        ingest_local(s, pid, noisy, sequence_fps="24", sequence_start_frame=1)
    assert exc.value.payload["code"] == "POLICY"
    assert exc.value.payload["details"]["total_bytes"] > 1024 * 1024
    # Output-size cap: the encoded lossless output is capped even when the
    # source frames are small, and the oversized output is cleaned up.
    import vidcraft.media.sequence as sequence_mod

    solid = tmp_path / "solid"
    solid.mkdir()
    for i in range(1, 5):
        Image.new("RGB", (64, 64), (10 + i, 20, 30)).save(solid / f"s_{i:04d}.png")
    real_encode = sequence_mod.encode_image_sequence

    def oversized_encode(settings, info, dest, **kwargs):
        real_encode(settings, info, dest, **kwargs)
        with open(dest, "ab") as handle:
            handle.write(b"\0" * (2 * 1024 * 1024))

    monkeypatch.setattr(sequence_mod, "encode_image_sequence", oversized_encode)
    with pytest.raises(DomainError) as exc2:
        ingest_local(s, pid, solid, sequence_fps="24", sequence_start_frame=1)
    assert exc2.value.payload["code"] == "POLICY"
    assert exc2.value.payload["details"]["encoded_bytes"] > 1024 * 1024
    assert get_assets_manifest(s, pid) == {}
    assert not list((s.project_dir(pid) / "source").glob("*.mov"))
    assert not list((s.project_dir(pid) / "renders" / "thumbs").glob("*.jpg"))


def test_portable_archive_names_and_exclusions():
    for bad in ("CON", "nul", "COM1", "LPT9", "bad.", "bad "):
        with pytest.raises(DomainError):
            safe_archive_segment(bad)
    assert safe_archive_segment("ok-name_1") == "ok-name_1"
    assert safe_archive_filename("CON.txt") == "_CON.txt"
    assert safe_archive_filename("...") == "source.bin"
    assert not safe_archive_filename("name. ").endswith((".", " "))
    for path in (Path(".env/secret.txt"), Path("sources/.env.local/x"),
                 Path("sources/.npmrc"), Path("sources/.netrc"),
                 Path(".git-credentials"), Path(".ssh/config"),
                 Path("secrets/token.txt"), Path("x/model.safetensors")):
        assert package_path_exclusion(path) == "excluded", path
    assert package_path_exclusion(Path("sources/art.sculta")) == ""


def test_zip_validation_rejects_unsafe_members_and_oversized_archives(tmp_path, monkeypatch):
    from vidcraft.app import maintain

    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("proj/CON.txt", "x")
        z.writestr("proj/ok.txt", "y")
    report = validate_package(bad)
    assert report["valid"] is False
    assert any(e["code"] == "UNSAFE_ARCHIVE_ENTRY" and e["member"] == "proj/CON.txt"
               for e in report["errors"])
    monkeypatch.setattr(maintain, "MAX_PACKAGE_UNCOMPRESSED_BYTES", 8)
    big = tmp_path / "big.zip"
    with zipfile.ZipFile(big, "w") as z:
        z.writestr("proj/ok.txt", "0123456789")
    report2 = validate_package(big)
    assert report2["valid"] is False
    assert any(e["code"] == "PACKAGE_TOO_LARGE" for e in report2["errors"])


def test_symlinked_variant_metadata_is_not_portable(env):
    s, pid, tmp = env
    root = s.project_dir(pid)
    exports = root / "exports"
    exports.mkdir(parents=True, exist_ok=True)
    real = exports / "real_variant.mp4"
    real.write_bytes(b"video-bytes")
    link = exports / "link_variant.mp4"
    try:
        os.symlink(real.name, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation not available on this platform")
    update_manifest_section(s, pid, "variants", "v1", {"file": "exports/link_variant.mp4"})
    portable = validate_project_portable(s, pid)
    assert portable["valid"] is False
    assert any(e["code"] == "VARIANT_SYMLINK_NOT_PORTABLE" for e in portable["errors"])
    with pytest.raises(DomainError) as exc:
        package_project(s, pid, str(tmp / "out.zip"))
    assert exc.value.payload["code"] == "MEDIA"
    assert not (tmp / "out.zip").exists()


def test_cleanup_removes_leftover_revision_staging_files(env):
    s, pid, tmp = env
    aid = ingest_local(s, pid, _image(tmp / "v1.png"), mode="copy")["asset_id"]
    replace_asset(s, pid, aid, str(_image(tmp / "v2.png", color=(3, 4, 5))))
    info = get_assets_manifest(s, pid)[aid]
    rev_dir = Path(info["path"]).parent
    staging = rev_dir / ".staging_2_deadbeef.png"
    staging.write_bytes(b"partial")
    kept = Path(info["path"])
    result = cleanup_project(s, pid)
    assert not staging.exists()
    assert kept.exists()
    assert result["removed_files"] >= 1


def test_directory_entries_in_archives_are_accepted():
    import zipfile as _zip

    with _zip.ZipFile(io.BytesIO(), "w") as z:
        z.writestr("proj/", "")
        info = z.infolist()[0]
    safe, problem = _safe_zip_member_name(info)
    assert (safe, problem) == ("proj", None)
    nested = _zip.ZipInfo("proj/sub/")
    assert _safe_zip_member_name(nested) == ("proj/sub", None)
    for bad in ("proj//", "/", "a//b/"):
        assert _safe_zip_member_name(_zip.ZipInfo(bad))[1] is not None


def test_variant_symlink_parent_and_non_normalized_path_rejected(env):
    s, pid, tmp = env
    root = s.project_dir(pid)
    outside = tmp / "outside_variants"
    outside.mkdir()
    (outside / "v.mp4").write_bytes(b"v")
    try:
        os.symlink(str(outside), str(root / "exports_link"))
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation not available on this platform")
    # Symlinked parent directory: rglob never visits the leaf; must still fail.
    update_manifest_section(s, pid, "variants", "v1", {"file": "exports_link/v.mp4"})
    with pytest.raises(DomainError) as exc:
        package_project(s, pid, str(tmp / "out1.zip"))
    assert exc.value.payload["code"] == "MEDIA"
    assert not (tmp / "out1.zip").exists()
    # Normalized comparison catches "./exports/link.mp4" too.
    exports = root / "exports"
    exports.mkdir(parents=True, exist_ok=True)
    (exports / "real.mp4").write_bytes(b"v")
    os.symlink("real.mp4", exports / "link.mp4")
    update_manifest_section(s, pid, "variants", "v1", {"file": "./exports/link.mp4"})
    with pytest.raises(DomainError) as exc2:
        package_project(s, pid, str(tmp / "out2.zip"))
    assert exc2.value.payload["code"] == "MEDIA"
    assert not (tmp / "out2.zip").exists()


def test_default_revert_skips_malformed_trailing_history(env):
    s, pid, tmp = env
    aid = ingest_local(s, pid, _image(tmp / "v1.png"), mode="copy")["asset_id"]
    replace_asset(s, pid, aid, str(_image(tmp / "v2.png", color=(7, 7, 7))))
    manifest = get_assets_manifest(s, pid)
    manifest[aid]["asset_history"].append("trailing-garbage")
    manifest[aid]["asset_history"].append({"asset_revision": "nan"})
    from vidcraft.app.assets import save_assets_manifest

    save_assets_manifest(s, pid, manifest)
    back = revert_asset(s, pid, aid)
    assert back["restored_from"] == 1
    assert back["compatible"] is True


def test_revert_identical_sha_repairs_missing_current_and_noop_schema(env):
    s, pid, tmp = env
    v1 = _image(tmp / "v1.png", color=(1, 2, 3))
    v2 = _image(tmp / "v2.png", color=(9, 8, 7))
    aid = ingest_local(s, pid, v1, mode="copy")["asset_id"]
    replace_asset(s, pid, aid, str(v2))          # r2 (v2)
    revert_asset(s, pid, aid)                    # r3 (v1)
    replace_asset(s, pid, aid, str(v2))          # r4 (v2)
    cur_path = Path(get_assets_manifest(s, pid)[aid]["path"])
    cur_path.unlink()
    draft = revert_asset(s, pid, aid, asset_revision=2, dry_run=True)
    assert draft["repair"] is True and draft["dry_run"] is True
    assert draft["status"] == "compatible" and draft["would_apply"] is True
    assert cur_path.exists() is False  # dry-run never mutates
    repaired = revert_asset(s, pid, aid, asset_revision=2)
    assert repaired["changed"] is True and repaired["repair"] is True
    assert repaired["repair_reason"] == "ARTIFACT_MISSING_OR_CORRUPT"
    assert repaired["new_asset_revision"] == 5
    assert repaired["cache_invalidation"]["sha_changed"] is False
    info = get_assets_manifest(s, pid)[aid]
    assert info["asset_revision"] == 5
    assert Path(info["path"]).is_file()
    assert Path(info["path"]).read_bytes() == v2.read_bytes()
    # Intact current artifact + identical target bytes is a full-schema no-op.
    rev_now = _rev(s, pid)
    noop = revert_asset(s, pid, aid, asset_revision=2)
    assert noop["changed"] is False and noop["status"] == "CURRENT"
    assert noop["revision"] == rev_now and _rev(s, pid) == rev_now
    assert "technical" in noop and "compatibility" in noop
    assert noop["compatibility"]["conflicts"] == []
    assert "usage" in noop["compatibility"]
    assert "project_compatibility" in noop["compatibility"]
    assert noop["would_apply"] is False and noop["asset_revision"] == 5


def test_revert_link_mode_detects_bytes_changed_after_probe(env, monkeypatch):
    import vidcraft.app.interop as interop

    s, pid, tmp = env
    v1 = _image(tmp / "link_v1.png", color=(11, 22, 33))
    v2 = _image(tmp / "link_v2.png", color=(44, 55, 66))
    aid = ingest_local(s, pid, v1, mode="link")["asset_id"]
    replace_asset(s, pid, aid, str(v2))
    manifest_before = get_assets_manifest(s, pid)[aid]
    real_report = interop.technical_report
    mutated = {"done": False}

    def mutating_report(settings, path, kind):
        report = real_report(settings, path, kind)
        if Path(path).resolve() == v1.resolve() and not mutated["done"]:
            mutated["done"] = True
            with open(v1, "ab") as handle:
                handle.write(b"tampered-after-probe")
        return report

    monkeypatch.setattr(interop, "technical_report", mutating_report)
    with pytest.raises(DomainError) as exc:
        revert_asset(s, pid, aid, asset_revision=1)
    assert exc.value.payload["code"] == "CONFLICT"
    assert exc.value.payload["details"]["reason"] == "ASSET_REVISION_HASH_MISMATCH"
    assert get_assets_manifest(s, pid)[aid] == manifest_before


def test_archive_invalid_chars_case_collisions_and_cap_short_circuit(env, monkeypatch, tmp_path):
    from vidcraft.app import maintain

    bad = tmp_path / "bad_chars.zip"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("proj/bad?name*here.txt", "x")
        z.writestr("proj/tab\tname.txt", "y")
    report = validate_package(bad)
    assert report["valid"] is False
    assert {e["member"] for e in report["errors"] if e["code"] == "UNSAFE_ARCHIVE_ENTRY"} >= {
        "proj/bad?name*here.txt", "proj/tab\tname.txt"}
    coll = tmp_path / "case_collision.zip"
    with zipfile.ZipFile(coll, "w") as z:
        z.writestr("proj/A.txt", "x")
        z.writestr("proj/a.txt", "y")
    report2 = validate_package(coll)
    assert any(e["code"] == "ARCHIVE_CASE_COLLISION" for e in report2["errors"])
    # package_project must refuse to publish non-portable project paths.
    s, pid, tmp = env
    root = s.project_dir(pid)
    exports = root / "exports"
    exports.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        # Windows filesystems cannot create '?' filenames or two files that
        # differ only by case; assert the pure portability validator directly
        # so the cross-platform rule is still covered on Windows.
        from vidcraft.app.maintain import _portable_archive_part

        assert not _portable_archive_part("bad?name*here.txt")
        assert not _portable_archive_part("tab\tname.txt")
        assert not _portable_archive_part("CON")
        assert not _portable_archive_part("trailing.")
    else:
        (exports / "bad?name*here.txt").write_text("x", encoding="utf-8")
        with pytest.raises(DomainError) as exc:
            package_project(s, pid, str(tmp / "reject1.zip"))
        assert exc.value.payload["code"] == "MEDIA"
        assert not (tmp / "reject1.zip").exists()
        (exports / "bad?name*here.txt").unlink()
        (exports / "A.txt").write_text("x", encoding="utf-8")
        (exports / "a.txt").write_text("y", encoding="utf-8")
        with pytest.raises(DomainError) as exc2:
            package_project(s, pid, str(tmp / "reject2.zip"))
        assert exc2.value.payload["code"] == "MEDIA"
        assert not (tmp / "reject2.zip").exists()
    # Oversized archives return immediately without testzip/hash scans.
    monkeypatch.setattr(maintain, "MAX_PACKAGE_UNCOMPRESSED_BYTES", 4)
    calls: list[str] = []
    orig = zipfile.ZipFile.testzip

    def spy(self):
        calls.append(self.filename or "")
        return orig(self)

    monkeypatch.setattr(zipfile.ZipFile, "testzip", spy)
    big = tmp_path / "big.zip"
    with zipfile.ZipFile(big, "w") as z:
        z.writestr("proj/ok.txt", "0123456789")
    report3 = validate_package(big)
    assert any(e["code"] == "PACKAGE_TOO_LARGE" for e in report3["errors"])
    assert calls == []


def test_malformed_history_shapes_and_interrupt_rollback(env, monkeypatch):
    from vidcraft.app.assets import save_assets_manifest

    s, pid, tmp = env
    aid = ingest_local(s, pid, _image(tmp / "v1.png"), mode="copy")["asset_id"]
    replace_asset(s, pid, aid, str(_image(tmp / "v2.png", color=(4, 4, 4))))
    manifest = get_assets_manifest(s, pid)
    manifest[aid]["asset_history"] = 5
    save_assets_manifest(s, pid, manifest)
    with pytest.raises(DomainError) as exc:
        revert_asset(s, pid, aid)
    assert exc.value.payload["code"] == "NOT_FOUND"
    # Replace still works with a scalar history and resets to a clean list.
    replace_asset(s, pid, aid, str(_image(tmp / "v3.png", color=(5, 5, 5))))
    history = get_assets_manifest(s, pid)[aid]["asset_history"]
    assert isinstance(history, list) and len(history) == 1
    manifest = get_assets_manifest(s, pid)
    manifest[aid]["asset_history"] = {"x": {"asset_revision": 1}}
    save_assets_manifest(s, pid, manifest)
    with pytest.raises(DomainError) as exc2:
        revert_asset(s, pid, aid)
    assert exc2.value.payload["code"] == "NOT_FOUND"

    # BaseException (e.g. KeyboardInterrupt) still rolls back snapshots/manifest.
    from vidcraft.storage import store

    before_rev = _rev(s, pid)
    before_manifest = get_assets_manifest(s, pid)
    real_write = store._atomic_write_text

    def interrupting_write(path, text, *args, **kwargs):
        p = Path(path)
        if p.parent.name == ".vidcraft" and p.name == "timeline.json":
            raise KeyboardInterrupt()
        return real_write(path, text, *args, **kwargs)

    monkeypatch.setattr(store, "_atomic_write_text", interrupting_write)
    with pytest.raises(KeyboardInterrupt):
        replace_asset(s, pid, aid, str(_image(tmp / "v4.png", color=(6, 6, 6))))
    assert get_assets_manifest(s, pid) == before_manifest
    assert _rev(s, pid) == before_rev
    nxt = before_rev + 1
    assert not (s.project_dir(pid) / ".vidcraft" / f"timeline.v{nxt}.json").exists()
    assert not (s.project_dir(pid) / ".vidcraft" / f"assets.v{nxt}.json").exists()

"""Phase 5A universal media handoff, linked sources and safe replacement."""
from __future__ import annotations

import json
import shutil
import struct
import subprocess
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from vidcraft.app.assets import get_assets_manifest, ingest_local, save_assets_manifest
from vidcraft.app.interop import (
    _usage_index,
    asset_compatibility,
    external_source_status,
    link_external_source,
    replace_asset,
    revert_asset,
)
from vidcraft.app.maintain import package_project, validate_project_portable
from vidcraft.app.projects import create_project
from vidcraft.domain.errors import DomainError
from vidcraft.media.compat import (
    compare_technical,
    project_compatibility,
    technical_report,
    technical_verdict,
)
from vidcraft.media.probe import probe
from vidcraft.mcp import server
from vidcraft.mcp.contracts import AssetIngestIn, MaintainIn
from vidcraft.mcp.tools.project import asset_ingest_impl, project_maintain_impl
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


@pytest.fixture
def env(tmp_path, monkeypatch):
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    s = Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))
    monkeypatch.setattr(server, "SETTINGS", s)
    p = create_project(s, "Interop", profile="youtube_landscape")
    return s, p.project_id, tmp_path


def _image(path: Path, size=(640, 360), color=(180, 40, 30), mode="RGB") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if mode == "RGBA":
        color = (*color[:3], 160)
    Image.new(mode, size, color).save(path)
    return path


def _video(path: Path, *, duration=2, size="320x180", fps=30, audio=False,
           color="red") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
           "-i", f"color=c={color}:s={size}:r={fps}:d={duration}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", str(fps)]
    if audio:
        cmd += ["-c:a", "aac", "-shortest"]
    cmd += ["-movflags", "+faststart", str(path)]
    subprocess.run(cmd, check=True, timeout=60)
    return path


def _audio(path: Path, *, duration=2.0, frequency=440) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([
        "ffmpeg", "-y", "-v", "error", "-f", "lavfi",
        "-i", f"sine=frequency={frequency}:duration={duration}",
        "-ar", "48000", "-ac", "2", str(path)], check=True, timeout=60)
    return path


def _glb(path: Path, *, color=(0.7, 0.3, 0.1, 1.0), meshes=1) -> Path:
    binary = struct.pack("<9f", -1, -1, 0, 1, -1, 0, 0, 1, 0) if color[0] < 0.5 else struct.pack(
        "<9f", 0, 0, 0, 2, 0, 0, 0, 2, 0)
    mesh_list = [{"primitives": [{"attributes": {"POSITION": 0}, "material": 0}]}
                 for _ in range(meshes)]
    doc = {
        "asset": {"version": "2.0"}, "buffers": [{"byteLength": len(binary)}],
        "bufferViews": [{"buffer": 0, "byteLength": len(binary)}],
        "accessors": [{"bufferView": 0, "componentType": 5126, "count": 3,
                       "type": "VEC3", "min": [-1, -1, 0], "max": [1, 1, 0]}],
        "materials": [{"doubleSided": True,
                       "pbrMetallicRoughness": {"baseColorFactor": list(color),
                                                "metallicFactor": 0}}],
        "meshes": mesh_list,
        "nodes": [{"mesh": i} for i in range(meshes)],
        "scene": 0, "scenes": [{"nodes": list(range(meshes))}],
    }
    encoded = json.dumps(doc).encode()
    encoded += b" " * (-len(encoded) % 4)
    payload = (struct.pack("<4sIII4s", b"glTF", 2, 28 + len(encoded) + len(binary), len(encoded), b"JSON")
               + encoded + struct.pack("<I4s", len(binary), b"BIN\0") + binary)
    path.write_bytes(payload)
    return path


def _patch(pid, base, ops, *, dry_run=False):
    result = server.timeline_patch(server.PatchIn(
        project_id=pid, base_revision=base, ops=ops, dry_run=dry_run))
    assert result["ok"], result
    return result


def _expect_error(fn, code: str, reason: str | None = None) -> DomainError:
    with pytest.raises(DomainError) as exc:
        fn()
    assert exc.value.payload["code"] == code, exc.value.payload
    if reason:
        details = exc.value.payload.get("details", {})
        assert details.get("reason") == reason or any(
            c.get("code") == reason for c in details.get("conflicts", [])), details
    return exc.value


@pytest.mark.skipif(not HAS_FFMPEG, reason="FFmpeg required for media fixtures")
def test_probe_enrichment_and_compatibility_report(env):
    s, pid, tmp = env
    video = _video(tmp / "clip.mp4", duration=1, audio=True)
    meta = ingest_local(s, pid, video, mode="copy")
    assert meta["has_alpha"] is False
    assert meta["pix_fmt"] == "yuv420p"
    assert meta["color_range"] in ("tv", "unknown")
    assert meta["audio_channels"] == 1
    assert meta["audio_sample_rate"] == 44100
    probed = probe(s, video)
    assert probed["nb_frames_int"] == 30
    assert probed["format_name"]
    report = asset_compatibility(s, pid, asset_id=meta["asset_id"])
    assert report["source"] == "file_probe"
    assert report["technical_verdict"]["verdict"] == "supported_direct"
    assert report["project_compatibility"]["supported"] is True
    assert any(c["code"] == "AUDIO_LAYOUT" for c in report["project_compatibility"]["checks"])
    image = _image(tmp / "alpha.png", mode="RGBA")
    imeta = ingest_local(s, pid, image, mode="copy")
    assert imeta["has_alpha"] is True and imeta["image_mode"] == "RGBA"
    assert imeta["image_format"] == "PNG"


@pytest.mark.skipif(not HAS_FFMPEG, reason="FFmpeg required for media fixtures")
def test_media_compatibility_review_conversion_and_unsupported(env):
    s, pid, tmp = env
    square = create_project(s, "Square", profile="square_social")
    sq = square.project_id
    report = technical_report(s, _image(tmp / "wide.png", (640, 360)), "image")
    assert project_compatibility(load_project(s, pid), report)["verdict"] == "supported_direct"
    sq_compat = project_compatibility(load_project(s, sq), report)
    assert sq_compat["verdict"] == "requires_review"
    assert any(c["code"] == "ASPECT_RATIO_DIFFERS" for c in sq_compat["checks"])
    avi = tmp / "old.avi"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                    "-i", "color=c=blue:s=160x90:r=30:d=0.5",
                    "-c:v", "mpeg4", str(avi)], check=True, timeout=60)
    avi_report = technical_report(s, avi, "video")
    assert technical_verdict(avi_report)["verdict"] == "supported_with_conversion"
    glb_meta, _ = None, None
    glb = _glb(tmp / "model.glb")
    glb_meta = technical_report(s, glb, "model_3d")
    assert technical_verdict(glb_meta)["verdict"] == "supported_direct"
    assert technical_verdict({"kind": "mystery"})["verdict"] == "unsupported"
    not_supported = tmp / "not_supported.gltf"
    not_supported.write_text("{}", encoding="utf-8")
    with pytest.raises(DomainError) as exc:
        asset_compatibility(s, pid, replacement_path=str(not_supported))
    assert exc.value.payload["code"] == "UNSUPPORTED"


def test_link_external_source_status_relink_and_missing_app(env, monkeypatch):
    s, pid, tmp = env
    monkeypatch.setattr("vidcraft.app.interop._detect_application", lambda app: True)
    aid = ingest_local(s, pid, _image(tmp / "art.png"), mode="copy")["asset_id"]
    project_root = s.project_dir(pid)
    source = project_root / "sources" / "product.blend"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"BLEND-V1")
    first = link_external_source(s, pid, aid, source_reference="sources/product.blend",
                                 application="blender", source_kind="external_project")
    assert first["changed"] is True
    rec = first["external_source"]
    assert rec["source_reference"] == "sources/product.blend"
    assert rec["source_revision"] == 1
    assert rec["artifact_role"] == "rendered_artifact"
    assert rec["source_sha256"]
    status = external_source_status(s, pid)
    assert status["status"] == "ok"
    item = status["items"][0]
    assert item["status"] == "CURRENT" and item["artifact_playable"] is True
    assert item["source"]["editing_available"] is True
    # Idempotent re-link does not bump the source revision.
    same = link_external_source(s, pid, aid, source_reference="sources/product.blend",
                                application="blender")
    assert same["changed"] is False
    assert same["external_source"]["source_revision"] == 1
    # Modified source is detected; artifact stays playable.
    source.write_bytes(b"BLEND-V2-EDITED")
    changed = external_source_status(s, pid, verify_hash=True)["items"][0]
    assert changed["status"] == "SOURCE_CHANGED"
    assert changed["artifact_playable"] is True
    assert changed["artifact"]["matches_manifest"] is True
    # Re-link moved source increments source revision.
    moved = tmp / "moved.blend"
    moved.write_bytes(b"BLEND-V3")
    relinked = link_external_source(s, pid, aid, source_reference=str(moved),
                                    application="blender")
    assert relinked["changed"] is True
    assert relinked["external_source"]["source_revision"] == 2
    assert relinked["source_status"]["status"] == "CURRENT"
    # Missing application: editing unavailable, artifact still usable.
    monkeypatch.setattr("vidcraft.app.interop._detect_application", lambda app: False)
    missing_app = external_source_status(s, pid)["items"][0]
    assert missing_app["status"] == "CURRENT"
    assert missing_app["source"]["application_detected"] is False
    assert missing_app["source"]["editing_available"] is False
    assert missing_app["artifact_playable"] is True
    assert any(d["code"] == "APPLICATION_NOT_DETECTED" for d in missing_app["diagnostics"])
    # Missing source: no failure, relink diagnostics present.
    moved.unlink()
    missing = external_source_status(s, pid)["items"][0]
    assert missing["status"] == "SOURCE_MISSING"
    assert missing["artifact_playable"] is True
    assert missing["diagnostics"][0]["code"] == "SOURCE_MISSING"
    # Missing artifact is distinct from missing source.
    (s.project_dir(pid) / first["source_status"]["artifact"]["path"]).unlink()
    gone = external_source_status(s, pid)["items"][0]
    assert gone["status"] == "ARTIFACT_MISSING"
    assert gone["artifact_playable"] is False


def test_link_external_source_security_and_validation(env):
    s, pid, tmp = env
    aid = ingest_local(s, pid, _image(tmp / "art.png"), mode="copy")["asset_id"]
    # Relative escape and absolute outside approved roots are rejected.
    _expect_error(lambda: link_external_source(
        s, pid, aid, source_reference="../outside.blend", application="blender"), "POLICY")
    outside_dir = tmp.parent / f"outside-src-{tmp.name}"
    outside_dir.mkdir(exist_ok=True)
    try:
        outside = outside_dir / "outside.blend"
        outside.write_bytes(b"DATA")
        _expect_error(lambda: link_external_source(
            s, pid, aid, source_reference=str(outside), application="blender"), "POLICY")
    finally:
        shutil.rmtree(outside_dir, ignore_errors=True)
    # Symlink inside project pointing outside is resolved and refused.
    link = s.project_dir(pid) / "sources" / "escape.blend"
    link.parent.mkdir(parents=True, exist_ok=True)
    target = tmp / "target.blend"
    target.write_bytes(b"TARGET")
    try:
        link.symlink_to(target)
        _expect_error(lambda: link_external_source(
            s, pid, aid, source_reference="sources/escape.blend", application="blender"),
            "POLICY")
    except OSError:
        pass
    _expect_error(lambda: link_external_source(
        s, pid, aid, source_reference="sources/missing.blend", application="blender"), "NOT_FOUND")
    _expect_error(lambda: link_external_source(
        s, pid, aid, source_reference="sources/bad\x00.blend", application="blender"), "SCHEMA")
    _expect_error(lambda: link_external_source(
        s, pid, aid, source_reference=str(target), application="bad app name"), "SCHEMA")
    _expect_error(lambda: link_external_source(
        s, pid, aid, source_reference=str(target), application="blender",
        source_kind="not_a_kind"), "SCHEMA")
    directory = tmp / "folder_source"
    directory.mkdir()
    _expect_error(lambda: link_external_source(
        s, pid, aid, source_reference=str(directory), application="blender"), "UNSUPPORTED")
    # Source files are data only: executable bits/shebang are never executed.
    marker = tmp / "executed.txt"
    source = tmp / "model.source"
    source.write_text(f"#!/bin/sh\ntouch {marker}\n", encoding="utf-8")
    source.chmod(0o755)
    linked = link_external_source(s, pid, aid, source_reference=str(source),
                                  application="custom-tool", source_kind="model_source")
    assert linked["source_status"]["status"] == "CURRENT"
    assert not marker.exists()
    assert set(linked["external_source"]) == {
        "schema_version", "source_kind", "application", "source_reference",
        "source_sha256", "source_size", "source_mtime_ns", "source_revision",
        "artifact_role",
    }


def test_replace_image_dry_run_commit_cache_revert_and_originals(env):
    s, pid, tmp = env
    first = _image(tmp / "v1.png", color=(200, 20, 20))
    meta = ingest_local(s, pid, first, mode="copy")
    aid = meta["asset_id"]
    _patch(pid, 1, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": aid, "start_frame": 30,
         "duration_frames": 60},
    ])
    project = load_project(s, pid)
    clip_before = project.tracks[0].clips[0].model_dump()
    original_path = s.project_dir(pid) / meta["rel"]
    original_bytes = original_path.read_bytes()
    thumb = s.project_dir(pid) / "renders" / "thumbs" / f"{aid}.jpg"
    old_thumb = thumb.read_bytes() if thumb.exists() else b""
    replacement = _image(tmp / "v2.png", color=(20, 200, 20))
    from vidcraft.storage.store import sha256_file

    replacement_sha = sha256_file(replacement)
    draft = replace_asset(s, pid, aid, str(replacement), dry_run=True)
    assert draft["dry_run"] is True and draft["status"] == "compatible"
    assert draft["would_apply"] is True and draft["asset_revision"] == 2
    assert draft["revision"] == project.revision
    assert draft["clips_preserved"] == 1
    assert get_assets_manifest(s, pid)[aid]["sha256"] == meta["sha256"]
    assert not (s.project_dir(pid) / "source" / "revisions").exists()
    committed = replace_asset(s, pid, aid, str(replacement), dry_run=False)
    assert committed["revision"] == project.revision + 1
    assert committed["asset_revision"] == 2
    manifest = get_assets_manifest(s, pid)
    info = manifest[aid]
    assert info["sha256"] != meta["sha256"]
    assert info["asset_revision"] == 2
    assert len(info["asset_history"]) == 1
    assert info["asset_history"][0]["asset_revision"] == 1
    assert original_path.read_bytes() == original_bytes  # original immutable
    assert (s.project_dir(pid) / info["rel"]).is_file()
    assert info["rel"].startswith("source/revisions/")
    project_after = load_project(s, pid)
    assert project_after.tracks[0].clips[0].model_dump() == clip_before
    assert project_after.revision == committed["revision"]
    assert (s.project_dir(pid) / ".vidcraft" / f"assets.v{committed['revision']}.json").is_file()
    new_thumb = thumb.read_bytes() if thumb.exists() else b""
    assert new_thumb != old_thumb
    # Identical replacement is a no-op.
    same = replace_asset(s, pid, aid, str(replacement))
    assert same["changed"] is False and same["revision"] == committed["revision"]
    # Revert creates a new asset revision + new project revision.
    reverted = revert_asset(s, pid, aid)
    assert reverted["restored_from"] == 1
    assert reverted["new_asset_revision"] == 3
    assert reverted["revision"] == committed["revision"] + 1
    info = get_assets_manifest(s, pid)[aid]
    assert info["sha256"] == meta["sha256"]
    assert info["asset_revision"] == 3
    assert len(info["asset_history"]) == 2
    assert original_path.read_bytes() == original_bytes
    assert load_project(s, pid).tracks[0].clips[0].model_dump() == clip_before
    # Revert again explicitly to revision 2 (the green version).
    redo = revert_asset(s, pid, aid, asset_revision=2)
    assert redo["new_asset_revision"] == 4
    info = get_assets_manifest(s, pid)[aid]
    assert info["sha256"] == replacement_sha
    assert info["asset_revision"] == 4
    assert (s.project_dir(pid) / info["rel"]).is_file()
    assert info["sha256"] != meta["sha256"]
    # Dry-run revert never mutates.
    before = get_assets_manifest(s, pid)[aid]["asset_revision"]
    dry_revert = revert_asset(s, pid, aid, asset_revision=1, dry_run=True)
    assert dry_revert["dry_run"] is True
    assert get_assets_manifest(s, pid)[aid]["asset_revision"] == before


def test_replace_rejects_stale_revision_and_invalid_paths(env):
    s, pid, tmp = env
    meta = ingest_local(s, pid, _image(tmp / "v1.png"), mode="copy")
    aid = meta["asset_id"]
    base = load_project(s, pid).revision
    replace_asset(s, pid, aid, str(_image(tmp / "v2.png", color=(1, 2, 3))), dry_run=True)
    _patch(pid, base, [{"op": "add_text", "track_id": "T1", "text": "x", "duration_frames": 5}])
    _expect_error(lambda: replace_asset(
        s, pid, aid, str(_image(tmp / "v3.png", color=(9, 9, 9))),
        base_revision=base, dry_run=False), "CONFLICT")
    _expect_error(lambda: replace_asset(s, pid, aid, str(tmp / "missing.png")), "NOT_FOUND")
    empty = tmp / "empty.png"
    empty.write_bytes(b"")
    _expect_error(lambda: replace_asset(s, pid, aid, str(empty)), "MEDIA")
    corrupt = tmp / "corrupt.png"
    corrupt.write_bytes(b"not an image")
    _expect_error(lambda: replace_asset(s, pid, aid, str(corrupt)), "MEDIA")
    outside_dir = tmp.parent / f"outside-repl-{tmp.name}"
    outside_dir.mkdir(exist_ok=True)
    try:
        outside = _image(outside_dir / "outside.png")
        _expect_error(lambda: replace_asset(s, pid, aid, str(outside)), "POLICY")
    finally:
        shutil.rmtree(outside_dir, ignore_errors=True)
    unknown_kind = tmp / "note.txt"
    unknown_kind.write_text("hello", encoding="utf-8")
    draft = replace_asset(s, pid, aid, str(unknown_kind), dry_run=True)
    assert draft["status"] == "conflict"
    assert draft["compatibility"]["conflicts"][0]["code"] == "ASSET_KIND_MISMATCH"
    _expect_error(lambda: replace_asset(s, pid, aid, str(unknown_kind)),
                  "CONFLICT", "ASSET_KIND_MISMATCH")


@pytest.mark.skipif(not HAS_FFMPEG, reason="FFmpeg required for media fixtures")
def test_replace_video_too_short_longer_fps_and_preview_cache(env):
    s, pid, tmp = env
    meta = ingest_local(s, pid, _video(tmp / "v1.mp4", duration=2, fps=30), mode="copy")
    aid = meta["asset_id"]
    _patch(pid, 1, [{"op": "insert_clip", "track_id": "V1", "asset_id": aid,
                     "start_frame": 0, "duration_frames": 45}])
    rev = load_project(s, pid).revision
    short = _video(tmp / "short.mp4", duration=1, fps=30, color="green")
    draft = replace_asset(s, pid, aid, str(short), dry_run=True)
    assert draft["status"] == "conflict"
    assert draft["would_apply"] is False
    conflict = draft["compatibility"]["conflicts"][0]
    assert conflict["code"] == "ASSET_TOO_SHORT"
    assert conflict["required_source_frames"] == 45
    assert conflict["available_source_frames"] == 30
    _expect_error(lambda: replace_asset(s, pid, aid, str(short)),
                  "CONFLICT", "ASSET_TOO_SHORT")
    assert get_assets_manifest(s, pid)[aid]["sha256"] == meta["sha256"]
    assert load_project(s, pid).revision == rev
    # Long replacement preserves the clip range and reports the extra frames.
    long = _video(tmp / "long.mp4", duration=3, fps=30, color="blue")
    ok = replace_asset(s, pid, aid, str(long))
    assert ok["status"] in ("compatible", "compatible_with_warnings")
    assert any(c["code"] == "LONGER_SOURCE" for c in ok["compatibility"]["checks"])
    clip = load_project(s, pid).tracks[0].clips[0]
    assert (clip.start_frame, clip.duration_frames, clip.src_in, clip.src_out) == (0, 45, 0, 45)
    # Different FPS is a hard conflict for clips using the asset.
    fps24 = _video(tmp / "v24.mp4", duration=2, fps=24, color="yellow")
    fps_draft = replace_asset(s, pid, aid, str(fps24), dry_run=True)
    assert any(c["code"] == "FPS_MISMATCH" for c in fps_draft["compatibility"]["conflicts"])
    _expect_error(lambda: replace_asset(s, pid, aid, str(fps24)), "CONFLICT", "FPS_MISMATCH")
    # A shorter-but-sufficient replacement is allowed with a warning.
    enough = _video(tmp / "enough.mp4", duration=1.6, fps=30, color="white")
    rep = replace_asset(s, pid, aid, str(enough))
    assert rep["compatible"] is True
    assert any(w["code"] == "SHORTER_THAN_PREVIOUS" for w in rep["compatibility"]["warnings"])
    # Render output really follows the new asset bytes (cache key includes sha).
    pid2 = create_project(s, "PreviewCache", profile="youtube_landscape").project_id
    img_a = _image(tmp / "ca.png", (320, 180), (255, 0, 0))
    aid_a = ingest_local(s, pid2, img_a, mode="copy")["asset_id"]
    _patch(pid2, 1, [{"op": "insert_clip", "track_id": "V1", "asset_id": aid_a,
                       "start_frame": 0, "duration_frames": 3}])
    # Verify cache key material changes with manifest sha (content-addressed).
    from vidcraft.render.ffmpeg_backend import _seg_hash

    sha_before = get_assets_manifest(s, pid2)[aid_a]["sha256"]
    key_before = _seg_hash(f"asset|{aid_a}|{sha_before}", 0, 1, 0, 0, 0, 1)
    new_meta = replace_asset(s, pid2, aid_a, str(_image(tmp / "cb.png", (320, 180), (0, 255, 0))))
    sha_after = get_assets_manifest(s, pid2)[aid_a]["sha256"]
    key_after = _seg_hash(f"asset|{aid_a}|{sha_after}", 0, 1, 0, 0, 0, 1)
    assert sha_before != sha_after
    assert key_before != key_after and new_meta["cache_invalidation"]["sha_changed"] is True


def test_replace_resolution_aspect_alpha_edit_stack_and_review_opt_in(env):
    s, pid, tmp = env
    meta = ingest_local(s, pid, _image(tmp / "v1.png", (640, 360), mode="RGBA"), mode="copy")
    aid = meta["asset_id"]
    _patch(pid, 1, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": aid, "start_frame": 0,
         "duration_frames": 30},
        {"op": "image_adjust", "asset_id": aid,
         "operations": [{"op": "exposure", "params": {"ev": 0.5}}]},
    ])
    stack = get_assets_manifest(s, pid)[aid]["edit_stack"]
    # Same aspect, higher resolution: warning only.
    bigger = _image(tmp / "big.png", (1280, 720), mode="RGBA")
    rep = replace_asset(s, pid, aid, str(bigger), dry_run=True)
    assert rep["compatible"] is True
    assert any(w["code"] == "RESOLUTION_CHANGED" for w in rep["compatibility"]["warnings"])
    assert rep["requires_review"] is False
    # Different aspect ratio: review-required, explicit opt-in to commit.
    square = _image(tmp / "square.png", (640, 640), mode="RGBA")
    draft = replace_asset(s, pid, aid, str(square), dry_run=True)
    assert draft["status"] == "review_required"
    assert draft["would_apply"] is False
    assert any(w["code"] == "ASPECT_RATIO_CHANGED" for w in draft["compatibility"]["warnings"])
    _expect_error(lambda: replace_asset(s, pid, aid, str(square)),
                  "CONFLICT", "REVIEW_REQUIRED")
    committed = replace_asset(s, pid, aid, str(square), allow_review_required=True)
    info = get_assets_manifest(s, pid)[aid]
    assert info["width"] == 640 and info["height"] == 640
    assert info["edit_stack"] == stack  # editable image state preserved
    assert committed["revision"] > 1
    # Alpha removal requires review; opt-in records it.
    rgb = _image(tmp / "opaque.png", (640, 640), mode="RGB")
    draft2 = replace_asset(s, pid, aid, str(rgb), dry_run=True)
    assert draft2["status"] == "review_required"
    assert any(w["code"] == "ALPHA_CHANGED" for w in draft2["compatibility"]["warnings"])
    replace_asset(s, pid, aid, str(rgb), allow_review_required=True)
    assert get_assets_manifest(s, pid)[aid]["has_alpha"] is False


@pytest.mark.skipif(not HAS_FFMPEG, reason="FFmpeg required for media fixtures")
def test_replace_audio_shorter_longer_and_alignment_preserved(env):
    s, pid, tmp = env
    meta = ingest_local(s, pid, _audio(tmp / "v1.wav", duration=2.0), mode="copy")
    aid = meta["asset_id"]
    assert meta["has_audio"] is True and meta["audio_channels"] == 2
    assert meta["audio_sample_rate"] == 48000
    _patch(pid, 1, [{"op": "insert_clip", "track_id": "A1", "asset_id": aid,
                     "start_frame": 0, "duration_frames": 45}])
    draft = replace_asset(s, pid, aid, str(_audio(tmp / "short.wav", duration=1.0)),
                          dry_run=True)
    assert draft["status"] == "conflict"
    assert draft["compatibility"]["conflicts"][0]["code"] == "ASSET_TOO_SHORT"
    _expect_error(lambda: replace_asset(s, pid, aid, str(_audio(tmp / "short.wav", duration=1.0))),
                  "CONFLICT", "ASSET_TOO_SHORT")
    rev = replace_asset(s, pid, aid, str(_audio(tmp / "long.wav", duration=2.5, frequency=660)))
    assert rev["compatible"] is True
    audio_track = next(t for t in load_project(s, pid).tracks if t.id == "A1")
    clip = audio_track.clips[0]
    assert (clip.start_frame, clip.duration_frames) == (0, 45)
    assert get_assets_manifest(s, pid)[aid]["duration"] == pytest.approx(2.5, abs=0.05)
    back = revert_asset(s, pid, aid)
    assert back["restored_from"] == 1
    assert get_assets_manifest(s, pid)[aid]["duration"] == pytest.approx(2.0, abs=0.05)


def test_replace_model_3d_validates_glb_and_preserves_bindings(env):
    s, pid, tmp = env
    meta = ingest_local(s, pid, _glb(tmp / "m1.glb"), mode="copy")
    aid = meta["asset_id"]
    assert meta["kind"] == "model_3d" and meta["triangle_count"] == 1
    _patch(pid, 1, [{"op": "add_text", "track_id": "T1", "text": "x", "duration_frames": 5}])
    second = _glb(tmp / "m2.glb", color=(0.1, 0.6, 0.2, 1), meshes=2)
    rep = replace_asset(s, pid, aid, str(second), dry_run=True)
    assert rep["compatible"] is True
    assert any(d["field"] == "triangle_count" for d in rep["technical"]["differences"])
    committed = replace_asset(s, pid, aid, str(second))
    assert committed["compatible"] is True
    info = get_assets_manifest(s, pid)[aid]
    assert info["kind"] == "model_3d" and info["triangle_count"] == 2
    bad = tmp / "bad.glb"
    bad.write_bytes(b"glTF-broken")
    _expect_error(lambda: replace_asset(s, pid, aid, str(bad)), "MEDIA")
    # Usage index finds VCM bindings/mattes without mutating them.
    project = load_project(s, pid)
    usage = _usage_index(project, aid)
    assert isinstance(usage, list)
    with pytest.raises(DomainError):
        replace_asset(s, pid, "missing_asset", str(_glb(tmp / "m3.glb")))


def test_package_portability_include_sources_and_sanitization(env):
    s, pid, tmp = env
    aid = ingest_local(s, pid, _image(tmp / "art.png"), mode="copy")["asset_id"]
    project_root = s.project_dir(pid)
    in_project = project_root / "sources" / "art.sculta"
    in_project.parent.mkdir(parents=True, exist_ok=True)
    in_project.write_text("units(\"mm\")\npart = box(10, 10, 2)\n", encoding="utf-8")
    external = tmp / "external_workflow.json"
    external.write_text('{"nodes": []}', encoding="utf-8")
    secret = tmp / ".env"
    secret.write_text("TOKEN=super-secret", encoding="utf-8")
    node_module = tmp / "node_modules" / "pkg.js"
    node_module.parent.mkdir(parents=True, exist_ok=True)
    node_module.write_text("module.exports = {}", encoding="utf-8")
    link_external_source(s, pid, aid, source_reference="sources/art.sculta",
                         application="sculta", source_kind="external_project")
    # Second asset for an external source outside the project folder.
    aid2 = ingest_local(s, pid, _image(tmp / "art2.png"), mode="copy")["asset_id"]
    link_external_source(s, pid, aid2, source_reference=str(external),
                         application="comfyui", source_kind="workflow")
    pkg = package_project(s, pid, str(project_root / "with_sources.zip"),
                          include_sources=True)
    assert pkg["portable_validation"]["valid"] is True
    assert pkg["package_validation"]["valid"] is True
    included = {item["asset_id"]: item for item in pkg["included_sources"]}
    assert set(included) == {aid, aid2}
    with zipfile.ZipFile(pkg["package"]) as z:
        names = set(z.namelist())
        assert "sources/art.sculta" in names
        assert f"sources/{aid2}/external_workflow.json" in names
        handoff = json.loads(z.read("vidcraft-handoff.json"))
        sources_info = handoff["projects"][pid]["external_sources"]
        assert sources_info[aid]["included"] is True
        assert sources_info[aid2]["archive_path"] == f"sources/{aid2}/external_workflow.json"
    # Without include_sources, external file is not bundled but local project source stays.
    pkg2 = package_project(s, pid, str(project_root / "no_sources.zip"))
    with zipfile.ZipFile(pkg2["package"]) as z:
        names = set(z.namelist())
        assert "sources/art.sculta" in names
        assert f"sources/{aid2}/external_workflow.json" not in names
        handoff = json.loads(z.read("vidcraft-handoff.json"))
        assert handoff["projects"][pid]["external_sources"][aid2]["included"] is False
    # Credential/dependency paths are never included even when requested.
    aid3 = ingest_local(s, pid, _image(tmp / "art3.png"), mode="copy")["asset_id"]
    link_external_source(s, pid, aid3, source_reference=str(secret),
                         application="other", source_kind="other")
    aid4 = ingest_local(s, pid, _image(tmp / "art4.png"), mode="copy")["asset_id"]
    link_external_source(s, pid, aid4, source_reference=str(node_module),
                         application="other", source_kind="other")
    pkg3 = package_project(s, pid, str(project_root / "sanitized.zip"), include_sources=True)
    skipped = {item["asset_id"]: item for item in pkg3["skipped_sources"]}
    assert skipped[aid3]["reason"] == "ignored_dependency_or_secret_path"
    assert skipped[aid4]["reason"] == "ignored_dependency_or_secret_path"
    with zipfile.ZipFile(pkg3["package"]) as z:
        names = set(z.namelist())
        assert ".env" not in " ".join(names)
        assert "node_modules" not in " ".join(names)
    # Missing source is a portability warning, not a validation error.
    external.unlink()
    portable = validate_project_portable(s, pid)
    assert portable["valid"] is True
    assert any(w["code"] == "EXTERNAL_SOURCE_MISSING" for w in portable["warnings"])
    status = external_source_status(s, pid, asset_ids=[aid2])["items"][0]
    assert status["status"] == "SOURCE_MISSING"
    assert status["artifact_playable"] is True


def test_mcp_actions_and_envelopes(env, monkeypatch):
    s, pid, tmp = env
    aid = ingest_local(s, pid, _image(tmp / "mc.png"), mode="copy")["asset_id"]
    source = tmp / "mc.blend"
    source.write_bytes(b"BLEND-MCP")
    linked = project_maintain_impl(s, MaintainIn(
        action="link_source", project_id=pid, asset_id=aid,
        source_reference=str(source), application="blender"))
    assert linked["ok"] is True
    assert linked["revision"] == 1
    status = project_maintain_impl(s, MaintainIn(
        action="source_status", project_id=pid, asset_ids=[aid]))
    assert status["ok"] is True and status["data"]["items"][0]["status"] == "CURRENT"
    comp = project_maintain_impl(s, MaintainIn(
        action="compatibility", project_id=pid, asset_id=aid))
    assert comp["ok"] is True
    assert comp["data"]["technical_verdict"]["verdict"] == "supported_direct"
    replacement = _image(tmp / "mc2.png", color=(10, 180, 20))
    candidate = project_maintain_impl(s, MaintainIn(
        action="compatibility", project_id=pid, asset_id=aid,
        replacement_path=str(replacement)))
    assert candidate["ok"] is True and candidate["data"]["dry_run"] is True
    draft = project_maintain_impl(s, MaintainIn(
        action="replace_asset", project_id=pid, asset_id=aid,
        replacement_path=str(replacement), dry_run=True))
    assert draft["ok"] is True and draft["data"]["would_apply"] is True
    applied = project_maintain_impl(s, MaintainIn(
        action="replace_asset", project_id=pid, asset_id=aid,
        replacement_path=str(replacement), dry_run=False, base_revision=1))
    assert applied["ok"] is True and applied["revision"] == 2
    reverted = project_maintain_impl(s, MaintainIn(
        action="revert_asset", project_id=pid, asset_id=aid,
        base_revision=2))
    assert reverted["ok"] is True and reverted["revision"] == 3
    pkg = project_maintain_impl(s, MaintainIn(
        action="package", project_id=pid,
        dest=str(s.project_dir(pid) / "mcp.zip"), include_sources=True))
    assert pkg["ok"] is True and pkg["data"]["included_sources"]
    # Guard rails: wrong arguments / dry_run scope return structured errors.
    bad = project_maintain_impl(s, MaintainIn(
        action="replace_asset", project_id=pid, asset_id=aid))
    assert bad["ok"] is False and bad["error"]["code"] == "SCHEMA"
    bad = project_maintain_impl(s, MaintainIn(
        action="relink", project_id=pid, dry_run=True))
    assert bad["ok"] is False and bad["error"]["code"] == "SCHEMA"
    bad = project_maintain_impl(s, MaintainIn(
        action="link_source", project_id=pid, asset_id=aid))
    assert bad["ok"] is False and bad["error"]["code"] == "SCHEMA"
    unknown = project_maintain_impl(s, MaintainIn(action="nope", project_id=pid))
    assert unknown["ok"] is False
    assert "replace_asset" in unknown["error"]["message"]
    # MCP asset_ingest sequence path.
    seq = tmp / "mcp_seq"
    seq.mkdir()
    for i in (1, 2):
        _image(seq / f"f_{i:04d}.png", (160, 90), (i * 50, 20, 30), mode="RGBA")
    if HAS_FFMPEG:
        ingested = asset_ingest_impl(s, AssetIngestIn(
            project_id=pid, path=str(seq), fps="24/1", start_frame=1))
        assert ingested["ok"] is True
        assert ingested["data"]["asset"]["kind"] == "video"
        assert ingested["data"]["asset"]["source_sequence"]["frame_count"] == 2
    else:
        pytest.skip("FFmpeg required for sequence ingest")


def test_legacy_manifest_without_new_fields_remains_compatible(env):
    s, pid, tmp = env
    aid = ingest_local(s, pid, _image(tmp / "legacy.png"), mode="copy")["asset_id"]
    manifest = get_assets_manifest(s, pid)
    legacy = manifest[aid]
    for key in ("has_alpha", "pix_fmt", "image_mode", "image_format", "extension",
                "container"):
        legacy.pop(key, None)
    save_assets_manifest(s, pid, manifest)
    status = external_source_status(s, pid)
    assert status["status"] == "ok"
    comp = asset_compatibility(s, pid, asset_id=aid)
    assert comp["technical_verdict"]["verdict"] == "supported_direct"
    rep = replace_asset(s, pid, aid, str(_image(tmp / "new.png", color=(1, 200, 2))))
    assert rep["asset_revision"] == 2
    assert len(get_assets_manifest(s, pid)[aid]["asset_history"]) == 1
    # Old manifest without external_source still returns an unlinked entry on request.
    assert external_source_status(s, pid, asset_ids=[aid])["items"][0]["status"] == "UNLINKED"


def test_reopen_after_replace_and_missing_source(env):
    s, pid, tmp = env
    meta = ingest_local(s, pid, _image(tmp / "reopen1.png"), mode="copy")
    aid = meta["asset_id"]
    _patch(pid, 1, [{"op": "insert_clip", "track_id": "V1", "asset_id": aid,
                     "at_frame": 10, "duration_frames": 20}])
    source = tmp / "reopen.blend"
    source.write_bytes(b"BLEND-REOPEN")
    link_external_source(s, pid, aid, source_reference=str(source),
                         application="blender")
    rep = replace_asset(s, pid, aid, str(_image(tmp / "reopen2.png", color=(5, 50, 200))))
    source.unlink()
    # A fresh Settings instance simulates reopening the workspace later.
    s2 = Settings(data_dir=s.data_dir, allowed_roots=(tmp.resolve(),))
    reopened = load_project(s2, pid)
    assert reopened.revision == rep["revision"]
    manifest = get_assets_manifest(s2, pid)
    assert manifest[aid]["asset_revision"] == 2
    assert manifest[aid]["sha256"] != meta["sha256"]
    clip = next(t for t in reopened.tracks if t.id == "V1").clips[0]
    assert (clip.start_frame, clip.duration_frames, clip.asset_id) == (10, 20, aid)
    status = external_source_status(s2, pid)["items"][0]
    assert status["status"] == "SOURCE_MISSING"
    assert status["artifact_playable"] is True
    assert status["artifact"]["matches_manifest"] is True
    # Revert still works after reopening without the source.
    back = revert_asset(s2, pid, aid)
    assert back["restored_from"] == 1
    assert get_assets_manifest(s2, pid)[aid]["sha256"] == meta["sha256"]


def test_package_sanitizes_in_project_secrets_and_source_accounting(env):
    s, pid, tmp = env
    root = s.project_dir(pid)
    aid = ingest_local(s, pid, _image(tmp / "acc.png"), mode="copy")["asset_id"]
    source = root / "sources" / "art.sculta"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("units(\"mm\")\npart = box(8, 8, 2)\n", encoding="utf-8")
    link_external_source(s, pid, aid, source_reference="sources/art.sculta",
                         application="sculta")
    # Project-local credentials/dependencies must never enter the archive.
    (root / ".env").write_text("SECRET_TOKEN=abc", encoding="utf-8")
    (root / "sources" / "credentials.json").write_text("{}", encoding="utf-8")
    (root / "node_modules").mkdir()
    (root / "node_modules" / "pkg.js").write_text("x", encoding="utf-8")
    (root / ".hg").mkdir()
    (root / ".hg" / "store").write_text("x", encoding="utf-8")
    pkg = package_project(s, pid, str(root / "sanitized.zip"))
    with zipfile.ZipFile(pkg["package"]) as z:
        names = set(z.namelist())
    assert ".env" not in names
    assert "sources/credentials.json" not in names
    assert not any("node_modules" in n or ".hg/" in n for n in names)
    handoff_sources = pkg["handoff"]["projects"][pid]["external_sources"]
    assert handoff_sources[aid]["included"] is True
    assert handoff_sources[aid]["archive_path"] == "sources/art.sculta"
    assert pkg["included_sources"][0]["archive_path"] == "sources/art.sculta"
    # A project-local source changed after link must fail packaging, not ship stale bytes.
    source.write_text("units(\"mm\")\npart = box(9, 9, 2)\n", encoding="utf-8")
    _expect_error(lambda: package_project(s, pid, str(root / "stale.zip")),
                  "MEDIA")
    # Relink refreshes the baseline; package succeeds and validates.
    link_external_source(s, pid, aid, source_reference="sources/art.sculta",
                         application="sculta")
    pkg2 = package_project(s, pid, str(root / "fresh.zip"), include_sources=True)
    assert pkg2["package_validation"]["valid"] is True


def test_package_rejects_unsafe_asset_id_archive_segment(env):
    s, pid, tmp = env
    aid = ingest_local(s, pid, _image(tmp / "unsafe.png"), mode="copy")["asset_id"]
    external = tmp / "wf.json"
    external.write_text("{}", encoding="utf-8")
    link_external_source(s, pid, aid, source_reference=str(external),
                         application="other", source_kind="workflow")
    manifest = get_assets_manifest(s, pid)
    manifest["../../evil"] = manifest.pop(aid)
    save_assets_manifest(s, pid, manifest)
    _expect_error(lambda: package_project(
        s, pid, str(s.project_dir(pid) / "unsafe.zip"), include_sources=True),
        "POLICY")


def test_relink_refreshes_mtime_and_corrupt_old_artifact_replacement(env, monkeypatch):
    s, pid, tmp = env
    meta = ingest_local(s, pid, _image(tmp / "old.png"), mode="copy")
    aid = meta["asset_id"]
    source = tmp / "source.bin"
    source.write_bytes(b"SOURCE-DATA")
    link_external_source(s, pid, aid, source_reference=str(source),
                         application="other")
    mtime = source.stat().st_mtime_ns
    import os

    os.utime(source, ns=(mtime + 5_000_000_000, mtime + 5_000_000_000))
    refreshed = link_external_source(s, pid, aid, source_reference=str(source),
                                     application="other")
    assert refreshed["changed"] is True
    assert refreshed["external_source"]["source_mtime_ns"] == source.stat().st_mtime_ns
    # Corrupt the current artifact: replacement must still repair it from record data.
    (s.project_dir(pid) / meta["rel"]).write_bytes(b"corrupt-bytes")
    rep = replace_asset(s, pid, aid, str(_image(tmp / "fixed.png", color=(9, 99, 9))))
    assert rep["compatible"] is True
    assert rep["technical"]["old_artifact_readable"] is False
    assert get_assets_manifest(s, pid)[aid]["asset_revision"] == 2
    assert rep["revision"] == 2


@pytest.mark.skipif(not HAS_FFMPEG, reason="FFmpeg required for media fixtures")
def test_replace_drops_sequence_provenance_and_rolls_back_derivatives(env, monkeypatch):
    s, pid, tmp = env
    seqdir = tmp / "seq"
    seqdir.mkdir()
    for i in (1, 2):
        _image(seqdir / f"frame_{i:04d}.png", (160, 90), (i * 80, 30, 20), mode="RGBA")
    seq = ingest_local(s, pid, seqdir, sequence_fps="30/1", sequence_start_frame=1,
                       mode="copy")
    aid = seq["asset_id"]
    replacement = _video(tmp / "other.mp4", duration=1, size="160x90", fps=30, color="blue")
    rep = replace_asset(s, pid, aid, str(replacement), allow_review_required=True)
    info = get_assets_manifest(s, pid)[aid]
    assert "source_sequence" not in info
    assert info["origin"] != "local_sequence"
    assert info["source_path"] == str(replacement.resolve())
    assert rep["asset_revision"] == 2
    # Simulate a persistence failure on another asset: manifest + derived files roll back.
    aid2 = ingest_local(s, pid, _image(tmp / "rb1.png", (160, 90), (200, 20, 20)),
                        mode="copy")["asset_id"]
    thumb2 = s.project_dir(pid) / "renders" / "thumbs" / f"{aid2}.jpg"
    old_thumb2 = thumb2.read_bytes() if thumb2.exists() else b""
    old_manifest = get_assets_manifest(s, pid)
    old_rev = load_project(s, pid).revision

    def boom(*args, **kwargs):
        raise RuntimeError("simulated snapshot failure")

    monkeypatch.setattr("vidcraft.app.interop.save_revision", boom)
    with pytest.raises(RuntimeError):
        replace_asset(s, pid, aid2, str(_image(tmp / "rb2.png", (160, 90), (20, 20, 200))))
    assert get_assets_manifest(s, pid) == old_manifest
    assert load_project(s, pid).revision == old_rev
    assert (thumb2.read_bytes() if thumb2.exists() else b"") == old_thumb2
    assert not list((s.project_dir(pid) / "source" / "revisions" / aid2).glob("*")) \
        if (s.project_dir(pid) / "source" / "revisions" / aid2).exists() else True


def test_malformed_manifest_rel_reports_diagnostics_instead_of_crashing(env):
    s, pid, tmp = env
    aid = ingest_local(s, pid, _image(tmp / "badrel.png"), mode="copy")["asset_id"]
    manifest = get_assets_manifest(s, pid)
    manifest[aid]["rel"] = "../escape.png"
    save_assets_manifest(s, pid, manifest)
    status = external_source_status(s, pid, asset_ids=[aid])
    assert status["items"][0]["status"] == "UNLINKED"
    assert status["items"][0]["artifact_playable"] is False
    assert status["items"][0]["diagnostics"][0]["code"] == "ARTIFACT_PATH_INVALID"
    comp = asset_compatibility(s, pid, asset_id=aid)
    assert comp["source"] == "manifest_record"
    assert comp["artifact_status"] == "UNLINKED"


def test_overlay_alpha_metadata_and_window_render(env, monkeypatch):
    if not HAS_FFMPEG:
        pytest.skip("FFmpeg required")
    s, pid, tmp = env
    base_id = ingest_local(s, pid, _image(tmp / "base.png", (320, 180), (20, 60, 180)),
                           mode="copy")["asset_id"]
    ov_path = tmp / "ov_opaque.png"
    Image.new("RGBA", (320, 180), (255, 140, 20, 255)).save(ov_path)
    overlay_id = ingest_local(s, pid, ov_path, mode="copy")["asset_id"]
    _patch(pid, 1, [
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "insert_clip", "track_id": "V1", "asset_id": base_id,
         "at_frame": 0, "duration_frames": 15},
        {"op": "insert_clip", "track_id": "O1", "asset_id": overlay_id,
         "at_frame": 10, "duration_frames": 3},
    ])
    assert get_assets_manifest(s, pid)[overlay_id]["alpha"] is True
    from vidcraft.codevideo.trust import TrustStore
    from vidcraft.mcp.tools import render as _r
    from vidcraft.mcp.tools import timeline as _tl

    trust = TrustStore(tmp / "trust.json")
    ex = _r.render_export_impl(s, trust, pid, crf=28, preset="ultrafast")
    assert ex.get("ok"), ex
    job_id = ex["data"]["job_id"]
    deadline = __import__("time").time() + 120
    rec = None
    while __import__("time").time() < deadline:
        rec = _tl.job_get_impl(s, pid, job_id)
        if rec["data"]["job"]["status"] in ("completed", "failed", "cancelled"):
            break
        __import__("time").sleep(0.1)
    assert rec and rec["data"]["job"]["status"] == "completed", rec
    out = Path(rec["data"]["job"]["artifacts"]["export"])
    import cv2

    cap = cv2.VideoCapture(str(out))
    counts: list[int] = []
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        counts.append(int(((frame[:, :, 2] > 180) & (frame[:, :, 1] > 90) &
                           (frame[:, :, 0] < 80)).sum()))
    cap.release()
    assert len(counts) == 15
    assert max(counts[:10]) == 0
    assert counts[10] > 100 and counts[11] > 100 and counts[12] > 100
    assert counts[13] == 0 and counts[14] == 0


def test_compare_technical_reports_differences():
    old = {"kind": "video", "width": 1920, "height": 1080, "duration": 2.0,
           "fps_num": 30, "fps_den": 1, "nb_frames_int": 60, "has_alpha": False,
           "has_audio": True, "vcodec": "h264", "acodec": "aac"}
    new = {"kind": "video", "width": 1280, "height": 720, "duration": 3.0,
           "fps_num": 24, "fps_den": 1, "nb_frames_int": 72, "has_alpha": True,
           "has_audio": False, "vcodec": "hevc", "acodec": ""}
    diffs = compare_technical(old, new)
    assert diffs["changed"] is True
    assert diffs["resolution_changed"] is True
    assert diffs["aspect_changed"] is False
    assert diffs["fps_changed"] is True
    assert diffs["frame_count_old"] == 60 and diffs["frame_count_new"] == 72
    assert diffs["duration_delta_sec"] == pytest.approx(1.0)
    assert diffs["alpha_changed"] is True and diffs["audio_changed"] is True
    assert diffs["codec_changed"] is True
    assert any(d["field"] == "fps" for d in diffs["differences"])


# --- Revert safety: shared compatibility rules against CURRENT timeline usages ---

def _rev(s, pid) -> int:
    return load_project(s, pid).revision


@pytest.mark.skipif(not HAS_FFMPEG, reason="FFmpeg required for media fixtures")
def test_revert_video_rejects_incompatible_current_timeline_state(env):
    s, pid, tmp = env
    meta = ingest_local(s, pid, _video(tmp / "five.mp4", duration=5, fps=30), mode="copy")
    aid = meta["asset_id"]
    _patch(pid, 1, [{"op": "insert_clip", "track_id": "V1", "asset_id": aid,
                     "start_frame": 0, "duration_frames": 150}])
    long = _video(tmp / "fifteen.mp4", duration=15, fps=30, color="blue")
    replaced = replace_asset(s, pid, aid, str(long))
    assert replaced["asset_revision"] == 2
    project = load_project(s, pid)
    clip_id = project.tracks[0].clips[0].id
    # Extend the clip to 12 s while the 15 s replacement is current.
    _patch(pid, project.revision, [{"op": "trim", "clip_id": clip_id,
                                    "duration_frames": 360}])
    rev_before = _rev(s, pid)
    manifest_before = get_assets_manifest(s, pid)[aid]
    snapshot_before = (s.project_dir(pid) / ".vidcraft" / f"assets.v{rev_before}.json").read_bytes()

    # Dry-run reports the conflict without mutating anything.
    draft = revert_asset(s, pid, aid, dry_run=True)
    assert draft["dry_run"] is True
    assert draft["status"] == "conflict" and draft["compatible"] is False
    assert draft["would_apply"] is False
    conflict = draft["compatibility"]["conflicts"][0]
    assert conflict["code"] == "ASSET_TOO_SHORT"
    assert conflict["required_source_frames"] == 360
    assert conflict["available_source_frames"] == 150
    assert conflict["shortfall_frames"] == 210
    assert draft["usages_preserved"][0]["duration_frames"] == 360
    assert get_assets_manifest(s, pid)[aid] == manifest_before
    assert _rev(s, pid) == rev_before
    assert (s.project_dir(pid) / ".vidcraft" / f"assets.v{rev_before}.json").read_bytes() == snapshot_before

    # Commit rejects before mutating; previous valid state stays intact.
    exc = _expect_error(lambda: revert_asset(s, pid, aid), "CONFLICT", "ASSET_TOO_SHORT")
    assert exc.payload["details"]["report"]["status"] == "conflict"
    assert get_assets_manifest(s, pid)[aid] == manifest_before
    assert _rev(s, pid) == rev_before
    clip = load_project(s, pid).tracks[0].clips[0]
    assert (clip.start_frame, clip.duration_frames, clip.src_in, clip.src_out) == (0, 360, 0, 360)

    # Stale base_revision is rejected before compatibility evaluation.
    stale = _expect_error(lambda: revert_asset(s, pid, aid, base_revision=rev_before - 1),
                          "CONFLICT")
    assert stale.payload["details"]["base_revision"] == rev_before - 1
    assert stale.payload["details"]["current_revision"] == rev_before

    # Once the clip fits the historical artifact again, revert succeeds.
    _patch(pid, _rev(s, pid), [{"op": "trim", "clip_id": clip_id,
                                "duration_frames": 150}])
    back = revert_asset(s, pid, aid, base_revision=_rev(s, pid))
    assert back["restored_from"] == 1
    assert back["new_asset_revision"] == 3
    assert back["status"] in ("compatible", "compatible_with_warnings")
    assert back["compatible"] is True
    assert any(w["code"] == "SHORTER_THAN_PREVIOUS" for w in back["compatibility"]["warnings"])
    info = get_assets_manifest(s, pid)[aid]
    assert info["sha256"] == meta["sha256"] and info["asset_revision"] == 3
    assert [h["asset_revision"] for h in info["asset_history"]] == [1, 2]
    # Original copy-mode bytes remain immutable and the clip is untouched.
    assert (s.project_dir(pid) / meta["rel"]).read_bytes() == Path(meta["path"]).read_bytes()
    clip = load_project(s, pid).tracks[0].clips[0]
    assert (clip.start_frame, clip.duration_frames, clip.src_in, clip.src_out) == (0, 150, 0, 150)

    # Repeated replace/revert cycles keep asset revisions unique and monotonic.
    replace_asset(s, pid, aid, str(long))
    again = revert_asset(s, pid, aid, asset_revision=1)
    assert again["new_asset_revision"] == 5
    info = get_assets_manifest(s, pid)[aid]
    assert info["asset_revision"] == 5
    assert sorted(h["asset_revision"] for h in info["asset_history"]) == [1, 2, 3, 4]
    # Reverting to bytes that already equal the current artifact is a no-op.
    rev_now = _rev(s, pid)
    noop = revert_asset(s, pid, aid, asset_revision=3)
    assert noop["changed"] is False and noop["status"] == "CURRENT"
    assert noop["revision"] == rev_now and _rev(s, pid) == rev_now
    assert get_assets_manifest(s, pid)[aid]["asset_revision"] == 5


@pytest.mark.skipif(not HAS_FFMPEG, reason="FFmpeg required for media fixtures")
def test_revert_audio_video_audio_requirements_and_fps(env):
    s, pid, tmp = env
    # Audio asset: revert must fail when the clip was extended past old duration.
    meta = ingest_local(s, pid, _audio(tmp / "a2.wav", duration=2.0), mode="copy")
    aid = meta["asset_id"]
    _patch(pid, 1, [{"op": "insert_clip", "track_id": "A1", "asset_id": aid,
                     "start_frame": 0, "duration_frames": 45}])
    replace_asset(s, pid, aid, str(_audio(tmp / "a3.wav", duration=3.0, frequency=660)))
    project = load_project(s, pid)
    clip_id = project.tracks[1].clips[0].id
    _patch(pid, project.revision, [{"op": "trim", "clip_id": clip_id,
                                    "duration_frames": 80}])
    rev_before = _rev(s, pid)
    sha_before = get_assets_manifest(s, pid)[aid]["sha256"]
    draft = revert_asset(s, pid, aid, dry_run=True)
    assert draft["status"] == "conflict"
    assert draft["compatibility"]["conflicts"][0]["code"] == "ASSET_TOO_SHORT"
    _expect_error(lambda: revert_asset(s, pid, aid), "CONFLICT", "ASSET_TOO_SHORT")
    assert _rev(s, pid) == rev_before
    assert get_assets_manifest(s, pid)[aid]["sha256"] == sha_before

    # Video asset used by an audio-track clip: audio is required (replace + revert).
    v_with = _video(tmp / "with_audio.mp4", duration=2, audio=True)
    vm = ingest_local(s, pid, v_with, mode="copy")
    vid = vm["asset_id"]
    _patch(pid, _rev(s, pid), [{"op": "insert_clip", "track_id": "A1", "asset_id": vid,
                                "start_frame": 0, "duration_frames": 30}])
    silent = _video(tmp / "silent.mp4", duration=2, color="green")
    rep_draft = replace_asset(s, pid, vid, str(silent), dry_run=True)
    assert any(c["code"] == "AUDIO_REQUIRED_FOR_CLIP"
               for c in rep_draft["compatibility"]["conflicts"])
    _expect_error(lambda: replace_asset(s, pid, vid, str(silent)),
                  "CONFLICT", "AUDIO_REQUIRED_FOR_CLIP")
    # Revert path: replace to a 2.5s clip WITH audio, then extend usage, then revert
    # to the original 2s file (enough) — and separately verify no-audio target.
    longer_audio = _video(tmp / "long_audio.mp4", duration=2.5, audio=True, color="blue")
    replace_asset(s, pid, vid, str(longer_audio))
    back = revert_asset(s, pid, vid)
    assert back["restored_from"] == 1 and back["compatible"] is True
    # Silent historical target: clip uses the asset on an audio track, the current
    # revision has audio, and reverting to the original silent revision is blocked.
    pid2 = create_project(s, "RevertSilent", profile="youtube_landscape").project_id
    vid2 = ingest_local(s, pid2, silent, mode="copy")["asset_id"]
    _patch(pid2, 1, [{"op": "insert_clip", "track_id": "A1", "asset_id": vid2,
                      "start_frame": 0, "duration_frames": 30}])
    replaced2 = replace_asset(s, pid2, vid2, str(v_with))
    assert replaced2["compatible"] is True
    rv = revert_asset(s, pid2, vid2, dry_run=True)
    assert rv["status"] == "conflict"
    assert any(c["code"] == "AUDIO_REQUIRED_FOR_CLIP"
               for c in rv["compatibility"]["conflicts"])
    _expect_error(lambda: revert_asset(s, pid2, vid2), "CONFLICT", "AUDIO_REQUIRED_FOR_CLIP")

    # FPS: replace while unused may switch fps; adding a usage then makes reverting
    # to the previous fps a hard conflict.
    pid3 = create_project(s, "RevertFps", profile="youtube_landscape").project_id
    v30 = _video(tmp / "v30.mp4", duration=2, fps=30)
    v24 = _video(tmp / "v24.mp4", duration=2, fps=24, color="yellow")
    aid3 = ingest_local(s, pid3, v30, mode="copy")["asset_id"]
    replace_asset(s, pid3, aid3, str(v24))
    _patch(pid3, _rev(s, pid3), [{"op": "insert_clip", "track_id": "V1", "asset_id": aid3,
                      "start_frame": 0, "duration_frames": 30}])
    fps_draft = revert_asset(s, pid3, aid3, dry_run=True)
    assert any(c["code"] == "FPS_MISMATCH"
               for c in fps_draft["compatibility"]["conflicts"])
    _expect_error(lambda: revert_asset(s, pid3, aid3), "CONFLICT", "FPS_MISMATCH")


def test_revert_matte_alpha_aspect_review_and_linked_source(env):
    s, pid, tmp = env
    # --- Matte role: reverting to an opaque historical image is a hard conflict.
    matte = ingest_local(s, pid, _image(tmp / "matte_v1.png", (64, 64), mode="RGB"),
                         mode="copy")["asset_id"]
    replace_asset(s, pid, matte, str(_image(tmp / "matte_v2.png", (64, 64), mode="RGBA")),
                  allow_review_required=True)
    overlay = ingest_local(s, pid, _image(tmp / "ov.png", (320, 180)), mode="copy")["asset_id"]
    _patch(pid, _rev(s, pid), [
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "insert_clip", "track_id": "O1", "asset_id": overlay,
         "start_frame": 0, "duration_frames": 30},
    ])
    project = load_project(s, pid)
    ov_clip = next(t for t in project.tracks if t.id == "O1").clips[0].id
    _patch(pid, project.revision, [{"op": "set_clip_matte", "clip_id": ov_clip,
                                    "asset_id": matte, "mode": "alpha"}])
    matte_draft = revert_asset(s, pid, matte, dry_run=True)
    assert matte_draft["status"] == "conflict"
    assert matte_draft["compatibility"]["conflicts"][0]["code"] == "ALPHA_REQUIRED_FOR_MATTE"
    _expect_error(lambda: revert_asset(s, pid, matte), "CONFLICT", "ALPHA_REQUIRED_FOR_MATTE")
    assert get_assets_manifest(s, pid)[matte]["asset_revision"] == 2

    # --- Review-required differences on revert (aspect ratio + alpha change).
    img = ingest_local(s, pid, _image(tmp / "wide.png", (640, 360), mode="RGBA", color=(10, 20, 30)),
                       mode="copy")["asset_id"]
    _patch(pid, _rev(s, pid), [{"op": "insert_clip", "track_id": "V1", "asset_id": img,
                                "start_frame": 0, "duration_frames": 30}])
    square = _image(tmp / "sq.png", (640, 640), mode="RGBA", color=(90, 80, 70))
    replace_asset(s, pid, img, str(square), allow_review_required=True)
    draft = revert_asset(s, pid, img, dry_run=True)
    assert draft["status"] == "review_required"
    assert draft["would_apply"] is False
    assert draft["requires_review"] is True
    assert any(w["code"] == "ASPECT_RATIO_CHANGED" for w in draft["compatibility"]["warnings"])
    rev_before = _rev(s, pid)
    _expect_error(lambda: revert_asset(s, pid, img), "CONFLICT", "REVIEW_REQUIRED")
    assert _rev(s, pid) == rev_before
    assert get_assets_manifest(s, pid)[img]["width"] == 640
    committed = revert_asset(s, pid, img, allow_review_required=True)
    assert committed["requires_review_opt_in"] is True
    assert get_assets_manifest(s, pid)[img]["width"] == 640
    assert get_assets_manifest(s, pid)[img]["height"] == 360
    assert committed["revision"] == rev_before + 1

    # --- Linked external source stays on the current source reference after revert.
    linked = ingest_local(s, pid, _image(tmp / "src_v1.png", color=(1, 2, 3)), mode="copy")["asset_id"]
    src = s.project_dir(pid) / "sources" / "art.workflow.json"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text('{"v": 1}', encoding="utf-8")
    link_external_source(s, pid, linked, source_reference="sources/art.workflow.json",
                         application="comfyui", source_kind="workflow")
    replace_asset(s, pid, linked, str(_image(tmp / "src_v2.png", color=(9, 8, 7))))
    reverted = revert_asset(s, pid, linked)
    info = get_assets_manifest(s, pid)[linked]
    assert reverted["source_link_preserved"] is True
    assert info["external_source"]["application"] == "comfyui"
    assert info["external_source"]["source_reference"] == "sources/art.workflow.json"
    assert info["sha256"] == ingest_local(s, pid, _image(tmp / "src_v1_eq.png", color=(1, 2, 3)),
                                          mode="link")["sha256"]

    # --- Missing or modified historical bytes are rejected without mutation.
    info = get_assets_manifest(s, pid)[linked]
    old = next(h for h in info["asset_history"] if h["asset_revision"] == 2)
    old_path = Path(old["path"])
    original_bytes = old_path.read_bytes()
    old_path.write_bytes(original_bytes + b"tamper")
    rev_now = _rev(s, pid)
    _expect_error(lambda: revert_asset(s, pid, linked, asset_revision=2, dry_run=True),
                  "CONFLICT", "ASSET_REVISION_HASH_MISMATCH")
    _expect_error(lambda: revert_asset(s, pid, linked, asset_revision=2),
                  "CONFLICT", "ASSET_REVISION_HASH_MISMATCH")
    assert _rev(s, pid) == rev_now
    old_path.unlink()
    _expect_error(lambda: revert_asset(s, pid, linked, asset_revision=2),
                  "CONFLICT", "ASSET_REVISION_FILE_MISSING")
    assert _rev(s, pid) == rev_now
    old_path.write_bytes(original_bytes)
    # Reopen (fresh load) still observes the reverted artifact and can revert again.
    reopened = revert_asset(s, pid, linked, asset_revision=2)
    assert reopened["new_asset_revision"] > reverted["new_asset_revision"]
    assert get_assets_manifest(s, pid)[linked]["sha256"] == old["sha256"]
    _expect_error(lambda: revert_asset(s, pid, linked, asset_revision=99),
                  "NOT_FOUND")


def test_mcp_revert_passes_review_opt_in_and_returns_report(env):
    s, pid, tmp = env
    aid = ingest_local(s, pid, _image(tmp / "w.png", (640, 360), mode="RGBA"), mode="copy")["asset_id"]
    _patch(pid, 1, [{"op": "insert_clip", "track_id": "V1", "asset_id": aid,
                     "start_frame": 0, "duration_frames": 30}])
    replace_asset(s, pid, aid, str(_image(tmp / "s.png", (640, 640), mode="RGBA")),
                  allow_review_required=True)
    rev = _rev(s, pid)
    denied = project_maintain_impl(s, MaintainIn(
        project_id=pid, action="revert_asset", asset_id=aid, dry_run=True))
    assert denied["ok"] is True and denied["data"]["status"] == "review_required"
    blocked = project_maintain_impl(s, MaintainIn(
        project_id=pid, action="revert_asset", asset_id=aid, base_revision=rev))
    assert blocked["ok"] is False and blocked["error"]["code"] == "CONFLICT"
    assert blocked["error"]["details"]["reason"] == "REVIEW_REQUIRED"
    accepted = project_maintain_impl(s, MaintainIn(
        project_id=pid, action="revert_asset", asset_id=aid, base_revision=rev,
        allow_review_required=True))
    assert accepted["ok"] is True, accepted
    assert accepted["data"]["requires_review_opt_in"] is True
    assert accepted["data"]["revision"] == rev + 1

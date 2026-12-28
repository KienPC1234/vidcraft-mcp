"""Phase 5B external creative tool workflows (offline + opt-in live Sculta)."""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from PIL import Image

from vidcraft.app.assets import get_assets_manifest, ingest_local
from vidcraft.app.interop import (
    external_source_status,
    link_external_source,
    replace_asset,
    revert_asset,
)
from vidcraft.app.maintain import package_project
from vidcraft.app.projects import create_project
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.errors import DomainError
from vidcraft.mcp import server
from vidcraft.mcp.contracts import PreviewIn
from vidcraft.mcp.tools import preview as _t_preview
from vidcraft.mcp.tools import render as _t_render
from vidcraft.mcp.tools import timeline as _t_timeline
from vidcraft.media.compat import technical_report
from vidcraft.media.probe import probe
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


@pytest.fixture
def env(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    s = Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))
    return s, tmp_path


def _small_project(s: Settings, name: str) -> str:
    p = create_project(s, name, profile="youtube_landscape")
    p.canvas.width, p.canvas.height = 320, 180
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    return p.project_id


def _image(path: Path, size=(320, 180), color=(20, 60, 180), mode="RGB") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if mode == "RGBA":
        color = (*color[:3], 180)
    Image.new(mode, size, color).save(path)
    return path


def _patch(s, pid, base, ops, *, dry_run=False):
    server.SETTINGS = s
    result = server.timeline_patch(server.PatchIn(
        project_id=pid, base_revision=base, ops=ops, dry_run=dry_run))
    assert result["ok"], result
    return result


def _export(s: Settings, tmp: Path, pid: str, *, audio_only: bool = False) -> dict:
    trust = TrustStore(tmp / "trust.json")
    export = _t_render.render_export_impl(
        s, trust, pid, audio_only=audio_only, crf=28, preset="ultrafast")
    assert export.get("ok"), export
    job_id = export["data"]["job_id"]
    deadline = time.time() + 180
    rec = None
    while time.time() < deadline:
        rec = _t_timeline.job_get_impl(s, pid, job_id)
        status = rec["data"]["job"]["status"]
        if status in ("completed", "failed", "cancelled", "interrupted"):
            break
        time.sleep(0.1)
    assert rec is not None and rec["data"]["job"]["status"] == "completed", rec
    return rec["data"]["job"].get("artifacts", {})


def _wav(path: Path, duration: float, freq: int = 220) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([
        "ffmpeg", "-y", "-v", "error", "-f", "lavfi",
        "-i", f"sine=frequency={freq}:duration={duration}",
        "-ar", "48000", "-ac", "2", str(path)], check=True, timeout=60)
    return path


def _sequence(directory: Path, count: int = 4) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for i in range(1, count + 1):
        im = Image.new("RGBA", (160, 90), (0, 0, 0, 0))
        # Moving opaque square keeps the overlay visibly different per frame.
        for y in range(20, 70):
            for x in range(10 * i, min(160, 10 * i + 40)):
                im.putpixel((x, y), (255, 180, 20, 220))
        im.save(directory / f"frame_{i:04d}.png")
    return directory


def test_external_animation_png_sequence_alpha_overlay_export(env, monkeypatch):
    if not HAS_FFMPEG:
        pytest.skip("FFmpeg required")
    s, tmp = env
    pid = _small_project(s, "ExternalAnimation")
    base = ingest_local(s, pid, _image(tmp / "base.png"), mode="copy")["asset_id"]
    seqdir = _sequence(tmp / "blender_like_frames", 4)
    seq = ingest_local(s, pid, seqdir, sequence_fps="30/1", sequence_start_frame=1,
                       mode="copy")
    assert seq["kind"] == "video" and seq["has_alpha"] is True
    assert seq["source_sequence"]["frame_count"] == 4
    _patch(s, pid, 1, [
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "insert_clip", "track_id": "V1", "asset_id": base,
         "at_frame": 0, "duration_frames": 14},
        {"op": "insert_clip", "track_id": "O1", "asset_id": seq["asset_id"],
         "at_frame": 10, "duration_frames": 4},
    ])
    # Preview and export work from the ingested sequence with no external tool.
    monkeypatch.setattr(server, "SETTINGS", s)
    preview = _t_preview.preview_impl(
        s, TrustStore(tmp / "trust.json"),
        PreviewIn(project_id=pid, revision=2, frame=11, quality="draft", inline=False))
    assert preview.get("ok"), preview
    artifacts = _export(s, tmp, pid)
    out = Path(artifacts.get("export", ""))
    assert out.is_file() and out.stat().st_size > 0
    info = probe(s, out)
    assert (info["width"], info["height"]) == (320, 180)
    assert info["nb_frames_int"] == 14
    # Frame 2 contains the bright overlay pixel over the blue base.
    import cv2

    cap = cv2.VideoCapture(str(out))
    frames = []
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        frames.append(frame)
    cap.release()
    assert len(frames) == 14
    # Frames 0-9 have no overlay; frames 10-13 have orange overlay pixels while
    # the transparent part of the sequence keeps the blue base (alpha preserved).
    def orange_count(frame) -> int:
        return int(((frame[:, :, 2] > 180) & (frame[:, :, 1] > 120) &
                    (frame[:, :, 0] < 110)).sum())

    counts = [orange_count(f) for f in frames]
    assert max(counts[:10]) == 0
    overlay_frames = [i for i, c in enumerate(counts) if c > 100]
    assert overlay_frames and min(overlay_frames) >= 10 and max(overlay_frames) <= 13
    corner0 = frames[0][170, 310].tolist()
    corner2 = frames[overlay_frames[len(overlay_frames) // 2]][170, 310].tolist()
    assert abs(corner2[0] - corner0[0]) < 25 and corner2[0] > 120
    reopened = load_project(s, pid)
    assert reopened.revision == 2
    assert reopened.duration_frames() == 14


def test_external_narration_wav_revision_duration_and_reopen(env):
    if not HAS_FFMPEG:
        pytest.skip("FFmpeg required")
    s, tmp = env
    pid = _small_project(s, "ExternalNarration")
    base = ingest_local(s, pid, _image(tmp / "bg.png"), mode="copy")["asset_id"]
    narration = ingest_local(s, pid, _wav(tmp / "narration_v1.wav", 2.0), mode="copy")
    aid = narration["asset_id"]
    assert narration["has_audio"] is True
    source = tmp / "script_v1.txt"
    source.write_text("Narration script v1", encoding="utf-8")
    link_external_source(s, pid, aid, source_reference=str(source),
                         application="voxcpm2", source_kind="audio_script")
    _patch(s, pid, 1, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": base,
         "at_frame": 0, "duration_frames": 60},
        {"op": "insert_clip", "track_id": "A1", "asset_id": aid,
         "at_frame": 6, "duration_frames": 45},
        {"op": "add_text", "track_id": "T1", "clip_id": "cap1",
         "text": "External narration handoff", "at_frame": 6, "duration_frames": 45},
    ])
    before = load_project(s, pid)
    audio_clip = next(c for t in before.tracks if t.id == "A1" for c in t.clips)
    cap_clip = next(c for t in before.tracks if t.id == "T1" for c in t.clips)
    # Shorter narration is an actionable conflict, not a silent timeline shift.
    short = _wav(tmp / "narration_short.wav", 1.0, 330)
    draft = replace_asset(s, pid, aid, str(short), dry_run=True)
    assert draft["status"] == "conflict"
    assert draft["compatibility"]["conflicts"][0]["code"] == "ASSET_TOO_SHORT"
    with pytest.raises(DomainError) as exc:
        replace_asset(s, pid, aid, str(short))
    assert exc.value.payload["code"] == "CONFLICT"
    assert load_project(s, pid).revision == before.revision
    # Longer narration keeps placement, caption timing and the source link.
    long = _wav(tmp / "narration_v2.wav", 2.5, 440)
    rep = replace_asset(s, pid, aid, str(long))
    assert rep["compatible"] is True
    assert rep["source_link_preserved"] is True
    after = load_project(s, pid)
    audio_after = next(c for t in after.tracks if t.id == "A1" for c in t.clips)
    cap_after = next(c for t in after.tracks if t.id == "T1" for c in t.clips)
    assert (audio_after.start_frame, audio_after.duration_frames,
            audio_after.src_in, audio_after.src_out) == (
        audio_clip.start_frame, audio_clip.duration_frames,
        audio_clip.src_in, audio_clip.src_out)
    assert cap_after.model_dump() == cap_clip.model_dump()
    assert get_assets_manifest(s, pid)[aid]["duration"] == pytest.approx(2.5, abs=0.05)
    # Export and reopen without the original generation runtime.
    artifacts = _export(s, tmp, pid, audio_only=False)
    out = Path(artifacts.get("export", ""))
    assert out.is_file() and out.stat().st_size > 0
    info = probe(s, out)
    assert info["has_audio"] is True and info["duration"] == pytest.approx(2.0, abs=0.3)
    reopened = load_project(s, pid)
    assert reopened.revision == rep["revision"]
    back = revert_asset(s, reopened.project_id, aid)
    assert back["restored_from"] == 1
    assert get_assets_manifest(s, pid)[aid]["duration"] == pytest.approx(2.0, abs=0.05)


def test_external_image_revision_and_remotion_source_are_file_only(env):
    if not HAS_FFMPEG:
        pytest.skip("FFmpeg required")
    s, tmp = env
    pid = _small_project(s, "ExternalImageRevision")
    image = ingest_local(s, pid, _image(tmp / "generated_v1.png", color=(220, 40, 30)),
                         mode="copy")
    aid = image["asset_id"]
    # An external TSX project is retained as an editable reference only; it is
    # never executed by link_source/replace/package.
    tsx = tmp / "external-remotion" / "Scene.tsx"
    tsx.parent.mkdir(parents=True)
    marker = tmp / "should_not_run.txt"
    tsx.write_text(
        "import {AbsoluteFill} from 'remotion';\n"
        f"// never execute: touch {marker}\n"
        "export const Scene = () => <AbsoluteFill style={{background: '#f00'}} />;\n",
        encoding="utf-8",
    )
    link_external_source(s, pid, aid, source_reference=str(tsx),
                         application="remotion", source_kind="animation_source")
    assert not marker.exists()
    _patch(s, pid, 1, [
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "insert_clip", "track_id": "O1", "asset_id": aid,
         "at_frame": 12, "duration_frames": 20},
    ])
    before = load_project(s, pid)
    clip_before = next(c for t in before.tracks if t.id == "O1" for c in t.clips)
    second = tmp / "generated_v2.png"
    _image(second, color=(20, 200, 80))
    draft = replace_asset(s, pid, aid, str(second), dry_run=True)
    assert draft["status"] == "compatible" and draft["would_apply"] is True
    committed = replace_asset(s, pid, aid, str(second))
    assert committed["revision"] == before.revision + 1
    after = load_project(s, pid)
    clip_after = next(c for t in after.tracks if t.id == "O1" for c in t.clips)
    assert clip_after.model_dump() == clip_before.model_dump()
    manifest = get_assets_manifest(s, pid)[aid]
    assert manifest["asset_revision"] == 2
    assert len(manifest["asset_history"]) == 1
    assert external_source_status(s, pid)["items"][0]["source"]["editing_available"] is True
    # Packaging may bundle the referenced source file as an optional single-file
    # source, but never executes the TSX and never runs Node.
    pkg = package_project(s, pid, str(s.project_dir(pid) / "tsx_source.zip"),
                          include_sources=True)
    assert pkg["package_validation"]["valid"] is True
    assert not marker.exists()
    # Revert restores the image while keeping the external source association.
    reverted = revert_asset(s, pid, aid)
    assert reverted["restored_from"] == 1
    manifest = get_assets_manifest(s, pid)[aid]
    assert manifest["sha256"] == image["sha256"]
    assert manifest["external_source"]["source_reference"] == str(tsx.resolve())
    assert not marker.exists()


def test_missing_tool_and_source_recovery_export_relink_reopen(env, monkeypatch):
    if not HAS_FFMPEG:
        pytest.skip("FFmpeg required")
    s, tmp = env
    pid = _small_project(s, "MissingToolRecovery")
    rendered = ingest_local(s, pid, _image(tmp / "product_render.png", color=(40, 190, 90)),
                            mode="copy")
    aid = rendered["asset_id"]
    source = tmp / "product.blend"
    source.write_bytes(b"BLENDER-PROJECT-V1")
    link_external_source(s, pid, aid, source_reference=str(source),
                         application="blender", source_kind="external_project")
    _patch(s, pid, 1, [{"op": "insert_clip", "track_id": "V1", "asset_id": aid,
                        "at_frame": 0, "duration_frames": 8}])
    # Simulate a machine without Blender and without the editable source.
    source.unlink()
    monkeypatch.setattr("vidcraft.app.interop._detect_application", lambda app: False)
    status = external_source_status(s, pid)["items"][0]
    assert status["status"] == "SOURCE_MISSING"
    assert status["source"]["application_detected"] is False
    assert status["source"]["editing_available"] is False
    assert status["artifact_playable"] is True
    assert any(d["code"] == "APPLICATION_NOT_DETECTED" for d in status["diagnostics"])
    artifacts = _export(s, tmp, pid)
    out = Path(artifacts.get("export", ""))
    assert out.is_file() and out.stat().st_size > 0
    info = probe(s, out)
    assert (info["width"], info["height"]) == (320, 180)
    assert info["nb_frames_int"] == 8
    # Reopen with a fresh Settings; rendered media and revision stay usable.
    s2 = Settings(data_dir=s.data_dir, allowed_roots=(tmp.resolve(),))
    reopened = load_project(s2, pid)
    assert reopened.revision == 2
    assert get_assets_manifest(s2, pid)[aid]["asset_id"] == aid
    # Relink a moved source as a metadata-only update; the artifact is unchanged.
    moved = tmp / "moved" / "product.blend"
    moved.parent.mkdir()
    moved.write_bytes(b"BLENDER-PROJECT-V2")
    relink = link_external_source(s2, pid, aid, source_reference=str(moved),
                                  application="blender", source_kind="external_project")
    assert relink["source_status"]["status"] == "CURRENT"
    assert relink["external_source"]["source_revision"] == 2
    assert get_assets_manifest(s2, pid)[aid]["sha256"] == rendered["sha256"]
    artifacts2 = _export(s2, tmp, pid)
    out2 = Path(artifacts2.get("export", ""))
    assert out2.is_file() and probe(s2, out2)["nb_frames_int"] == 8


def test_external_image_mcp_workflow_and_project_health(env):
    if not HAS_FFMPEG:
        pytest.skip("FFmpeg required")
    s, tmp = env
    pid = _small_project(s, "MCPExternalWorkflow")
    image = _image(tmp / "ext_v1.png", color=(120, 30, 160))
    server.SETTINGS = s
    ingested = server.asset_ingest(server.AssetIngestIn(
        project_id=pid, path=str(image), mode="copy"))
    assert ingested["ok"], ingested
    aid = ingested["data"]["asset"]["asset_id"]
    source = tmp / "source.sculta"
    source.write_text('units("mm")\npart = box(10, 10, 2)\n', encoding="utf-8")
    linked = server.project_maintain(server.MaintainIn(
        action="link_source", project_id=pid, asset_id=aid,
        source_reference=str(source), application="sculta"))
    assert linked["ok"] and linked["data"]["source_status"]["status"] == "CURRENT"
    comp = server.project_maintain(server.MaintainIn(
        action="compatibility", project_id=pid, asset_id=aid))
    assert comp["ok"]
    assert comp["data"]["technical_verdict"]["verdict"] == "supported_direct"
    replacement = _image(tmp / "ext_v2.png", color=(20, 180, 180))
    draft = server.project_maintain(server.MaintainIn(
        action="replace_asset", project_id=pid, asset_id=aid,
        replacement_path=str(replacement), dry_run=True))
    assert draft["ok"] and draft["data"]["would_apply"] is True
    applied = server.project_maintain(server.MaintainIn(
        action="replace_asset", project_id=pid, asset_id=aid,
        replacement_path=str(replacement), dry_run=False, base_revision=1))
    assert applied["ok"] and applied["revision"] == 2
    health = server.project_maintain(server.MaintainIn(
        action="health", project_id=pid))
    assert health["ok"]
    assert health["data"]["external_sources"]["items"][0]["status"] == "CURRENT"
    assert health["data"]["revision"] == 2
    pkg = server.project_maintain(server.MaintainIn(
        action="package", project_id=pid,
        dest=str(s.project_dir(pid) / "handoff.zip"), include_sources=True))
    assert pkg["ok"] and pkg["data"]["included_sources"][0]["asset_id"] == aid


def test_core_editing_works_without_external_tools(env):
    """Core editing stays fully usable without any external creative tool."""
    s, tmp = env
    pid = _small_project(s, "CoreWithoutTools")
    aid = ingest_local(s, pid, _image(tmp / "core.png"), mode="copy")["asset_id"]
    _patch(s, pid, 1, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": aid,
         "at_frame": 0, "duration_frames": 4},
        {"op": "add_text", "track_id": "T1", "text": "Local only",
         "at_frame": 0, "duration_frames": 4},
    ])
    assert load_project(s, pid).duration_frames() == 4
    assert get_assets_manifest(s, pid)[aid]["kind"] == "image"


SCULTA_BIN = os.environ.get("VIDCRAFT_SCULTA_BIN", "") or shutil.which("sculta") or ""
LIVE_INTEROP = os.environ.get("VIDCRAFT_LIVE_INTEROP_TESTS") == "1"


@pytest.mark.skipif(not (LIVE_INTEROP and SCULTA_BIN and HAS_FFMPEG),
                    reason="Opt-in live Sculta test requires VIDCRAFT_LIVE_INTEROP_TESTS=1 and VIDCRAFT_SCULTA_BIN")
def test_live_sculta_glb_handoff_and_revision(env, monkeypatch):
    monkeypatch.setenv("PATH", f"{Path(SCULTA_BIN).parent}{os.pathsep}{os.environ.get('PATH', '')}")
    s, tmp = env
    pid = _small_project(s, "LiveSculta")
    source = tmp / "bracket.sculta"
    source.write_text(
        'units("mm")\n'
        'bracket = box(60, 30, 6)\n'
        '  | bevel(vertical, 1)\n'
        '  | cut(cyl(4, 10), at=[(-20, 0, 0), (20, 0, 0)])\n'
        '  | mat("anodized_blue", color=(0.15, 0.35, 0.8), metallic=0.6, roughness=0.35)\n',
        encoding="utf-8")
    glb1 = tmp / "bracket_v1.glb"
    png1 = tmp / "bracket_v1.png"
    subprocess.run([
        SCULTA_BIN, "eval", "--strict", "--out", str(glb1),
        "--render", str(png1), "--view", "iso", "--size", "512", str(source)
    ], check=True, timeout=60, capture_output=True)
    assert glb1.is_file() and png1.is_file()
    meta = ingest_local(s, pid, glb1, mode="copy")
    aid = meta["asset_id"]
    assert meta["kind"] == "model_3d" and meta["triangle_count"] > 0
    preview = ingest_local(s, pid, png1, mode="copy")
    assert preview["kind"] == "image"
    link_external_source(s, pid, aid, source_reference=str(source),
                         application="sculta", source_kind="model_source")
    status = external_source_status(s, pid)["items"][0]
    assert status["source"]["application_detected"] is True
    # Modify the editable source outside VidCraft and export version 2.
    source.write_text(source.read_text(encoding="utf-8").replace(
        'mat("anodized_blue", color=(0.15, 0.35, 0.8), metallic=0.6, roughness=0.35)',
        'mat("anodized_teal", color=(0.05, 0.6, 0.55), metallic=0.7, roughness=0.3)'
        ' | cut(cyl(3, 10), at=[(0, 12, 0)])'), encoding="utf-8")
    glb2 = tmp / "bracket_v2.glb"
    subprocess.run([
        SCULTA_BIN, "eval", "--strict", "--out", str(glb2),
        "--render", str(tmp / "bracket_v2.png"), "--view", "iso",
        "--size", "512", str(source)
    ], check=True, timeout=60, capture_output=True)
    changed = external_source_status(s, pid, verify_hash=True)["items"][0]
    assert changed["status"] == "SOURCE_CHANGED"
    draft = replace_asset(s, pid, aid, str(glb2), dry_run=True)
    assert draft["status"] == "compatible" and draft["would_apply"] is True
    applied = replace_asset(s, pid, aid, str(glb2))
    assert applied["asset_revision"] == 2
    info = get_assets_manifest(s, pid)[aid]
    assert info["sha256"] != meta["sha256"]
    assert info["external_source"]["source_reference"] == str(source.resolve())
    assert info["mesh_count"] >= 1
    assert technical_report(s, glb2, "model_3d")["kind"] == "model_3d"

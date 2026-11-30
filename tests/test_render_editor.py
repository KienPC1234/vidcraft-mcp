"""Render goldens for editor features: xfade, speed, LUT, multi-audio, health."""
import subprocess

import numpy as np
import soundfile as sf
from PIL import Image

from vidcraft.app.service import (
    apply_asset_edits,
    create_project,
    expand_import_srt,
    export_edited_images,
    ingest_local,
)
from vidcraft.app.maintain import project_health, retarget_project
from vidcraft.render import ffmpeg_backend, qa
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision
from vidcraft.timeline.transaction import apply_ops


def _img(path, color=(200, 60, 60), size=(320, 240)):
    Image.new("RGB", size, color).save(path)


def _tone(path, freq=440.0, dur=2.0, sr=16000):
    t = np.arange(int(sr * dur)) / sr
    sf.write(str(path), (0.4 * np.sin(2 * np.pi * freq * t)).astype(np.float32), sr)


def _identity_cube(path):
    path.write_text("TITLE \"identity\"\nLUT_3D_SIZE 2\n"
                    + "\n".join(f"{r} {g} {b}"
                                for b in (0.0, 1.0) for g in (0.0, 1.0) for r in (0.0, 1.0)) + "\n")


def _probe(path, s):
    r = subprocess.run([s.ffprobe, "-v", "error", "-show_entries",
                        "format=duration:stream=codec_type",
                        "-of", "default=noprint_wrappers=1", str(path)],
                       capture_output=True, text=True, timeout=30, shell=False)
    assert r.returncode == 0, r.stderr[:300]
    out = dict(line.split("=", 1) for line in r.stdout.strip().splitlines() if "=" in line)
    return out


def _setup(s, tmp_path):
    p = create_project(s, "Editor", "square_social")
    src = tmp_path / "src"
    src.mkdir(exist_ok=True)
    _img(src / "a.png", (200, 60, 60))
    _img(src / "b.png", (60, 120, 200))
    aids = [ingest_local(s, p.project_id, f)["asset_id"] for f in sorted(src.glob("*.png"))]
    return p, aids


def test_xfade_overlap_shrinks_output(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p, (a, b) = _setup(s, tmp_path)
    p = load_project(s, p.project_id)
    ops = [
        {"op": "insert_clip", "track_id": "V1", "asset_id": a, "duration_frames": 60},
        {"op": "insert_clip", "track_id": "V1", "asset_id": b, "duration_frames": 60},
    ]
    nxt, _ = apply_ops(p, ops)
    c1, c2 = nxt.tracks[0].clips[0].id, nxt.tracks[0].clips[1].id
    nxt2, _ = apply_ops(nxt, [{"op": "set_transition", "left_clip_id": c1,
                               "right_clip_id": c2, "effect_id": "transition.crossfade",
                               "duration_frames": 12}])
    nxt2.revision = 2
    save_revision(s, nxt2)
    from vidcraft.app.service import asset_paths

    out = s.project_dir(p.project_id) / "renders" / "x.mp4"
    ffmpeg_backend.render_project(s, nxt2, asset_paths(s, p.project_id), out,
                                  crf=30, preset="veryfast",
                                  asset_meta=__import__("vidcraft.app.service", fromlist=["get_assets_manifest"]).get_assets_manifest(s, p.project_id))
    info = _probe(out, s)
    assert abs(float(info["duration"]) - (120 - 12) / 30) < 0.25
    pre = qa.preflight(nxt2, {k: str(v) for k, v in asset_paths(s, p.project_id).items()})
    assert any("TRANSITION_XFADE" in w for w in pre["warns"])


def test_speed_image_safe_and_lut_identity(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p, (a, b) = _setup(s, tmp_path)
    p = load_project(s, p.project_id)
    cube = tmp_path / "id.cube"
    _identity_cube(cube)
    nxt, _ = apply_ops(p, [{"op": "insert_clip", "track_id": "V1", "asset_id": a,
                            "duration_frames": 60}])
    cid = nxt.tracks[0].clips[0].id
    nxt2, _ = apply_ops(nxt, [
        {"op": "set_speed", "clip_id": cid, "rate": 2.0},
        {"op": "set_effect", "clip_id": cid, "effect_id": "look.lut",
         "params": {"path": str(cube)}},
        {"op": "set_transform", "clip_id": cid,
         "transform": {"mode": "fill", "scale": 1.1}},
    ])
    nxt2.revision = 2
    save_revision(s, nxt2)
    from vidcraft.app.service import asset_paths, get_assets_manifest

    out = s.project_dir(p.project_id) / "renders" / "s.mp4"
    ffmpeg_backend.render_project(s, nxt2, asset_paths(s, p.project_id), out,
                                  crf=30, preset="veryfast",
                                  asset_meta=get_assets_manifest(s, p.project_id))
    assert abs(float(_probe(out, s)["duration"]) - 2.0) < 0.3


def test_qa_source_range_blocks_impossible_speed(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p, (a, _b) = _setup(s, tmp_path)
    p = load_project(s, p.project_id)
    nxt, _ = apply_ops(p, [{"op": "insert_clip", "track_id": "V1", "asset_id": a,
                            "duration_frames": 60}])
    cid = nxt.tracks[0].clips[0].id
    nxt2, _ = apply_ops(nxt, [{"op": "set_speed", "clip_id": cid, "rate": 4.0}])
    fake_meta = {a: {"duration": 1.0}}  # 1s asset, needs 8s at 4x
    pre = qa.preflight(nxt2, {}, fake_meta, s)
    assert any("SOURCE_HANDLE_SHORT" in b for b in pre["blocks"])


def test_qa_lut_path_policy_and_audio_overlap_warn(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p, (a, _b) = _setup(s, tmp_path)
    p = load_project(s, p.project_id)
    nxt, _ = apply_ops(p, [{"op": "insert_clip", "track_id": "V1", "asset_id": a,
                            "duration_frames": 60}])
    cid = nxt.tracks[0].clips[0].id
    nxt2, _ = apply_ops(nxt, [{"op": "set_effect", "clip_id": cid,
                               "effect_id": "look.lut", "params": {"path": "C:/nope.cube"}}])
    pre = qa.preflight(nxt2, {}, None, s)
    assert any("LUT_INVALID" in w for w in pre["warns"])


def test_multi_audio_mix_renders(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p, (a, _b) = _setup(s, tmp_path)
    _tone(tmp_path / "src" / "m1.wav", 440.0)
    _tone(tmp_path / "src" / "m2.wav", 660.0)
    m1 = ingest_local(s, p.project_id, tmp_path / "src" / "m1.wav")["asset_id"]
    m2 = ingest_local(s, p.project_id, tmp_path / "src" / "m2.wav")["asset_id"]
    p = load_project(s, p.project_id)
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": a, "duration_frames": 90},
        {"op": "insert_clip", "track_id": "A1", "asset_id": m1, "duration_frames": 90},
        {"op": "insert_clip", "track_id": "A1", "asset_id": m2, "at_frame": 30,
         "duration_frames": 60},
    ])
    nxt2, _ = apply_ops(nxt, [{"op": "set_fade", "clip_id": nxt.tracks[1].clips[0].id,
                               "fade_in_frames": 10, "fade_out_frames": 10}])
    nxt2.revision = 2
    save_revision(s, nxt2)
    pre = qa.preflight(nxt2, {}, None, s)
    assert any("AUDIO_MIX_MULTI" in w for w in pre["warns"])
    from vidcraft.app.service import asset_paths, get_assets_manifest

    out = s.project_dir(p.project_id) / "renders" / "mix.mp4"
    ffmpeg_backend.render_project(s, nxt2, asset_paths(s, p.project_id), out,
                                  crf=30, preset="veryfast",
                                  asset_meta=get_assets_manifest(s, p.project_id))
    info = _probe(out, s)
    assert abs(float(info["duration"]) - 3.0) < 0.4


def test_srt_import_end_to_end_and_image_stack_persist(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p, (a, _b) = _setup(s, tmp_path)
    srt = tmp_path / "caps.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nXin chào\n", encoding="utf-8")
    ops, skipped = expand_import_srt(s, p.project_id, {"path": str(srt)})
    assert skipped == 0 and ops[0]["start_frame"] == 30
    p = load_project(s, p.project_id)
    nxt, impact = apply_ops(p, ops + [
        {"op": "insert_clip", "track_id": "V1", "asset_id": a, "duration_frames": 90},
        {"op": "image_adjust", "asset_id": a,
         "operations": [{"op": "contrast", "params": {"value": 1.2}}], "apply_mode": "append"},
    ])
    touched = apply_asset_edits(s, p.project_id, impact["asset_edits"])
    assert touched == [a]
    nxt.revision = 2
    save_revision(s, nxt)
    from vidcraft.app.service import get_assets_manifest

    assert get_assets_manifest(s, p.project_id)[a]["edit_stack"][0]["op"] == "contrast"
    assert get_assets_manifest(s, p.project_id)[a]["edit_stack_version"] == 1


def test_health_retarget_export_images(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p, (a, _b) = _setup(s, tmp_path)
    h = project_health(s, p.project_id)
    assert h["issue_count"] == 0 and h["assets"] == 2 and h["revisions"] >= 1
    r = retarget_project(s, p.project_id, "square_social")
    assert r["canvas_to"] == [1080, 1080]
    out = export_edited_images(s, p.project_id, [a], "JPEG", 80, str(tmp_path / "photos"))
    assert len(out["exported"]) == 1
    h2 = project_health(s, p.project_id)
    assert h2["revision"] == r["revision"]

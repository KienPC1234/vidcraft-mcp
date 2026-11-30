"""Batch H: variable speed ramps (video + audio), validation gates."""
import subprocess

from vidcraft.app.service import asset_paths, get_assets_manifest, ingest_local
from vidcraft.app.projects import create_project
from vidcraft.render import ffmpeg_backend
from vidcraft.render import qa as QA
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision
from vidcraft.timeline.transaction import apply_ops


def _color_video(s, path, dur=4.0):
    r = subprocess.run([s.ffmpeg_bin, "-hide_banner", "-v", "error",
                        "-f", "lavfi", "-i",
                        f"color=c=blue:s=160x120:r=30:d={dur}",
                        "-f", "lavfi", "-i",
                        f"sine=frequency=440:duration={dur}",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-shortest", str(path)],
                       capture_output=True, text=True, timeout=60, shell=False)
    assert r.returncode == 0, r.stderr[:200]
    return path


def _dur(s, path):
    from vidcraft.media import probe as _probe

    return float(_probe.probe(s, path).get("duration", 0) or 0)


def _setup(s, tmp_path):
    p = create_project(s, "ramp", "square_social")
    vid = ingest_local(s, p.project_id, _color_video(s, tmp_path / "src.mp4"))["asset_id"]
    return load_project(s, p.project_id), vid


def test_ramp_video_renders(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p, vid = _setup(s, tmp_path)
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": vid, "duration_frames": 60},
    ])
    cid = nxt.track("V1").clips[0].id
    nxt2, _ = apply_ops(nxt, [
        {"op": "set_speed_curve", "clip_id": cid, "keyframes": [
            {"frame": 0, "rate": 1.0}, {"frame": 60, "rate": 2.0}]},
    ])
    assert nxt2.track("V1").clips[0].speed_curve[0]["rate"] == 1.0
    nxt2.revision = p.revision + 1
    save_revision(s, nxt2)
    meta = get_assets_manifest(s, p.project_id)
    pre = QA.preflight(nxt2, {k: str(v) for k, v in asset_paths(s, p.project_id).items()},
                       meta, s)
    assert pre["ok"], pre["blocks"]
    assert any("RAMP_APPROX" in w for w in pre["warns"])
    out = s.project_dir(p.project_id) / "renders" / "ramp.mp4"
    ffmpeg_backend.render_project(s, nxt2, asset_paths(s, p.project_id), out,
                                  crf=30, preset="veryfast")
    assert abs(_dur(s, out) - 2.0) < 0.4  # timeline unchanged by the ramp


def test_ramp_audio_renders(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p, vid = _setup(s, tmp_path)
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": vid, "duration_frames": 60},
        {"op": "insert_clip", "track_id": "A1", "asset_id": vid, "duration_frames": 60},
    ])
    aid = nxt.track("A1").clips[0].id
    nxt2, _ = apply_ops(nxt, [
        {"op": "set_speed_curve", "clip_id": aid, "interp": "hold", "keyframes": [
            {"frame": 0, "rate": 0.5}, {"frame": 30, "rate": 2.0}]},
    ])
    nxt2.revision = p.revision + 1
    save_revision(s, nxt2)
    out = s.project_dir(p.project_id) / "renders" / "rampa.mp4"
    ffmpeg_backend.render_project(s, nxt2, asset_paths(s, p.project_id), out,
                                  crf=30, preset="veryfast")
    assert abs(_dur(s, out) - 2.0) < 0.4


def test_ramp_with_motion_renders(tmp_path):
    # N1: motion composes with ramps (motion is output-space, stays exact).
    s = Settings(data_dir=tmp_path / "ws")
    p, vid = _setup(s, tmp_path)
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": vid, "duration_frames": 60},
    ])
    cid = nxt.track("V1").clips[0].id
    nxt2, _ = apply_ops(nxt, [
        {"op": "motion_add", "clip_id": cid, "property": "x", "keyframes": [
            {"frame": 0, "value": 0.0}, {"frame": 60, "value": 40.0}]},
        {"op": "set_speed_curve", "clip_id": cid, "keyframes": [
            {"frame": 0, "rate": 0.5}, {"frame": 60, "rate": 2.0}]},
    ])
    nxt2.revision = p.revision + 1
    save_revision(s, nxt2)
    meta = get_assets_manifest(s, p.project_id)
    pre = QA.preflight(nxt2, {k: str(v) for k, v in asset_paths(s, p.project_id).items()},
                       meta, s)
    assert pre["ok"], pre["blocks"]
    out = s.project_dir(p.project_id) / "renders" / "rampmotion.mp4"
    ffmpeg_backend.render_project(s, nxt2, asset_paths(s, p.project_id), out,
                                  crf=30, preset="veryfast")
    assert abs(_dur(s, out) - 2.0) < 0.4


def test_ramp_gates():
    from vidcraft.domain.models import Clip, Project, Track

    import pytest

    p = Project(project_id="p1", tracks=[
        Track(id="V1", type="video", clips=[
            Clip(id="c1", asset_id="a1", track_id="V1",
                 start_frame=0, duration_frames=60, src_in=0, src_out=60)]),
        Track(id="O1", type="overlay", clips=[
            Clip(id="c2", asset_id="a2", track_id="O1",
                 start_frame=0, duration_frames=60, src_in=0, src_out=60)]),
    ])
    # overlay ramp allowed since N2 (output window unchanged)
    q0, _ = apply_ops(p, [{"op": "set_speed_curve", "clip_id": "c2", "keyframes": [
        {"frame": 0, "rate": 1.0}, {"frame": 60, "rate": 2.0}]}])
    assert q0.track("O1").clips[0].speed_curve[1]["rate"] == 2.0
    # bad rate rejected with op_index
    with pytest.raises(Exception):
        apply_ops(p, [{"op": "set_speed_curve", "clip_id": "c1", "keyframes": [
            {"frame": 0, "rate": 1.0}, {"frame": 60, "rate": 9.0}]}])
    # motion + ramp compose (output-space keyframes): allowed since N1
    q, _ = apply_ops(p, [{"op": "motion_add", "clip_id": "c1", "property": "x",
                           "keyframes": [{"frame": 0, "value": 0.0},
                                         {"frame": 60, "value": 10.0}]}])
    q2, _ = apply_ops(q, [{"op": "set_speed_curve", "clip_id": "c1", "keyframes": [
        {"frame": 0, "rate": 1.0}, {"frame": 60, "rate": 2.0}]}])
    assert q2.track("V1").clips[0].speed_curve[1]["rate"] == 2.0
    assert q2.track("V1").clips[0].motion["x"][1]["value"] == 10.0
    # freeze/reverse + ramp still conflict (source-time ops)
    with pytest.raises(Exception):
        apply_ops(p, [{"op": "set_speed_curve", "clip_id": "c1", "keyframes": [
            {"frame": 0, "rate": 1.0}, {"frame": 60, "rate": 2.0}]},
            {"op": "set_effect", "clip_id": "c1", "effect_id": "time.freeze",
             "params": {"hold_frames": 30}}])
    # mount clip itself cannot ramp (ramp the nested clips instead)
    import copy as _copy

    pm = _copy.deepcopy(p)
    pm.track("V1").clips[0].sequence_id = "nested_x"
    with pytest.raises(Exception):
        apply_ops(pm, [{"op": "set_speed_curve", "clip_id": "c1", "keyframes": [
            {"frame": 0, "rate": 1.0}, {"frame": 60, "rate": 2.0}]}])


def test_nested_ramp_renders(tmp_path):
    # N3: a ramp inside a mounted project remaps to parent frames.
    from vidcraft.app.projects import create_project as _mk
    from vidcraft.app.service import asset_paths as _ap, get_assets_manifest as _gm

    s = Settings(data_dir=tmp_path / "ws")
    nested = _mk(s, "nramp", "square_social")
    vid = ingest_local(s, nested.project_id,
                       _color_video(s, tmp_path / "nsrc.mp4", dur=6.0))["asset_id"]
    nested = load_project(s, nested.project_id)
    nn, _ = apply_ops(nested, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": vid, "duration_frames": 90},
    ])
    ncid = nn.track("V1").clips[0].id
    nn2, _ = apply_ops(nn, [
        {"op": "set_speed_curve", "clip_id": ncid, "keyframes": [
            {"frame": 0, "rate": 0.5}, {"frame": 90, "rate": 1.5}]},
    ])
    nn2.revision = nested.revision + 1
    save_revision(s, nn2)
    parent = _mk(s, "pramp", "square_social")
    parent = load_project(s, parent.project_id)
    pn, _ = apply_ops(parent, [{"op": "mount_sequence", "track_id": "V1",
                                "project_id": nested.project_id,
                                "duration_frames": 90}])
    pn.revision = parent.revision + 1
    save_revision(s, pn)
    from vidcraft.app.sequences import build_render_context as _ctx

    ctx = _ctx(s, pn)
    assets = dict(_ap(s, pn.project_id))
    assets.update(ctx["assets"])
    meta = dict(_gm(s, pn.project_id))
    meta.update(ctx["meta"])
    pre = QA.preflight(pn, {k: str(v) for k, v in assets.items()}, meta, s,
                       seq=ctx or None)
    assert pre["ok"], pre["blocks"]
    assert any("RAMP_NESTED_REMAPPED" in w for w in pre["warns"])
    out = s.project_dir(pn.project_id) / "renders" / "nramp.mp4"
    ffmpeg_backend.render_project(s, pn, assets, out, crf=30, preset="veryfast",
                                  asset_meta=meta,
                                  sequences=ctx["projects"] or None)
    assert abs(_dur(s, out) - 3.0) < 0.4

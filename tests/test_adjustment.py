"""Adjustment layers: timeline-range grades applied over the composite."""
import subprocess

import cv2

from vidcraft.app.service import asset_paths, get_assets_manifest, ingest_local
from vidcraft.app.projects import create_project
from vidcraft.render import ffmpeg_backend
from vidcraft.render import qa as QA
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision
from vidcraft.timeline.transaction import apply_ops


def _color_video(s, path, color="red", dur=2.0):
    r = subprocess.run([s.ffmpeg_bin, "-hide_banner", "-v", "error",
                        "-f", "lavfi", "-i",
                        f"color=c={color}:s=160x120:r=30:d={dur}",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)],
                       capture_output=True, text=True, timeout=60, shell=False)
    assert r.returncode == 0, r.stderr[:200]
    return path


def _mean(path, at_sec):
    cap = cv2.VideoCapture(str(path))
    assert cap.isOpened()
    cap.set(cv2.CAP_PROP_POS_MSEC, at_sec * 1000)
    ok, frame = cap.read()
    cap.release()
    assert ok and frame is not None
    return float(frame.mean())


def test_adjustment_grade_mid_timeline(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p = create_project(s, "adj", "square_social")
    vid = ingest_local(s, p.project_id, _color_video(s, tmp_path / "c.mp4"))["asset_id"]
    p = load_project(s, p.project_id)
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": vid, "duration_frames": 60},
        {"op": "add_track", "track_id": "G1", "type": "adjustment"},
        {"op": "insert_clip", "track_id": "G1", "asset_id": "",
         "at_frame": 15, "duration_frames": 30},
    ])
    gid = nxt.track("G1").clips[0].id
    nxt2, _ = apply_ops(nxt, [
        {"op": "set_effect", "clip_id": gid, "effect_id": "look.brightness_contrast",
         "params": {"brightness": -0.5, "contrast": 1.0}},
    ])
    meta = get_assets_manifest(s, p.project_id)
    pre = QA.preflight(nxt2, {k: str(v) for k, v in asset_paths(s, p.project_id).items()},
                       meta, s)
    assert pre["ok"], pre["blocks"]
    nxt2.revision = p.revision + 1
    save_revision(s, nxt2)
    out = s.project_dir(p.project_id) / "renders" / "adj.mp4"
    ffmpeg_backend.render_project(s, nxt2, asset_paths(s, p.project_id), out,
                                  crf=30, preset="veryfast", asset_meta=meta)
    early, mid = _mean(out, 0.25), _mean(out, 1.0)
    assert early > 60  # ungraded red frame stays bright
    assert mid < early - 20  # graded middle is darker

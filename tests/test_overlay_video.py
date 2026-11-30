"""Batch G: video overlays render picture (audio honestly ignored with warn)."""
import subprocess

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


def _dur(s, path):
    from vidcraft.media import probe as _probe

    return float(_probe.probe(s, path).get("duration", 0) or 0)


def test_video_overlay_renders(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p = create_project(s, "ov", "square_social")
    base = ingest_local(s, p.project_id, _color_video(s, tmp_path / "base.mp4", "blue"))["asset_id"]
    pip = ingest_local(s, p.project_id, _color_video(s, tmp_path / "pip.mp4", "red"))["asset_id"]
    p = load_project(s, p.project_id)
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": base, "duration_frames": 60},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "insert_clip", "track_id": "O1", "asset_id": pip, "duration_frames": 60},
    ])
    nxt.revision = p.revision + 1
    save_revision(s, nxt)
    meta = get_assets_manifest(s, p.project_id)
    pre = QA.preflight(nxt, {k: str(v) for k, v in asset_paths(s, p.project_id).items()},
                       meta, s)
    assert pre["ok"], pre["blocks"]
    assert not any("OVERLAY_VIDEO_SKIPPED" in w for w in pre["warns"])
    out = s.project_dir(p.project_id) / "renders" / "ov.mp4"
    ffmpeg_backend.render_project(s, nxt, asset_paths(s, p.project_id), out,
                                  crf=30, preset="veryfast")
    assert abs(_dur(s, out) - 2.0) < 0.4

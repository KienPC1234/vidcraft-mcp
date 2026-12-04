"""JPEG/full-range sources must deliver limited-range yuv420p."""
from __future__ import annotations

import subprocess
from pathlib import Path

from PIL import Image

from vidcraft.app.assets import asset_paths, get_assets_manifest, ingest_local
from vidcraft.app.projects import create_project
from vidcraft.domain.models import Clip
from vidcraft.render import ffmpeg_backend
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision


def test_jpeg_source_delivers_limited_range_yuv420p(tmp_path: Path):
    s = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))
    p = create_project(s, "jpeg range")
    p.canvas.width, p.canvas.height = 160, 90
    save_revision(s, p)
    jpg = tmp_path / "full_range.jpg"
    Image.new("RGB", (160, 90), (200, 40, 40)).save(jpg, format="JPEG")
    aid = ingest_local(s, p.project_id, jpg)["asset_id"]
    p = load_project(s, p.project_id)
    for track in p.tracks:
        if track.id == "V1":
            track.clips.append(Clip(
                id="jpeg", asset_id=aid, track_id="V1", start_frame=0,
                duration_frames=12, src_out=12))
    save_revision(s, p)
    p = load_project(s, p.project_id)
    out = s.project_dir(p.project_id) / "exports" / "range.mp4"
    ffmpeg_backend.render_project(
        s, p, asset_paths(s, p.project_id), out, crf=23,
        preset="veryfast", asset_meta=get_assets_manifest(s, p.project_id))
    proc = subprocess.run(
        [s.ffprobe_bin, "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=pix_fmt", "-of",
         "default=nw=1:nk=1", str(out)],
        capture_output=True, text=True, timeout=30, shell=False)
    assert proc.returncode == 0, proc.stderr[-300:]
    assert proc.stdout.strip() == "yuv420p"

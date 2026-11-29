"""Golden M1: 2 images + PiP overlay + Vietnamese title + gap -> decodable mp4.

Covers master M1 exit (2 clips + overlay) + D0 (title position + Unicode).
"""
import subprocess

from PIL import Image

from vidcraft.app.service import asset_paths, create_project, ingest_local
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision
from vidcraft.render import ffmpeg_backend
from vidcraft.timeline.transaction import apply_ops


def _img(path, color, size=(640, 360)):
    Image.new("RGB", size, color).save(path)


def test_golden_overlay_text_gap(tmp_path):
    s = Settings(data_dir=tmp_path / "projects")
    p = create_project(s, "golden", "youtube_landscape")
    src = tmp_path / "src"
    src.mkdir()
    _img(src / "a.png", (200, 60, 60))
    _img(src / "b.png", (60, 120, 200))
    _img(src / "logo.png", (60, 200, 120), (200, 200))
    aids = [ingest_local(s, p.project_id, f)["asset_id"] for f in sorted(src.glob("*.png"))]
    # aids sorted: a, b, logo
    a, b, logo = aids
    p = load_project(s, p.project_id)
    ops = [
        {"op": "insert_clip", "track_id": "V1", "asset_id": a, "duration_frames": 30},
        # gap of 15 frames (black filler) before second clip
        {"op": "insert_clip", "track_id": "V1", "asset_id": b, "at_frame": 45, "duration_frames": 30},
        {"op": "add_text", "track_id": "T1", "text": "Ngày 1 ở Đà Lạt",
         "start_frame": 0, "duration_frames": 60, "style_id": "caption.punchy_vi"},
    ]
    nxt, _ = apply_ops(p, ops)
    # overlay PiP lives on V2 (created on demand via track switch)
    from vidcraft.domain.models import Track as _T
    nxt.tracks.append(_T(id="V2", type="overlay"))
    nxt2, _ = apply_ops(nxt, [{"op": "insert_clip", "track_id": "V2",
                               "asset_id": logo, "duration_frames": 60}])
    nxt2.revision = p.revision + 1
    save_revision(s, nxt2)
    out = s.project_dir(p.project_id) / "renders" / "golden.mp4"
    ffmpeg_backend.render_project(s, nxt2, asset_paths(s, p.project_id), out,
                                  crf=28, preset="veryfast")
    assert out.exists() and out.stat().st_size > 5000
    # decodable + duration ≈ (45+30)/30 = 2.5s
    r = subprocess.run([s.ffprobe, "-v", "error", "-show_entries", "format=duration",
                        "-of", "default=noprint_wrappers=1:nokey=1", str(out)],
                       capture_output=True, text=True, timeout=30, shell=False)
    assert r.returncode == 0
    assert abs(float(r.stdout.strip()) - 2.5) < 0.3

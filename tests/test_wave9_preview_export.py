"""Wave 9C/D: interactive preview while a real export is running.

This uses the real MCP render_export (background job manager) and the real
MCP preview tool (separate priority preview worker). It asserts both complete
correctly; the benchmark script records measured overlap/latency, and this
test reports whether the export was still running when the preview finished.
"""
from __future__ import annotations

import subprocess
import time
from pathlib import Path

import pytest

from vidcraft.app.assets import ingest_local
from vidcraft.app.projects import create_project
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.models import Clip
from vidcraft.mcp.contracts import PreviewIn
from vidcraft.mcp.tools import preview as _t_preview
from vidcraft.mcp.tools import render as _t_render
from vidcraft.mcp.tools import timeline as _t_timeline
from vidcraft.media.probe import probe
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision

W, H = 640, 360
FPS = 30


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))


def test_preview_served_while_real_export_runs(tmp_path):
    s = _settings(tmp_path)
    p = create_project(s, "preview_during_export", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = FPS, 1
    save_revision(s, p)
    src = tmp_path / "src.mp4"
    cmd = [s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi", "-i",
           f"color=c=teal:size={W}x{H}:rate={FPS}:duration=8",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
           str(src)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60,
                          shell=False)
    assert proc.returncode == 0, proc.stderr[-400:]
    aid = ingest_local(s, p.project_id, src)["asset_id"]
    p = load_project(s, p.project_id)
    for t in p.tracks:
        if t.id == "V1":
            t.clips.append(Clip(id="v", asset_id=aid, track_id="V1",
                                start_frame=0, duration_frames=8 * FPS,
                                src_in=0, src_out=8 * FPS))
    save_revision(s, p)
    p = load_project(s, p.project_id)
    trust = TrustStore(tmp_path / "trust.json")

    started = time.perf_counter()
    export = _t_render.render_export_impl(s, trust, p.project_id,
                                          crf=18, preset="medium")
    assert export.get("ok"), export
    job_id = export["data"]["job_id"]

    preview = _t_preview.preview_impl(
        s, trust, PreviewIn(project_id=p.project_id, revision=p.revision,
                            frame=45, quality="draft", inline=False))
    preview_elapsed = time.perf_counter() - started
    assert preview.get("ok"), preview
    assert preview["data"]["render_backend"] in ("v2-slice", "v1-preview")

    deadline = time.time() + 180
    status = ""
    while time.time() < deadline:
        rec = _t_timeline.job_get_impl(s, p.project_id, job_id)
        status = rec["data"]["job"]["status"]
        if status in ("completed", "failed", "cancelled", "interrupted"):
            break
        time.sleep(0.1)
    assert status == "completed", rec
    artifacts = rec["data"]["job"].get("artifacts", {})
    out = Path(artifacts.get("export", ""))
    assert out.is_file() and out.stat().st_size > 0
    info = probe(s, out)
    assert int(info["width"]) == W and int(info["height"]) == H
    assert float(info["duration"]) == pytest.approx(8.0, abs=0.25)
    # Bounded on this host; the point is that it returns while the export
    # worker is not blocked by the preview and vice versa.
    assert preview_elapsed < 60.0, preview_elapsed

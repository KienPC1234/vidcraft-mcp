"""Post-export delivery verification (audit P3): wrong profile fails the job,
silent footage is reported honestly instead of as an audio error.
"""

from __future__ import annotations

import shutil
import subprocess
import time

import pytest
from PIL import Image

from vidcraft.app.projects import create_project
from vidcraft.app.service import ingest_local
from vidcraft.mcp import server as mcp_server
from vidcraft.render import qa
from vidcraft.settings import Settings
from vidcraft.storage.jobs import get_job

ffmpeg = shutil.which("ffmpeg")
ffprobe = shutil.which("ffprobe")
needs_ffmpeg = pytest.mark.skipif(not ffmpeg or not ffprobe,
                                  reason="needs real ffmpeg/ffprobe")


def _render_one(tmp_path, monkeypatch, name="dqa"):
    ws = tmp_path / "ws"
    s = Settings(data_dir=ws)
    monkeypatch.setattr(mcp_server, "SETTINGS", s)
    p = create_project(s, name, "youtube_landscape")
    img = tmp_path / "i.png"
    Image.new("RGB", (640, 360), (10, 120, 200)).save(img)
    aid = ingest_local(s, p.project_id, img)["asset_id"]
    rec = mcp_server.timeline_patch(mcp_server.PatchIn(
        project_id=p.project_id, base_revision=1,
        ops=[{"op": "insert_clip", "track_id": "V1", "asset_id": aid,
              "duration_frames": 30}]))
    assert rec["ok"], rec
    out = mcp_server.render_export(p.project_id)
    job_id = out["data"]["job_id"]
    for _ in range(240):
        job = get_job(s, p.project_id, job_id)
        if job["status"] in ("completed", "failed", "cancelled", "interrupted"):
            break
        time.sleep(0.25)
    return s, p, job


@needs_ffmpeg
def test_export_verifies_requested_delivery(tmp_path, monkeypatch):
    _s, _p, job = _render_one(tmp_path, monkeypatch)
    assert job["status"] == "completed", job.get("error")
    dqa = job["artifacts"]["delivery_qa"]
    assert dqa["ok"] is True
    names = {c["name"] for c in dqa["checks"]}
    assert {"vcodec", "width", "height", "fps", "pix_fmt", "duration_sec"} <= names
    # Silent project: honest "audio_absent", never a decode error.
    kinds = {i["kind"] for i in dqa["issues"]}
    assert "audio_unchecked" not in kinds
    assert "audio_absent" in kinds


@needs_ffmpeg
def test_wrong_delivery_profile_blocks(tmp_path):
    s = Settings(data_dir=tmp_path / "ws2")
    art = tmp_path / "clip.mp4"
    subprocess.run([ffmpeg, "-y", "-v", "error", "-f", "lavfi",
                    "-i", "testsrc=rate=30:size=320x240:duration=1",
                    "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", str(art)], check=True, timeout=120)
    bad = qa.post_export(s, art, "final", expected={
        "vcodec": "hevc", "width": 1920, "height": 1080,
        "fps": "30/1", "duration_sec": 1.0, "duration_tolerance": 0.2})
    assert bad["ok"] is False
    joined = " ".join(bad["blocks"])
    assert "vcodec" in joined and "width" in joined and "height" in joined

    good = qa.post_export(s, art, "final", expected={
        "vcodec": "h264", "width": 320, "height": 240,
        "fps": "30/1", "duration_sec": 1.0, "duration_tolerance": 0.2})
    assert good["ok"] is True, good["blocks"]

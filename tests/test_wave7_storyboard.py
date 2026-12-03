"""W7-04: storyboard reuses delivery-tagged previews (regression).

``render_storyboard`` used to look only for ``renders/preview_r<N>.mp4``,
but explicit delivery overrides write ``preview_r<N>_{tag}.ext``
(``mcp/tools/common.py::queue_render``). The storyboard therefore queued a
redundant default render even when a usable tagged preview existed. Fixed
by ``find_existing_preview`` (default name + sidecar match, else newest
sidecar-matching tagged preview).

Both tests run the real MCP surface end to end (lavfi fixture, real
ffmpeg render, real sidecar) — no mocks.
"""
from __future__ import annotations

import subprocess
import time
from pathlib import Path

from vidcraft.mcp import server as mcp_server
from vidcraft.settings import Settings


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws",
                    allowed_roots=(tmp_path.resolve(),))


def _lavfi(s: Settings, dest: Path) -> Path:
    cmd = [s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi",
           "-i", "testsrc2=size=320x180:rate=30:duration=3",
           "-pix_fmt", "yuv420p", "-c:v", "libx264",
           "-preset", "ultrafast", str(dest)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                          shell=False)
    assert proc.returncode == 0, proc.stderr[-500:]
    return dest


def _make_project_with_clip(s, tmp_path) -> tuple[str, int]:
    created = mcp_server.project_create(
        mcp_server.ProjectCreateIn(name="w704", profile="square_social"))
    assert created["ok"], created
    pid = created["data"]["project_id"]
    footage = _lavfi(s, tmp_path / "src.mp4")
    ingested = mcp_server.asset_ingest(mcp_server.AssetIngestIn(
        project_id=pid, path=str(footage)))
    assert ingested["ok"], ingested
    aid = ingested["data"]["asset"]["asset_id"]
    patched = mcp_server.timeline_patch(mcp_server.PatchIn(
        project_id=pid, base_revision=1,
        ops=[{"op": "insert_clip", "track_id": "V1",
              "asset_id": aid, "duration_frames": 90}],
        request_id="w704"))
    assert patched["ok"], patched
    return pid, patched["revision"]


def _poll(pid: str, job_id: str, timeout_s: float = 240.0) -> dict:
    deadline = time.monotonic() + timeout_s
    while True:
        res = mcp_server.job_get(pid, job_id)
        assert res["ok"], res
        job = res["data"]["job"]
        if job["status"] in ("completed", "failed", "cancelled",
                              "interrupted"):
            return job
        assert time.monotonic() < deadline, f"job timed out: {job_id}"
        time.sleep(0.5)


def test_storyboard_reuses_tagged_preview(tmp_path, monkeypatch):
    """Explicit-delivery preview (tagged file) is reused, not re-rendered."""
    s = _settings(tmp_path)
    monkeypatch.setattr(mcp_server, "SETTINGS", s)
    pid, rev = _make_project_with_clip(s, tmp_path)

    # Non-default delivery (crf=28 != kind default 30) -> tagged file.
    queued = mcp_server.render_preview(pid, crf=28)
    assert queued["ok"], queued
    job = _poll(pid, queued["data"]["job_id"])
    assert job["status"] == "completed", job.get("error")

    renders = list((s.project_dir(pid) / "renders").glob(f"preview_r{rev}_*"))
    tagged = [p for p in renders if not p.name.endswith(".sig.json")]
    assert tagged, f"expected a tagged preview, got {renders}"

    sheet = mcp_server.render_storyboard(pid, n=4)
    assert sheet["ok"], sheet
    assert "job_id" not in sheet["data"], (
        f"storyboard queued a redundant render: {sheet['data'].keys()}")
    assert Path(sheet["data"]["sheet"]).is_file()
    assert Path(sheet["data"]["video"]) in tagged


def test_storyboard_still_queues_without_preview(tmp_path, monkeypatch):
    """No preview at all -> storyboard queues (behavior preserved)."""
    s = _settings(tmp_path)
    monkeypatch.setattr(mcp_server, "SETTINGS", s)
    pid, _rev = _make_project_with_clip(s, tmp_path)

    res = mcp_server.render_storyboard(pid, n=2)
    assert res["ok"], res
    assert "job_id" in res["data"], res["data"].keys()
    assert "verifiable preview" in res.get("note", "")

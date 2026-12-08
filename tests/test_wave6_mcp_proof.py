"""W6-01: public MCP integration proof — the whole flow through server tools.

An external MCP client only sees ``mcp.server`` functions. This module
drives them exclusively (plus lavfi fixture generation): project_create ->
asset_ingest -> timeline_patch -> footage_storyboard -> project_maintain
(export_images) -> render_export (background worker, job_get poll) ->
decodable MP4. The VCM slice adds codevideo build/validate/trust_request
(+ out-of-band CLI approval, which by design never crosses MCP) ->
codevideo preview frame -> timeline_patch add_vcm_clip -> export.

No direct ``apply_ops``/``ffmpeg_backend``/``prepare_codevideo_project``
calls: any gap here is a real MCP-surface gap, asserted honestly.
"""
from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import cv2
import pytest
from PIL import Image

from vidcraft.codevideo.package import build_package, inspect_package
from vidcraft.codevideo.trust import TrustStore
from vidcraft.mcp import server as mcp_server
from vidcraft.render.browser_executor import BrowserExecutor
from vidcraft.settings import Settings
from vidcraft.storage.jobs import get_job

requires_browser = pytest.mark.skipif(
    not BrowserExecutor.probe()["configured"],
    reason="Playwright's managed Chromium is not configured",
)


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws",
                    allowed_roots=(tmp_path.resolve(),))


def _lavfi(s: Settings, dest: Path, src: str, extra: list[str]) -> Path:
    cmd = [s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi", "-i", src]
    cmd += extra + [str(dest)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                          shell=False)
    assert proc.returncode == 0, proc.stderr[-500:]
    return dest


def _poll_export(s: Settings, project_id: str, job_id: str,
                 timeout_s: float = 240.0) -> dict:
    deadline = time.monotonic() + timeout_s
    while True:
        job = get_job(s, project_id, job_id)
        if job["status"] in ("completed", "failed", "cancelled",
                             "interrupted"):
            return job
        assert time.monotonic() < deadline, f"export timed out: {job_id}"
        time.sleep(0.5)


def test_mcp_footage_flow_create_to_export(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    monkeypatch.setattr(mcp_server, "SETTINGS", s)
    created = mcp_server.project_create(
        mcp_server.ProjectCreateIn(name="mcp_proof", profile="square_social"))
    assert created["ok"], created
    pid = created["data"]["project_id"]

    footage = _lavfi(s, tmp_path / "src.mp4",
                     "testsrc2=size=320x180:rate=30:duration=3",
                     ["-pix_fmt", "yuv420p", "-c:v", "libx264",
                      "-preset", "ultrafast"])
    logo = tmp_path / "logo.png"
    Image.new("RGB", (120, 90), (20, 200, 60)).save(logo)
    ingested = mcp_server.asset_ingest(mcp_server.AssetIngestIn(
        project_id=pid, path=str(footage)))
    assert ingested["ok"], ingested
    footage_id = ingested["data"]["asset"]["asset_id"]
    logo_ingested = mcp_server.asset_ingest(mcp_server.AssetIngestIn(
        project_id=pid, path=str(logo)))
    assert logo_ingested["ok"], logo_ingested
    assert logo_ingested["data"]["asset"]["asset_id"]

    patched = mcp_server.timeline_patch(mcp_server.PatchIn(
        project_id=pid, base_revision=1,
        ops=[{"op": "insert_clip", "track_id": "V1",
              "asset_id": footage_id, "duration_frames": 90}]))
    assert patched["ok"], patched
    assert patched["revision"] == 2

    summary = mcp_server.timeline_get(pid, summary=True)
    assert summary["ok"], summary

    board = mcp_server.footage_storyboard(
        mcp_server.FootageStoryboardIn(project_id=pid, asset_id=footage_id))
    assert board["ok"], board
    assert Path(board["data"]["image"]).is_file()
    filename = board["data"]["image_uri"].rsplit("/", 1)[-1]
    assert mcp_server.frame_screenshot(pid, "footage", filename).startswith(b"\x89PNG")

    stills = mcp_server.project_maintain(mcp_server.MaintainIn(
        project_id=pid, action="export_images", format="JPEG"))
    assert stills["ok"], stills
    exported = stills["data"]["exported"]
    assert exported, stills
    first = exported[0]["file"]
    assert Path(first).is_file() and Path(first).stat().st_size > 0

    queued = mcp_server.render_export(pid, crf=30, preset="ultrafast")
    assert queued["ok"], queued
    job = _poll_export(s, pid, queued["data"]["job_id"])
    assert job["status"] == "completed", job.get("error")
    artifacts = job["artifacts"]
    video_path = artifacts.get("video") or artifacts.get("export") or ""
    if isinstance(video_path, dict):
        video_path = video_path.get("path", "")
    assert video_path and Path(video_path).is_file(), artifacts
    cap = cv2.VideoCapture(str(video_path))
    try:
        count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        ok, frame = cap.read()
    finally:
        cap.release()
    assert ok and count == 90
    assert int(frame.sum()) > 0


@requires_browser
def test_mcp_vcm_flow_build_trust_preview_place(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    monkeypatch.setattr(mcp_server, "SETTINGS", s)
    store = TrustStore(tmp_path / "trust.json")
    monkeypatch.setattr(mcp_server, "TRUST_STORE", store)

    created = mcp_server.project_create(
        mcp_server.ProjectCreateIn(name="mcp_vcm", profile="square_social"))
    assert created["ok"], created
    pid = created["data"]["project_id"]

    src = tmp_path / "badge"
    (src / "src").mkdir(parents=True)
    manifest = {
        "format": "vidcraft.composition", "format_version": "1.1.0-draft",
        "id": "org.vidcraft.tests.mcp", "version": "1.0.0",
        "runtime": {"type": "browser-html", "entry": "src/index.html"},
        "canvas": {"width": 320, "height": 180,
                   "fps": {"num": 30, "den": 1}, "duration_frames": 30,
                   "alpha_mode": "straight"},
        "entrypoints": [{
            "id": "badge", "role": "overlay", "entry": "src/index.html",
            "output_ports": [{"name": "rgba", "type": "video_frame"}]}],
        "media_bindings": [], "dependencies": [], "assets": [],
        "capabilities": ["rgba-output"], "license": "Apache-2.0",
    }
    (src / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (src / "src" / "index.html").write_text(
        "<!doctype html><html><body style='margin:0'>"
        "<div style='width:80px;height:80px;background:#ff0000'></div>"
        "<script>window.VidCraft={seek:async()=>{}};</script>"
        "</body></html>", encoding="utf-8")
    package = build_package(src, tmp_path / "badge.vcm")
    info = inspect_package(package)

    validated = mcp_server.codevideo(
        mcp_server.CodeVideoIn(action="validate", path=str(package)))
    assert validated["ok"], validated
    assert validated["data"]["sha256"] == info["sha256"]

    requested = mcp_server.codevideo(mcp_server.CodeVideoIn(
        action="trust_request", hash=f"sha256:{info['sha256']}",
        package_id="org.vidcraft.tests.mcp"))
    assert requested["ok"], requested
    assert store.is_trusted(info["sha256"]) is False
    # Approval is CLI-only by design (never an MCP action): the test
    # harness performs the out-of-band human step here.
    store.approve(info["sha256"], package_id="org.vidcraft.tests.mcp")

    # Package must live under the project's modules dir for preview/place.
    modules = s.project_dir(pid) / ".vidcraft" / "modules"
    modules.mkdir(parents=True, exist_ok=True)
    import shutil
    shutil.copy(package, modules / "badge.vcm")
    previewed = mcp_server.codevideo(mcp_server.CodeVideoIn(
        action="preview", project_id=pid, path=str(package),
        frame=0, entrypoint="badge"))
    assert previewed["ok"], previewed
    assert Path(previewed["data"]["path"]).is_file()

    footage = _lavfi(s, tmp_path / "bg.mp4",
                     "testsrc2=size=320x180:rate=30:duration=3",
                     ["-pix_fmt", "yuv420p", "-c:v", "libx264",
                      "-preset", "ultrafast"])
    ingested = mcp_server.asset_ingest(mcp_server.AssetIngestIn(
        project_id=pid, path=str(footage)))
    assert ingested["ok"], ingested
    placed = mcp_server.timeline_patch(mcp_server.PatchIn(
        project_id=pid, base_revision=1,
        ops=[
            {"op": "insert_clip", "track_id": "V1",
             "asset_id": ingested["data"]["asset"]["asset_id"],
             "duration_frames": 60},
            {"op": "add_track", "track_id": "O1", "type": "overlay"},
            {"op": "add_vcm_clip", "track_id": "O1",
             "module_id": "org.vidcraft.tests.mcp",
             "module_hash": f"sha256:{info['sha256']}",
             "entrypoint": "badge", "duration_frames": 30},
        ]))
    assert placed["ok"], placed

    queued = mcp_server.render_export(pid, crf=30, preset="ultrafast")
    assert queued["ok"], queued
    job = _poll_export(s, pid, queued["data"]["job_id"])
    assert job["status"] == "completed", job.get("error")


def test_mcp_export_with_transition_passes_delivery(tmp_path, monkeypatch):
    """F1 regression (found by W6-05 evals): a transition timeline exported
    through MCP failed delivery verification — the backend folds the xfade
    overlap (78f) while the check expected the authored duration (90f).

    The backend now reports the exact applied fold via the render record.
    """
    s = _settings(tmp_path)
    monkeypatch.setattr(mcp_server, "SETTINGS", s)
    created = mcp_server.project_create(
        mcp_server.ProjectCreateIn(name="mcp_xfade", profile="square_social"))
    assert created["ok"], created
    pid = created["data"]["project_id"]

    a_png = tmp_path / "a.png"
    Image.new("RGB", (320, 180), (200, 40, 40)).save(a_png)
    b_png = tmp_path / "b.png"
    Image.new("RGB", (320, 180), (40, 40, 200)).save(b_png)
    a_id = mcp_server.asset_ingest(mcp_server.AssetIngestIn(
        project_id=pid, path=str(a_png)))["data"]["asset"]["asset_id"]
    b_id = mcp_server.asset_ingest(mcp_server.AssetIngestIn(
        project_id=pid, path=str(b_png)))["data"]["asset"]["asset_id"]

    patched = mcp_server.timeline_patch(mcp_server.PatchIn(
        project_id=pid, base_revision=1,
        ops=[{"op": "insert_clip", "track_id": "V1", "asset_id": a_id,
              "duration_frames": 45},
             {"op": "insert_clip", "track_id": "V1", "asset_id": b_id,
              "duration_frames": 45}]))
    assert patched["ok"], patched
    v1 = mcp_server.timeline_get(pid, summary=False)["data"]["tracks"][0]["clips"]
    cliff, cright = v1[0]["id"], v1[1]["id"]
    patched2 = mcp_server.timeline_patch(mcp_server.PatchIn(
        project_id=pid, base_revision=patched["revision"],
        ops=[{"op": "set_transition", "left_clip_id": cliff,
              "right_clip_id": cright, "effect_id": "transition.crossfade",
              "duration_frames": 12}]))
    assert patched2["ok"], patched2

    queued = mcp_server.render_export(pid, crf=30, preset="ultrafast")
    assert queued["ok"], queued
    job = _poll_export(s, pid, queued["data"]["job_id"])
    assert job["status"] == "completed", job.get("error")
    artifacts = job["artifacts"]
    video_path = artifacts.get("video") or artifacts.get("export") or ""
    if isinstance(video_path, dict):
        video_path = video_path.get("path", "")
    assert video_path and Path(video_path).is_file(), artifacts
    cap = cv2.VideoCapture(str(video_path))
    try:
        count = 0
        while True:
            ok, _ = cap.read()
            if not ok:
                break
            count += 1
    finally:
        cap.release()
    assert count == 78  # 45 + 45 - 12 overlap folded by the backend

"""Core editing independence from optional creative runtimes.

Two scenarios run in fresh subprocesses (sys.modules poisoning must not leak
into the pytest process):

A. Optional runtime packages are unavailable (Playwright, Remotion, AI/model
   packages) while VidCraft core is fully importable.
B. The custom VCM execution implementation (browser executor, codevideo
   renderer, frame FX) is unavailable while shared `.vcm` infrastructure
   (manifest/package/trust) remains.

In both scenarios ordinary editing must work: MCP server and tool profiles,
project creation, media ingestion, timeline/text edits, preview, preflight,
FFmpeg export, project reopen and packaging.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src"

_WORKER = r'''
import asyncio, json, os, subprocess, sys, tempfile, zipfile
from pathlib import Path

blocked = json.loads(os.environ["VC_BLOCKED_MODULES"])
for name in blocked:
    sys.modules[name] = None

def assert_blocked_unloaded(stage):
    loaded = [m for m in blocked if sys.modules.get(m) is not None]
    assert not loaded, f"{stage}: blocked modules were imported: {loaded}"

from vidcraft.mcp.server import create_server
from fastmcp import Client

async def _tool_counts():
    counts = {}
    for mode in ("full", "simple"):
        srv = create_server(mode)
        async with Client(srv) as client:
            counts[mode] = [t.name for t in await client.list_tools()]
    return counts

counts = asyncio.run(_tool_counts())
assert len(counts["full"]) == 42, len(counts["full"])
assert len(counts["simple"]) == 10, len(counts["simple"])
assert_blocked_unloaded("mcp server import")

from vidcraft.app.projects import create_project
from vidcraft.app.service import asset_paths
from vidcraft.app.assets import get_assets_manifest, ingest_local
from vidcraft.app.maintain import package_project, validate_package
from vidcraft.preview.contracts import PreviewContext
from vidcraft.preview.service import get_service
from vidcraft.render import ffmpeg_backend
from vidcraft.render import qa as QA
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision
from vidcraft.timeline.transaction import apply_ops

tmp = Path(tempfile.mkdtemp(prefix="vidcraft-core-indep-"))
s = Settings(data_dir=tmp / "ws", allowed_roots=(tmp.resolve(),))
clip = tmp / "clip.mp4"
subprocess.run([s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi", "-i",
                "testsrc2=s=160x120:r=30:d=2", "-c:v", "libx264",
                "-pix_fmt", "yuv420p", str(clip)], check=True)

p = create_project(s, "independence", "square_social")
asset_id = ingest_local(s, p.project_id, clip)["asset_id"]
p = load_project(s, p.project_id)
nxt, _ = apply_ops(p, [
    {"op": "insert_clip", "track_id": "V1", "asset_id": asset_id, "duration_frames": 45},
    {"op": "add_text", "track_id": "T1", "text": "Xin chào Đà Lạt",
     "start_frame": 5, "duration_frames": 25},
])
nxt.revision = p.revision + 1
save_revision(s, nxt)
p = load_project(s, p.project_id)
assert p.track("V1").clips and p.track("T1").clips

meta = get_assets_manifest(s, p.project_id)
assets = asset_paths(s, p.project_id)
result = get_service(s).frame(
    p, assets, meta, 10, quality="standard", context=PreviewContext(timeout_ms=60000),
)
assert result.frame_index == 10 and result.revision == p.revision
assert_blocked_unloaded("preview")

pre = QA.preflight(p, {k: str(v) for k, v in assets.items()}, meta, s)
assert pre["ok"], pre.get("blocks")
out = s.project_dir(p.project_id) / "renders" / "independence.mp4"
ffmpeg_backend.render_project(s, p, assets, out, crf=30, preset="veryfast", asset_meta=meta)
assert out.exists() and out.stat().st_size > 0

reopened = load_project(s, p.project_id)
assert reopened.revision == p.revision
assert reopened.track("T1").clips[0].text == "Xin chào Đà Lạt"

packaged = package_project(s, p.project_id, str(tmp / "handoff.zip"))
zip_path = Path(packaged.get("path") or packaged.get("package_path") or tmp / "handoff.zip")
assert zip_path.exists(), packaged
assert zipfile.is_zipfile(zip_path)
assert isinstance(validate_package(zip_path), dict)
assert_blocked_unloaded("export/package")
print("OK", json.dumps({"full": len(counts["full"]), "simple": len(counts["simple"])}))
'''


def _run_worker(blocked: list[str]) -> str:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC) + os.pathsep + env.get("PYTHONPATH", "")
    env["VC_BLOCKED_MODULES"] = json.dumps(blocked)
    proc = subprocess.run(
        [sys.executable, "-c", _WORKER],
        capture_output=True, text=True, env=env, timeout=180,
    )
    assert proc.returncode == 0, proc.stderr[-4000:] or proc.stdout[-4000:]
    return proc.stdout


def test_scenario_a_optional_runtime_packages_absent() -> None:
    out = _run_worker([
        "playwright", "playwright.sync_api", "playwright.async_api",
        "torch", "open_clip", "faster_whisper", "onnxruntime",
    ])
    assert "OK" in out


def test_scenario_b_vcm_execution_implementation_absent() -> None:
    out = _run_worker([
        "vidcraft.render.browser_executor",
        "vidcraft.render.codevideo_render",
        "vidcraft.render.codevideo_prepare",
        "vidcraft.render.codevideo_fx",
        "vidcraft.render.vcm_frame_fx",
        "vidcraft.remotion",
        "vidcraft.remotion.service",
        "vidcraft.remotion.worker",
        "vidcraft.remotion.timeline",
        "vidcraft.remotion.contracts",
        "vidcraft.remotion.probe",
        "playwright", "playwright.sync_api",
    ])
    assert "OK" in out


def test_scenario_c_remotion_imports_without_vcm_execution() -> None:
    code = (
        "import sys\n"
        "for m in ['vidcraft.render.browser_executor','vidcraft.render.codevideo_render',"
        "'vidcraft.render.codevideo_prepare','vidcraft.render.codevideo_fx',"
        "'vidcraft.render.vcm_frame_fx']:\n"
        "    sys.modules[m] = None\n"
        "import vidcraft.remotion.timeline, vidcraft.remotion.service, vidcraft.remotion.worker\n"
        "print('OK')\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC) + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=120)
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert "OK" in proc.stdout

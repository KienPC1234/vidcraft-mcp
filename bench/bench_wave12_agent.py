"""Wave 12 5-Category Agent Benchmark (Categories A-E via real MCP stdio).

Categories:
  A - Traditional editing (2 video shots + audio bed, trim, xfade, caption, QA, export, ZIP)
  B - Code-generated graphics (TSX/Canvas VCM with retain_source=True, TrustStore, preview, export, ZIP)
  C - Multilingual educational production (VI/EN TTS via VieNeu/eSpeak, Whisper alignment, narration_plan + animation_cues, subtitles=True)
  D - Complex hybrid VFX (2 shots + TSX VCM + GLB Product Orbit + luma matte + xfade + caption + audio)
  E - Targeted project revision (revision_plan + timeline_patch + post_edit_qa + attach_creative_review + PNG SHA invariance)

Usage:
  uv run python bench/bench_wave12_agent.py --out /tmp/vidcraft-wave12-evidence/benchmark_ae
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import json
import math
import os
import re
import resource
import shutil
import struct
import subprocess
import sys
import time
import wave
import zipfile
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import numpy as np
from PIL import Image

import vidcraft
from vidcraft.app.assets import get_assets_manifest, save_assets_manifest
from vidcraft.codevideo.trust import TrustStore
from vidcraft.media.align import alignment_available
from vidcraft.settings import Settings
from vidcraft.storage.locks import project_lock

CATEGORIES: tuple[str, ...] = ("A", "B", "C", "D", "E")
WIDTH, HEIGHT = 640, 360
VCM_WIDTH, VCM_HEIGHT = 1920, 1080
WAIT_MS = 15_000


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _make_solid_mp4(
    settings: Settings,
    dest: Path,
    color: str,
    *,
    duration_sec: float = 3.0,
    fps: int = 30,
    tone_hz: int = 440,
    size: tuple[int, int] = (WIDTH, HEIGHT),
) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        settings.ffmpeg_bin,
        "-y",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"color=c={color}:size={size[0]}x{size[1]}:rate={fps}:duration={duration_sec}",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency={tone_hz}:sample_rate=48000:duration={duration_sec}",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-shortest",
        str(dest),
    ]
    subprocess.run(cmd, check=True, capture_output=True, shell=False, timeout=120)
    return dest


def _make_audio_wav(
    settings: Settings,
    dest: Path,
    *,
    duration_sec: float = 4.0,
    freq_hz: int = 220,
) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        settings.ffmpeg_bin,
        "-y",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency={freq_hz}:sample_rate=48000:duration={duration_sec}",
        "-ac",
        "2",
        "-c:a",
        "pcm_s16le",
        str(dest),
    ]
    subprocess.run(cmd, check=True, capture_output=True, shell=False, timeout=60)
    return dest


def _make_solid_png(dest: Path, rgb: tuple[int, int, int], size: tuple[int, int] = (WIDTH, HEIGHT)) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, rgb).save(dest)
    return dest


def _make_soft_vignette_luma_png(
    dest: Path,
    size: tuple[int, int] = (VCM_WIDTH, VCM_HEIGHT),
) -> Path:
    """Create a soft radial vignette + feathered outer-border luma matte."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    w, h = size
    nx = np.linspace(-1.0, 1.0, w, dtype=np.float32)[None, :]
    ny = np.linspace(-1.0, 1.0, h, dtype=np.float32)[:, None]

    tx = np.clip((1.0 - np.abs(nx)) / 0.06, 0.0, 1.0)
    ty = np.clip((1.0 - np.abs(ny)) / 0.08, 0.0, 1.0)
    border = (tx * tx * (3.0 - 2.0 * tx)) * (ty * ty * (3.0 - 2.0 * ty))

    radius = np.sqrt(nx * nx + ny * ny)
    vignette = 1.0 - 0.28 * np.clip((radius - 0.35) / 1.05, 0.0, 1.0) ** 1.5

    luma = np.clip(np.rint(border * vignette * 255.0), 0, 255).astype(np.uint8)
    Image.fromarray(luma, mode="L").save(dest)
    return dest


def _approve_self_authored_assets(workspace: Path, project_id: str, asset_ids: list[str]) -> None:
    """Attach explicit CC0-1.0 / ALLOWED provenance to locally generated benchmark assets."""
    ws_settings = Settings(data_dir=workspace)
    with project_lock(ws_settings, project_id):
        manifest = get_assets_manifest(ws_settings, project_id)
        for aid in asset_ids:
            info = manifest.get(aid)
            if not isinstance(info, dict):
                continue
            info["license_status"] = "ALLOWED"
            info["provenance"] = {
                "asset_id": aid,
                "sha256": str(info.get("sha256") or ""),
                "provider": "local_self_authored",
                "provider_asset_id": aid,
                "creator": "VIDCraft Wave 12 Benchmark",
                "license_id": "CC0-1.0",
                "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
                "license_status": "ALLOWED",
                "attribution_required": False,
                "intended_use": "commercial",
            }
        save_assets_manifest(ws_settings, project_id, manifest)


def _make_triangle_glb(
    dest: Path,
    *,
    rgba: tuple[float, float, float, float] = (0.95, 0.25, 0.15, 1.0),
) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    binary = struct.pack("<9f", -1, -1, 0, 1, -1, 0, 0, 1, 0)
    doc = {
        "asset": {"version": "2.0"},
        "buffers": [{"byteLength": len(binary)}],
        "bufferViews": [{"buffer": 0, "byteLength": len(binary)}],
        "accessors": [{
            "bufferView": 0,
            "componentType": 5126,
            "count": 3,
            "type": "VEC3",
            "min": [-1, -1, 0],
            "max": [1, 1, 0],
        }],
        "materials": [{
            "doubleSided": True,
            "pbrMetallicRoughness": {"baseColorFactor": list(rgba), "metallicFactor": 0.0},
        }],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "material": 0}]}],
        "nodes": [{"mesh": 0}],
        "scene": 0,
        "scenes": [{"nodes": [0]}],
    }
    encoded = json.dumps(doc).encode("utf-8")
    encoded += b" " * (-len(encoded) % 4)
    glb = (
        struct.pack("<4sIII4s", b"glTF", 2, 28 + len(encoded) + len(binary), len(encoded), b"JSON")
        + encoded
        + struct.pack("<I4s", len(binary), b"BIN\0")
        + binary
    )
    dest.write_bytes(glb)
    return dest


def _write_tsx_canvas_vcm(
    src_dir: Path,
    *,
    module_id: str,
    fps_num: int = 24,
    fps_den: int = 1,
    duration_frames: int = 72,
    role: str = "scene",
    background: str = "#0d1b2a",
    with_image_slot: bool = False,
    canvas_width: int = VCM_WIDTH,
    canvas_height: int = VCM_HEIGHT,
) -> Path:
    (src_dir / "src").mkdir(parents=True, exist_ok=True)
    media_bindings = (
        [{"name": "thumb", "type": "image_slot", "required": True}] if with_image_slot else []
    )
    manifest = {
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": module_id,
        "version": "1.0.0",
        "runtime": {
            "type": "browser-html",
            "entry": "index.html",
            "seek_api": "window.VidCraft.seek",
            "deterministic": True,
            "offline": True,
        },
        "canvas": {
            "width": canvas_width,
            "height": canvas_height,
            "fps": {"num": fps_num, "den": fps_den},
            "duration_frames": duration_frames,
            "alpha_mode": "straight",
            "background": "transparent" if role == "overlay" else background,
        },
        "entrypoints": [{
            "id": role,
            "role": role,
            "entry": "index.html",
            "input_ports": [
                {"name": "title", "type": "text", "required": False},
                {"name": "accent", "type": "text", "required": False},
            ],
            "output_ports": [{"name": "rgba", "type": "video_frame"}],
        }],
        "media_bindings": media_bindings,
        "license": "Apache-2.0",
    }
    (src_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    (src_dir / "index.html").write_text(
        f"""<!doctype html>
<html>
<head><meta charset="utf-8">
<style>html,body{{margin:0;width:100%;height:100%;overflow:hidden;background:{'transparent' if role == 'overlay' else background};}}</style>
</head>
<body>
<div id="root"></div>
<script src="./dist/scene.js"></script>
</body>
</html>
""",
        encoding="utf-8",
    )
    slot_code = (
        """
const slotImg = <img data-vc-slot="thumb" style={{position: "absolute", left: "54px", top: "54px", width: "168px", height: "168px", borderRadius: "20px", border: "4px solid rgba(255,255,255,0.75)"}} />;
root.appendChild(slotImg);
"""
        if with_image_slot
        else ""
    )
    slot_seek = (
        """
    const media = (window as any).__VCM_MEDIA__ || {};
    if (media.thumb) (slotImg as HTMLImageElement).src = media.thumb;
"""
        if with_image_slot
        else ""
    )
    plate_h = 240
    plate_top = canvas_height - plate_h
    lower_plate = (
        f"""
const lowerPlate = <div style={{{{position: "absolute", left: "0px", top: "{plate_top}px", width: "{canvas_width}px", height: "{plate_h}px", background: "rgba(0, 200, 83, 0.80)"}}}} />;
root.appendChild(lowerPlate);
"""
        if role == "overlay"
        else ""
    )
    (src_dir / "src" / "scene.tsx").write_text(
        f"""/* @jsx h */
function h(tag: string, props: Record<string, any> | null, ...children: any[]) {{
  const el = document.createElement(tag);
  if (props) {{
    for (const [k, v] of Object.entries(props)) {{
      if (k === "style" && typeof v === "object") Object.assign(el.style, v);
      else el.setAttribute(k, String(v));
    }}
  }}
  for (const ch of children) {{
    if (typeof ch === "string") el.appendChild(document.createTextNode(ch));
    else if (ch) el.appendChild(ch);
  }}
  return el;
}}

const root = document.getElementById("root")!;
const canvas = <canvas width="{canvas_width}" height="{canvas_height}" style={{{{position: "absolute", left: "0", top: "0"}}}} /> as HTMLCanvasElement;
const badge = <div style={{{{position: "absolute", right: "72px", top: "72px", padding: "20px 36px", borderRadius: "16px", font: "bold 48px sans-serif", color: "#ffffff", background: "#1e88e5"}}}}>VCM</div>;
root.appendChild(canvas);
{lower_plate}
{slot_code}
root.appendChild(badge);

(window as any).VidCraft = {{
  seek: (frame: number) => {{
    const props = (window as any).__VCM_PROPS__ || {{}};
    const title = props.title ? String(props.title) : (props.badgeText ? String(props.badgeText) : "Wave12 TSX");
    const accent = props.accent ? String(props.accent) : (title === "REV2" ? "#00aa44" : "#38bdf8");
    badge.textContent = title;
    badge.style.background = title === "REV2" ? "#00aa44" : "#1e88e5";
    {slot_seek}
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.clearRect(0, 0, {canvas_width}, {canvas_height});
    const angle = (frame / {max(1, duration_frames)}) * Math.PI * 2;
    ctx.strokeStyle = accent;
    ctx.lineWidth = 14;
    ctx.beginPath();
    ctx.arc({canvas_width // 2}, {canvas_height // 2}, 144 + Math.sin(angle) * 42, 0, Math.PI * 2);
    ctx.stroke();
    ctx.fillStyle = "#ffffff";
    ctx.font = "bold 52px sans-serif";
    ctx.textAlign = "right";
    ctx.fillText(title + " #" + String(frame), {canvas_width - 72}, {canvas_height - 76});
  }},
}};
""",
        encoding="utf-8",
    )
    return src_dir


def _write_narration_cue_vcm(
    src_dir: Path,
    *,
    module_id: str,
    fps_num: int = 30,
    fps_den: int = 1,
    duration_frames: int = 180,
) -> Path:
    (src_dir / "src").mkdir(parents=True, exist_ok=True)
    manifest = {
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": module_id,
        "version": "1.0.0",
        "runtime": {
            "type": "browser-html",
            "entry": "index.html",
            "seek_api": "window.VidCraft.seek",
            "deterministic": True,
            "offline": True,
        },
        "canvas": {
            "width": WIDTH,
            "height": HEIGHT,
            "fps": {"num": fps_num, "den": fps_den},
            "duration_frames": duration_frames,
            "alpha_mode": "straight",
            "background": "transparent",
        },
        "entrypoints": [{
            "id": "overlay",
            "role": "overlay",
            "entry": "index.html",
            "input_ports": [],
            "output_ports": [{"name": "rgba", "type": "video_frame"}],
        }],
        "media_bindings": [],
        "capabilities": ["rgba-output", "deterministic-seek"],
        "license": "Apache-2.0",
    }
    (src_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    (src_dir / "index.html").write_text(
        """<!doctype html>
<html>
<head><meta charset="utf-8">
<style>html,body{margin:0;width:100%;height:100%;background:transparent;overflow:hidden;}</style>
</head>
<body>
<div id="root"></div>
<script src="./dist/scene.js"></script>
</body>
</html>
""",
        encoding="utf-8",
    )
    (src_dir / "src" / "scene.tsx").write_text(
        """/* @jsx h */
function h(tag: string, props: Record<string, any> | null, ...children: any[]) {
  const el = document.createElement(tag);
  if (props) {
    for (const [k, v] of Object.entries(props)) {
      if (k === "style" && typeof v === "object") Object.assign(el.style, v);
      else el.setAttribute(k, String(v));
    }
  }
  for (const ch of children) {
    if (typeof ch === "string") el.appendChild(document.createTextNode(ch));
    else if (ch) el.appendChild(ch);
  }
  return el;
}

const root = document.getElementById("root")!;
const box = <div style={{
  position: "absolute", left: "32px", top: "32px", padding: "12px 20px",
  borderRadius: "8px", font: "bold 24px sans-serif", color: "#081c15",
  background: "#00ff88", opacity: "0",
}}>HYDROGRAPH CUE</div>;
root.appendChild(box);

(window as any).VidCraft = {
  seek: (frame: number) => {
    const props = (window as any).__VCM_PROPS__ || {};
    const cues = Array.isArray(props.narration_cues) ? props.narration_cues : [];
    const active = cues.some((cue: any) =>
      cue && cue.cue_id === "highlight_hydrograph" &&
      frame >= cue.local_start_frame && frame < cue.local_end_frame
    );
    box.style.opacity = active ? "1" : "0";
  },
};
""",
        encoding="utf-8",
    )
    return src_dir


def _server_env(workspace: Path, allowed_root: Path, trust_file: Path) -> dict[str, str]:
    module = Path(vidcraft.__file__).resolve()
    env = dict(os.environ)
    env.update({
        "VIDCRAFT_WORKSPACE": str(workspace),
        "VIDCRAFT_ALLOWED_ROOTS": str(allowed_root),
        "VIDCRAFT_TRUST_FILE": str(trust_file),
        "PYTHONPATH": str(module.parents[1]),
    })
    return env


def _ffprobe_json(settings: Settings, path: Path) -> dict[str, Any]:
    raw = subprocess.check_output(
        [
            settings.ffprobe_bin,
            "-v",
            "error",
            "-count_frames",
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            str(path),
        ],
        timeout=60,
    )
    return json.loads(raw)


def _verify_export(
    settings: Settings,
    export_path: Path,
    qa_post: dict[str, Any],
    *,
    expected_frames: int,
    expect_audio: bool,
) -> dict[str, Any]:
    probe = _ffprobe_json(settings, export_path)
    streams = list(probe.get("streams") or [])
    vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
    astream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    post_export = qa_post.get("post_export") or {}
    post_blocks = list(post_export.get("blocks") or [])
    post_warns = list(post_export.get("warns") or [])
    ok = (
        vstream is not None
        and (astream is not None if expect_audio else astream is None)
        and int(vstream.get("nb_read_frames", 0)) == expected_frames
        and not post_blocks
    )
    return {
        "ok": ok,
        "stream_count": len(streams),
        "video_frames": int(vstream.get("nb_read_frames", 0)) if vstream else 0,
        "expected_frames": expected_frames,
        "duration_s": round(float(probe.get("format", {}).get("duration", 0.0)), 4),
        "video_codec": str(vstream.get("codec_name", "")) if vstream else "",
        "audio_codec": str(astream.get("codec_name", "")) if astream else None,
        "width": int(vstream.get("width", 0)) if vstream else 0,
        "height": int(vstream.get("height", 0)) if vstream else 0,
        "fps": str(vstream.get("r_frame_rate", "")) if vstream else "",
        "post_export_blocks": post_blocks,
        "post_export_warns": post_warns,
        "export_path": str(export_path),
    }


async def _verify_zip_editable(
    zip_path: Path,
    work_dir: Path,
    *,
    expected_revision: int,
    expected_vcm_shas: list[str] | None = None,
    expected_source_substrings: list[str] | None = None,
    require_creative_reviews: bool = False,
) -> dict[str, Any]:
    if not zip_path.is_file():
        return {"ok": False, "zip_path": str(zip_path), "crc_ok": False, "reopen_ok": False, "source_retained": False}

    with zipfile.ZipFile(zip_path) as zf:
        crc_ok = zf.testzip() is None
        names = set(zf.namelist())
        handoff = json.loads(zf.read("vidcraft-handoff.json")) if "vidcraft-handoff.json" in names else {}
        pid = str(handoff.get("root_project_id", ""))
        proj_info = (handoff.get("projects") or {}).get(pid) or {}
        has_reviews = "meta/creative_reviews.json" in names

        vcm_shas_found: list[str] = []
        retained_entries: list[str] = []
        for sha in expected_vcm_shas or []:
            arc = next((n for n in names if n.endswith(f"/{sha}.vcm") or n == f"{sha}.vcm"), None)
            if arc is None:
                arc = next(
                    (n for n in names if n.endswith(".vcm") and sha[:16] in n),
                    None,
                )
            if arc is not None:
                with zf.open(arc) as fp:
                    raw = fp.read()
                actual_sha = hashlib.sha256(raw).hexdigest()
                if actual_sha == sha:
                    vcm_shas_found.append(sha)
                with zipfile.ZipFile(io.BytesIO(raw)) as mod_zf:
                    for mod_name in mod_zf.namelist():
                        for sub in expected_source_substrings or []:
                            if sub in mod_name:
                                retained_entries.append(f"{arc}:{mod_name}")

        restore_ws = work_dir / "reopen_ws"
        if restore_ws.exists():
            shutil.rmtree(restore_ws)
        restore_ws.mkdir(parents=True)
        extract_root = restore_ws / pid if handoff.get("layout", "project") == "project" else restore_ws
        extract_root.mkdir(parents=True, exist_ok=True)
        if pid:
            zf.extractall(extract_root)

    reopen_ok = False
    reopen_rev = 0
    reopen_missing: list[str] = []
    if pid:
        server = StdioServerParameters(
            command=sys.executable,
            args=["-m", "vidcraft.mcp.server"],
            env=_server_env(restore_ws, work_dir, work_dir / "reopen_trust.json"),
        )
        async with stdio_client(server) as (r, w), ClientSession(r, w) as session:
            await session.initialize()
            res = await session.call_tool("project_open", {"project_id": pid})
            payload = res.structured_content
            if payload is None and res.content and res.content[0].type == "text":
                payload = json.loads(res.content[0].text)
            if isinstance(payload, dict) and payload.get("ok"):
                data = payload["data"]
                reopen_rev = int(data.get("revision", 0))
                reopen_missing = list(data.get("missing") or [])
                reopen_ok = reopen_rev == expected_revision and not reopen_missing

    if expected_vcm_shas:
        source_retained = len(vcm_shas_found) == len(expected_vcm_shas)
        if expected_source_substrings:
            source_retained = source_retained and len(retained_entries) >= len(expected_source_substrings)
    else:
        source_retained = bool(proj_info.get("assets"))

    overall_ok = (
        crc_ok
        and reopen_ok
        and source_retained
        and (not require_creative_reviews or has_reviews)
    )
    return {
        "ok": overall_ok,
        "zip_path": str(zip_path),
        "crc_ok": crc_ok,
        "reopen_ok": reopen_ok,
        "reopen_revision": reopen_rev,
        "reopen_missing": reopen_missing,
        "source_retained": source_retained,
        "details": {
            "project_id": pid,
            "vcm_shas_verified": vcm_shas_found,
            "retained_source_entries": retained_entries,
            "asset_count": len(proj_info.get("assets") or {}),
            "has_creative_reviews": has_reviews,
        },
    }


async def _run_session(
    work_dir: Path,
    allowed_root: Path,
    trust_file: Path,
    runner,
) -> dict[str, Any]:
    work_dir.mkdir(parents=True, exist_ok=True)
    trace_path = work_dir / "mcp-trace.jsonl"
    if trace_path.exists():
        trace_path.unlink()

    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "vidcraft.mcp.server"],
        env=_server_env(work_dir / "workspace", allowed_root, trust_file),
    )

    tool_counts: dict[str, int] = {}
    failed_actions: list[str] = []
    progress_events: list[dict[str, Any]] = []
    t0 = time.monotonic()

    async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
        await session.initialize()

        async def _progress_cb(progress: float, total: float | None, message: str | None) -> None:
            progress_events.append({
                "progress": progress,
                "total": total,
                "message": message,
            })

        async def call(tool: str, *, with_progress: bool = False, **params: Any) -> dict[str, Any]:
            start = time.monotonic()
            if with_progress:
                result = await session.call_tool(tool, params, progress_callback=_progress_cb)
            else:
                result = await session.call_tool(tool, params)
            wall_ms = round((time.monotonic() - start) * 1000.0, 2)
            tool_counts[tool] = tool_counts.get(tool, 0) + 1
            response = result.structured_content
            if response is None and result.content and result.content[0].type == "text":
                raw = result.content[0].text
                response = {"ok": False, "error": raw} if result.is_error else json.loads(raw)
            with trace_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "tool": tool,
                    "wall_ms": wall_ms,
                    "ok": isinstance(response, dict) and bool(response.get("ok")),
                }) + "\n")
            if result.is_error or not isinstance(response, dict) or not response.get("ok"):
                failed_actions.append(f"{tool}: {response}")
                raise RuntimeError(f"MCP {tool} failed: {response}")
            return dict(response["data"])

        async def wait_job(project_id: str, receipt: dict[str, Any]) -> dict[str, Any]:
            if receipt.get("status") == "completed":
                return dict(receipt["artifacts"])
            jid = receipt["job_id"]
            deadline = time.monotonic() + 300.0
            while time.monotonic() < deadline:
                job = (await call(
                    "job_get",
                    project_id=project_id,
                    job_id=jid,
                    wait_ms=WAIT_MS,
                    with_progress=True,
                ))["job"]
                if job["status"] == "completed":
                    return dict(job["artifacts"])
                if job["status"] not in {"queued", "running"}:
                    raise RuntimeError(f"Job {jid} ended in {job['status']}: {job}")
            raise TimeoutError(f"Job {jid} timed out")

        async def director_patch(
            project_id: str,
            base_revision: int,
            request_id: str,
            ops: list[dict[str, Any]],
        ) -> int:
            plan = await call("director", inp={
                "action": "revision_plan",
                "project_id": project_id,
                "base_revision": base_revision,
                "request_id": request_id,
                "ops": ops,
            })
            if not plan["post_edit_preflight"]["ok"]:
                raise RuntimeError(f"Projected preflight failed for {request_id}: {plan['post_edit_preflight']}")
            committed = await call("timeline_patch", inp=plan["proposed_patch"])
            return int(committed["new_revision"])

        payload = await runner(call, wait_job, director_patch)

    elapsed_s = round(time.monotonic() - t0, 4)
    render_count = (
        tool_counts.get("render_preview", 0)
        + tool_counts.get("render_export", 0)
        + tool_counts.get("preview", 0)
    )
    return {
        **payload,
        "mcp_calls": sum(tool_counts.values()),
        "poll_calls": tool_counts.get("job_get", 0),
        "render_count": render_count,
        "tool_counts": tool_counts,
        "progress_events": len(progress_events),
        "failed_actions": failed_actions,
        "elapsed_s": elapsed_s,
    }


async def run_cat_a(settings: Settings, out_root: Path) -> dict[str, Any]:
    work = out_root / "cat_a"
    inputs = work / "inputs"
    samples_dir = work / "samples"
    samples_dir.mkdir(parents=True, exist_ok=True)
    trust_file = work / "trust.json"

    shot1 = _make_solid_mp4(settings, inputs / "shot_1.mp4", "0x1d4ed8", duration_sec=3.0, fps=30, tone_hz=440)
    shot2 = _make_solid_mp4(settings, inputs / "shot_2.mp4", "0x0f766e", duration_sec=3.0, fps=30, tone_hz=660)
    bed = _make_audio_wav(settings, inputs / "audio_bed.wav", duration_sec=4.0, freq_hz=220)

    async def _run(call, wait_job, director_patch) -> dict[str, Any]:
        created = await call("project_create", inp={
            "name": "Cat A Traditional Edit", "profile": "youtube_landscape",
        })
        pid = created["project_id"]
        a_shot1 = (await call("asset_ingest", inp={"project_id": pid, "path": str(shot1)}))["asset"]["asset_id"]
        a_shot2 = (await call("asset_ingest", inp={"project_id": pid, "path": str(shot2)}))["asset"]["asset_id"]
        a_bed = (await call("asset_ingest", inp={"project_id": pid, "path": str(bed)}))["asset"]["asset_id"]
        _approve_self_authored_assets(work / "workspace", pid, [a_shot1, a_shot2, a_bed])

        rev1 = await director_patch(pid, created["revision"], "cat-a-assemble", [
            {"op": "insert_clip", "track_id": "V1", "clip_id": "v1_a", "asset_id": a_shot1,
             "at_frame": 0, "duration_frames": 60},
            {"op": "insert_clip", "track_id": "V1", "clip_id": "v1_b", "asset_id": a_shot2,
             "at_frame": 60, "duration_frames": 60},
            {"op": "insert_clip", "track_id": "A1", "clip_id": "a1_bed", "asset_id": a_bed,
             "at_frame": 0, "duration_frames": 102},
        ])
        rev2 = await director_patch(pid, rev1, "cat-a-trim-xfade-caption", [
            {"op": "trim", "clip_id": "v1_a", "src_in": 6, "duration_frames": 54},
            {"op": "move_clip", "clip_id": "v1_b", "to_frame": 54},
            {"op": "set_transition", "left_clip_id": "v1_a", "right_clip_id": "v1_b",
             "effect_id": "transition.crossfade", "duration_frames": 12},
            {"op": "add_text", "track_id": "T1", "clip_id": "cap_a", "text": "Category A Traditional Cut",
             "start_frame": 12, "duration_frames": 60, "style_id": "caption.punchy_vi", "lang": "en"},
        ])

        sample_paths: list[str] = []
        for idx, frame in enumerate((20, 48, 80)):
            prev = await call("preview", inp={
                "action": "frame", "project_id": pid, "revision": rev2, "frame": frame, "quality": "standard",
            })
            dest = samples_dir / f"cat_a_f{frame}.png"
            shutil.copyfile(prev["path"], dest)
            sample_paths.append(str(dest))

        qa_pre = await call("qa_inspect", inp={"project_id": pid, "revision": rev2, "strict": True})
        exp_rec = await call(
            "render_export",
            project_id=pid,
            revision=rev2,
            strict=True,
            review_token=qa_pre["review_token"],
            resolution="640x360",
            preset="veryfast",
        )
        artifacts = await wait_job(pid, exp_rec)
        qa_post = await call("qa_inspect", inp={
            "project_id": pid, "revision": rev2, "strict": True, "artifact": artifacts["export"],
        })
        export_copy = work / "cat_a_export.mp4"
        shutil.copyfile(artifacts["export"], export_copy)

        zip_path = work / "editable.zip"
        await call("project_maintain", inp={
            "project_id": pid, "action": "package", "base_revision": rev2, "dest": str(zip_path),
        })
        return {
            "final_revision": rev2,
            "export_copy": export_copy,
            "expected_frames": 102,
            "expect_audio": True,
            "qa_pre": qa_pre,
            "qa_post": qa_post,
            "zip_path": zip_path,
            "sample_previews": sample_paths,
        }

    res = await _run_session(work, out_root, trust_file, _run)
    export_correctness = _verify_export(
        settings, res.pop("export_copy"), res["qa_post"],
        expected_frames=res.pop("expected_frames"), expect_audio=res.pop("expect_audio"),
    )
    zip_editable = await _verify_zip_editable(
        res.pop("zip_path"), work, expected_revision=res["final_revision"],
    )
    qa_pre = res.pop("qa_pre")
    qa_post = res.pop("qa_post")
    ok = export_correctness["ok"] and zip_editable["ok"] and not res["failed_actions"]
    return {
        "category": "A",
        "name": "Traditional editing",
        "completion_rate": 1.0 if ok else 0.0,
        **res,
        "export_correctness": export_correctness,
        "qa_findings": {
            "blocks": list((qa_pre.get("preflight") or {}).get("blocks") or []),
            "warns": list((qa_pre.get("preflight") or {}).get("warns") or []),
            "post_export_blocks": list((qa_post.get("post_export") or {}).get("blocks") or []),
            "post_export_warns": list((qa_post.get("post_export") or {}).get("warns") or []),
        },
        "unrelated_revision_unchanged": None,
        "zip_editable": zip_editable,
    }


async def run_cat_b(settings: Settings, out_root: Path) -> dict[str, Any]:
    work = out_root / "cat_b"
    samples_dir = work / "samples"
    samples_dir.mkdir(parents=True, exist_ok=True)
    trust_file = work / "trust.json"
    mod_id = "org.vidcraft.bench.cat_b_tsx"
    src_dir = _write_tsx_canvas_vcm(
        work / "vcm_src", module_id=mod_id, fps_num=24, fps_den=1, duration_frames=48, role="scene",
    )

    async def _run(call, wait_job, director_patch) -> dict[str, Any]:
        created = await call("project_create", inp={
            "name": "Cat B Code Graphics", "profile": "youtube_landscape_24",
        })
        pid = created["project_id"]
        built = await call("codevideo", inp={
            "action": "build", "project_id": pid, "path": str(src_dir), "retain_source": True,
        })
        if not built.get("source_retained"):
            raise RuntimeError(f"TSX source was not retained: {built}")
        TrustStore(trust_file).approve(built["sha256"], package_id=mod_id, signer="Cat B isolated trust")

        rev1 = await director_patch(pid, created["revision"], "cat-b-place-vcm", [
            {"op": "add_vcm_clip", "clip_id": "gfx_0", "track_id": "V1",
             "at_frame": 0, "duration_frames": 48,
             "module_id": mod_id, "module_hash": built["sha256"],
             "props": {"title": "HydroCycle", "accent": "#38bdf8"}},
            {"op": "add_vcm_clip", "clip_id": "gfx_1", "track_id": "V1",
             "at_frame": 48, "duration_frames": 48,
             "module_id": mod_id, "module_hash": built["sha256"],
             "props": {"title": "Discharge", "accent": "#f59e0b"}},
        ])

        sample_paths: list[str] = []
        pkg = work / "workspace" / pid / ".vidcraft" / "modules" / f"{built['sha256']}.vcm"
        vcm_prev = await call("codevideo", inp={
            "action": "preview", "project_id": pid, "path": str(pkg),
            "frame": 16, "props": {"title": "HydroCycle", "accent": "#38bdf8"},
        })
        vcm_png = samples_dir / "cat_b_vcm_f16.png"
        shutil.copyfile(vcm_prev["path"], vcm_png)
        sample_paths.append(str(vcm_png))

        for frame in (16, 64):
            tl_prev = await call("preview", inp={
                "action": "frame", "project_id": pid, "revision": rev1, "frame": frame, "quality": "standard",
            })
            dest = samples_dir / f"cat_b_tl_f{frame}.png"
            shutil.copyfile(tl_prev["path"], dest)
            sample_paths.append(str(dest))

        qa_pre = await call("qa_inspect", inp={"project_id": pid, "revision": rev1, "strict": True})
        exp_rec = await call(
            "render_export",
            project_id=pid,
            revision=rev1,
            strict=True,
            review_token=qa_pre["review_token"],
            resolution="640x360",
            preset="veryfast",
        )
        artifacts = await wait_job(pid, exp_rec)
        qa_post = await call("qa_inspect", inp={
            "project_id": pid, "revision": rev1, "strict": True, "artifact": artifacts["export"],
        })
        export_copy = work / "cat_b_export.mp4"
        shutil.copyfile(artifacts["export"], export_copy)

        zip_path = work / "editable.zip"
        await call("project_maintain", inp={
            "project_id": pid, "action": "package", "base_revision": rev1, "dest": str(zip_path),
        })
        return {
            "final_revision": rev1,
            "vcm_sha256": built["sha256"],
            "export_copy": export_copy,
            "expected_frames": 96,
            "expect_audio": False,
            "qa_pre": qa_pre,
            "qa_post": qa_post,
            "zip_path": zip_path,
            "sample_previews": sample_paths,
        }

    res = await _run_session(work, out_root, trust_file, _run)
    export_correctness = _verify_export(
        settings, res.pop("export_copy"), res["qa_post"],
        expected_frames=res.pop("expected_frames"), expect_audio=res.pop("expect_audio"),
    )
    vcm_sha = res.pop("vcm_sha256")
    zip_editable = await _verify_zip_editable(
        res.pop("zip_path"),
        work,
        expected_revision=res["final_revision"],
        expected_vcm_shas=[vcm_sha],
        expected_source_substrings=["scene.tsx"],
    )
    qa_pre = res.pop("qa_pre")
    qa_post = res.pop("qa_post")
    ok = export_correctness["ok"] and zip_editable["ok"] and not res["failed_actions"]
    return {
        "category": "B",
        "name": "Code-generated graphics",
        "completion_rate": 1.0 if ok else 0.0,
        **res,
        "vcm_sha256": vcm_sha,
        "export_correctness": export_correctness,
        "qa_findings": {
            "blocks": list((qa_pre.get("preflight") or {}).get("blocks") or []),
            "warns": list((qa_pre.get("preflight") or {}).get("warns") or []),
            "post_export_blocks": list((qa_post.get("post_export") or {}).get("blocks") or []),
            "post_export_warns": list((qa_post.get("post_export") or {}).get("warns") or []),
        },
        "unrelated_revision_unchanged": None,
        "zip_editable": zip_editable,
    }


async def run_cat_c(settings: Settings, out_root: Path) -> dict[str, Any]:
    work = out_root / "cat_c"
    samples_dir = work / "samples"
    samples_dir.mkdir(parents=True, exist_ok=True)
    trust_file = work / "trust.json"
    bg_png = _make_solid_png(work / "inputs" / "bg.png", (16, 32, 54))

    script = "Hệ thống phân tích đường hydrograph qua API."
    language_spans = [
        {"start_char": 0, "end_char": 25, "lang": "vi"},
        {"start_char": 25, "end_char": 35, "lang": "en"},
        {"start_char": 35, "end_char": 40, "lang": "vi"},
        {"start_char": 40, "end_char": 44, "lang": "en"},
    ]
    tts_spans = [
        {"lang": "vi", "text": "Hệ thống phân tích đường "},
        {"lang": "en", "text": "hydrograph"},
        {"lang": "vi", "text": " qua "},
        {"lang": "en", "text": "API."},
    ]
    align_probe = alignment_available(model=settings.whisper_model)
    whisper_available = bool(align_probe.get("available"))

    async def _run(call, wait_job, director_patch) -> dict[str, Any]:
        status = await call("ai_status")
        tts_backends = {b["name"]: b for b in status.get("backends", []) if b.get("kind") == "tts"}
        use_vieneu = bool((tts_backends.get("vieneu-turbo") or {}).get("available"))
        chosen_backend = "vieneu-turbo" if use_vieneu else "espeak-ng"
        chosen_voice = "minh-quan" if use_vieneu else "vi"

        created = await call("project_create", inp={
            "name": "Cat C Multilingual Edu", "profile": "youtube_landscape",
        })
        pid = created["project_id"]

        synth_rec = await call("speech_synthesize", inp={
            "project_id": pid,
            "backend": chosen_backend,
            "request": {
                "voice_id": chosen_voice,
                "spans": tts_spans,
                "rate": 1.0,
            },
        })
        synth_art = await wait_job(pid, synth_rec)
        speech_wav = Path(synth_art["speech"])
        actual_tts_backend = str(synth_art.get("backend", chosen_backend))

        with wave.open(str(speech_wav), "rb") as wf:
            wav_frames_30 = int(math.ceil((wf.getnframes() / float(wf.getframerate())) * 30.0))
        scene_dur = max(120, wav_frames_30 + 36)

        bg_aid = (await call("asset_ingest", inp={"project_id": pid, "path": str(bg_png)}))["asset"]["asset_id"]
        wav_aid = (await call("asset_ingest", inp={"project_id": pid, "path": str(speech_wav)}))["asset"]["asset_id"]
        _approve_self_authored_assets(work / "workspace", pid, [bg_aid, wav_aid])
        wav_sha = _sha256_file(speech_wav)

        mod_id = "org.vidcraft.bench.cat_c_cue"
        vcm_src = _write_narration_cue_vcm(
            work / "vcm_src", module_id=mod_id, fps_num=30, fps_den=1, duration_frames=scene_dur,
        )
        built = await call("codevideo", inp={
            "action": "build", "project_id": pid, "path": str(vcm_src), "retain_source": True,
        })
        TrustStore(trust_file).approve(built["sha256"], package_id=mod_id, signer="Cat C isolated trust")

        rev1 = await director_patch(pid, created["revision"], "cat-c-base-scene", [
            {"op": "add_track", "track_id": "O1", "type": "overlay"},
            {"op": "insert_clip", "track_id": "V1", "clip_id": "scene_0",
             "asset_id": bg_aid, "at_frame": 0, "duration_frames": scene_dur},
            {"op": "add_vcm_clip", "track_id": "O1", "clip_id": "vcm_0",
             "module_id": mod_id, "module_hash": built["sha256"], "entrypoint": "overlay",
             "at_frame": 0, "duration_frames": scene_dur, "props": {}},
        ])

        fallback_words = [
            {"text": "Hệ", "start_ms": 100, "end_ms": 280, "lang": "vi"},
            {"text": "thống", "start_ms": 280, "end_ms": 500, "lang": "vi"},
            {"text": "phân", "start_ms": 500, "end_ms": 720, "lang": "vi"},
            {"text": "tích", "start_ms": 720, "end_ms": 940, "lang": "vi"},
            {"text": "đường", "start_ms": 940, "end_ms": 1180, "lang": "vi"},
            {"text": "hydrograph", "start_ms": 1180, "end_ms": 1680, "lang": "en"},
            {"text": "qua", "start_ms": 1680, "end_ms": 1880, "lang": "vi"},
            {"text": "API.", "start_ms": 1880, "end_ms": 2200, "lang": "en"},
        ]
        narration_slot: dict[str, Any] = {
            "scene_clip_id": "scene_0",
            "start_frame": 12,
            "end_frame": scene_dur - 6,
            "audio_track_id": "A1",
            "caption_track_id": "T1",
            "audio_clip_id": "voice_0",
            "caption_clip_id": "cap_0",
            "asset_id": wav_aid,
            "asset_sha256": wav_sha,
            "script": script,
            "lang": "vi",
            "language_spans": language_spans,
            "caption_style_id": "caption.lower_third",
            "target_vcm_clip_id": "vcm_0",
            "animation_cues": [{
                "cue_id": "highlight_hydrograph",
                "trigger_kind": "term",
                "match_text": "hydrograph",
                "lead_frames": 0,
                "hold_frames": 15,
                "payload": {"highlight": "hydrograph"},
            }],
            "align_with_backend": whisper_available,
        }
        if not whisper_available:
            narration_slot["word_timings"] = fallback_words

        narr_plan = await call("director", inp={
            "action": "narration_plan",
            "project_id": pid,
            "base_revision": rev1,
            "request_id": "cat-c-narration",
            "narration": narration_slot,
        })
        timing = narr_plan["narration"]["timing"]
        alignment_backend = str(timing.get("alignment_backend") or "fallback_word_timings")
        cues = list(timing.get("animation_cues") or [])
        if not cues:
            raise RuntimeError("narration_plan returned no animation_cues")
        cue_start_frame = int(cues[0]["proj_start_frame"])

        committed = await call("timeline_patch", inp=narr_plan["proposed_patch"])
        rev2 = int(committed["new_revision"])

        sample_paths: list[str] = []
        for frame in (2, min(scene_dur - 1, cue_start_frame + 2)):
            prev = await call("preview", inp={
                "action": "frame", "project_id": pid, "revision": rev2, "frame": frame, "quality": "standard",
            })
            dest = samples_dir / f"cat_c_f{frame}.png"
            shutil.copyfile(prev["path"], dest)
            sample_paths.append(str(dest))

        qa_pre = await call("qa_inspect", inp={"project_id": pid, "revision": rev2, "strict": True})
        exp_rec = await call(
            "render_export",
            project_id=pid,
            revision=rev2,
            subtitles=True,
            strict=True,
            review_token=qa_pre["review_token"],
            resolution="640x360",
            preset="veryfast",
        )
        artifacts = await wait_job(pid, exp_rec)
        srt_path = Path(artifacts["subtitles"])
        if not srt_path.is_file() or "hydrograph" not in srt_path.read_text(encoding="utf-8"):
            raise RuntimeError(f"Expected SRT with hydrograph, got {srt_path}")
        srt_copy = work / "cat_c_subtitles.srt"
        shutil.copyfile(srt_path, srt_copy)

        qa_post = await call("qa_inspect", inp={
            "project_id": pid, "revision": rev2, "strict": True, "artifact": artifacts["export"],
        })
        export_copy = work / "cat_c_export.mp4"
        shutil.copyfile(artifacts["export"], export_copy)

        zip_path = work / "editable.zip"
        await call("project_maintain", inp={
            "project_id": pid, "action": "package", "base_revision": rev2, "dest": str(zip_path),
        })
        return {
            "final_revision": rev2,
            "vcm_sha256": built["sha256"],
            "tts_backend": actual_tts_backend,
            "alignment_backend": alignment_backend,
            "animation_cues": cues,
            "srt_path": str(srt_copy),
            "export_copy": export_copy,
            "expected_frames": scene_dur,
            "expect_audio": True,
            "qa_pre": qa_pre,
            "qa_post": qa_post,
            "zip_path": zip_path,
            "sample_previews": sample_paths,
        }

    res = await _run_session(work, out_root, trust_file, _run)
    export_correctness = _verify_export(
        settings, res.pop("export_copy"), res["qa_post"],
        expected_frames=res.pop("expected_frames"), expect_audio=res.pop("expect_audio"),
    )
    vcm_sha = res.pop("vcm_sha256")
    zip_editable = await _verify_zip_editable(
        res.pop("zip_path"),
        work,
        expected_revision=res["final_revision"],
        expected_vcm_shas=[vcm_sha],
        expected_source_substrings=["scene.tsx"],
    )
    qa_pre = res.pop("qa_pre")
    qa_post = res.pop("qa_post")
    ok = export_correctness["ok"] and zip_editable["ok"] and not res["failed_actions"]
    return {
        "category": "C",
        "name": "Multilingual educational production",
        "completion_rate": 1.0 if ok else 0.0,
        **res,
        "vcm_sha256": vcm_sha,
        "export_correctness": export_correctness,
        "qa_findings": {
            "blocks": list((qa_pre.get("preflight") or {}).get("blocks") or []),
            "warns": list((qa_pre.get("preflight") or {}).get("warns") or []),
            "post_export_blocks": list((qa_post.get("post_export") or {}).get("blocks") or []),
            "post_export_warns": list((qa_post.get("post_export") or {}).get("warns") or []),
        },
        "unrelated_revision_unchanged": None,
        "zip_editable": zip_editable,
    }


async def run_cat_d(settings: Settings, out_root: Path) -> dict[str, Any]:
    work = out_root / "cat_d"
    inputs = work / "inputs"
    samples_dir = work / "samples"
    samples_dir.mkdir(parents=True, exist_ok=True)
    trust_file = work / "trust.json"

    shot_a = _make_solid_mp4(settings, inputs / "shot_a.mp4", "0x223344", duration_sec=2.0, fps=30, tone_hz=440)
    shot_b = _make_solid_mp4(settings, inputs / "shot_b.mp4", "0x112255", duration_sec=2.0, fps=30, tone_hz=880)
    slot_img = _make_solid_png(inputs / "card.png", (0, 200, 120), size=(168, 168))
    luma_matte = _make_soft_vignette_luma_png(inputs / "luma_matte.png", size=(VCM_WIDTH, VCM_HEIGHT))
    glb_path = _make_triangle_glb(inputs / "product.glb")

    shot_frames = 36
    overlap = 6
    expected_frames = shot_frames * 2 - overlap  # 66

    mod_id = "org.vidcraft.bench.cat_d_tsx_overlay"
    tsx_dir = _write_tsx_canvas_vcm(
        work / "tsx_src",
        module_id=mod_id,
        fps_num=30,
        fps_den=1,
        duration_frames=72,
        role="overlay",
        with_image_slot=True,
    )

    async def _run(call, wait_job, director_patch) -> dict[str, Any]:
        created = await call("project_create", inp={
            "name": "Cat D Hybrid VFX", "profile": "youtube_landscape",
        })
        pid = created["project_id"]

        aid_a = (await call("asset_ingest", inp={"project_id": pid, "path": str(shot_a)}))["asset"]["asset_id"]
        aid_b = (await call("asset_ingest", inp={"project_id": pid, "path": str(shot_b)}))["asset"]["asset_id"]
        aid_slot = (await call("asset_ingest", inp={"project_id": pid, "path": str(slot_img)}))["asset"]["asset_id"]
        aid_matte = (await call("asset_ingest", inp={"project_id": pid, "path": str(luma_matte)}))["asset"]["asset_id"]
        aid_glb = (await call("asset_ingest", inp={"project_id": pid, "path": str(glb_path)}))["asset"]["asset_id"]
        _approve_self_authored_assets(
            work / "workspace", pid, [aid_a, aid_b, aid_slot, aid_matte, aid_glb],
        )

        built = await call("codevideo", inp={
            "action": "build", "project_id": pid, "path": str(tsx_dir), "retain_source": True,
        })
        orbit = await call("codevideo", inp={
            "action": "model_scene", "project_id": pid, "duration_frames": 54,
            "asset_id": aid_glb, "at_frame": 10, "props": {"orbit_degrees": 55},
        })
        store = TrustStore(trust_file)
        store.approve(built["sha256"], package_id=mod_id, signer="Cat D TSX overlay")
        store.approve(orbit["sha256"], package_id=orbit["module_id"], signer="Cat D Product Orbit")

        rev1 = await director_patch(pid, created["revision"], "cat-d-assemble", [
            {"op": "insert_clip", "track_id": "V1", "clip_id": "va", "asset_id": aid_a,
             "at_frame": 0, "duration_frames": shot_frames},
            {"op": "insert_clip", "track_id": "V1", "clip_id": "vb", "asset_id": aid_b,
             "at_frame": shot_frames, "duration_frames": shot_frames},
            {"op": "set_transition", "left_clip_id": "va", "right_clip_id": "vb",
             "effect_id": "transition.crossfade", "duration_frames": overlap},
            {"op": "insert_clip", "track_id": "A1", "asset_id": aid_a,
             "at_frame": 0, "duration_frames": shot_frames},
            {"op": "insert_clip", "track_id": "A1", "asset_id": aid_b,
             "at_frame": shot_frames, "duration_frames": shot_frames},
            {"op": "add_track", "track_id": "O1", "type": "overlay"},
            {"op": "add_vcm_clip", "clip_id": "tsx_ov", "track_id": "O1",
             "module_id": mod_id, "module_hash": f"sha256:{built['sha256']}",
             "entrypoint": "overlay", "at_frame": 0, "duration_frames": shot_frames * 2,
             "props": {"title": "HYBRID-VFX"}, "bindings": {"thumb": aid_slot}},
            {"op": "set_clip_matte", "clip_id": "tsx_ov", "asset_id": aid_matte,
             "mode": "luma", "feather_px": 2.0},
            *orbit["draft_patch"]["ops"],
            {"op": "add_text", "track_id": "T1", "clip_id": "cap_d", "text": "HYBRID VFX LAYER",
             "start_frame": 0, "duration_frames": shot_frames * 2, "style_id": "caption.lower_third", "lang": "en"},
        ])

        sample_paths: list[str] = []
        for frame in (18, 45):
            prev = await call("preview", inp={
                "action": "frame", "project_id": pid, "revision": rev1, "frame": frame,
                "quality": "standard", "timeout_ms": 120_000,
            })
            dest = samples_dir / f"cat_d_f{frame}.png"
            shutil.copyfile(prev["path"], dest)
            sample_paths.append(str(dest))

        qa_pre = await call("qa_inspect", inp={"project_id": pid, "revision": rev1, "strict": True})
        exp_rec = await call(
            "render_export",
            project_id=pid,
            revision=rev1,
            strict=True,
            review_token=qa_pre["review_token"],
            resolution="640x360",
            preset="veryfast",
        )
        artifacts = await wait_job(pid, exp_rec)
        qa_post = await call("qa_inspect", inp={
            "project_id": pid, "revision": rev1, "strict": True, "artifact": artifacts["export"],
        })
        export_copy = work / "cat_d_export.mp4"
        shutil.copyfile(artifacts["export"], export_copy)

        zip_path = work / "editable.zip"
        await call("project_maintain", inp={
            "project_id": pid, "action": "package", "base_revision": rev1, "dest": str(zip_path),
        })
        return {
            "final_revision": rev1,
            "vcm_shas": [built["sha256"], orbit["sha256"]],
            "export_copy": export_copy,
            "expected_frames": expected_frames,
            "expect_audio": True,
            "qa_pre": qa_pre,
            "qa_post": qa_post,
            "zip_path": zip_path,
            "sample_previews": sample_paths,
        }

    res = await _run_session(work, out_root, trust_file, _run)
    export_correctness = _verify_export(
        settings, res.pop("export_copy"), res["qa_post"],
        expected_frames=res.pop("expected_frames"), expect_audio=res.pop("expect_audio"),
    )
    vcm_shas = res.pop("vcm_shas")
    zip_editable = await _verify_zip_editable(
        res.pop("zip_path"),
        work,
        expected_revision=res["final_revision"],
        expected_vcm_shas=vcm_shas,
        expected_source_substrings=["scene.tsx"],
    )
    qa_pre = res.pop("qa_pre")
    qa_post = res.pop("qa_post")
    ok = export_correctness["ok"] and zip_editable["ok"] and not res["failed_actions"]
    return {
        "category": "D",
        "name": "Complex hybrid VFX",
        "completion_rate": 1.0 if ok else 0.0,
        **res,
        "vcm_shas": vcm_shas,
        "export_correctness": export_correctness,
        "qa_findings": {
            "blocks": list((qa_pre.get("preflight") or {}).get("blocks") or []),
            "warns": list((qa_pre.get("preflight") or {}).get("warns") or []),
            "post_export_blocks": list((qa_post.get("post_export") or {}).get("blocks") or []),
            "post_export_warns": list((qa_post.get("post_export") or {}).get("warns") or []),
        },
        "unrelated_revision_unchanged": None,
        "zip_editable": zip_editable,
    }


async def run_cat_e(settings: Settings, out_root: Path) -> dict[str, Any]:
    work = out_root / "cat_e"
    inputs = work / "inputs"
    samples_dir = work / "samples"
    samples_dir.mkdir(parents=True, exist_ok=True)
    trust_file = work / "trust.json"

    shot_0 = _make_solid_mp4(settings, inputs / "scene_0.mp4", "0x1e3a8a", duration_sec=3.0, fps=30, tone_hz=440)
    shot_1 = _make_solid_mp4(settings, inputs / "scene_1.mp4", "0x1f2937", duration_sec=3.0, fps=30, tone_hz=660)
    mod_id = "org.vidcraft.bench.cat_e_badge"
    vcm_src = _write_tsx_canvas_vcm(
        work / "vcm_src", module_id=mod_id, fps_num=30, fps_den=1, duration_frames=60, role="overlay",
    )

    async def _run(call, wait_job, director_patch) -> dict[str, Any]:
        created = await call("project_create", inp={
            "name": "Cat E Targeted Revision", "profile": "youtube_landscape",
        })
        pid = created["project_id"]
        aid_0 = (await call("asset_ingest", inp={"project_id": pid, "path": str(shot_0)}))["asset"]["asset_id"]
        aid_1 = (await call("asset_ingest", inp={"project_id": pid, "path": str(shot_1)}))["asset"]["asset_id"]
        _approve_self_authored_assets(work / "workspace", pid, [aid_0, aid_1])

        built = await call("codevideo", inp={
            "action": "build", "project_id": pid, "path": str(vcm_src), "retain_source": True,
        })
        TrustStore(trust_file).approve(built["sha256"], package_id=mod_id, signer="Cat E isolated trust")

        rev2 = await director_patch(pid, created["revision"], "cat-e-setup", [
            {"op": "insert_clip", "track_id": "V1", "clip_id": "scene_0", "asset_id": aid_0,
             "at_frame": 0, "duration_frames": 60},
            {"op": "insert_clip", "track_id": "V1", "clip_id": "scene_1", "asset_id": aid_1,
             "at_frame": 60, "duration_frames": 60},
            {"op": "insert_clip", "track_id": "A1", "clip_id": "audio_0", "asset_id": aid_0,
             "at_frame": 0, "duration_frames": 60},
            {"op": "insert_clip", "track_id": "A1", "clip_id": "audio_1", "asset_id": aid_1,
             "at_frame": 60, "duration_frames": 60},
            {"op": "add_track", "track_id": "O1", "type": "overlay"},
            {"op": "add_vcm_clip", "clip_id": "vcm_badge", "track_id": "O1",
             "module_id": mod_id, "module_hash": f"sha256:{built['sha256']}",
             "entrypoint": "overlay", "at_frame": 60, "duration_frames": 60,
             "props": {"badgeText": "V1"}},
            {"op": "add_text", "track_id": "T1", "clip_id": "cap_0", "text": "Scene Zero Baseline",
             "start_frame": 6, "duration_frames": 45, "style_id": "caption.punchy_vi", "lang": "en"},
            {"op": "add_text", "track_id": "T1", "clip_id": "cap_1", "text": "Scene One Draft",
             "start_frame": 66, "duration_frames": 45, "style_id": "caption.punchy_vi", "lang": "en"},
        ])

        qa_r2 = await call("director", inp={
            "action": "post_edit_qa", "project_id": pid, "revision": rev2, "sample_frames": [20, 90],
        })
        r2_samples = {int(s["frame"]): s for s in qa_r2["preview_samples"]}
        sample_paths: list[str] = []
        for f in (20, 90):
            dest = samples_dir / f"cat_e_r{rev2}_f{f}.png"
            shutil.copyfile(r2_samples[f]["path"], dest)
            sample_paths.append(str(dest))

        rev3 = await director_patch(pid, rev2, "cat-e-targeted-rev", [
            {"op": "set_vcm_props", "clip_id": "vcm_badge", "props": {"badgeText": "REV2"}},
            {"op": "remove_clip", "clip_id": "cap_1"},
            {"op": "add_text", "track_id": "T1", "clip_id": "cap_1_rev2", "text": "Scene One Revised",
             "start_frame": 66, "duration_frames": 45, "style_id": "caption.punchy_vi", "lang": "en"},
        ])

        qa_r3 = await call("director", inp={
            "action": "post_edit_qa",
            "project_id": pid,
            "revision": rev3,
            "previous_revision": rev2,
            "sample_frames": [20, 90],
        })
        r3_samples = {int(s["frame"]): s for s in qa_r3["preview_samples"]}
        for f in (20, 90):
            dest = samples_dir / f"cat_e_r{rev3}_f{f}.png"
            shutil.copyfile(r3_samples[f]["path"], dest)
            sample_paths.append(str(dest))

        unaffected_equal = r2_samples[20]["sha256"] == r3_samples[20]["sha256"]
        changed_differs = r2_samples[90]["sha256"] != r3_samples[90]["sha256"]
        if not (unaffected_equal and changed_differs):
            raise RuntimeError(
                f"Targeted revision invariance check failed: "
                f"unaffected_equal={unaffected_equal}, changed_differs={changed_differs}"
            )

        await call("director", inp={
            "action": "attach_creative_review",
            "project_id": pid,
            "revision": rev3,
            "creative_review": {
                "reviewer": "wave12-bench-director",
                "verdict": "approved",
                "composition": "unaffected scene_0 preserved; scene_1 overlay updated",
                "pacing": "4s two-scene timeline",
                "typography": "legible lower-third captions",
                "relevance": "targeted revision verified",
                "notes": "Verified PNG SHA equality on frame 20 and delta on frame 90",
                "frame_refs": [r3_samples[20]["image_uri"], r3_samples[90]["image_uri"]],
            },
        })

        exp_rec = await call(
            "render_export",
            project_id=pid,
            revision=rev3,
            strict=True,
            review_token=qa_r3["review_token"],
            resolution="640x360",
            preset="veryfast",
        )
        artifacts = await wait_job(pid, exp_rec)
        qa_post = await call("director", inp={
            "action": "post_edit_qa", "project_id": pid, "revision": rev3, "artifact": artifacts["export"],
        })
        export_copy = work / "cat_e_export.mp4"
        shutil.copyfile(artifacts["export"], export_copy)

        zip_path = work / "editable.zip"
        await call("project_maintain", inp={
            "project_id": pid, "action": "package", "base_revision": rev3, "dest": str(zip_path),
        })
        return {
            "final_revision": rev3,
            "vcm_sha256": built["sha256"],
            "unaffected_frame_20_sha_before": r2_samples[20]["sha256"],
            "unaffected_frame_20_sha_after": r3_samples[20]["sha256"],
            "changed_frame_90_sha_before": r2_samples[90]["sha256"],
            "changed_frame_90_sha_after": r3_samples[90]["sha256"],
            "unrelated_revision_unchanged": unaffected_equal and changed_differs,
            "region_diff": qa_r3["region_diff"],
            "export_copy": export_copy,
            "expected_frames": 120,
            "expect_audio": True,
            "qa_r3": qa_r3,
            "qa_post": qa_post,
            "zip_path": zip_path,
            "sample_previews": sample_paths,
        }

    res = await _run_session(work, out_root, trust_file, _run)
    export_correctness = _verify_export(
        settings, res.pop("export_copy"), res["qa_post"],
        expected_frames=res.pop("expected_frames"), expect_audio=res.pop("expect_audio"),
    )
    vcm_sha = res.pop("vcm_sha256")
    zip_editable = await _verify_zip_editable(
        res.pop("zip_path"),
        work,
        expected_revision=res["final_revision"],
        expected_vcm_shas=[vcm_sha],
        expected_source_substrings=["scene.tsx"],
        require_creative_reviews=True,
    )
    qa_r3 = res.pop("qa_r3")
    qa_post = res.pop("qa_post")
    ok = (
        export_correctness["ok"]
        and zip_editable["ok"]
        and bool(res["unrelated_revision_unchanged"])
        and not res["failed_actions"]
    )
    return {
        "category": "E",
        "name": "Targeted project revision",
        "completion_rate": 1.0 if ok else 0.0,
        **res,
        "vcm_sha256": vcm_sha,
        "export_correctness": export_correctness,
        "qa_findings": {
            "blocks": list((qa_r3.get("preflight") or {}).get("blocks") or []),
            "warns": list((qa_r3.get("preflight") or {}).get("warns") or []),
            "post_export_blocks": list((qa_post.get("post_export") or {}).get("blocks") or []),
            "post_export_warns": list((qa_post.get("post_export") or {}).get("warns") or []),
        },
        "zip_editable": zip_editable,
    }


_RUNNERS = {
    "A": run_cat_a,
    "B": run_cat_b,
    "C": run_cat_c,
    "D": run_cat_d,
    "E": run_cat_e,
}


def _parse_time_max_rss_mb(stderr_text: str) -> float | None:
    match = re.search(r"Maximum resident set size \(kbytes\):\s*(\d+)", stderr_text)
    if not match:
        return None
    return round(int(match.group(1)) / 1024.0, 2)


def _run_category_isolated(category: str, out_root: Path) -> dict[str, Any]:
    """Run one category in a clean subprocess so peak RSS is measured per category."""
    cat_json = out_root / f"cat_{category.lower()}" / "category_report.json"
    cmd = [sys.executable, str(Path(__file__).resolve()), "--out", str(out_root), "--category", category]
    time_bin = Path("/usr/bin/time")
    if time_bin.is_file():
        cmd = [str(time_bin), "-v", *cmd]
    proc = subprocess.run(cmd, capture_output=True, text=True, shell=False, timeout=900)
    if proc.returncode != 0:
        raise RuntimeError(
            f"Category {category} failed (rc={proc.returncode}):\n{proc.stdout[-1200:]}\n{proc.stderr[-1200:]}"
        )
    data = json.loads(cat_json.read_text(encoding="utf-8"))
    rss_mb = _parse_time_max_rss_mb(proc.stderr)
    if rss_mb is not None:
        data["peak_rss_mb"] = rss_mb
    return data


async def _run_single(category: str, out_root: Path) -> dict[str, Any]:
    out_root.mkdir(parents=True, exist_ok=True)
    settings = Settings()
    result = await _RUNNERS[category](settings, out_root)
    rss_kb = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    result.setdefault("peak_rss_mb", round(rss_kb / 1024.0, 2))
    cat_json = out_root / f"cat_{category.lower()}" / "category_report.json"
    cat_json.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path, help="Evidence directory outside the repository")
    parser.add_argument("--category", choices=CATEGORIES, default=None, help="Run a single category")
    args = parser.parse_args()
    out = args.out.resolve()
    if out.is_relative_to(Path(__file__).resolve().parents[1]):
        parser.error("--out must be outside the repository")

    if args.category is not None:
        asyncio.run(_run_single(args.category, out))
        return

    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)

    t_all = time.monotonic()
    categories: dict[str, dict[str, Any]] = {}
    for cat in CATEGORIES:
        categories[cat] = _run_category_isolated(cat, out)

    total_elapsed = round(time.monotonic() - t_all, 4)
    completion_rates = [float(c["completion_rate"]) for c in categories.values()]
    summary = {
        "categories_total": len(CATEGORIES),
        "categories_passed": sum(1 for c in completion_rates if c == 1.0),
        "overall_completion_rate": round(sum(completion_rates) / len(CATEGORIES), 4),
        "total_mcp_calls": sum(int(c["mcp_calls"]) for c in categories.values()),
        "total_poll_calls": sum(int(c["poll_calls"]) for c in categories.values()),
        "total_render_count": sum(int(c["render_count"]) for c in categories.values()),
        "total_elapsed_s": total_elapsed,
        "max_peak_rss_mb": max(float(c["peak_rss_mb"]) for c in categories.values()),
    }
    report = {
        "benchmark": "wave12_5_category_agent",
        "wait_ms": WAIT_MS,
        "summary": summary,
        "categories": categories,
    }
    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()

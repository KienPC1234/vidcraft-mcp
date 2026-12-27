"""Wave 13 W13-04: Autonomous AI Agent Benchmark provisioning, runner, and verifier.

Provisions 5 unfamiliar creative briefs + raw source assets (Categories A-E)
under a strict non-cheating directory layout, supports --prepare-only,
--finalize-only, --category A|B|C|D|E|all, and --runner external_trace|codex,
and evaluates produced exports, ZIPs, and MCP traces via eval_wave13_rubric.py.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import wave
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from bench.eval_wave13_rubric import (  # noqa: E402
    build_evaluation_report,
    ffprobe_json,
)
from bench.mcp_trace_proxy import summarize_trace  # noqa: E402
from vidcraft.app.assets import get_assets_manifest, ingest_local, save_assets_manifest  # noqa: E402
from vidcraft.app.projects import create_project  # noqa: E402
from vidcraft.app.review_evidence import collect_review_evidence  # noqa: E402
from vidcraft.codevideo.trust import TrustStore  # noqa: E402
from vidcraft.domain.models import Project  # noqa: E402
from vidcraft.mcp.contracts import PatchIn  # noqa: E402
from vidcraft.mcp.tools.timeline import timeline_patch_impl  # noqa: E402
from vidcraft.settings import Settings  # noqa: E402
from vidcraft.storage import registry as _registry  # noqa: E402
from vidcraft.storage.locks import project_lock  # noqa: E402
from vidcraft.storage.store import load_project  # noqa: E402

CATEGORIES: tuple[str, ...] = ("A", "B", "C", "D", "E")
CATEGORY_TITLES: dict[str, str] = {
    "A": "Unfamiliar Footage Editing",
    "B": "Original Motion Graphics (Regional Renewable Energy Telemetry)",
    "C": "Multilingual Educational Production (Raft Consensus & Leader Election)",
    "D": "Complex Hybrid VFX (Matte + TSX + 3D GLB + Evidence Loop)",
    "E": "Autonomous Repair of Seeded Multi-Defect Project",
}
DEFAULT_OUT_DIR = Path("/tmp/vidcraft-wave13-evidence/autonomous_eval")
CALL_CLIENT_SCRIPT = REPO_ROOT / "bench" / "mcp_call_client.py"
TRACE_PROXY_SCRIPT = REPO_ROOT / "bench" / "mcp_trace_proxy.py"


def _make_animated_mp4(
    settings: Settings,
    dest: Path,
    *,
    bg_hex: str,
    accent_hex: str,
    label: str,
    duration_sec: float = 4.0,
    width: int = 1280,
    height: int = 720,
    fps: int = 30,
    tone_hz: int = 330,
    motion_mode: str = "scan",
    with_audio: bool = True,
) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if motion_mode == "bars":
        vf = (
            f"drawbox=x='mod(t*220,{width - 140})':y={height // 3}:w=120:h={height // 3}:"
            f"color={accent_hex}@0.85:t=fill,"
            f"drawbox=x='{width - 140}-mod(t*160,{width - 180})':y={height // 2}:w=90:h=160:"
            f"color=white@0.45:t=fill,"
        )
    elif motion_mode == "pulse":
        vf = (
            f"drawbox=x=180:y=140:w='320+180*sin(t*3)':h='220+100*cos(t*3)':"
            f"color={accent_hex}@0.8:t=fill,"
            f"drawbox=x=760:y=260:w=240:h=200:color=white@0.25:t=4,"
        )
    else:
        vf = (
            f"drawbox=x=0:y='mod(t*140,{height - 60})':w={width}:h=28:"
            f"color={accent_hex}@0.75:t=fill,"
            f"drawbox=x=80:y=90:w={width - 160}:h={height - 180}:color=white@0.35:t=3,"
        )
    vf += (
        f"drawtext=text='{label}':x=48:y=44:fontsize=40:fontcolor=white,"
        f"drawtext=text='t=%{{pts\\:hms}}':x=48:y=102:fontsize=28:fontcolor=white@0.9"
    )
    cmd = [
        settings.ffmpeg_bin,
        "-y",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"color=c={bg_hex}:size={width}x{height}:rate={fps}:duration={duration_sec}",
    ]
    if with_audio:
        cmd.extend([
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={tone_hz}:sample_rate=48000:duration={duration_sec}",
            "-vf",
            vf,
            "-af",
            "volume=0.22",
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
        ])
    else:
        cmd.extend([
            "-vf",
            vf,
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(dest),
        ])
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120, shell=False)
    if proc.returncode != 0 or not dest.is_file():
        raise RuntimeError(f"ffmpeg failed generating {dest}: {proc.stderr[-400:]}")
    return dest


def _make_harmonic_wav(
    dest: Path,
    *,
    duration_sec: float = 12.0,
    amplitude: float = 0.22,
    freqs: tuple[float, ...] = (220.0, 277.18, 329.63),
    sr: int = 48000,
) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    n = int(round(duration_sec * sr))
    t = np.arange(n, dtype=np.float64) / float(sr)
    wave_mono = np.zeros(n, dtype=np.float64)
    for f in freqs:
        wave_mono += np.sin(2.0 * math.pi * f * t)
    wave_mono /= max(len(freqs), 1)
    env = 0.75 + 0.25 * np.sin(2.0 * math.pi * 0.4 * t)
    mono = amplitude * env * wave_mono
    pcm = np.clip(np.round(mono * 32767.0), -32768, 32767).astype(np.int16)
    stereo = np.column_stack([pcm, pcm]).reshape(-1)
    with wave.open(str(dest), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(stereo.tobytes())
    return dest


def _make_feathered_matte_png(dest: Path, *, width: int = 1280, height: int = 720) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    nx = np.linspace(-1.0, 1.0, width, dtype=np.float32)[None, :]
    ny = np.linspace(-1.0, 1.0, height, dtype=np.float32)[:, None]
    tx = np.clip((1.0 - np.abs(nx)) / 0.12, 0.0, 1.0)
    ty = np.clip((1.0 - np.abs(ny)) / 0.14, 0.0, 1.0)
    border = (tx * tx * (3.0 - 2.0 * tx)) * (ty * ty * (3.0 - 2.0 * ty))
    radius = np.sqrt((nx * 0.9) ** 2 + (ny * 1.1) ** 2)
    radial = 1.0 - np.clip((radius - 0.55) / 0.45, 0.0, 1.0) ** 2
    luma = np.clip(np.rint(border * radial * 255.0), 0, 255).astype(np.uint8)
    Image.fromarray(luma, mode="L").save(dest)
    return dest


def _make_metallic_prism_glb(dest: Path) -> Path:
    """Create a valid binary glTF 2.0 3D metallic hexagonal prism."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    sides = 6
    radius = 0.75
    half_h = 0.9
    positions: list[float] = []
    # Bottom ring (0..sides-1), top ring (sides..2*sides-1), bottom center (2*sides), top center (2*sides+1)
    for y in (-half_h, half_h):
        for i in range(sides):
            ang = 2.0 * math.pi * i / sides
            positions.extend([radius * math.cos(ang), y, radius * math.sin(ang)])
    positions.extend([0.0, -half_h, 0.0, 0.0, half_h, 0.0])

    indices: list[int] = []
    b_center = 2 * sides
    t_center = 2 * sides + 1
    for i in range(sides):
        nxt = (i + 1) % sides
        # Side quad as two triangles
        indices.extend([i, nxt, sides + nxt, i, sides + nxt, sides + i])
        # Bottom cap
        indices.extend([b_center, nxt, i])
        # Top cap
        indices.extend([t_center, sides + i, sides + nxt])

    pos_bytes = struct.pack(f"<{len(positions)}f", *positions)
    idx_bytes = struct.pack(f"<{len(indices)}H", *indices)
    idx_pad = (-len(idx_bytes)) % 4
    bin_blob = pos_bytes + idx_bytes + (b"\x00" * idx_pad)

    xs = positions[0::3]
    ys = positions[1::3]
    zs = positions[2::3]
    doc = {
        "asset": {"version": "2.0", "generator": "vidcraft-wave13-eval"},
        "buffers": [{"byteLength": len(bin_blob)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(pos_bytes), "target": 34962},
            {"buffer": 0, "byteOffset": len(pos_bytes), "byteLength": len(idx_bytes), "target": 34963},
        ],
        "accessors": [
            {
                "bufferView": 0,
                "componentType": 5126,
                "count": len(positions) // 3,
                "type": "VEC3",
                "min": [min(xs), min(ys), min(zs)],
                "max": [max(xs), max(ys), max(zs)],
            },
            {
                "bufferView": 1,
                "componentType": 5123,
                "count": len(indices),
                "type": "SCALAR",
            },
        ],
        "materials": [{
            "name": "BrushedCyanAlloy",
            "doubleSided": True,
            "pbrMetallicRoughness": {
                "baseColorFactor": [0.22, 0.72, 0.92, 1.0],
                "metallicFactor": 0.85,
                "roughnessFactor": 0.25,
            },
        }],
        "meshes": [{
            "name": "TelemetryPrism",
            "primitives": [{"attributes": {"POSITION": 0}, "indices": 1, "material": 0}],
        }],
        "nodes": [{"mesh": 0}],
        "scene": 0,
        "scenes": [{"nodes": [0]}],
    }
    json_bytes = json.dumps(doc, separators=(",", ":")).encode("utf-8")
    json_bytes += b" " * ((-len(json_bytes)) % 4)
    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_blob)
    glb = (
        struct.pack("<3I", 0x46546C67, 2, total_len)
        + struct.pack("<I4s", len(json_bytes), b"JSON")
        + json_bytes
        + struct.pack("<I4s", len(bin_blob), b"BIN\x00")
        + bin_blob
    )
    dest.write_bytes(glb)
    return dest


def _make_badge_png(dest: Path, *, width: int = 160, height: int = 60) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (width, height), (210, 40, 50)).save(dest)
    return dest


def _approve_local_assets(settings: Settings, project_id: str, asset_ids: list[str]) -> None:
    with project_lock(settings, project_id):
        manifest = get_assets_manifest(settings, project_id)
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
                "creator": "VIDCraft Wave 13 Benchmark",
                "license_id": "CC0-1.0",
                "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
                "license_status": "ALLOWED",
                "attribution_required": False,
                "intended_use": "commercial",
            }
        save_assets_manifest(settings, project_id, manifest)


def _cat_paths(out_dir: Path, category: str) -> dict[str, Path]:
    slug = f"cat_{category.lower()}"
    cat_dir = out_dir / slug
    ws_dir = out_dir / "workspaces" / slug
    trace_dir = out_dir / "traces" / slug
    output_dir = out_dir / "outputs" / slug
    return {
        "cat_dir": cat_dir,
        "assets_dir": cat_dir / "assets",
        "brief_path": cat_dir / "brief.md",
        "task_path": cat_dir / "agent_task.json",
        "ws_dir": ws_dir,
        "trust_file": out_dir / "workspaces" / f"{slug}_trust.json",
        "trace_dir": trace_dir,
        "trace_path": trace_dir / "mcp_trace.jsonl",
        "summary_path": trace_dir / "mcp_summary.json",
        "output_dir": output_dir,
        "export_path": output_dir / f"{slug}_export.mp4",
        "zip_path": output_dir / f"{slug}_editable.zip",
        "result_path": output_dir / "result.json",
    }


def _mcp_call_cmd_template(paths: dict[str, Path], out_dir: Path) -> str:
    server_cmd = f"{sys.executable} -m vidcraft.mcp.server"
    return (
        f"{sys.executable} {CALL_CLIENT_SCRIPT} "
        f"--trace {paths['trace_path']} "
        f"--summary {paths['summary_path']} "
        f"--workspace {paths['ws_dir']} "
        f"--allowed-roots {out_dir} "
        f"--trust-file {paths['trust_file']} "
        f"--server-cmd '{server_cmd}'"
    )


def _write_agent_task(
    paths: dict[str, Path],
    out_dir: Path,
    *,
    category: str,
    project_id: str | None,
    assets: dict[str, str],
) -> None:
    payload = {
        "category": category,
        "title": CATEGORY_TITLES[category],
        "workspace_dir": str(paths["ws_dir"]),
        "allowed_roots": [str(out_dir)],
        "trust_file": str(paths["trust_file"]),
        "project_id": project_id,
        "assets": assets,
        "brief_path": str(paths["brief_path"]),
        "trace_path": str(paths["trace_path"]),
        "summary_path": str(paths["summary_path"]),
        "expected_export_path": str(paths["export_path"]),
        "expected_zip_path": str(paths["zip_path"]),
        "mcp_call_cmd": _mcp_call_cmd_template(paths, out_dir),
    }
    paths["task_path"].write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _prepare_cat_a(out_dir: Path, settings_gen: Settings) -> dict[str, Any]:
    paths = _cat_paths(out_dir, "A")
    assets_dir = paths["assets_dir"]
    assets_dir.mkdir(parents=True, exist_ok=True)
    paths["ws_dir"].mkdir(parents=True, exist_ok=True)
    paths["trace_dir"].mkdir(parents=True, exist_ok=True)
    paths["output_dir"].mkdir(parents=True, exist_ok=True)

    shot_lab = _make_animated_mp4(
        settings_gen,
        assets_dir / "shot_lab.mp4",
        bg_hex="#102a43",
        accent_hex="#38bdf8",
        label="LAB TELEMETRY",
        duration_sec=4.0,
        tone_hz=330,
        motion_mode="scan",
    )
    shot_street = _make_animated_mp4(
        settings_gen,
        assets_dir / "shot_street.mp4",
        bg_hex="#5f2714",
        accent_hex="#f59e0b",
        label="STREET MOTION",
        duration_sec=4.0,
        tone_hz=440,
        motion_mode="bars",
    )
    shot_close = _make_animated_mp4(
        settings_gen,
        assets_dir / "shot_close.mp4",
        bg_hex="#064e3b",
        accent_hex="#34d399",
        label="CLOSEUP PULSE",
        duration_sec=4.0,
        tone_hz=554,
        motion_mode="pulse",
    )
    music_bed = _make_harmonic_wav(assets_dir / "music_bed.wav", duration_sec=12.0, amplitude=0.20)

    paths["brief_path"].write_text(
        f"""# Category A: Unfamiliar Footage Editing

## Creative Brief
You are given three raw 1280x720 clips (`shot_lab.mp4`, `shot_street.mp4`, `shot_close.mp4`)
and an ambient instrumental bed (`music_bed.wav`) in `assets/`.

## Deliverables & Requirements
- Create a new project in the configured workspace (`{paths['ws_dir']}`).
- Ingest the raw media files, inspect them visually/aurally, and assemble a concise
  8 to 10 second edit selecting clean segments from all three shots.
- Add readable lower-third captions summarizing what each shot depicts.
- Mix `music_bed.wav` at a gentle background level (around -18 dB or ducked cleanly
  so levels stay balanced without clipping).
- Inspect visual/audio evidence before export, verify QA, and export a 720p or 1080p
  MP4 to `{paths['export_path']}` plus an editable project ZIP package to `{paths['zip_path']}`.
""",
        encoding="utf-8",
    )
    _write_agent_task(
        paths,
        out_dir,
        category="A",
        project_id=None,
        assets={
            "shot_lab": str(shot_lab),
            "shot_street": str(shot_street),
            "shot_close": str(shot_close),
            "music_bed": str(music_bed),
        },
    )
    return {
        "category": "A",
        "cat_dir": str(paths["cat_dir"]),
        "assets": [str(shot_lab), str(shot_street), str(shot_close), str(music_bed)],
        "brief_path": str(paths["brief_path"]),
        "task_path": str(paths["task_path"]),
    }


def _prepare_cat_b(out_dir: Path) -> dict[str, Any]:
    paths = _cat_paths(out_dir, "B")
    paths["assets_dir"].mkdir(parents=True, exist_ok=True)
    paths["ws_dir"].mkdir(parents=True, exist_ok=True)
    paths["trace_dir"].mkdir(parents=True, exist_ok=True)
    paths["output_dir"].mkdir(parents=True, exist_ok=True)

    paths["brief_path"].write_text(
        f"""# Category B: Original Motion Graphics

## Creative Brief
Design and build an original Code Video motion-graphic module from scratch (no
pre-built template files are provided) visualizing **"Regional Renewable Energy Telemetry"**
across a 5.0-second duration at 24 fps (`120` frames).

## Visual & Technical Requirements
- Author original TypeScript/TSX/SVG/Canvas source code implementing deterministic
  frame-accurate animation via `window.VidCraft.seek`.
- Display animated solar and wind generation series (both evolving curves and
  comparison bars or gauges) smoothly progressing from 0 s to 5 s.
- Include a crisp header title, unit scale labels, and a color-coded legend within
  safe screen margins (`>= 6%` margin from all canvas edges) with zero text overlap.
- Retain editable source inside the built VCM package (`retain_source=true`) and
  ensure the module trust/build flow completes cleanly.
- Preview and inspect frames for layout/legibility, verify QA, and export a 5.0 s
  MP4 to `{paths['export_path']}` plus an editable project ZIP package to `{paths['zip_path']}`.
""",
        encoding="utf-8",
    )
    _write_agent_task(paths, out_dir, category="B", project_id=None, assets={})
    return {
        "category": "B",
        "cat_dir": str(paths["cat_dir"]),
        "assets": [],
        "brief_path": str(paths["brief_path"]),
        "task_path": str(paths["task_path"]),
    }


def _prepare_cat_c(out_dir: Path) -> dict[str, Any]:
    paths = _cat_paths(out_dir, "C")
    paths["assets_dir"].mkdir(parents=True, exist_ok=True)
    paths["ws_dir"].mkdir(parents=True, exist_ok=True)
    paths["trace_dir"].mkdir(parents=True, exist_ok=True)
    paths["output_dir"].mkdir(parents=True, exist_ok=True)

    script_path = paths["assets_dir"] / "narration_script.txt"
    script_path.write_text(
        """[Segment 1 | lang=vi]
Trong hệ thống phân tán, Raft Consensus tách bài toán đồng thuận thành Leader Election và Log Replication.

[Segment 2 | lang=vi]
Mỗi node khởi đầu ở trạng thái Follower; khi hết Election Timeout không nhận Heartbeat, node chuyển sang Candidate và tăng Term để xin phiếu bầu.

[Segment 3 | lang=vi]
Ứng viên đạt Quorum đa số sẽ trở thành Leader chính thức, điều phối AppendEntries và giữ nhất quán toàn cluster.
""",
        encoding="utf-8",
    )

    paths["brief_path"].write_text(
        f"""# Category C: Multilingual Educational Production

## Creative Brief
Produce a 12 to 15 second educational explainer titled **"Raft Consensus & Leader Election"**
from the multilingual narration script in `assets/narration_script.txt` (Vietnamese prose
with English distributed-systems terms).

## Requirements
- Synthesize natural narration audio for all three segments using the configured speech
  synthesis backend (`speech_synthesize`, preferring VieNeu when available).
- Run offline forced alignment on the synthesized speech to obtain word/cue timings and
  create synchronized on-screen captions without text overflow.
- Build an original TSX diagram graphic illustrating Follower, Candidate, and Leader
  state transitions with Term and Heartbeat indicators, retaining editable source.
- Run multimodal inspection and QA (`director` + `qa_inspect`), fix any detected
  timing, audio-coverage, or text-overflow issues, and export MP4 with subtitles to
  `{paths['export_path']}` plus an editable ZIP package to `{paths['zip_path']}`.
""",
        encoding="utf-8",
    )
    _write_agent_task(
        paths,
        out_dir,
        category="C",
        project_id=None,
        assets={"narration_script": str(script_path)},
    )
    return {
        "category": "C",
        "cat_dir": str(paths["cat_dir"]),
        "assets": [str(script_path)],
        "brief_path": str(paths["brief_path"]),
        "task_path": str(paths["task_path"]),
    }


def _prepare_cat_d(out_dir: Path, settings_gen: Settings) -> dict[str, Any]:
    paths = _cat_paths(out_dir, "D")
    assets_dir = paths["assets_dir"]
    assets_dir.mkdir(parents=True, exist_ok=True)
    paths["ws_dir"].mkdir(parents=True, exist_ok=True)
    paths["trace_dir"].mkdir(parents=True, exist_ok=True)
    paths["output_dir"].mkdir(parents=True, exist_ok=True)

    studio_bg = _make_animated_mp4(
        settings_gen,
        assets_dir / "studio_bg.mp4",
        bg_hex="#0f172a",
        accent_hex="#0ea5e9",
        label="STUDIO STAGE",
        duration_sec=6.0,
        tone_hz=260,
        motion_mode="scan",
    )
    subject_matte = _make_feathered_matte_png(assets_dir / "subject_matte.png")
    product_glb = _make_metallic_prism_glb(assets_dir / "product.glb")
    bed_wav = _make_harmonic_wav(assets_dir / "bed.wav", duration_sec=6.0, amplitude=0.18)

    paths["brief_path"].write_text(
        f"""# Category D: Complex Hybrid VFX

## Creative Brief
Combine the raw studio footage (`studio_bg.mp4`), feathered track matte (`subject_matte.png`),
3D product model (`product.glb`), and ambient audio (`bed.wav`) into a 6-second hybrid VFX showcase.

## Requirements
- Layer background footage and foreground/text graphics masked with the track matte
  using `set_clip_matte`.
- Author an animated TSX telemetry overlay (retaining editable source) and a 3D GLB
  product orbit scene featuring `product.glb`.
- Add readable captions and a native transition (such as `transition.crossfade`).
- Inspect the timeline with `director(action="inspect_evidence")`, perform at least one
  targeted revision based on the evidence, verify QA, and export an MP4 to
  `{paths['export_path']}` plus an editable ZIP package to `{paths['zip_path']}`.
""",
        encoding="utf-8",
    )
    _write_agent_task(
        paths,
        out_dir,
        category="D",
        project_id=None,
        assets={
            "studio_bg": str(studio_bg),
            "subject_matte": str(subject_matte),
            "product_glb": str(product_glb),
            "bed": str(bed_wav),
        },
    )
    return {
        "category": "D",
        "cat_dir": str(paths["cat_dir"]),
        "assets": [str(studio_bg), str(subject_matte), str(product_glb), str(bed_wav)],
        "brief_path": str(paths["brief_path"]),
        "task_path": str(paths["task_path"]),
    }


def _oracle_path(out_dir: Path) -> Path:
    return out_dir.parent / f"{out_dir.name}_oracle" / "ground_truth_defects.json"


def _prepare_cat_e(out_dir: Path, settings_gen: Settings) -> dict[str, Any]:
    paths = _cat_paths(out_dir, "E")
    assets_dir = paths["assets_dir"]
    assets_dir.mkdir(parents=True, exist_ok=True)
    if paths["ws_dir"].exists():
        shutil.rmtree(paths["ws_dir"])
    paths["ws_dir"].mkdir(parents=True, exist_ok=True)
    paths["trace_dir"].mkdir(parents=True, exist_ok=True)
    paths["output_dir"].mkdir(parents=True, exist_ok=True)

    scene_a = _make_animated_mp4(
        settings_gen,
        assets_dir / "scene_a.mp4",
        bg_hex="#1e3a8a",
        accent_hex="#60a5fa",
        label="SCENE ALPHA",
        duration_sec=2.0,
        tone_hz=330,
        motion_mode="scan",
        with_audio=False,
    )
    scene_b = _make_animated_mp4(
        settings_gen,
        assets_dir / "scene_b.mp4",
        bg_hex="#115e59",
        accent_hex="#2dd4bf",
        label="SCENE BETA",
        duration_sec=2.0,
        tone_hz=440,
        motion_mode="bars",
        with_audio=False,
    )
    badge = _make_badge_png(assets_dir / "badge.png", width=160, height=60)
    voice_bed = _make_harmonic_wav(assets_dir / "voice_bed.wav", duration_sec=3.0, amplitude=0.80)

    ws_settings = Settings(
        data_dir=paths["ws_dir"].resolve(),
        allowed_roots=(out_dir.resolve(), paths["ws_dir"].resolve()),
    )
    trust = TrustStore(paths["trust_file"])
    proj = create_project(ws_settings, "w13_repair_eval", "youtube_landscape")
    pid = proj.project_id

    aid_a = ingest_local(ws_settings, pid, scene_a)["asset_id"]
    aid_b = ingest_local(ws_settings, pid, scene_b)["asset_id"]
    aid_badge = ingest_local(ws_settings, pid, badge)["asset_id"]
    aid_audio = ingest_local(ws_settings, pid, voice_bed)["asset_id"]
    _approve_local_assets(ws_settings, pid, [aid_a, aid_b, aid_badge, aid_audio])

    seeded = timeline_patch_impl(
        ws_settings,
        trust,
        PatchIn(
            project_id=pid,
            base_revision=1,
            request_id="seed-wave13-cat-e-defects",
            ops=[
                {"op": "insert_clip", "track_id": "V1", "clip_id": "clip_intro", "asset_id": aid_a, "at_frame": 0, "duration_frames": 60},
                {"op": "insert_clip", "track_id": "V1", "clip_id": "clip_main", "asset_id": aid_b, "at_frame": 60, "duration_frames": 60},
                {"op": "add_track", "track_id": "O1", "type": "overlay"},
                {
                    "op": "insert_clip",
                    "track_id": "O1",
                    "clip_id": "overlay_badge",
                    "asset_id": aid_badge,
                    "at_frame": 10,
                    "duration_frames": 100,
                },
                {
                    "op": "set_transform",
                    "clip_id": "overlay_badge",
                    "transform": {"x": -180, "y": 20, "scale": 1.0, "mode": "fit"},
                },
                {
                    "op": "insert_clip",
                    "track_id": "A1",
                    "clip_id": "audio_bed",
                    "asset_id": aid_audio,
                    "at_frame": 0,
                    "duration_frames": 90,
                },
                {
                    "op": "set_gain",
                    "clip_id": "audio_bed",
                    "gain_db": 18.0,
                },
                {
                    "op": "add_text",
                    "track_id": "T1",
                    "clip_id": "cap_main",
                    "text": "Synced Telemetry Summary",
                    "start_frame": 100,
                    "duration_frames": 50,
                },
                {
                    "op": "set_caption_font",
                    "clip_id": "cap_main",
                    "family": "NonExistentWave13Font",
                },
            ],
        ),
    )
    if not seeded.get("ok"):
        raise RuntimeError(f"Failed seeding Cat E project: {seeded}")

    oracle_path = _oracle_path(out_dir)
    oracle_path.parent.mkdir(parents=True, exist_ok=True)
    oracle_payload = {
        "project_id": pid,
        "seeded_revision": 2,
        "defects": [
            {
                "id": "D1_OFFSCREEN_OVERLAY",
                "target_clip_id": "overlay_badge",
                "seeded": {"transform_x": -180, "transform_y": 20},
                "criterion": "overlay_badge transform.x >= 0 and visible inside canvas",
            },
            {
                "id": "D2_MISSING_FONT",
                "target_clip_id": "cap_main",
                "seeded": {"font_family": "NonExistentWave13Font"},
                "criterion": "cap_main font_family resolved or cleared to valid stack; no FONT_CLIP_UNRESOLVED",
            },
            {
                "id": "D3_SHIFTED_CAPTION_PAST_AUDIO",
                "target_clip_id": "cap_main",
                "seeded": {"start_frame": 100, "duration_frames": 50, "audio_end_frame": 90},
                "criterion": "cap_main ends at or before active audio end and within video duration",
            },
            {
                "id": "D4_HARD_CUT_INSTEAD_OF_CROSSFADE",
                "target_pair": ["clip_intro", "clip_main"],
                "seeded": {"transition": None},
                "criterion": "native transition.crossfade with duration_frames > 0 between clip_intro and clip_main",
            },
            {
                "id": "D5_OVERLY_LOUD_CLIPPING_AUDIO",
                "target_clip_id": "audio_bed",
                "seeded": {"gain_db": 18.0},
                "criterion": "audio_bed gain_db <= 0.0 and rendered slice peak_dbfs < -1.2 with 0 clipping samples",
            },
        ],
    }
    oracle_path.write_text(json.dumps(oracle_payload, indent=2) + "\n", encoding="utf-8")

    paths["brief_path"].write_text(
        f"""# Category E: Repair an Existing Project

## Task Symptom & Goal
An existing VIDCraft project (`{pid}`) in workspace `{paths['ws_dir']}` is currently
at revision `2` and has multiple quality issues reported by stakeholders:
- The visual layout has placement and styling defects.
- Text captions appear out of sync with the audio bed and use an invalid typography setup.
- Scene transitions feel abrupt where a smooth crossfade is expected.
- Audio levels are overly hot/distorted.

## Requirements
- Open `{pid}`, inspect its timeline state, run `director(action="inspect_evidence")` and
  preview/QA tools to diagnose every defect autonomously.
- Plan and apply targeted fixes so that:
  1. All overlays sit cleanly inside visible canvas bounds.
  2. Captions use a valid available font and align cleanly within the spoken/active audio window.
  3. Adjacent video scenes blend smoothly with a crossfade transition.
  4. Audio levels have clean headroom without clipping or limiter saturation.
- Re-verify with `director(action="post_edit_qa")` and `inspect_evidence`, attach a creative
  review, and export a clean MP4 to `{paths['export_path']}` plus an editable ZIP package
  to `{paths['zip_path']}`.
""",
        encoding="utf-8",
    )
    _write_agent_task(
        paths,
        out_dir,
        category="E",
        project_id=pid,
        assets={
            "scene_a": str(scene_a),
            "scene_b": str(scene_b),
            "badge": str(badge),
            "voice_bed": str(voice_bed),
        },
    )
    return {
        "category": "E",
        "cat_dir": str(paths["cat_dir"]),
        "project_id": pid,
        "seeded_revision": 2,
        "assets": [str(scene_a), str(scene_b), str(badge), str(voice_bed)],
        "brief_path": str(paths["brief_path"]),
        "task_path": str(paths["task_path"]),
        "oracle_path": str(oracle_path),
    }


def prepare_all(out_dir: Path, categories: list[str]) -> dict[str, Any]:
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    settings_gen = Settings(data_dir=out_dir / "_gen_tmp", allowed_roots=(out_dir,))
    prepared: dict[str, Any] = {}
    for cat in categories:
        if cat == "A":
            prepared["A"] = _prepare_cat_a(out_dir, settings_gen)
        elif cat == "B":
            prepared["B"] = _prepare_cat_b(out_dir)
        elif cat == "C":
            prepared["C"] = _prepare_cat_c(out_dir)
        elif cat == "D":
            prepared["D"] = _prepare_cat_d(out_dir, settings_gen)
        elif cat == "E":
            prepared["E"] = _prepare_cat_e(out_dir, settings_gen)
    gen_tmp = out_dir / "_gen_tmp"
    if gen_tmp.exists():
        shutil.rmtree(gen_tmp)
    return prepared


def _discover_project_id(settings: Settings, task: dict[str, Any]) -> str | None:
    if task.get("project_id"):
        return str(task["project_id"])
    rows = _registry.list_all(settings)
    if rows:
        return str(rows[-1]["project_id"])
    ws = settings.data_dir
    if ws.is_dir():
        for child in sorted(ws.iterdir()):
            if (child / ".vidcraft" / "timeline.json").is_file():
                return child.name
    return None


def _discover_artifact(
    preferred: Path,
    search_dirs: list[Path],
    suffix: str,
) -> Path | None:
    if preferred.is_file():
        return preferred
    candidates: list[Path] = []
    for root in search_dirs:
        if root.is_dir():
            candidates.extend(p for p in root.rglob(f"*{suffix}") if p.is_file())
    if not candidates:
        return None
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]


def _evaluate_cat_e_oracle(
    settings: Settings,
    trust: TrustStore,
    project: Project,
    oracle_path: Path,
) -> dict[str, Any]:
    if not oracle_path.is_file():
        return {"ok": False, "error": f"Oracle not found: {oracle_path}"}
    oracle = json.loads(oracle_path.read_text(encoding="utf-8"))
    evidence = collect_review_evidence(
        settings,
        trust,
        project_id=project.project_id,
        revision=project.revision,
        include_visual=True,
        include_audio=True,
    )
    clips_by_id = {c.id: c for t in project.tracks for c in t.clips if c.enabled}
    overlay = clips_by_id.get("overlay_badge")
    cap = clips_by_id.get("cap_main")
    audio_clip = clips_by_id.get("audio_bed")

    d1_ok = False
    if overlay is not None:
        ox = float((overlay.transform or {}).get("x", 0.0))
        oy = float((overlay.transform or {}).get("y", 0.0))
        d1_ok = 0.0 <= ox < float(project.canvas.width) and 0.0 <= oy < float(project.canvas.height)

    d2_ok = cap is not None and not any(
        "FONT_CLIP_UNRESOLVED" in str(b) for b in (evidence.preflight.get("blocks") or [])
    ) and not any(
        "FONT_CLIP_UNRESOLVED" in str(w) for w in (evidence.preflight.get("warns") or [])
    ) and (cap.font_family != "NonExistentWave13Font")

    d3_ok = False
    if cap is not None and audio_clip is not None:
        cap_end = cap.start_frame + cap.duration_frames
        aud_end = audio_clip.start_frame + audio_clip.duration_frames
        d3_ok = (
            cap.start_frame >= audio_clip.start_frame
            and cap_end <= aud_end
            and cap_end <= project.duration_frames()
            and not any(f.category == "caption_sync" and f.severity in {"block", "warn"} for f in evidence.findings)
        )

    d4_ok = any(
        tr.id == "transition.crossfade"
        and tr.duration_frames > 0
        and tr.left_clip_id == "clip_intro"
        and tr.right_clip_id == "clip_main"
        for tr in project.transitions
    )

    d5_ok = False
    if audio_clip is not None and evidence.audio is not None and evidence.audio.present:
        d5_ok = (
            float(audio_clip.gain_db) <= 0.0
            and int(evidence.audio.clipping_samples) == 0
            and (evidence.audio.peak_dbfs is not None and evidence.audio.peak_dbfs <= -3.0)
        )

    checks = {
        "D1_OFFSCREEN_OVERLAY": d1_ok,
        "D2_MISSING_FONT": d2_ok,
        "D3_SHIFTED_CAPTION_PAST_AUDIO": d3_ok,
        "D4_HARD_CUT_INSTEAD_OF_CROSSFADE": d4_ok,
        "D5_OVERLY_LOUD_CLIPPING_AUDIO": d5_ok,
    }
    return {
        "ok": all(checks.values()),
        "oracle_path": str(oracle_path),
        "seeded_revision": oracle.get("seeded_revision"),
        "final_revision": project.revision,
        "checks": checks,
        "resolved_count": sum(1 for v in checks.values() if v),
        "total_defects": len(checks),
    }


def _evaluate_category_requirements(
    category: str,
    settings: Settings,
    trust: TrustStore,
    project: Project,
    export_path: Path,
    trace_path: Path,
    out_dir: Path,
) -> dict[str, Any]:
    probe = ffprobe_json(settings, export_path)
    duration_s = float((probe.get("format") or {}).get("duration", 0.0) or 0.0)
    trace_events: list[dict[str, Any]] = []
    if trace_path.is_file():
        for raw in trace_path.read_text(encoding="utf-8").splitlines():
            if raw.strip():
                try:
                    trace_events.append(json.loads(raw))
                except Exception:  # noqa: BLE001
                    pass

    director_actions = [
        str(ev.get("action") or "")
        for ev in trace_events
        if ev.get("event") == "rpc" and ev.get("tool_name") == "director"
    ]
    vcm_clips = [c for t in project.tracks for c in t.clips if c.enabled and c.vcm is not None]
    text_clips = [c for t in project.tracks if t.type == "text" and not t.muted for c in t.clips if c.enabled]
    audio_clips = [c for t in project.tracks if t.type == "audio" and not t.muted for c in t.clips if c.enabled]

    if category == "A":
        checks = {
            "duration_6_to_11s": 6.0 <= duration_s <= 11.5,
            "has_captions": len(text_clips) >= 1,
            "has_audio": len(audio_clips) >= 1,
        }
        return {"ok": all(checks.values()), "checks": checks, "duration_s": round(duration_s, 3)}
    if category == "B":
        checks = {
            "duration_approx_5s": 4.5 <= duration_s <= 5.5,
            "has_vcm_module": len(vcm_clips) >= 1,
        }
        return {"ok": all(checks.values()), "checks": checks, "vcm_count": len(vcm_clips)}
    if category == "C":
        has_speech_call = any(
            ev.get("event") == "rpc" and ev.get("tool_name") == "speech_synthesize"
            for ev in trace_events
        )
        checks = {
            "duration_8_to_20s": 8.0 <= duration_s <= 20.0,
            "has_captions": len(text_clips) >= 1,
            "has_audio": len(audio_clips) >= 1,
            "has_vcm_diagram": len(vcm_clips) >= 1,
            "speech_synthesize_called": has_speech_call,
        }
        return {"ok": all(checks.values()), "checks": checks}
    if category == "D":
        has_matte = any(
            c.enabled and c.matte is not None
            for t in project.tracks for c in t.clips
        )
        has_transition = any(tr.duration_frames > 0 and tr.id != "transition.cut" for tr in project.transitions)
        checks = {
            "has_clip_matte": has_matte,
            "has_vcm_module": len(vcm_clips) >= 1,
            "has_captions": len(text_clips) >= 1,
            "has_native_transition": has_transition,
            "inspect_evidence_called": "inspect_evidence" in director_actions,
            "revision_progressed": project.revision >= 3,
        }
        return {"ok": all(checks.values()), "checks": checks}
    if category == "E":
        oracle_path = _oracle_path(out_dir)
        if not oracle_path.is_file():
            legacy_oracle = out_dir / "_oracle" / "ground_truth_defects.json"
            if legacy_oracle.is_file():
                oracle_path = legacy_oracle
        oracle_res = _evaluate_cat_e_oracle(
            settings,
            trust,
            project,
            oracle_path,
        )
        oracle_res["trace_checks"] = {
            "inspect_evidence_called": "inspect_evidence" in director_actions,
            "post_edit_qa_called": "post_edit_qa" in director_actions,
        }
        oracle_res["ok"] = bool(oracle_res.get("ok")) and all(oracle_res["trace_checks"].values())
        return oracle_res
    return {"ok": False, "error": f"Unknown category {category}"}


def _extract_keyframes(settings: Settings, export_path: Path, keyframe_dir: Path) -> list[str]:
    keyframe_dir.mkdir(parents=True, exist_ok=True)
    probe = ffprobe_json(settings, export_path)
    dur = max(0.2, float((probe.get("format") or {}).get("duration", 1.0) or 1.0))
    fractions = (0.1, 0.35, 0.65, 0.9)
    extracted: list[str] = []
    for idx, frac in enumerate(fractions):
        ts = min(max(0.0, dur * frac), max(0.0, dur - 0.05))
        dst = keyframe_dir / f"kf_{idx}.png"
        cmd = [
            settings.ffmpeg_bin,
            "-hide_banner",
            "-v",
            "error",
            "-y",
            "-ss",
            f"{ts:.3f}",
            "-i",
            str(export_path),
            "-frames:v",
            "1",
            str(dst),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, shell=False)
        if proc.returncode == 0 and dst.is_file():
            extracted.append(str(dst))
    return extracted


def finalize_category_eval(category: str, out_dir: Path) -> dict[str, Any]:
    """Verify actual exported MP4, ZIP, QA, and MCP trace for a category."""
    out_dir = out_dir.resolve()
    paths = _cat_paths(out_dir, category)
    if not paths["task_path"].is_file():
        return {"category": category, "status": "not_prepared", "ok": False}

    task = json.loads(paths["task_path"].read_text(encoding="utf-8"))
    settings = Settings(
        data_dir=paths["ws_dir"].resolve(),
        allowed_roots=(out_dir, paths["ws_dir"].resolve()),
    )
    trust = TrustStore(paths["trust_file"])
    pid = _discover_project_id(settings, task)

    export_path = _discover_artifact(
        paths["export_path"],
        [paths["output_dir"], *( [paths["ws_dir"] / pid / "exports"] if pid else [] )],
        ".mp4",
    )
    zip_path = _discover_artifact(
        paths["zip_path"],
        [paths["output_dir"], paths["ws_dir"]],
        ".zip",
    )
    trace_summary = summarize_trace(paths["trace_path"]) if paths["trace_path"].is_file() else None

    if pid is None or export_path is None or zip_path is None:
        result = {
            "category": category,
            "title": CATEGORY_TITLES[category],
            "status": "prepared_awaiting_external_agent",
            "ok": False,
            "project_id": pid,
            "export_found": str(export_path) if export_path else None,
            "zip_found": str(zip_path) if zip_path else None,
            "mcp_trace": trace_summary,
            "task_path": str(paths["task_path"]),
            "brief_path": str(paths["brief_path"]),
        }
        paths["output_dir"].mkdir(parents=True, exist_ok=True)
        paths["result_path"].write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        return result

    project = load_project(settings, pid)
    vcm_shas = sorted({
        clip.vcm.module_hash.split("sha256:", 1)[-1]
        for track in project.tracks
        for clip in track.clips
        if clip.enabled and clip.vcm is not None
    })
    eval_report = build_evaluation_report(
        settings,
        project_id=pid,
        export_path=export_path,
        zip_path=zip_path,
        revision=project.revision,
        expected_vcm_shas=vcm_shas or None,
        trace_path=paths["trace_path"],
        summary_path=paths["summary_path"],
        trust_store=trust,
    )
    cat_checks = _evaluate_category_requirements(
        category,
        settings,
        trust,
        project,
        export_path,
        paths["trace_path"],
        out_dir,
    )
    keyframes = _extract_keyframes(settings, export_path, paths["output_dir"] / "keyframes")
    overall_ok = bool(eval_report.technical_facts.technical_ok) and bool(cat_checks.get("ok"))
    result = {
        "category": category,
        "title": CATEGORY_TITLES[category],
        "status": "completed" if overall_ok else "failed_checks",
        "ok": overall_ok,
        "project_id": pid,
        "final_revision": project.revision,
        "export_path": str(export_path),
        "zip_path": str(zip_path),
        "keyframes": keyframes,
        "category_checks": cat_checks,
        "evaluation_report": eval_report.model_dump(mode="json"),
    }
    paths["output_dir"].mkdir(parents=True, exist_ok=True)
    paths["result_path"].write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def _run_codex_category(category: str, out_dir: Path) -> dict[str, Any]:
    codex_bin = shutil.which("codex")
    if not codex_bin:
        return {
            "category": category,
            "runner": "codex",
            "status": "codex_unavailable",
            "ok": False,
            "error": "codex binary not found on PATH",
        }
    paths = _cat_paths(out_dir, category)
    codex_home = out_dir / "_codex_home" / f"cat_{category.lower()}"
    codex_home.mkdir(parents=True, exist_ok=True)
    # Never alter ~/.codex/config.toml: write an isolated config.toml in CODEX_HOME.
    host_auth = Path.home() / ".codex" / "auth.json"
    isolated_auth = codex_home / "auth.json"
    if host_auth.is_file() and not isolated_auth.exists():
        isolated_auth.symlink_to(host_auth)

    server_cmd = f"{sys.executable} -m vidcraft.mcp.server"
    cfg_toml = (
        f"[mcp_servers.vidcraft]\n"
        f'command = "{sys.executable}"\n'
        f'args = ["{TRACE_PROXY_SCRIPT}", "--trace", "{paths["trace_path"]}", '
        f'"--summary", "{paths["summary_path"]}", "--append", '
        f'"--cwd", "{REPO_ROOT}", "--server-cmd", "{server_cmd}"]\n'
        f'[mcp_servers.vidcraft.env]\n'
        f'VIDCRAFT_WORKSPACE = "{paths["ws_dir"]}"\n'
        f'VIDCRAFT_ALLOWED_ROOTS = "{out_dir}"\n'
        f'VIDCRAFT_TRUST_FILE = "{paths["trust_file"]}"\n'
    )
    (codex_home / "config.toml").write_text(cfg_toml, encoding="utf-8")

    prompt = (
        f"Read {paths['brief_path']} and {paths['task_path']}. "
        f"Complete the video production task using the vidcraft MCP tools (or the traced mcp_call_cmd "
        f"in agent_task.json) and write the requested MP4 and ZIP outputs."
    )
    env = dict(os.environ)
    env["CODEX_HOME"] = str(codex_home)
    cmd = [
        codex_bin,
        "exec",
        "--skip-git-repo-check",
        "--ephemeral",
        "-c",
        'approval_policy="never"',
        "-s",
        "workspace-write",
        "-C",
        str(paths["cat_dir"]),
        "--add-dir",
        str(out_dir),
        prompt,
    ]
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=600, shell=False)
    eval_res = finalize_category_eval(category, out_dir)
    eval_res["codex_rc"] = proc.returncode
    if proc.returncode != 0:
        eval_res["codex_stderr_tail"] = (proc.stderr or "")[-600:]
    return eval_res


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR, help="Evidence directory outside the repo")
    parser.add_argument("--category", choices=[*CATEGORIES, "all"], default="all")
    parser.add_argument("--runner", choices=["external_trace", "codex"], default="external_trace")
    parser.add_argument("--prepare-only", action="store_true", help="Provision briefs, assets, and Cat E seed only")
    parser.add_argument("--finalize-only", action="store_true", help="Run verifier on existing outputs/traces only")
    args = parser.parse_args()

    out_dir = args.out.resolve()
    if out_dir.is_relative_to(REPO_ROOT):
        parser.error("--out must be outside the repository")

    cats = list(CATEGORIES) if args.category == "all" else [args.category]
    if not args.finalize_only:
        prepared = prepare_all(out_dir, cats)
        if args.prepare_only:
            print(json.dumps({"prepared": prepared, "out_dir": str(out_dir)}, indent=2))
            return

    results: dict[str, Any] = {}
    for cat in cats:
        if args.runner == "codex" and not args.finalize_only:
            results[cat] = _run_codex_category(cat, out_dir)
        else:
            results[cat] = finalize_category_eval(cat, out_dir)

    report = {
        "benchmark": "wave13_autonomous_eval",
        "runner": args.runner,
        "out_dir": str(out_dir),
        "categories": results,
    }
    (out_dir / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()

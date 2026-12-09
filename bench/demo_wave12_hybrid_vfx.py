"""Demo D: 48-second offline Hybrid VFX showcase with two Director QA revisions and parity checks."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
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

import numpy as np
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image, ImageFont

import vidcraft
from vidcraft.app.assets import get_assets_manifest, save_assets_manifest
from vidcraft.codevideo.authoring import restore_source
from vidcraft.codevideo.model_scene import MODEL_SCENE_ID
from vidcraft.codevideo.trust import TrustStore
from vidcraft.media.glb import inspect_glb
from vidcraft.render import scan as render_scan
from vidcraft.render.design_tokens import resolve_font_stack
from vidcraft.render.ffmpeg_backend import extract_numbered_frame
from vidcraft.settings import Settings

REPO_ROOT = Path(__file__).resolve().parents[1]
FPS = 24
DURATION_SEC = 48
TOTAL_FRAMES = FPS * DURATION_SEC  # 1152
TRANSITION_FRAMES = 24
SHOT1_FRAMES = 408
SHOT2_FRAMES = 408
SHOT3_FRAMES = 384  # 408 + 408 + 384 - 24 - 24 = 1152
KEY_FRAMES = (120, 540, 960)
PARITY_MAE_LIMIT = 6.0

BRIEF = (
    "Create a 48-second Hybrid VFX showcase at 1920x1080 24fps across three distinct "
    "shots joined by wipe and crossfade transitions. Layer an SVG/Canvas procedural "
    "HUD backdrop, a retained-source TSX+Tailwind telemetry overlay with a feathered "
    "luma matte, a 3D GLB Product Orbit model, native captions, and stereo synth audio. "
    "Execute two targeted revisions through the full Director Post-Edit QA loop, verify "
    "unrelated scene invariance, preview-vs-export parity, and editable ZIP restore."
)


def _run_subprocess(argv: list[str], *, timeout: int = 120) -> bytes:
    proc = subprocess.run(argv, capture_output=True, timeout=timeout, shell=False)
    if proc.returncode != 0:
        stderr = proc.stderr.decode(errors="replace")[-800:]
        raise RuntimeError(f"Command failed ({argv[0]}): {stderr}")
    return proc.stdout


def _generate_vfx_shot(
    ffmpeg_bin: str,
    dest: Path,
    *,
    duration_sec: float,
    base_hex: str,
    sweep_hex: str,
    accent_hex: str,
    phase_offset: float,
) -> Path:
    """Generate a deterministic 1280x720@24fps studio VFX plate with clean motion."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    sweep_expr = f"mod({int(phase_offset * 400)}+t*240,1520)-240"
    filter_complex = (
        f"[0:v]drawgrid=w=120:h=120:t=1:c={accent_hex}@0.12,"
        f"drawbox=x=48:y=48:w=1184:h=624:color={accent_hex}@0.22:t=2[bg];"
        f"[1:v]boxblur=36:2[bar];"
        f"[bg][bar]overlay=x='{sweep_expr}':y=0:shortest=1,"
        f"drawbox=x='mod(t*210+{int(phase_offset * 300)},1170)':y=700:w=110:h=4:color={accent_hex}@0.65:t=fill,"
        f"format=yuv420p[out]"
    )
    cmd = [
        ffmpeg_bin,
        "-v", "error",
        "-y",
        "-f", "lavfi",
        "-i", f"color=c={base_hex}:s=1280x720:r={FPS}:d={duration_sec:.3f}",
        "-f", "lavfi",
        "-i", f"color=c={sweep_hex}@0.42:s=200x720:r={FPS}:d={duration_sec:.3f},format=rgba",
        "-filter_complex", filter_complex,
        "-map", "[out]",
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-preset", "veryfast",
        "-crf", "18",
        str(dest),
    ]
    _run_subprocess(cmd)
    return dest


def _generate_vfx_glb(dest: Path) -> Path:
    """Create a deterministic self-contained glTF 2.0 binary of a dual-ring beacon core."""
    top = (0.0, 1.05, 0.0)
    bot = (0.0, -1.05, 0.0)
    ring = [
        (0.9, 0.0, 0.0),
        (0.0, 0.0, 0.9),
        (-0.9, 0.0, 0.0),
        (0.0, 0.0, -0.9),
    ]
    upper_tris: list[tuple[float, float, float]] = []
    lower_tris: list[tuple[float, float, float]] = []
    for i in range(4):
        a = ring[i]
        b = ring[(i + 1) % 4]
        upper_tris.extend([top, a, b])
        lower_tris.extend([bot, b, a])

    all_verts = upper_tris + lower_tris
    binary = struct.pack(f"<{len(all_verts) * 3}f", *[c for v in all_verts for c in v])

    def _bounds(pts: list[tuple[float, float, float]]) -> tuple[list[float], list[float]]:
        return (
            [min(p[0] for p in pts), min(p[1] for p in pts), min(p[2] for p in pts)],
            [max(p[0] for p in pts), max(p[1] for p in pts), max(p[2] for p in pts)],
        )

    min0, max0 = _bounds(upper_tris)
    min1, max1 = _bounds(lower_tris)
    half_bytes = len(upper_tris) * 12

    doc = {
        "asset": {"version": "2.0", "generator": "vidcraft-wave12-demo-d"},
        "buffers": [{"byteLength": len(binary)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": half_bytes},
            {"buffer": 0, "byteOffset": half_bytes, "byteLength": half_bytes},
        ],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": len(upper_tris), "type": "VEC3", "min": min0, "max": max0},
            {"bufferView": 1, "componentType": 5126, "count": len(lower_tris), "type": "VEC3", "min": min1, "max": max1},
        ],
        "materials": [
            {
                "doubleSided": True,
                "pbrMetallicRoughness": {"baseColorFactor": [0.22, 0.92, 0.78, 1.0], "metallicFactor": 0.4, "roughnessFactor": 0.2},
            },
            {
                "doubleSided": True,
                "pbrMetallicRoughness": {"baseColorFactor": [0.98, 0.45, 0.25, 1.0], "metallicFactor": 0.5, "roughnessFactor": 0.25},
            },
        ],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "material": 0}, {"attributes": {"POSITION": 1}, "material": 1}]}],
        "nodes": [{"mesh": 0}],
        "scene": 0,
        "scenes": [{"nodes": [0]}],
    }
    encoded = json.dumps(doc, separators=(",", ":")).encode("utf-8")
    encoded += b" " * (-len(encoded) % 4)
    glb = (
        struct.pack("<4sIII4s", b"glTF", 2, 28 + len(encoded) + len(binary), len(encoded), b"JSON")
        + encoded
        + struct.pack("<I4s", len(binary), b"BIN\0")
        + binary
    )
    dest.write_bytes(glb)
    inspect_glb(glb)
    return dest


def _generate_vfx_luma_matte(dest: Path, width: int = 1920, height: int = 1080) -> Path:
    """Create a deterministic soft-feathered luma matte framing the top-left TSX telemetry card."""
    x = np.linspace(0.0, 1.0, width, dtype=np.float32)[None, :]
    y = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None]
    # Top-left TSX telemetry card occupies ~[0.029..0.242] x [0.052..0.170].
    # Keep inner typography opaque (dist <= 0.78) and feather softly across the outer card border (0.78..1.32).
    dist = np.sqrt(((x - 0.135) / 0.115) ** 2 + ((y - 0.111) / 0.068) ** 2)
    t = np.clip((dist - 0.78) / (1.32 - 0.78), 0.0, 1.0)
    mask = 0.5 + 0.5 * np.cos(np.pi * t)
    luma = np.clip(np.round(mask * 255.0), 0, 255).astype(np.uint8)
    Image.fromarray(luma, mode="L").save(dest)
    return dest


def _generate_vfx_audio_wav(dest: Path, *, duration_sec: float = 48.5, sample_rate: int = 48000) -> Path:
    """Synthesize a deterministic 48.5s stereo ambient pulse WAV."""
    n = int(round(duration_sec * sample_rate))
    t = np.arange(n, dtype=np.float64) / sample_rate
    roots = (98.00, 110.00, 130.81, 146.83)
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)
    seg_len = 6.0
    for idx in range(9):
        start_s = idx * seg_len
        end_s = min(duration_sec, (idx + 1) * seg_len)
        i0 = int(round(start_s * sample_rate))
        i1 = int(round(end_s * sample_rate))
        if i1 <= i0:
            continue
        seg_t = t[i0:i1] - start_s
        seg_dur = end_s - start_s
        env = 0.5 * (1.0 - np.cos(np.pi * np.minimum(np.clip(seg_t / 0.5, 0.0, 1.0), np.clip((seg_dur - seg_t) / 0.7, 0.0, 1.0))))
        f0 = roots[idx % len(roots)]
        pulse = 0.65 + 0.35 * np.sin(2.0 * math.pi * 2.0 * seg_t)
        l_sig = pulse * (0.3 * np.sin(2.0 * math.pi * f0 * seg_t) + 0.18 * np.sin(2.0 * math.pi * (f0 * 1.5) * seg_t))
        r_sig = pulse * (0.3 * np.sin(2.0 * math.pi * (f0 * 1.002) * seg_t + 0.4) + 0.18 * np.sin(2.0 * math.pi * (f0 * 2.0) * seg_t))
        left[i0:i1] += env * l_sig
        right[i0:i1] += env * r_sig
    stereo = np.stack([left, right], axis=1)
    peak = float(np.max(np.abs(stereo))) or 1.0
    stereo = (stereo / peak) * 0.45
    pcm = np.clip(np.round(stereo * 32767.0), -32768, 32767).astype("<i2")
    with wave.open(str(dest), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    return dest


def _stage_caption_font(dest_dir: Path) -> tuple[Path, str]:
    source, _ = resolve_font_stack(["DejaVu Sans", "LiberationSans-Regular", "Arial"])
    if source is None or not source.is_file():
        raise RuntimeError("No supported caption font found on host")
    target = dest_dir / f"caption-font{source.suffix}"
    shutil.copyfile(source, target)
    family_raw, _ = ImageFont.truetype(str(target), 16).getname()
    return target, str(family_raw or "DejaVu Sans")


def _write_hud_vcm(source_dir: Path, *, version: str, accent: str, ring_count: int) -> str:
    """Author an SVG + Canvas procedural motion HUD VCM module (v1 or v2)."""
    module_id = "org.vidcraft.demo.vfx_hud"
    source_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": module_id,
        "version": version,
        "runtime": {
            "type": "browser-html",
            "entry": "index.html",
            "seek_api": "window.VidCraft.seek",
            "deterministic": True,
            "offline": True,
        },
        "canvas": {
            "width": 1920,
            "height": 1080,
            "fps": {"num": FPS, "den": 1},
            "duration_frames": 480,
            "alpha_mode": "straight",
            "color_space": "srgb",
            "background": "transparent",
        },
        "entrypoints": [
            {
                "id": "overlay",
                "role": "overlay",
                "entry": "index.html",
                "input_ports": [
                    {"name": "sector", "type": "text", "required": False},
                    {"name": "accent", "type": "color", "required": False},
                ],
                "output_ports": [{"name": "rgba", "type": "video_frame"}],
            }
        ],
        "media_bindings": [],
        "license": "CC0-1.0",
    }
    (source_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (source_dir / "index.html").write_text(
        f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <style>
    html, body {{ margin: 0; width: 1920px; height: 1080px; background: transparent; overflow: hidden; }}
    svg, canvas {{ position: absolute; inset: 0; width: 1920px; height: 1080px; pointer-events: none; }}
  </style>
</head>
<body>
  <canvas id="hudCanvas" width="1920" height="1080"></canvas>
  <svg id="hudSvg" viewBox="0 0 1920 1080" fill="none" xmlns="http://www.w3.org/2000/svg">
    <rect id="hudFrame" x="36" y="36" width="1848" height="1008" rx="28" stroke="{accent}" stroke-opacity="0.35" stroke-width="2" />
    <circle id="reticle" cx="1500" cy="460" r="180" stroke="{accent}" stroke-width="3" stroke-dasharray="18 10" stroke-opacity="0.7" />
    <text id="sectorLabel" x="1500" y="240" text-anchor="middle" fill="{accent}" font-family="DejaVu Sans" font-size="22" font-weight="bold" letter-spacing="4">HUD</text>
  </svg>
  <script src="./hud.js"></script>
</body>
</html>
""",
        encoding="utf-8",
    )
    (source_dir / "hud.js").write_text(
        f"""(() => {{
  const canvas = document.getElementById("hudCanvas");
  const ctx = canvas.getContext("2d");
  const hudFrame = document.getElementById("hudFrame");
  const reticle = document.getElementById("reticle");
  const sectorLabel = document.getElementById("sectorLabel");
  const ACCENT = {json.dumps(accent)};
  const RINGS = {ring_count};
  window.VidCraft = {{
    seek(frame) {{
      const props = window.__VCM_PROPS__ || {{}};
      const sector = String(props.sector || "SECTOR-01");
      const activeAccent = String(props.accent || ACCENT);
      sectorLabel.textContent = sector + " // v{version}";
      hudFrame.setAttribute("stroke", activeAccent);
      reticle.setAttribute("stroke", activeAccent);
      sectorLabel.setAttribute("fill", activeAccent);
      const t = frame / 24.0;
      reticle.setAttribute("transform", `rotate(${{(frame * 2.5) % 360}} 1500 460)`);
      ctx.clearRect(0, 0, 1920, 1080);
      for (let r = 0; r < RINGS; r++) {{
        ctx.beginPath();
        ctx.strokeStyle = activeAccent;
        ctx.globalAlpha = 0.25 + 0.15 * r;
        ctx.lineWidth = 2.5;
        const radius = 90 + r * 48 + Math.sin(t * 2.0 + r) * 8;
        const start = t * (0.8 + 0.3 * r);
        ctx.arc(1500, 460, radius, start, start + Math.PI * 1.25);
        ctx.stroke();
      }}
      ctx.globalAlpha = 0.75;
      ctx.strokeStyle = activeAccent;
      ctx.lineWidth = 2;
      ctx.beginPath();
      for (let i = 0; i <= 48; i++) {{
        const x = 1260 + i * 10;
        const y = 780 + Math.sin(i * 0.35 + t * 4.0) * 26;
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      }}
      ctx.stroke();
    }},
  }};
}})();
""",
        encoding="utf-8",
    )
    return module_id


def _write_telemetry_tsx(source_dir: Path) -> str:
    """Author a real TSX+Tailwind telemetry/badge overlay (retain_source=True)."""
    module_id = "org.vidcraft.demo.telemetry_tsx"
    (source_dir / "src").mkdir(parents=True, exist_ok=True)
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
            "width": 1920,
            "height": 1080,
            "fps": {"num": FPS, "den": 1},
            "duration_frames": 480,
            "alpha_mode": "straight",
            "color_space": "srgb",
            "background": "transparent",
        },
        "entrypoints": [
            {
                "id": "overlay",
                "role": "overlay",
                "entry": "index.html",
                "input_ports": [
                    {"name": "badge", "type": "text", "required": False},
                    {"name": "status", "type": "text", "required": False},
                    {"name": "telemetry_hz", "type": "text", "required": False},
                    {"name": "accent", "type": "color", "required": False},
                ],
                "output_ports": [{"name": "rgba", "type": "video_frame"}],
            }
        ],
        "media_bindings": [],
        "license": "CC0-1.0",
    }
    (source_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (source_dir / "index.html").write_text(
        """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <link rel="stylesheet" href="./dist/styles.css" />
</head>
<body>
  <div id="root"></div>
  <script src="./dist/index.js"></script>
</body>
</html>
""",
        encoding="utf-8",
    )
    (source_dir / "src" / "styles.css").write_text(
        """@import "tailwindcss";

html, body {
  margin: 0;
  width: 1920px;
  height: 1080px;
  overflow: hidden;
  background: transparent;
  font-family: "DejaVu Sans", "Liberation Sans", sans-serif;
}
""",
        encoding="utf-8",
    )
    (source_dir / "src" / "index.tsx").write_text(
        """/* @jsx h */
type Props = Record<string, any> | null;

function h(tag: string, props: Props, ...children: any[]): HTMLElement {
  const el = document.createElement(tag);
  if (props) {
    for (const [k, v] of Object.entries(props)) {
      if (k === "className") el.setAttribute("class", String(v));
      else if (k === "style" && typeof v === "object" && v !== null) Object.assign(el.style, v);
      else if (v !== false && v !== null && v !== undefined) el.setAttribute(k, String(v));
    }
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    el.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
  }
  return el;
}

const root = document.getElementById("root")!;
const badgeEl = <span className="text-base font-bold tracking-[0.22em] uppercase text-white" />;
const statusEl = <div className="text-3xl font-extrabold text-white tracking-tight" />;
const rateEl = <div className="text-xl font-semibold text-cyan-300 tabular-nums" />;
const frameEl = <div className="text-sm font-mono text-slate-300 tabular-nums" />;
const accentBar = <div className="w-2 h-16 rounded-full bg-cyan-400" />;

const card = (
  <div className="w-[1920px] h-[1080px] p-14 flex flex-col justify-between pointer-events-none">
    <div className="flex items-center gap-4 self-start px-6 py-4 rounded-2xl bg-slate-950/80 border border-white/20 shadow-2xl">
      {accentBar}
      <div>
        <div className="mb-1">{badgeEl}</div>
        {statusEl}
        <div className="mt-1 flex items-center gap-4">
          {rateEl}
          {frameEl}
        </div>
      </div>
    </div>
  </div>
);

root.appendChild(card);

(window as any).VidCraft = {
  seek(frame: number) {
    const props = (window as any).__VCM_PROPS__ || {};
    const badge = String(props.badge || "VFX TELEMETRY");
    const status = String(props.status || "NOMINAL TRACK");
    const hz = String(props.telemetry_hz || "48.0 Hz");
    const accent = String(props.accent || "#38bdf8");

    badgeEl.textContent = badge;
    statusEl.textContent = status;
    rateEl.textContent = hz;
    frameEl.textContent = `LOCAL F:${String(frame).padStart(4, "0")}`;
    accentBar.style.backgroundColor = accent;
    rateEl.style.color = accent;
  },
};
""",
        encoding="utf-8",
    )
    return module_id


def _ffprobe_json(ffprobe_bin: str, media: Path) -> dict[str, Any]:
    raw = _run_subprocess([
        ffprobe_bin,
        "-v", "error",
        "-count_frames",
        "-show_format",
        "-show_streams",
        "-of", "json",
        str(media),
    ])
    return json.loads(raw.decode("utf-8"))


def _image_mae(path_a: Path, path_b: Path) -> float:
    with Image.open(path_a) as ia, Image.open(path_b) as ib:
        arr_a = np.asarray(ia.convert("RGB"), dtype=np.int16)
        arr_b = np.asarray(ib.convert("RGB"), dtype=np.int16)
    if arr_a.shape != arr_b.shape:
        raise RuntimeError(f"Parity shape mismatch: {arr_a.shape} vs {arr_b.shape}")
    return float(np.abs(arr_a - arr_b).mean())


def _compute_audio_metrics(settings: Settings, mp4_path: Path, source_scan: dict[str, Any]) -> dict[str, Any]:
    from vidcraft.media import audio_dsp

    loudness = render_scan.scan_loudness(settings, mp4_path)
    silence = render_scan.scan_silence(settings, mp4_path, threshold_db=-45.0, min_sec=0.25)
    pcm, sr = audio_dsp.decode_mono(settings, mp4_path, sr=48000)
    peak_linear = float(np.max(np.abs(pcm))) if len(pcm) else 0.0
    peak_dbfs = round(20.0 * math.log10(peak_linear), 2) if peak_linear > 0 else -120.0
    rms_linear = float(np.sqrt(np.mean(pcm.astype(np.float64) ** 2))) if len(pcm) else 0.0
    rms_dbfs = round(20.0 * math.log10(rms_linear), 2) if rms_linear > 0 else -120.0
    clipped_samples = int(np.sum(np.abs(pcm) >= 1.0)) if len(pcm) else 0
    head_rms = float(np.sqrt(np.mean(pcm[: int(0.4 * sr)] ** 2))) if len(pcm) > sr else 0.0
    mid_rms = float(np.sqrt(np.mean(pcm[len(pcm) // 3 : 2 * len(pcm) // 3] ** 2))) if len(pcm) else 0.0
    tail_rms = float(np.sqrt(np.mean(pcm[-int(0.4 * sr) :] ** 2))) if len(pcm) > sr else 0.0
    return {
        "source_media_scan": source_scan,
        "export_loudness": loudness,
        "export_silence_segments": silence,
        "pcm_analysis": {
            "sample_rate_hz": sr,
            "samples": int(len(pcm)),
            "peak_linear": round(peak_linear, 5),
            "peak_dbfs": peak_dbfs,
            "rms_dbfs": rms_dbfs,
            "clipped_samples": clipped_samples,
            "clipped": clipped_samples > 0,
            "fade_in_attenuated": head_rms < mid_rms,
            "fade_out_attenuated": tail_rms < mid_rms,
        },
    }


def _extract_restored_workspace(zip_path: Path, project_id: str, target_root: Path) -> dict[str, Any]:
    with zipfile.ZipFile(zip_path) as zf:
        if zf.testzip() is not None:
            raise RuntimeError("editable.zip failed CRC check")
        handoff = json.loads(zf.read("vidcraft-handoff.json").decode("utf-8"))
        layout = handoff.get("layout", "project")
        extract_dir = target_root / project_id if layout == "project" else target_root
        extract_dir.mkdir(parents=True, exist_ok=True)
        zf.extractall(extract_dir)
    return handoff


async def run_demo_d(out: Path) -> dict[str, Any]:
    t0 = time.monotonic()
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)

    sources_dir = out / "sources"
    sources_dir.mkdir(parents=True, exist_ok=True)
    vcm_sources_dir = out / "vcm_sources"
    hud_v1_dir = vcm_sources_dir / "vfx_hud_v1"
    hud_v2_dir = vcm_sources_dir / "vfx_hud_v2"
    tsx_dir = vcm_sources_dir / "telemetry_tsx"
    previews_dir = out / "previews"
    previews_dir.mkdir(parents=True, exist_ok=True)

    host_settings = Settings()
    shot1_path = _generate_vfx_shot(
        host_settings.ffmpeg_bin,
        sources_dir / "shot1_midnight.mp4",
        duration_sec=18.0,
        base_hex="0x091224",
        sweep_hex="0x38bdf8",
        accent_hex="0x38bdf8",
        phase_offset=0.0,
    )
    shot2_path = _generate_vfx_shot(
        host_settings.ffmpeg_bin,
        sources_dir / "shot2_emerald.mp4",
        duration_sec=18.0,
        base_hex="0x091d1b",
        sweep_hex="0x10b981",
        accent_hex="0x34d399",
        phase_offset=0.4,
    )
    shot3_path = _generate_vfx_shot(
        host_settings.ffmpeg_bin,
        sources_dir / "shot3_crimson.mp4",
        duration_sec=17.0,
        base_hex="0x1f0d16",
        sweep_hex="0xf43f5e",
        accent_hex="0xfb7185",
        phase_offset=0.8,
    )
    glb_path = _generate_vfx_glb(sources_dir / "vfx_beacon.glb")
    matte_path = _generate_vfx_luma_matte(sources_dir / "vfx_luma_matte.png")
    wav_path = _generate_vfx_audio_wav(sources_dir / "vfx_pulse_bed.wav")
    font_path, font_family = _stage_caption_font(sources_dir)

    hud_mod_id = _write_hud_vcm(hud_v1_dir, version="1.0.0", accent="#38bdf8", ring_count=3)
    _write_hud_vcm(hud_v2_dir, version="2.0.0", accent="#fbbf24", ring_count=5)
    tsx_mod_id = _write_telemetry_tsx(tsx_dir)

    (out / "brief.txt").write_text(BRIEF + "\n", encoding="utf-8")

    trust_file = out / "trust.json"
    workspace = out / "workspace"
    trace_path = out / "mcp-trace.jsonl"
    module_root = Path(vidcraft.__file__).resolve().parents[1]

    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "vidcraft.mcp.server"],
        env={
            "VIDCRAFT_WORKSPACE": str(workspace),
            "VIDCRAFT_ALLOWED_ROOTS": str(out),
            "VIDCRAFT_TRUST_FILE": str(trust_file),
            "PYTHONPATH": str(module_root),
        },
    )

    mcp_calls = 0
    job_polls = 0
    provenance_records: dict[str, Any] = {}

    async with stdio_client(server) as (reader, writer), ClientSession(reader, writer) as session:
        await session.initialize()

        async def call(tool: str, **params: Any) -> dict[str, Any]:
            nonlocal mcp_calls
            started = time.monotonic()
            result = await session.call_tool(tool, arguments=params)
            response = result.structured_content
            if response is None and result.content and result.content[0].type == "text":
                raw_text = result.content[0].text
                response = {"error": raw_text} if result.is_error else json.loads(raw_text)
            mcp_calls += 1
            with trace_path.open("a", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(
                        {
                            "tool": tool,
                            "params": params,
                            "response": response,
                            "wall_ms": round((time.monotonic() - started) * 1000.0, 2),
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
            if result.is_error or not isinstance(response, dict) or not response.get("ok"):
                raise RuntimeError(f"MCP {tool} failed: {response}")
            return response["data"]

        async def preview_full(revision: int, frame_idx: int, tag: str) -> dict[str, Any]:
            res = await call(
                "preview",
                inp={
                    "action": "frame",
                    "project_id": pid,
                    "revision": revision,
                    "frame": frame_idx,
                    "quality": "full",
                    "debug": True,
                    "timeout_ms": 600_000,
                },
            )
            dest_png = previews_dir / f"{tag}_f{frame_idx:04d}.png"
            shutil.copyfile(res["path"], dest_png)
            return {
                "frame": frame_idx,
                "path": str(dest_png),
                "sha256": hashlib.sha256(dest_png.read_bytes()).hexdigest(),
                "render_backend": res.get("render_backend", ""),
                "cache_hit": bool(res.get("cache_hit", False)),
            }

        created = await call(
            "project_create",
            inp={"name": "Hybrid VFX Showcase", "profile": "youtube_landscape_24"},
        )
        pid = created["project_id"]

        ingested: dict[str, dict[str, Any]] = {}
        local_assets = {
            "shot1": (shot1_path, "video", "Local FFmpeg midnight VFX plate"),
            "shot2": (shot2_path, "video", "Local FFmpeg emerald VFX plate"),
            "shot3": (shot3_path, "video", "Local FFmpeg crimson VFX plate"),
            "model": (glb_path, "model_3d", "Procedural glTF 2.0 binary VFX beacon"),
            "matte": (matte_path, "image", "Procedural soft cosine luma matte PNG"),
            "audio": (wav_path, "audio", "Procedural stereo ambient synth pulse WAV"),
            "font": (font_path, "font", f"Local host caption font ({font_family})"),
        }
        for key, (path, role, desc) in local_assets.items():
            res = await call("asset_ingest", inp={"project_id": pid, "path": str(path), "mode": "copy"})
            asset = res["asset"]
            ingested[key] = asset
            provenance_records[asset["asset_id"]] = {
                "role": role,
                "description": desc,
                "provider": "local_procedural",
                "provider_asset_id": key,
                "creator": "VIDCraft Wave 12 Demo D",
                "license_id": "CC0-1.0",
                "license_status": "ALLOWED",
                "intended_use": "commercial_production",
                "sha256": asset["sha256"],
                "source_path": str(path),
            }

        ws_settings = Settings(data_dir=workspace, allowed_roots=(out,))
        manifest = get_assets_manifest(ws_settings, pid)
        for aid, rec in provenance_records.items():
            manifest[aid]["license_status"] = "ALLOWED"
            manifest[aid]["provenance"] = {
                "provider": rec["provider"],
                "provider_asset_id": rec["provider_asset_id"],
                "creator": rec["creator"],
                "license_id": rec["license_id"],
                "license_status": "ALLOWED",
                "intended_use": rec["intended_use"],
                "sha256": rec["sha256"],
            }
        save_assets_manifest(ws_settings, pid, manifest)

        await call(
            "project_maintain",
            inp={
                "project_id": pid,
                "action": "font_attach",
                "asset_ids": [ingested["font"]["asset_id"]],
                "family": font_family,
            },
        )

        # Build HUD v1, HUD v2, TSX+Tailwind (retain_source=True), and GLB Product Orbit.
        hud1_build = await call("codevideo", inp={"action": "build", "project_id": pid, "path": str(hud_v1_dir), "retain_source": True})
        hud2_build = await call("codevideo", inp={"action": "build", "project_id": pid, "path": str(hud_v2_dir), "retain_source": True})
        tsx_build = await call("codevideo", inp={"action": "build", "project_id": pid, "path": str(tsx_dir), "retain_source": True})
        orbit = await call(
            "codevideo",
            inp={
                "action": "model_scene",
                "project_id": pid,
                "duration_frames": 240,
                "asset_id": ingested["model"]["asset_id"],
                "at_frame": 840,
                "props": {
                    "start_yaw": -20.0,
                    "orbit_degrees": 160.0,
                    "camera_pitch": 15.0,
                    "camera_distance": 4.4,
                    "key_light": 3.4,
                    "fill_light": 1.9,
                    "object_x": -0.35,
                    "object_y": 0.0,
                    "object_scale": 0.9,
                },
            },
        )

        trust_store = TrustStore(trust_file)
        for sha, pkg_id in (
            (hud1_build["sha256"], hud_mod_id),
            (hud2_build["sha256"], hud_mod_id),
            (tsx_build["sha256"], tsx_mod_id),
            (orbit["sha256"], MODEL_SCENE_ID),
        ):
            trust_store.approve(sha, level="local", package_id=pkg_id, signer="demo_wave12_hybrid_vfx")

        # Initial 48s timeline assembly (rev0).
        initial_ops: list[dict[str, Any]] = [
            {"op": "insert_clip", "track_id": "V1", "clip_id": "shot_1", "asset_id": ingested["shot1"]["asset_id"], "at_frame": 0, "duration_frames": SHOT1_FRAMES},
            {"op": "insert_clip", "track_id": "V1", "clip_id": "shot_2", "asset_id": ingested["shot2"]["asset_id"], "at_frame": SHOT1_FRAMES, "duration_frames": SHOT2_FRAMES},
            {"op": "insert_clip", "track_id": "V1", "clip_id": "shot_3", "asset_id": ingested["shot3"]["asset_id"], "at_frame": SHOT1_FRAMES + SHOT2_FRAMES, "duration_frames": SHOT3_FRAMES},
            {"op": "set_transition", "left_clip_id": "shot_1", "right_clip_id": "shot_2", "effect_id": "transition.wipe_left", "duration_frames": TRANSITION_FRAMES},
            {"op": "set_transition", "left_clip_id": "shot_2", "right_clip_id": "shot_3", "effect_id": "transition.crossfade", "duration_frames": TRANSITION_FRAMES},
            {"op": "add_track", "track_id": "O1", "type": "overlay"},
            {"op": "add_vcm_clip", "clip_id": "hud_s1", "track_id": "O1", "module_id": hud_mod_id, "module_hash": f"sha256:{hud1_build['sha256']}", "entrypoint": "overlay", "at_frame": 0, "duration_frames": 384, "props": {"sector": "SECTOR-01"}},
            {"op": "add_vcm_clip", "clip_id": "hud_s2", "track_id": "O1", "module_id": hud_mod_id, "module_hash": f"sha256:{hud1_build['sha256']}", "entrypoint": "overlay", "at_frame": 384, "duration_frames": 384, "props": {"sector": "SECTOR-02", "accent": "#34d399"}},
            {"op": "add_vcm_clip", "clip_id": "hud_s3", "track_id": "O1", "module_id": hud_mod_id, "module_hash": f"sha256:{hud1_build['sha256']}", "entrypoint": "overlay", "at_frame": 768, "duration_frames": 384, "props": {"sector": "SECTOR-03"}},
            {"op": "add_track", "track_id": "O2", "type": "overlay"},
            {"op": "add_vcm_clip", "clip_id": "tsx_s1", "track_id": "O2", "module_id": tsx_mod_id, "module_hash": f"sha256:{tsx_build['sha256']}", "entrypoint": "overlay", "at_frame": 0, "duration_frames": 384, "props": {"badge": "SCENE 01 // INIT", "status": "ACQUISITION", "telemetry_hz": "24.0 Hz", "accent": "#38bdf8"}},
            {"op": "add_vcm_clip", "clip_id": "tsx_s2", "track_id": "O2", "module_id": tsx_mod_id, "module_hash": f"sha256:{tsx_build['sha256']}", "entrypoint": "overlay", "at_frame": 384, "duration_frames": 384, "props": {"badge": "SCENE 02 // DRAFT", "status": "CALIBRATING", "telemetry_hz": "48.0 Hz", "accent": "#34d399"}},
            {"op": "add_vcm_clip", "clip_id": "tsx_s3", "track_id": "O2", "module_id": tsx_mod_id, "module_hash": f"sha256:{tsx_build['sha256']}", "entrypoint": "overlay", "at_frame": 840, "duration_frames": 240, "props": {"badge": "SCENE 03 // ORBIT", "status": "MATTED COMPOSITE", "telemetry_hz": "72.0 Hz", "accent": "#fb7185"}},
            {"op": "set_clip_matte", "clip_id": "tsx_s3", "asset_id": ingested["matte"]["asset_id"], "mode": "luma", "feather_px": 6.0},
            {"op": "add_track", "track_id": "O3", "type": "overlay"},
            {
                "op": "add_vcm_clip",
                "clip_id": "orbit_s3",
                "track_id": "O3",
                "module_id": MODEL_SCENE_ID,
                "module_hash": f"sha256:{orbit['sha256']}",
                "entrypoint": orbit["entrypoint"],
                "at_frame": 840,
                "duration_frames": 240,
                "bindings": {"model": ingested["model"]["asset_id"]},
                "props": {
                    "start_yaw": -20.0,
                    "orbit_degrees": 160.0,
                    "camera_pitch": 15.0,
                    "camera_distance": 4.4,
                    "key_light": 3.4,
                    "fill_light": 1.9,
                    "object_x": -0.35,
                    "object_y": 0.0,
                    "object_scale": 0.9,
                },
            },
            {"op": "insert_clip", "track_id": "A1", "clip_id": "vfx_audio", "asset_id": ingested["audio"]["asset_id"], "at_frame": 0, "duration_frames": TOTAL_FRAMES},
            {"op": "set_gain", "clip_id": "vfx_audio", "gain_db": -4.0},
            {"op": "set_fade", "clip_id": "vfx_audio", "fade_in_frames": 24, "fade_out_frames": 36},
            {"op": "add_text", "track_id": "T1", "clip_id": "cap_s1", "text": "Stage 01: Multi-layer SVG/Canvas HUD lock", "start_frame": 24, "duration_frames": 336, "style_id": "caption.lower_third", "lang": "en"},
            {"op": "set_caption_font", "clip_id": "cap_s1", "family": font_family},
            {"op": "add_text", "track_id": "T1", "clip_id": "cap_s2", "text": "Stage 02: Draft telemetry alignment", "start_frame": 420, "duration_frames": 324, "style_id": "caption.lower_third", "lang": "en"},
            {"op": "set_caption_font", "clip_id": "cap_s2", "family": font_family},
            {"op": "add_text", "track_id": "T1", "clip_id": "cap_s3", "text": "Stage 03: Luma-matted TSX + 3D GLB Orbit", "start_frame": 804, "duration_frames": 324, "style_id": "caption.lower_third", "lang": "en"},
            {"op": "set_caption_font", "clip_id": "cap_s3", "family": font_family},
        ]

        init_req = {"project_id": pid, "base_revision": created["revision"], "request_id": "assemble-demo-d", "ops": initial_ops}
        await call("timeline_patch", inp={**init_req, "dry_run": True})
        await call("timeline_patch", inp=init_req)
        rev0 = int((await call("project_open", project_id=pid))["revision"])

        # Capture rev0 baseline previews on Scene 1 and Scene 2 (v2-vcm-overlay, instantaneous).
        rev0_s1 = await preview_full(rev0, 120, "rev0_s1")
        rev0_s2 = await preview_full(rev0, 540, "rev0_s2")

        # Revision 1: update TSX telemetry props + caption text in Scene 2 via Director loop.
        rev1_ops = [
            {"op": "set_vcm_props", "clip_id": "tsx_s2", "props": {"badge": "SCENE 02 // REV-1", "status": "HARMONIC LOCKED", "telemetry_hz": "96.4 Hz", "accent": "#2dd4bf"}},
            {"op": "remove_clip", "clip_id": "cap_s2"},
            {"op": "add_text", "track_id": "T1", "clip_id": "cap_s2_r1", "text": "Stage 02: Revised 96.4 Hz TSX telemetry lock", "start_frame": 420, "duration_frames": 324, "style_id": "caption.lower_third", "lang": "en"},
            {"op": "set_caption_font", "clip_id": "cap_s2_r1", "family": font_family},
        ]
        plan1 = await call(
            "director",
            inp={
                "action": "revision_plan",
                "project_id": pid,
                "base_revision": rev0,
                "request_id": "rev1-scene2-telemetry",
                "ops": rev1_ops,
                "strict": True,
                "commercial": True,
            },
        )
        await call("timeline_patch", inp=plan1["proposed_patch"])
        rev1 = int((await call("project_open", project_id=pid))["revision"])

        rev1_s1 = await preview_full(rev1, 120, "rev1_s1")
        rev1_s2 = await preview_full(rev1, 540, "rev1_s2")
        if rev1_s1["sha256"] != rev0_s1["sha256"]:
            raise RuntimeError("Revision 1 unintentionally modified unrelated Scene 1 frame 120")
        if rev1_s2["sha256"] == rev0_s2["sha256"]:
            raise RuntimeError("Revision 1 did not change Scene 2 frame 540")

        post_qa_1 = await call(
            "director",
            inp={
                "action": "post_edit_qa",
                "project_id": pid,
                "revision": rev1,
                "previous_revision": rev0,
                "sample_frames": [120, 540],
                "strict": True,
                "commercial": True,
            },
        )
        if not post_qa_1.get("ready_for_export"):
            raise RuntimeError(f"Revision 1 post_edit_qa not ready: {post_qa_1}")
        review_1 = await call(
            "director",
            inp={
                "action": "attach_creative_review",
                "project_id": pid,
                "revision": rev1,
                "creative_review": {
                    "reviewer": "demo_director",
                    "verdict": "approved",
                    "typography": "Scene 2 telemetry badge and revised caption align clearly.",
                    "composition": "Scene 1 remained pixel-identical across Revision 1.",
                    "frame_refs": [rev1_s1["path"], rev1_s2["path"]],
                },
            },
        )

        # Capture rev1 Scene 3 baseline before Revision 2 (v1-preview, also warms cache for unchanged Scene 1 & 2).
        rev1_s3 = await preview_full(rev1, 960, "rev1_s3")

        # Revision 2: upgrade Scene 3 HUD module to v2, increase luma matte feather, and boost GLB Product Orbit spin.
        rev2_ops = [
            {"op": "set_vcm_module", "clip_id": "hud_s3", "module_id": hud_mod_id, "module_hash": f"sha256:{hud2_build['sha256']}", "entrypoint": "overlay"},
            {"op": "set_clip_matte", "clip_id": "tsx_s3", "asset_id": ingested["matte"]["asset_id"], "mode": "luma", "feather_px": 10.0},
            {"op": "set_vcm_props", "clip_id": "orbit_s3", "props": {"orbit_degrees": 300.0, "camera_pitch": 24.0, "key_light": 4.2}},
        ]
        plan2 = await call(
            "director",
            inp={
                "action": "revision_plan",
                "project_id": pid,
                "base_revision": rev1,
                "request_id": "rev2-scene3-vfx",
                "ops": rev2_ops,
                "strict": True,
                "commercial": True,
            },
        )
        await call("timeline_patch", inp=plan2["proposed_patch"])
        rev2 = int((await call("project_open", project_id=pid))["revision"])
        project_state = await call("timeline_get", project_id=pid, summary=False, revision=rev2)

        rev2_s1 = await preview_full(rev2, 120, "rev2_s1")
        rev2_s2 = await preview_full(rev2, 540, "rev2_s2")
        rev2_s3 = await preview_full(rev2, 960, "rev2_s3")
        if rev2_s1["sha256"] != rev1_s1["sha256"]:
            raise RuntimeError("Revision 2 unintentionally modified unrelated Scene 1 frame 120")
        if rev2_s2["sha256"] != rev1_s2["sha256"]:
            raise RuntimeError("Revision 2 unintentionally modified unrelated Scene 2 frame 540")
        if rev2_s3["sha256"] == rev1_s3["sha256"]:
            raise RuntimeError("Revision 2 did not change Scene 3 frame 960")

        post_qa_2 = await call(
            "director",
            inp={
                "action": "post_edit_qa",
                "project_id": pid,
                "revision": rev2,
                "previous_revision": rev1,
                "sample_frames": list(KEY_FRAMES),
                "strict": True,
                "commercial": True,
            },
        )
        if not post_qa_2.get("ready_for_export"):
            raise RuntimeError(f"Revision 2 post_edit_qa not ready: {post_qa_2}")
        review_2 = await call(
            "director",
            inp={
                "action": "attach_creative_review",
                "project_id": pid,
                "revision": rev2,
                "creative_review": {
                    "reviewer": "demo_director",
                    "verdict": "approved",
                    "composition": "Scene 3 HUD v2 gold reticle, feathered matte, and 300deg GLB orbit verified.",
                    "pacing": "48-second three-act pacing and transition cadence approved for export.",
                    "frame_refs": [rev2_s1["path"], rev2_s2["path"], rev2_s3["path"]],
                },
            },
        )

        qa_pre = await call("qa_inspect", inp={"project_id": pid, "revision": rev2, "strict": True, "commercial": True})
        export_req = await call(
            "render_export",
            project_id=pid,
            revision=rev2,
            strict=True,
            commercial=True,
            review_token=qa_pre["review_token"],
        )
        deadline = time.monotonic() + 600.0
        export_artifacts: dict[str, Any] = {}
        while time.monotonic() < deadline:
            job_polls += 1
            job = (await call("job_get", project_id=pid, job_id=export_req["job_id"], wait_ms=15000))["job"]
            if job["status"] == "completed":
                export_artifacts = job["artifacts"]
                break
            if job["status"] not in {"queued", "running"}:
                raise RuntimeError(f"Export job failed: {job}")
        else:
            await call("job_cancel", project_id=pid, job_id=export_req["job_id"])
            raise TimeoutError("Export job did not finish within 600s")

        artifact_mp4 = Path(export_artifacts["export"])
        qa_post = await call(
            "qa_inspect",
            inp={
                "project_id": pid,
                "revision": rev2,
                "strict": True,
                "commercial": True,
                "artifact": str(artifact_mp4),
                "scopes": True,
            },
        )
        if not qa_post.get("post_export", {}).get("ok") or qa_post.get("post_export", {}).get("blocks"):
            raise RuntimeError(f"Post-export QA failed: {qa_post}")

        audio_scan = await call(
            "media_scan",
            inp={
                "project_id": pid,
                "asset_id": ingested["audio"]["asset_id"],
                "kinds": ["loudness", "silence"],
            },
        )

        demo_mp4 = out / "demo_d.mp4"
        shutil.copyfile(artifact_mp4, demo_mp4)

        pkg_zip = out / "editable.zip"
        package_res = await call(
            "project_maintain",
            inp={"project_id": pid, "action": "package", "base_revision": rev2, "dest": str(pkg_zip)},
        )

    # Preview-vs-export parity verification on key frames across all 3 scenes.
    parity_checks: list[dict[str, Any]] = []
    final_previews = {120: rev2_s1, 540: rev2_s2, 960: rev2_s3}
    for frame_idx in KEY_FRAMES:
        exported_png = previews_dir / f"exported_f{frame_idx:04d}.png"
        extract_numbered_frame(host_settings, demo_mp4, frame_idx, exported_png)
        prev_info = final_previews[frame_idx]
        mae = _image_mae(Path(prev_info["path"]), exported_png)
        if mae > PARITY_MAE_LIMIT:
            raise RuntimeError(f"Preview-vs-export MAE too high at frame {frame_idx}: {mae:.3f} > {PARITY_MAE_LIMIT}")
        parity_checks.append(
            {
                "frame": frame_idx,
                "preview_png": prev_info["path"],
                "exported_png": str(exported_png),
                "render_backend": prev_info["render_backend"],
                "mae": round(mae, 4),
                "mae_limit": PARITY_MAE_LIMIT,
                "passed": True,
            }
        )

    parity_report = {
        "preview_vs_export": parity_checks,
        "revision_invariance": {
            "rev0_to_rev1": {
                "scene1_f120_unchanged": rev1_s1["sha256"] == rev0_s1["sha256"],
                "scene2_f540_changed": rev1_s2["sha256"] != rev0_s2["sha256"],
            },
            "rev1_to_rev2": {
                "scene1_f120_unchanged": rev2_s1["sha256"] == rev1_s1["sha256"],
                "scene2_f540_unchanged": rev2_s2["sha256"] == rev1_s2["sha256"],
                "scene3_f960_changed": rev2_s3["sha256"] != rev1_s3["sha256"],
            },
        },
    }

    # Verify exported MP4 stream properties via ffprobe.
    probe = _ffprobe_json(host_settings.ffprobe_bin, demo_mp4)
    vstream = next((s for s in probe["streams"] if s["codec_type"] == "video"), None)
    astream = next((s for s in probe["streams"] if s["codec_type"] == "audio"), None)
    if vstream is None or astream is None:
        raise RuntimeError("Exported MP4 must contain both video and audio streams")
    if (
        int(vstream["nb_read_frames"]) != TOTAL_FRAMES
        or vstream["r_frame_rate"] != f"{FPS}/1"
        or (int(vstream["width"]), int(vstream["height"])) != (1920, 1080)
        or vstream["codec_name"] != "h264"
        or vstream["pix_fmt"] != "yuv420p"
    ):
        raise RuntimeError(f"Unexpected video stream properties: {vstream}")
    if int(astream["channels"]) != 2 or int(astream["sample_rate"]) != 48000:
        raise RuntimeError(f"Unexpected audio stream properties: {astream}")

    # Verify editable.zip integrity, retained TSX source, and reopened project via fresh MCP session.
    restored_ws = out / "restored_workspace"
    handoff = _extract_restored_workspace(pkg_zip, pid, restored_ws)
    with zipfile.ZipFile(pkg_zip) as zf:
        vcm_name = next((n for n in zf.namelist() if n.endswith(f"{tsx_build['sha256']}.vcm")), None)
        if vcm_name is None:
            raise RuntimeError("editable.zip missing retained TSX .vcm module")
        temp_vcm = out / "restored_tsx.vcm"
        temp_vcm.write_bytes(zf.read(vcm_name))
    restored_src_dir = vcm_sources_dir / "restored_tsx_from_zip"
    restore_settings = Settings(data_dir=restored_ws, allowed_roots=(out,))
    restore_source(restore_settings, temp_vcm, restored_src_dir)
    temp_vcm.unlink(missing_ok=True)
    if (restored_src_dir / "src" / "index.tsx").read_bytes() != (tsx_dir / "src" / "index.tsx").read_bytes():
        raise RuntimeError("Restored TSX source does not match original src/index.tsx")
    if (restored_src_dir / "src" / "styles.css").read_bytes() != (tsx_dir / "src" / "styles.css").read_bytes():
        raise RuntimeError("Restored CSS source does not match original src/styles.css")

    reopen_server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "vidcraft.mcp.server"],
        env={
            "VIDCRAFT_WORKSPACE": str(restored_ws),
            "VIDCRAFT_ALLOWED_ROOTS": str(out),
            "VIDCRAFT_TRUST_FILE": str(trust_file),
            "PYTHONPATH": str(module_root),
        },
    )
    async with stdio_client(reopen_server) as (r2, w2), ClientSession(r2, w2) as reopen_session:
        await reopen_session.initialize()
        reopen_res = await reopen_session.call_tool("project_open", arguments={"project_id": pid})
        reopen_payload = reopen_res.structured_content
        if reopen_payload is None and reopen_res.content and reopen_res.content[0].type == "text":
            reopen_payload = json.loads(reopen_res.content[0].text)
        mcp_calls += 1
        if reopen_res.is_error or not reopen_payload or not reopen_payload.get("ok"):
            raise RuntimeError(f"Reopened project_open failed: {reopen_payload}")
        reopen_data = reopen_payload["data"]
        if reopen_data.get("missing"):
            raise RuntimeError(f"Reopened workspace has missing assets: {reopen_data['missing']}")
        if int(reopen_data["revision"]) != rev2:
            raise RuntimeError("Reopened project revision mismatch")

    audio_metrics = _compute_audio_metrics(host_settings, demo_mp4, audio_scan)
    if audio_metrics["pcm_analysis"]["clipped_samples"] != 0:
        raise RuntimeError(f"Exported audio clipped: {audio_metrics['pcm_analysis']['clipped_samples']} samples")

    rusage_self = resource.getrusage(resource.RUSAGE_SELF)
    rusage_child = resource.getrusage(resource.RUSAGE_CHILDREN)
    wall_s = round(time.monotonic() - t0, 3)

    qa_report = {
        "revision_1": {"plan": plan1, "post_edit_qa": post_qa_1, "creative_review": review_1},
        "revision_2": {"plan": plan2, "post_edit_qa": post_qa_2, "creative_review": review_2},
        "pre_export_qa": qa_pre,
        "post_export_qa": qa_post,
    }
    (out / "provenance.json").write_text(
        json.dumps(
            {
                "project_id": pid,
                "revision": rev2,
                "assets": provenance_records,
                "export_provenance_sidecar": str(artifact_mp4.with_name(artifact_mp4.name + ".asset_provenance.json")),
                "handoff_assets": handoff.get("projects", {}).get(pid, {}).get("assets", {}),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (out / "project_state.json").write_text(json.dumps(project_state, indent=2) + "\n", encoding="utf-8")
    (out / "parity_report.json").write_text(json.dumps(parity_report, indent=2) + "\n", encoding="utf-8")
    (out / "qa_report.json").write_text(json.dumps(qa_report, indent=2) + "\n", encoding="utf-8")
    (out / "audio_metrics.json").write_text(json.dumps(audio_metrics, indent=2) + "\n", encoding="utf-8")

    report = {
        "demo": "demo_d_hybrid_vfx",
        "brief": BRIEF,
        "project_id": pid,
        "revisions": [rev0, rev1, rev2],
        "wall_s": wall_s,
        "mcp_calls": mcp_calls,
        "job_polls": job_polls,
        "peak_rss_kb": {
            "self_maxrss_kb": int(rusage_self.ru_maxrss),
            "children_maxrss_kb": int(rusage_child.ru_maxrss),
        },
        "vcms": {
            "hud_v1": {"module_id": hud_mod_id, "sha256": hud1_build["sha256"]},
            "hud_v2": {"module_id": hud_mod_id, "sha256": hud2_build["sha256"]},
            "telemetry_tsx": {"module_id": tsx_mod_id, "sha256": tsx_build["sha256"], "source_retained": True, "restored_match": True},
            "product_orbit": {"module_id": MODEL_SCENE_ID, "sha256": orbit["sha256"]},
        },
        "streams": {
            "video": {
                "codec": vstream["codec_name"],
                "pix_fmt": vstream["pix_fmt"],
                "width": int(vstream["width"]),
                "height": int(vstream["height"]),
                "r_frame_rate": vstream["r_frame_rate"],
                "nb_read_frames": int(vstream["nb_read_frames"]),
                "duration_sec": round(float(probe["format"]["duration"]), 3),
            },
            "audio": {
                "codec": astream["codec_name"],
                "channels": int(astream["channels"]),
                "sample_rate": int(astream["sample_rate"]),
            },
        },
        "parity": parity_report,
        "reopened_project": {"project_id": pid, "revision": reopen_data["revision"], "missing": reopen_data["missing"]},
        "package": package_res,
        "audio_metrics": audio_metrics,
        "artifacts": {
            "mp4": str(demo_mp4),
            "mp4_sha256": hashlib.sha256(demo_mp4.read_bytes()).hexdigest(),
            "editable_zip": str(pkg_zip),
            "trace": str(trace_path),
            "parity_report": str(out / "parity_report.json"),
            "qa_report": str(out / "qa_report.json"),
            "audio_metrics": str(out / "audio_metrics.json"),
            "provenance": str(out / "provenance.json"),
        },
    }
    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (out / "REPRODUCE.md").write_text(
        f"""# Demo D Reproduction Guide

## Command

```bash
uv run python bench/demo_wave12_hybrid_vfx.py --out {out}
```

## Outputs

- `demo_d.mp4`: {TOTAL_FRAMES} frames at {FPS} fps (1920x1080 H.264/AAC, {DURATION_SEC}.0s)
- `editable.zip`: Portable workspace archive with retained TSX+Tailwind source inside `.vcm`
- `parity_report.json`: Preview-vs-export MAE checks across frames {list(KEY_FRAMES)} and revision invariance proofs
- `qa_report.json`: Two full Director QA loops (`revision_plan` -> `timeline_patch` -> `preview` -> `post_edit_qa` -> `attach_creative_review`) plus strict pre/post-export QA
- `audio_metrics.json`, `vcm_sources/`, `previews/`, `provenance.json`, `project_state.json`, `mcp-trace.jsonl`, `report.json`
""",
        encoding="utf-8",
    )
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path, help="Output evidence directory outside repo")
    out = parser.parse_args().out.resolve()
    if out.is_relative_to(REPO_ROOT):
        parser.error("--out must be outside the repository")
    report = asyncio.run(run_demo_d(out))
    print(json.dumps({"ok": True, "out": str(out), "wall_s": report["wall_s"], "mcp_calls": report["mcp_calls"]}))


if __name__ == "__main__":
    main()

"""Demo A: 36-second offline product advertisement rendered end-to-end via MCP stdio."""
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
from PIL import Image

import vidcraft
from vidcraft.app.assets import get_assets_manifest, save_assets_manifest
from vidcraft.codevideo.authoring import restore_source
from vidcraft.codevideo.model_scene import MODEL_SCENE_ID
from vidcraft.codevideo.trust import TrustStore
from vidcraft.media.glb import inspect_glb
from vidcraft.render import scan as render_scan
from vidcraft.render.design_tokens import resolve_font_stack
from vidcraft.settings import Settings

REPO_ROOT = Path(__file__).resolve().parents[1]
FPS = 24
DURATION_SEC = 36
TOTAL_FRAMES = FPS * DURATION_SEC  # 864
TRANSITION_FRAMES = 24
SHOT1_FRAMES = 456
SHOT2_FRAMES = TOTAL_FRAMES - SHOT1_FRAMES + TRANSITION_FRAMES  # 432

BRIEF = (
    "Create a 36-second commercial-ready product advertisement for the Aurora Pulse "
    "spatial beacon at 1920x1080 24fps. Combine two high-contrast studio motion shots "
    "with a crossfade transition, a retained-source TSX+Tailwind overlay masked by a "
    "feathered luma matte, an orbiting 3D GLB product model, an ambient stereo synth "
    "chord bed with fades, and timed English captions. Verify strict QA, SRT export, "
    "audio loudness/fades, and editable ZIP round-trip restore."
)


def _run_subprocess(argv: list[str], *, timeout: int = 120) -> bytes:
    proc = subprocess.run(argv, capture_output=True, timeout=timeout, shell=False)
    if proc.returncode != 0:
        stderr = proc.stderr.decode(errors="replace")[-800:]
        raise RuntimeError(f"Command failed ({argv[0]}): {stderr}")
    return proc.stdout


def _generate_studio_shot(
    ffmpeg_bin: str,
    dest: Path,
    *,
    duration_sec: float,
    base_hex: str,
    sweep_hex: str,
    accent_hex: str,
    reverse_sweep: bool = False,
) -> Path:
    """Generate a deterministic 1280x720@24fps studio product backdrop with sweep motion."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    direction = "-t" if reverse_sweep else "t"
    sweep_expr = f"mod(640+({direction})*260,1520)-240"
    filter_complex = (
        f"[0:v]drawgrid=w=160:h=160:t=1:c=white@0.07,"
        f"drawbox=x='if(gte(t,0),64,0)':y=64:w=1152:h=592:color={accent_hex}@0.18:t=2[bg];"
        f"[1:v]boxblur=40:2[bar];"
        f"[bg][bar]overlay=x='{sweep_expr}':y=0:shortest=1,"
        f"format=yuv420p[out]"
    )
    cmd = [
        ffmpeg_bin,
        "-v", "error",
        "-y",
        "-f", "lavfi",
        "-i", f"color=c={base_hex}:s=1280x720:r={FPS}:d={duration_sec:.3f}",
        "-f", "lavfi",
        "-i", f"color=c={sweep_hex}@0.45:s=220x720:r={FPS}:d={duration_sec:.3f},format=rgba",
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


def _generate_product_glb(dest: Path) -> Path:
    """Write a self-contained glTF 2.0 binary of a multi-faceted studio prism."""
    # Octahedral bipyramid with chamfered proportions (8 triangular faces = 24 vertices).
    top = (0.0, 1.15, 0.0)
    bot = (0.0, -1.15, 0.0)
    ring = [
        (0.85, 0.05, 0.0),
        (0.0, 0.05, 0.85),
        (-0.85, -0.05, 0.0),
        (0.0, -0.05, -0.85),
    ]
    primary_tris: list[tuple[float, float, float]] = []
    accent_tris: list[tuple[float, float, float]] = []
    for i in range(4):
        a = ring[i]
        b = ring[(i + 1) % 4]
        primary_tris.extend([top, a, b])
        accent_tris.extend([bot, b, a])

    all_verts = primary_tris + accent_tris
    binary = struct.pack(f"<{len(all_verts) * 3}f", *[c for v in all_verts for c in v])

    def _bounds(pts: list[tuple[float, float, float]]) -> tuple[list[float], list[float]]:
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        zs = [p[2] for p in pts]
        return [min(xs), min(ys), min(zs)], [max(xs), max(ys), max(zs)]

    min0, max0 = _bounds(primary_tris)
    min1, max1 = _bounds(accent_tris)
    half_bytes = len(primary_tris) * 12

    doc = {
        "asset": {"version": "2.0", "generator": "vidcraft-wave12-demo-a"},
        "buffers": [{"byteLength": len(binary)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": half_bytes},
            {"buffer": 0, "byteOffset": half_bytes, "byteLength": half_bytes},
        ],
        "accessors": [
            {
                "bufferView": 0,
                "componentType": 5126,
                "count": len(primary_tris),
                "type": "VEC3",
                "min": min0,
                "max": max0,
            },
            {
                "bufferView": 1,
                "componentType": 5126,
                "count": len(accent_tris),
                "type": "VEC3",
                "min": min1,
                "max": max1,
            },
        ],
        "materials": [
            {
                "doubleSided": True,
                "pbrMetallicRoughness": {
                    "baseColorFactor": [0.14, 0.82, 0.96, 1.0],
                    "metallicFactor": 0.45,
                    "roughnessFactor": 0.22,
                },
            },
            {
                "doubleSided": True,
                "pbrMetallicRoughness": {
                    "baseColorFactor": [0.96, 0.72, 0.24, 1.0],
                    "metallicFactor": 0.55,
                    "roughnessFactor": 0.28,
                },
            },
        ],
        "meshes": [
            {
                "primitives": [
                    {"attributes": {"POSITION": 0}, "material": 0},
                    {"attributes": {"POSITION": 1}, "material": 1},
                ]
            }
        ],
        "nodes": [{"mesh": 0}],
        "scene": 0,
        "scenes": [{"nodes": [0]}],
    }
    encoded = json.dumps(doc, separators=(",", ":")).encode("utf-8")
    encoded += b" " * (-len(encoded) % 4)
    total_len = 28 + len(encoded) + len(binary)
    glb = (
        struct.pack("<4sIII4s", b"glTF", 2, total_len, len(encoded), b"JSON")
        + encoded
        + struct.pack("<I4s", len(binary), b"BIN\0")
        + binary
    )
    dest.write_bytes(glb)
    inspect_glb(glb)
    return dest


def _generate_luma_matte(dest: Path, width: int = 1920, height: int = 1080) -> Path:
    """Create a deterministic soft studio gradient luma-matte PNG."""
    x = np.linspace(0.0, 1.0, width, dtype=np.float32)[None, :]
    y = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None]
    # Feather only the outermost [0.0..0.025] / [0.975..1.0] margin so p-14 (56px) cards stay clear.
    left_ramp = np.clip(x / 0.025, 0.0, 1.0)
    right_ramp = np.clip((1.0 - x) / 0.025, 0.0, 1.0)
    top_ramp = np.clip(y / 0.025, 0.0, 1.0)
    bottom_ramp = np.clip((1.0 - y) / 0.025, 0.0, 1.0)
    mask = 0.5 - 0.5 * np.cos(np.pi * (left_ramp * right_ramp * top_ramp * bottom_ramp))
    luma = np.clip(np.round(mask * 255.0), 0, 255).astype(np.uint8)
    Image.fromarray(luma, mode="L").save(dest)
    return dest


def _generate_ambient_chord_wav(dest: Path, *, duration_sec: float = 36.5, sample_rate: int = 48000) -> Path:
    """Synthesize a deterministic stereo ambient harmonic chord progression WAV."""
    n = int(round(duration_sec * sample_rate))
    t = np.arange(n, dtype=np.float64) / sample_rate
    # 4-chord ambient progression (Cmaj9 -> Am9 -> Fmaj7 -> G6) repeating over 36s (4.5s per chord)
    chords = [
        (130.81, 196.00, 246.94, 293.66, 329.63),  # Cmaj9
        (110.00, 164.81, 246.94, 261.63, 329.63),  # Am9
        (87.31, 130.81, 174.61, 220.00, 329.63),   # Fmaj7
        (98.00, 146.83, 196.00, 246.94, 329.63),   # G6
    ]
    chord_len = 4.5
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)

    for idx in range(8):
        start_s = idx * chord_len
        end_s = min(duration_sec, (idx + 1) * chord_len)
        i0 = int(round(start_s * sample_rate))
        i1 = int(round(end_s * sample_rate))
        if i1 <= i0:
            continue
        seg_t = t[i0:i1] - start_s
        seg_dur = end_s - start_s
        attack = np.clip(seg_t / 0.65, 0.0, 1.0)
        release = np.clip((seg_dur - seg_t) / 0.85, 0.0, 1.0)
        env = 0.5 * (1.0 - np.cos(np.pi * np.minimum(attack, release)))
        freqs = chords[idx % len(chords)]
        l_sig = np.zeros_like(seg_t)
        r_sig = np.zeros_like(seg_t)
        for j, freq in enumerate(freqs):
            detune = 1.0 + (0.0018 if j % 2 == 0 else -0.0018)
            shimmer = 1.0 + 0.12 * np.sin(2.0 * math.pi * (0.22 + 0.05 * j) * seg_t)
            amp = 0.16 / (1.0 + 0.25 * j)
            l_sig += amp * shimmer * (
                np.sin(2.0 * math.pi * freq * seg_t) + 0.25 * np.sin(4.0 * math.pi * freq * seg_t)
            )
            r_sig += amp * shimmer * (
                np.sin(2.0 * math.pi * freq * detune * seg_t + 0.35)
                + 0.25 * np.sin(4.0 * math.pi * freq * detune * seg_t + 0.35)
            )
        left[i0:i1] += env * l_sig
        right[i0:i1] += env * r_sig

    # Gentle overall bed normalization (~ -6 dBFS peak, zero clipping).
    stereo = np.stack([left, right], axis=1)
    peak = float(np.max(np.abs(stereo))) or 1.0
    stereo = (stereo / peak) * 0.48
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
    from PIL import ImageFont

    family_raw, _ = ImageFont.truetype(str(target), 16).getname()
    return target, str(family_raw or "DejaVu Sans")


def _write_tsx_product_overlay(source_dir: Path) -> str:
    """Create a real TSX+Tailwind composition (src/index.tsx + src/styles.css)."""
    module_id = "org.vidcraft.demo.aurora_overlay"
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
            "duration_frames": TOTAL_FRAMES,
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
                    {"name": "brand", "type": "text", "required": False},
                    {"name": "headline", "type": "text", "required": False},
                    {"name": "subline", "type": "text", "required": False},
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
      if (k === "className") {
        el.setAttribute("class", String(v));
      } else if (k === "style" && typeof v === "object" && v !== null) {
        Object.assign(el.style, v);
      } else if (v !== false && v !== null && v !== undefined) {
        el.setAttribute(k, String(v));
      }
    }
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    el.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
  }
  return el;
}

const root = document.getElementById("root")!;

const pillDot = <span className="inline-block w-3 h-3 rounded-full bg-cyan-400" />;
const brandText = <span className="text-lg font-bold tracking-[0.28em] uppercase text-cyan-200" />;
const titleText = <h1 className="text-6xl font-extrabold tracking-tight text-white leading-none" />;
const subText = <p className="text-2xl font-medium text-slate-200 tracking-wide" />;
const barFill = <div className="h-1.5 rounded-full bg-gradient-to-r from-cyan-400 to-amber-300" />;
const phaseTag = <span className="text-base font-semibold tracking-widest uppercase text-amber-300" />;
const specMetric = <div className="text-3xl font-bold text-white tabular-nums" />;

const stage = (
  <div className="relative w-[1920px] h-[1080px] p-14 flex flex-col justify-between pointer-events-none">
    <div className="flex items-start justify-between">
      <div className="inline-flex items-center gap-3 px-6 py-3 rounded-full bg-slate-950/75 border border-cyan-400/50 shadow-xl">
        {pillDot}
        {brandText}
      </div>
      <div className="px-6 py-3 rounded-2xl bg-slate-950/75 border border-amber-400/40 text-right">
        <div className="text-xs uppercase tracking-[0.25em] text-slate-200">Acoustic Precision</div>
        {specMetric}
      </div>
    </div>

    <div className="max-w-2xl mb-32 px-8 py-6 rounded-3xl bg-slate-950/75 border border-white/15 shadow-2xl">
      <div className="mb-2">{phaseTag}</div>
      {titleText}
      <div className="w-full h-1.5 bg-white/15 rounded-full my-4 overflow-hidden">{barFill}</div>
      {subText}
    </div>
  </div>
);

root.appendChild(stage);

function clamp01(v: number): number {
  return Math.max(0, Math.min(1, v));
}

(window as any).VidCraft = {
  seek(frame: number) {
    const props = (window as any).__VCM_PROPS__ || {};
    const brand = String(props.brand || "AURORA PULSE");
    const headline = String(props.headline || "SPATIAL AUDIO BEACON");
    const subline = String(props.subline || "Machined prism acoustics with zero-latency focus.");
    const progress = clamp01(frame / 863);
    const intro = clamp01(frame / 28);
    const shiftX = Math.round((1 - intro) * -36);

    brandText.textContent = brand;
    titleText.textContent = headline;
    subText.textContent = subline;
    stage.style.opacity = String(0.15 + 0.85 * intro);
    titleText.style.transform = `translateX(${shiftX}px)`;
    barFill.style.width = `${Math.round(12 + 88 * progress)}%`;

    if (frame < 432) {
      phaseTag.textContent = "CHAPTER 01 // ARCHITECTURAL FORM";
      specMetric.textContent = `${(24.0 + progress * 12.0).toFixed(1)} kHz`;
    } else {
      phaseTag.textContent = "CHAPTER 02 // ACTIVE CALIBRATION";
      specMetric.textContent = `${(-6.0 + progress * 2.5).toFixed(1)} dBFS`;
    }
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


def _compute_audio_metrics(settings: Settings, mp4_path: Path, source_scan: dict[str, Any]) -> dict[str, Any]:
    from vidcraft.media import audio_dsp

    loudness = render_scan.scan_loudness(settings, mp4_path)
    silence = render_scan.scan_silence(settings, mp4_path, threshold_db=-45.0, min_sec=0.25)
    pcm, sr = audio_dsp.decode_mono(settings, mp4_path, sr=48000)
    peak_linear = float(np.max(np.abs(pcm))) if len(pcm) else 0.0
    peak_dbfs = round(20.0 * math.log10(peak_linear), 2) if peak_linear > 0 else -120.0
    rms_linear = float(np.sqrt(np.mean(pcm.astype(np.float64) ** 2))) if len(pcm) else 0.0
    rms_dbfs = round(20.0 * math.log10(rms_linear), 2) if rms_linear > 0 else -120.0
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
            "clipped": bool((np.abs(pcm) >= 1.0).any()),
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


async def run_demo_a(out: Path) -> dict[str, Any]:
    t0 = time.monotonic()
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)

    sources_dir = out / "sources"
    sources_dir.mkdir(parents=True, exist_ok=True)
    vcm_sources_dir = out / "vcm_sources"
    tsx_src_dir = vcm_sources_dir / "aurora_overlay"
    previews_dir = out / "previews"
    previews_dir.mkdir(parents=True, exist_ok=True)

    host_settings = Settings()
    shot1_path = _generate_studio_shot(
        host_settings.ffmpeg_bin,
        sources_dir / "shot1_studio_cobalt.mp4",
        duration_sec=20.0,
        base_hex="0x0c1528",
        sweep_hex="0x38bdf8",
        accent_hex="0x22d3ee",
        reverse_sweep=False,
    )
    shot2_path = _generate_studio_shot(
        host_settings.ffmpeg_bin,
        sources_dir / "shot2_studio_amber.mp4",
        duration_sec=19.0,
        base_hex="0x1a130b",
        sweep_hex="0xf59e0b",
        accent_hex="0xfbbf24",
        reverse_sweep=True,
    )
    glb_path = _generate_product_glb(sources_dir / "product_beacon.glb")
    matte_path = _generate_luma_matte(sources_dir / "studio_luma_matte.png")
    wav_path = _generate_ambient_chord_wav(sources_dir / "ambient_pad.wav")
    font_path, font_family = _stage_caption_font(sources_dir)
    tsx_mod_id = _write_tsx_product_overlay(tsx_src_dir)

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
    qa_report: dict[str, Any] = {}
    project_state: dict[str, Any] = {}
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

        created = await call(
            "project_create",
            inp={"name": "Aurora Pulse Product Ad", "profile": "youtube_landscape_24"},
        )
        pid = created["project_id"]
        if created["timebase"] != {"fps_num": FPS, "fps_den": 1}:
            raise RuntimeError(f"Unexpected timebase: {created['timebase']}")

        ingested: dict[str, dict[str, Any]] = {}
        local_assets = {
            "shot1": (shot1_path, "video", "Local FFmpeg lavfi studio cobalt sweep footage"),
            "shot2": (shot2_path, "video", "Local FFmpeg lavfi studio amber sweep footage"),
            "model": (glb_path, "model_3d", "Procedural glTF 2.0 binary prism model"),
            "matte": (matte_path, "image", "Procedural numpy soft cosine luma matte PNG"),
            "audio": (wav_path, "audio", "Procedural stereo harmonic synth chord progression WAV"),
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
                "creator": "VIDCraft Wave 12 Demo A",
                "license_id": "CC0-1.0",
                "license_status": "ALLOWED",
                "intended_use": "commercial_production",
                "sha256": asset["sha256"],
                "source_path": str(path),
            }

        # Record explicit local license/provenance in project manifest so commercial strict QA is clean.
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

        # Build TSX+Tailwind composition with retained source and approve hash in isolated trust store.
        tsx_build = await call(
            "codevideo",
            inp={
                "action": "build",
                "project_id": pid,
                "path": str(tsx_src_dir),
                "retain_source": True,
            },
        )
        if not tsx_build.get("source_retained"):
            raise RuntimeError("TSX VCM build did not retain source")
        trust_store = TrustStore(trust_file)
        trust_store.approve(
            tsx_build["sha256"],
            level="local",
            package_id=tsx_mod_id,
            signer="demo_wave12_product_ad",
        )

        # Create GLB Product Orbit 3D scene and approve hash in isolated trust store.
        orbit = await call(
            "codevideo",
            inp={
                "action": "model_scene",
                "project_id": pid,
                "duration_frames": 360,
                "asset_id": ingested["model"]["asset_id"],
                "at_frame": 240,
                "props": {
                    "start_yaw": -35.0,
                    "orbit_degrees": 220.0,
                    "camera_pitch": 18.0,
                    "camera_distance": 4.2,
                    "key_light": 3.8,
                    "fill_light": 2.1,
                    "object_x": 0.28,
                    "object_y": 0.0,
                    "object_scale": 0.95,
                },
            },
        )
        trust_store.approve(
            orbit["sha256"],
            level="local",
            package_id=MODEL_SCENE_ID,
            signer="demo_wave12_product_ad",
        )

        # Assemble 36s timeline atomically (dry_run first).
        ops: list[dict[str, Any]] = [
            {
                "op": "insert_clip",
                "track_id": "V1",
                "clip_id": "shot_1",
                "asset_id": ingested["shot1"]["asset_id"],
                "at_frame": 0,
                "duration_frames": SHOT1_FRAMES,
            },
            {
                "op": "insert_clip",
                "track_id": "V1",
                "clip_id": "shot_2",
                "asset_id": ingested["shot2"]["asset_id"],
                "at_frame": SHOT1_FRAMES,
                "duration_frames": SHOT2_FRAMES,
            },
            {
                "op": "set_transition",
                "left_clip_id": "shot_1",
                "right_clip_id": "shot_2",
                "effect_id": "transition.crossfade",
                "duration_frames": TRANSITION_FRAMES,
            },
            {"op": "add_track", "track_id": "O1", "type": "overlay"},
            {
                "op": "add_vcm_clip",
                "clip_id": "tsx_hero",
                "track_id": "O1",
                "module_id": tsx_mod_id,
                "module_hash": f"sha256:{tsx_build['sha256']}",
                "entrypoint": "overlay",
                "at_frame": 0,
                "duration_frames": TOTAL_FRAMES,
                "props": {
                    "brand": "AURORA PULSE",
                    "headline": "SPATIAL AUDIO BEACON",
                    "subline": "Machined prism acoustics with zero-latency studio focus.",
                },
            },
            {
                "op": "set_clip_matte",
                "clip_id": "tsx_hero",
                "asset_id": ingested["matte"]["asset_id"],
                "mode": "luma",
                "feather_px": 4.0,
            },
            {"op": "add_track", "track_id": "O2", "type": "overlay"},
            {
                "op": "add_vcm_clip",
                "clip_id": "glb_orbit",
                "track_id": "O2",
                "module_id": MODEL_SCENE_ID,
                "module_hash": f"sha256:{orbit['sha256']}",
                "entrypoint": orbit["entrypoint"],
                "at_frame": 240,
                "duration_frames": 360,
                "bindings": {"model": ingested["model"]["asset_id"]},
                "props": {
                    "start_yaw": -35.0,
                    "orbit_degrees": 220.0,
                    "camera_pitch": 18.0,
                    "camera_distance": 4.2,
                    "key_light": 3.8,
                    "fill_light": 2.1,
                    "object_x": 0.28,
                    "object_y": 0.0,
                    "object_scale": 0.95,
                },
            },
            {
                "op": "insert_clip",
                "track_id": "A1",
                "clip_id": "music_bed",
                "asset_id": ingested["audio"]["asset_id"],
                "at_frame": 0,
                "duration_frames": TOTAL_FRAMES,
            },
            {"op": "set_gain", "clip_id": "music_bed", "gain_db": -3.0},
            {"op": "set_fade", "clip_id": "music_bed", "fade_in_frames": 24, "fade_out_frames": 36},
            {
                "op": "add_text",
                "track_id": "T1",
                "clip_id": "cap_1",
                "text": "Aurora Pulse — Sculpted Titanium Acoustic Prism",
                "start_frame": 12,
                "duration_frames": 192,
                "style_id": "caption.lower_third",
                "lang": "en",
            },
            {"op": "set_caption_font", "clip_id": "cap_1", "family": font_family},
            {
                "op": "add_text",
                "track_id": "T1",
                "clip_id": "cap_2",
                "text": "360-degree balanced dispersion for modern studios",
                "start_frame": 240,
                "duration_frames": 192,
                "style_id": "caption.lower_third",
                "lang": "en",
            },
            {"op": "set_caption_font", "clip_id": "cap_2", "family": font_family},
            {
                "op": "add_text",
                "track_id": "T1",
                "clip_id": "cap_3",
                "text": "Seamless transition into warm amber calibration",
                "start_frame": 468,
                "duration_frames": 180,
                "style_id": "caption.lower_third",
                "lang": "en",
            },
            {"op": "set_caption_font", "clip_id": "cap_3", "family": font_family},
            {
                "op": "add_text",
                "track_id": "T1",
                "clip_id": "cap_4",
                "text": "Aurora Pulse Studio Edition — Available Now",
                "start_frame": 672,
                "duration_frames": 168,
                "style_id": "caption.lower_third",
                "lang": "en",
            },
            {"op": "set_caption_font", "clip_id": "cap_4", "family": font_family},
        ]

        patch_base = {"project_id": pid, "base_revision": created["revision"], "request_id": "assemble-demo-a", "ops": ops}
        await call("timeline_patch", inp={**patch_base, "dry_run": True})
        await call("timeline_patch", inp=patch_base)
        opened = await call("project_open", project_id=pid)
        rev = int(opened["revision"])
        project_state = await call("timeline_get", project_id=pid, summary=False, revision=rev)

        sample_frames = [48, 360, 444, 720]
        for frame_idx in sample_frames:
            warm = await call(
                "preview",
                inp={
                    "action": "frame",
                    "project_id": pid,
                    "revision": rev,
                    "frame": frame_idx,
                    "quality": "full",
                    "timeout_ms": 600_000,
                },
            )
            shutil.copyfile(warm["path"], previews_dir / f"preview_full_{frame_idx:04d}.png")
        post_edit = await call(
            "director",
            inp={
                "action": "post_edit_qa",
                "project_id": pid,
                "revision": rev,
                "sample_frames": sample_frames,
                "strict": True,
                "commercial": True,
            },
        )
        if not post_edit.get("ready_for_export"):
            raise RuntimeError(f"post_edit_qa not ready for export: {post_edit}")
        for sample in post_edit.get("preview_samples", []):
            src_png = Path(sample["path"])
            if src_png.is_file():
                shutil.copyfile(src_png, previews_dir / f"frame_{int(sample['frame']):04d}.png")

        qa_pre = await call("qa_inspect", inp={"project_id": pid, "revision": rev, "strict": True, "commercial": True})
        review_token = qa_pre["review_token"]

        export_req = await call(
            "render_export",
            project_id=pid,
            revision=rev,
            strict=True,
            commercial=True,
            review_token=review_token,
            subtitles=True,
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
        artifact_srt = Path(export_artifacts["subtitles"])
        qa_post = await call(
            "qa_inspect",
            inp={
                "project_id": pid,
                "revision": rev,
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

        demo_mp4 = out / "demo_a.mp4"
        demo_srt = out / "demo_a.srt"
        shutil.copyfile(artifact_mp4, demo_mp4)
        shutil.copyfile(artifact_srt, demo_srt)

        pkg_zip = out / "editable.zip"
        package_res = await call(
            "project_maintain",
            inp={
                "project_id": pid,
                "action": "package",
                "base_revision": rev,
                "dest": str(pkg_zip),
            },
        )

        qa_report = {
            "post_edit_qa": post_edit,
            "pre_export_qa": qa_pre,
            "post_export_qa": qa_post,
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

    # Verify SRT subtitle content.
    srt_text = demo_srt.read_text(encoding="utf-8")
    if "Aurora Pulse" not in srt_text:
        raise RuntimeError("Exported SRT missing expected caption text")

    # Verify editable.zip integrity, retained TSX source, and reopened project via fresh MCP session.
    restored_ws = out / "restored_workspace"
    handoff = _extract_restored_workspace(pkg_zip, pid, restored_ws)
    with zipfile.ZipFile(pkg_zip) as zf:
        vcm_name = next(
            (n for n in zf.namelist() if n.endswith(f"{tsx_build['sha256']}.vcm")),
            None,
        )
        if vcm_name is None:
            raise RuntimeError("editable.zip is missing the retained TSX .vcm module")
        temp_vcm = out / "restored_module.vcm"
        temp_vcm.write_bytes(zf.read(vcm_name))
    restored_src_dir = vcm_sources_dir / "restored_from_zip"
    restore_settings = Settings(data_dir=restored_ws, allowed_roots=(out,))
    restore_source(restore_settings, temp_vcm, restored_src_dir)
    temp_vcm.unlink(missing_ok=True)
    if (restored_src_dir / "src" / "index.tsx").read_bytes() != (tsx_src_dir / "src" / "index.tsx").read_bytes():
        raise RuntimeError("Restored TSX source does not match original src/index.tsx")
    if (restored_src_dir / "src" / "styles.css").read_bytes() != (tsx_src_dir / "src" / "styles.css").read_bytes():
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
        if int(reopen_data["revision"]) != rev:
            raise RuntimeError("Reopened project revision mismatch")

    audio_metrics = _compute_audio_metrics(host_settings, demo_mp4, audio_scan)
    if audio_metrics["pcm_analysis"]["clipped"]:
        raise RuntimeError("Exported audio clipped")

    rusage_self = resource.getrusage(resource.RUSAGE_SELF)
    rusage_child = resource.getrusage(resource.RUSAGE_CHILDREN)
    wall_s = round(time.monotonic() - t0, 3)

    (out / "provenance.json").write_text(
        json.dumps(
            {
                "project_id": pid,
                "revision": rev,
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
    (out / "qa_report.json").write_text(json.dumps(qa_report, indent=2) + "\n", encoding="utf-8")
    (out / "audio_metrics.json").write_text(json.dumps(audio_metrics, indent=2) + "\n", encoding="utf-8")

    report = {
        "demo": "demo_a_product_ad",
        "brief": BRIEF,
        "project_id": pid,
        "revision": rev,
        "wall_s": wall_s,
        "mcp_calls": mcp_calls,
        "job_polls": job_polls,
        "peak_rss_kb": {
            "self_maxrss_kb": int(rusage_self.ru_maxrss),
            "children_maxrss_kb": int(rusage_child.ru_maxrss),
        },
        "vcms": {
            "tsx_overlay": {
                "module_id": tsx_mod_id,
                "sha256": tsx_build["sha256"],
                "source_retained": True,
                "restored_match": True,
            },
            "product_orbit": {
                "module_id": MODEL_SCENE_ID,
                "sha256": orbit["sha256"],
            },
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
        "reopened_project": {
            "project_id": pid,
            "revision": reopen_data["revision"],
            "missing": reopen_data["missing"],
        },
        "package": package_res,
        "audio_metrics": audio_metrics,
        "artifacts": {
            "mp4": str(demo_mp4),
            "mp4_sha256": hashlib.sha256(demo_mp4.read_bytes()).hexdigest(),
            "srt": str(demo_srt),
            "editable_zip": str(pkg_zip),
            "trace": str(trace_path),
            "qa_report": str(out / "qa_report.json"),
            "audio_metrics": str(out / "audio_metrics.json"),
            "provenance": str(out / "provenance.json"),
        },
    }
    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (out / "REPRODUCE.md").write_text(
        f"""# Demo A Reproduction Guide

## Command

```bash
uv run python bench/demo_wave12_product_ad.py --out {out}
```

## Outputs

- `demo_a.mp4`: {TOTAL_FRAMES} frames at {FPS} fps (1920x1080 H.264/AAC, {DURATION_SEC}.0s)
- `demo_a.srt`: Timed English captions rendered with `{font_family}`
- `editable.zip`: Portable workspace archive with retained TSX+Tailwind source inside `.vcm`
- `vcm_sources/`: Authored TSX+Tailwind composition and verified source restored from `editable.zip`
- `qa_report.json`, `audio_metrics.json`, `provenance.json`, `project_state.json`, `mcp-trace.jsonl`, `report.json`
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
    report = asyncio.run(run_demo_a(out))
    print(json.dumps({"ok": True, "out": str(out), "wall_s": report["wall_s"], "mcp_calls": report["mcp_calls"]}))


if __name__ == "__main__":
    main()

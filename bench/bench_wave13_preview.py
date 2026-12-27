"""Wave 13 fast complex project preview benchmark (real FFmpeg + managed Chromium).

Benchmarks 5 representative complex scenes through ``render_project_frame``:
1. ``matte_over_footage``: background video + footage overlay with luma matte (src_in + feather_px).
2. ``ass_captions_over_vcm``: background video + 2D VCM overlay + static & karaoke ASS captions.
3. ``three_vcm_overlays``: background video + 3 simultaneous 2D VCM overlays.
4. ``glb_footage_matte_captions``: background video + 3D GLB Product Orbit + matted footage overlay + ASS caption.
5. ``dynamic_motion_xfade``: 2 clips with crossfade + VCM overlay with motion keyframes (honest v1-preview fallback).

Usage:
    uv run --no-sync python bench/bench_wave13_preview.py --out /tmp/vidcraft-wave13-evidence/bench_preview/baseline.json
"""
from __future__ import annotations

import argparse
import json
import platform
import resource
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from vidcraft.app.assets import get_assets_manifest, ingest_local  # noqa: E402
from vidcraft.app.projects import create_project  # noqa: E402
from vidcraft.codevideo.model_scene import MODEL_SCENE_ID, create_model_scene  # noqa: E402
from vidcraft.codevideo.package import build_package, inspect_package  # noqa: E402
from vidcraft.codevideo.runtime import probe_render  # noqa: E402
from vidcraft.codevideo.trust import TrustStore  # noqa: E402
from vidcraft.domain.models import Clip, MatteRef, Transition  # noqa: E402
from vidcraft.mcp.contracts import PatchIn  # noqa: E402
from vidcraft.mcp.tools import timeline as timeline_tool  # noqa: E402
from vidcraft.preview.cache import PreviewFrameCache  # noqa: E402
from vidcraft.preview.evaluator import render_project_frame  # noqa: E402
from vidcraft.render.browser_executor import resolve_browser_sandbox  # noqa: E402
from vidcraft.settings import Settings  # noqa: E402
from vidcraft.storage.store import load_project, save_revision  # noqa: E402

MODULE_2D = "org.vidcraft.bench.wave13_overlay"
W = 640
H = 360
FPS = 30


def _run(cmd: list[str], timeout: int = 120) -> str:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, shell=False)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr[-800:])
    return proc.stdout


def _ffmpeg_version(ffmpeg_bin: str) -> str:
    try:
        return _run([ffmpeg_bin, "-version"], timeout=20).splitlines()[0]
    except Exception:  # noqa: BLE001
        return "unknown"


def _pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return round(ordered[idx], 2)


def _make_solid_video(s: Settings, dest: Path, color: str, *, duration_sec: float = 1.0) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    _run([
        s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi",
        "-i", f"color=c={color}:size={W}x{H}:rate={FPS}:duration={duration_sec}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", str(dest),
    ])
    return dest


def _make_banded_video(s: Settings, dest: Path, colors: list[str], *, frames_per_band: int = 6) -> Path:
    parts: list[Path] = []
    for idx, color in enumerate(colors):
        part = dest.with_name(f"{dest.stem}_band_{idx}.mp4")
        _run([
            s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi",
            "-i", f"color=c={color}:size={W}x{H}:rate={FPS}:duration={frames_per_band / FPS}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", str(part),
        ])
        parts.append(part)
    concat_file = dest.with_name(f"{dest.stem}_concat.txt")
    concat_file.write_text("\n".join(f"file '{p.as_posix()}'" for p in parts), encoding="utf-8")
    _run([
        s.ffmpeg_bin, "-y", "-v", "error", "-f", "concat", "-safe", "0",
        "-i", str(concat_file), "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-preset", "ultrafast", str(dest),
    ])
    return dest


def _triangle_glb(dest: Path) -> Path:
    binary = struct.pack("<9f", -1, -1, 0, 1, -1, 0, 0, 1, 0)
    doc = {
        "asset": {"version": "2.0"},
        "buffers": [{"byteLength": len(binary)}],
        "bufferViews": [{"buffer": 0, "byteLength": len(binary)}],
        "accessors": [{
            "bufferView": 0, "componentType": 5126, "count": 3,
            "type": "VEC3", "min": [-1, -1, 0], "max": [1, 1, 0],
        }],
        "materials": [{
            "doubleSided": True,
            "pbrMetallicRoughness": {"baseColorFactor": [0.9, 0.25, 0.1, 1.0], "metallicFactor": 0.0},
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


def _install_2d_vcm(s: Settings, project_id: str, work: Path, trust: TrustStore) -> str:
    src = work / "vcm_2d_src"
    src.mkdir(parents=True, exist_ok=True)
    (src / "manifest.json").write_text(json.dumps({
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": MODULE_2D,
        "version": "1.0.0",
        "runtime": {
            "type": "browser-html",
            "entry": "index.html",
            "seek_api": "window.VidCraft.seek",
            "deterministic": True,
            "offline": True,
        },
        "canvas": {
            "width": W,
            "height": H,
            "fps": {"num": FPS, "den": 1},
            "duration_frames": 90,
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
        "license": "Apache-2.0",
    }), encoding="utf-8")
    (src / "index.html").write_text("""<!doctype html>
<style>
  html, body { margin:0; padding:0; background:transparent; }
  #tag { position:absolute; width:84px; height:44px; top:20px; }
</style>
<div id="tag"></div>
<script>
window.VidCraft = {
  seek: (n) => {
    const p = window.__VCM_PROPS__ || {};
    const el = document.getElementById("tag");
    el.style.left = ((p.x0 ?? 16) + (n % 12) * 8) + "px";
    el.style.top = (p.y0 ?? 20) + "px";
    el.style.background = p.color || "#00ff0099";
  }
};
</script>""", encoding="utf-8")
    modules = s.project_dir(project_id) / ".vidcraft" / "modules"
    modules.mkdir(parents=True, exist_ok=True)
    pkg = modules / "bench_2d.vcm"
    build_package(src, pkg)
    digest = inspect_package(pkg)["sha256"]
    trust.approve(digest, level="local", package_id=MODULE_2D)
    return f"sha256:{digest}"


def _patch(s: Settings, trust: TrustStore, pid: str, base_rev: int, ops: list[dict], req_id: str) -> int:
    res = timeline_tool.timeline_patch_impl(
        s, trust, PatchIn(project_id=pid, base_revision=base_rev, ops=ops, request_id=req_id, dry_run=False),
    )
    if not res.get("ok"):
        raise RuntimeError(f"patch failed: {res}")
    return int(res["revision"])


def _init_project(s: Settings, name: str) -> tuple[str, int]:
    p = create_project(s, name, "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = FPS, 1
    save_revision(s, p)
    return p.project_id, p.revision


def _measure_scene(
    s: Settings,
    trust: TrustStore,
    pid: str,
    frames: list[int],
    quality: str,
    cache: PreviewFrameCache,
) -> dict[str, Any]:
    project = load_project(s, pid)
    meta = get_assets_manifest(s, pid)
    assets = {aid: s.project_dir(pid) / "source" / aid for aid in meta}

    cold_times: list[float] = []
    cold_backends: list[str] = []
    cold_hits = 0
    for f in frames:
        t0 = time.perf_counter()
        res = render_project_frame(s, project, assets, meta, f, quality=quality, cache=cache, trust_store=trust)
        cold_times.append(round((time.perf_counter() - t0) * 1000.0, 2))
        cold_backends.append(res.render_backend)
        if res.cache_hit:
            cold_hits += 1

    warm_times: list[float] = []
    warm_hits = 0
    for f in frames:
        t0 = time.perf_counter()
        res = render_project_frame(s, project, assets, meta, f, quality=quality, cache=cache, trust_store=trust)
        warm_times.append(round((time.perf_counter() - t0) * 1000.0, 2))
        if res.cache_hit:
            warm_hits += 1

    return {
        "frames": frames,
        "cold_first_ms": cold_times[0],
        "cold_scrub_ms": cold_times,
        "cold_p50_ms": _pct(cold_times, 0.5),
        "cold_p95_ms": _pct(cold_times, 0.95),
        "cold_mean_ms": round(statistics.mean(cold_times), 2),
        "cold_backends": sorted(set(cold_backends)),
        "warm_scrub_ms": warm_times,
        "warm_p50_ms": _pct(warm_times, 0.5),
        "warm_p95_ms": _pct(warm_times, 0.95),
        "warm_cache_hit_rate": round(warm_hits / len(frames), 3),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Wave 13 fast complex preview benchmark")
    ap.add_argument("--out", required=True, help="Output JSON report path")
    ap.add_argument("--quality", default="standard", choices=["draft", "standard", "full"])
    ap.add_argument("--compare", default="", help="Optional baseline JSON to compute speedup ratios")
    args = ap.parse_args()

    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="vidcraft-wave13-bench-"))
    try:
        browser_info = probe_render()
        if not browser_info.get("configured"):
            raise RuntimeError(f"Managed Chromium unavailable: {browser_info.get('reason')}")

        settings = Settings(data_dir=work / "ws", allowed_roots=(work.resolve(),))
        _, isolation_info = resolve_browser_sandbox(settings)
        trust = TrustStore(work / "trust.json")
        cache = PreviewFrameCache(settings, root=work / "preview_cache")

        bg_path = _make_solid_video(settings, work / "bg.mp4", "0x162238", duration_sec=1.5)
        red_path = _make_solid_video(settings, work / "red.mp4", "red", duration_sec=1.0)
        luma_path = _make_banded_video(settings, work / "luma.mp4", ["black", "white", "white"], frames_per_band=6)
        glb_path = _triangle_glb(work / "tri.glb")

        # Shared matte PNG
        matte_png = work / "matte.png"
        Image.new("L", (W, H), 220).save(matte_png)

        results: dict[str, Any] = {}
        scrub_frames = [0, 3, 6, 9, 12]

        # Scene 1: matte_over_footage
        pid1, rev1 = _init_project(settings, "s1_matte_over_footage")
        bg1 = ingest_local(settings, pid1, bg_path)["asset_id"]
        ov1 = ingest_local(settings, pid1, red_path)["asset_id"]
        m1 = ingest_local(settings, pid1, luma_path)["asset_id"]
        _patch(settings, trust, pid1, rev1, [
            {"op": "insert_clip", "track_id": "V1", "asset_id": bg1, "at_frame": 0, "duration_frames": 18},
            {"op": "add_track", "track_id": "O1", "type": "overlay"},
            {"op": "insert_clip", "track_id": "O1", "clip_id": "ov1", "asset_id": ov1, "at_frame": 0, "duration_frames": 18},
            {"op": "set_transform", "clip_id": "ov1", "transform": {"x": 120, "y": 80, "scale": 240 / 480.0}},
            {"op": "set_clip_matte", "clip_id": "ov1", "asset_id": m1, "mode": "luma", "src_in": 6, "feather_px": 4.0},
        ], "s1")
        results["matte_over_footage"] = _measure_scene(settings, trust, pid1, scrub_frames, args.quality, cache)

        # Scene 2: ass_captions_over_vcm (static + karaoke ASS over VCM)
        pid2, rev2 = _init_project(settings, "s2_ass_captions_over_vcm")
        bg2 = ingest_local(settings, pid2, bg_path)["asset_id"]
        d2 = _install_2d_vcm(settings, pid2, work, trust)
        rev2 = _patch(settings, trust, pid2, rev2, [
            {"op": "insert_clip", "track_id": "V1", "asset_id": bg2, "at_frame": 0, "duration_frames": 18},
            {"op": "add_track", "track_id": "O1", "type": "overlay"},
            {"op": "add_vcm_clip", "track_id": "O1", "module_id": MODULE_2D, "module_hash": d2,
             "entrypoint": "overlay", "at_frame": 0, "duration_frames": 18,
             "props": {"x0": 20, "y0": 20, "color": "#00ff00bb"}},
            {"op": "add_text", "text": "Static Title", "start_frame": 0, "duration_frames": 8,
             "style_id": "caption.lower_third"},
        ], "s2")
        p2 = load_project(settings, pid2)
        p2.tracks[[t.type for t in p2.tracks].index("text")].clips.append(
            Clip(
                id="karaoke_1", asset_id="", track_id="T1",
                start_frame=6, duration_frames=12,
                text="Xin chào Việt Nam", style_id="caption.punchy_vi",
                words=[
                    {"text": "Xin", "start_ms": 0, "end_ms": 130},
                    {"text": "chào", "start_ms": 130, "end_ms": 260},
                    {"text": "Việt", "start_ms": 260, "end_ms": 390},
                    {"text": "Nam", "start_ms": 390, "end_ms": 500},
                ],
            )
        )
        save_revision(settings, p2)
        results["ass_captions_over_vcm"] = _measure_scene(settings, trust, pid2, scrub_frames, args.quality, cache)

        # Scene 3: three_vcm_overlays
        pid3, rev3 = _init_project(settings, "s3_three_vcm_overlays")
        bg3 = ingest_local(settings, pid3, bg_path)["asset_id"]
        d3 = _install_2d_vcm(settings, pid3, work, trust)
        _patch(settings, trust, pid3, rev3, [
            {"op": "insert_clip", "track_id": "V1", "asset_id": bg3, "at_frame": 0, "duration_frames": 18},
            {"op": "add_track", "track_id": "O1", "type": "overlay"},
            {"op": "add_track", "track_id": "O2", "type": "overlay"},
            {"op": "add_track", "track_id": "O3", "type": "overlay"},
            {"op": "add_vcm_clip", "track_id": "O1", "module_id": MODULE_2D, "module_hash": d3,
             "entrypoint": "overlay", "at_frame": 0, "duration_frames": 18,
             "props": {"x0": 10, "y0": 20, "color": "#ff000080"}},
            {"op": "add_vcm_clip", "track_id": "O2", "module_id": MODULE_2D, "module_hash": d3,
             "entrypoint": "overlay", "at_frame": 0, "duration_frames": 18,
             "props": {"x0": 60, "y0": 90, "color": "#00ff0080"}},
            {"op": "add_vcm_clip", "track_id": "O3", "module_id": MODULE_2D, "module_hash": d3,
             "entrypoint": "overlay", "at_frame": 0, "duration_frames": 18,
             "props": {"x0": 120, "y0": 160, "color": "#0088ff80"}},
        ], "s3")
        results["three_vcm_overlays"] = _measure_scene(settings, trust, pid3, scrub_frames, args.quality, cache)

        # Scene 4: glb_footage_matte_captions
        pid4, rev4 = _init_project(settings, "s4_glb_footage_matte_captions")
        bg4 = ingest_local(settings, pid4, bg_path)["asset_id"]
        ov4 = ingest_local(settings, pid4, red_path)["asset_id"]
        m4 = ingest_local(settings, pid4, matte_png)["asset_id"]
        glb4 = ingest_local(settings, pid4, glb_path)["asset_id"]
        scene4 = create_model_scene(settings, pid4, duration_frames=18, asset_id=glb4, props={"orbit_degrees": 90})
        trust.approve(scene4["sha256"], level="local", package_id=MODEL_SCENE_ID)
        _patch(settings, trust, pid4, rev4, [
            {"op": "insert_clip", "track_id": "V1", "asset_id": bg4, "at_frame": 0, "duration_frames": 18},
            {"op": "add_track", "track_id": "O1", "type": "overlay"},
            {"op": "insert_clip", "track_id": "O1", "clip_id": "foot4", "asset_id": ov4, "at_frame": 0, "duration_frames": 18},
            {"op": "set_transform", "clip_id": "foot4", "transform": {"x": 20, "y": 20, "scale": 160 / 480.0}},
            {"op": "set_clip_matte", "clip_id": "foot4", "asset_id": m4, "mode": "luma", "feather_px": 2.0},
            *scene4["draft_patch"]["ops"],
            {"op": "add_text", "text": "Product Orbit Preview", "start_frame": 0, "duration_frames": 18,
             "style_id": "caption.punchy_vi"},
        ], "s4")
        results["glb_footage_matte_captions"] = _measure_scene(settings, trust, pid4, scrub_frames, args.quality, cache)

        # Scene 5: dynamic_motion_xfade (remains v1-preview honest fallback)
        pid5, rev5 = _init_project(settings, "s5_dynamic_motion_xfade")
        bg5a = ingest_local(settings, pid5, bg_path)["asset_id"]
        bg5b = ingest_local(settings, pid5, red_path)["asset_id"]
        d5 = _install_2d_vcm(settings, pid5, work, trust)
        rev5 = _patch(settings, trust, pid5, rev5, [
            {"op": "insert_clip", "track_id": "V1", "clip_id": "c5a", "asset_id": bg5a, "at_frame": 0, "duration_frames": 12},
            {"op": "insert_clip", "track_id": "V1", "clip_id": "c5b", "asset_id": bg5b, "at_frame": 12, "duration_frames": 12},
            {"op": "set_transition", "left_clip_id": "c5a", "right_clip_id": "c5b",
             "effect_id": "transition.crossfade", "duration_frames": 4},
            {"op": "add_track", "track_id": "O1", "type": "overlay"},
            {"op": "add_vcm_clip", "clip_id": "vcm5", "track_id": "O1", "module_id": MODULE_2D, "module_hash": d5,
             "entrypoint": "overlay", "at_frame": 0, "duration_frames": 20,
             "props": {"x0": 0, "y0": 20, "color": "#00ff00ff"}},
            {"op": "motion_add", "clip_id": "vcm5", "property": "x",
             "keyframes": [{"frame": 0, "value": 10.0}, {"frame": 19, "value": 200.0}]},
        ], "s5")
        results["dynamic_motion_xfade"] = _measure_scene(
            settings, trust, pid5, [0, 4, 9, 14, 19], args.quality, cache,
        )

        # Ensure unused imports/types don't linger
        _ = MatteRef
        _ = Transition

        report: dict[str, Any] = {
            "host": {
                "platform": platform.platform(),
                "python": platform.python_version(),
                "ffmpeg": _ffmpeg_version(settings.ffmpeg_bin),
                "isolation": isolation_info,
            },
            "quality": args.quality,
            "resolution": f"{W}x{H}",
            "fps": FPS,
            "peak_rss_kb": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss),
            "scenes": results,
        }
        if args.compare:
            base = json.loads(Path(args.compare).read_text(encoding="utf-8"))
            comparisons: dict[str, Any] = {}
            for name, cur in results.items():
                prev = (base.get("scenes") or {}).get(name)
                if not prev:
                    continue
                comparisons[name] = {
                    "baseline_cold_first_ms": prev["cold_first_ms"],
                    "current_cold_first_ms": cur["cold_first_ms"],
                    "cold_first_speedup": round(prev["cold_first_ms"] / max(cur["cold_first_ms"], 0.01), 2),
                    "baseline_cold_p50_ms": prev["cold_p50_ms"],
                    "current_cold_p50_ms": cur["cold_p50_ms"],
                    "cold_p50_speedup": round(prev["cold_p50_ms"] / max(cur["cold_p50_ms"], 0.01), 2),
                    "baseline_backends": prev["cold_backends"],
                    "current_backends": cur["cold_backends"],
                }
            report["comparison"] = comparisons

        out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Wave 12 parity & isolation benchmark (real FFmpeg + managed Chromium).

Measures:
- Cold P50/P95 preview latency
- Warm P50/P95 preview latency & cache hit rate
- 2D VCM composite preview latency
- 3D GLB Product Orbit composite preview latency
- Browser cold startup latency under resolved sandbox
- Concurrent preview latency during active export
- Source revision -> updated preview latency
- Production VCM export under VIDCRAFT_BROWSER_ISOLATION=ISOLATION_REQUIRED
  with FFprobe stream/frame/audio verification
- Peak RSS

Usage:
    uv run python bench/bench_wave12_parity.py --out /tmp/vidcraft-wave12-bench
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import resource
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import time
from fractions import Fraction
from pathlib import Path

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
from vidcraft.mcp.contracts import PatchIn, PreviewIn  # noqa: E402
from vidcraft.mcp.tools import preview as preview_tool  # noqa: E402
from vidcraft.mcp.tools import render as render_tool  # noqa: E402
from vidcraft.mcp.tools import timeline as timeline_tool  # noqa: E402
from vidcraft.preview.cache import PreviewFrameCache  # noqa: E402
from vidcraft.preview.evaluator import render_project_frame  # noqa: E402
from vidcraft.preview.service import reset_services  # noqa: E402
from vidcraft.render.browser_executor import (  # noqa: E402
    BrowserExecutor,
    Rational,
    resolve_browser_sandbox,
)
from vidcraft.settings import Settings  # noqa: E402
from vidcraft.storage.store import load_project, save_revision  # noqa: E402

MODULE_2D = "org.vidcraft.bench.wave12_overlay"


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


def _install_2d_vcm(s: Settings, project_id: str, work: Path, trust: TrustStore, width: int, height: int) -> str:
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
            "width": width,
            "height": height,
            "fps": {"num": 30, "den": 1},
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
  #tag { position:absolute; width:72px; height:40px; top:20px; }
</style>
<div id="tag"></div>
<script>
window.VidCraft = {
  seek: (n) => {
    const p = window.__VCM_PROPS__ || {};
    const el = document.getElementById("tag");
    el.style.left = (16 + (n % 12) * 8) + "px";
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
    dry = PatchIn(project_id=pid, base_revision=base_rev, ops=ops, request_id=req_id, dry_run=True)
    res_dry = timeline_tool.timeline_patch_impl(s, trust, dry)
    if not res_dry.get("ok"):
        raise RuntimeError(f"dry_run patch failed: {res_dry}")
    res = timeline_tool.timeline_patch_impl(s, trust, dry.model_copy(update={"dry_run": False}))
    if not res.get("ok"):
        raise RuntimeError(f"patch failed: {res}")
    return int(res["revision"])


def main() -> int:
    ap = argparse.ArgumentParser(description="Wave 12 preview/export parity & isolation benchmark")
    ap.add_argument("--out", required=True, help="Output directory for report.json")
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--height", type=int, default=360)
    ap.add_argument("--quality", default="standard", choices=["draft", "standard", "full"])
    args = ap.parse_args()

    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="vidcraft-wave12-bench-"))

    browser_info = probe_render()
    if not browser_info.get("configured"):
        raise RuntimeError(f"Managed Chromium unavailable: {browser_info.get('reason')}")

    # Enforce ISOLATION_REQUIRED for the production VCM export & sandbox check.
    os.environ["VIDCRAFT_BROWSER_ISOLATION"] = "ISOLATION_REQUIRED"
    settings = Settings(
        data_dir=work / "ws",
        allowed_roots=(work.resolve(),),
        browser_isolation="ISOLATION_REQUIRED",
    )
    sandbox, isolation_info = resolve_browser_sandbox(settings)
    trust = TrustStore(work / "trust.json")

    # 1. Browser startup latency under resolved OS sandbox.
    comp_probe = work / "probe_comp"
    comp_probe.mkdir(parents=True, exist_ok=True)
    (comp_probe / "index.html").write_text(
        "<!doctype html><script>window.VidCraft={seek:()=>{}};</script>",
        encoding="utf-8",
    )
    t_b0 = time.perf_counter()
    with BrowserExecutor(
        comp_probe,
        "index.html",
        width=args.width,
        height=args.height,
        fps=Rational(num=30, den=1),
        sandbox=sandbox,
    ) as bx:
        _ = bx.render(0)
    browser_startup_ms = round((time.perf_counter() - t_b0) * 1000, 2)

    # 2. Build base media (video + audio) and project.
    media_dir = work / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    clip_a = media_dir / "a.mp4"
    clip_b = media_dir / "b.mp4"
    for path, color, hz in ((clip_a, "red", 440), (clip_b, "blue", 880)):
        _run([
            settings.ffmpeg_bin, "-y", "-v", "error",
            "-f", "lavfi", "-i", f"color=c={color}:s={args.width}x{args.height}:r=30:d=2.0",
            "-f", "lavfi", "-i", f"sine=frequency={hz}:sample_rate=48000:duration=2.0",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", "-c:a", "aac",
            str(path),
        ])

    p = create_project(settings, "wave12_bench", "youtube_landscape")
    p.canvas.width, p.canvas.height = args.width, args.height
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(settings, p)
    pid = p.project_id

    aid_a = ingest_local(settings, pid, clip_a)["asset_id"]
    aid_b = ingest_local(settings, pid, clip_b)["asset_id"]
    rev = _patch(settings, trust, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": aid_a, "clip_id": "v_a", "at_frame": 0, "duration_frames": 30},
        {"op": "insert_clip", "track_id": "V1", "asset_id": aid_b, "clip_id": "v_b", "at_frame": 30, "duration_frames": 30},
        {"op": "set_transition", "left_clip_id": "v_a", "right_clip_id": "v_b",
         "effect_id": "transition.crossfade", "duration_frames": 8},
        {"op": "insert_clip", "track_id": "A1", "asset_id": aid_a, "at_frame": 0, "duration_frames": 30},
        {"op": "insert_clip", "track_id": "A1", "asset_id": aid_b, "at_frame": 30, "duration_frames": 30},
    ], "base-timeline")

    # 3. Cold & Warm P50/P95 preview latency on base timeline (v2-slice).
    p_base = load_project(settings, pid)
    assets_base = {
        aid: settings.project_dir(pid) / "source" / aid
        for aid in (aid_a, aid_b)
    }
    meta_base = get_assets_manifest(settings, pid)
    cache = PreviewFrameCache(settings, root=work / "preview_cache")
    sample_frames = [0, 8, 16, 24, 26, 35, 44, 51]
    cold_ms: list[float] = []
    warm_ms: list[float] = []
    total_requests = 0
    total_hits = 0

    for fr in sample_frames:
        t0 = time.perf_counter()
        res = render_project_frame(settings, p_base, assets_base, meta_base, fr, quality=args.quality, cache=cache)
        cold_ms.append(round((time.perf_counter() - t0) * 1000, 2))
        total_requests += 1
        total_hits += int(res.cache_hit)

    for fr in sample_frames:
        t0 = time.perf_counter()
        res = render_project_frame(settings, p_base, assets_base, meta_base, fr, quality=args.quality, cache=cache)
        warm_ms.append(round((time.perf_counter() - t0) * 1000, 2))
        total_requests += 1
        total_hits += int(res.cache_hit)

    # 4. 2D VCM composite preview latency (cold + warm) via v2-vcm-overlay.
    p2d = create_project(settings, "wave12_bench_2d", "youtube_landscape")
    p2d.canvas.width, p2d.canvas.height = args.width, args.height
    p2d.timebase.fps_num, p2d.timebase.fps_den = 30, 1
    save_revision(settings, p2d)
    aid_2d_bg = ingest_local(settings, p2d.project_id, clip_a)["asset_id"]
    digest_2d = _install_2d_vcm(settings, p2d.project_id, work, trust, args.width, args.height)
    rev_2d = _patch(settings, trust, p2d.project_id, p2d.revision, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": aid_2d_bg, "at_frame": 0, "duration_frames": 24},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "add_vcm_clip", "clip_id": "vcm2d", "track_id": "O1", "module_id": MODULE_2D,
         "module_hash": digest_2d, "entrypoint": "overlay", "at_frame": 0, "duration_frames": 24,
         "props": {"color": "#00ff0099"}},
    ], "2d-vcm")

    t_2d_cold = time.perf_counter()
    res_2d_cold = preview_tool.preview_impl(
        settings, trust,
        PreviewIn(project_id=p2d.project_id, revision=rev_2d, frame=4, quality=args.quality, allow_v1_fallback=False),
    )
    assert res_2d_cold["ok"], res_2d_cold
    vcm_2d_cold_ms = round((time.perf_counter() - t_2d_cold) * 1000, 2)
    total_requests += 1
    total_hits += int(res_2d_cold["data"]["cache_hit"])

    t_2d_warm = time.perf_counter()
    res_2d_warm = preview_tool.preview_impl(
        settings, trust,
        PreviewIn(project_id=p2d.project_id, revision=rev_2d, frame=4, quality=args.quality, allow_v1_fallback=False),
    )
    assert res_2d_warm["ok"], res_2d_warm
    vcm_2d_warm_ms = round((time.perf_counter() - t_2d_warm) * 1000, 2)
    total_requests += 1
    total_hits += int(res_2d_warm["data"]["cache_hit"])

    # 5. Source revision -> updated preview latency.
    t_rev = time.perf_counter()
    rev_2d_next = _patch(settings, trust, p2d.project_id, rev_2d, [
        {"op": "set_vcm_props", "clip_id": "vcm2d", "props": {"color": "#ff0000aa"}},
    ], "rev-update")
    res_2d_rev = preview_tool.preview_impl(
        settings, trust,
        PreviewIn(project_id=p2d.project_id, revision=rev_2d_next, frame=4, quality=args.quality, allow_v1_fallback=False),
    )
    assert res_2d_rev["ok"] and not res_2d_rev["data"]["cache_hit"], res_2d_rev
    revision_to_preview_ms = round((time.perf_counter() - t_rev) * 1000, 2)

    # 6. 3D GLB Product Orbit composite preview latency.
    p3d = create_project(settings, "wave12_bench_3d", "youtube_landscape")
    p3d.canvas.width, p3d.canvas.height = args.width, args.height
    p3d.timebase.fps_num, p3d.timebase.fps_den = 30, 1
    save_revision(settings, p3d)
    aid_3d_bg = ingest_local(settings, p3d.project_id, clip_b)["asset_id"]
    glb_aid = ingest_local(settings, p3d.project_id, _triangle_glb(work / "bench.glb"))["asset_id"]
    scene_3d = create_model_scene(settings, p3d.project_id, duration_frames=16, asset_id=glb_aid, props={"orbit_degrees": 90})
    trust.approve(scene_3d["sha256"], level="local", package_id=MODEL_SCENE_ID)
    rev_3d = _patch(settings, trust, p3d.project_id, p3d.revision, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": aid_3d_bg, "at_frame": 0, "duration_frames": 16},
        *scene_3d["draft_patch"]["ops"],
    ], "3d-orbit")

    t_3d_cold = time.perf_counter()
    res_3d_cold = preview_tool.preview_impl(
        settings, trust,
        PreviewIn(project_id=p3d.project_id, revision=rev_3d, frame=4, quality=args.quality, allow_v1_fallback=False),
    )
    assert res_3d_cold["ok"], res_3d_cold
    vcm_3d_cold_ms = round((time.perf_counter() - t_3d_cold) * 1000, 2)
    total_requests += 1
    total_hits += int(res_3d_cold["data"]["cache_hit"])

    t_3d_warm = time.perf_counter()
    res_3d_warm = preview_tool.preview_impl(
        settings, trust,
        PreviewIn(project_id=p3d.project_id, revision=rev_3d, frame=4, quality=args.quality, allow_v1_fallback=False),
    )
    assert res_3d_warm["ok"], res_3d_warm
    vcm_3d_warm_ms = round((time.perf_counter() - t_3d_warm) * 1000, 2)
    total_requests += 1
    total_hits += int(res_3d_warm["data"]["cache_hit"])

    # 7. Real production VCM export under ISOLATION_REQUIRED + concurrent preview during export + FFprobe verification.
    _patch(settings, trust, pid, rev, [
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "add_vcm_clip", "track_id": "O1", "module_id": MODULE_2D,
         "module_hash": _install_2d_vcm(settings, pid, work, trust, args.width, args.height),
         "entrypoint": "overlay", "at_frame": 10, "duration_frames": 24,
         "props": {"color": "#00ff0099"}},
    ], "prod-vcm")
    rev_prod = load_project(settings, pid).revision

    t_exp0 = time.perf_counter()
    exp = render_tool.render_export_impl(
        settings, trust, pid, strict=True, crf=20, preset="veryfast",
        resolution=f"{args.width}x{args.height}",
    )
    assert exp["ok"], exp
    job_id = exp["data"]["job_id"]

    # Concurrent preview on another timeline frame while export runs on the background worker.
    t_conc = time.perf_counter()
    conc_res = preview_tool.preview_impl(
        settings, trust,
        PreviewIn(project_id=p2d.project_id, revision=rev_2d_next, frame=8, quality=args.quality, allow_v1_fallback=False),
    )
    assert conc_res["ok"], conc_res
    concurrent_preview_ms = round((time.perf_counter() - t_conc) * 1000, 2)

    deadline = time.monotonic() + 180
    export_path: Path | None = None
    while time.monotonic() < deadline:
        job = timeline_tool.job_get_impl(settings, pid, job_id)["data"]["job"]
        if job["status"] == "completed":
            export_path = Path(job["artifacts"]["export"])
            break
        if job["status"] not in {"queued", "running"}:
            raise RuntimeError(f"Production VCM export failed: {job}")
        time.sleep(exp["data"]["poll_interval_ms"] / 1000)
    if export_path is None or not export_path.is_file():
        raise RuntimeError("Production VCM export timed out")
    export_ms = round((time.perf_counter() - t_exp0) * 1000, 2)

    probe = json.loads(_run([
        settings.ffprobe_bin, "-v", "error",
        "-show_entries", "format=duration,size:stream=codec_type,codec_name,width,height,avg_frame_rate,nb_frames",
        "-of", "json", str(export_path),
    ]))
    vstream = next(st for st in probe["streams"] if st["codec_type"] == "video")
    astream = next(st for st in probe["streams"] if st["codec_type"] == "audio")
    expected_frames = 30 + 30 - 8  # 52 frames after crossfade fold
    actual_nb = int(vstream.get("nb_frames") or 0)
    assert actual_nb == expected_frames, (actual_nb, expected_frames)
    assert int(vstream["width"]) == args.width and int(vstream["height"]) == args.height
    assert Fraction(vstream["avg_frame_rate"]) == Fraction(30, 1)

    report = {
        "wave": "wave12-parity",
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "host": {
            "platform": platform.platform(),
            "python": sys.version.split()[0],
            "cpu_count": os.cpu_count(),
            "ffmpeg": _ffmpeg_version(settings.ffmpeg_bin),
            "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1),
        },
        "isolation": {
            "env": os.environ.get("VIDCRAFT_BROWSER_ISOLATION", ""),
            "resolved": isolation_info,
        },
        "browser_startup_ms": browser_startup_ms,
        "preview_latency": {
            "quality": args.quality,
            "cold_ms": cold_ms,
            "cold_p50_ms": round(statistics.median(cold_ms), 2),
            "cold_p95_ms": _pct(cold_ms, 0.95),
            "warm_ms": warm_ms,
            "warm_p50_ms": round(statistics.median(warm_ms), 2),
            "warm_p95_ms": _pct(warm_ms, 0.95),
            "vcm_2d_cold_ms": vcm_2d_cold_ms,
            "vcm_2d_warm_ms": vcm_2d_warm_ms,
            "vcm_3d_cold_ms": vcm_3d_cold_ms,
            "vcm_3d_warm_ms": vcm_3d_warm_ms,
            "revision_to_preview_ms": revision_to_preview_ms,
            "concurrent_preview_during_export_ms": concurrent_preview_ms,
        },
        "cache": {
            "requests": total_requests,
            "hits": total_hits,
            "hit_rate": round(total_hits / max(1, total_requests), 4),
            "store_stats": cache.stats().model_dump(mode="json"),
        },
        "production_vcm_export": {
            "project_id": pid,
            "revision": rev_prod,
            "export_ms": export_ms,
            "isolation_policy": settings.browser_isolation,
            "ffprobe": {
                "video": vstream,
                "audio": astream,
                "format": probe["format"],
                "expected_frames": expected_frames,
            },
        },
    }
    report_path = out_dir / "report.json"
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    reset_services()
    shutil.rmtree(work, ignore_errors=True)
    print(json.dumps({
        "report": str(report_path),
        "browser_startup_ms": browser_startup_ms,
        "cold_p50_ms": report["preview_latency"]["cold_p50_ms"],
        "warm_p50_ms": report["preview_latency"]["warm_p50_ms"],
        "vcm_2d_cold_ms": vcm_2d_cold_ms,
        "vcm_3d_cold_ms": vcm_3d_cold_ms,
        "export_ms": export_ms,
        "enforced": isolation_info.get("enforced"),
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

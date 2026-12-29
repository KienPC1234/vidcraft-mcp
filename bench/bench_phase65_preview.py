"""Phase 6.5A preview benchmark: audio-only features vs V1 fallback.

Builds deterministic vertical-short (S) and five-minute (L) projects with
crossfades, image overlays, Vietnamese captions and an audio bed that uses
fades/EQ/gain, then measures MCP preview latency and records the ACTUAL
render backend / fallback telemetry / cache state for every sample.

    PYTHONPATH=src python bench/bench_phase65_preview.py --workload s|both --out report.json
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path.cwd() if (Path.cwd() / "src" / "vidcraft").is_dir() else Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from PIL import Image  # noqa: E402

from vidcraft.app.assets import ingest_local  # noqa: E402
from vidcraft.app.projects import create_project  # noqa: E402
from vidcraft.mcp import server  # noqa: E402
from vidcraft.mcp.contracts import PatchIn, PreviewIn  # noqa: E402
from vidcraft.preview.service import reset_services  # noqa: E402
from vidcraft.settings import Settings  # noqa: E402


def _run(cmd: list[str], timeout: int = 300) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr[-800:])


def _ms(values: list[float]) -> dict:
    if not values:
        return {"n": 0}
    ordered = sorted(values)
    return {"n": len(ordered), "median_ms": round(statistics.median(ordered), 2),
            "min_ms": round(min(ordered), 2), "max_ms": round(max(ordered), 2)}


def _peak_rss_mb() -> float:
    try:
        import resource
    except ImportError:
        return 0.0
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1)


def _cache_bytes(root: Path) -> int:
    if not root.is_dir():
        return 0
    return sum(p.stat().st_size for p in root.rglob("*") if p.is_file())


def _make_media(media: Path, *, width: int, height: int, src_secs: int,
                audio_secs: int) -> None:
    media.mkdir(parents=True, exist_ok=True)
    names = ("testsrc2", "smptehdbars", "rgbtestsrc")
    for i, src in enumerate(names):
        _run([ "ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
               f"{src}=size={width}x{height}:rate=30:duration={src_secs}",
               "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
               "-g", "120", str(media / f"foot{i}.mp4")])
    for i in range(3):
        Image.new("RGBA", (240, 135), [(20, 120, 220, 210), (230, 80, 60, 200),
                                       (250, 220, 40, 220)][i]).save(media / f"logo{i}.png")
    _run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
          f"sine=frequency=330:duration={audio_secs}",
          "-c:a", "aac", "-b:a", "96k", str(media / "narration.m4a")])


def _build(kind: str, work: Path, s: Settings) -> tuple[str, dict]:
    width, height = (1080, 1920) if kind == "s" else (1920, 1080)
    profile = "short_vertical" if kind == "s" else "youtube_landscape"
    if kind == "s":
        clip_frames, n_clips, trans, cap_count, ov_count = 240, 3, 15, 4, 3
        src_secs, audio_secs = 8, 23
    else:
        clip_frames, n_clips, trans, cap_count, ov_count = 300, 32, 15, 15, 6
        src_secs, audio_secs = 10, 305
    media = work / f"media_{kind}"
    _make_media(media, width=width, height=height, src_secs=src_secs,
                audio_secs=audio_secs)
    p = create_project(s, f"phase65_{kind}", profile=profile)
    pid = p.project_id
    foot = [ingest_local(s, pid, media / f"foot{i}.mp4")["asset_id"] for i in range(3)]
    logos = [ingest_local(s, pid, media / f"logo{i}.png")["asset_id"] for i in range(3)]
    narr = ingest_local(s, pid, media / "narration.m4a")["asset_id"]
    ops: list[dict] = [{"op": "add_track", "track_id": "O1", "type": "overlay"}]
    total = 0
    for i in range(n_clips):
        ops.append({"op": "insert_clip", "track_id": "V1", "clip_id": f"c{i}",
                    "asset_id": foot[i % 3], "at_frame": i * clip_frames,
                    "duration_frames": clip_frames})
        total += clip_frames
    for i in range(n_clips - 1):
        ops.append({"op": "set_transition", "left_clip_id": f"c{i}",
                    "right_clip_id": f"c{i+1}", "duration_frames": trans})
    for i in range(ov_count):
        start = 60 + i * max(60, (total // (ov_count + 1)))
        ops.append({"op": "insert_clip", "track_id": "O1", "clip_id": f"ov{i}",
                    "asset_id": logos[i % 3], "at_frame": start,
                    "duration_frames": 90})
        ops.append({"op": "set_transform", "clip_id": f"ov{i}",
                    "transform": {"x": 60, "y": 60 + i * 40, "scale": 0.35}})
    for i in range(cap_count):
        start = 45 + i * max(120, (total - 120) // cap_count)
        ops.append({"op": "add_text", "track_id": "T1", "clip_id": f"cap{i}",
                    "text": f"Phụ đề tiếng Việt {i + 1}: kiểm tra dấu và thời gian",
                    "start_frame": start, "duration_frames": 90,
                    "lang": "vi", "style_id": "caption.punchy_vi"})
    ops.append({"op": "insert_clip", "track_id": "A1", "clip_id": "nar",
                "asset_id": narr, "at_frame": 0, "duration_frames": total})
    ops.extend([
        {"op": "set_gain", "clip_id": "nar", "gain_db": -4.0},
        {"op": "set_fade", "clip_id": "nar", "fade_in_frames": 10,
         "fade_out_frames": 15},
        {"op": "set_eq", "clip_id": "nar", "low_db": 1.5, "mid_db": 0.0,
         "high_db": -1.0},
        {"op": "set_loudness", "target_lufs": -16.0},
    ])
    res = server.timeline_patch(PatchIn(project_id=pid, base_revision=p.revision,
                                        ops=ops))
    if not res["ok"]:
        raise RuntimeError(res["error"])
    info = {"project_id": pid, "canvas": [width, height], "fps": 30,
            "clips": n_clips, "crossfades": n_clips - 1,
            "captions": cap_count, "overlays": ov_count,
            "audio": "narration with fade/eq/gain/loudness"}
    return pid, info


def _caption_bench() -> dict:
    """Direct single-frame 1080p caption burn cost (median of 5)."""
    from vidcraft.domain.models import Canvas, Clip, Project, Timebase, Track
    from vidcraft.preview.evaluator import _apply_ass_captions_single_frame

    p = Project(project_id="cap", canvas=Canvas(width=1920, height=1080),
                timebase=Timebase(fps_num=30, fps_den=1),
                tracks=[Track(id="T1", type="text", clips=[Clip(
                    id="c1", asset_id="", track_id="T1", start_frame=0,
                    duration_frames=120,
                    text="Phụ đề tiếng Việt: kiểm tra dấu và bố cục an toàn",
                    style_id="caption.punchy_vi", lang="vi")])])
    s = Settings(data_dir=Path(tempfile.mkdtemp(prefix="vidcraft-capbench-")),
                 allowed_roots=(Path(tempfile.gettempdir()),))
    image = Image.new("RGBA", (1920, 1080), (20, 30, 45, 255))
    times = []
    for frame in (10, 20, 30, 40, 50):
        t0 = time.perf_counter()
        _apply_ass_captions_single_frame(s, image, p, {}, {}, frame, [])
        times.append((time.perf_counter() - t0) * 1000)
    shutil.rmtree(s.data_dir, ignore_errors=True)
    return _ms(times)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workload", choices=("s", "l", "both"), default="both")
    ap.add_argument("--work", default="")
    ap.add_argument("--out", default="/tmp/phase65-preview-bench.json")
    args = ap.parse_args()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    work = Path(args.work or tempfile.mkdtemp(prefix=f"vidcraft-p65-bench-{stamp}-")).resolve()
    work.mkdir(parents=True, exist_ok=True)
    s = Settings(data_dir=work / "ws", allowed_roots=(work,))
    server.SETTINGS = s
    reset_services()
    kinds = ["s", "l"] if args.workload == "both" else [args.workload]
    report: dict = {
        "commit": subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT,
                                 capture_output=True, text=True).stdout.strip(),
        "host": {"platform": platform.platform(), "python": sys.version.split()[0],
                 "cpu_count": os.cpu_count(), "peak_rss_mb": _peak_rss_mb()},
        "quality": "standard", "workloads": {},
    }
    for kind in kinds:
        pid, info = _build(kind, work, s)
        reset_services()
        nframes = 690 if kind == "s" else 9135
        rng = random.Random(65)
        cold_frame = 120 if kind == "s" else 4500

        def preview(frame: int) -> dict:
            t0 = time.perf_counter()
            env = server.preview(PreviewIn(project_id=pid, frame=frame,
                                           quality="standard", timeout_ms=600000))
            wall = (time.perf_counter() - t0) * 1000
            if not env["ok"]:
                raise RuntimeError(env["error"])
            d = env["data"]
            return {"frame": frame, "wall_ms": round(wall, 2),
                    "render_ms": d.get("render_ms"),
                    "backend": d.get("render_backend"),
                    "cache_hit": bool(d.get("cache_hit")),
                    "telemetry": d.get("telemetry")}

        cold = preview(cold_frame)
        warm = preview(cold_frame)
        random_samples = [preview(rng.randrange(0, nframes - 1))
                          for _ in range(5)]
        seq = [preview(f) for f in range(min(300, nframes - 12),
                                         min(300, nframes - 12) + 5)]
        out = {
            "project": info,
            "cold": cold,
            "warm": warm,
            "random": {**_ms([x["wall_ms"] for x in random_samples]),
                       "backends": sorted({x["backend"] for x in random_samples}),
                       "cache_hits": sum(1 for x in random_samples if x["cache_hit"])},
            "sequential": {**_ms([x["wall_ms"] for x in seq]),
                           "backends": sorted({x["backend"] for x in seq}),
                           "cache_hits": sum(1 for x in seq if x["cache_hit"])},
            "cache_bytes": _cache_bytes(s.shared_cache_dir / "preview_frames"),
            "peak_rss_mb": _peak_rss_mb(),
        }
        report["workloads"][kind] = out
    if args.workload == "both" or args.workload == "s":
        report["caption_burn_1080p"] = _caption_bench()
    report["peak_rss_mb"] = _peak_rss_mb()
    Path(args.out).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

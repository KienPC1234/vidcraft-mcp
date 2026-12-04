"""Wave 9 preview benchmark (real ffmpeg/Pillow, same-host numbers only).

Builds a small factual project (solid-colour clips + crossfades), then measures
cold/warm/sequential/random project-frame evaluation through the real
evaluator. It prints and writes a JSON report with the host, ffmpeg version,
project shape, cache stats and peak RSS. It makes no cross-machine or GPU
claims.

    uv run python bench/bench_wave9_preview.py --width 960 --height 540
"""
from __future__ import annotations

import argparse
import json
import platform
import random
import resource
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from vidcraft.app.assets import get_assets_manifest, ingest_local  # noqa: E402
from vidcraft.app.projects import create_project  # noqa: E402
from vidcraft.domain.models import Clip, Transition  # noqa: E402
from vidcraft.preview.cache import PreviewFrameCache  # noqa: E402
from vidcraft.preview.evaluator import render_project_frame  # noqa: E402
from vidcraft.settings import Settings  # noqa: E402
from vidcraft.storage.store import load_project, save_revision  # noqa: E402

COLORS = ["red", "green", "blue", "yellow", "magenta"]


def _run(cmd: list[str], timeout: int = 120) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                          shell=False)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr[-800:])


def _ffmpeg_version(ffmpeg: str) -> str:
    try:
        return subprocess.run([ffmpeg, "-version"], capture_output=True,
                              text=True, timeout=20, shell=False
                              ).stdout.splitlines()[0]
    except Exception:  # noqa: BLE001
        return "unknown"


def _pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return round(ordered[idx], 2)


def build_project(settings: Settings, work: Path, *, width: int, height: int,
                  fps: int, clips: int, seconds_per_clip: float,
                  xfade: int) -> tuple[object, dict, dict]:
    p = create_project(settings, "wave9_preview_bench", "youtube_landscape")
    p.canvas.width, p.canvas.height = width, height
    p.timebase.fps_num, p.timebase.fps_den = fps, 1
    save_revision(settings, p)
    dur = max(1, int(seconds_per_clip * fps))
    media = work / "media"
    media.mkdir(parents=True, exist_ok=True)
    asset_ids: list[str] = []
    for i in range(clips):
        color = COLORS[i % len(COLORS)]
        path = media / f"clip{i}.mp4"
        _run([settings.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi", "-i",
              f"color=c={color}:size={width}x{height}:rate={fps}:"
              f"duration={seconds_per_clip}", "-c:v", "libx264",
              "-pix_fmt", "yuv420p", "-preset", "ultrafast", str(path)])
        asset_ids.append(ingest_local(settings, p.project_id, path)["asset_id"])
    p = load_project(settings, p.project_id)
    for i, aid in enumerate(asset_ids):
        p.tracks[0].clips.append(Clip(
            id=f"c{i}", asset_id=aid, track_id="V1",
            start_frame=i * dur, duration_frames=dur, src_in=0, src_out=dur))
        if i:
            p.transitions.append(Transition(
                id="transition.crossfade", left_clip_id=f"c{i-1}",
                right_clip_id=f"c{i}", duration_frames=xfade))
    save_revision(settings, p)
    p = load_project(settings, p.project_id)
    assets = {a: settings.project_dir(p.project_id) / "source" / a
              for a in asset_ids}
    meta = get_assets_manifest(settings, p.project_id)
    return p, assets, meta


def measure(settings: Settings, p, assets, meta, cache: PreviewFrameCache,
            frames: list[int], quality: str) -> tuple[list[float], list[bool]]:
    times: list[float] = []
    hits: list[bool] = []
    for frame in frames:
        t0 = time.perf_counter()
        result = render_project_frame(settings, p, assets, meta, frame,
                                      quality=quality, cache=cache)
        times.append(round((time.perf_counter() - t0) * 1000, 2))
        hits.append(bool(result.cache_hit))
    return times, hits


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--width", type=int, default=960)
    ap.add_argument("--height", type=int, default=540)
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--clips", type=int, default=4)
    ap.add_argument("--seconds-per-clip", type=float, default=4.0)
    ap.add_argument("--xfade", type=int, default=12)
    ap.add_argument("--quality", default="standard",
                    choices=["draft", "standard", "full"])
    ap.add_argument("--work", default="")
    ap.add_argument("--out", default="/tmp/vidcraft-wave9-preview-bench.json")
    args = ap.parse_args()

    stamp = time.strftime("%Y%m%d-%H%M%S")
    work = Path(args.work) if args.work else Path(
        f"/tmp/vidcraft-wave9-preview-{stamp}")
    work.mkdir(parents=True, exist_ok=True)
    settings = Settings(data_dir=work / "ws", allowed_roots=(work.resolve(),))
    cache_root = work / "preview-cache"
    shutil.rmtree(cache_root, ignore_errors=True)

    t0 = time.perf_counter()
    p, assets, meta = build_project(
        settings, work, width=args.width, height=args.height, fps=args.fps,
        clips=args.clips, seconds_per_clip=args.seconds_per_clip,
        xfade=args.xfade)
    build_sec = round(time.perf_counter() - t0, 3)
    duration = p.duration_frames()
    rendered = duration - args.xfade * (args.clips - 1)
    cache = PreviewFrameCache(settings, root=cache_root)

    rng = random.Random(9)
    cold_frames = [0, rendered // 5, rendered // 2, max(0, rendered - 1)]
    cold_frames += [rng.randrange(rendered) for _ in range(6)]
    cold_times, cold_hits = measure(settings, p, assets, meta, cache,
                                    cold_frames, args.quality)
    warm_times, warm_hits = measure(settings, p, assets, meta, cache,
                                    cold_frames, args.quality)
    seq_start = max(0, rendered // 3)
    seq_frames = [min(rendered - 1, seq_start + i) for i in range(20)]
    seq_times, seq_hits = measure(settings, p, assets, meta, cache,
                                  seq_frames, args.quality)
    rand_frames = [rng.randrange(rendered) for _ in range(20)]
    rand_times, rand_hits = measure(settings, p, assets, meta, cache,
                                    rand_frames, args.quality)

    stats = cache.stats().model_dump(mode="json")
    report = {
        "wave": "wave9-preview",
        "timestamp": stamp,
        "host": {
            "platform": platform.platform(),
            "python": sys.version.split()[0],
            "cpu_count": __import__("os").cpu_count(),
            "ffmpeg": _ffmpeg_version(settings.ffmpeg_bin),
            "peak_rss_mb": round(resource.getrusage(
                resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1),
        },
        "project": {
            "canvas": [args.width, args.height], "fps": args.fps,
            "clips": args.clips, "authored_frames": duration,
            "rendered_frames": rendered, "xfade_frames": args.xfade,
            "quality": args.quality, "build_sec": build_sec,
        },
        "cold_seek": {"frames": cold_frames, "ms": cold_times,
                      "median_ms": round(statistics.median(cold_times), 2),
                      "p95_ms": _pct(cold_times, 0.95),
                      "cache_hits": sum(cold_hits)},
        "warm_seek": {"ms": warm_times,
                      "median_ms": round(statistics.median(warm_times), 2),
                      "p95_ms": _pct(warm_times, 0.95),
                      "cache_hits": sum(warm_hits)},
        "sequential_scrub": {"frames": seq_frames, "ms": seq_times,
                             "median_ms": round(statistics.median(seq_times), 2),
                             "p95_ms": _pct(seq_times, 0.95),
                             "cache_hits": sum(seq_hits)},
        "random_scrub": {"frames": rand_frames, "ms": rand_times,
                         "median_ms": round(statistics.median(rand_times), 2),
                         "p95_ms": _pct(rand_times, 0.95),
                         "cache_hits": sum(rand_hits)},
        "cache": stats,
        "work_dir": str(work),
        "notes": ["same-host measurement; no GPU/4K/cross-platform claim",
                  "frame_index is the rendered/output clock"],
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False),
                   encoding="utf-8")
    print(json.dumps({k: report[k] for k in (
        "project", "cold_seek", "warm_seek", "sequential_scrub",
        "random_scrub", "cache")}, indent=2, ensure_ascii=False))
    print(f"\nreport: {out}\nwork:   {work}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

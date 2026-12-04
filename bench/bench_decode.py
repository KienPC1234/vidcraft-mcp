"""Wave 8 decoder benchmark: per-frame capture vs pooled reusable decoder.

Usage:
    uv run python bench/bench_decode.py [--out report.json]

Measures the same 1080p fixture with:
  * naive   — open + seek + read + release per frame (the pre-Wave-8 path)
  * pooled  — SourceDecoder sequential reads (one capture, read only)
  * random  — SourceDecoder out-of-order reads (explicit seeks)

Numbers are only comparable on the same host/binary; they are not portable
performance claims. CUDA/GPU is never involved.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from vidcraft.render import executor_v2_video as v2v  # noqa: E402
from vidcraft.settings import Settings  # noqa: E402

W, H = 1920, 1080
FRAMES = 300


def _fixture(path: Path, s: Settings) -> Path:
    import subprocess

    subprocess.run(
        [s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi", "-i",
         f"testsrc2=size={W}x{H}:rate=30:duration={FRAMES / 30:.3f}",
         "-g", "30", "-pix_fmt", "yuv420p", "-c:v", "libx264",
         "-preset", "ultrafast", str(path)],
        check=True, capture_output=True, shell=False, timeout=300)
    return path


def _naive(path: Path, indices: list[int]) -> float:
    """Pre-Wave-8 behaviour: a fresh capture per frame, frame-index seek."""
    import cv2

    started = time.perf_counter()
    for index in indices:
        cap = cv2.VideoCapture(str(path))
        try:
            cap.set(cv2.CAP_PROP_POS_FRAMES, index)
            ok, frame = cap.read()
            if not ok:
                raise RuntimeError(f"naive decode failed at {index}")
            cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        finally:
            cap.release()
    return time.perf_counter() - started


def _pooled(path: Path, indices: list[int]) -> float:
    decoder = v2v.SourceDecoder(path, cache_size=0)
    started = time.perf_counter()
    try:
        for index in indices:
            decoder.read(index)
    finally:
        decoder.close()
    return time.perf_counter() - started


def _pooled_cached(path: Path, indices: list[int]) -> float:
    decoder = v2v.SourceDecoder(path, cache_size=8)
    started = time.perf_counter()
    try:
        for index in indices:
            decoder.read(index)
    finally:
        decoder.close()
    return time.perf_counter() - started


def _peak_rss_mb() -> float:
    import resource

    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--frames", type=int, default=FRAMES)
    args = parser.parse_args()
    frames = max(30, args.frames)

    with tempfile.TemporaryDirectory(prefix="vidcraft-bench-decode-") as tmp:
        s = Settings(data_dir=Path(tmp) / "ws")
        video = _fixture(Path(tmp) / "clip1080.mp4", s)
        sequential = list(range(frames))
        random_order = [(i * 37) % frames for i in range(min(frames, 120))]
        random_order += list(reversed(sequential[: min(frames, 120)]))

        runs = []
        for name, fn, indices in (
            ("naive_per_frame_open", _naive, sequential),
            ("pooled_sequential", _pooled, sequential),
            ("pooled_random_reverse", _pooled, random_order),
            ("pooled_sequential_cached8", _pooled_cached, sequential),
        ):
            timings = []
            for _ in range(2):
                v2v.clear_decoder_cache()
                timings.append(fn(video, indices))
            best = min(timings)
            runs.append({
                "mode": name,
                "frames": len(indices),
                "seconds": round(best, 4),
                "fps": round(len(indices) / best, 2) if best > 0 else None,
                "all_runs": [round(t, 4) for t in timings],
            })
            print(f"{name:28s} {len(indices):5d} frames  "
                  f"{best:7.3f}s  {len(indices) / best:7.2f} fps")

    report = {
        "host": "same-machine comparison only (not portable)",
        "canvas": [W, H],
        "source": f"testsrc2 30 fps, {frames} decoded frames",
        "peak_rss_mb": round(_peak_rss_mb(), 1),
        "runs": runs,
    }
    speedup = next(r for r in runs if r["mode"] == "pooled_sequential")["seconds"]
    naive = next(r for r in runs if r["mode"] == "naive_per_frame_open")["seconds"]
    report["pooled_vs_naive_speedup"] = round(naive / speedup, 2) if speedup else None
    print(f"\npooled sequential is {report['pooled_vs_naive_speedup']}x "
          f"the per-frame-open path")
    print(f"peak RSS: {report['peak_rss_mb']} MiB")
    if args.out is not None:
        args.out.write_text(json.dumps(report, indent=2) + "\n",
                            encoding="utf-8")
        print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

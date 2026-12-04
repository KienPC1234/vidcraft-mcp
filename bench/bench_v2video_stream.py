"""Wave 8 streaming render benchmark: peak RSS vs timeline length (1080p).

Usage:
    uv run python bench/bench_v2video_stream.py [--out report.json]

Each duration renders in its own subprocess so ``ru_maxrss`` starts clean.
Reports wall time, peak RSS and output frame count for the same canvas and
source kind. Same-machine comparisons only; not a portable performance claim.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

_SCRIPT = r"""
import json, resource, sys, time
from pathlib import Path
sys.path.insert(0, r"{src}")
from vidcraft.render import executor_v2_video as v2v
from vidcraft.settings import Settings

frames = int(sys.argv[1])
out = Path(sys.argv[2])
s = Settings(data_dir=out.parent / "ws")
spec = v2v.VideoSliceSpec(
    width=1920, height=1080, fps_num=30, fps_den=1,
    sources=[v2v.SliceSource(kind="color", duration_frames=frames,
                             params={{"color": "#20354A"}})])
started = time.perf_counter()
v2v.render_slice(spec, out, settings=s)
elapsed = time.perf_counter() - started
print(json.dumps({{
    "frames": frames,
    "seconds": elapsed,
    "fps": frames / elapsed,
    "peak_rss_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0,
    "bytes": out.stat().st_size,
}}))
"""


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--durations", default="10,30,60")
    args = parser.parse_args()
    durations = [float(part) for part in args.durations.split(",") if part]
    script = _SCRIPT.format(src=str(REPO / "src"))
    runs = []
    with tempfile.TemporaryDirectory(prefix="vidcraft-bench-stream-") as tmp:
        root = Path(tmp)
        for seconds in durations:
            frames = int(round(seconds * 30))
            out = root / f"render_{frames}.mp4"
            started = time.perf_counter()
            proc = subprocess.run(
                [sys.executable, "-c", script, str(frames), str(out)],
                capture_output=True, text=True, timeout=3600, shell=False,
                cwd=str(REPO),
                env={**os.environ,
                     "VIDCRAFT_WORKSPACE": str(root / "ws")})
            wall = time.perf_counter() - started
            if proc.returncode != 0:
                print(proc.stderr[-2000:], file=sys.stderr)
                return 1
            payload = json.loads(proc.stdout.strip().splitlines()[-1])
            payload["wall_seconds_including_startup"] = round(wall, 3)
            runs.append(payload)
            print(f"{seconds:5.1f}s ({frames:5d} frames)  "
                  f"render {payload['seconds']:7.2f}s  "
                  f"peak RSS {payload['peak_rss_mb']:7.1f} MiB  "
                  f"out {payload['bytes'] / 1e6:6.1f} MB")
    report = {
        "host": "same-machine comparison only (not portable)",
        "canvas": [1920, 1080],
        "source": "solid colour (compose+encode path)",
        "runs": runs,
    }
    if args.out is not None:
        args.out.write_text(json.dumps(report, indent=2) + "\n",
                            encoding="utf-8")
        print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

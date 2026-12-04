"""GTCRN blockwise enhancement benchmark: time, RTF and peak RSS by length.

Usage:
    uv run python bench/bench_gtcrn_stream.py [--durations 10,60,300]

Each duration runs in its own subprocess so peak RSS starts clean. Input is a
deterministic speech-like tone+noise mix at 16 kHz; this measures the inference
and reconstruction path, not perceptual quality (see bench_audio_clean.py for
SI-SNR). Same-machine comparisons only.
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
import numpy as np
sys.path.insert(0, r"{src}")
from vidcraft.render import audio_clean_gtcrn as gt

seconds = float(sys.argv[1])
block = int(sys.argv[2])
n = int(16000 * seconds)
t = np.arange(n, dtype=np.float32) / 16000.0
# deterministic non-stationary mix: harmonics + amplitude-modulated noise
x = (0.08 * np.sin(2 * np.pi * 180 * t)
     + 0.04 * np.sin(2 * np.pi * 360 * t)
     + 0.02 * np.sin(2 * np.pi * 720 * t))
rng = np.random.default_rng(5)
x = (x + 0.03 * rng.standard_normal(n) * (0.5 + 0.5 * np.sin(2 * np.pi * 3 * t))
     ).astype(np.float32)
started = time.perf_counter()
out = gt.enhance(x, block_frames=block)
elapsed = time.perf_counter() - started
print(json.dumps({{
    "seconds": seconds,
    "block_frames": block,
    "samples": int(out.size),
    "exact_length": bool(out.size == n),
    "elapsed_sec": elapsed,
    "rtf": elapsed / seconds if seconds > 0 else None,
    "peak_rss_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0,
    "output_rms": float(np.sqrt(np.mean(out.astype(np.float64) ** 2))),
}}))
"""


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--durations", default="10,60,300")
    parser.add_argument("--block-frames", type=int, default=2048)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()
    durations = [float(p) for p in args.durations.split(",") if p]
    script = _SCRIPT.format(src=str(REPO / "src"))
    runs = []
    with tempfile.TemporaryDirectory(prefix="vidcraft-bench-gtcrn-") as tmp:
        for seconds in durations:
            started = time.perf_counter()
            proc = subprocess.run(
                [sys.executable, "-c", script, str(seconds),
                 str(args.block_frames)],
                capture_output=True, text=True, timeout=7200, shell=False,
                cwd=str(REPO),
                env={**os.environ,
                     "VIDCRAFT_WORKSPACE": str(Path(tmp) / "ws")})
            wall = time.perf_counter() - started
            if proc.returncode != 0:
                print(proc.stderr[-2000:], file=sys.stderr)
                return 1
            payload = json.loads(proc.stdout.strip().splitlines()[-1])
            payload["wall_seconds_including_startup"] = round(wall, 3)
            runs.append(payload)
            print(f"{seconds:6.0f}s audio  {payload['elapsed_sec']:7.2f}s "
                  f"RTF {payload['rtf']:.3f}  peak RSS "
                  f"{payload['peak_rss_mb']:7.1f} MiB  len "
                  f"{payload['samples']} exact={payload['exact_length']}")
    report = {
        "host": "same-machine comparison only (not portable)",
        "model": "gtcrn.onnx (bundled)",
        "block_frames": args.block_frames,
        "input": "deterministic tonal speech proxy + AM noise",
        "runs": runs,
    }
    if args.out is not None:
        args.out.write_text(json.dumps(report, indent=2) + "\n",
                            encoding="utf-8")
        print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

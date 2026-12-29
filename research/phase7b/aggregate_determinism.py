#!/usr/bin/env python3
"""Aggregate Phase 7B.1 HyperFrames repeatability results into JSON + CSV."""
from __future__ import annotations

import csv
import json
import re
import subprocess
from pathlib import Path

EVID = Path("/data/phase7b-evidence/hyperframes")
DET = EVID / "determinism"
RUNS = EVID / "variants" / "runs"
REP = EVID / "repeat5"

GROUPS: list[tuple[str, str, str, list[Path]]] = [
    # label, workload, config, files
    ("W2 w4 default (hardware GPU)", "W2", "workers=4, default raster", [DET / "W2_w4_default/run1.mp4", DET / "W2_w4_default/run2.mp4"]),
    ("W2 w4 software", "W2", "workers=4, --no-browser-gpu", [DET / "W2_w4_swrast/run1.mp4", DET / "W2_w4_swrast/run2.mp4"]),
    ("W2 w1 software", "W2", "workers=1, --no-browser-gpu", [DET / "W2_w1_swrast/run1.mp4", DET / "W2_w1_swrast/run2.mp4"]),
    ("W2 w4 software png-src", "W2", "workers=4, software, --video-frame-format png", [DET / "W2_w4_swrast_png/run1.mp4", DET / "W2_w4_swrast_png/run2.mp4"]),
    ("W2 video-only variant", "W2-video-only", "workers=4, software, captions removed", [RUNS / "W2_videoonly_1.mp4", RUNS / "W2_videoonly_2.mp4"]),
    ("W2 captions-only variant (no video)", "W2-captions-only", "workers=4, software", [RUNS / "W2_novideo_1.mp4", RUNS / "W2_novideo_2.mp4"]),
    ("W2 static captions", "W2-static", "workers=4, software, no tween", [RUNS / "W2_static_f_1.mp4", RUNS / "W2_static_f_2.mp4"]),
    ("W2 animated scale, no text-shadow", "W2-noshadow", "workers=4, software", [RUNS / "W2_noshadow_f_1.mp4", RUNS / "W2_noshadow_f_2.mp4"]),
    ("W2 animated opacity+y (no scale), software", "W2-noscale", "workers=4, software", [REP / "W2_noscale_swrast_1.mp4", REP / "W2_noscale_swrast_2.mp4", REP / "W2_noscale_swrast_3.mp4"]),
    ("W2 animated opacity+y (no scale), hardware GPU", "W2-noscale", "workers=4, default raster", [REP / "W2_noscale_gpu_1.mp4", REP / "W2_noscale_gpu_2.mp4", REP / "W2_noscale_gpu_3.mp4"]),
    ("W2 static scale(0.97) text", "W2-static-scale", "workers=4, software, 7-8 s slice", [RUNS / "W2_static_scale097_1.mp4", RUNS / "W2_static_scale097_2.mp4", RUNS / "W2_static_scale097_3.mp4"]),
    ("W7 w1 default (hardware GPU)", "W7", "workers=1, default raster", [DET / "W7_w1_default/run1.mp4", DET / "W7_w1_default/run2.mp4"]),
    ("W7 w4 software", "W7", "workers=4, --no-browser-gpu", [REP / f"W7_swrast_{i}.mp4" for i in range(1, 6)]),
    ("W7 w1 software", "W7", "workers=1, --no-browser-gpu", [DET / "W7_w1_swrast/run1.mp4", DET / "W7_w1_swrast/run2.mp4"]),
]


def compare(a: Path, b: Path) -> dict:
    out: dict = {}
    p = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", str(a), "-i", str(b), "-filter_complex",
         "[0:v]format=gbrp[x];[1:v]format=gbrp[y];[x][y]psnr", "-f", "null", "-"],
        capture_output=True, text=True,
    )
    m = re.search(r"average:(\S+) min:(\S+) max:(\S+)", p.stderr)
    out["psnr_avg"] = None if not m or m.group(1) == "inf" else float(m.group(1))
    out["psnr_min"] = None if not m or m.group(2) == "inf" else float(m.group(2))
    s = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", str(a), "-i", str(b), "-filter_complex",
         "[0:v]format=gbrp[x];[1:v]format=gbrp[y];[x][y]ssim", "-f", "null", "-"],
        capture_output=True, text=True,
    )
    m = re.search(r"All:(\S+)", s.stderr)
    out["ssim"] = float(m.group(1)) if m else None
    out["frame_hashes_a"] = frame_hashes(a)
    out["frame_hashes_b"] = frame_hashes(b)
    out["frames"] = len(out["frame_hashes_a"])
    return out


def frame_hashes(path: Path) -> list[str]:
    fm = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v", "-f", "framemd5", "-"],
        capture_output=True, text=True,
    )
    return [ln.split(",")[-1].strip() for ln in fm.stdout.splitlines() if not ln.startswith("#")]


def main() -> None:
    rows = []
    for label, workload, config, files in GROUPS:
        files = [f for f in files if f.exists()]
        if len(files) < 2:
            print("missing files for", label, [str(f) for f in files])
            continue
        base = compare(files[0], files[1])
        hashes0 = base["frame_hashes_a"]
        # frame-level diff across all files against first
        all_digest = set()
        max_diff = 0
        for f in files:
            h = frame_hashes(f)
            all_digest.add(tuple(h))
            max_diff = max(max_diff, sum(1 for x, y in zip(h, hashes0) if x != y))
        row = {
            "label": label, "workload": workload, "config": config, "repeats": len(files),
            "frames": base["frames"], "differing_frames": max_diff,
            "psnr_min_db": base["psnr_min"], "psnr_avg_db": base["psnr_avg"],
            "ssim": base["ssim"], "all_repeats_identical": len(all_digest) == 1,
        }
        rows.append(row)
    (EVID / "determinism_summary.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    with (EVID / "determinism_summary.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    for r in rows:
        print(r)


if __name__ == "__main__":
    main()

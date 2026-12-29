#!/usr/bin/env python3
"""Phase 7B.1 HyperFrames repeatability experiments.

Isolated research script (not imported by production code). Renders a Phase 7A
workload several times with a given configuration, then compares decoded
frames and raw pre-encode captures.

Example:
  python research/phase7b/hyperframes_experiment.py --workload W7 \
      --config w4_default --repeats 2 --out /data/phase7b-evidence/hyperframes/determinism
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

PHASE7A = Path("/data/phase7a-evaluation")
HF = PHASE7A / "hyperframes" / "node_modules" / ".bin" / "hyperframes"
BROWSER = (
    "/home/kien/.cache/ms-playwright/chromium_headless_shell-1260/"
    "chrome-headless-shell-linux64/chrome-headless-shell"
)
WORKLOADS = PHASE7A / "alternative" / "hyperframes" / "workloads"

# Named configurations: extra CLI flags appended to `hyperframes render`.
CONFIGS: dict[str, list[str]] = {
    "w4_default": ["--workers", "4"],
    "w1_default": ["--workers", "1"],
    "w4_swrast": ["--workers", "4", "--no-browser-gpu"],
    "w1_swrast": ["--workers", "1", "--no-browser-gpu"],
    "w1_swrast_png": ["--workers", "1", "--no-browser-gpu", "--video-frame-format", "png"],
    "w4_swrast_png": ["--workers", "4", "--no-browser-gpu", "--video-frame-format", "png"],
    "w1_swrast_lossless_png": [
        "--workers", "1", "--no-browser-gpu", "--video-frame-format", "png", "--crf", "0",
    ],
}


def env() -> dict[str, str]:
    e = dict(os.environ)
    e.update({
        "HYPERFRAMES_NO_TELEMETRY": "1",
        "HYPERFRAMES_BROWSER_PATH": BROWSER,
        "TZ": "UTC",
        "LANG": "C.UTF-8",
    })
    return e


def run(cmd: list[str], log: Path, timeout: int = 1800) -> dict:
    start = time.monotonic()
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env(), timeout=timeout)
    wall = round(time.monotonic() - start, 3)
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(proc.stdout + "\n---STDERR---\n" + proc.stderr, encoding="utf-8")
    return {"cmd": cmd, "exit_code": proc.returncode, "wall_s": wall, "log": str(log)}


def render(workload: str, config: str, out_mp4: Path, log: Path) -> dict:
    cmd = [str(HF), "render", str(WORKLOADS / workload), "-o", str(out_mp4), "--fps", "30", *CONFIGS[config]]
    return run(cmd, log)


def decoded_frames(path: Path, tmp: Path) -> list[bytes]:
    """Decode every frame to raw RGB24 via ffmpeg."""
    raw = tmp / (path.stem + ".rgb")
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(path), "-f", "rawvideo", "-pix_fmt", "rgb24", str(raw)],
        check=True,
    )
    data = raw.read_bytes()
    size = 1920 * 1080 * 3 if "W2" not in path.name else 1080 * 1920 * 3
    # Infer frame size from the probe instead of hardcoding.
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout.strip().split(",")
    w, h = int(probe[0]), int(probe[1])
    frame_bytes = w * h * 3
    frames = [data[i:i + frame_bytes] for i in range(0, len(data), frame_bytes)]
    raw.unlink()
    return frames


def frame_hash(frame: bytes) -> str:
    return hashlib.sha256(frame).hexdigest()


def compare(path_a: Path, path_b: Path, tmp: Path) -> dict:
    """Per-frame decoded comparison in RGB using ffmpeg psnr/ssim stats."""
    tmp.mkdir(parents=True, exist_ok=True)
    psnr_log = tmp / "psnr.log"
    ssim_log = tmp / "ssim.log"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(path_a), "-i", str(path_b), "-filter_complex",
         f"[0:v]format=gbrp[a];[1:v]format=gbrp[b];[a][b]psnr=stats_file={psnr_log}",
         "-f", "null", "-"], check=True,
    )
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(path_a), "-i", str(path_b), "-filter_complex",
         f"[0:v]format=gbrp[a];[1:v]format=gbrp[b];[a][b]ssim=stats_file={ssim_log}",
         "-f", "null", "-"], check=True,
    )
    psnrs: list[float] = []
    for line in psnr_log.read_text().splitlines():
        m = re.search(r"psnr_avg:(\S+)", line)
        if m:
            psnrs.append(float("inf") if m.group(1) == "inf" else float(m.group(1)))
    ssims: list[float] = []
    for line in ssim_log.read_text().splitlines():
        m = re.search(r"All:(\S+)", line)
        if m:
            ssims.append(float(m.group(1)))
    finite = [p for p in psnrs if p != float("inf")]
    differing = [i + 1 for i, p in enumerate(psnrs) if p != float("inf")]
    return {
        "total_frames": len(psnrs),
        "differing_frames": len(differing),
        "first_diff_frame": differing[0] if differing else None,
        "psnr_min_db": min(finite) if finite else None,
        "psnr_mean_finite_db": round(sum(finite) / len(finite), 3) if finite else None,
        "ssim_min": min(ssims) if ssims else None,
        "ssim_mean": round(sum(ssims) / len(ssims), 6) if ssims else None,
    }


def frame_digests(path: Path, tmp: Path) -> dict:
    frames = decoded_frames(path, tmp)
    return {
        "frame_count": len(frames),
        "digests": [frame_hash(f) for f in frames],
        "all_frame_sha256": hashlib.sha256(b"".join(frames)).hexdigest(),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workload", required=True)
    ap.add_argument("--config", required=True, choices=sorted(CONFIGS))
    ap.add_argument("--repeats", type=int, default=2)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--skip-render", action="store_true")
    args = ap.parse_args()

    out_dir: Path = args.out / f"{args.workload}_{args.config}"
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp = out_dir / "_tmp"
    tmp.mkdir(exist_ok=True)
    result: dict = {
        "workload": args.workload, "config": args.config, "flags": CONFIGS[args.config],
        "hyperframes": subprocess.run([str(HF), "--version"], capture_output=True, text=True).stdout.strip(),
        "browser": BROWSER, "ffmpeg": subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True).stdout.splitlines()[0],
        "runs": [],
    }
    for i in range(1, args.repeats + 1):
        mp4 = out_dir / f"run{i}.mp4"
        log = out_dir / f"run{i}.log"
        if not (args.skip_render and mp4.exists()):
            r = render(args.workload, args.config, mp4, log)
            r["output"] = str(mp4)
            r["size_bytes"] = mp4.stat().st_size if mp4.exists() else None
        else:
            r = {"output": str(mp4), "cached": True}
        result["runs"].append(r)
        print(args.workload, args.config, f"run{i}", r.get("wall_s"), r.get("exit_code"), flush=True)
        if r.get("exit_code") not in (0, None):
            print((log.read_text()[-1500:]), flush=True)
            break

    ok = [Path(r["output"]) for r in result["runs"] if Path(r["output"]).exists()]
    if len(ok) >= 2:
        digests = [frame_digests(p, tmp) for p in ok]
        result["frame_digests"] = [
            {"path": str(p), "frame_count": d["frame_count"], "all_frame_sha256": d["all_frame_sha256"]}
            for p, d in zip(ok, digests)
        ]
        result["all_frames_identical"] = len({d["all_frame_sha256"] for d in digests}) == 1
        result["frame_level_identical"] = all(
            a["digests"] == digests[0]["digests"] for a in digests
        )
        result["pairwise"] = []
        for j in range(1, len(ok)):
            c = compare(ok[0], ok[j], tmp / f"cmp{j}")
            result["pairwise"].append({"a": str(ok[0]), "b": str(ok[j]), **c})
    shutil.rmtree(tmp, ignore_errors=True)
    (out_dir / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k not in ("runs", "frame_digests")}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

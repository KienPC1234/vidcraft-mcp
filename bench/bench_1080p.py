"""Reproducible 1080p software-x264 benchmark (Wave 8 Batch D).

Generates real footage with ffmpeg lavfi, then runs the production path —
``render_project`` preview (crf 30 / veryfast, the MCP preview knobs),
``storyboard`` contact sheet, ``render_project`` export (crf 18 / medium,
the MCP export knobs) — at 1920x1080 software libx264. Records wall-time
per step, peak RSS, output sizes, and ffprobe facts (dims/fps/duration/
codec/decodability) into a JSON report. The report defaults under the system temp directory
(never the repo).

Usage::

    uv run python bench/bench_1080p.py [--seconds 5] [--out report.json]
    uv run python bench/bench_1080p.py --seconds 1 --width 320 \\
        --height 180 --fps 10 --out small.json   # CI-sized subset

Same-hardware + same-fixture comparisons only — numbers are not portable
claims, and no GPU/4K numbers are quoted anywhere. Reproducibility means
identical dims/fps/duration/frame-count across runs with the same flags
(x264 uses threads, so bytes are not hashed or compared).
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bench_expansion import _peak_rss_mb  # noqa: E402
from vidcraft.domain.models import (  # noqa: E402
    Canvas,
    Clip,
    Project,
    Timebase,
    Track,
    Transition,
)
from vidcraft.media import probe as _probe  # noqa: E402
from vidcraft.render import ffmpeg_backend as v1  # noqa: E402
from vidcraft.settings import Settings  # noqa: E402


def _ffmpeg_version(s: Settings) -> str:
    proc = subprocess.run(
        [s.ffmpeg_bin, "-version"], capture_output=True, text=True,
        timeout=30, shell=False)
    first = (proc.stdout or "").splitlines()
    return first[0].strip() if first else "ffmpeg (version unknown)"


def _cpu_model() -> str:
    try:
        text = Path("/proc/cpuinfo").read_text(encoding="utf-8")
    except OSError:
        return platform.processor() or "unknown"
    for line in text.splitlines():
        if line.startswith("model name"):
            return line.split(":", 1)[1].strip()
    return platform.processor() or "unknown"


def _lavfi(s: Settings, source: str, out: Path, width: int, height: int,
           fps: int, seconds: float) -> list[str]:
    cmd = [
        s.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i",
        f"{source}=s={width}x{height}:r={fps}:d={seconds}",
        "-frames:v", str(max(1, round(seconds * fps))),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
        str(out),
    ]
    subprocess.run(cmd, capture_output=True, text=True, timeout=300,
                   shell=False, check=True)
    return cmd


def _stream_facts(s: Settings, path: Path) -> dict:
    """codec_name + pix_fmt straight from ffprobe (never guessed)."""
    proc = subprocess.run(
        [s.ffprobe, "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=codec_name,pix_fmt",
         "-of", "json", str(path)],
        capture_output=True, text=True, timeout=30, shell=False)
    try:
        streams = json.loads(proc.stdout or "{}").get("streams", [])
    except ValueError:
        streams = []
    first = streams[0] if streams else {}
    return {"video_codec": first.get("codec_name"),
            "pix_fmt": first.get("pix_fmt")}


def _decode_check(s: Settings, path: Path) -> tuple[bool, int]:
    """Decode once and count frames via FFmpeg's machine-readable progress."""
    proc = subprocess.run(
        [s.ffmpeg_bin, "-v", "error", "-xerror", "-progress", "pipe:1",
         "-i", str(path), "-map", "0:v:0", "-f", "null", "-"],
        capture_output=True, text=True, timeout=600, shell=False)
    frames = [int(line.partition("=")[2].strip()) for line in proc.stdout.splitlines()
              if line.startswith("frame=")]
    return proc.returncode == 0 and bool(frames and frames[-1]), frames[-1] if frames else 0


def main() -> dict:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=5.0)
    ap.add_argument("--width", type=int, default=1920)
    ap.add_argument("--height", type=int, default=1080)
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    seconds = float(args.seconds)
    width, height, fps = int(args.width), int(args.height), int(args.fps)
    if seconds <= 0 or width <= 0 or height <= 0 or fps <= 0:
        raise SystemExit("seconds/width/height/fps must be positive")
    total = max(2, round(seconds * fps))
    half = total // 2
    d = max(1, min(30, total // 10))
    if half <= d:
        raise SystemExit(
            f"too short for an xfade fold: sides {half}f vs overlap {d}f")

    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    work_root = Path(os.environ.get("VIDCRAFT_BENCH_DIR") or tempfile.gettempdir()).resolve()
    work_root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=f"vidcraft-bench-1080p-{stamp}-", dir=work_root))
    out_path = Path(args.out) if args.out else work / "report.json"
    s = Settings(data_dir=work / "ws")

    report: dict = {
        "benchmark": "bench_1080p",
        "hardware": {
            "ffmpeg": _ffmpeg_version(s),
            "platform": platform.platform(),
            "cpu_model": _cpu_model(),
            "cpu_count": os.cpu_count(),
        },
        "params": {"seconds": seconds, "width": width, "height": height,
                   "fps": fps, "frames": total, "xfade": d,
                   "preview": {"crf": 30, "preset": "veryfast"},
                   "export": {"crf": 18, "preset": "medium"},
                   "codec": "libx264 (software)", "pix_fmt": "yuv420p"},
        "commands": [],
        "steps_s": {},
        "outputs": {},
    }

    t0 = time.perf_counter()
    a_mp4 = work / "a.mp4"
    report["commands"].append(_lavfi(
        s, "testsrc2", a_mp4, width, height, fps, total / fps))
    b_mp4 = work / "b.mp4"
    report["commands"].append(_lavfi(
        s, "smptebars", b_mp4, width, height, fps, total / fps))
    report["steps_s"]["lavfi_generate"] = round(time.perf_counter() - t0, 3)

    project = Project(
        project_id="bench1080",
        timebase=Timebase(fps_num=fps, fps_den=1),
        canvas=Canvas(width=width, height=height),
        tracks=[Track(id="V1", type="video", clips=[
            Clip(id="A", asset_id="a", track_id="V1",
                 start_frame=0, duration_frames=half,
                 src_in=0, src_out=half),
            Clip(id="B", asset_id="b", track_id="V1",
                 start_frame=half, duration_frames=total - half,
                 src_in=0, src_out=total - half),
        ])],
        transitions=[Transition(id="transition.crossfade",
                                left_clip_id="A",
                                right_clip_id="B", duration_frames=d)],
    )
    assets = {"a": a_mp4, "b": b_mp4}
    meta = {k: {"kind": "video", "fps_num": fps, "fps_den": 1}
            for k in assets}

    t0 = time.perf_counter()
    preview = work / "preview.mp4"
    v1.render_project(s, project, assets, preview,
                      crf=30, preset="veryfast", asset_meta=meta)
    report["steps_s"]["preview"] = round(time.perf_counter() - t0, 3)

    t0 = time.perf_counter()
    sheet = work / "storyboard.jpg"
    v1.storyboard(s, preview, sheet, n=6)
    report["steps_s"]["storyboard"] = round(time.perf_counter() - t0, 3)

    t0 = time.perf_counter()
    export = work / "export.mp4"
    v1.render_project(s, project, assets, export,
                      crf=18, preset="medium", asset_meta=meta)
    report["steps_s"]["export"] = round(time.perf_counter() - t0, 3)

    for name, path in (("preview", preview), ("export", export),
                       ("storyboard", sheet)):
        info = _probe.probe(s, path) if name != "storyboard" else {}
        facts: dict = {"bytes": path.stat().st_size}
        if info:
            facts.update({
                "width": info.get("width"), "height": info.get("height"),
                "fps": info.get("fps"),
                "duration_s": info.get("duration"),
                "has_audio": info.get("has_audio"),
            })
            facts.update(_stream_facts(s, path))
            decodable, frames = _decode_check(s, path)
            facts["decodable"] = decodable
            facts["decoded_frames"] = frames
        report["outputs"][name] = facts

    # Expected authored duration minus the folded xfade overlap.
    report["outputs"]["expected_export_s"] = round((total - d) / fps, 4)
    rss, source = _peak_rss_mb()
    report["peak_rss_mb"] = round(rss, 1)
    report["rss_source"] = source
    report["work_dir"] = str(work)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    report["report"] = str(out_path)
    return report


if __name__ == "__main__":
    print(json.dumps(main(), indent=2))

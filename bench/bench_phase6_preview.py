"""Phase 6A preview benchmark: captions, overlays and cache scaling.

Builds one deterministic 1080p/30fps V2-slice project with three footage cuts,
an RGBA image overlay and Vietnamese captions, then measures MCP preview
latency (cold first frame, sequential and random seeks, warm cache) and the
``PreviewFrameCache.put`` cost as the on-disk cache grows.

    uv run python bench/bench_phase6_preview.py --out /tmp/phase6-preview.json

Same-host numbers only; no GPU claim. Frame indices are rendered output frames.
"""
from __future__ import annotations

import argparse
import io
import json
import platform
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from PIL import Image  # noqa: E402

from vidcraft.app.assets import ingest_local  # noqa: E402
from vidcraft.app.projects import create_project  # noqa: E402
from vidcraft.mcp import server  # noqa: E402
from vidcraft.mcp.contracts import PatchIn, PreviewIn  # noqa: E402
from vidcraft.preview.cache import CACHE_VERSION, PreviewFrameCache  # noqa: E402
from vidcraft.preview.contracts import FrameCacheEntry  # noqa: E402
from vidcraft.settings import Settings  # noqa: E402


def _run(cmd: list[str], timeout: int = 180) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr[-800:])


def _peak_rss_mb() -> float:
    try:
        import resource
    except ImportError:  # Windows
        return 0.0
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1)


def _ms(values: list[float]) -> dict[str, float]:
    if not values:
        return {"n": 0}
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, -(-95 * len(ordered) // 100) - 1))
    return {"n": len(ordered), "median_ms": round(statistics.median(ordered), 2),
            "p95_ms": round(ordered[idx], 2)}


def _cache_put_bench(root: Path, sizes=(0, 500, 1000, 2000, 4100)) -> dict:
    cache = PreviewFrameCache(None, root=root, max_entries=4000,
                              max_bytes=8 * 1024 * 1024 * 1024)  # type: ignore[arg-type]
    buf = io.BytesIO()
    Image.new("RGB", (64, 36), (10, 20, 30)).save(buf, format="PNG")
    png = buf.getvalue()
    import hashlib

    sha = hashlib.sha256(png).hexdigest()
    out: dict[str, dict] = {}
    n = 0
    for target in sizes:
        while n < target:
            key = f"seed{n:05d}"
            (root / f"{key}.png").write_bytes(png)
            entry = FrameCacheEntry(
                key=key, project_id="p", revision=1, frame_index=n,
                quality="standard", width=64, height=36,
                render_backend="v2-slice", content_signature="sig",
                png_sha256=sha, bytes=len(png), created_at=1000.0 + n)
            (root / f"{key}.json").write_text(json.dumps({
                "cache_version": CACHE_VERSION,
                "entry": entry.model_dump(mode="json")}), encoding="utf-8")
            n += 1
        samples = []
        for i in range(3):
            t0 = time.perf_counter()
            cache.put(f"probe_{target}_{i}", png, project_id="p", revision=2,
                      frame_index=i, quality="standard",
                      render_backend="v2-slice", content_signature="sig",
                      width=64, height=36)
            samples.append((time.perf_counter() - t0) * 1000)
        out[str(target)] = _ms(samples)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", default="")
    ap.add_argument("--out", default=str(Path(tempfile.gettempdir()) / "phase6-preview-bench.json"))
    args = ap.parse_args()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    work = (Path(args.work) if args.work
            else Path(tempfile.gettempdir()) / f"vidcraft-phase6-bench-{stamp}")
    work = work.expanduser().resolve()
    marker = work / ".phase6-bench"
    if work.exists():
        if not marker.is_file():
            raise SystemExit(f"refusing to clear {work}: not a Phase 6 benchmark directory "
                             "(missing .phase6-bench marker)")
        shutil.rmtree(work)
    work.mkdir(parents=True)
    marker.write_text("phase6 bench workspace\n", encoding="utf-8")
    s = Settings(data_dir=work / "ws", allowed_roots=(work.resolve(),))
    server.SETTINGS = s
    from vidcraft.preview.service import reset_services

    reset_services()
    media = work / "media"
    media.mkdir()
    for i, src in enumerate(("testsrc2", "smptehdbars", "rgbtestsrc")):
        _run([s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi", "-i",
              f"{src}=size=1920x1080:rate=30:duration=8", "-c:v", "libx264",
              "-pix_fmt", "yuv420p", "-preset", "ultrafast", "-g", "120",
              str(media / f"foot{i}.mp4")])
    Image.new("RGBA", (480, 270), (20, 120, 220, 200)).save(media / "logo.png")
    p = create_project(s, "phase6_preview_bench", profile="youtube_landscape")
    pid = p.project_id
    foot = [ingest_local(s, pid, media / f"foot{i}.mp4")["asset_id"] for i in range(3)]
    logo = ingest_local(s, pid, media / "logo.png")["asset_id"]
    ops = [{"op": "add_track", "track_id": "O1", "type": "overlay"}]
    for i, aid in enumerate(foot):
        ops.append({"op": "insert_clip", "track_id": "V1", "clip_id": f"c{i}",
                    "asset_id": aid, "at_frame": i * 240, "duration_frames": 240})
    ops.append({"op": "insert_clip", "track_id": "O1", "clip_id": "ov",
                "asset_id": logo, "at_frame": 100, "duration_frames": 120})
    ops.append({"op": "set_transform", "clip_id": "ov",
                "transform": {"x": 1380, "y": 720, "scale": 1.5}})
    for i in range(4):
        ops.append({"op": "add_text", "track_id": "T1", "clip_id": f"cap{i}",
                    "text": f"Phụ đề tiếng Việt số {i + 1}: nội dung kiểm tra",
                    "start_frame": 30 + i * 180, "duration_frames": 140,
                    "lang": "vi"})
    res = server.timeline_patch(PatchIn(project_id=pid, base_revision=p.revision,
                                        ops=ops))
    if not res["ok"]:
        raise RuntimeError(res["error"])

    def preview(frame: int) -> tuple[float, dict]:
        t0 = time.perf_counter()
        env = server.preview(PreviewIn(project_id=pid, frame=frame,
                                       quality="standard", timeout_ms=120000))
        ms = (time.perf_counter() - t0) * 1000
        if not env["ok"]:
            raise RuntimeError(env["error"])
        return ms, env["data"]

    rng = random.Random(7)
    first_ms, first = preview(5)
    warm_ms, warm = preview(5)
    sequential = [preview(f)[0] for f in range(300, 310)]
    random_ms = [preview(rng.randrange(0, 720))[0] for _ in range(8)]
    report = {
        "host": {"platform": platform.platform(), "python": sys.version.split()[0],
                 "cpu_count": __import__("os").cpu_count(), "peak_rss_mb": _peak_rss_mb()},
        "project": {"canvas": [1920, 1080], "fps": 30, "frames": 720,
                    "clips": 3, "overlays": 1, "captions": 4,
                    "backend": first.get("render_backend")},
        "cold_first_frame_ms": round(first_ms, 2),
        "warm_repeat_ms": round(warm_ms, 2),
        "cold_sequential_10": _ms(sequential),
        "random_8": _ms(random_ms),
        "cache_put_ms": _cache_put_bench(work / "cache_bench"),
        "work_dir": str(work),
        "notes": ["same-host synthetic measurement", "quality=standard (720 max edge)"],
    }
    Path(args.out).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

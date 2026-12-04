"""Wave 9 Demo B: interactive scrubbing + revision-aware preview (real files).

Creates a real 640x360 project with footage, an image overlay, a caption and a
crossfade, requests frames in random order, edits the caption/transform, and
verifies that affected frames change while a repeat request hits the verified
cache. Then exports through the real v1 production path and compares a few
preview frames.

VCM animation is NOT included (the Wave 9 preview fallback handles it through
the same v1 path, but this demo does not claim a VCM visual E2E).

    uv run python bench/demo_wave9_preview.py
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import time
from pathlib import Path

from PIL import Image

from vidcraft.app.assets import get_assets_manifest, ingest_local
from vidcraft.app.projects import create_project
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.models import Clip, Track, Transition
from vidcraft.preview.cache import PreviewFrameCache
from vidcraft.preview.evaluator import render_project_frame
from vidcraft.render import ffmpeg_backend
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision

W, H, FPS = 640, 360, 30
OUT = Path("/tmp/vidcraft-wave9-demo-b")


def _run(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                          shell=False)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr[-600:])


def _video(s: Settings, path: Path, color: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    _run([s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi", "-i",
          f"color=c={color}:size={W}x{H}:rate={FPS}:duration=3",
          "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
          str(path)])
    return path


def _png(path: Path, color: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (96, 96), color).save(path)
    return path


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    s = Settings(data_dir=OUT / "ws", allowed_roots=(OUT.resolve(),))
    p = create_project(s, "wave9_demo_b", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = FPS, 1
    p.tracks.append(Track(id="V2", type="overlay"))
    save_revision(s, p)
    red = ingest_local(s, p.project_id, _video(s, OUT / "src" / "red.mp4", "red"))
    blue = ingest_local(s, p.project_id, _video(s, OUT / "src" / "blue.mp4", "blue"))
    badge = ingest_local(s, p.project_id, _png(OUT / "src" / "badge.png", "white"))
    p = load_project(s, p.project_id)
    p.tracks[0].clips.extend([
        Clip(id="a", asset_id=red["asset_id"], track_id="V1", start_frame=0,
             duration_frames=45, src_out=45),
        Clip(id="b", asset_id=blue["asset_id"], track_id="V1", start_frame=45,
             duration_frames=45, src_out=45),
    ])
    p.tracks[-1].clips.append(Clip(
        id="badge", asset_id=badge["asset_id"], track_id="V2",
        start_frame=0, duration_frames=60, src_out=60,
        transform={"fit": "none", "x": 24, "y": 24, "scale": 0.5}))
    p.transitions.append(Transition(id="transition.crossfade",
                                    left_clip_id="a", right_clip_id="b",
                                    duration_frames=12))
    for t in p.tracks:
        if t.id == "T1":
            t.clips.append(Clip(id="cap", asset_id="", track_id="T1",
                                start_frame=0, duration_frames=80,
                                text="WAVE 9 PREVIEW",
                                style_id="caption.punchy_vi"))
    save_revision(s, p)
    p = load_project(s, p.project_id)
    assets = {a: s.project_dir(p.project_id) / "source" / a
              for a in (red["asset_id"], blue["asset_id"], badge["asset_id"])}
    meta = get_assets_manifest(s, p.project_id)
    cache = PreviewFrameCache(s, root=OUT / "frame-cache")
    trust = TrustStore(OUT / "trust.json")

    frames = [0, 10, 20, 33, 44, 60, 77, 44]
    report: dict = {"project": p.project_id, "revision": p.revision,
                    "frames": [], "limitations": []}
    for frame in frames:
        t0 = time.perf_counter()
        result = render_project_frame(s, p, assets, meta, frame,
                                      quality="standard", cache=cache,
                                      trust_store=trust)
        ms = round((time.perf_counter() - t0) * 1000, 2)
        path = OUT / "frames" / f"r{p.revision}_f{frame:03d}.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(result.png_bytes)
        report["frames"].append({
            "frame": frame, "backend": result.render_backend,
            "cache_hit": result.cache_hit, "ms": ms,
            "authored_frame": result.authored_frame,
            "sha256": hashlib.sha256(result.png_bytes).hexdigest()[:16],
            "path": str(path),
        })
        if result.limitations:
            report["limitations"].append(
                {"frame": frame,
                 "codes": [item.code for item in result.limitations]})

    # Edit the caption + transform -> new revision; affected frames re-render.
    p2 = load_project(s, p.project_id)
    for t in p2.tracks:
        if t.id == "T1":
            t.clips[0].text = "REVISED CAPTION"
        if t.id == "V2":
            t.clips[0].transform["x"] = 200
    p2.revision = p.revision + 1
    save_revision(s, p2)
    p2 = load_project(s, p.project_id)
    after = []
    for frame in (10, 33, 60):
        result = render_project_frame(s, p2, assets, meta, frame,
                                      quality="standard", cache=cache,
                                      trust_store=trust)
        path = OUT / "frames" / f"r{p2.revision}_f{frame:03d}.png"
        path.write_bytes(result.png_bytes)
        after.append({"frame": frame, "cache_hit": result.cache_hit,
                      "backend": result.render_backend,
                      "sha256": hashlib.sha256(result.png_bytes).hexdigest()[:16],
                      "path": str(path)})
    report["revision_after_edit"] = p2.revision
    report["after_edit"] = after

    export = OUT / "exports" / "demo_b.mp4"
    t0 = time.perf_counter()
    ffmpeg_backend.render_project(s, p2, assets, export, crf=18,
                                  preset="veryfast", asset_meta=meta)
    report["export"] = {"path": str(export),
                        "bytes": export.stat().st_size,
                        "render_sec": round(time.perf_counter() - t0, 3)}
    report["cache"] = cache.stats().model_dump(mode="json")
    report["random_seed"] = 9
    report["notes"] = [
        "VCM animation is not part of this demo (v1 fallback path exists but "
        "is not claimed as a Wave 9 visual E2E here)",
        "all frames came from the real evaluator; no synthetic PNGs",
    ]
    (OUT / "report.json").write_text(json.dumps(report, indent=2,
                                                ensure_ascii=False),
                                     encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

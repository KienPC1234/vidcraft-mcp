"""Reproducible optional-Remotion showcase (real renders + evidence).

Runs the repository-owned example compositions through the VidCraft adapter,
trust gate, content-addressed cache and timeline integration. Outputs stay
outside the repository (default: a temporary directory) and include rendered
MP4s, stills, contact sheets, a Remotion Player HTML prototype and a JSON
report. No external API keys or downloaded media are used.

Example:
    VIDCRAFT_REMOTION_BROWSER=/path/to/chrome \
      uv run --no-sync python bench/remotion_showcase.py --out /tmp/vidcraft-remotion-showcase
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from PIL import Image, ImageDraw  # noqa: E402

from vidcraft.app.assets import asset_paths, get_assets_manifest, ingest_local  # noqa: E402
from vidcraft.app.projects import create_project  # noqa: E402
from vidcraft.codevideo.trust import TrustStore  # noqa: E402
from vidcraft.mcp.contracts import PatchIn  # noqa: E402
from vidcraft.mcp.tools import timeline as timeline_tool  # noqa: E402
from vidcraft.remotion.probe import probe_remotion  # noqa: E402
from vidcraft.remotion.service import (  # noqa: E402
    build_remotion_module,
    build_remotion_player,
    render_remotion_media,
    render_remotion_still,
)
from vidcraft.render import ffmpeg_backend  # noqa: E402
from vidcraft.render.codevideo_render import prepare_codevideo_project  # noqa: E402
from vidcraft.settings import Settings  # noqa: E402
from vidcraft.storage.store import load_project  # noqa: E402

CASES = ("product-launch", "explainer", "vietnamese-short", "lower-third-overlay")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ffprobe_json(settings: Settings, path: Path, *, count_frames: bool = False) -> dict:
    cmd = [settings.ffprobe_bin, "-v", "error", "-show_format", "-show_streams"]
    if count_frames:
        cmd.extend(["-count_frames", "-select_streams", "v:0"])
    cmd.extend(["-of", "json", str(path)])
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120, shell=False)
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {path.name}: {proc.stderr[-300:]}")
    return json.loads(proc.stdout or "{}")


def video_summary(settings: Settings, path: Path) -> dict[str, Any]:
    data = ffprobe_json(settings, path, count_frames=True)
    stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), {})
    fmt = data.get("format") or {}
    return {
        "path": str(path),
        "bytes": path.stat().st_size,
        "sha256": sha256_file(path),
        "width": int(stream.get("width") or 0),
        "height": int(stream.get("height") or 0),
        "fps": stream.get("avg_frame_rate") or stream.get("r_frame_rate") or "",
        "duration_sec": float(fmt.get("duration") or 0),
        "frames": int(stream.get("nb_read_frames") or stream.get("nb_frames") or 0),
        "vcodec": stream.get("codec_name", ""),
        "pix_fmt": stream.get("pix_fmt", ""),
        "has_audio": any(s.get("codec_type") == "audio" for s in data.get("streams", [])),
    }


def contact_sheet(stills: list[dict], dest: Path, columns: int = 2, tile_width: int = 640) -> Path:
    images = []
    for item in stills:
        with Image.open(item["path"]) as im:
            rgb = im.convert("RGB")
            ratio = tile_width / rgb.width
            images.append((item, rgb.resize((tile_width, max(1, round(rgb.height * ratio))), Image.LANCZOS)))
    if not images:
        raise RuntimeError("no stills for contact sheet")
    padding = 18
    label_h = 34
    rows = (len(images) + columns - 1) // columns
    cell_w = max(im.width for _, im in images) + padding
    cell_h = max(im.height for _, im in images) + padding + label_h
    sheet = Image.new("RGB", (cell_w * columns + padding, cell_h * rows + padding), (8, 11, 18))
    draw = ImageDraw.Draw(sheet)
    for index, (item, im) in enumerate(images):
        x = padding + (index % columns) * cell_w
        y = padding + (index // columns) * cell_h
        sheet.paste(im, (x, y))
        draw.text((x, y + im.height + 8), f"frame {item['frame']}  ·  {item.get('case', '')}", fill=(226, 232, 240))
    dest.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(dest, format="PNG")
    return dest


def _patch(settings: Settings, trust: TrustStore, project_id: str, ops: list[dict], request_id: str) -> dict:
    project = load_project(settings, project_id)
    result = timeline_tool.timeline_patch_impl(
        settings, trust, PatchIn(
            project_id=project_id, base_revision=project.revision,
            ops=ops, request_id=request_id, dry_run=False,
        ),
    )
    if not result.get("ok"):
        raise RuntimeError(json.dumps(result, ensure_ascii=False))
    return result


def run_composition_case(
    settings: Settings,
    trust: TrustStore,
    out_dir: Path,
    case: str,
    *,
    profile: str,
    frames: list[int],
    render_video: bool,
    props_override: dict | None = None,
) -> dict[str, Any]:
    source = ROOT / "integrations" / "remotion" / "examples" / case
    project = create_project(settings, f"Showcase {case}", profile)
    t0 = time.perf_counter()
    built = build_remotion_module(settings, source, project.project_id)
    trust.approve(built["sha256"], level="local", package_id=built["module_id"])
    built["build_package_ms"] = round((time.perf_counter() - t0) * 1000, 2)
    config = json.loads((source / "composition.json").read_text(encoding="utf-8"))
    props = props_override or config["default_props"]
    result: dict[str, Any] = {
        "case": case, "project_id": project.project_id, "module": built,
        "props": props, "stills": [], "player": None, "video": None, "warnings": [],
    }
    stills_dir = out_dir / "stills" / case
    stills_dir.mkdir(parents=True, exist_ok=True)
    for frame in frames:
        t0 = time.perf_counter()
        still = render_remotion_still(
            settings, project.project_id, built["module_id"], built["module_hash"],
            props=props, frame=frame, trust_store=trust,
        )
        target = stills_dir / f"frame_{frame:04d}.png"
        shutil.copyfile(still["path"], target)
        result["stills"].append({
            "case": case, "frame": frame, "path": str(target),
            "cache_hit": bool(still.get("cache_hit")),
            "bundle_reused": bool(still.get("bundle_reused")),
            "adapter_sandbox": (still.get("adapter") or {}).get("sandbox"),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
            "render_ms": still.get("render_ms"),
        })
    t0 = time.perf_counter()
    player = build_remotion_player(
        settings, project.project_id, built["module_id"], built["module_hash"],
        props=props, trust_store=trust,
    )
    result["player"] = {
        "path": player["path"], "bytes": player["bytes"],
        "elapsed_ms": player["elapsed_ms"],
    }
    result["player"]["build_wall_ms"] = round((time.perf_counter() - t0) * 1000, 2)
    if render_video:
        target = out_dir / "videos" / f"{case}.mp4"
        t0 = time.perf_counter()
        media = render_remotion_media(
            settings, project.project_id, built["module_id"], built["module_hash"],
            props=props, out_path=target, trust_store=trust,
        )
        media["wall_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        result["video"] = {**media, "verified": video_summary(settings, Path(media["path"]))}
    reopened = load_project(settings, project.project_id)
    result["project_reopened"] = {
        "revision": reopened.revision,
        "module_in_library": (settings.project_dir(project.project_id) / ".vidcraft" / "modules" / built["package_name"]).is_file(),
        "source_retained": built["source_retained"],
    }
    sheet_path = out_dir / "contact_sheets" / f"{case}.png"
    result["contact_sheet"] = str(contact_sheet(result["stills"], sheet_path))
    return result


def run_hybrid_case(settings: Settings, trust: TrustStore, out_dir: Path) -> dict[str, Any]:
    """Attach a transparent Remotion lower third over real FFmpeg footage."""
    case = "lower-third-overlay"
    source = ROOT / "integrations" / "remotion" / "examples" / case
    project = create_project(settings, "Showcase Hybrid Footage", "youtube_landscape")
    media_dir = out_dir / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    background = media_dir / "background_gradient.mp4"
    subprocess.run([
        settings.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi",
        "-i", "gradients=size=1920x1080:rate=30:duration=1.5:c0=0x0b1a33:c1=0x2b4a70",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", str(background),
    ], check=True, timeout=120, shell=False)
    asset = ingest_local(settings, project.project_id, background, mode="copy")
    built = build_remotion_module(settings, source, project.project_id)
    trust.approve(built["sha256"], level="local", package_id=built["module_id"])
    props = {
        "name": "Nguyễn Minh Anh",
        "role": "Giám đốc sáng tạo",
        "eyebrow": "LIVE FROM STUDIO",
        "accentColor": "#22D3EE",
        "primaryColor": "#2563EB",
        "textColor": "#F8FAFC",
        "backgroundColor": "#0B1220",
    }
    ops = [
        {"op": "insert_clip", "track_id": "V1", "asset_id": asset["asset_id"],
         "start_frame": 0, "duration_frames": 45, "src_in": 0, "src_out": 45},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "add_vcm_clip", "track_id": "O1", "clip_id": "lowerthird0",
         "module_id": built["module_id"], "module_hash": built["module_hash"],
         "entrypoint": "scene", "backend": "remotion", "at_frame": 0,
         "duration_frames": 45, "props": props},
    ]
    _patch(settings, trust, project.project_id, ops, "hybrid-setup")
    reopened = load_project(settings, project.project_id)
    clip = reopened.find_clip("lowerthird0")[1]
    videos: list[dict[str, Any]] = []
    cache_reports: list[dict[str, Any]] = []
    for label, extra_props in (
        ("v1", None),
        ("v2_title", {"role": "Nhà sáng tạo nội dung"}),
    ):
        if extra_props:
            _patch(settings, trust, project.project_id, [{
                "op": "set_vcm_props", "clip_id": "lowerthird0",
                "props": extra_props, "mode": "merge",
            }], f"hybrid-{label}")
        current = load_project(settings, project.project_id)
        assets = asset_paths(settings, current.project_id)
        meta = get_assets_manifest(settings, current.project_id)
        t0 = time.perf_counter()
        prepared, prepared_assets, prepared_meta, report = prepare_codevideo_project(
            settings, current, assets, meta, trust_store=trust,
        )
        target = out_dir / "videos" / f"hybrid_{label}.mp4"
        target.parent.mkdir(parents=True, exist_ok=True)
        ffmpeg_backend.render_project(
            settings, prepared, prepared_assets, target, crf=22,
            preset="veryfast", asset_meta=prepared_meta,
        )
        wall_ms = round((time.perf_counter() - t0) * 1000, 2)
        cache_reports.append({
            "label": label, "revision": current.revision, "wall_ms": wall_ms,
            "rendered": report.get("rendered"), "cached": report.get("cached"),
            "cache_keys": report.get("cache_keys"),
        })
        videos.append({
            "label": label, "revision": current.revision, "wall_ms": wall_ms,
            "verified": video_summary(settings, target),
        })
    frame_png = out_dir / "stills" / "hybrid_lower_third_frame12.png"
    frame_png.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([
        settings.ffmpeg_bin, "-y", "-v", "error", "-ss", f"{12 / 30:.6f}",
        "-i", str(Path(videos[1]["verified"]["path"])), "-frames:v", "1", str(frame_png),
    ], check=True, timeout=120, shell=False)
    return {
        "case": "hybrid-lower-third",
        "project_id": project.project_id,
        "module": built,
        "props": props,
        "clip_reopened": {
            "backend": clip.vcm.backend, "module_id": clip.vcm.module_id,
            "props": dict(clip.vcm.props),
        },
        "videos": videos,
        "cache_reports": cache_reports,
        "still": str(frame_png),
        "contact_sheet": str(contact_sheet([{"frame": 12, "path": str(frame_png), "case": "hybrid"}], out_dir / "contact_sheets" / "hybrid.png", columns=1)),
        "project_reopened": {"revision": load_project(settings, project.project_id).revision},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="/tmp/opencode/vidcraft-remotion-showcase")
    parser.add_argument("--browser", default="", help="Local Chrome/Chromium executable")
    parser.add_argument("--sandbox", default="best_effort", choices=["best_effort", "required", "off"])
    parser.add_argument("--skip-video", action="store_true", help="Render stills/Player only")
    parser.add_argument("--force", action="store_true", help="Allow replacing a non-empty --out directory")
    parser.add_argument("--cases", nargs="*", default=list(CASES))
    args = parser.parse_args()
    out = Path(args.out).expanduser().resolve()
    if out.exists() and any(out.iterdir()) and not args.force:
        print(json.dumps({"ok": False, "error": "output directory is not empty; pass --force to replace it"}, ensure_ascii=False))
        return 2
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)
    if args.browser:
        os.environ["VIDCRAFT_REMOTION_BROWSER"] = args.browser
    os.environ["VIDCRAFT_REMOTION_SANDBOX"] = args.sandbox
    probe = probe_remotion(include_paths=True)
    if not probe.get("configured"):
        print(json.dumps({"ok": False, "probe": {k: v for k, v in probe.items() if not k.endswith("_path")}}, ensure_ascii=False, indent=2))
        return 2
    settings = Settings(data_dir=out / "workspace", allowed_roots=(out, ROOT.resolve()))
    trust = TrustStore(out / "trust.json")
    report: dict[str, Any] = {
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "host": {
            "platform": platform.platform(), "machine": platform.machine(),
            "python": platform.python_version(), "node": probe.get("node_version"),
            "remotion": probe.get("remotion_version"), "browser": Path(probe.get("browser_path", "")).name,
            "browser_version": probe.get("browser_version", ""),
            "sandbox": probe.get("sandbox"), "adapter_sandbox": args.sandbox,
        },
        "cases": {},
    }
    specs = {
        "product-launch": ("youtube_landscape", [0, 30, 74, 110, 140], None),
        "explainer": ("youtube_landscape", [10, 45, 105, 140, 170], None),
        "vietnamese-short": ("short_vertical", [15, 45, 75, 105, 135], {
            "title": "Video AI dễ như viết chữ",
        }),
    }
    started = time.perf_counter()
    for case in args.cases:
        if case in specs:
            profile, frames, override = specs[case]
            report["cases"][case] = run_composition_case(
                settings, trust, out, case, profile=profile, frames=frames,
                render_video=not args.skip_video, props_override=override,
            )
        elif case == "lower-third-overlay":
            report["cases"]["hybrid-lower-third"] = run_hybrid_case(settings, trust, out)
        else:
            raise SystemExit(f"unknown case {case}")
    report["total_wall_ms"] = round((time.perf_counter() - started) * 1000, 2)
    report_path = out / "report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"ok": True, "report": str(report_path), "total_wall_ms": report["total_wall_ms"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

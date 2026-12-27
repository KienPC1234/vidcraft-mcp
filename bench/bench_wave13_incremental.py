"""Wave 13 incremental production rendering benchmark (real FFmpeg + managed Chromium).

Builds a real 60-second multi-shot project (1440 frames @ 24 fps, 12 shots x 5 s,
audio beds, 2D VCM overlays, and ASS captions), then benchmarks:
0. Clean baseline export (``incremental=False``) vs initial cold incremental export
1. Single title edit (15-18 s)
2. Single VCM prop edit
3. Single footage replacement
4. Audio-only edit (gain change)
5. Transition edit (add crossfade)
6. Global CRF / resolution edit

Usage:
    PYTHONPATH=/tmp/vidcraft-wave13-production/src uv run --no-sync python bench/bench_wave13_incremental.py --out /tmp/vidcraft-wave13-evidence/bench_incremental/report.json
"""
from __future__ import annotations

import argparse
import json
import platform
import resource
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from vidcraft.app.assets import get_assets_manifest, ingest_local  # noqa: E402
from vidcraft.app.projects import create_project  # noqa: E402
from vidcraft.codevideo.package import build_package, inspect_package  # noqa: E402
from vidcraft.codevideo.runtime import probe_render  # noqa: E402
from vidcraft.codevideo.trust import TrustStore  # noqa: E402
from vidcraft.domain.models import Transition  # noqa: E402
from vidcraft.mcp.contracts import PatchIn  # noqa: E402
from vidcraft.mcp.tools import timeline as timeline_tool  # noqa: E402
from vidcraft.render import codevideo_render, ffmpeg_backend  # noqa: E402
from vidcraft.settings import Settings  # noqa: E402
from vidcraft.storage.store import load_project, save_revision  # noqa: E402

W, H = 640, 360
FPS = 24
SHOTS = 12
SHOT_FRAMES = 120  # 5 s each -> 60 s total (1440 frames)
MODULE_ID = "org.vidcraft.bench.wave13_inc_overlay"
COLORS = ["0x223355", "0x335522", "0x552233", "0x444422", "0x224444", "0x442244"]


def _run(cmd: list[str], timeout: int = 180) -> str:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, shell=False)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr[-800:])
    return proc.stdout


def _make_shot_video(s: Settings, dest: Path, color: str, *, dur: float = 5.0, hz: int = 440) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    _run([
        s.ffmpeg_bin, "-y", "-v", "error",
        "-f", "lavfi", "-i", f"color=c={color}:size={W}x{H}:rate={FPS}:duration={dur}",
        "-f", "lavfi", "-i", f"sine=frequency={hz}:sample_rate=48000:duration={dur}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
        "-c:a", "aac", "-b:a", "128k", str(dest),
    ])
    return dest


def _install_vcm(s: Settings, pid: str, work: Path, trust: TrustStore) -> str:
    src = work / "vcm_bench_src"
    src.mkdir(parents=True, exist_ok=True)
    (src / "manifest.json").write_text(json.dumps({
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": MODULE_ID,
        "version": "1.0.0",
        "runtime": {
            "type": "browser-html",
            "entry": "index.html",
            "seek_api": "window.VidCraft.seek",
            "deterministic": True,
            "offline": True,
        },
        "canvas": {
            "width": W,
            "height": H,
            "fps": {"num": FPS, "den": 1},
            "duration_frames": 120,
            "alpha_mode": "straight",
            "background": "transparent",
        },
        "entrypoints": [{
            "id": "overlay",
            "role": "overlay",
            "entry": "index.html",
            "input_ports": [],
            "output_ports": [{"name": "rgba", "type": "video_frame"}],
        }],
        "license": "Apache-2.0",
    }), encoding="utf-8")
    (src / "index.html").write_text("""<!doctype html>
<style>
  html, body { margin:0; padding:0; background:transparent; }
  #badge { position:absolute; width:96px; height:40px; top:20px; left:20px; }
</style>
<div id="badge"></div>
<script>
window.VidCraft = {
  seek: (n) => {
    const p = window.__VCM_PROPS__ || {};
    document.getElementById("badge").style.background = p.color || "#00ff00bb";
  }
};
</script>""", encoding="utf-8")
    modules = s.project_dir(pid) / ".vidcraft" / "modules"
    modules.mkdir(parents=True, exist_ok=True)
    pkg = modules / "bench_inc.vcm"
    build_package(src, pkg)
    digest = inspect_package(pkg)["sha256"]
    trust.approve(digest, level="local", package_id=MODULE_ID)
    return f"sha256:{digest}"


def _verify_output(s: Settings, path: Path) -> dict[str, Any]:
    raw = _run([
        s.ffprobe_bin, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path),
    ])
    doc = json.loads(raw)
    vstream = next(st for st in doc["streams"] if st["codec_type"] == "video")
    astream = next((st for st in doc["streams"] if st["codec_type"] == "audio"), None)
    return {
        "nb_frames": int(vstream.get("nb_frames") or 0),
        "avg_frame_rate": vstream.get("avg_frame_rate"),
        "video_duration": float(vstream.get("duration") or 0),
        "audio_duration": float(astream.get("duration") or 0) if astream else None,
        "bytes": int(path.stat().st_size),
    }


def _render_case(
    s: Settings,
    trust: TrustStore,
    pid: str,
    out: Path,
    *,
    incremental: bool,
    crf: int = 18,
    preset: str = "veryfast",
    delivery: dict | None = None,
) -> dict[str, Any]:
    proj = load_project(s, pid)
    meta = get_assets_manifest(s, pid)
    assets = {aid: s.project_dir(pid) / "source" / aid for aid in meta}
    t0 = time.perf_counter()
    prep, p_assets, p_meta, _ = codevideo_render.prepare_codevideo_project(
        s, proj, assets, meta, trust_store=trust,
    )
    t_prep = time.perf_counter()
    rec: dict = {}
    ffmpeg_backend.render_project(
        s, prep, p_assets, out, crf=crf, preset=preset,
        asset_meta=p_meta, delivery=delivery, record=rec, incremental=incremental,
    )
    total_sec = round(time.perf_counter() - t0, 3)
    ffmpeg_sec = round(time.perf_counter() - t_prep, 3)
    verified = _verify_output(s, out)
    inc_meta = rec.get("incremental", {})
    total_c = int(inc_meta.get("total_chunks", 0) or 0)
    reused_c = int(inc_meta.get("reused_chunks", 0) or 0)
    return {
        "total_sec": total_sec,
        "ffmpeg_sec": ffmpeg_sec,
        "reuse_ratio": round(reused_c / total_c, 3) if total_c > 0 else 0.0,
        "incremental": inc_meta,
        "verified": verified,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Wave 13 incremental render 60s benchmark")
    ap.add_argument("--out", required=True, help="Output JSON report path")
    args = ap.parse_args()

    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="vidcraft-wave13-inc-bench-"))
    try:
        if not probe_render().get("configured"):
            raise RuntimeError("Managed Chromium unavailable")
        s = Settings(data_dir=work / "ws", allowed_roots=(work.resolve(),))
        trust = TrustStore(work / "trust.json")
        p = create_project(s, "wave13_60s_inc", "youtube_landscape")
        p.canvas.width, p.canvas.height = W, H
        p.timebase.fps_num, p.timebase.fps_den = FPS, 1
        save_revision(s, p)
        pid = p.project_id

        # Generate 6 distinct 5-second source clips and 1 replacement clip
        shot_aids = [
            ingest_local(
                s, pid,
                _make_shot_video(s, work / f"shot_{i}.mp4", COLORS[i], dur=5.0, hz=300 + i * 80),
            )["asset_id"]
            for i in range(len(COLORS))
        ]
        replace_aid = ingest_local(
            s, pid, _make_shot_video(s, work / "shot_replace.mp4", "0xff8800", dur=5.0, hz=520),
        )["asset_id"]
        vcm_hash = _install_vcm(s, pid, work, trust)

        ops: list[dict] = []
        for i in range(SHOTS):
            aid = shot_aids[i % len(shot_aids)]
            at = i * SHOT_FRAMES
            ops.append({"op": "insert_clip", "track_id": "V1", "clip_id": f"v{i}", "asset_id": aid,
                        "at_frame": at, "duration_frames": SHOT_FRAMES})
            ops.append({"op": "insert_clip", "track_id": "A1", "clip_id": f"a{i}", "asset_id": aid,
                        "at_frame": at, "duration_frames": SHOT_FRAMES})
        ops.append({"op": "add_track", "track_id": "O1", "type": "overlay"})
        ops.append({"op": "add_vcm_clip", "clip_id": "vcm_mid", "track_id": "O1", "module_id": MODULE_ID,
                    "module_hash": vcm_hash, "entrypoint": "overlay", "at_frame": 120,
                    "duration_frames": 72, "props": {"color": "#00ff00cc"}})
        # Captions across timeline, including 15-18s (frames 360..432)
        for idx, (st, dur, txt) in enumerate([
            (24, 72, "Opening Title"),
            (360, 72, "Scene 15-18s Caption"),
            (720, 72, "Mid-Roll Title"),
            (1080, 72, "Closing Title"),
        ]):
            ops.append({"op": "add_text", "text": txt, "start_frame": st, "duration_frames": dur,
                        "style_id": "caption.lower_third"})

        res = timeline_tool.timeline_patch_impl(
            s, trust, PatchIn(project_id=pid, base_revision=p.revision, ops=ops, request_id="init60s", dry_run=False),
        )
        assert res["ok"], res

        exports = s.project_dir(pid) / "exports"
        exports.mkdir(parents=True, exist_ok=True)
        scenarios: dict[str, Any] = {}

        # Baseline full non-incremental render (separate clean cache subdir so it reflects clean full assembly)
        scenarios["clean_full_baseline"] = _render_case(
            s, trust, pid, exports / "clean_baseline.mp4", incremental=False,
        )
        base_sec = scenarios["clean_full_baseline"]["ffmpeg_sec"]

        # 0. Cold incremental export
        scenarios["cold_incremental"] = _render_case(
            s, trust, pid, exports / "inc_0_cold.mp4", incremental=True,
        )

        # 1. Single title edit at 15-18s (frames 360..432)
        proj = load_project(s, pid)
        t_track = next(t for t in proj.tracks if t.type == "text")
        t_track.clips[1].text = "Edited 15-18s Title"
        save_revision(s, proj)
        scenarios["edit_1_single_title"] = _render_case(
            s, trust, pid, exports / "inc_1_title.mp4", incremental=True,
        )
        scenarios["edit_1_single_title"]["speedup_vs_clean"] = round(
            base_sec / max(scenarios["edit_1_single_title"]["ffmpeg_sec"], 0.001), 2,
        )

        # 2. Single VCM prop edit
        proj = load_project(s, pid)
        vcm_c = next(c for t in proj.tracks if t.type == "overlay" for c in t.clips if c.id == "vcm_mid")
        vcm_c.vcm.props = {"color": "#ff3366cc"}
        save_revision(s, proj)
        scenarios["edit_2_vcm_prop"] = _render_case(
            s, trust, pid, exports / "inc_2_vcm.mp4", incremental=True,
        )
        scenarios["edit_2_vcm_prop"]["speedup_vs_clean"] = round(
            base_sec / max(scenarios["edit_2_vcm_prop"]["ffmpeg_sec"], 0.001), 2,
        )

        # 3. Single footage replace (shot 9 -> 45-50s)
        proj = load_project(s, pid)
        v9 = next(c for c in proj.tracks[0].clips if c.id == "v9")
        v9.asset_id = replace_aid
        save_revision(s, proj)
        scenarios["edit_3_footage_replace"] = _render_case(
            s, trust, pid, exports / "inc_3_footage.mp4", incremental=True,
        )
        scenarios["edit_3_footage_replace"]["speedup_vs_clean"] = round(
            base_sec / max(scenarios["edit_3_footage_replace"]["ffmpeg_sec"], 0.001), 2,
        )

        # 4. Audio-only edit (gain change on a2)
        proj = load_project(s, pid)
        a2 = next(c for t in proj.tracks if t.type == "audio" for c in t.clips if c.id == "a2")
        a2.gain_db = -8.0
        save_revision(s, proj)
        scenarios["edit_4_audio_only"] = _render_case(
            s, trust, pid, exports / "inc_4_audio.mp4", incremental=True,
        )
        scenarios["edit_4_audio_only"]["speedup_vs_clean"] = round(
            base_sec / max(scenarios["edit_4_audio_only"]["ffmpeg_sec"], 0.001), 2,
        )

        # 5. Transition edit (crossfade v6->v7)
        proj = load_project(s, pid)
        proj.transitions.append(Transition(
            id="transition.crossfade", left_clip_id="v6", right_clip_id="v7", duration_frames=12,
        ))
        save_revision(s, proj)
        scenarios["edit_5_transition"] = _render_case(
            s, trust, pid, exports / "inc_5_xfade.mp4", incremental=True,
        )
        scenarios["edit_5_transition"]["speedup_vs_clean"] = round(
            base_sec / max(scenarios["edit_5_transition"]["ffmpeg_sec"], 0.001), 2,
        )

        # 6. Global CRF/resolution edit
        scenarios["edit_6_global_crf_res"] = _render_case(
            s, trust, pid, exports / "inc_6_global.mp4", incremental=True,
            crf=24,
            delivery={"width": 480, "height": 270, "output_options": {"vcodec": "libx264", "crf": 24, "preset": "veryfast"}},
        )

        report = {
            "host": {
                "platform": platform.platform(),
                "python": platform.python_version(),
            },
            "project": {
                "duration_sec": (SHOTS * SHOT_FRAMES) / FPS,
                "frames": SHOTS * SHOT_FRAMES,
                "fps": FPS,
                "resolution": f"{W}x{H}",
                "shots": SHOTS,
            },
            "peak_rss_kb": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss),
            "scenarios": scenarios,
        }
        out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

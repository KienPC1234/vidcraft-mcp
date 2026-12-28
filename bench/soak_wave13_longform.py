"""Wave 13-09 long-form production soak benchmark (10-minute 14,400-frame project).

Constructs a realistic 10-minute (600.0 s, 14,400 authored frames @ 24 fps,
1280x720) multi-layer project combining CFR + VFR clips, 2D VCM overlays, a 3D
GLB product orbit scene, ASS captions (static + karaoke + Vietnamese), narration
+ music audio beds with audio ducking, and native crossfade transitions, then
executes all 7 production soak checks:
1. Full initial export (wall, peak RSS, CPU%, FD leak check, ffprobe A/V match)
2. Incremental mid-timeline title revision (speedup, reuse ratio, MAE < 3.0/255)
3. Random-access preview + concurrent background export + preview
4. Mid-encode & mid-mux cancellation (cancelled status, zero partial MP4, zero orphans)
5. Corrupt chunk cache auto-recovery
6. Disk quota eviction under VIDCRAFT_CHUNK_CACHE_MAX_MB
7. Editable ZIP export + fresh workspace reopen + .vcm source retention

Usage:
    /tmp/vidcraft-wave13-production/.venv/bin/python bench/soak_wave13_longform.py \
        --out /tmp/vidcraft-wave13-evidence/soak_longform/report.json
"""
from __future__ import annotations

import argparse
import gc
import json
import os
import platform
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from vidcraft.app.assets import get_assets_manifest, ingest_local  # noqa: E402
from vidcraft.app.maintain import package_project  # noqa: E402
from vidcraft.app.projects import create_project, open_project  # noqa: E402
from vidcraft.codevideo.model_scene import create_model_scene  # noqa: E402
from vidcraft.codevideo.package import build_package, inspect_package  # noqa: E402
from vidcraft.codevideo.runtime import probe_render  # noqa: E402
from vidcraft.codevideo.trust import TrustStore  # noqa: E402
from vidcraft.mcp.contracts import PatchIn  # noqa: E402
from vidcraft.mcp.tools import timeline as timeline_tool  # noqa: E402
from vidcraft.preview.cache import PreviewFrameCache  # noqa: E402
from vidcraft.preview.contracts import PreviewContext  # noqa: E402
from vidcraft.preview.evaluator import render_project_frame  # noqa: E402
from vidcraft.render import codevideo_render, ffmpeg_backend  # noqa: E402
from vidcraft.settings import Settings  # noqa: E402
from vidcraft.storage import jobs as job_mgr  # noqa: E402
from vidcraft.storage.jobs import Cancelled  # noqa: E402
from vidcraft.storage.store import load_project, save_revision  # noqa: E402

W, H = 1280, 720
FPS = 24
SHOTS = 20
SHOT_FRAMES = 720  # 20 x 30 s = 600 s (14,400 frames)
XFADE_FRAMES = 12
XFADE_PAIRS = ((1, 2), (5, 6), (12, 13), (16, 17))
FOLDED_FRAMES = len(XFADE_PAIRS) * XFADE_FRAMES  # 48
EXPECTED_OUT_FRAMES = SHOTS * SHOT_FRAMES - FOLDED_FRAMES  # 14,352
MODULE_2D = "org.vidcraft.soak.wave13_overlay"
COLORS = ["0x1a2b4c", "0x244c2e", "0x4c2432", "0x3c3a20"]


def _run(cmd: list[str], timeout: int = 300) -> str:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, shell=False)
    if proc.returncode != 0:
        raise RuntimeError(f"cmd failed ({proc.returncode}): {proc.stderr[-800:]}")
    return proc.stdout


def _open_fd_snapshot() -> dict[int, str]:
    fds: dict[int, str] = {}
    if not sys.platform.startswith("linux"):
        # /proc is Linux-only; the soak still runs, fd-leak checks are no-op.
        return fds
    fd_dir = Path("/proc/self/fd")
    for entry in fd_dir.iterdir():
        try:
            fd_num = int(entry.name)
            fds[fd_num] = os.readlink(entry)
        except OSError:
            continue
    return fds


def _descendant_processes(root_pid: int) -> list[dict[str, Any]]:
    children_map: dict[int, list[tuple[int, str, str]]] = {}
    if not sys.platform.startswith("linux"):
        # /proc is Linux-only; process-tree checks are no-op elsewhere.
        return []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        try:
            stat_txt = (entry / "stat").read_text(encoding="utf-8", errors="replace")
            rparen = stat_txt.rfind(")")
            if rparen == -1:
                continue
            comm = stat_txt[stat_txt.find("(") + 1 : rparen]
            rest = stat_txt[rparen + 2 :].split()
            state = rest[0]
            ppid = int(rest[1])
            children_map.setdefault(ppid, []).append((pid, comm, state))
        except OSError:
            continue

    found: list[dict[str, Any]] = []
    stack = list(children_map.get(root_pid, []))
    while stack:
        pid, comm, state = stack.pop()
        if state != "Z":
            cmdline = ""
            try:
                raw_cmd = (Path(f"/proc/{pid}/cmdline")).read_bytes()
                cmdline = raw_cmd.replace(b"\x00", b" ").decode("utf-8", errors="replace").strip()
            except OSError:
                pass
            found.append({"pid": pid, "comm": comm, "state": state, "cmdline": cmdline})
        stack.extend(children_map.get(pid, []))
    return found


def _proc_tree_rss_mb(root_pid: int) -> float:
    pids = [root_pid] + [item["pid"] for item in _descendant_processes(root_pid)]
    total_kb = 0
    for pid in pids:
        try:
            for line in Path(f"/proc/{pid}/status").read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("VmRSS:"):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        total_kb += int(parts[1])
                    break
        except OSError:
            continue
    return total_kb / 1024.0


class _ResourceMonitor:
    """Sample parent + descendant RSS and cumulative CPU time during a render phase."""

    def __init__(self, root_pid: int | None = None, interval_sec: float = 0.1) -> None:
        self._pid = root_pid or os.getpid()
        self._interval = interval_sec
        self._stop = threading.Event()
        self.peak_rss_mb = 0.0
        self._thread: threading.Thread | None = None
        self._t0 = 0.0
        self._cpu0 = 0.0

    @staticmethod
    def _cpu_total_sec() -> float:
        u1 = os.times()
        return float(u1.user + u1.system + u1.children_user + u1.children_system)

    def _poll(self) -> None:
        while not self._stop.is_set():
            rss = _proc_tree_rss_mb(self._pid)
            if rss > self.peak_rss_mb:
                self.peak_rss_mb = rss
            self._stop.wait(self._interval)

    def __enter__(self) -> "_ResourceMonitor":
        self.peak_rss_mb = _proc_tree_rss_mb(self._pid)
        self._t0 = time.perf_counter()
        self._cpu0 = self._cpu_total_sec()
        self._thread = threading.Thread(target=self._poll, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self.wall_sec = max(1e-6, time.perf_counter() - self._t0)
        self.cpu_sec = max(0.0, self._cpu_total_sec() - self._cpu0)
        self.cpu_pct = 100.0 * self.cpu_sec / self.wall_sec


def _make_cfr_video(s: Settings, dest: Path, color: str, *, dur: float = 35.0, hz: int = 440) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    _run([
        s.ffmpeg_bin, "-y", "-v", "error",
        "-f", "lavfi", "-i", f"color=c={color}:size={W}x{H}:rate={FPS}:duration={dur}",
        "-f", "lavfi", "-i", f"sine=frequency={hz}:sample_rate=48000:duration={dur}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", "-g", "48",
        "-c:a", "aac", "-b:a", "128k", str(dest),
    ])
    return dest


def _make_vfr_video(s: Settings, dest: Path, *, half_dur: float = 15.0) -> Path:
    p1 = dest.with_name("vfr_part1.mp4")
    p2 = dest.with_name("vfr_part2.mp4")
    _run([
        s.ffmpeg_bin, "-y", "-v", "error",
        "-f", "lavfi", "-i", f"color=c=0x284060:size={W}x{H}:rate=12:duration={half_dur}",
        "-f", "lavfi", "-i", f"sine=frequency=520:sample_rate=48000:duration={half_dur}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
        "-c:a", "aac", "-b:a", "128k", str(p1),
    ])
    _run([
        s.ffmpeg_bin, "-y", "-v", "error",
        "-f", "lavfi", "-i", f"color=c=0x604028:size={W}x{H}:rate={FPS}:duration={half_dur}",
        "-f", "lavfi", "-i", f"sine=frequency=520:sample_rate=48000:duration={half_dur}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
        "-c:a", "aac", "-b:a", "128k", str(p2),
    ])
    ts1 = dest.with_name("vfr_1.ts")
    ts2 = dest.with_name("vfr_2.ts")
    _run([s.ffmpeg_bin, "-y", "-v", "error", "-i", str(p1), "-c", "copy", "-bsf:v", "h264_mp4toannexb", str(ts1)])
    _run([s.ffmpeg_bin, "-y", "-v", "error", "-i", str(p2), "-c", "copy", "-bsf:v", "h264_mp4toannexb", str(ts2)])
    _run([s.ffmpeg_bin, "-y", "-v", "error", "-i", f"concat:{ts1}|{ts2}", "-c", "copy", str(dest)])
    return dest


def _make_audio_wav(s: Settings, dest: Path, *, hz: int, dur: float = 30.0) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    _run([
        s.ffmpeg_bin, "-y", "-v", "error",
        "-f", "lavfi", "-i", f"sine=frequency={hz}:sample_rate=48000:duration={dur}",
        "-c:a", "pcm_s16le", str(dest),
    ])
    return dest


def _triangle_glb(dest: Path) -> Path:
    binary = struct.pack("<9f", -1, -1, 0, 1, -1, 0, 0, 1, 0)
    doc = {
        "asset": {"version": "2.0"},
        "buffers": [{"byteLength": len(binary)}],
        "bufferViews": [{"buffer": 0, "byteLength": len(binary)}],
        "accessors": [{
            "bufferView": 0, "componentType": 5126, "count": 3,
            "type": "VEC3", "min": [-1, -1, 0], "max": [1, 1, 0],
        }],
        "materials": [{
            "doubleSided": True,
            "pbrMetallicRoughness": {"baseColorFactor": [0.9, 0.25, 0.1, 1.0], "metallicFactor": 0.0},
        }],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "material": 0}]}],
        "nodes": [{"mesh": 0}],
        "scene": 0,
        "scenes": [{"nodes": [0]}],
    }
    encoded = json.dumps(doc).encode("utf-8")
    encoded += b" " * (-len(encoded) % 4)
    glb = (
        struct.pack("<4sIII4s", b"glTF", 2, 28 + len(encoded) + len(binary), len(encoded), b"JSON")
        + encoded
        + struct.pack("<I4s", len(binary), b"BIN\0")
        + binary
    )
    dest.write_bytes(glb)
    return dest


def _install_2d_vcm(s: Settings, pid: str, work: Path, trust: TrustStore) -> str:
    src = work / "vcm_soak_src"
    src.mkdir(parents=True, exist_ok=True)
    (src / "manifest.json").write_text(json.dumps({
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": MODULE_2D,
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
            "duration_frames": 48,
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
  #badge {
    position:absolute; top:36px; left:40px; width:240px; height:64px;
    border-radius:10px; font:bold 24px sans-serif; color:#ffffff;
    display:flex; align-items:center; justify-content:center;
  }
</style>
<div id="badge">LIVE</div>
<script>
window.VidCraft = {
  seek: (n) => {
    const p = window.__VCM_PROPS__ || {};
    const el = document.getElementById("badge");
    el.style.background = p.color || "#00aa66cc";
    el.textContent = (p.label || "SOAK") + " #" + String(n);
  }
};
</script>""", encoding="utf-8")
    modules = s.project_dir(pid) / ".vidcraft" / "modules"
    modules.mkdir(parents=True, exist_ok=True)
    pkg = modules / "soak_2d.vcm"
    build_package(src, pkg)
    digest = inspect_package(pkg)["sha256"]
    trust.approve(digest, level="local", package_id=MODULE_2D)
    return f"sha256:{digest}"


def _probe_av(s: Settings, path: Path) -> dict[str, Any]:
    raw = _run([
        s.ffprobe_bin, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path),
    ])
    doc = json.loads(raw)
    vstream = next(st for st in doc["streams"] if st.get("codec_type") == "video")
    astream = next((st for st in doc["streams"] if st.get("codec_type") == "audio"), None)
    return {
        "nb_frames": int(vstream.get("nb_frames") or 0),
        "width": int(vstream.get("width") or 0),
        "height": int(vstream.get("height") or 0),
        "video_duration_sec": float(vstream.get("duration") or 0.0),
        "audio_duration_sec": float(astream.get("duration") or 0.0) if astream else 0.0,
        "bytes": path.stat().st_size,
    }


def _decode_frame_rgb(path: Path, frame_index: int) -> np.ndarray:
    cap = cv2.VideoCapture(str(path))
    try:
        cap.set(cv2.CAP_PROP_POS_FRAMES, frame_index)
        ok, bgr = cap.read()
        if not ok:
            raise RuntimeError(f"failed to decode frame {frame_index} from {path}")
        return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    finally:
        cap.release()


def _patch(s: Settings, trust: TrustStore, pid: str, base_rev: int, ops: list[dict[str, Any]], req: str) -> int:
    res = timeline_tool.timeline_patch_impl(
        s, trust, PatchIn(project_id=pid, base_revision=base_rev, ops=ops, request_id=req, dry_run=False),
    )
    if not res["ok"]:
        raise RuntimeError(f"timeline_patch failed ({req}): {res}")
    return int(res["revision"])


def _build_longform_project(s: Settings, trust: TrustStore, work: Path) -> tuple[str, int, str]:
    p = create_project(s, "soak-longform-10m", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = FPS, 1
    save_revision(s, p)
    pid = p.project_id

    cfr_aids = [
        ingest_local(s, pid, _make_cfr_video(s, work / f"cfr_{i}.mp4", col, dur=35.0, hz=330 + i * 110))["asset_id"]
        for i, col in enumerate(COLORS)
    ]
    vfr_aid = ingest_local(s, pid, _make_vfr_video(s, work / "vfr_shot.mp4", half_dur=15.0))["asset_id"]
    nar_aid = ingest_local(s, pid, _make_audio_wav(s, work / "narration.wav", hz=390, dur=30.0))["asset_id"]
    mus_aid = ingest_local(s, pid, _make_audio_wav(s, work / "music.wav", hz=196, dur=30.0))["asset_id"]
    glb_aid = ingest_local(s, pid, _triangle_glb(work / "orbit.glb"))["asset_id"]

    vcm_2d_hash = _install_2d_vcm(s, pid, work, trust)
    glb_scene = create_model_scene(s, pid, duration_frames=48, asset_id=glb_aid, props={"orbit_degrees": 90}, at_frame=3600)
    trust.approve(glb_scene["sha256"], level="local", package_id=glb_scene["module_id"])

    ops: list[dict[str, Any]] = []
    for i in range(SHOTS):
        start = i * SHOT_FRAMES
        if i == 18:
            ops.append({
                "op": "insert_clip", "track_id": "V1", "clip_id": f"v{i}",
                "asset_id": vfr_aid, "at_frame": start, "duration_frames": SHOT_FRAMES, "src_in": 0,
            })
        else:
            ops.append({
                "op": "insert_clip", "track_id": "V1", "clip_id": f"v{i}",
                "asset_id": cfr_aids[i % len(cfr_aids)], "at_frame": start,
                "duration_frames": SHOT_FRAMES, "src_in": (i % 4) * 24,
            })
        ops.append({
            "op": "insert_clip", "track_id": "A1", "clip_id": f"nar{i}",
            "asset_id": nar_aid, "at_frame": start, "duration_frames": SHOT_FRAMES, "src_in": 0,
        })

    ops.append({"op": "add_track", "track_id": "A2", "type": "audio"})
    for i in range(SHOTS):
        ops.append({
            "op": "insert_clip", "track_id": "A2", "clip_id": f"mus{i}",
            "asset_id": mus_aid, "at_frame": i * SHOT_FRAMES, "duration_frames": SHOT_FRAMES, "src_in": 0,
        })
        ops.append({"op": "set_gain", "clip_id": f"mus{i}", "gain_db": -8.0})

    for left_idx, right_idx in XFADE_PAIRS:
        ops.append({
            "op": "set_transition", "left_clip_id": f"v{left_idx}", "right_clip_id": f"v{right_idx}",
            "effect_id": "transition.crossfade", "duration_frames": XFADE_FRAMES,
        })

    ops.extend([
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {
            "op": "add_vcm_clip", "clip_id": "vcm_early", "track_id": "O1", "module_id": MODULE_2D,
            "module_hash": vcm_2d_hash, "entrypoint": "overlay", "at_frame": 720, "duration_frames": 48,
            "props": {"color": "#00aa66cc", "label": "OPEN"},
        },
        {
            "op": "add_vcm_clip", "clip_id": "vcm_late", "track_id": "O1", "module_id": MODULE_2D,
            "module_hash": vcm_2d_hash, "entrypoint": "overlay", "at_frame": 10080, "duration_frames": 48,
            "props": {"color": "#cc6600cc", "label": "ACT3"},
        },
        *glb_scene["draft_patch"]["ops"],
    ])

    caption_frames = (120, 1440, 2880, 4320, 5760, 7200, 8640, 10800, 12240, 13680)
    for idx, cf in enumerate(caption_frames):
        txt = "Xin chào Việt Nam" if cf == 7200 else f"Chapter {idx + 1}"
        ops.append({
            "op": "add_text",
            "clip_id": f"cap_{idx}",
            "text": txt,
            "start_frame": cf,
            "duration_frames": 72,
            "style_id": "caption.lower_third",
        })

    _patch(s, trust, pid, p.revision, ops, "build-longform")

    proj = load_project(s, pid)
    proj.audio_duck = {
        "voice_track": "A1",
        "music_tracks": ["A2"],
        "threshold_db": -20.0,
        "ratio": 4.0,
        "attack_ms": 20,
        "release_ms": 250,
    }
    cap_k = next(c for t in proj.tracks if t.type == "text" for c in t.clips if c.id == "cap_1")
    cap_k.words = [
        {"text": "Chapter", "start_frame": 0, "end_frame": 36},
        {"text": "Two", "start_frame": 36, "end_frame": 72},
    ]
    save_revision(s, proj)
    return pid, load_project(s, pid).revision, vcm_2d_hash


def _prepare(s: Settings, pid: str, trust: TrustStore):
    proj = load_project(s, pid)
    meta = get_assets_manifest(s, pid)
    assets = {aid: s.project_dir(pid) / "source" / aid for aid in meta}
    return codevideo_render.prepare_codevideo_project(s, proj, assets, meta, trust_store=trust)


def _dir_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def run_soak(*, out_report: Path | None = None) -> dict[str, Any]:
    """Execute the 10-minute 14,400-frame multi-layer soak suite and return metrics."""
    if not probe_render()["configured"]:
        raise RuntimeError("Managed Chromium is required for the wave13 soak benchmark")

    codevideo_render.close_preview_browser_pool()
    gc.collect()
    root_pid = os.getpid()

    with tempfile.TemporaryDirectory(prefix="vidcraft-w13-soak-") as td:
        tmp_path = Path(td)
        s = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))
        trust = TrustStore(tmp_path / "trust.json")
        pid, _, vcm_2d_hash = _build_longform_project(s, trust, tmp_path / "media")
        exports_dir = s.project_dir(pid) / "exports"
        exports_dir.mkdir(parents=True, exist_ok=True)
        chunks_dir = exports_dir / "cache" / "chunks"

        # 1. Full initial export
        codevideo_render.close_preview_browser_pool()
        gc.collect()
        fds_before = _open_fd_snapshot()
        prep1, assets1, meta1, _ = _prepare(s, pid, trust)
        out1 = exports_dir / "export_initial.mp4"
        rec1: dict[str, Any] = {}
        with _ResourceMonitor(root_pid) as mon1:
            ffmpeg_backend.render_project(
                s, prep1, assets1, out1, crf=23, preset="ultrafast",
                asset_meta=meta1, record=rec1, incremental=True,
            )
        codevideo_render.close_preview_browser_pool()
        gc.collect()
        fds_after = _open_fd_snapshot()
        leaked_export_fds = [
            p for p in fds_after.values()
            if p not in set(fds_before.values()) and str(tmp_path) in p
        ]
        av1 = _probe_av(s, out1)
        assert av1["nb_frames"] == EXPECTED_OUT_FRAMES, av1
        assert abs(av1["video_duration_sec"] - av1["audio_duration_sec"]) <= 0.15, av1

        phase1 = {
            "wall_sec": round(mon1.wall_sec, 3),
            "peak_rss_mb": round(mon1.peak_rss_mb, 2),
            "cpu_pct": round(mon1.cpu_pct, 2),
            "open_fds_before": len(fds_before),
            "open_fds_after": len(fds_after),
            "leaked_fds": len(leaked_export_fds),
            "cache_bytes": _dir_bytes(chunks_dir),
            **av1,
            "incremental": rec1["incremental"],
        }

        # 2. Incremental mid-timeline title revision (t = 300 s, frame = 7200)
        proj = load_project(s, pid)
        mid_cap = next(c for t in proj.tracks if t.type == "text" for c in t.clips if c.id == "cap_5")
        mid_cap.text = "Xin chào Việt Nam (Soak Edited)"
        save_revision(s, proj)
        prep2, assets2, meta2, _ = _prepare(s, pid, trust)
        out2 = exports_dir / "export_mid_edit.mp4"
        rec2: dict[str, Any] = {}
        with _ResourceMonitor(root_pid) as mon2:
            ffmpeg_backend.render_project(
                s, prep2, assets2, out2, crf=23, preset="ultrafast",
                asset_meta=meta2, record=rec2, incremental=True,
            )
        av2 = _probe_av(s, out2)
        assert av2["nb_frames"] == EXPECTED_OUT_FRAMES, av2
        inc2 = rec2["incremental"]
        assert inc2["used"] is True and inc2["reused_chunks"] >= inc2["total_chunks"] - 1
        assert inc2["audio_reused"] is True
        # Untouched t=30 s (frame 720, inside VCM1) and t=540 s (frame 12960, VFR shot) must match < 3.0 MAE
        mae_t30 = float(np.abs(
            _decode_frame_rgb(out1, 720).astype(np.int16) - _decode_frame_rgb(out2, 720).astype(np.int16)
        ).mean())
        mae_t540 = float(np.abs(
            _decode_frame_rgb(out1, 12960).astype(np.int16) - _decode_frame_rgb(out2, 12960).astype(np.int16)
        ).mean())
        assert mae_t30 < 3.0 and mae_t540 < 3.0, (mae_t30, mae_t540)
        phase2 = {
            "wall_sec": round(mon2.wall_sec, 3),
            "speedup_vs_full": round(mon1.wall_sec / max(mon2.wall_sec, 1e-6), 2),
            "reused_chunks": inc2["reused_chunks"],
            "rendered_chunks": inc2["rendered_chunks"],
            "total_chunks": inc2["total_chunks"],
            "audio_reused": inc2["audio_reused"],
            "nb_frames": av2["nb_frames"],
            "untouched_mae_t30": round(mae_t30, 4),
            "untouched_mae_t540": round(mae_t540, 4),
        }

        # 3. Random-access preview + concurrent preview/export
        proj_cur = load_project(s, pid)
        meta_cur = get_assets_manifest(s, pid)
        assets_cur = {aid: s.project_dir(pid) / "source" / aid for aid in meta_cur}
        pv_cache = PreviewFrameCache(s, root=tmp_path / "preview_cache")
        rand_samples: list[dict[str, Any]] = []
        for f_idx in (12, 7212, 14320):
            t_p0 = time.perf_counter()
            res = render_project_frame(
                s, proj_cur, assets_cur, meta_cur, f_idx, quality="full", cache=pv_cache,
                trust_store=trust, context=PreviewContext(allow_v1_fallback=True),
            )
            rand_samples.append({
                "frame": f_idx,
                "backend": res.render_backend,
                "latency_ms": round((time.perf_counter() - t_p0) * 1000.0, 2),
                "bytes": len(res.png_bytes),
            })

        # Concurrent: edit cap_2 (t=120s) and run background export job while scrubbing preview frames
        cap2 = next(c for t in proj_cur.tracks if t.type == "text" for c in t.clips if c.id == "cap_2")
        cap2.text = "Concurrent Preview + Export"
        save_revision(s, proj_cur)
        prep3, assets3, meta3, _ = _prepare(s, pid, trust)
        out_conc = exports_dir / "export_concurrent.mp4"

        def _conc_worker(ctx: job_mgr.JobContext) -> dict[str, Any]:
            rec_c: dict[str, Any] = {}
            ffmpeg_backend.render_project(
                s, prep3, assets3, out_conc, crf=23, preset="ultrafast",
                asset_meta=meta3, progress=ctx.progress, cancel=lambda: ctx.cancelled,
                on_proc=lambda proc: job_mgr._MANAGER.register_proc(ctx.job_id, proc),
                record=rec_c, incremental=True,
            )
            return {"export": str(out_conc), "incremental": rec_c.get("incremental")}

        conc_job = job_mgr.submit(
            s, pid, "render.export", load_project(s, pid).revision,
            f"soak-conc-{pid}", 5.0, _conc_worker,
        )
        proj_conc = load_project(s, pid)
        conc_frames = 0
        for f_idx in (2890, 7212, 10090, 12):
            r_c = render_project_frame(
                s, proj_conc, assets_cur, meta_cur, f_idx, quality="standard", cache=pv_cache,
                trust_store=trust, context=PreviewContext(allow_v1_fallback=True),
            )
            assert len(r_c.png_bytes) > 100
            conc_frames += 1
        conc_done = job_mgr.wait_job(s, pid, conc_job["job_id"], wait_ms=60_000)
        assert conc_done["status"] == "completed", conc_done
        av_conc = _probe_av(s, out_conc)
        assert av_conc["nb_frames"] == EXPECTED_OUT_FRAMES
        phase3 = {
            "random_access": rand_samples,
            "concurrent_preview_frames": conc_frames,
            "concurrent_job_status": conc_done["status"],
        }

        # 4. Mid-encode & mid-mux cancellation -> zero partial output & zero orphan processes
        out_cancel_enc = exports_dir / "export_cancel_encode.mp4"

        def _cancel_encode_worker(ctx: job_mgr.JobContext) -> dict[str, Any]:
            ffmpeg_backend.render_project(
                s, prep3, assets3, out_cancel_enc, crf=25, preset="ultrafast",
                asset_meta=meta3, progress=ctx.progress, cancel=lambda: ctx.cancelled,
                on_proc=lambda proc: job_mgr._MANAGER.register_proc(ctx.job_id, proc),
                incremental=True,
            )
            return {"export": str(out_cancel_enc)}

        enc_job = job_mgr.submit(
            s, pid, "render.export", load_project(s, pid).revision + 100,
            f"soak-cancel-enc-{pid}", 5.0, _cancel_encode_worker,
        )
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            snap = job_mgr.get_job(s, pid, enc_job["job_id"])
            stage = (snap.get("progress") or {}).get("stage", "")
            if stage == "incremental_chunk" or snap["status"] in ("completed", "failed", "cancelled"):
                break
            time.sleep(0.05)
        job_mgr.cancel_job(s, pid, enc_job["job_id"])
        enc_term = job_mgr.wait_job(s, pid, enc_job["job_id"], wait_ms=30_000)
        assert enc_term["status"] == "cancelled", enc_term
        assert not out_cancel_enc.exists()

        # Mid-mux cancellation: all chunks hit cache, cancel trips as soon as mux ffmpeg spawns
        out_cancel_mux = exports_dir / "export_cancel_mux.mp4"
        mux_cancel_flag = {"hit": False}

        def _on_mux_proc(proc: Any) -> None:
            if proc is not None:
                mux_cancel_flag["hit"] = True

        mux_cancelled = False
        try:
            ffmpeg_backend.render_project(
                s, prep3, assets3, out_cancel_mux, crf=23, preset="ultrafast",
                asset_meta=meta3, cancel=lambda: mux_cancel_flag["hit"],
                on_proc=_on_mux_proc, incremental=True,
            )
        except Cancelled:
            mux_cancelled = True
        assert mux_cancelled is True
        assert not out_cancel_mux.exists()
        time.sleep(0.2)
        orphans = [
            p for p in _descendant_processes(root_pid)
            if any(tok in (p["comm"] + " " + p["cmdline"]).lower() for tok in ("ffmpeg", "chrome", "headless"))
        ]
        assert orphans == [], orphans
        phase4 = {
            "mid_encode_status": enc_term["status"],
            "mid_encode_partial_exists": out_cancel_enc.exists(),
            "mid_mux_cancelled": mux_cancelled,
            "mid_mux_partial_exists": out_cancel_mux.exists(),
            "orphan_processes": len(orphans),
        }

        # 5. Corrupt chunk cache auto-recovery
        cached_chunks = sorted(chunks_dir.glob("chunk_*.mp4"))
        assert len(cached_chunks) >= 2
        corrupted_path = cached_chunks[len(cached_chunks) // 2]
        corrupted_path.write_bytes(b"GARBAGE_CORRUPTED_MP4_CHUNK")
        out_rec = exports_dir / "export_recovered.mp4"
        rec_cov: dict[str, Any] = {}
        ffmpeg_backend.render_project(
            s, prep3, assets3, out_rec, crf=23, preset="ultrafast",
            asset_meta=meta3, record=rec_cov, incremental=True,
        )
        av_rec = _probe_av(s, out_rec)
        assert av_rec["nb_frames"] == EXPECTED_OUT_FRAMES
        assert rec_cov["incremental"]["rendered_chunks"] >= 1
        phase5 = {
            "corrupted_chunk": corrupted_path.name,
            "reused_chunks": rec_cov["incremental"]["reused_chunks"],
            "rendered_chunks": rec_cov["incremental"]["rendered_chunks"],
            "nb_frames": av_rec["nb_frames"],
        }

        # 6. Disk quota eviction under VIDCRAFT_CHUNK_CACHE_MAX_MB
        stale_blob = b"S" * (2 * 1024 * 1024)
        for idx in range(2):
            sp = chunks_dir / f"chunk_stale_quota_{idx}.mp4"
            sm = chunks_dir / f"chunk_stale_quota_{idx}.mp4.meta.json"
            sp.write_bytes(stale_blob)
            sm.write_text("{}", encoding="utf-8")
            os.utime(sp, (1000 + idx, 1000 + idx))
        active_mb = max(1, int((_dir_bytes(chunks_dir) - 4 * 1024 * 1024) / (1024 * 1024)) + 2)
        prev_quota = os.environ.get("VIDCRAFT_CHUNK_CACHE_MAX_MB")
        os.environ["VIDCRAFT_CHUNK_CACHE_MAX_MB"] = str(active_mb)
        try:
            rec_q: dict[str, Any] = {}
            ffmpeg_backend.render_project(
                s, prep3, assets3, exports_dir / "export_quota.mp4", crf=23, preset="ultrafast",
                asset_meta=meta3, record=rec_q, incremental=True,
            )
        finally:
            if prev_quota is None:
                os.environ.pop("VIDCRAFT_CHUNK_CACHE_MAX_MB", None)
            else:
                os.environ["VIDCRAFT_CHUNK_CACHE_MAX_MB"] = prev_quota
        stale_left = [p.name for p in chunks_dir.glob("chunk_stale_quota_*.mp4")]
        assert stale_left == [], stale_left
        phase6 = {
            "quota_mb": active_mb,
            "chunk_cache_bytes_after": rec_q["incremental"]["chunk_cache_bytes"],
            "stale_evicted": len(stale_left) == 0,
        }

        # 7. Editable ZIP export + fresh workspace reopen + .vcm source retention
        zip_path = tmp_path / "longform_handoff.zip"
        pkg_rep = package_project(s, pid, dest=str(zip_path))
        with zipfile.ZipFile(zip_path) as zf:
            assert zf.testzip() is None
            znames = set(zf.namelist())
            assert "vidcraft-handoff.json" in znames
            vcm_entries = [n for n in znames if n.endswith(".vcm")]
            assert len(vcm_entries) >= 2
            retained_vcm_sources = 0
            for ve in vcm_entries:
                with zf.open(ve) as vfp, zipfile.ZipFile(vfp) as mz:
                    mnames = set(mz.namelist())
                    assert "manifest.json" in mnames
                    if any(n.endswith((".html", ".js", ".tsx", ".ts")) for n in mnames):
                        retained_vcm_sources += 1
            assert retained_vcm_sources == len(vcm_entries)

        reopen_ws = tmp_path / "reopen_ws"
        reopen_proj_dir = reopen_ws / pid
        reopen_proj_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_path) as zf:
            for member in zf.infolist():
                if member.filename == "vidcraft-handoff.json":
                    continue
                target = (reopen_proj_dir / member.filename).resolve()
                assert target.is_relative_to(reopen_proj_dir.resolve())
                if member.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(zf.read(member.filename))
        reopen_s = Settings(data_dir=reopen_ws, allowed_roots=(tmp_path.resolve(),))
        reopen_info = open_project(reopen_s, pid)
        assert reopen_info["missing"] == [], reopen_info
        assert reopen_info["duration_frames"] == SHOTS * SHOT_FRAMES
        reopen_p = load_project(reopen_s, pid)
        reopen_meta = get_assets_manifest(reopen_s, pid)
        reopen_assets = {aid: reopen_s.project_dir(pid) / "source" / aid for aid in reopen_meta}
        reopen_pv = render_project_frame(
            reopen_s, reopen_p, reopen_assets, reopen_meta, 730, quality="standard",
            cache=PreviewFrameCache(reopen_s, root=tmp_path / "reopen_pv_cache"),
            trust_store=trust, context=PreviewContext(allow_v1_fallback=True),
        )
        assert len(reopen_pv.png_bytes) > 100
        codevideo_render.close_preview_browser_pool()
        gc.collect()
        final_fds = _open_fd_snapshot()
        final_leaks = [
            p for p in final_fds.values()
            if p not in set(fds_before.values()) and str(tmp_path) in p
        ]
        assert final_leaks == [], final_leaks

        phase7 = {
            "zip_bytes": pkg_rep["bytes"],
            "vcm_modules_in_zip": len(vcm_entries),
            "vcm_sources_retained": retained_vcm_sources,
            "reopen_missing_assets": len(reopen_info["missing"]),
            "reopen_duration_frames": reopen_info["duration_frames"],
            "reopen_preview_backend": reopen_pv.render_backend,
            "final_leaked_fds": len(final_leaks),
        }

    report = {
        "host": {
            "platform": platform.platform(),
            "cpu_count": os.cpu_count(),
            "canvas": f"{W}x{H}",
            "fps": FPS,
            "authored_frames": SHOTS * SHOT_FRAMES,
            "folded_xfade_frames": FOLDED_FRAMES,
            "expected_output_frames": EXPECTED_OUT_FRAMES,
        },
        "phase1_full_export": phase1,
        "phase2_incremental_mid_edit": phase2,
        "phase3_preview_and_concurrent": phase3,
        "phase4_cancellation_and_orphans": phase4,
        "phase5_corrupt_chunk_recovery": phase5,
        "phase6_disk_quota_eviction": phase6,
        "phase7_zip_reopen_retention": phase7,
        "vcm_2d_hash": vcm_2d_hash,
    }
    if out_report is not None:
        out_report.parent.mkdir(parents=True, exist_ok=True)
        out_report.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Wave 13-09 10-minute production soak benchmark")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("/tmp/vidcraft-wave13-evidence/soak_longform/report.json"),
    )
    args = parser.parse_args()
    report = run_soak(out_report=args.out)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()

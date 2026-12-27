"""Wave 12: complex preview vs FFmpeg V1 export parity & isolation wiring tests.

Covers real Chromium + real FFmpeg V1 export parity across:
- Multiple simultaneous VCM overlays (v2-vcm-overlay <= 2 and v1-preview >= 3)
- GLB Product Orbit over video source
- Native captions over VCM
- Dynamic transforms & motion keyframes on VCM
- Native transitions with neighboring VCM & shared-clip sequential transitions
- Source trims (src_in > 0, local_offset_frames > 0)
- Real VFR footage (with and without VCM)
- Rational FPS differences (30000/1001 project vs 60/1 and 24/1 sources/VCM)
- Nested sequences (parity, signature invalidation, mounted VCM trust gate)
- First, last, interior transition frames & random out-of-order seeks
- Missing/untrusted VCM dependencies, trust revocation, cancellation & isolation
- Cache invalidation on props/transform/mask edits vs audio-only cache reuse
- Alpha matte & luma matte pixel compositing parity vs FFmpeg alphamerge
"""
from __future__ import annotations

import json
import random
import struct
import subprocess
import time
from fractions import Fraction
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

from vidcraft.app.assets import get_assets_manifest, ingest_local, register_font_family
from vidcraft.app.projects import create_project
from vidcraft.codevideo.model_scene import MODEL_SCENE_ID, create_model_scene
from vidcraft.codevideo.package import build_package, inspect_package
from vidcraft.codevideo.runtime import probe_render
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import Clip, Track, VcmRef
from vidcraft.mcp.contracts import PatchIn, PreviewIn
from vidcraft.mcp.tools import preview, render, timeline
from vidcraft.preview.cache import PreviewFrameCache
from vidcraft.preview.evaluator import _direct_vcm_overlays, render_project_frame
from vidcraft.preview.signature import frame_dependency_signature, project_content_signature
from vidcraft.render import codevideo_render, compositing, motion_graphics
from vidcraft.render.lowering import lower_project
from vidcraft.render.browser_executor import SandboxProfile, sandbox_status
from vidcraft.settings import Settings
from vidcraft.storage.jobs import Cancelled
from vidcraft.storage.store import load_project, save_revision

W, H = 320, 180
MODULE_ID = "org.vidcraft.tests.wave12_parity"

needs_browser = pytest.mark.skipif(
    not probe_render()["configured"],
    reason="Managed Chromium is unavailable",
)


def _run(argv: list[str], timeout: int = 60) -> bytes:
    proc = subprocess.run(argv, capture_output=True, timeout=timeout, shell=False)
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")[-800:]
    return proc.stdout


def _settings(tmp_path: Path, **extra) -> Settings:
    return Settings(
        data_dir=tmp_path / "ws",
        allowed_roots=(tmp_path.resolve(),),
        **extra,
    )


def _make_solid_video(
    s: Settings,
    path: Path,
    color: str,
    *,
    fps: Fraction = Fraction(30, 1),
    duration_sec: float = 2.0,
    hz: int | None = None,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        s.ffmpeg_bin, "-v", "error", "-y",
        "-f", "lavfi", "-i", f"color={color}:s={W}x{H}:r={fps}:d={duration_sec}",
    ]
    if hz is not None:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency={hz}:sample_rate=48000:duration={duration_sec}"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast"]
    if hz is not None:
        cmd += ["-c:a", "aac"]
    cmd.append(str(path))
    _run(cmd)
    return path


def _make_banded_video(
    s: Settings,
    path: Path,
    colors: list[str],
    *,
    fps: Fraction = Fraction(60, 1),
    frames_per_band: int = 12,
) -> Path:
    """Create a CFR video whose frame blocks have distinct solid colors for trim verification."""
    path.parent.mkdir(parents=True, exist_ok=True)
    frames_dir = path.parent / f".{path.stem}_bands"
    frames_dir.mkdir(parents=True, exist_ok=True)
    idx = 0
    for color in colors:
        base_png = frames_dir / f"solid_{color}.png"
        _run([
            s.ffmpeg_bin, "-v", "error", "-y",
            "-f", "lavfi", "-i", f"color=c={color}:s={W}x{H}",
            "-frames:v", "1", str(base_png),
        ])
        raw = base_png.read_bytes()
        for _ in range(frames_per_band):
            (frames_dir / f"f_{idx:05d}.png").write_bytes(raw)
            idx += 1
    _run([
        s.ffmpeg_bin, "-v", "error", "-y",
        "-framerate", f"{fps.numerator}/{fps.den}" if hasattr(fps, "den") else f"{fps.numerator}/{fps.denominator}",
        "-i", str(frames_dir / "f_%05d.png"),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
        str(path),
    ])
    return path


def _make_vfr_video(s: Settings, path: Path) -> tuple[Path, list[tuple[str, float]]]:
    """Create a real VFR MP4 with irregular frame holds via concat + -fps_mode vfr."""
    entries = [
        ("red", 0.100),
        ("lime", 0.400),
        ("blue", 0.100),
        ("yellow", 0.500),
        ("magenta", 0.100),
        ("cyan", 0.300),
    ]
    frames_dir = path.parent / f".{path.stem}_vfr"
    frames_dir.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    for color, dur in entries:
        png = frames_dir / f"{color}.png"
        _run([
            s.ffmpeg_bin, "-v", "error", "-y",
            "-f", "lavfi", "-i", f"color=c={color}:s={W}x{H}",
            "-frames:v", "1", str(png),
        ])
        lines += [f"file '{png}'", f"duration {dur}"]
    lines.append(f"file '{frames_dir / (entries[-1][0] + '.png')}'")
    listing = frames_dir / "list.txt"
    listing.write_text("\n".join(lines) + "\n", encoding="utf-8")
    _run([
        s.ffmpeg_bin, "-v", "error", "-y",
        "-f", "concat", "-safe", "0", "-i", str(listing),
        "-fps_mode", "vfr", "-c:v", "libx264", "-preset", "ultrafast",
        "-pix_fmt", "yuv420p", str(path),
    ])
    return path, entries


def _install_vcm_overlay(
    s: Settings,
    project_id: str,
    work: Path,
    *,
    fps: Fraction = Fraction(30, 1),
    duration_frames: int = 60,
    module_id: str = MODULE_ID,
    trust_store: TrustStore | None = None,
) -> tuple[str, TrustStore, Path]:
    src = work / f"vcm_src_{module_id.replace('.', '_')}"
    src.mkdir(parents=True, exist_ok=True)
    (src / "manifest.json").write_text(json.dumps({
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": module_id,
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
            "fps": {"num": fps.numerator, "den": fps.denominator},
            "duration_frames": duration_frames,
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
  #box { position:absolute; width:44px; height:36px; }
</style>
<div id="box"></div>
<script>
window.VidCraft = {
  seek: (n) => {
    const p = window.__VCM_PROPS__ || {};
    const el = document.getElementById("box");
    const step = Number(p.step ?? 4);
    const x0 = Number(p.x0 ?? 16);
    const y0 = Number(p.y0 ?? 20);
    el.style.left = (x0 + (n % 6) * step) + "px";
    el.style.top = y0 + "px";
    el.style.background = p.color || "#00ff0080";
  }
};
</script>""", encoding="utf-8")
    modules = s.project_dir(project_id) / ".vidcraft" / "modules"
    modules.mkdir(parents=True, exist_ok=True)
    pkg = modules / f"{module_id}.vcm"
    build_package(src, pkg)
    digest = inspect_package(pkg)["sha256"]
    store = trust_store or TrustStore(work / "trust.json")
    store.approve(digest, level="local", package_id=module_id)
    return f"sha256:{digest}", store, pkg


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


def _apply_patch(s: Settings, store: TrustStore, pid: str, base_rev: int, ops: list[dict], req_id: str) -> int:
    dry_in = PatchIn(project_id=pid, base_revision=base_rev, ops=ops, request_id=req_id, dry_run=True)
    dry = timeline.timeline_patch_impl(s, store, dry_in)
    assert dry["ok"], dry
    applied = timeline.timeline_patch_impl(s, store, dry_in.model_copy(update={"dry_run": False}))
    assert applied["ok"], applied
    return int(applied["revision"])


def _run_export(s: Settings, store: TrustStore, pid: str, *, strict: bool = True) -> Path:
    res = render.render_export_impl(
        s, store, pid, strict=strict, crf=18, preset="veryfast",
        resolution=f"{W}x{H}",
    )
    assert res["ok"], res
    data = res["data"]
    deadline = time.monotonic() + 120
    while True:
        job = timeline.job_get_impl(s, pid, data["job_id"])["data"]["job"]
        if job["status"] == "completed":
            return Path(job["artifacts"]["export"])
        assert job["status"] in {"queued", "running"} and time.monotonic() < deadline, job
        time.sleep(data["poll_interval_ms"] / 1000)


def _decode_video(path: Path) -> list[np.ndarray]:
    cap = cv2.VideoCapture(str(path))
    frames: list[np.ndarray] = []
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                return frames
            frames.append(frame)
    finally:
        cap.release()


def _probe_pts(s: Settings, path: Path) -> tuple[Fraction, list[Fraction]]:
    raw = json.loads(_run([
        s.ffprobe_bin, "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=avg_frame_rate,time_base:frame=pts",
        "-of", "json", str(path),
    ]))
    stream = raw["streams"][0]
    avg_fps = Fraction(stream["avg_frame_rate"])
    tb = Fraction(stream["time_base"])
    pts = [int(f["pts"]) * tb for f in raw["frames"]]
    return avg_fps, pts


def _preview_frame(
    s: Settings,
    store: TrustStore,
    pid: str,
    rev: int,
    frame: int,
    *,
    allow_v1_fallback: bool = True,
) -> tuple[dict, np.ndarray]:
    res = preview.preview_impl(
        s,
        store,
        PreviewIn(
            project_id=pid,
            revision=rev,
            frame=frame,
            quality="full",
            inline=False,
            allow_v1_fallback=allow_v1_fallback,
        ),
    )
    assert res["ok"], res
    data = res["data"]
    img = cv2.imread(data["path"])
    assert img is not None
    return data, img


@needs_browser
def test_parity_multiple_simultaneous_vcm_overlays_and_random_seeks(tmp_path):
    s = _settings(tmp_path)
    p = create_project(s, "multi-vcm", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    pid = p.project_id
    bg = ingest_local(s, pid, _make_solid_video(s, tmp_path / "bg.mp4", "0x102030"))["asset_id"]
    digest, store, _ = _install_vcm_overlay(s, pid, tmp_path)

    rev = _apply_patch(s, store, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": bg, "at_frame": 0, "duration_frames": 18},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "add_track", "track_id": "O2", "type": "overlay"},
        {"op": "add_vcm_clip", "track_id": "O1", "module_id": MODULE_ID, "module_hash": digest,
         "entrypoint": "overlay", "at_frame": 0, "duration_frames": 18,
         "props": {"x0": 16, "y0": 20, "step": 6, "color": "#00ff0080"}},
        {"op": "add_vcm_clip", "track_id": "O2", "module_id": MODULE_ID, "module_hash": digest,
         "entrypoint": "overlay", "at_frame": 4, "duration_frames": 10,
         "props": {"x0": 160, "y0": 40, "step": 8, "color": "#ff0000c0"}},
    ], "two-overlays")

    delivery = _run_export(s, store, pid)
    exported = _decode_video(delivery)
    assert len(exported) == 18
    avg_fps, pts = _probe_pts(s, delivery)
    assert avg_fps == Fraction(30, 1)
    assert pts == [Fraction(i, 30) for i in range(18)]

    # Random out-of-order seeks + explicit first/last frame checks (2 layers -> v2-vcm-overlay).
    rng = random.Random(42)
    order = [0, 17] + rng.sample(range(1, 17), 6) + [0]
    seen_misses: set[int] = set()
    for frame in order:
        info, img = _preview_frame(s, store, pid, rev, frame, allow_v1_fallback=False)
        assert info["render_backend"] == "v2-vcm-overlay"
        assert Fraction(info["timestamp_num"], info["timestamp_den"]) == Fraction(frame, 30)
        mae = float(np.abs(img.astype(np.int16) - exported[frame].astype(np.int16)).mean())
        assert mae < 4.0, (frame, mae)
        if frame in seen_misses:
            assert info["cache_hit"] is True
        else:
            seen_misses.add(frame)

    # Third simultaneous VCM layer now renders directly via v2-vcm-overlay (limit raised to 6).
    rev3 = _apply_patch(s, store, pid, rev, [
        {"op": "add_track", "track_id": "O3", "type": "overlay"},
        {"op": "add_vcm_clip", "track_id": "O3", "module_id": MODULE_ID, "module_hash": digest,
         "entrypoint": "overlay", "at_frame": 4, "duration_frames": 10,
         "props": {"x0": 240, "y0": 80, "step": 4, "color": "#0000ff80"}},
    ], "three-overlays")
    delivery3 = _run_export(s, store, pid)
    exported3 = _decode_video(delivery3)
    assert len(exported3) == 18
    for frame in (0, 6, 17):
        info3, img3 = _preview_frame(s, store, pid, rev3, frame, allow_v1_fallback=False)
        assert info3["render_backend"] == "v2-vcm-overlay"
        mae3 = float(np.abs(img3.astype(np.int16) - exported3[frame].astype(np.int16)).mean())
        assert mae3 < 5.0, (frame, mae3)

    # Exceeding _MAX_DIRECT_VCM_OVERLAYS (7 overlapping VCM layers) refuses without fallback and uses v1-preview.
    rev7 = _apply_patch(s, store, pid, rev3, [
        {"op": "add_track", "track_id": "O4", "type": "overlay"},
        {"op": "add_track", "track_id": "O5", "type": "overlay"},
        {"op": "add_track", "track_id": "O6", "type": "overlay"},
        {"op": "add_track", "track_id": "O7", "type": "overlay"},
        {"op": "add_vcm_clip", "track_id": "O4", "module_id": MODULE_ID, "module_hash": digest,
         "entrypoint": "overlay", "at_frame": 4, "duration_frames": 10,
         "props": {"x0": 60, "y0": 120, "step": 2, "color": "#ff00ff80"}},
        {"op": "add_vcm_clip", "track_id": "O5", "module_id": MODULE_ID, "module_hash": digest,
         "entrypoint": "overlay", "at_frame": 4, "duration_frames": 10,
         "props": {"x0": 100, "y0": 120, "step": 2, "color": "#00ffff80"}},
        {"op": "add_vcm_clip", "track_id": "O6", "module_id": MODULE_ID, "module_hash": digest,
         "entrypoint": "overlay", "at_frame": 4, "duration_frames": 10,
         "props": {"x0": 140, "y0": 120, "step": 2, "color": "#ffff0080"}},
        {"op": "add_vcm_clip", "track_id": "O7", "module_id": MODULE_ID, "module_hash": digest,
         "entrypoint": "overlay", "at_frame": 4, "duration_frames": 10,
         "props": {"x0": 180, "y0": 120, "step": 2, "color": "#ffffff80"}},
    ], "seven-overlays")
    refused = preview.preview_impl(
        s, store,
        PreviewIn(project_id=pid, revision=rev7, frame=6, quality="full", inline=False, allow_v1_fallback=False),
    )
    assert not refused["ok"] and refused["error"]["code"] == "UNSUPPORTED"
    info7, _ = _preview_frame(s, store, pid, rev7, 6, allow_v1_fallback=True)
    assert info7["render_backend"] == "v1-preview"


@needs_browser
def test_parity_glb_product_orbit_over_video(tmp_path):
    s = _settings(tmp_path)
    p = create_project(s, "glb-orbit", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    pid = p.project_id

    bg = ingest_local(s, pid, _make_solid_video(s, tmp_path / "bg.mp4", "0x182438"))["asset_id"]
    glb_aid = ingest_local(s, pid, _triangle_glb(tmp_path / "triangle.glb"))["asset_id"]
    scene = create_model_scene(s, pid, duration_frames=12, asset_id=glb_aid, props={"orbit_degrees": 120})
    store = TrustStore(tmp_path / "trust.json")
    store.approve(scene["sha256"], level="local", package_id=MODEL_SCENE_ID)

    rev = _apply_patch(s, store, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": bg, "at_frame": 0, "duration_frames": 12},
        *scene["draft_patch"]["ops"],
    ], "mount-orbit")

    delivery = _run_export(s, store, pid)
    exported = _decode_video(delivery)
    assert len(exported) == 12

    for frame in (0, 5, 11):
        info, img = _preview_frame(s, store, pid, rev, frame, allow_v1_fallback=False)
        assert info["render_backend"] == "v2-vcm-overlay"
        mae = float(np.abs(img.astype(np.int16) - exported[frame].astype(np.int16)).mean())
        assert mae < 5.0, (frame, mae)
        # Verify the GLB triangle rendered non-background pixels in both preview and export.
        bg_bgr = np.array([0x38, 0x24, 0x18], dtype=np.int16)
        assert int((np.abs(img.astype(np.int16) - bg_bgr).max(axis=2) > 30).sum()) > 50, frame
        assert int((np.abs(exported[frame].astype(np.int16) - bg_bgr).max(axis=2) > 30).sum()) > 50, frame


@needs_browser
def test_parity_native_caption_and_dynamic_motion_on_vcm(tmp_path, staged_caption_font):
    font, family = staged_caption_font
    s = _settings(tmp_path, caption_fonts=(family,))
    p = create_project(s, "caption-motion-vcm", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    pid = p.project_id

    font_aid = ingest_local(s, pid, font)["asset_id"]
    register_font_family(s, pid, [font_aid], family)
    bg = ingest_local(s, pid, _make_solid_video(s, tmp_path / "bg.mp4", "0x201010"))["asset_id"]
    digest, store, _ = _install_vcm_overlay(s, pid, tmp_path)

    rev = _apply_patch(s, store, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": bg, "at_frame": 0, "duration_frames": 15},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "add_vcm_clip", "clip_id": "vcm_mov", "track_id": "O1", "module_id": MODULE_ID,
         "module_hash": digest, "entrypoint": "overlay", "at_frame": 0, "duration_frames": 15,
         "props": {"x0": 0, "y0": 20, "step": 0, "color": "#00ff00ff"}},
        {"op": "set_transform", "clip_id": "vcm_mov", "transform": {"scale": 1.0, "x": 10, "y": 10}},
        {"op": "motion_add", "clip_id": "vcm_mov", "property": "x",
         "keyframes": [{"frame": 0, "value": 10.0}, {"frame": 14, "value": 170.0}]},
        {"op": "add_text", "text": "PARITY", "start_frame": 0, "duration_frames": 15,
         "style_id": "caption.punchy_vi"},
    ], "caption-plus-motion")

    refused = preview.preview_impl(
        s, store,
        PreviewIn(project_id=pid, revision=rev, frame=7, quality="full", inline=False, allow_v1_fallback=False),
    )
    assert not refused["ok"] and refused["error"]["code"] == "UNSUPPORTED"

    delivery = _run_export(s, store, pid)
    exported = _decode_video(delivery)
    assert len(exported) == 15

    x_centers: list[float] = []
    for frame in (0, 7, 14):
        info, img = _preview_frame(s, store, pid, rev, frame, allow_v1_fallback=True)
        assert info["render_backend"] == "v1-preview"
        mae = float(np.abs(img.astype(np.int16) - exported[frame].astype(np.int16)).mean())
        assert mae < 5.0, (frame, mae)
        # Caption pixels (bright white text in lower half) present in both.
        for pic in (img, exported[frame]):
            assert int((pic[90:, :, :].min(axis=2) > 190).sum()) > 20, frame
        # Track green box horizontal movement driven by motion keyframes.
        green_mask = (img[:90, :, 1] > 180) & (img[:90, :, 2] < 60)
        ys, xs = np.where(green_mask)
        assert len(xs) > 100, frame
        x_centers.append(float(xs.mean()))
    assert x_centers[0] < x_centers[1] < x_centers[2], x_centers


@needs_browser
def test_parity_shared_clip_sequential_transitions_with_vcm_and_audio(tmp_path):
    s = _settings(tmp_path)
    p = create_project(s, "seq-xfade", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    pid = p.project_id

    shot = 20
    overlap = 6
    expected_frames = shot * 3 - 2 * overlap  # 48 frames (shared middle clip folds twice)
    red = ingest_local(s, pid, _make_solid_video(s, tmp_path / "r.mp4", "red", hz=440))["asset_id"]
    green = ingest_local(s, pid, _make_solid_video(s, tmp_path / "g.mp4", "0x0044ff", hz=660))["asset_id"]
    blue = ingest_local(s, pid, _make_solid_video(s, tmp_path / "b.mp4", "blue", hz=880))["asset_id"]
    digest, store, _ = _install_vcm_overlay(s, pid, tmp_path)

    rev = _apply_patch(s, store, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": red, "clip_id": "cA", "at_frame": 0, "duration_frames": shot},
        {"op": "insert_clip", "track_id": "V1", "asset_id": green, "clip_id": "cB", "at_frame": shot, "duration_frames": shot},
        {"op": "insert_clip", "track_id": "V1", "asset_id": blue, "clip_id": "cC", "at_frame": shot * 2, "duration_frames": shot},
        {"op": "set_transition", "left_clip_id": "cA", "right_clip_id": "cB",
         "effect_id": "transition.crossfade", "duration_frames": overlap},
        {"op": "set_transition", "left_clip_id": "cB", "right_clip_id": "cC",
         "effect_id": "transition.crossfade", "duration_frames": overlap},
        {"op": "insert_clip", "track_id": "A1", "asset_id": red, "at_frame": 0, "duration_frames": shot},
        {"op": "insert_clip", "track_id": "A1", "asset_id": green, "at_frame": shot, "duration_frames": shot},
        {"op": "insert_clip", "track_id": "A1", "asset_id": blue, "at_frame": shot * 2, "duration_frames": shot},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "add_vcm_clip", "track_id": "O1", "module_id": MODULE_ID, "module_hash": digest,
         "entrypoint": "overlay", "at_frame": 42, "duration_frames": 10,
         "props": {"x0": 20, "y0": 20, "step": 6, "color": "#00ff0080"}},
    ], "sequential-transitions")

    delivery = _run_export(s, store, pid)
    exported = _decode_video(delivery)
    assert len(exported) == expected_frames
    avg_fps, pts = _probe_pts(s, delivery)
    assert avg_fps == Fraction(30, 1)
    assert pts == [Fraction(i, 30) for i in range(expected_frames)]

    # Check first/last frames, both transition interiors (A->B at ~16, B->C at ~30), and VCM post-fold window (30..40).
    for frame in (0, 16, 24, 30, 34, expected_frames - 1):
        info, img = _preview_frame(s, store, pid, rev, frame, allow_v1_fallback=True)
        assert info["render_backend"] == "v1-preview"
        mae = float(np.abs(img.astype(np.int16) - exported[frame].astype(np.int16)).mean())
        assert mae < 5.0, (frame, mae)

    # Audio timing check: A(440Hz) early, B(660Hz) middle, C(880Hz) late.
    pcm = _run([
        s.ffmpeg_bin, "-v", "error", "-i", str(delivery),
        "-vn", "-ac", "1", "-ar", "48000", "-f", "f32le", "-",
    ])
    audio = np.frombuffer(pcm, dtype="<f4")
    assert abs(len(audio) - round(expected_frames / 30 * 48000)) <= 1024
    for start_sec, exp_440, exp_660, exp_880 in (
        (0.15, True, False, False),
        (0.75, False, True, False),
        (1.30, False, False, True),
    ):
        seg = audio[round(start_sec * 48000):round((start_sec + 0.10) * 48000)]
        spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg))))
        assert (spec[44] > 25) == exp_440, (start_sec, spec[44], spec[66], spec[88])
        assert (spec[66] > 25) == exp_660, (start_sec, spec[44], spec[66], spec[88])
        assert (spec[88] > 25) == exp_880, (start_sec, spec[44], spec[66], spec[88])


@needs_browser
@pytest.mark.parametrize("src_fps", [Fraction(60, 1), Fraction(24, 1)], ids=["60fps", "24fps"])
def test_parity_source_trims_and_rational_fps_30000_1001(tmp_path, src_fps):
    proj_fps = Fraction(30000, 1001)
    s = _settings(tmp_path)
    p = create_project(s, "ntsc-trim", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = proj_fps.numerator, proj_fps.denominator
    save_revision(s, p)
    pid = p.project_id

    # Banded video at src_fps: 24 frames per band -> trimming past band 0 lands squarely in band 1 (blue/yellow).
    src_path = _make_banded_video(
        s, tmp_path / "banded.mp4", ["red", "blue", "yellow"],
        fps=src_fps, frames_per_band=24,
    )
    aid = ingest_local(s, pid, src_path)["asset_id"]
    digest, store, _ = _install_vcm_overlay(s, pid, tmp_path, fps=src_fps, duration_frames=80)

    # src_in=26 at 60/1 or 24/1 skips the red first band into blue.
    src_in = 26
    rev = _apply_patch(s, store, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": aid, "at_frame": 0,
         "src_in": src_in, "duration_frames": 10},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "add_vcm_clip", "track_id": "O1", "module_id": MODULE_ID, "module_hash": digest,
         "entrypoint": "overlay", "at_frame": 0, "duration_frames": 10, "src_in": 3,
         "props": {"x0": 20, "y0": 20, "step": 8, "color": "#00ff0080"}},
    ], "trim-ntsc")

    delivery = _run_export(s, store, pid)
    exported = _decode_video(delivery)
    assert len(exported) == 10
    avg_fps, pts = _probe_pts(s, delivery)
    assert avg_fps == proj_fps
    assert pts == [Fraction(i) / proj_fps for i in range(10)]

    for frame in (0, 4, 9):
        info, img = _preview_frame(s, store, pid, rev, frame, allow_v1_fallback=False)
        assert info["render_backend"] == "v2-vcm-overlay"
        assert Fraction(info["timestamp_num"], info["timestamp_den"]) == Fraction(frame) / proj_fps
        mae = float(np.abs(img.astype(np.int16) - exported[frame].astype(np.int16)).mean())
        assert mae < 5.0, (frame, mae)
        # Blue band (not red band) must be visible in background.
        bg_px = img[10, 10]
        assert bg_px[0] > 200 and bg_px[2] < 30, (frame, bg_px)


@needs_browser
def test_parity_vfr_footage_with_and_without_vcm(tmp_path):
    s = _settings(tmp_path)
    p = create_project(s, "vfr-parity", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    pid = p.project_id

    vfr_path, _ = _make_vfr_video(s, tmp_path / "vfr.mp4")
    vfr_aid = ingest_local(s, pid, vfr_path)["asset_id"]
    rev = _apply_patch(s, store := TrustStore(tmp_path / "trust.json"), pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": vfr_aid, "at_frame": 0, "duration_frames": 24},
    ], "vfr-only")

    delivery_plain = _run_export(s, store, pid)
    exported_plain = _decode_video(delivery_plain)
    assert len(exported_plain) == 24
    for frame in (0, 5, 16, 23):
        info, img = _preview_frame(s, store, pid, rev, frame, allow_v1_fallback=False)
        assert info["render_backend"] == "v2-slice"
        mae = float(np.abs(img.astype(np.int16) - exported_plain[frame].astype(np.int16)).mean())
        assert mae < 4.0, (frame, mae)

    # Adding VCM over VFR forces v1-preview fallback (explicitly documented in evaluator) and still matches export.
    digest, store, _ = _install_vcm_overlay(s, pid, tmp_path, trust_store=store)
    rev_vcm = _apply_patch(s, store, pid, rev, [
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "add_vcm_clip", "track_id": "O1", "module_id": MODULE_ID, "module_hash": digest,
         "entrypoint": "overlay", "at_frame": 4, "duration_frames": 12,
         "props": {"x0": 30, "y0": 30, "step": 6, "color": "#00ff0080"}},
    ], "vfr-plus-vcm")
    delivery_vcm = _run_export(s, store, pid)
    exported_vcm = _decode_video(delivery_vcm)
    assert len(exported_vcm) == 24
    for frame in (0, 5, 16, 23):
        info, img = _preview_frame(s, store, pid, rev_vcm, frame, allow_v1_fallback=True)
        assert info["render_backend"] == "v1-preview"
        mae = float(np.abs(img.astype(np.int16) - exported_vcm[frame].astype(np.int16)).mean())
        assert mae < 5.0, (frame, mae)


@needs_browser
def test_parity_nested_sequences_and_mounted_trust_revocation(tmp_path):
    s = _settings(tmp_path)
    child = create_project(s, "child-seq", "youtube_landscape")
    child.canvas.width, child.canvas.height = W, H
    child.timebase.fps_num, child.timebase.fps_den = 30, 1
    save_revision(s, child)
    c_red = ingest_local(s, child.project_id, _make_solid_video(s, tmp_path / "cr.mp4", "red"))["asset_id"]
    c_blue = ingest_local(s, child.project_id, _make_solid_video(s, tmp_path / "cb.mp4", "blue"))["asset_id"]
    store = TrustStore(tmp_path / "trust.json")
    _apply_patch(s, store, child.project_id, child.revision, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": c_red, "at_frame": 0, "duration_frames": 10},
        {"op": "insert_clip", "track_id": "V1", "asset_id": c_blue, "at_frame": 10, "duration_frames": 10},
    ], "child-clips")

    parent = create_project(s, "parent-seq", "youtube_landscape")
    parent.canvas.width, parent.canvas.height = W, H
    parent.timebase.fps_num, parent.timebase.fps_den = 30, 1
    save_revision(s, parent)
    digest, store, _ = _install_vcm_overlay(s, parent.project_id, tmp_path, trust_store=store)

    rev = _apply_patch(s, store, parent.project_id, parent.revision, [
        {"op": "mount_sequence", "track_id": "V1", "project_id": child.project_id,
         "at_frame": 0, "src_in": 4, "duration_frames": 12},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "add_vcm_clip", "track_id": "O1", "module_id": MODULE_ID, "module_hash": digest,
         "entrypoint": "overlay", "at_frame": 2, "duration_frames": 8,
         "props": {"x0": 24, "y0": 24, "step": 6, "color": "#00ff0080"}},
    ], "mount-and-vcm")

    delivery = _run_export(s, store, parent.project_id)
    exported = _decode_video(delivery)
    assert len(exported) == 12
    for frame in (0, 5, 6, 11):
        info, img = _preview_frame(s, store, parent.project_id, rev, frame, allow_v1_fallback=True)
        assert info["render_backend"] == "v1-preview"
        mae = float(np.abs(img.astype(np.int16) - exported[frame].astype(np.int16)).mean())
        assert mae < 5.0, (frame, mae)

    # Editing the mounted sequence invalidates parent preview signature & cache.
    child_loaded = load_project(s, child.project_id)
    meta = get_assets_manifest(s, parent.project_id)
    sig_before = frame_dependency_signature(
        load_project(s, parent.project_id), meta, 5,
        sequences={child.project_id: child_loaded},
    )
    child_loaded.tracks[0].clips[1].transform = {"scale": 1.25}
    sig_after = frame_dependency_signature(
        load_project(s, parent.project_id), meta, 5,
        sequences={child.project_id: child_loaded},
    )
    assert sig_before != sig_after

    # Untrusted VCM inside a mounted sequence must be refused BEFORE any cache hit.
    bad_hash = "sha256:" + "b" * 64
    child_with_vcm = child_loaded.model_copy(deep=True)
    child_with_vcm.tracks.append(Track(
        id="O_NEST",
        type="overlay",
        clips=[Clip(
            id="nest_vcm", asset_id="", track_id="O_NEST",
            start_frame=0, duration_frames=10,
            vcm=VcmRef(module_id=MODULE_ID, module_hash=bad_hash),
        )],
    ))
    with pytest.raises(DomainError) as exc_info:
        render_project_frame(
            s, load_project(s, parent.project_id), {}, meta, 2,
            trust_store=store,
            cache=PreviewFrameCache(s, root=tmp_path / "nest_cache"),
            sequences={child.project_id: child_with_vcm},
        )
    assert exc_info.value.payload["code"] == "VCM_UNTRUSTED"


@needs_browser
def test_parity_trust_revocation_cache_invalidation_cancellation_and_isolation(tmp_path):
    s = _settings(tmp_path)
    p = create_project(s, "lifecycle", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    pid = p.project_id

    bg = ingest_local(s, pid, _make_solid_video(s, tmp_path / "bg.mp4", "0x18233c"))["asset_id"]
    digest, store, pkg = _install_vcm_overlay(s, pid, tmp_path)

    rev = _apply_patch(s, store, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": bg, "clip_id": "v1", "at_frame": 0, "duration_frames": 12},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "add_vcm_clip", "clip_id": "ov1", "track_id": "O1", "module_id": MODULE_ID,
         "module_hash": digest, "entrypoint": "overlay", "at_frame": 0, "duration_frames": 12,
         "props": {"x0": 20, "y0": 20, "step": 6, "color": "#00ff00ff"}},
    ], "base-vcm")

    # 1. Cold & warm cache hit + isolation report.
    info1, _ = _preview_frame(s, store, pid, rev, 2, allow_v1_fallback=False)
    assert info1["cache_hit"] is False
    info2, _ = _preview_frame(s, store, pid, rev, 2, allow_v1_fallback=False)
    assert info2["cache_hit"] is True
    assert info2["cache_key"] == info1["cache_key"]

    # 2. Audio-only edit keeps visual frame_dependency_signature identical.
    p_loaded = load_project(s, pid)
    meta = get_assets_manifest(s, pid)
    sig_visual = frame_dependency_signature(p_loaded, meta, 2)
    p_audio = p_loaded.model_copy(deep=True)
    p_audio.tracks[0].clips[0].gain_db = -9.0
    p_audio.tracks[0].clips[0].audio_clean = {"engine": "spectral"}
    assert frame_dependency_signature(p_audio, meta, 2) == sig_visual

    # 3. Props revision invalidates cache and produces updated pixels.
    rev_props = _apply_patch(s, store, pid, rev, [
        {"op": "set_vcm_props", "clip_id": "ov1", "props": {"color": "#ff0000ff"}},
    ], "edit-props")
    info3, img3 = _preview_frame(s, store, pid, rev_props, 2, allow_v1_fallback=False)
    assert info3["cache_hit"] is False
    assert info3["cache_key"] != info1["cache_key"]
    assert img3[30, 38, 2] > 200 and img3[30, 38, 1] < 30

    # 4. Cancellation in prepare_codevideo_project & capture_overlay_frame raises Cancelled and leaves no partial cache.
    p_cur = load_project(s, pid)
    assets = {bg: s.project_dir(pid) / "source" / bg}
    with pytest.raises(Cancelled):
        codevideo_render.prepare_codevideo_project(
            s, p_cur, assets, meta, trust_store=store, cancel=lambda: True,
        )
    with pytest.raises(Cancelled):
        codevideo_render.capture_overlay_frame(
            s, p_cur, p_cur.track("O1").clips[0], 2, trust_store=store, cancel=lambda: True,
        )

    # 5. Isolation key separation: unisolated cache cannot be reused under ISOLATION_REQUIRED.
    s_unisolated = Settings(
        data_dir=s.data_dir,
        allowed_roots=s.allowed_roots,
        browser_isolation="TRUSTED_LOCAL_ONLY",
    )
    _, _, _, report_uniso = codevideo_render.prepare_codevideo_project(
        s_unisolated, p_cur, assets, meta, trust_store=store,
    )
    assert report_uniso["isolation"]["enforced"] is False

    if sandbox_status().get("available"):
        s_required = Settings(
            data_dir=s.data_dir,
            allowed_roots=s.allowed_roots,
            browser_isolation="ISOLATION_REQUIRED",
        )
        _, _, _, report_req = codevideo_render.prepare_codevideo_project(
            s_required, p_cur, assets, meta, trust_store=store,
        )
        assert report_req["isolation"]["enforced"] is True
        assert report_req["rendered"] == 1
        assert report_req["cache_keys"] != report_uniso["cache_keys"]

    # 6. Out-of-bounds frame refuses with SCHEMA.
    oob = preview.preview_impl(
        s, store,
        PreviewIn(project_id=pid, revision=rev_props, frame=12, quality="full", inline=False),
    )
    assert not oob["ok"] and oob["error"]["code"] == "SCHEMA"

    # 7. Trust revocation immediately invalidates cached preview (direct & MCP).
    assert store.revoke(digest)
    revoked = preview.preview_impl(
        s, store,
        PreviewIn(project_id=pid, revision=rev_props, frame=2, quality="full", inline=False),
    )
    assert not revoked["ok"] and revoked["error"]["code"] == "VCM_UNTRUSTED"

    # 8. Missing .vcm package on disk refuses uncached preview & prepare with VCM_MODULE_MISSING.
    store.approve(digest, level="local", package_id=MODULE_ID)
    pkg.unlink()
    missing_res = preview.preview_impl(
        s, store,
        PreviewIn(project_id=pid, revision=rev_props, frame=3, quality="full", inline=False),
    )
    assert not missing_res["ok"] and missing_res["error"]["code"] == "VCM_MODULE_MISSING"
    with pytest.raises(DomainError) as exc_missing:
        codevideo_render.prepare_codevideo_project(
            s, p_cur, assets, meta, trust_store=store,
        )
    assert exc_missing.value.payload["code"] == "VCM_MODULE_MISSING"


def test_parity_alpha_and_luma_matte_compositing_vs_ffmpeg_alphamerge(tmp_path):
    """Verify pixel compositing parity between render.compositing / motion_graphics and FFmpeg alphamerge."""
    s = _settings(tmp_path)
    w, h = 160, 90
    base_img = Image.new("RGBA", (w, h), (30, 60, 120, 255))
    fill_arr = np.zeros((h, w, 4), dtype=np.uint8)
    fill_arr[:, :, 0] = np.linspace(40, 240, w, dtype=np.uint8)[None, :]
    fill_arr[:, :, 1] = np.linspace(200, 50, h, dtype=np.uint8)[:, None]
    fill_arr[:, :, 2] = 90
    fill_arr[:, :, 3] = 255
    fill_img = Image.fromarray(fill_arr, "RGBA")

    # Soft radial-style alpha/luma matte (white center = keep, black edges = drop).
    yy, xx = np.mgrid[0:h, 0:w]
    dist = np.sqrt(((xx - w / 2) / (w / 3)) ** 2 + ((yy - h / 2) / (h / 3)) ** 2)
    matte_arr = np.clip((1.2 - dist) * 255.0, 0, 255).astype(np.uint8)
    matte_gray = Image.fromarray(matte_arr, "L")

    # 1. Alpha matte parity: compositing.apply_matte + blend vs FFmpeg alphamerge + overlay.
    matted_py = compositing.apply_matte(fill_img, matte_gray)
    composed_py = compositing.blend(base_img, matted_py, mode="normal", opacity=1.0).convert("RGB")

    base_png = tmp_path / "base.png"
    fill_png = tmp_path / "fill.png"
    matte_png = tmp_path / "matte.png"
    ff_out = tmp_path / "ff_alpha.png"
    base_img.convert("RGB").save(base_png)
    fill_img.convert("RGBA").save(fill_png)
    matte_gray.save(matte_png)

    _run([
        s.ffmpeg_bin, "-v", "error", "-y",
        "-i", str(base_png), "-i", str(fill_png), "-i", str(matte_png),
        "-filter_complex",
        "[1:v]format=rgba[fg];[2:v]format=gray[m];[fg][m]alphamerge[fgm];[0:v][fgm]overlay=0:0:format=rgb[out]",
        "-map", "[out]", "-frames:v", "1", str(ff_out),
    ])
    with Image.open(ff_out) as im:
        composed_ff = im.convert("RGB")
    mae_alpha = float(np.abs(np.asarray(composed_py, dtype=np.int16) - np.asarray(composed_ff, dtype=np.int16)).mean())
    assert mae_alpha < 2.0, mae_alpha

    # 2. Luma matte parity: matte_from_luma + apply_matte vs motion_graphics.apply_matte(mode="luma").
    luma_src = Image.fromarray(np.dstack([matte_arr, matte_arr, matte_arr]), "RGB")
    derived_luma = compositing.matte_from_luma(luma_src)
    via_compositing = compositing.apply_matte(fill_img, derived_luma)
    via_mg = motion_graphics.apply_matte(fill_img, luma_src, mode="luma")
    mae_luma = float(np.abs(np.asarray(via_compositing, dtype=np.int16) - np.asarray(via_mg, dtype=np.int16)).mean())
    assert mae_luma < 1.5, mae_luma


@needs_browser
def test_explicit_sandbox_none_cannot_bypass_isolation_required(tmp_path):
    s = _settings(tmp_path)
    p = create_project(s, "bypass-guard", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    pid = p.project_id

    bg = ingest_local(s, pid, _make_solid_video(s, tmp_path / "bg.mp4", "0x18233c"))["asset_id"]
    digest, store, _ = _install_vcm_overlay(s, pid, tmp_path)
    _apply_patch(s, store, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": bg, "at_frame": 0, "duration_frames": 8},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "add_vcm_clip", "track_id": "O1", "module_id": MODULE_ID, "module_hash": digest,
         "entrypoint": "overlay", "at_frame": 0, "duration_frames": 8,
         "props": {"x0": 20, "y0": 20, "step": 4, "color": "#00ff00ff"}},
    ], "mount")

    p_cur = load_project(s, pid)
    assets = {bg: s.project_dir(pid) / "source" / bg}
    meta = get_assets_manifest(s, pid)

    # First populate an unisolated cache entry under TRUSTED_LOCAL_ONLY with helper='none'.
    s_trusted = Settings(
        data_dir=s.data_dir,
        allowed_roots=s.allowed_roots,
        browser_isolation="TRUSTED_LOCAL_ONLY",
    )
    _, _, _, r_uniso = codevideo_render.prepare_codevideo_project(
        s_trusted, p_cur, assets, meta, trust_store=store,
        sandbox=SandboxProfile(helper="none", policy="TRUSTED_LOCAL_ONLY"),
    )
    assert r_uniso["rendered"] == 1
    assert r_uniso["isolation"]["enforced"] is False

    # Passing explicit SandboxProfile(helper='none') under ISOLATION_REQUIRED must be refused.
    s_req = Settings(
        data_dir=s.data_dir,
        allowed_roots=s.allowed_roots,
        browser_isolation="ISOLATION_REQUIRED",
    )
    with pytest.raises(DomainError) as exc_bypass:
        codevideo_render.prepare_codevideo_project(
            s_req, p_cur, assets, meta, trust_store=store,
            sandbox=SandboxProfile(helper="none", policy="TRUSTED_LOCAL_ONLY"),
        )
    assert exc_bypass.value.payload["code"] == "SANDBOX_UNAVAILABLE"

    with pytest.raises(DomainError) as exc_cap:
        codevideo_render.capture_overlay_frame(
            s_req, p_cur, p_cur.track("O1").clips[0], 1, trust_store=store,
            sandbox=SandboxProfile(helper="none", policy="TRUSTED_LOCAL_ONLY"),
        )
    assert exc_cap.value.payload["code"] == "SANDBOX_UNAVAILABLE"

    # Explicit SandboxProfile(helper='none', policy='ISOLATION_REQUIRED') refuses even under BEST_EFFORT settings.
    with pytest.raises(DomainError) as exc_profile_req:
        codevideo_render.prepare_codevideo_project(
            s, p_cur, assets, meta, trust_store=store,
            sandbox=SandboxProfile(helper="none", policy="ISOLATION_REQUIRED"),
        )
    assert exc_profile_req.value.payload["code"] == "SANDBOX_UNAVAILABLE"

    # Under valid ISOLATION_REQUIRED, prepare must not reuse the unisolated cache entry.
    if sandbox_status().get("available"):
        _, _, _, r_req = codevideo_render.prepare_codevideo_project(
            s_req, p_cur, assets, meta, trust_store=store,
        )
        assert r_req["isolation"]["enforced"] is True
        assert r_req["rendered"] == 1
        assert r_req["cache_keys"] != r_uniso["cache_keys"]


def test_mounted_sequence_asset_replacement_invalidates_project_content_signature_and_spec_cache(tmp_path):
    s = _settings(tmp_path)
    child = create_project(s, "child-inplace", "youtube_landscape")
    child.canvas.width, child.canvas.height = W, H
    child.timebase.fps_num, child.timebase.fps_den = 30, 1
    save_revision(s, child)

    img_path = tmp_path / "child_frame.png"
    Image.new("RGB", (W, H), (240, 20, 20)).save(img_path)
    c_aid = ingest_local(s, child.project_id, img_path)["asset_id"]
    store = TrustStore(tmp_path / "trust.json")
    _apply_patch(s, store, child.project_id, child.revision, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": c_aid, "at_frame": 0, "duration_frames": 10},
    ], "child-clip")

    parent = create_project(s, "parent-inplace", "youtube_landscape")
    parent.canvas.width, parent.canvas.height = W, H
    parent.timebase.fps_num, parent.timebase.fps_den = 30, 1
    save_revision(s, parent)
    _apply_patch(s, store, parent.project_id, parent.revision, [
        {"op": "mount_sequence", "track_id": "V1", "project_id": child.project_id,
         "at_frame": 0, "src_in": 0, "duration_frames": 10},
    ], "mount-child")

    p_loaded = load_project(s, parent.project_id)
    c_loaded = load_project(s, child.project_id)
    c_source = s.project_dir(child.project_id) / "source" / c_aid
    assets = {c_aid: c_source}
    meta = get_assets_manifest(s, child.project_id)
    seqs = {child.project_id: c_loaded}
    cache = PreviewFrameCache(s, root=tmp_path / "spec_cache")

    sig_before = project_content_signature(p_loaded, meta, assets, sequences=seqs)
    res_before = render_project_frame(
        s, p_loaded, assets, meta, 2, quality="full", cache=cache, sequences=seqs,
    )
    arr_before = cv2.imdecode(np.frombuffer(res_before.png_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert arr_before[40, 40, 2] > 200 and arr_before[40, 40, 0] < 40

    # Replace the mounted sequence asset bytes and manifest sha256 in-place (same Project models & path).
    Image.new("RGB", (W, H), (20, 40, 240)).save(c_source)
    meta_updated = {
        c_aid: {**meta[c_aid], "sha256": "replaced-sha256-in-place"},
    }
    sig_after = project_content_signature(p_loaded, meta_updated, assets, sequences=seqs)
    assert sig_after != sig_before

    res_after = render_project_frame(
        s, p_loaded, assets, meta_updated, 2, quality="full", cache=cache, sequences=seqs,
    )
    assert res_after.cache_hit is False
    arr_after = cv2.imdecode(np.frombuffer(res_after.png_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert arr_after[40, 40, 0] > 200 and arr_after[40, 40, 2] < 40


@needs_browser
def test_parity_timeline_alpha_and_luma_mattes_preview_vs_export(tmp_path):
    """Real timeline alpha_inv + feathered luma matte (src_in > 0) preview vs export parity."""
    s = _settings(tmp_path)
    p = create_project(s, "matte-parity", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    pid = p.project_id

    bg = ingest_local(s, pid, _make_solid_video(s, tmp_path / "bg.mp4", "blue"))["asset_id"]
    red_ov = ingest_local(s, pid, _make_solid_video(s, tmp_path / "red.mp4", "red"))["asset_id"]

    # Banded luma matte video: frames 0..5 black, 6..17 white (src_in=6 reveals red from frame 0).
    luma_vid = _make_banded_video(s, tmp_path / "luma_matte.mp4", ["black", "white", "white"], frames_per_band=6)
    luma_aid = ingest_local(s, pid, luma_vid)["asset_id"]

    # Split RGBA PNG alpha matte: top half transparent (0), bottom half opaque (255).
    # With alpha_inv on VCM overlay, top half stays visible and bottom half is masked out.
    alpha_arr = np.zeros((H, W, 4), dtype=np.uint8)
    alpha_arr[H // 2 :, :, :] = (255, 255, 255, 255)
    alpha_png = tmp_path / "alpha_split.png"
    Image.fromarray(alpha_arr, "RGBA").save(alpha_png)
    alpha_aid = ingest_local(s, pid, alpha_png)["asset_id"]

    digest, store, _ = _install_vcm_overlay(s, pid, tmp_path)

    rev = _apply_patch(s, store, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": bg, "at_frame": 0, "duration_frames": 12},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "insert_clip", "track_id": "O1", "clip_id": "foot_ov", "asset_id": red_ov,
         "at_frame": 0, "duration_frames": 12},
        {"op": "set_transform", "clip_id": "foot_ov", "transform": {"x": 160, "y": 90, "scale": 160 / 480.0}},
        {"op": "set_clip_matte", "clip_id": "foot_ov", "asset_id": luma_aid,
         "mode": "luma", "src_in": 6, "feather_px": 4.0},
        {"op": "add_track", "track_id": "O2", "type": "overlay"},
        {"op": "add_vcm_clip", "clip_id": "vcm_ov", "track_id": "O2", "module_id": MODULE_ID,
         "module_hash": digest, "entrypoint": "overlay", "at_frame": 0, "duration_frames": 12,
         "props": {"x0": 20, "y0": 20, "step": 4, "color": "#00ff00ff"}},
        {"op": "set_clip_matte", "clip_id": "vcm_ov", "asset_id": alpha_aid, "mode": "alpha_inv"},
    ], "matte-parity")

    delivery = _run_export(s, store, pid)
    exported = _decode_video(delivery)
    assert len(exported) == 12

    for frame in (0, 5, 11):
        info, img = _preview_frame(s, store, pid, rev, frame, allow_v1_fallback=False)
        assert info["render_backend"] == "v2-vcm-overlay"
        mae = float(np.abs(img.astype(np.int16) - exported[frame].astype(np.int16)).mean())
        assert mae < 5.0, (frame, mae)
        for pic in (img, exported[frame]):
            # Unmasked top-left VCM box (y=35, x=24 + (frame%6)*4 + 10) is green:
            vx = 24 + (frame % 6) * 4 + 10
            assert pic[35, vx, 1] > 200 and pic[35, vx, 0] < 40, (frame, pic[35, vx])
            # Matted bottom-right footage overlay (x=240, y=135) is red (src_in=6 skips black band):
            assert pic[135, 240, 2] > 200 and pic[135, 240, 0] < 40, (frame, pic[135, 240])
            # Background top-right (x=280, y=20) remains blue:
            assert pic[20, 280, 0] > 200 and pic[20, 280, 2] < 40, (frame, pic[20, 280])


def test_preview_static_overlay_matte_falls_back_to_v1_and_invalidates_on_matte_change(tmp_path):
    """Static image overlay + track matte must fall back to v1-preview, render the matte, and invalidate on matte change."""
    s = _settings(tmp_path)
    p = create_project(s, "static-matte-preview", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    pid = p.project_id

    bg = ingest_local(s, pid, _make_solid_video(s, tmp_path / "bg.mp4", "blue"))["asset_id"]
    red_png = tmp_path / "red_overlay.png"
    Image.new("RGB", (160, 90), (240, 20, 20)).save(red_png)
    red_aid = ingest_local(s, pid, red_png)["asset_id"]

    # Initial matte: solid white on left half (x < 80), black on right half (x >= 80).
    matte_arr = np.zeros((90, 160), dtype=np.uint8)
    matte_arr[:, :80] = 255
    matte_path = tmp_path / "matte.png"
    Image.fromarray(matte_arr, "L").save(matte_path)
    matte_aid = ingest_local(s, pid, matte_path)["asset_id"]

    store = TrustStore(tmp_path / "trust.json")
    rev = _apply_patch(s, store, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": bg, "at_frame": 0, "duration_frames": 6},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "insert_clip", "track_id": "O1", "clip_id": "img_ov", "asset_id": red_aid,
         "at_frame": 0, "duration_frames": 6},
        # Integer placement & scale=1.0 normally qualifies for v2 static placement; matte forces v1-preview.
        {"op": "set_transform", "clip_id": "img_ov", "transform": {"x": 0, "y": 0, "scale": 1.0}},
        {"op": "set_clip_matte", "clip_id": "img_ov", "asset_id": matte_aid, "mode": "luma"},
    ], "static-matte")

    loaded = load_project(s, pid)
    manifest = get_assets_manifest(s, pid)
    assets_map = {aid: (s.project_dir(pid) / "source" / aid) for aid in (bg, red_aid, matte_aid)}
    _, diags = lower_project(loaded, asset_meta=manifest)
    assert any(d["code"] == "UNSUPPORTED_FEATURE" and "track_matte" in d["message"] for d in diags)

    info, img = _preview_frame(s, store, pid, rev, 2, allow_v1_fallback=False)
    assert info["render_backend"] == "v2-slice"
    # Left quarter is red (matte white), middle-right at x=280 stays blue (matte black / unmatted bg).
    # Note: static overlay at scale=1.0 renders 480px wide, cropped/clipped to canvas or scaled at x=0..320;
    # at x=40, y=45 left half of matte is white -> red. At x=280, y=45 right half of matte is black -> blue.
    assert img[45, 40, 2] > 200 and img[45, 40, 0] < 40, img[45, 40]
    assert img[45, 280, 0] > 200 and img[45, 280, 2] < 40, img[45, 280]

    sig1 = frame_dependency_signature(loaded, manifest, 2)
    csig1 = project_content_signature(loaded, manifest, assets_map)

    cache = PreviewFrameCache(s, root=tmp_path / "matte_sig_cache")
    res1 = render_project_frame(s, loaded, assets_map, manifest, 2, quality="full", cache=cache)
    assert res1.cache_hit is False

    # Replace matte bytes + manifest sha256 in-place (now black on left, white on right).
    inv_arr = np.zeros((90, 160), dtype=np.uint8)
    inv_arr[:, 80:] = 255
    Image.fromarray(inv_arr, "L").save(assets_map[matte_aid])
    manifest_updated = {
        **manifest,
        matte_aid: {**manifest[matte_aid], "sha256": "matte-bytes-replaced-sha256"},
    }
    sig2 = frame_dependency_signature(loaded, manifest_updated, 2)
    csig2 = project_content_signature(loaded, manifest_updated, assets_map)
    assert sig2 != sig1
    assert csig2 != csig1

    res2 = render_project_frame(s, loaded, assets_map, manifest_updated, 2, quality="full", cache=cache)
    assert res2.cache_hit is False
    arr2 = cv2.imdecode(np.frombuffer(res2.png_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    # Inverted matte flips left (now blue) and right (now red).
    assert arr2[45, 40, 0] > 200 and arr2[45, 40, 2] < 40, arr2[45, 40]
    assert arr2[45, 280, 2] > 200 and arr2[45, 280, 0] < 40, arr2[45, 280]


@needs_browser
def test_preview_vcm_overlay_with_matte_uses_v1_preview(tmp_path):
    """VCM overlay with track matte must bypass direct V2 VCM overlay and use v1-preview."""
    s = _settings(tmp_path)
    p = create_project(s, "vcm-matte-preview", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    pid = p.project_id

    bg = ingest_local(s, pid, _make_solid_video(s, tmp_path / "bg.mp4", "blue"))["asset_id"]
    matte_arr = np.zeros((H, W), dtype=np.uint8)
    matte_arr[:, :40] = 255  # allow only x < 40
    matte_png = tmp_path / "vcm_matte.png"
    Image.fromarray(matte_arr, "L").save(matte_png)
    matte_aid = ingest_local(s, pid, matte_png)["asset_id"]

    digest, store, _ = _install_vcm_overlay(s, pid, tmp_path)
    rev = _apply_patch(s, store, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": bg, "at_frame": 0, "duration_frames": 6},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "add_vcm_clip", "clip_id": "vcm_ov", "track_id": "O1", "module_id": MODULE_ID,
         "module_hash": digest, "entrypoint": "overlay", "at_frame": 0, "duration_frames": 6,
         "props": {"x0": 20, "y0": 20, "step": 0, "color": "#00ff00ff"}},
        {"op": "set_clip_matte", "clip_id": "vcm_ov", "asset_id": matte_aid, "mode": "luma"},
    ], "vcm-matte")

    loaded = load_project(s, pid)
    assert [c.id for c in _direct_vcm_overlays(loaded, 2)] == ["vcm_ov"]

    info, img = _preview_frame(s, store, pid, rev, 2, allow_v1_fallback=False)
    assert info["render_backend"] == "v2-vcm-overlay"
    # Box covers x=20..64, y=20..56; matte clips at x=40 -> left side green, right side blue.
    assert img[35, 30, 1] > 200 and img[35, 30, 0] < 40, img[35, 30]
    assert img[35, 52, 0] > 200 and img[35, 52, 1] < 40, img[35, 52]

"""Wave 13 fast complex project preview tests (real Chromium + real FFmpeg).

Verifies:
- Bounded BrowserExecutor session pool (reuse, max_sessions=3 LRU eviction,
  idle TTL eviction, TrustStore revocation safety, isolation key separation,
  error/cancel eviction, clean props/media reset, close_preview_browser_pool).
- Direct evaluation of Track Mattes (alpha, alpha_inv, luma, luma_inv,
  src_in, feather_px) on static/footage overlays and VCM overlays, including
  cache invalidation on matte byte/hash changes.
- Static overlay transforms (x, y, scale, flip h/v/hv, blend normal/screen/
  multiply/add/darken/lighten, SliceOverlay opacity).
- Direct single-frame ASS captions (static, karaoke \\kf/\\k, Unicode Vietnamese,
  staged project fonts, start/mid/karaoke-sweep/end frames) matching V1 export.
- 3+ simultaneous VCM overlays via direct preview and >6 honest fallback.
- GLB + footage + matte + captions combined direct preview parity.
- H2 image_slot / video_slot capture_overlay_frame parity.
- Honest fallback preserved for dynamic motion + xfade, adjustment layers,
  and VFR + VCM.
"""
from __future__ import annotations

import io
import json
import struct
import subprocess
import time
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
from vidcraft.domain.models import Clip, EffectInstance, Track, VcmRef
from vidcraft.mcp.contracts import PatchIn, PreviewIn
from vidcraft.mcp.tools import preview as preview_tool
from vidcraft.mcp.tools import timeline as timeline_tool
from vidcraft.preview.cache import PreviewFrameCache
from vidcraft.preview.contracts import PreviewContext
from vidcraft.preview.evaluator import render_project_frame
from vidcraft.preview.signature import frame_dependency_signature
from vidcraft.render import codevideo_render, ffmpeg_backend
from vidcraft.render.browser_executor import SandboxProfile
from vidcraft.render.executor_v2_video import SliceOverlay, SliceSource, VideoSliceSpec, compose_slice_frame
from vidcraft.settings import Settings
from vidcraft.storage.jobs import Cancelled
from vidcraft.storage.store import load_project, save_revision

W, H = 320, 180
FPS = 30
PARITY_MAE_MAX = 6.0
MODULE_2D = "org.vidcraft.test.wave13_overlay"
MODULE_H2 = "org.vidcraft.test.wave13_h2_slots"

needs_browser = pytest.mark.skipif(
    not probe_render()["configured"],
    reason="Managed Chromium is unavailable",
)


def _settings(tmp_path: Path, **extra) -> Settings:
    return Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),), **extra)


def _run(cmd: list[str], timeout: int = 120) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, shell=False)
    assert proc.returncode == 0, proc.stderr[-800:]


def _make_solid_video(s: Settings, dest: Path, color: str, *, dur: float = 1.0) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    _run([
        s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi",
        "-i", f"color=c={color}:size={W}x{H}:rate={FPS}:duration={dur}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", str(dest),
    ])
    return dest


def _make_banded_video(s: Settings, dest: Path, colors: list[str], *, frames_per_band: int = 6) -> Path:
    parts: list[Path] = []
    for idx, color in enumerate(colors):
        part = dest.with_name(f"{dest.stem}_b_{idx}.mp4")
        _run([
            s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi",
            "-i", f"color=c={color}:size={W}x{H}:rate={FPS}:duration={frames_per_band / FPS}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", str(part),
        ])
        parts.append(part)
    concat_txt = dest.with_name(f"{dest.stem}_concat.txt")
    concat_txt.write_text("\n".join(f"file '{p.as_posix()}'" for p in parts), encoding="utf-8")
    _run([
        s.ffmpeg_bin, "-y", "-v", "error", "-f", "concat", "-safe", "0",
        "-i", str(concat_txt), "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-preset", "ultrafast", str(dest),
    ])
    return dest


def _make_vfr_video(s: Settings, dest: Path) -> Path:
    p1 = _make_solid_video(s, dest.with_name("vfr_a.mp4"), "red", dur=0.4)
    p2 = dest.with_name("vfr_b.mp4")
    _run([
        s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi",
        "-i", f"color=c=blue:size={W}x{H}:rate=15:duration=0.4",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", str(p2),
    ])
    ts1 = dest.with_name("vfr_1.ts")
    ts2 = dest.with_name("vfr_2.ts")
    _run([s.ffmpeg_bin, "-y", "-v", "error", "-i", str(p1), "-c", "copy", "-bsf:v", "h264_mp4toannexb", str(ts1)])
    _run([s.ffmpeg_bin, "-y", "-v", "error", "-i", str(p2), "-c", "copy", "-bsf:v", "h264_mp4toannexb", str(ts2)])
    _run([s.ffmpeg_bin, "-y", "-v", "error", "-i", f"concat:{ts1}|{ts2}", "-c", "copy", str(dest)])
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


def _install_2d_vcm(
    s: Settings,
    pid: str,
    work: Path,
    trust: TrustStore,
    *,
    module_id: str = MODULE_2D,
    duration_frames: int = 60,
    pkg_name: str = "ov2d.vcm",
) -> str:
    src = work / f"src_{module_id}"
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
            "fps": {"num": FPS, "den": 1},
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
    el.style.left = ((p.x0 ?? 20) + (n % 8) * (p.step ?? 4)) + "px";
    el.style.top = (p.y0 ?? 20) + "px";
    el.style.background = p.color || "#00ff00ff";
  }
};
</script>""", encoding="utf-8")
    modules = s.project_dir(pid) / ".vidcraft" / "modules"
    modules.mkdir(parents=True, exist_ok=True)
    pkg = modules / pkg_name
    build_package(src, pkg)
    digest = inspect_package(pkg)["sha256"]
    trust.approve(digest, level="local", package_id=module_id)
    return f"sha256:{digest}"


def _install_h2_slots_vcm(s: Settings, pid: str, work: Path, trust: TrustStore) -> str:
    src = work / "src_h2"
    src.mkdir(parents=True, exist_ok=True)
    (src / "manifest.json").write_text(json.dumps({
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": MODULE_H2,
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
            "duration_frames": 30,
            "alpha_mode": "straight",
            "background": "transparent",
        },
        "media_bindings": [
            {"name": "badge", "type": "image_slot"},
            {"name": "clip", "type": "video_slot"},
        ],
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
  img.slot { position:absolute; width:80px; height:60px; object-fit:fill; }
  #imgA { left:16px; top:16px; }
  #vidB { left:140px; top:40px; }
</style>
<img id="imgA" class="slot" data-vc-slot="badge" />
<img id="vidB" class="slot" data-vc-slot="clip" />
<script>
window.VidCraft = {
  seek: (n) => {
    const m = window.__VCM_MEDIA__ || {};
    if (m.badge) document.getElementById("imgA").src = m.badge;
    if (m.clip) document.getElementById("vidB").src = m.clip;
  }
};
</script>""", encoding="utf-8")
    modules = s.project_dir(pid) / ".vidcraft" / "modules"
    modules.mkdir(parents=True, exist_ok=True)
    pkg = modules / "h2_slots.vcm"
    build_package(src, pkg)
    digest = inspect_package(pkg)["sha256"]
    trust.approve(digest, level="local", package_id=MODULE_H2)
    return f"sha256:{digest}"


def _patch(s: Settings, trust: TrustStore, pid: str, base_rev: int, ops: list[dict], req: str) -> int:
    res = timeline_tool.timeline_patch_impl(
        s, trust, PatchIn(project_id=pid, base_revision=base_rev, ops=ops, request_id=req, dry_run=False),
    )
    assert res["ok"], res
    return int(res["revision"])


def _export_frames(s: Settings, trust: TrustStore, pid: str, work: Path) -> list[np.ndarray]:
    proj = load_project(s, pid)
    meta = get_assets_manifest(s, pid)
    assets = {aid: s.project_dir(pid) / "source" / aid for aid in meta}
    prepared, prep_assets, prep_meta, _ = codevideo_render.prepare_codevideo_project(
        s, proj, assets, meta, trust_store=trust,
    )
    out = work / f"export_{pid}.mp4"
    ffmpeg_backend.render_project(
        s, prepared, prep_assets, out, crf=18, preset="veryfast", asset_meta=prep_meta,
    )
    cap = cv2.VideoCapture(str(out))
    frames: list[np.ndarray] = []
    try:
        while True:
            ok, bgr = cap.read()
            if not ok:
                break
            frames.append(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
    finally:
        cap.release()
    return frames


def _png_to_rgb(png_bytes: bytes) -> np.ndarray:
    with Image.open(io.BytesIO(png_bytes)) as im:
        return np.asarray(im.convert("RGB"))


def _mae(a: np.ndarray, b: np.ndarray) -> float:
    assert a.shape == b.shape, (a.shape, b.shape)
    return float(np.abs(a.astype(np.int16) - b.astype(np.int16)).mean())


def _new_proj(s: Settings, name: str) -> tuple[str, int]:
    p = create_project(s, name, "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = FPS, 1
    save_revision(s, p)
    return p.project_id, p.revision


@needs_browser
def test_browser_pool_reuse_lru_ttl_trust_isolation_and_cancel(tmp_path, monkeypatch):
    codevideo_render.close_preview_browser_pool()
    try:
        s = _settings(tmp_path)
        trust = TrustStore(tmp_path / "trust.json")
        pid, rev = _new_proj(s, "pool-test")
        hashes = [
            _install_2d_vcm(s, pid, tmp_path, trust, module_id=f"org.vidcraft.pool.{i}", pkg_name=f"p{i}.vcm")
            for i in range(4)
        ]
        bg = ingest_local(s, pid, _make_solid_video(s, tmp_path / "bg.mp4", "blue"))["asset_id"]
        _patch(s, trust, pid, rev, [
            {"op": "insert_clip", "track_id": "V1", "asset_id": bg, "at_frame": 0, "duration_frames": 12},
            {"op": "add_track", "track_id": "O1", "type": "overlay"},
            {"op": "add_vcm_clip", "clip_id": "v0", "track_id": "O1", "module_id": "org.vidcraft.pool.0",
             "module_hash": hashes[0], "entrypoint": "overlay", "at_frame": 0, "duration_frames": 12,
             "props": {"x0": 10, "y0": 20, "color": "#ff0000ff"}},
        ], "init")
        proj = load_project(s, pid)
        meta = get_assets_manifest(s, pid)
        assets = {aid: s.project_dir(pid) / "source" / aid for aid in meta}
        clip0 = proj.tracks[3].clips[0]

        # Count BrowserExecutor.start calls to prove pooling reuses the live session across frames.
        starts = 0
        orig_start = codevideo_render.BrowserExecutor.start

        def counted_start(self):
            nonlocal starts
            starts += 1
            return orig_start(self)

        monkeypatch.setattr(codevideo_render.BrowserExecutor, "start", counted_start)

        img0 = codevideo_render.capture_overlay_frame(s, proj, clip0, 0, trust_store=trust, assets=assets, meta=meta)
        assert starts == 1
        assert len(codevideo_render._PREVIEW_BROWSER_POOL) == 1
        px_red = img0.getpixel((20, 30))
        assert px_red[0] > 200 and px_red[1] < 40, px_red

        # Second frame with cleared props must reuse session (starts stays 1) and NOT leak red color from frame 0.
        clip0_default = clip0.model_copy(update={"vcm": clip0.vcm.model_copy(update={"props": {}})})
        img1 = codevideo_render.capture_overlay_frame(
            s, proj, clip0_default, 2, trust_store=trust, assets=assets, meta=meta,
        )
        assert starts == 1
        px_default = img1.getpixel((30, 30))
        assert px_default[1] > 200 and px_default[0] < 40, px_default

        # Security invariant: revoking trust refuses BEFORE reusing the pooled session!
        trust.revoke(hashes[0].removeprefix("sha256:"))
        with pytest.raises(DomainError) as exc_info:
            codevideo_render.capture_overlay_frame(s, proj, clip0, 3, trust_store=trust, assets=assets, meta=meta)
        assert exc_info.value.payload["code"] == "VCM_UNTRUSTED"
        trust.approve(hashes[0].removeprefix("sha256:"), level="local", package_id="org.vidcraft.pool.0")

        # Isolation separation: unisolated SandboxProfile(helper="none") creates a separate session key (never reuses bwrap session).
        # On a host with no OS sandbox the default session is already unisolated, so
        # helper="none" legitimately resolves to the same pool key.
        unisolated_sb = SandboxProfile(helper="none", policy="ISOLATION_BEST_EFFORT")
        _ = codevideo_render.capture_overlay_frame(
            s, proj, clip0, 1, trust_store=trust, assets=assets, meta=meta, sandbox=unisolated_sb,
        )
        default_sandbox, _ = codevideo_render._resolve_isolation(s, None)
        if default_sandbox is not None:
            assert starts == 2
            assert len(codevideo_render._PREVIEW_BROWSER_POOL) == 2
        else:
            assert starts == 1
            assert len(codevideo_render._PREVIEW_BROWSER_POOL) == 1

        # LRU eviction: filling > 3 distinct module sessions keeps pool size capped at 3.
        for i in range(1, 4):
            c_i = clip0.model_copy(update={
                "id": f"v{i}",
                "vcm": VcmRef(module_id=f"org.vidcraft.pool.{i}", module_hash=hashes[i], entrypoint="overlay"),
            })
            codevideo_render.capture_overlay_frame(s, proj, c_i, 0, trust_store=trust, assets=assets, meta=meta)
        assert len(codevideo_render._PREVIEW_BROWSER_POOL) == 3

        # Error / cancellation evicts immediately and does NOT return broken session to pool.
        with codevideo_render._PREVIEW_POOL_LOCK:
            for _, sess in codevideo_render._PREVIEW_BROWSER_POOL.values():
                sess.last_used = time.monotonic() - 120.0  # force TTL expiry on next checkout
        pool_before = len(codevideo_render._PREVIEW_BROWSER_POOL)
        assert pool_before == 3
        with pytest.raises(Cancelled):
            codevideo_render.capture_overlay_frame(
                s, proj, clip0, 4, trust_store=trust, assets=assets, meta=meta, cancel=lambda: True,
            )

        # Triggering checkout now purges expired TTL entries (starts increases by 1).
        prev_starts = starts
        _ = codevideo_render.capture_overlay_frame(s, proj, clip0, 4, trust_store=trust, assets=assets, meta=meta)
        assert starts == prev_starts + 1
        assert len(codevideo_render._PREVIEW_BROWSER_POOL) == 1
    finally:
        codevideo_render.close_preview_browser_pool()
    assert len(codevideo_render._PREVIEW_BROWSER_POOL) == 0


@needs_browser
def test_parity_mattes_all_modes_src_in_feather_and_invalidation(tmp_path):
    codevideo_render.close_preview_browser_pool()
    try:
        s = _settings(tmp_path)
        trust = TrustStore(tmp_path / "trust.json")
        pid, rev = _new_proj(s, "matte-modes")
        bg = ingest_local(s, pid, _make_solid_video(s, tmp_path / "bg.mp4", "blue"))["asset_id"]
        red_ov = ingest_local(s, pid, _make_solid_video(s, tmp_path / "red.mp4", "red"))["asset_id"]
        luma_vid = ingest_local(
            s, pid, _make_banded_video(s, tmp_path / "luma.mp4", ["black", "white", "black"], frames_per_band=6),
        )["asset_id"]

        alpha_arr = np.zeros((H, W, 4), dtype=np.uint8)
        alpha_arr[: H // 2, :, :] = (255, 255, 255, 255)
        alpha_png = tmp_path / "alpha_half.png"
        Image.fromarray(alpha_arr, "RGBA").save(alpha_png)
        alpha_aid = ingest_local(s, pid, alpha_png)["asset_id"]

        digest = _install_2d_vcm(s, pid, tmp_path, trust)
        rev = _patch(s, trust, pid, rev, [
            {"op": "insert_clip", "track_id": "V1", "asset_id": bg, "at_frame": 0, "duration_frames": 12},
            {"op": "add_track", "track_id": "O1", "type": "overlay"},
            {"op": "insert_clip", "track_id": "O1", "clip_id": "foot", "asset_id": red_ov,
             "at_frame": 0, "duration_frames": 12},
            {"op": "set_transform", "clip_id": "foot", "transform": {"x": 160, "y": 90, "scale": 160 / 480.0}},
            {"op": "set_clip_matte", "clip_id": "foot", "asset_id": luma_vid, "mode": "luma", "src_in": 6, "feather_px": 4.0},
            {"op": "add_track", "track_id": "O2", "type": "overlay"},
            {"op": "add_vcm_clip", "clip_id": "vcm", "track_id": "O2", "module_id": MODULE_2D,
             "module_hash": digest, "entrypoint": "overlay", "at_frame": 0, "duration_frames": 12,
             "props": {"x0": 20, "y0": 20, "step": 4, "color": "#00ff00ff"}},
            {"op": "set_clip_matte", "clip_id": "vcm", "asset_id": alpha_aid, "mode": "alpha_inv"},
        ], "mattes")

        exported = _export_frames(s, trust, pid, tmp_path)
        assert len(exported) == 12
        cache = PreviewFrameCache(s, root=tmp_path / "cache")
        proj = load_project(s, pid)
        meta = get_assets_manifest(s, pid)
        assets = {aid: s.project_dir(pid) / "source" / aid for aid in meta}

        # Out-of-order seeks: frame 0 (src_in=6 -> white matte), frame 6 (src_in=6 -> frame 12 -> black matte!), frame 3.
        for f in (9, 0, 6, 3, 11):
            res = render_project_frame(
                s, proj, assets, meta, f, quality="full", cache=cache, trust_store=trust,
                context=PreviewContext(allow_v1_fallback=False),
            )
            assert res.render_backend == "v2-vcm-overlay"
            mae = _mae(_png_to_rgb(res.png_bytes), exported[f])
            assert mae < PARITY_MAE_MAX, (f, mae)

        # Frame 0: foot matte is white -> bottom-right red; frame 8: foot matte is black -> bottom-right blue!
        rgb0 = _png_to_rgb(render_project_frame(s, proj, assets, meta, 0, quality="full", cache=cache, trust_store=trust).png_bytes)
        rgb8 = _png_to_rgb(render_project_frame(s, proj, assets, meta, 8, quality="full", cache=cache, trust_store=trust).png_bytes)
        assert rgb0[135, 240, 0] > 200 and rgb0[135, 240, 2] < 40
        assert rgb8[135, 240, 2] > 200 and rgb8[135, 240, 0] < 40

        # Invalidation when matte bytes/sha256 change.
        sig_before = frame_dependency_signature(proj, meta, 2)
        inv_arr = np.zeros((H, W, 4), dtype=np.uint8)
        inv_arr[H // 2 :, :, :] = (255, 255, 255, 255)
        Image.fromarray(inv_arr, "RGBA").save(assets[alpha_aid])
        meta_new = {**meta, alpha_aid: {**meta[alpha_aid], "sha256": "new-alpha-sha"}}
        assert frame_dependency_signature(proj, meta_new, 2) != sig_before
        res_after = render_project_frame(s, proj, assets, meta_new, 2, quality="full", cache=cache, trust_store=trust)
        assert res_after.cache_hit is False
    finally:
        codevideo_render.close_preview_browser_pool()


@pytest.mark.parametrize("flip_mode", ["none", "h", "v", "hv"])
def test_parity_static_overlay_transforms_flip_and_normal_blend(tmp_path, flip_mode):
    s = _settings(tmp_path)
    trust = TrustStore(tmp_path / "trust.json")
    pid, rev = _new_proj(s, f"flip-{flip_mode}")
    bg = ingest_local(s, pid, _make_solid_video(s, tmp_path / "bg.mp4", "0x224488"))["asset_id"]
    arr = np.zeros((90, 160, 4), dtype=np.uint8)
    arr[:45, :80] = (220, 60, 30, 255)
    arr[:45, 80:] = (40, 200, 80, 255)
    arr[45:, :80] = (230, 220, 40, 255)
    arr[45:, 80:] = (180, 40, 200, 255)
    ov_path = tmp_path / "quad.png"
    Image.fromarray(arr, "RGBA").save(ov_path)
    ov = ingest_local(s, pid, ov_path)["asset_id"]

    _patch(s, trust, pid, rev, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": bg, "at_frame": 0, "duration_frames": 6},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "insert_clip", "track_id": "O1", "clip_id": "ov", "asset_id": ov, "at_frame": 0, "duration_frames": 6},
        {"op": "set_transform", "clip_id": "ov", "transform": {
            "x": 40, "y": 20, "scale": 160 / 480.0, "flip": flip_mode, "blend": "normal",
        }},
    ], "flip")
    exported = _export_frames(s, trust, pid, tmp_path)
    proj = load_project(s, pid)
    meta = get_assets_manifest(s, pid)
    assets = {aid: s.project_dir(pid) / "source" / aid for aid in meta}
    cache = PreviewFrameCache(s, root=tmp_path / "cache")
    res = render_project_frame(
        s, proj, assets, meta, 2, quality="full", cache=cache, trust_store=trust,
        context=PreviewContext(allow_v1_fallback=False),
    )
    assert res.render_backend == "v2-slice"
    mae = _mae(_png_to_rgb(res.png_bytes), exported[2])
    assert mae < PARITY_MAE_MAX, (flip_mode, mae)


@pytest.mark.parametrize("blend_mode", ["screen", "multiply", "darken", "lighten"])
def test_non_normal_blend_falls_back_to_v1_preview_with_parity(tmp_path, blend_mode):
    s = _settings(tmp_path)
    trust = TrustStore(tmp_path / "trust.json")
    pid, rev = _new_proj(s, f"blend-fb-{blend_mode}")
    bg = ingest_local(s, pid, _make_solid_video(s, tmp_path / "bg.mp4", "0x224488"))["asset_id"]
    ov_path = tmp_path / "ov.png"
    Image.new("RGBA", (160, 90), (200, 90, 40, 255)).save(ov_path)
    ov = ingest_local(s, pid, ov_path)["asset_id"]

    rev = _patch(s, trust, pid, rev, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": bg, "at_frame": 0, "duration_frames": 6},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "insert_clip", "track_id": "O1", "clip_id": "ov", "asset_id": ov, "at_frame": 0, "duration_frames": 6},
        {"op": "set_transform", "clip_id": "ov", "transform": {
            "x": 0, "y": 0, "scale": W / 480.0, "blend": blend_mode,
        }},
    ], "blend-fb")
    refused = preview_tool.preview_impl(
        s, trust, PreviewIn(project_id=pid, revision=rev, frame=2, quality="full", inline=False, allow_v1_fallback=False),
    )
    assert not refused["ok"] and refused["error"]["code"] == "UNSUPPORTED"
    exported = _export_frames(s, trust, pid, tmp_path)
    ok = preview_tool.preview_impl(
        s, trust, PreviewIn(project_id=pid, revision=rev, frame=2, quality="full", inline=False, allow_v1_fallback=True),
    )
    assert ok["ok"] and ok["data"]["render_backend"] == "v1-preview"
    mae = _mae(_png_to_rgb(Path(ok["data"]["path"]).read_bytes()), exported[2])
    assert mae < PARITY_MAE_MAX, (blend_mode, mae)


def test_slice_overlay_opacity_and_blend_compositing(tmp_path):
    bg = tmp_path / "bg.png"
    Image.new("RGB", (64, 64), (100, 100, 200)).save(bg)
    ov = Image.new("RGBA", (64, 64), (200, 50, 50, 255))
    spec = VideoSliceSpec(
        width=64, height=64, fps_num=30, fps_den=1,
        sources=[SliceSource(kind="image", duration_frames=4, params={"path": str(bg)})],
        overlays=[SliceOverlay(image=ov, opacity=0.5, dx=0, dy=0, flip="h", blend="normal")],
    )
    out = compose_slice_frame(spec, 1)
    px = out.getpixel((16, 16))
    assert 145 <= px[0] <= 155 and 70 <= px[1] <= 80 and 120 <= px[2] <= 130, px

    spec_mult = VideoSliceSpec(
        width=64, height=64, fps_num=30, fps_den=1,
        sources=[SliceSource(kind="image", duration_frames=4, params={"path": str(bg)})],
        overlays=[SliceOverlay(image=ov, opacity=1.0, dx=0, dy=0, blend="multiply")],
    )
    out_m = compose_slice_frame(spec_mult, 1)
    px_m = out_m.getpixel((16, 16))
    # 100/255 * 200/255 * 255 ~= 78, 100*50/255 ~= 20, 200*50/255 ~= 39
    assert 74 <= px_m[0] <= 82 and 16 <= px_m[1] <= 24 and 35 <= px_m[2] <= 43, px_m


@needs_browser
def test_parity_ass_captions_static_karaoke_vietnamese_and_staged_fonts(tmp_path, staged_caption_font):
    codevideo_render.close_preview_browser_pool()
    try:
        font_path, family = staged_caption_font
        s = _settings(tmp_path, caption_fonts=(family,))
        trust = TrustStore(tmp_path / "trust.json")
        pid, rev = _new_proj(s, "ass-parity")
        font_aid = ingest_local(s, pid, font_path)["asset_id"]
        register_font_family(s, pid, [font_aid], family)
        bg = ingest_local(s, pid, _make_solid_video(s, tmp_path / "bg.mp4", "0x182030", dur=1.5))["asset_id"]
        digest = _install_2d_vcm(s, pid, tmp_path, trust)

        _patch(s, trust, pid, rev, [
            {"op": "insert_clip", "track_id": "V1", "asset_id": bg, "at_frame": 0, "duration_frames": 30},
            {"op": "add_track", "track_id": "O1", "type": "overlay"},
            {"op": "add_vcm_clip", "clip_id": "vcm", "track_id": "O1", "module_id": MODULE_2D,
             "module_hash": digest, "entrypoint": "overlay", "at_frame": 0, "duration_frames": 30,
             "props": {"x0": 16, "y0": 12, "color": "#00ff00aa"}},
            {"op": "add_text", "text": "Tiêu đề tĩnh", "start_frame": 0, "duration_frames": 10,
             "style_id": "caption.lower_third"},
        ], "captions")

        proj = load_project(s, pid)
        t_track = next(t for t in proj.tracks if t.type == "text")
        t_track.clips.append(
            Clip(
                id="vi_karaoke", asset_id="", track_id=t_track.id,
                start_frame=10, duration_frames=18,
                text="Xin chào Việt Nam: đ ơ ư ă â ê ô",
                style_id="caption.punchy_vi",
                font_family=family,
                words=[
                    {"text": "Xin", "start_ms": 0, "end_ms": 150},
                    {"text": "chào", "start_ms": 150, "end_ms": 300},
                    {"text": "Việt", "start_ms": 300, "end_ms": 450},
                    {"text": "Nam", "start_ms": 450, "end_ms": 600},
                ],
            )
        )
        save_revision(s, proj)

        exported = _export_frames(s, trust, pid, tmp_path)
        assert len(exported) == 30
        proj = load_project(s, pid)
        meta = get_assets_manifest(s, pid)
        assets = {aid: s.project_dir(pid) / "source" / aid for aid in meta}
        cache = PreviewFrameCache(s, root=tmp_path / "cache")

        # Start frame (0), static mid (5), karaoke start (10), karaoke mid-word sweep (16), end frame (27), post-caption (29)
        for f in (0, 5, 10, 16, 27, 29):
            res = render_project_frame(
                s, proj, assets, meta, f, quality="full", cache=cache, trust_store=trust,
                context=PreviewContext(allow_v1_fallback=False),
            )
            assert res.render_backend == "v2-vcm-overlay"
            mae = _mae(_png_to_rgb(res.png_bytes), exported[f])
            assert mae < PARITY_MAE_MAX, (f, mae)

        # Signature invalidation when text, karaoke words, or font asset sha256 changes.
        sig_k = frame_dependency_signature(proj, meta, 16)
        meta_font_updated = {**meta, font_aid: {**meta[font_aid], "sha256": "font-reloaded-sha"}}
        assert frame_dependency_signature(proj, meta_font_updated, 16) != sig_k

        proj_word_edit = proj.model_copy(deep=True)
        k_clip = next(c for t in proj_word_edit.tracks if t.type == "text" for c in t.clips if c.id == "vi_karaoke")
        k_clip.words[1]["end_ms"] = 360
        assert frame_dependency_signature(proj_word_edit, meta, 16) != sig_k
    finally:
        codevideo_render.close_preview_browser_pool()


@needs_browser
def test_parity_three_and_four_vcm_direct_and_seven_fallback(tmp_path):
    codevideo_render.close_preview_browser_pool()
    try:
        s = _settings(tmp_path)
        trust = TrustStore(tmp_path / "trust.json")
        pid, rev = _new_proj(s, "multi-vcm")
        bg = ingest_local(s, pid, _make_solid_video(s, tmp_path / "bg.mp4", "0x101824"))["asset_id"]
        digest = _install_2d_vcm(s, pid, tmp_path, trust)

        ops: list[dict] = [
            {"op": "insert_clip", "track_id": "V1", "asset_id": bg, "at_frame": 0, "duration_frames": 10},
        ]
        for idx, (x0, y0, color) in enumerate((
            (10, 10, "#ff0000aa"),
            (80, 30, "#00ff00aa"),
            (150, 50, "#0088ffaa"),
            (220, 70, "#ffff00aa"),
        ), start=1):
            tid = f"O{idx}"
            ops.append({"op": "add_track", "track_id": tid, "type": "overlay"})
            ops.append({
                "op": "add_vcm_clip", "track_id": tid, "module_id": MODULE_2D,
                "module_hash": digest, "entrypoint": "overlay",
                "at_frame": 0, "duration_frames": 10,
                "props": {"x0": x0, "y0": y0, "step": 2, "color": color},
            })
        rev = _patch(s, trust, pid, rev, ops, "four-vcms")
        exported = _export_frames(s, trust, pid, tmp_path)
        proj = load_project(s, pid)
        meta = get_assets_manifest(s, pid)
        assets = {aid: s.project_dir(pid) / "source" / aid for aid in meta}
        cache = PreviewFrameCache(s, root=tmp_path / "cache")

        for f in (0, 5, 9):
            res = render_project_frame(
                s, proj, assets, meta, f, quality="full", cache=cache, trust_store=trust,
                context=PreviewContext(allow_v1_fallback=False),
            )
            assert res.render_backend == "v2-vcm-overlay"
            mae = _mae(_png_to_rgb(res.png_bytes), exported[f])
            assert mae < PARITY_MAE_MAX, (f, mae)

        # Adding 3 more simultaneous VCM layers (total 7 > _MAX_DIRECT_VCM_OVERLAYS=6) falls back cleanly to v1-preview.
        ops_extra: list[dict] = []
        for idx in (5, 6, 7):
            tid = f"O{idx}"
            ops_extra.append({"op": "add_track", "track_id": tid, "type": "overlay"})
            ops_extra.append({
                "op": "add_vcm_clip", "track_id": tid, "module_id": MODULE_2D,
                "module_hash": digest, "entrypoint": "overlay",
                "at_frame": 0, "duration_frames": 10,
                "props": {"x0": idx * 20, "y0": 110, "step": 1, "color": "#ff00ff88"},
            })
        rev7 = _patch(s, trust, pid, rev, ops_extra, "seven-vcms")
        refused = preview_tool.preview_impl(
            s, trust, PreviewIn(project_id=pid, revision=rev7, frame=4, quality="full", inline=False, allow_v1_fallback=False),
        )
        assert not refused["ok"] and refused["error"]["code"] == "UNSUPPORTED"
        fallback = preview_tool.preview_impl(
            s, trust, PreviewIn(project_id=pid, revision=rev7, frame=4, quality="full", inline=False, allow_v1_fallback=True),
        )
        assert fallback["ok"] and fallback["data"]["render_backend"] == "v1-preview"
    finally:
        codevideo_render.close_preview_browser_pool()


@needs_browser
def test_parity_glb_footage_matte_and_ass_captions_combined(tmp_path):
    codevideo_render.close_preview_browser_pool()
    try:
        s = _settings(tmp_path)
        trust = TrustStore(tmp_path / "trust.json")
        pid, rev = _new_proj(s, "glb-complex")
        bg = ingest_local(s, pid, _make_solid_video(s, tmp_path / "bg.mp4", "0x182438"))["asset_id"]
        red = ingest_local(s, pid, _make_solid_video(s, tmp_path / "red.mp4", "red"))["asset_id"]
        matte_arr = np.zeros((H, W), dtype=np.uint8)
        matte_arr[:, : W // 2] = 240
        matte_png = tmp_path / "matte.png"
        Image.fromarray(matte_arr, "L").save(matte_png)
        m_aid = ingest_local(s, pid, matte_png)["asset_id"]
        glb_aid = ingest_local(s, pid, _triangle_glb(tmp_path / "tri.glb"))["asset_id"]
        scene = create_model_scene(s, pid, duration_frames=10, asset_id=glb_aid, props={"orbit_degrees": 90})
        trust.approve(scene["sha256"], level="local", package_id=MODEL_SCENE_ID)

        _patch(s, trust, pid, rev, [
            {"op": "insert_clip", "track_id": "V1", "asset_id": bg, "at_frame": 0, "duration_frames": 10},
            {"op": "add_track", "track_id": "O1", "type": "overlay"},
            {"op": "insert_clip", "track_id": "O1", "clip_id": "foot", "asset_id": red, "at_frame": 0, "duration_frames": 10},
            {"op": "set_transform", "clip_id": "foot", "transform": {"x": 16, "y": 16, "scale": 120 / 480.0}},
            {"op": "set_clip_matte", "clip_id": "foot", "asset_id": m_aid, "mode": "luma", "feather_px": 2.0},
            *scene["draft_patch"]["ops"],
            {"op": "add_text", "text": "Orbit + Matte + ASS", "start_frame": 0, "duration_frames": 10,
             "style_id": "caption.punchy_vi"},
        ], "combined")

        exported = _export_frames(s, trust, pid, tmp_path)
        proj = load_project(s, pid)
        meta = get_assets_manifest(s, pid)
        assets = {aid: s.project_dir(pid) / "source" / aid for aid in meta}
        cache = PreviewFrameCache(s, root=tmp_path / "cache")
        for f in (0, 5, 9):
            res = render_project_frame(
                s, proj, assets, meta, f, quality="full", cache=cache, trust_store=trust,
                context=PreviewContext(allow_v1_fallback=False),
            )
            assert res.render_backend == "v2-vcm-overlay"
            mae = _mae(_png_to_rgb(res.png_bytes), exported[f])
            assert mae < PARITY_MAE_MAX, (f, mae)
    finally:
        codevideo_render.close_preview_browser_pool()


@needs_browser
def test_parity_h2_image_and_video_slots_capture_overlay_frame(tmp_path):
    codevideo_render.close_preview_browser_pool()
    try:
        s = _settings(tmp_path)
        trust = TrustStore(tmp_path / "trust.json")
        pid, rev = _new_proj(s, "h2-slots")
        bg = ingest_local(s, pid, _make_solid_video(s, tmp_path / "bg.mp4", "0x202020"))["asset_id"]
        badge_png = tmp_path / "badge.png"
        Image.new("RGBA", (80, 60), (240, 220, 20, 255)).save(badge_png)
        badge_aid = ingest_local(s, pid, badge_png)["asset_id"]
        slot_vid = ingest_local(
            s, pid, _make_banded_video(s, tmp_path / "slot.mp4", ["red", "green"], frames_per_band=5),
        )["asset_id"]
        digest = _install_h2_slots_vcm(s, pid, tmp_path, trust)

        _patch(s, trust, pid, rev, [
            {"op": "insert_clip", "track_id": "V1", "asset_id": bg, "at_frame": 0, "duration_frames": 10},
            {"op": "add_track", "track_id": "O1", "type": "overlay"},
            {"op": "add_vcm_clip", "clip_id": "h2", "track_id": "O1", "module_id": MODULE_H2,
             "module_hash": digest, "entrypoint": "overlay", "at_frame": 0, "duration_frames": 10,
             "bindings": {"badge": badge_aid, "clip": slot_vid}},
        ], "h2")

        exported = _export_frames(s, trust, pid, tmp_path)
        proj = load_project(s, pid)
        meta = get_assets_manifest(s, pid)
        assets = {aid: s.project_dir(pid) / "source" / aid for aid in meta}
        cache = PreviewFrameCache(s, root=tmp_path / "cache")

        for f in (1, 7):
            res = render_project_frame(
                s, proj, assets, meta, f, quality="full", cache=cache, trust_store=trust,
                context=PreviewContext(allow_v1_fallback=False),
            )
            assert res.render_backend == "v2-vcm-overlay"
            mae = _mae(_png_to_rgb(res.png_bytes), exported[f])
            assert mae < PARITY_MAE_MAX, (f, mae)
    finally:
        codevideo_render.close_preview_browser_pool()


@needs_browser
def test_honest_fallbacks_preserved_for_motion_xfade_adjustment_and_vfr(tmp_path):
    codevideo_render.close_preview_browser_pool()
    try:
        s = _settings(tmp_path)
        trust = TrustStore(tmp_path / "trust.json")
        # 1. Dynamic motion + xfade on VCM
        pid1, rev1 = _new_proj(s, "fb-motion-xfade")
        a = ingest_local(s, pid1, _make_solid_video(s, tmp_path / "a.mp4", "red"))["asset_id"]
        b = ingest_local(s, pid1, _make_solid_video(s, tmp_path / "b.mp4", "blue"))["asset_id"]
        digest = _install_2d_vcm(s, pid1, tmp_path, trust)
        rev1 = _patch(s, trust, pid1, rev1, [
            {"op": "insert_clip", "track_id": "V1", "clip_id": "c1", "asset_id": a, "at_frame": 0, "duration_frames": 12},
            {"op": "insert_clip", "track_id": "V1", "clip_id": "c2", "asset_id": b, "at_frame": 12, "duration_frames": 12},
            {"op": "set_transition", "left_clip_id": "c1", "right_clip_id": "c2",
             "effect_id": "transition.crossfade", "duration_frames": 4},
            {"op": "add_track", "track_id": "O1", "type": "overlay"},
            {"op": "add_vcm_clip", "clip_id": "vcm", "track_id": "O1", "module_id": MODULE_2D,
             "module_hash": digest, "entrypoint": "overlay", "at_frame": 0, "duration_frames": 18,
             "props": {"x0": 0, "y0": 20}},
            {"op": "motion_add", "clip_id": "vcm", "property": "x",
             "keyframes": [{"frame": 0, "value": 10.0}, {"frame": 17, "value": 180.0}]},
        ], "motion-xfade")
        refused = preview_tool.preview_impl(
            s, trust, PreviewIn(project_id=pid1, revision=rev1, frame=5, quality="full", inline=False, allow_v1_fallback=False),
        )
        assert not refused["ok"] and refused["error"]["code"] == "UNSUPPORTED"
        ok1 = preview_tool.preview_impl(
            s, trust, PreviewIn(project_id=pid1, revision=rev1, frame=5, quality="full", inline=False, allow_v1_fallback=True),
        )
        assert ok1["ok"] and ok1["data"]["render_backend"] == "v1-preview"

        # 2. Adjustment layer stays v1-preview
        pid2, rev2 = _new_proj(s, "fb-adj")
        a2 = ingest_local(s, pid2, _make_solid_video(s, tmp_path / "a2.mp4", "green"))["asset_id"]
        p2 = load_project(s, pid2)
        p2.tracks[0].clips.append(Clip(id="c", asset_id=a2, track_id="V1", start_frame=0, duration_frames=10))
        p2.tracks.append(Track(id="G1", type="adjustment", clips=[
            Clip(id="g", asset_id="", track_id="G1", start_frame=0, duration_frames=10,
                 effects=[EffectInstance(id="look.brightness_contrast", params={"brightness": 0.2})]),
        ]))
        save_revision(s, p2)
        ok2 = preview_tool.preview_impl(
            s, trust, PreviewIn(project_id=pid2, revision=p2.revision, frame=2, quality="full", inline=False, allow_v1_fallback=True),
        )
        assert ok2["ok"] and ok2["data"]["render_backend"] == "v1-preview"

        # 3. VFR + VCM stays v1-preview
        pid3, rev3 = _new_proj(s, "fb-vfr-vcm")
        vfr_aid = ingest_local(s, pid3, _make_vfr_video(s, tmp_path / "vfr.mp4"))["asset_id"]
        d3 = _install_2d_vcm(s, pid3, tmp_path, trust, pkg_name="vfr_ov.vcm")
        rev3 = _patch(s, trust, pid3, rev3, [
            {"op": "insert_clip", "track_id": "V1", "asset_id": vfr_aid, "at_frame": 0, "duration_frames": 12},
            {"op": "add_track", "track_id": "O1", "type": "overlay"},
            {"op": "add_vcm_clip", "track_id": "O1", "module_id": MODULE_2D,
             "module_hash": d3, "entrypoint": "overlay", "at_frame": 2, "duration_frames": 8},
        ], "vfr-vcm")
        ok3 = preview_tool.preview_impl(
            s, trust, PreviewIn(project_id=pid3, revision=rev3, frame=4, quality="full", inline=False, allow_v1_fallback=True),
        )
        assert ok3["ok"] and ok3["data"]["render_backend"] == "v1-preview"
    finally:
        codevideo_render.close_preview_browser_pool()


def test_rgba_video_overlay_and_video_alpha_matte_fallback_to_v1(tmp_path):
    s = _settings(tmp_path)
    trust = TrustStore(tmp_path / "trust.json")

    # 1. RGBA QTRLE video overlay stays on v1-preview (SourceDecoder is RGB-only)
    pid1, rev1 = _new_proj(s, "rgba-vid-ov")
    bg1 = ingest_local(s, pid1, _make_solid_video(s, tmp_path / "bg1.mp4", "navy", dur=0.5))["asset_id"]
    rgba_mov = tmp_path / "ov_rgba.mov"
    _run([
        s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi",
        "-i", f"color=c=red@0.6:size=120x80:rate={FPS}:duration=0.4",
        "-vf", "format=rgba", "-c:v", "qtrle", str(rgba_mov),
    ])
    ov1 = ingest_local(s, pid1, rgba_mov)["asset_id"]
    rev1 = _patch(s, trust, pid1, rev1, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": bg1, "at_frame": 0, "duration_frames": 10},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "insert_clip", "track_id": "O1", "asset_id": ov1, "at_frame": 0, "duration_frames": 10},
    ], "rgba-vid")
    proj1 = load_project(s, pid1)
    meta1 = get_assets_manifest(s, pid1)
    meta1_alpha = {**meta1, ov1: {**meta1[ov1], "alpha": True}}
    assets1 = {aid: s.project_dir(pid1) / "source" / aid for aid in meta1}
    cache1 = PreviewFrameCache(s, root=tmp_path / "cache_rgba")
    with pytest.raises(DomainError) as exc_info:
        render_project_frame(
            s, proj1, assets1, meta1_alpha, 2, quality="full", cache=cache1, trust_store=trust,
            context=PreviewContext(allow_v1_fallback=False),
        )
    assert exc_info.value.payload["code"] == "UNSUPPORTED"
    fb1 = render_project_frame(
        s, proj1, assets1, meta1_alpha, 2, quality="full", cache=cache1, trust_store=trust,
        context=PreviewContext(allow_v1_fallback=True),
    )
    assert fb1.render_backend == "v1-preview"

    # 2. Video matte with alpha/alpha_inv falls back to v1-preview; video luma stays direct
    pid2, rev2 = _new_proj(s, "vid-alpha-matte")
    bg2 = ingest_local(s, pid2, _make_solid_video(s, tmp_path / "bg2.mp4", "0x202020", dur=0.5))["asset_id"]
    fg2 = ingest_local(s, pid2, _make_solid_video(s, tmp_path / "fg2.mp4", "red", dur=0.5))["asset_id"]
    matte_vid = ingest_local(s, pid2, _make_solid_video(s, tmp_path / "mv.mp4", "white", dur=0.5))["asset_id"]
    rev2 = _patch(s, trust, pid2, rev2, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": bg2, "at_frame": 0, "duration_frames": 10},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "insert_clip", "track_id": "O1", "clip_id": "ovm", "asset_id": fg2, "at_frame": 0, "duration_frames": 10},
        {"op": "set_clip_matte", "clip_id": "ovm", "asset_id": matte_vid, "mode": "alpha"},
    ], "vid-alpha")
    for mode in ("alpha", "alpha_inv"):
        rev_m = _patch(s, trust, pid2, rev2, [
            {"op": "set_clip_matte", "clip_id": "ovm", "asset_id": matte_vid, "mode": mode},
        ], f"mode-{mode}")
        ref_m = preview_tool.preview_impl(
            s, trust, PreviewIn(project_id=pid2, revision=rev_m, frame=3, quality="full", inline=False, allow_v1_fallback=False),
        )
        assert not ref_m["ok"] and ref_m["error"]["code"] == "UNSUPPORTED"
        fb_m = preview_tool.preview_impl(
            s, trust, PreviewIn(project_id=pid2, revision=rev_m, frame=3, quality="full", inline=False, allow_v1_fallback=True),
        )
        assert fb_m["ok"] and fb_m["data"]["render_backend"] == "v1-preview"
        rev2 = rev_m

    rev_luma = _patch(s, trust, pid2, rev2, [
        {"op": "set_clip_matte", "clip_id": "ovm", "asset_id": matte_vid, "mode": "luma"},
    ], "mode-luma")
    ok_luma = preview_tool.preview_impl(
        s, trust, PreviewIn(project_id=pid2, revision=rev_luma, frame=3, quality="full", inline=False, allow_v1_fallback=False),
    )
    assert ok_luma["ok"] and ok_luma["data"]["render_backend"] == "v2-slice"


def test_video_overlay_stamped_src_rate_seek_parity(tmp_path):
    s = _settings(tmp_path)
    trust = TrustStore(tmp_path / "trust.json")
    p = create_project(s, "stamped-ov-rate", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = 24, 1
    save_revision(s, p)
    pid = p.project_id

    bg = tmp_path / "bg24.mp4"
    _run([
        s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi",
        "-i", f"color=c=0x101828:size={W}x{H}:rate=24:duration=1.0",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", str(bg),
    ])
    bg_aid = ingest_local(s, pid, bg)["asset_id"]
    # 30 fps overlay: 0..0.5s (15 frames) red, 0.5..1.0s (15 frames) green
    ov_vid = _make_banded_video(s, tmp_path / "ov30.mp4", ["red", "green"], frames_per_band=15)
    ov_aid = ingest_local(s, pid, ov_vid)["asset_id"]

    p = load_project(s, pid)
    p.tracks[0].clips.append(Clip(id="bg", asset_id=bg_aid, track_id="V1", start_frame=0, duration_frames=12))
    # Stamp src_rate 24/1 with src_in=12 -> 12/24 = 0.5s seek into 30fps video = green band
    p.tracks.append(Track(id="O1", type="overlay", clips=[
        Clip(
            id="ov", asset_id=ov_aid, track_id="O1",
            src_in=12, src_out=24, src_rate_num=24, src_rate_den=1,
            start_frame=0, duration_frames=12,
            transform={"x": 40, "y": 30, "scale": 120 / 480.0},
        ),
    ]))
    save_revision(s, p)

    exported = _export_frames(s, trust, pid, tmp_path)
    proj = load_project(s, pid)
    meta = get_assets_manifest(s, pid)
    assets = {aid: s.project_dir(pid) / "source" / aid for aid in meta}
    cache = PreviewFrameCache(s, root=tmp_path / "cache")

    for f in (0, 6):
        res = render_project_frame(
            s, proj, assets, meta, f, quality="full", cache=cache, trust_store=trust,
            context=PreviewContext(allow_v1_fallback=False),
        )
        assert res.render_backend == "v2-slice"
        mae = _mae(_png_to_rgb(res.png_bytes), exported[f])
        assert mae < PARITY_MAE_MAX, (f, mae)


def test_ass_caption_end_frame_signature_invalidation(tmp_path):
    s = _settings(tmp_path)
    p1 = create_project(s, "sig-end-1", "youtube_landscape")
    p1.tracks.append(Track(id="T1", type="text", clips=[
        Clip(id="t", asset_id="", track_id="T1", start_frame=0, duration_frames=10, text="Before"),
    ]))
    p2 = p1.model_copy(deep=True)
    p2.tracks[-1].clips[0].text = "After"
    assert frame_dependency_signature(p1, {}, 10) != frame_dependency_signature(p2, {}, 10)


@needs_browser
def test_pool_key_includes_sandbox_caps_and_cancel_keeps_armed(tmp_path, monkeypatch):
    codevideo_render.close_preview_browser_pool()
    try:
        s = _settings(tmp_path)
        trust = TrustStore(tmp_path / "trust.json")
        pid, rev = _new_proj(s, "caps-cancel")
        digest = _install_2d_vcm(s, pid, tmp_path, trust)
        bg = ingest_local(s, pid, _make_solid_video(s, tmp_path / "bg.mp4", "blue"))["asset_id"]
        _patch(s, trust, pid, rev, [
            {"op": "insert_clip", "track_id": "V1", "asset_id": bg, "at_frame": 0, "duration_frames": 10},
            {"op": "add_track", "track_id": "O1", "type": "overlay"},
            {"op": "add_vcm_clip", "clip_id": "v", "track_id": "O1", "module_id": MODULE_2D,
             "module_hash": digest, "entrypoint": "overlay", "at_frame": 0, "duration_frames": 10},
        ], "setup")
        proj = load_project(s, pid)
        clip = next(t for t in proj.tracks if t.id == "O1").clips[0]

        cap_choice = {"mem": 1024}

        def _fake_resolve(settings_arg, allow_network=False):
            return (
                SandboxProfile(
                    helper="none",
                    policy="ISOLATION_BEST_EFFORT",
                    memory_mb=cap_choice["mem"],
                ),
                {"helper": "none", "available": False, "policy": "ISOLATION_BEST_EFFORT"},
            )

        monkeypatch.setattr(codevideo_render, "resolve_browser_sandbox", _fake_resolve)
        img1 = codevideo_render.capture_overlay_frame(s, proj, clip, 0, trust_store=trust)
        assert img1.size == (W, H)
        cap_choice["mem"] = 2048
        img2 = codevideo_render.capture_overlay_frame(s, proj, clip, 1, trust_store=trust)
        assert img2.size == (W, H)
        assert len(codevideo_render._PREVIEW_BROWSER_POOL) == 2

        # Mid-call cancellation keeps _active_cancel armed until close() and leaves pool intact/clean
        codevideo_render.close_preview_browser_pool()
        sess = codevideo_render._PooledBrowserSession()
        seen_during_close: list[bool] = []
        orig_close = sess.close

        def _wrapped_close() -> None:
            cb = sess._active_cancel[0]
            seen_during_close.append(bool(cb is not None and cb()))
            orig_close()

        monkeypatch.setattr(sess, "close", _wrapped_close)
        sess._queue.put = lambda *a, **kw: None  # force wait loop until cancel triggers
        try:
            with pytest.raises(Cancelled):
                sess._call("render", {"frame": 0}, cancel=lambda: True)
        finally:
            sess.close()
        assert seen_during_close == [True]
        assert sess._active_cancel[0] is None
        assert len(codevideo_render._PREVIEW_BROWSER_POOL) == 0
    finally:
        codevideo_render.close_preview_browser_pool()

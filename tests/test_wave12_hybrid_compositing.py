"""Wave 12 W12-03: Advanced Hybrid VCM Compositing tests.

Covers:
1. Straight vs premultiplied alpha normalization (zero dark halo on translucent red).
2. Track & luma mattes (alpha, alpha_inv, luma, luma_inv, feather_px, src_in > 0)
   on both footage overlays and VCM overlays, plus QA/op validation.
3. Tracked ellipse mask shape fix (_apply_tracked_masks).
4. H2 video_slot/image_slot, H3 video_frame preflight, and mixed GLB model_slot +
   video_slot inside one composition + tracked motion callout.
5. Caption layering above full-frame VCM/GLB overlays & overlapping transition guards.
6. Full editable project E2E: >=2 footage sources + TSX composition + GLB Product
   Orbit + track matte + native captions + transition + audio -> MP4 export +
   editable ZIP handoff (CRC verified, retained source TSX, asset provenance).
"""
from __future__ import annotations

import json
import shutil
import struct
import subprocess
import time
import zipfile
from fractions import Fraction
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

from vidcraft.app.assets import get_assets_manifest, ingest_local, register_font_family
from vidcraft.app.maintain import package_project
from vidcraft.app.projects import create_project
from vidcraft.codevideo.build import build_module
from vidcraft.codevideo.model_scene import MODEL_SCENE_ID, create_model_scene
from vidcraft.codevideo.package import build_package, inspect_package
from vidcraft.codevideo.runtime import probe_build, probe_render
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain import op_catalog
from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import Canvas, Clip, MatteRef, Project, Timebase, Track, Transition, VcmRef
from vidcraft.mcp.contracts import PatchIn
from vidcraft.mcp.tools import render, timeline
from vidcraft.render import codevideo_render, compositing, ffmpeg_backend
from vidcraft.render import qa as QA
from vidcraft.resources import packaged_yaml
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision
from vidcraft.timeline.transaction import apply_ops

W, H = 320, 180

HAS_BROWSER = bool(probe_render().get("configured"))
HAS_BUILD = bool(probe_build().get("configured"))
needs_browser = pytest.mark.skipif(not HAS_BROWSER, reason="Managed Chromium is unavailable")
needs_build = pytest.mark.skipif(not HAS_BUILD, reason="Node/esbuild toolchain is unavailable")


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


def _make_solid_video(
    s: Settings,
    path: Path,
    color: str,
    *,
    fps: Fraction = Fraction(30, 1),
    duration_sec: float = 1.0,
    hz: int | None = None,
    size: tuple[int, int] = (W, H),
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        s.ffmpeg_bin, "-v", "error", "-y",
        "-f", "lavfi", "-i", f"color={color}:s={size[0]}x{size[1]}:r={fps}:d={duration_sec}",
    ]
    if hz is not None:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency={hz}:sample_rate=48000:duration={duration_sec}"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast"]
    if hz is not None:
        cmd += ["-c:a", "aac"]
    cmd.append(str(path))
    _run(cmd)
    return path


def _make_split_image(path: Path, left_rgba: tuple[int, int, int, int],
                      right_rgba: tuple[int, int, int, int],
                      size: tuple[int, int] = (W, H)) -> Path:
    arr = np.zeros((size[1], size[0], 4), dtype=np.uint8)
    arr[:, : size[0] // 2] = left_rgba
    arr[:, size[0] // 2 :] = right_rgba
    Image.fromarray(arr, "RGBA").save(path)
    return path


def _make_banded_video(
    s: Settings,
    path: Path,
    colors: list[str],
    *,
    fps: Fraction = Fraction(30, 1),
    frames_per_band: int = 12,
) -> Path:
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
        "-framerate", f"{fps.numerator}/{fps.denominator}",
        "-i", str(frames_dir / "f_%05d.png"),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
        str(path),
    ])
    return path


def _triangle_glb(dest: Path, *, rgba: tuple[float, float, float, float] = (0.95, 0.2, 0.1, 1.0)) -> Path:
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
            "pbrMetallicRoughness": {"baseColorFactor": list(rgba), "metallicFactor": 0.0},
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
    dry = timeline.timeline_patch_impl(
        s, store, PatchIn(project_id=pid, base_revision=base_rev, ops=ops, request_id=req_id, dry_run=True),
    )
    assert dry["ok"], dry
    applied = timeline.timeline_patch_impl(
        s, store, PatchIn(project_id=pid, base_revision=base_rev, ops=ops, request_id=req_id, dry_run=False),
    )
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


# ---------------------------------------------------------------------------
# 1. Straight vs Premultiplied Alpha Pixel-Level Regression
# ---------------------------------------------------------------------------


def test_premultiplied_vs_straight_alpha_zero_dark_halo():
    """50% translucent red over black/white produces exact expected RGB with zero dark halo."""
    size = (16, 16)
    white = Image.new("RGBA", size, (255, 255, 255, 255))
    black = Image.new("RGBA", size, (0, 0, 0, 255))

    # Straight 50% red (alpha=128 -> 128/255 = 0.50196):
    straight_red = Image.new("RGBA", size, (255, 0, 0, 128))
    # Premultiplied 50% red: RGB scaled by alpha -> (128, 0, 0, 128)
    premul_red = compositing.to_premultiplied(straight_red)
    assert premul_red.getpixel((0, 0)) == (128, 0, 0, 128)

    # Naive blending without premultiplied normalization causes dark halo (R=191 instead of 255 over white).
    haloed = compositing.blend(white, premul_red, mode="normal", opacity=1.0)
    assert haloed.getpixel((0, 0))[0] <= 192

    # composite_rgba with alpha_mode="premultiplied" matches canonical straight compositing exactly.
    over_white_straight = compositing.composite_rgba(white, straight_red, alpha_mode="straight")
    over_white_premul = compositing.composite_rgba(white, premul_red, alpha_mode="premultiplied")
    assert over_white_straight.getpixel((0, 0)) == (255, 127, 127, 255)
    assert over_white_premul.getpixel((0, 0)) == (255, 127, 127, 255)

    over_black_straight = compositing.composite_rgba(black, straight_red, alpha_mode="straight")
    over_black_premul = compositing.composite_rgba(black, premul_red, alpha_mode="premultiplied")
    assert over_black_straight.getpixel((0, 0)) == (128, 0, 0, 255)
    assert over_black_premul.getpixel((0, 0)) == (128, 0, 0, 255)


@needs_browser
def test_chromium_premultiplied_vcm_normalizes_to_straight_without_halo(tmp_path):
    """WebGL premultiplied VCM module normalizes via from_premultiplied in capture_overlay_frame + export."""
    s = _settings(tmp_path)
    p = create_project(s, "premul-webgl", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    pid = p.project_id

    white_bg = ingest_local(s, pid, _make_solid_video(s, tmp_path / "white.mp4", "white"))["asset_id"]
    src = tmp_path / "premul_vcm"
    src.mkdir()
    mod_id = "org.vidcraft.tests.premul_webgl"
    (src / "manifest.json").write_text(json.dumps({
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": mod_id,
        "version": "1.0.0",
        "runtime": {
            "type": "browser-html",
            "entry": "index.html",
            "seek_api": "window.VidCraft.seek",
            "deterministic": True,
            "offline": True,
        },
        "canvas": {
            "width": W, "height": H, "fps": {"num": 30, "den": 1},
            "duration_frames": 8, "alpha_mode": "premultiplied", "background": "transparent",
        },
        "entrypoints": [{
            "id": "overlay", "role": "overlay", "entry": "index.html",
            "input_ports": [], "output_ports": [{"name": "rgba", "type": "video_frame"}],
        }],
        "license": "Apache-2.0",
    }), encoding="utf-8")
    # WebGL with premultipliedAlpha:false writes exact premultiplied byte values (128, 0, 0, 128) into PNG.
    (src / "index.html").write_text("""<!doctype html>
<style>html,body{margin:0;background:transparent;overflow:hidden}</style>
<canvas id="c" width="320" height="180"></canvas>
<script>
const gl = document.getElementById("c").getContext("webgl", {alpha:true, premultipliedAlpha:false, preserveDrawingBuffer:true});
window.VidCraft = {
  seek: () => {
    gl.viewport(0, 0, 320, 180);
    gl.clearColor(128/255, 0, 0, 128/255);
    gl.clear(gl.COLOR_BUFFER_BIT);
    gl.finish();
  }
};
</script>""", encoding="utf-8")
    modules = s.project_dir(pid) / ".vidcraft" / "modules"
    modules.mkdir(parents=True, exist_ok=True)
    pkg = modules / "premul.vcm"
    build_package(src, pkg)
    sha = inspect_package(pkg)["sha256"]
    store = TrustStore(tmp_path / "trust.json")
    store.approve(sha, level="local", package_id=mod_id)

    _apply_patch(s, store, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": white_bg, "at_frame": 0, "duration_frames": 4},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "add_vcm_clip", "track_id": "O1", "module_id": mod_id, "module_hash": f"sha256:{sha}",
         "entrypoint": "overlay", "at_frame": 0, "duration_frames": 4},
    ], "mount-premul")
    loaded = load_project(s, pid)
    ov_clip = loaded.track("O1").clips[0]

    captured = codevideo_render.capture_overlay_frame(s, loaded, ov_clip, 0, trust_store=store)
    r, g, b, a = captured.getpixel((100, 90))
    assert r >= 250 and g == 0 and b == 0 and 126 <= a <= 130, (r, g, b, a)

    exported_mp4 = _run_export(s, store, pid)
    frames = _decode_video(exported_mp4)
    assert len(frames) == 4
    # BGR pixel on white base should be ~(127, 127, 255) — zero dark halo (red >= 245, never ~191).
    bgr = frames[0][90, 100]
    assert int(bgr[2]) >= 245 and 115 <= int(bgr[1]) <= 140 and 115 <= int(bgr[0]) <= 140, bgr


def test_apply_track_matte_modes_and_feather():
    """apply_track_matte handles alpha, alpha_inv, luma, luma_inv, and GaussianBlur feathering."""
    img = Image.new("RGBA", (64, 32), (255, 0, 0, 255))
    matte = Image.new("RGBA", (64, 32), (0, 0, 0, 0))
    arr = np.asarray(matte).copy()
    # Left half: black RGB + alpha=0; Right half: white RGB + alpha=255
    arr[:, 32:] = (255, 255, 255, 255)
    matte_img = Image.fromarray(arr, "RGBA")

    for mode, left_a, right_a in (
        ("luma", 0, 255),
        ("luma_inv", 255, 0),
        ("alpha", 0, 255),
        ("alpha_inv", 255, 0),
    ):
        out = compositing.apply_track_matte(img, matte_img, mode=mode)
        assert out.getpixel((8, 16))[3] == left_a, (mode, out.getpixel((8, 16)))
        assert out.getpixel((56, 16))[3] == right_a, (mode, out.getpixel((56, 16)))

    feathered = compositing.apply_track_matte(img, matte_img, mode="luma", feather_px=6.0)
    mid_alpha = feathered.getpixel((32, 16))[3]
    assert 60 <= mid_alpha <= 200, mid_alpha


# ---------------------------------------------------------------------------
# 2. Matte Ops, QA Gates & FFmpeg Matte Compositing
# ---------------------------------------------------------------------------


def test_set_and_clear_clip_matte_ops_and_qa_gates(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    assert {"set_clip_matte", "clear_clip_matte"} <= set(op_catalog.op_names())
    p = create_project(s, "matte-ops", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    save_revision(s, p)
    pid = p.project_id

    bg_id = ingest_local(s, pid, _make_solid_video(s, tmp_path / "bg.mp4", "blue"))["asset_id"]
    ov_id = ingest_local(s, pid, _make_solid_video(s, tmp_path / "ov.mp4", "red"))["asset_id"]
    luma_png = tmp_path / "luma.png"
    _make_split_image(luma_png, (0, 0, 0, 255), (255, 255, 255, 255))
    luma_id = ingest_local(s, pid, luma_png)["asset_id"]
    alpha_png = tmp_path / "alpha.png"
    _make_split_image(alpha_png, (0, 0, 0, 0), (255, 255, 255, 255))
    alpha_id = ingest_local(s, pid, alpha_png)["asset_id"]
    opaque_jpg = tmp_path / "opaque.jpg"
    Image.new("RGB", (W, H), (255, 255, 255)).save(opaque_jpg)
    jpg_id = ingest_local(s, pid, opaque_jpg)["asset_id"]

    p = load_project(s, pid)
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": bg_id, "clip_id": "v1", "duration_frames": 15},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "insert_clip", "track_id": "O1", "asset_id": ov_id, "clip_id": "o1", "duration_frames": 15},
    ])

    # Validation errors for non-overlay track, bad feather, negative src_in, empty asset_id.
    for bad_op in (
        {"op": "set_clip_matte", "clip_id": "v1", "asset_id": luma_id},
        {"op": "set_clip_matte", "clip_id": "o1", "asset_id": luma_id, "feather_px": 129.0},
        {"op": "set_clip_matte", "clip_id": "o1", "asset_id": luma_id, "src_in": -1},
        {"op": "set_clip_matte", "clip_id": "o1", "asset_id": ""},
    ):
        with pytest.raises(DomainError) as exc:
            apply_ops(nxt, [bad_op])
        assert exc.value.payload["code"] == "SCHEMA"

    # Valid set_clip_matte + clear_clip_matte.
    matted, _ = apply_ops(nxt, [
        {"op": "set_clip_matte", "clip_id": "o1", "asset_id": luma_id, "mode": "luma", "src_in": 2, "feather_px": 4.0},
    ])
    assert matted.track("O1").clips[0].matte == MatteRef(
        asset_id=luma_id, mode="luma", src_in=2, feather_px=4.0, enabled=True,
    )
    cleared, _ = apply_ops(matted, [{"op": "clear_clip_matte", "clip_id": "o1"}])
    assert cleared.track("O1").clips[0].matte is None

    # QA preflight checks:
    meta = get_assets_manifest(s, pid)
    assets = {
        aid: str(s.project_dir(pid) / "source" / aid)
        for aid in (bg_id, ov_id, luma_id, alpha_id, jpg_id)
    }
    assert QA.preflight(matted, assets, meta, s)["ok"] is True

    # Missing matte asset -> MISSING_ASSET.
    missing_proj = matted.model_copy(deep=True)
    missing_proj.track("O1").clips[0].matte = MatteRef(asset_id="does_not_exist", mode="luma")
    rep_missing = QA.preflight(missing_proj, assets, meta, s)
    assert rep_missing["ok"] is False
    assert any(b.startswith("MISSING_ASSET") and "does_not_exist" in b for b in rep_missing["blocks"])

    # alpha/alpha_inv matte on opaque JPEG/MP4 -> UNSUPPORTED block.
    bad_alpha = matted.model_copy(deep=True)
    bad_alpha.track("O1").clips[0].matte = MatteRef(asset_id=jpg_id, mode="alpha")
    rep_alpha = QA.preflight(bad_alpha, assets, meta, s)
    assert rep_alpha["ok"] is False
    assert any("alpha" in b and "UNSUPPORTED" in b for b in rep_alpha["blocks"])

    # alpha matte on RGBA PNG -> ok.
    good_alpha = matted.model_copy(deep=True)
    good_alpha.track("O1").clips[0].matte = MatteRef(asset_id=alpha_id, mode="alpha_inv")
    assert QA.preflight(good_alpha, assets, meta, s)["ok"] is True

    # VCM clip with matte is NOT blocked by _vcm_ignored_features.
    monkeypatch.setattr(QA, "probe_render", lambda: {"configured": True, "reason": "ok"})
    store = TrustStore(tmp_path / "trust.json")
    h = "sha256:" + "a" * 64
    store.approve(h, level="local", package_id="org.test.vcm")
    vcm_proj = matted.model_copy(deep=True)
    vcm_proj.track("O1").clips[0] = Clip(
        id="vcm_m", asset_id="", track_id="O1", duration_frames=15,
        vcm=VcmRef(module_id="org.test.vcm", module_hash=h),
        matte=MatteRef(asset_id=luma_id, mode="luma", feather_px=2.0),
    )
    assert QA.preflight(vcm_proj, assets, meta, s, trust_store=store)["ok"] is True

    # Overlapping sequential transitions exceeding middle clip duration -> UNSUPPORTED in QA & render.
    overlap_proj = Project(
        project_id="ovtr",
        canvas=Canvas(width=W, height=H),
        timebase=Timebase(fps_num=30, fps_den=1),
        tracks=[Track(id="V1", type="video", clips=[
            Clip(id="c1", asset_id=bg_id, track_id="V1", start_frame=0, duration_frames=20, src_out=20),
            Clip(id="c2", asset_id=ov_id, track_id="V1", start_frame=20, duration_frames=14, src_out=14),
            Clip(id="c3", asset_id=bg_id, track_id="V1", start_frame=34, duration_frames=20, src_out=20),
        ])],
        transitions=[
            Transition(id="transition.crossfade", left_clip_id="c1", right_clip_id="c2", duration_frames=10),
            Transition(id="transition.crossfade", left_clip_id="c2", right_clip_id="c3", duration_frames=10),
        ],
    )
    rep_ov = QA.preflight(overlap_proj, assets, meta, s)
    assert not rep_ov["ok"] and any("overlapping sequential transitions" in b for b in rep_ov["blocks"])
    with pytest.raises(DomainError) as exc_ov:
        ffmpeg_backend.render_project(
            s, overlap_proj, {k: Path(v) for k, v in assets.items()},
            tmp_path / "ovtr.mp4", asset_meta=meta,
        )
    assert exc_ov.value.payload["code"] == "UNSUPPORTED"


@needs_browser
def test_ffmpeg_track_mattes_footage_and_vcm_all_modes_feather_and_src_in(tmp_path):
    """Real FFmpeg export with alpha/alpha_inv/luma/luma_inv, feather_px, and src_in > 0 on footage & VCM."""
    s = _settings(tmp_path)
    p = create_project(s, "matte-ffmpeg", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    pid = p.project_id

    blue_id = ingest_local(s, pid, _make_solid_video(s, tmp_path / "blue.mp4", "blue"))["asset_id"]
    red_id = ingest_local(s, pid, _make_solid_video(s, tmp_path / "red.mp4", "red"))["asset_id"]

    luma_png = _make_split_image(tmp_path / "luma.png", (0, 0, 0, 255), (255, 255, 255, 255))
    luma_id = ingest_local(s, pid, luma_png)["asset_id"]

    alpha_png = _make_split_image(tmp_path / "alpha.png", (0, 0, 0, 0), (255, 255, 255, 255))
    alpha_id = ingest_local(s, pid, alpha_png)["asset_id"]

    # Banded matte video: frames 0..11 black, 12..23 white.
    matte_vid = _make_banded_video(s, tmp_path / "matte_vid.mp4", ["black", "white"], frames_per_band=12)
    matte_vid_id = ingest_local(s, pid, matte_vid)["asset_id"]

    # Real VCM overlay with green horizontal bar across x=[40..280], y=[60..120].
    vcm_src = tmp_path / "vcm_bar"
    vcm_src.mkdir()
    mod_id = "org.vidcraft.tests.matte_vcm"
    (vcm_src / "manifest.json").write_text(json.dumps({
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": mod_id, "version": "1.0.0",
        "runtime": {"type": "browser-html", "entry": "index.html",
                    "seek_api": "window.VidCraft.seek", "deterministic": True, "offline": True},
        "canvas": {"width": W, "height": H, "fps": {"num": 30, "den": 1},
                   "duration_frames": 20, "alpha_mode": "straight", "background": "transparent"},
        "entrypoints": [{"id": "overlay", "role": "overlay", "entry": "index.html",
                         "input_ports": [], "output_ports": [{"name": "rgba", "type": "video_frame"}]}],
        "license": "Apache-2.0",
    }), encoding="utf-8")
    (vcm_src / "index.html").write_text("""<!doctype html>
<style>html,body{margin:0;background:transparent}
#bar{position:absolute;left:40px;top:60px;width:240px;height:60px;background:#00ff00}</style>
<div id="bar"></div>
<script>window.VidCraft={seek:()=>{}};</script>""", encoding="utf-8")
    modules = s.project_dir(pid) / ".vidcraft" / "modules"
    modules.mkdir(parents=True, exist_ok=True)
    pkg = modules / "bar.vcm"
    build_package(vcm_src, pkg)
    sha = inspect_package(pkg)["sha256"]
    store = TrustStore(tmp_path / "trust.json")
    store.approve(sha, level="local", package_id=mod_id)

    # 1. Footage overlay: test luma, luma_inv, alpha, alpha_inv.
    base_rev = _apply_patch(s, store, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": blue_id, "at_frame": 0, "duration_frames": 8},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "insert_clip", "track_id": "O1", "clip_id": "ov", "asset_id": red_id, "at_frame": 0, "duration_frames": 8},
        {"op": "set_transform", "clip_id": "ov", "transform": {"x": 0, "y": 0, "scale": W / 480.0}},
    ], "init-matte")

    rev = base_rev
    for idx, (m_aid, m_mode, expect_left_red, expect_right_red) in enumerate((
        (luma_id, "luma", False, True),
        (luma_id, "luma_inv", True, False),
        (alpha_id, "alpha", False, True),
        (alpha_id, "alpha_inv", True, False),
    )):
        rev = _apply_patch(s, store, pid, rev, [
            {"op": "set_clip_matte", "clip_id": "ov", "asset_id": m_aid, "mode": m_mode},
        ], f"mode-{idx}")
        out = _run_export(s, store, pid)
        fr = _decode_video(out)[4]
        left_bgr, right_bgr = fr[90, 40], fr[90, 280]
        if expect_left_red:
            assert left_bgr[2] > 210 and left_bgr[0] < 30, (m_mode, left_bgr)
        else:
            assert left_bgr[0] > 210 and left_bgr[2] < 30, (m_mode, left_bgr)
        if expect_right_red:
            assert right_bgr[2] > 210 and right_bgr[0] < 30, (m_mode, right_bgr)
        else:
            assert right_bgr[0] > 210 and right_bgr[2] < 30, (m_mode, right_bgr)

    # 2. Feathered luma matte produces smooth transition across x=160 boundary.
    rev = _apply_patch(s, store, pid, rev, [
        {"op": "set_clip_matte", "clip_id": "ov", "asset_id": luma_id, "mode": "luma", "feather_px": 12.0},
    ], "feather")
    feathered_fr = _decode_video(_run_export(s, store, pid))[4]
    seam_bgr = feathered_fr[90, 160]
    assert 40 < int(seam_bgr[0]) < 215 and 40 < int(seam_bgr[2]) < 215, seam_bgr

    # 3. Independent src_in > 0 on video matte (frames 0..11 black, 12..23 white -> src_in=12 shows red at frame 0!).
    rev = _apply_patch(s, store, pid, rev, [
        {"op": "set_clip_matte", "clip_id": "ov", "asset_id": matte_vid_id, "mode": "luma", "src_in": 12},
    ], "matte-src-in")
    src_in_fr = _decode_video(_run_export(s, store, pid))[0]
    assert src_in_fr[90, 160, 2] > 210 and src_in_fr[90, 160, 0] < 30, src_in_fr[90, 160]

    # 4. VCM overlay + alpha_inv matte (multiplies VCM's own alpha with matte!).
    rev = _apply_patch(s, store, pid, rev, [
        {"op": "remove_clip", "clip_id": "ov"},
        {"op": "add_vcm_clip", "clip_id": "vcm_ov", "track_id": "O1", "module_id": mod_id,
         "module_hash": f"sha256:{sha}", "entrypoint": "overlay", "at_frame": 0, "duration_frames": 8},
        {"op": "set_clip_matte", "clip_id": "vcm_ov", "asset_id": alpha_id, "mode": "alpha_inv"},
    ], "vcm-matte")
    vcm_fr = _decode_video(_run_export(s, store, pid))[3]
    # Left half (alpha_inv keeps): inside bar (y=90,x=80) is green; outside bar (y=20,x=80) stays blue base!
    assert vcm_fr[90, 80, 1] > 210 and vcm_fr[90, 80, 0] < 30, vcm_fr[90, 80]
    assert vcm_fr[20, 80, 0] > 210 and vcm_fr[20, 80, 1] < 30, vcm_fr[20, 80]
    # Right half (alpha_inv masks out): even inside bar (y=90,x=240) stays blue base!
    assert vcm_fr[90, 240, 0] > 210 and vcm_fr[90, 240, 1] < 30, vcm_fr[90, 240]


def test_tracked_ellipse_mask_shape_is_elliptical_not_rectangular(tmp_path):
    """_apply_tracked_masks ellipse uses true ellipse distance (corners unaffected, center darkened)."""
    s = _settings(tmp_path)
    p = create_project(s, "ellipse-mask", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    save_revision(s, p)
    pid = p.project_id

    white_id = ingest_local(s, pid, _make_solid_video(s, tmp_path / "white.mp4", "white"))["asset_id"]
    store = TrustStore(tmp_path / "trust.json")
    _apply_patch(s, store, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "clip_id": "v1", "asset_id": white_id, "duration_frames": 6},
        {"op": "mask_track_add", "clip_id": "v1", "shape": "ellipse",
         "keyframes": [
             {"frame": 0, "x": 0.2, "y": 0.2, "w": 0.6, "h": 0.6},
             {"frame": 5, "x": 0.2, "y": 0.2, "w": 0.6, "h": 0.6},
         ],
         "feather_px": 1.0, "effect": "darken", "value": 1.5},
    ], "ellipse")
    out = _run_export(s, store, pid)
    fr = _decode_video(out)[2]
    # Bounding box is x in [64..256], y in [36..144].
    # Center (160, 90) is inside the ellipse -> darkened!
    # Corner of bounding box (68, 40) is inside rect but OUTSIDE inscribed ellipse -> stays white!
    center_luma = float(fr[90, 160].mean())
    corner_luma = float(fr[40, 68].mean())
    assert center_luma < 150, center_luma
    assert corner_luma > 210, corner_luma


# ---------------------------------------------------------------------------
# 3. Mixed GLB + H2 Footage Slot + H3 Preflight + Motion Callout
# ---------------------------------------------------------------------------


@needs_browser
def test_mixed_glb_and_h2_video_slot_in_one_composition_with_motion_callout(tmp_path):
    """One VCM composition binds BOTH model_slot (GLB) and video_slot (footage) alongside a motion callout."""
    s = _settings(tmp_path)
    p = create_project(s, "mixed-glb-footage", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    pid = p.project_id

    bg_id = ingest_local(s, pid, _make_solid_video(s, tmp_path / "bg.mp4", "0x141828"))["asset_id"]
    slot_vid_id = ingest_local(s, pid, _make_solid_video(s, tmp_path / "slot.mp4", "0x00ff00"))["asset_id"]
    callout_png = tmp_path / "callout.png"
    Image.new("RGBA", (60, 30), (255, 220, 0, 255)).save(callout_png)
    callout_id = ingest_local(s, pid, callout_png)["asset_id"]
    glb_id = ingest_local(s, pid, _triangle_glb(tmp_path / "tri.glb", rgba=(0.95, 0.15, 0.1, 1.0)))["asset_id"]

    src = tmp_path / "mixed_vcm"
    src.mkdir()
    three_js = packaged_yaml("model_scene/three-gltf.min.js")
    assert three_js is not None and three_js.is_file()
    shutil.copyfile(three_js, src / "three-gltf.min.js")
    mod_id = "org.vidcraft.tests.mixed_glb_slot"
    (src / "manifest.json").write_text(json.dumps({
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": mod_id, "version": "1.0.0",
        "runtime": {"type": "browser-html", "entry": "index.html",
                    "seek_api": "window.VidCraft.seek", "deterministic": True, "offline": True},
        "canvas": {"width": W, "height": H, "fps": {"num": 30, "den": 1},
                   "duration_frames": 24, "alpha_mode": "straight", "background": "transparent"},
        "entrypoints": [{"id": "overlay", "role": "overlay", "entry": "index.html",
                         "input_ports": [], "output_ports": [{"name": "rgba", "type": "video_frame"}]}],
        "media_bindings": [
            {"name": "footage", "type": "video_slot", "required": True, "render_mode": "host_composite"},
            {"name": "model", "type": "model_slot", "required": True, "render_mode": "browser_model"},
        ],
        "license": "Apache-2.0",
    }), encoding="utf-8")
    (src / "index.html").write_text("""<!doctype html>
<style>
  html,body{margin:0;width:100%;height:100%;background:transparent;overflow:hidden}
  #slotImg{position:absolute;left:16px;top:30px;width:96px;height:120px;object-fit:cover}
  #gl{position:absolute;left:140px;top:10px;width:170px;height:160px}
</style>
<img id="slotImg" data-vc-slot="footage" />
<canvas id="gl" width="170" height="160"></canvas>
<script src="./three-gltf.min.js"></script>
<script>
const { AmbientLight, DirectionalLight, GLTFLoader, PerspectiveCamera, Scene, WebGLRenderer } = window.VidCraftThree;
let renderer, scene, camera, ready;
async function init() {
  const canvas = document.getElementById("gl");
  renderer = new WebGLRenderer({ canvas, alpha: true, antialias: true, preserveDrawingBuffer: true });
  renderer.setClearColor(0x000000, 0);
  renderer.setPixelRatio(1);
  renderer.setSize(170, 160, false);
  scene = new Scene();
  camera = new PerspectiveCamera(35, 170/160, 0.05, 40);
  camera.position.set(0, 0, 3.2);
  camera.lookAt(0, 0, 0);
  scene.add(new AmbientLight(0xffffff, 1.2));
  const dir = new DirectionalLight(0xffffff, 1.8);
  dir.position.set(2, 2, 4);
  scene.add(dir);
  const b64 = window.__VCM_MODELS__ && window.__VCM_MODELS__.model;
  const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
  const gltf = await new GLTFLoader().parseAsync(bytes.buffer, "");
  scene.add(gltf.scene);
}
window.VidCraft = {
  async seek(frame) {
    ready ??= init();
    await ready;
    renderer.render(scene, camera);
    renderer.getContext().finish();
  }
};
</script>""", encoding="utf-8")
    modules = s.project_dir(pid) / ".vidcraft" / "modules"
    modules.mkdir(parents=True, exist_ok=True)
    pkg = modules / "mixed.vcm"
    build_package(src, pkg)
    sha = inspect_package(pkg)["sha256"]
    store = TrustStore(tmp_path / "trust.json")
    store.approve(sha, level="local", package_id=mod_id)

    _apply_patch(s, store, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": bg_id, "at_frame": 0, "duration_frames": 10},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "add_vcm_clip", "clip_id": "mixed", "track_id": "O1", "module_id": mod_id,
         "module_hash": f"sha256:{sha}", "entrypoint": "overlay", "at_frame": 0, "duration_frames": 10,
         "bindings": {"footage": slot_vid_id, "model": glb_id}},
        {"op": "add_track", "track_id": "O2", "type": "overlay"},
        {"op": "insert_clip", "track_id": "O2", "clip_id": "callout", "asset_id": callout_id,
         "at_frame": 0, "duration_frames": 10},
        {"op": "set_transform", "clip_id": "callout", "transform": {"x": 20, "y": 135, "scale": 60.0 / 480.0}},
        {"op": "motion_add", "clip_id": "callout", "property": "x",
         "keyframes": [{"frame": 0, "value": 20.0}, {"frame": 9, "value": 220.0}]},
    ], "mixed-mount")

    out = _run_export(s, store, pid)
    frames = _decode_video(out)
    assert len(frames) == 10
    # Bound video_slot footage (green) rendered at left (x=60, y=80):
    assert frames[4][80, 60, 1] > 200 and frames[4][80, 60, 2] < 30, frames[4][80, 60]
    # Bound GLB model (red triangle) rendered on the right canvas (x in 140..310, y in 10..170):
    right_region = frames[4][10:170, 140:310].astype(np.int16)
    red_pixels = (right_region[:, :, 2] > 120) & (right_region[:, :, 2] > right_region[:, :, 0] + 50)
    assert int(red_pixels.sum()) > 100
    # Tracked motion callout moved right from frame 0 to frame 9:
    f0_yellow = np.where((frames[0][135:165, :, 2] > 200) & (frames[0][135:165, :, 1] > 180))[1]
    f9_yellow = np.where((frames[9][135:165, :, 2] > 200) & (frames[9][135:165, :, 1] > 180))[1]
    assert len(f0_yellow) > 50 and len(f9_yellow) > 50
    assert float(f9_yellow.mean()) > float(f0_yellow.mean()) + 120


def test_h3_bindings_preflight_unlocked(tmp_path, monkeypatch):
    """H3 effect video_frame bindings validate cleanly in QA.preflight without false UNSUPPORTED."""
    s = _settings(tmp_path)
    p = create_project(s, "h3-preflight", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    save_revision(s, p)
    pid = p.project_id

    vid_id = ingest_local(s, pid, _make_solid_video(s, tmp_path / "v.mp4", "red"))["asset_id"]
    src = tmp_path / "h3_fx"
    src.mkdir()
    mod_id = "org.vidcraft.tests.h3_preflight"
    (src / "manifest.json").write_text(json.dumps({
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": mod_id, "version": "1.0.0",
        "runtime": {"type": "browser-html", "entry": "fx.html",
                    "seek_api": "window.VidCraft.seek", "deterministic": True, "offline": True},
        "canvas": {"width": W, "height": H, "fps": {"num": 30, "den": 1},
                   "duration_frames": 48, "alpha_mode": "straight", "background": "transparent"},
        "entrypoints": [{
            "id": "fx", "role": "effect", "entry": "fx.html",
            "input_ports": [{"name": "src", "type": "video_frame", "required": True}],
            "output_ports": [{"name": "rgba", "type": "video_frame"}],
        }],
        "license": "Apache-2.0",
    }), encoding="utf-8")
    (src / "fx.html").write_text("<script>window.VidCraftFx={render:()=>{}};</script>", encoding="utf-8")
    modules = s.project_dir(pid) / ".vidcraft" / "modules"
    modules.mkdir(parents=True, exist_ok=True)
    pkg = modules / "fx.vcm"
    build_package(src, pkg)
    sha = inspect_package(pkg)["sha256"]
    store = TrustStore(tmp_path / "trust.json")
    store.approve(sha, level="local", package_id=mod_id)

    monkeypatch.setattr(QA, "probe_render", lambda: {"configured": True, "reason": "ok"})
    _apply_patch(s, store, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": vid_id, "duration_frames": 10},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "add_vcm_clip", "track_id": "O1", "module_id": mod_id, "module_hash": f"sha256:{sha}",
         "entrypoint": "fx", "at_frame": 0, "duration_frames": 10, "bindings": {"src": vid_id}},
    ], "h3-bind")
    loaded = load_project(s, pid)
    meta = get_assets_manifest(s, pid)
    assets = {vid_id: str(s.project_dir(pid) / "source" / vid_id)}
    rep = QA.preflight(loaded, assets, meta, s, trust_store=store)
    assert rep["ok"] is True, rep

    bad_port = loaded.model_copy(deep=True)
    bad_port.track("O1").clips[0].vcm.bindings = {"unknown": vid_id}
    rep_bad = QA.preflight(bad_port, assets, meta, s, trust_store=store)
    assert rep_bad["ok"] is False and any(b.startswith("PORT_MISMATCH") for b in rep_bad["blocks"])


# ---------------------------------------------------------------------------
# 4. Full Editable Project E2E: Footage + TSX + GLB + Matte + Captions +
#    Transition + Audio -> MP4 Export + Editable ZIP Handoff
# ---------------------------------------------------------------------------


@needs_browser
@needs_build
def test_full_editable_project_e2e_export_and_zip_handoff(tmp_path, staged_caption_font):
    """Complete production workflow with >=2 footage sources, TSX module, GLB orbit, matte,
    native captions layered above overlays, crossfade, audio, MP4 export, and editable ZIP handoff."""
    font, family = staged_caption_font
    s = _settings(tmp_path, caption_fonts=(family,))
    p = create_project(s, "w12-e2e-prod", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    pid = p.project_id

    font_aid = ingest_local(s, pid, font)["asset_id"]
    register_font_family(s, pid, [font_aid], family)

    shot = 16
    overlap = 6
    expected_frames = shot * 2 - overlap  # 26 frames
    shot_a = ingest_local(s, pid, _make_solid_video(s, tmp_path / "shot_a.mp4", "0x223344", hz=440))["asset_id"]
    shot_b = ingest_local(s, pid, _make_solid_video(s, tmp_path / "shot_b.mp4", "0x112255", hz=880))["asset_id"]
    slot_img_path = tmp_path / "card.png"
    Image.new("RGB", (64, 64), (0, 200, 120)).save(slot_img_path)
    slot_img = ingest_local(s, pid, slot_img_path)["asset_id"]
    luma_matte = ingest_local(
        s, pid, _make_split_image(tmp_path / "matte.png", (0, 0, 0, 255), (255, 255, 255, 255)),
    )["asset_id"]
    glb_aid = ingest_local(s, pid, _triangle_glb(tmp_path / "product.glb"))["asset_id"]

    # Build a real TSX VCM overlay with retain_source=True + image_slot binding + full-frame lower tint
    # (so native captions placed afterwards MUST layer ABOVE it!).
    tsx_src = tmp_path / "tsx_badge"
    (tsx_src / "src").mkdir(parents=True)
    tsx_mod_id = "org.vidcraft.tests.e2e_tsx_badge"
    (tsx_src / "manifest.json").write_text(json.dumps({
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": tsx_mod_id, "version": "1.0.0",
        "runtime": {"type": "browser-html", "entry": "index.html",
                    "seek_api": "window.VidCraft.seek", "deterministic": True, "offline": True},
        "canvas": {"width": W, "height": H, "fps": {"num": 30, "den": 1},
                   "duration_frames": 48, "alpha_mode": "straight", "background": "transparent"},
        "entrypoints": [{
            "id": "overlay", "role": "overlay", "entry": "index.html",
            "input_ports": [{"name": "badgeText", "type": "text", "required": True}],
            "output_ports": [{"name": "rgba", "type": "video_frame"}],
        }],
        "media_bindings": [{"name": "thumb", "type": "image_slot", "required": True}],
        "license": "Apache-2.0",
    }), encoding="utf-8")
    (tsx_src / "index.html").write_text("""<!doctype html>
<style>html,body{margin:0;width:100%;height:100%;background:transparent;overflow:hidden}</style>
<div id="root"></div>
<script src="./dist/scene.js"></script>""", encoding="utf-8")
    (tsx_src / "src" / "scene.tsx").write_text("""/* @jsx h */
function h(tag: string, props: Record<string, any> | null, ...children: any[]) {
  const el = document.createElement(tag);
  if (props) {
    for (const [k, v] of Object.entries(props)) {
      if (k === "style" && typeof v === "object") Object.assign(el.style, v);
      else el.setAttribute(k, String(v));
    }
  }
  for (const ch of children) {
    if (typeof ch === "string") el.appendChild(document.createTextNode(ch));
    else if (ch) el.appendChild(ch);
  }
  return el;
}
const root = document.getElementById("root")!;
const card = <img data-vc-slot="thumb" style={{position: "absolute", left: "14px", top: "14px", width: "48px", height: "48px"}} />;
const lowerPlate = <div style={{position: "absolute", left: "0px", top: "100px", width: "320px", height: "80px", background: "#00ff00"}} />;
root.appendChild(card);
root.appendChild(lowerPlate);
(window as any).VidCraft = {
  seek: (frame: number) => {
    const media = (window as any).__VCM_MEDIA__ || {};
    if (media.thumb) (card as HTMLImageElement).src = media.thumb;
  },
};""", encoding="utf-8")

    built = build_module(s, tsx_src, project_id=pid, retain_source=True)
    assert built["source_retained"] is True

    orbit = create_model_scene(s, pid, duration_frames=20, asset_id=glb_aid, props={"orbit_degrees": 90})
    store = TrustStore(tmp_path / "trust.json")
    store.approve(built["sha256"], level="local", package_id=tsx_mod_id)
    store.approve(orbit["sha256"], level="local", package_id=MODEL_SCENE_ID)

    # Set commercial-safe license metadata for generated fixtures.
    from vidcraft.app.assets import save_assets_manifest

    manifest = get_assets_manifest(s, pid)
    for aid in (shot_a, shot_b, slot_img, luma_matte, glb_aid, font_aid):
        manifest[aid]["license_status"] = "ALLOWED"
    save_assets_manifest(s, pid, manifest)

    _apply_patch(s, store, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "clip_id": "va", "asset_id": shot_a,
         "at_frame": 0, "duration_frames": shot},
        {"op": "insert_clip", "track_id": "V1", "clip_id": "vb", "asset_id": shot_b,
         "at_frame": shot, "duration_frames": shot},
        {"op": "set_transition", "left_clip_id": "va", "right_clip_id": "vb",
         "effect_id": "transition.crossfade", "duration_frames": overlap},
        {"op": "insert_clip", "track_id": "A1", "asset_id": shot_a, "at_frame": 0, "duration_frames": shot},
        {"op": "insert_clip", "track_id": "A1", "asset_id": shot_b, "at_frame": shot, "duration_frames": shot},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "add_vcm_clip", "clip_id": "tsx_ov", "track_id": "O1", "module_id": tsx_mod_id,
         "module_hash": f"sha256:{built['sha256']}", "entrypoint": "overlay",
         "at_frame": 0, "duration_frames": shot * 2,
         "props": {"badgeText": "W12"}, "bindings": {"thumb": slot_img}},
        {"op": "set_clip_matte", "clip_id": "tsx_ov", "asset_id": luma_matte, "mode": "luma", "feather_px": 2.0},
        *orbit["draft_patch"]["ops"],
        {"op": "add_text", "text": "WAVE12 CAPTION", "start_frame": 0,
         "duration_frames": shot * 2, "style_id": "caption.punchy_vi"},
    ], "e2e-assemble")

    # 1. Export MP4 and verify with ffprobe + frame/audio checks.
    mp4 = _run_export(s, store, pid, strict=True)
    probe = json.loads(_run([
        s.ffprobe_bin, "-v", "error", "-show_format", "-show_streams", "-count_frames",
        "-of", "json", str(mp4),
    ]))
    vstream = next(st for st in probe["streams"] if st["codec_type"] == "video")
    astream = next(st for st in probe["streams"] if st["codec_type"] == "audio")
    assert int(vstream["nb_read_frames"]) == expected_frames
    assert int(astream["channels"]) > 0
    assert abs(float(probe["format"]["duration"]) - (expected_frames / 30.0)) < 0.25

    exported_frames = _decode_video(mp4)
    assert len(exported_frames) == expected_frames
    mid = exported_frames[10]
    # Native caption (bright white pixels where R, G, B > 190) is layered ABOVE the opaque green TSX lowerPlate!
    assert int((mid[70:, :, :].min(axis=2) > 190).sum()) > 20
    # Lower plate on right side (kept by luma matte) shows TSX green, while left side (masked out) does not:
    assert mid[165, 290, 1] > 180 and mid[165, 290, 2] < 40, mid[165, 290]
    assert mid[165, 10, 1] < 80, mid[165, 10]

    # Audio check: both 440Hz (early) and 880Hz (late) present without drop/dup.
    pcm = _run([s.ffmpeg_bin, "-v", "error", "-i", str(mp4), "-vn", "-ac", "1", "-ar", "48000", "-f", "f32le", "-"])
    audio = np.frombuffer(pcm, dtype="<f4")
    seg_a = audio[round(0.10 * 48000) : round(0.20 * 48000)]
    seg_b = audio[round(0.65 * 48000) : round(0.75 * 48000)]
    spec_a = np.abs(np.fft.rfft(seg_a * np.hanning(len(seg_a))))
    spec_b = np.abs(np.fft.rfft(seg_b * np.hanning(len(seg_b))))
    assert spec_a[44] > 25 and spec_b[88] > 25

    # 2. Editable ZIP handoff: CRC integrity, retained TSX source inside .vcm, and asset provenance.
    zip_out = tmp_path / "w12_handoff.zip"
    pkg_report = package_project(s, pid, dest=str(zip_out))
    assert zip_out.is_file()
    with zipfile.ZipFile(zip_out) as zf:
        assert zf.testzip() is None
        names = set(zf.namelist())
        assert "vidcraft-handoff.json" in names
        handoff = json.loads(zf.read("vidcraft-handoff.json"))
        assert handoff["root_project_id"] == pid
        prov = handoff["projects"][pid]["assets"]
        for aid in (shot_a, shot_b, slot_img, luma_matte, glb_aid, font_aid):
            assert aid in prov and prov[aid]["sha256"] == manifest[aid]["sha256"]
        vcm_arc = next(n for n in names if n.endswith(f"{built['sha256']}.vcm"))
        with zf.open(vcm_arc) as vcm_fp:
            with zipfile.ZipFile(vcm_fp) as mod_zip:
                mod_names = set(mod_zip.namelist())
                tsx_entry = next((n for n in mod_names if "scene.tsx" in n), None)
                assert tsx_entry is not None, mod_names
                assert b"lowerPlate" in mod_zip.read(tsx_entry)
                assert "dist/scene.js" in mod_names
                assert pkg_report["package"] == str(zip_out)


def test_rgba_image_overlay_with_matte_and_non_normal_blend_preserve_alpha(tmp_path):
    """RGBA still + track matte multiplies original PNG alpha, and black matte + blend='screen'/'multiply' reveals 0% overlay RGB."""
    s = _settings(tmp_path)
    p = create_project(s, "rgba-blend-matte", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    pid = p.project_id

    bg_vid = _make_solid_video(s, tmp_path / "bg.mp4", "#1e3cd2", duration_sec=8 / 30.0)
    bg_aid = ingest_local(s, pid, bg_vid)["asset_id"]

    # 1. RGBA PNG overlay: top half transparent (alpha=0), bottom half opaque bright green (0, 240, 0, 255).
    rgba_arr = np.zeros((H, W, 4), dtype=np.uint8)
    rgba_arr[H // 2 :, :, :] = (0, 240, 0, 255)
    rgba_png = tmp_path / "rgba_half.png"
    Image.fromarray(rgba_arr, "RGBA").save(rgba_png)
    rgba_aid = ingest_local(s, pid, rgba_png)["asset_id"]

    # Luma matte: left half white (255), right half black (0).
    matte_arr = np.zeros((H, W), dtype=np.uint8)
    matte_arr[:, : W // 2] = 255
    matte_png = tmp_path / "half_matte.png"
    Image.fromarray(matte_arr, "L").save(matte_png)
    matte_aid = ingest_local(s, pid, matte_png)["asset_id"]

    # Solid white & solid yellow overlays + solid black matte for blend="screen"/"multiply" checks (0% leak).
    white_png = tmp_path / "white.png"
    Image.new("RGB", (W, H), (255, 255, 255)).save(white_png)
    white_aid = ingest_local(s, pid, white_png)["asset_id"]

    yellow_png = tmp_path / "yellow.png"
    Image.new("RGB", (W, H), (255, 255, 0)).save(yellow_png)
    yellow_aid = ingest_local(s, pid, yellow_png)["asset_id"]

    black_png = tmp_path / "black_matte.png"
    Image.new("L", (W, H), 0).save(black_png)
    black_aid = ingest_local(s, pid, black_png)["asset_id"]

    store = TrustStore(tmp_path / "trust.json")
    _apply_patch(s, store, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": bg_aid, "at_frame": 0, "duration_frames": 8},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "insert_clip", "track_id": "O1", "clip_id": "rgba_ov", "asset_id": rgba_aid,
         "at_frame": 0, "duration_frames": 8},
        {"op": "set_transform", "clip_id": "rgba_ov", "transform": {"x": 0, "y": 0, "scale": W / 480.0}},
        {"op": "set_clip_matte", "clip_id": "rgba_ov", "asset_id": matte_aid, "mode": "luma"},
        {"op": "add_track", "track_id": "O2", "type": "overlay"},
        {"op": "insert_clip", "track_id": "O2", "clip_id": "screen_black", "asset_id": white_aid,
         "at_frame": 0, "duration_frames": 8},
        {"op": "set_transform", "clip_id": "screen_black",
         "transform": {"x": 0, "y": 0, "scale": W / 480.0, "blend": "screen"}},
        {"op": "set_clip_matte", "clip_id": "screen_black", "asset_id": black_aid, "mode": "luma"},
        {"op": "add_track", "track_id": "O3", "type": "overlay"},
        {"op": "insert_clip", "track_id": "O3", "clip_id": "mult_black", "asset_id": yellow_aid,
         "at_frame": 0, "duration_frames": 8},
        {"op": "set_transform", "clip_id": "mult_black",
         "transform": {"x": 0, "y": 0, "scale": W / 480.0, "blend": "multiply"}},
        {"op": "set_clip_matte", "clip_id": "mult_black", "asset_id": black_aid, "mode": "luma"},
    ], "rgba-blend")

    out_mp4 = _run_export(s, store, pid)
    frames = _decode_video(out_mp4)
    f = frames[3]
    # Top-left (y=30, x=60): matte is white, BUT original RGBA PNG alpha=0 -> must keep blue background!
    assert f[30, 60, 0] > 170 and f[30, 60, 1] < 90 and f[30, 60, 2] < 60, f[30, 60]
    # Bottom-left (y=140, x=60): PNG alpha=255 AND matte=white -> green overlay!
    assert f[140, 60, 1] > 190 and f[140, 60, 2] < 50, f[140, 60]
    # Bottom-right (y=140, x=260): PNG alpha=255 BUT matte=black -> blue background (and black-matted screen white leaks 0%)!
    assert f[140, 260, 0] > 170 and f[140, 260, 1] < 90 and f[140, 260, 2] < 60, f[140, 260]


def test_qa_blocks_matte_src_in_past_eof_and_local_vcm_missing_bindings(tmp_path):
    """QA blocks video matte src_in >= available frames and real .vcm on disk missing required bindings."""
    s = _settings(tmp_path)
    p = create_project(s, "qa-matte-vcm-checks", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    pid = p.project_id

    bg_vid = _make_solid_video(s, tmp_path / "bg.mp4", "#1428c8", duration_sec=10 / 30.0)
    matte_vid = _make_solid_video(s, tmp_path / "matte10.mp4", "white", duration_sec=10 / 30.0)
    bg_aid = ingest_local(s, pid, bg_vid)["asset_id"]
    matte_aid = ingest_local(s, pid, matte_vid)["asset_id"]

    # Build a real .vcm package requiring a video_slot under .vidcraft/modules, placed with bindings={}.
    mod_src = tmp_path / "slot_req_mod"
    mod_src.mkdir()
    (mod_src / "manifest.json").write_text(json.dumps({
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": "org.vidcraft.tests.req_slot",
        "version": "1.0.0",
        "runtime": {"type": "browser-html", "entry": "index.html",
                    "seek_api": "window.VidCraft.seek", "deterministic": True, "offline": True},
        "canvas": {"width": W, "height": H, "fps": {"num": 30, "den": 1},
                   "duration_frames": 10, "alpha_mode": "straight", "background": "transparent"},
        "media_bindings": [{"name": "hero", "type": "video_slot", "required": True}],
        "entrypoints": [{
            "id": "overlay", "role": "overlay", "entry": "index.html",
            "input_ports": [],
            "output_ports": [{"name": "rgba", "type": "video_frame"}],
        }],
        "license": "Apache-2.0",
    }), encoding="utf-8")
    (mod_src / "index.html").write_text(
        "<script>window.VidCraft={seek:()=>{}};</script>", encoding="utf-8",
    )
    mod_dir = s.project_dir(pid) / ".vidcraft" / "modules"
    mod_dir.mkdir(parents=True, exist_ok=True)
    vcm_path = mod_dir / "org.vidcraft.tests.req_slot.vcm"
    build_package(mod_src, vcm_path)
    pkg_meta = inspect_package(vcm_path)
    store = TrustStore(tmp_path / "trust.json")
    store.approve(pkg_meta["sha256"], level="local", package_id="org.vidcraft.tests.req_slot")

    proj = load_project(s, pid)
    proj.tracks = [
        Track(id="V1", type="video", clips=[
            Clip(id="c_bg", asset_id=bg_aid, track_id="V1", start_frame=0, duration_frames=10),
        ]),
        Track(id="O1", type="overlay", clips=[
            Clip(
                id="c_ov",
                asset_id=bg_aid,
                track_id="O1",
                start_frame=0,
                duration_frames=5,
                matte=MatteRef(asset_id=matte_aid, mode="luma", src_in=15, feather_px=0.0),
            ),
            Clip(
                id="c_vcm",
                asset_id="",
                track_id="O1",
                start_frame=0,
                duration_frames=5,
                vcm=VcmRef(
                    module_id="org.vidcraft.tests.req_slot",
                    module_hash=pkg_meta["sha256"],
                    entrypoint="overlay",
                    bindings={},
                ),
            ),
        ]),
    ]
    manifest = get_assets_manifest(s, pid)
    assets_map = {aid: str(s.project_dir(pid) / "source" / aid) for aid in (bg_aid, matte_aid)}
    report = QA.preflight(proj, assets_map, manifest, trust_store=store, settings=s)
    blocks_joined = "\n".join(report["blocks"])
    assert "SOURCE_HANDLE_SHORT" in blocks_joined, report["blocks"]
    assert "MISSING_BINDING" in blocks_joined, report["blocks"]

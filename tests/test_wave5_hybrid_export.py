"""W5-03: hybrid VCM overlay export through the real v1 production path.

Full production path, never a standalone muxer:

* real MP4 footage fixture (``ffmpeg`` lavfi ``testsrc2``, pinned binary via
  ``Settings().ffmpeg_bin``) + a lavfi sine audio track,
* a locally built + trusted ``.vcm`` overlay package (same
  build/package/trust APIs the preview tests use),
* timeline ops only (``insert_clip``, ``add_vcm_clip``, ``set_vcm_props``,
  ``set_layout`` PiP, a normal ``transition.crossfade`` between the two
  footage clips),
* ``qa.preflight`` -> ``prepare_codevideo_project`` ->
  ``ffmpeg_backend.render_project`` (the same functions
  ``render_export_impl`` runs via ``queue_render``).

Verifies: a decodable MP4 of the right duration / exact frame count /
canvas, an audio stream with an audible bed, overlay pixels at the PiP site
driven by the merged props, and clean alpha elsewhere (no black box, no
halo).  The VCM overlay covers authored frames 0..60; a footage overlay at
60..120 is covered by ``test_video_overlay_starting_past_zero_animates``
(the v1 secondary-clock offset, ``ffmpeg_backend``).  What the path cannot
do is asserted as an honest block elsewhere: ``transition``-role
entrypoints are ``UNSUPPORTED`` at prepare time, and effects/speed on VCM
clips stay ``UNSUPPORTED`` at preflight.  The end-to-end and block tests
need managed Chromium (VCM prepare path); the offset regression test needs
only ``ffmpeg`` and runs on every CI host.
"""
from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

from vidcraft.app.assets import asset_paths, get_assets_manifest, ingest_local
from vidcraft.app.projects import create_project
from vidcraft.codevideo.package import build_package, inspect_package
from vidcraft.codevideo.runtime import probe_render
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import Project
from vidcraft.media import audio_dsp as _dsp
from vidcraft.mcp.contracts import PatchIn, PreviewIn
from vidcraft.mcp.tools import preview as preview_tool
from vidcraft.mcp.tools import render as render_tool
from vidcraft.mcp.tools import timeline as timeline_tool
from vidcraft.render import codevideo_render, ffmpeg_backend
from vidcraft.render import frames as _frames
from vidcraft.render import qa as QA
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision
from vidcraft.timeline.transaction import apply_ops

needs_browser = pytest.mark.skipif(
    not probe_render()["configured"],
    reason="Playwright's managed Chromium is not configured",
)

W, H = 640, 360
FPS_NUM, FPS_DEN = 30, 1
A_FRAMES = 240
B_FRAMES = 240
XFADE_FRAMES = 12
# xfade overlaps: the output shrinks by the transition duration.
EXPECTED_FRAMES = A_FRAMES + B_FRAMES - XFADE_FRAMES  # 468
EXPECTED_SEC = EXPECTED_FRAMES / 30  # 15.6
VCM_START = 0
VCM_FRAMES = 60
MODULE_ID = "org.vidcraft.tests.hybrid_export"
ENTRYPOINT = "overlay"
MODULE_DURATION = 480

HTML = """<!doctype html>
<html>
<head>
<meta charset="utf-8">
<style>
  html, body {
    margin: 0;
    padding: 0;
    width: 100%;
    height: 100%;
    background: transparent;
    overflow: hidden;
  }
  #box {
    position: absolute;
    top: 40px;
    left: 40px;
    width: 80px;
    height: 80px;
    /* Deliberately NOT red: the rendered box must be red only because the
       merged box_color prop arrived via window.__VCM_PROPS__ in seek. */
    background: #0000ff;
  }
  #head {
    position: absolute;
    top: 200px;
    left: 40px;
    font: bold 28px sans-serif;
    color: #00ff00;
  }
</style>
</head>
<body>
<div id="box"></div>
<div id="head"></div>
<script>
  window.VidCraft = {
    seek: async (frame) => {
      const props = window.__VCM_PROPS__ || {};
      const box = document.getElementById("box");
      box.style.background = props.box_color || "#ff0000";
      const tick = Math.round(window.__VCM_CONTEXT__.timeSeconds * 30);
      box.style.left = (tick % 2 === 0 ? 420 : 40) + "px";
      document.getElementById("head").textContent = props.headline || "";
    }
  };
</script>
</body>
</html>
"""


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws",
                    allowed_roots=(tmp_path.resolve(),))


def _manifest(module_id: str = MODULE_ID, role: str = "overlay",
              entrypoint: str = ENTRYPOINT) -> dict:
    return {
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
            "fps": {"num": FPS_NUM, "den": FPS_DEN},
            "duration_frames": MODULE_DURATION,
            "alpha_mode": "straight",
            "background": "transparent",
        },
        "entrypoints": [{
            "id": entrypoint,
            "role": role,
            "entry": "index.html",
            "input_ports": [
                {"name": "headline", "type": "text", "required": True},
                {"name": "box_color", "type": "color", "required": True},
            ],
            "output_ports": [{"name": "rgba", "type": "video_frame"}],
        }],
        "media_bindings": [],
        "dependencies": [],
        "assets": [],
        "capabilities": ["rgba-output", "deterministic-seek"],
        "license": "Apache-2.0",
    }


def _install_module(s: Settings, project_id: str, tmp_path: Path,
                    name: str = "overlay_mod",
                    manifest: dict | None = None) -> tuple[str, TrustStore]:
    src = tmp_path / name
    src.mkdir(parents=True, exist_ok=True)
    (src / "manifest.json").write_text(
        json.dumps(manifest or _manifest(), ensure_ascii=False),
        encoding="utf-8")
    (src / "index.html").write_text(HTML, encoding="utf-8")
    modules = s.project_dir(project_id) / ".vidcraft" / "modules"
    modules.mkdir(parents=True, exist_ok=True)
    package = modules / f"{name}.vcm"
    build_package(src, package)
    sha = inspect_package(package)["sha256"]
    store = TrustStore(tmp_path / f"codevideo_trust_{name}.json")
    mid = (manifest or {}).get("id") or MODULE_ID
    store.approve(sha, level="local", package_id=mid)
    return f"sha256:{sha}", store


def _lavfi(s: Settings, dest: Path, inputs: list[str], extra: list[str]) -> Path:
    cmd = [s.ffmpeg_bin, "-y", "-v", "error"]
    for lavfi_input in inputs:
        cmd += ["-f", "lavfi", "-i", lavfi_input]
    cmd += extra + [str(dest)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                          shell=False)
    assert proc.returncode == 0, proc.stderr[-500:]
    return dest


def _ffprobe_streams(s: Settings, path: Path) -> list[dict]:
    proc = subprocess.run(
        [s.ffprobe_bin, "-v", "error", "-show_entries",
         "stream=codec_type,codec_name,width,height,pix_fmt",
         "-of", "json", str(path)],
        capture_output=True, text=True, timeout=60, shell=False)
    assert proc.returncode == 0, proc.stderr[-500:]
    return json.loads(proc.stdout).get("streams", [])


def _decoded_frame_count(path: Path) -> int:
    cap = cv2.VideoCapture(str(path))
    count = 0
    try:
        while True:
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            count += 1
    finally:
        cap.release()
    return count


def _frame_at_index(path: Path, index: int) -> np.ndarray:
    """Decode sequentially to an exact 0-based frame index.

    Timestamp seeks land on keyframes (x264 keyint), which is the wrong
    frame for parity assertions; 77 sequential 640x360 reads are cheap and
    exact.
    """
    cap = cv2.VideoCapture(str(path))
    try:
        frame = None
        for _ in range(index + 1):
            ok, frame = cap.read()
            assert ok and frame is not None, f"stream ended before {index}"
        assert frame is not None
        return frame
    finally:
        cap.release()


def _red_dominant(bgr: np.ndarray) -> np.ndarray:
    blue, green, red = (bgr[:, :, i].astype(np.int16) for i in range(3))
    return (red > 140) & ((red - blue) > 50) & ((red - green) > 50)


def _green_dominant(bgr: np.ndarray) -> np.ndarray:
    blue, green, red = (bgr[:, :, i].astype(np.int16) for i in range(3))
    return (green > 140) & ((green - red) > 50) & ((green - blue) > 50)


@needs_browser
def test_vcm_preview_tracks_edit_and_matches_delivery(tmp_path, record_property):
    s = _settings(tmp_path)
    p = create_project(s, "live_vcm", "youtube_landscape")
    photo = tmp_path / "backdrop.png"
    Image.new("RGB", (W, H), "#18233c").save(photo)
    aid = ingest_local(s, p.project_id, photo)["asset_id"]
    module_hash, store = _install_module(s, p.project_id, tmp_path)

    def patch(revision, ops, request_id):
        request = PatchIn(project_id=p.project_id, base_revision=revision, ops=ops,
                          request_id=request_id, dry_run=True)
        dry = timeline_tool.timeline_patch_impl(s, store, request)
        assert dry["ok"], dry
        result = timeline_tool.timeline_patch_impl(
            s, store, request.model_copy(update={"dry_run": False}))
        assert result["ok"], result
        return result["revision"]

    before = patch(p.revision, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": aid,
         "at_frame": 0, "duration_frames": 12},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "add_vcm_clip", "track_id": "O1", "module_id": MODULE_ID,
         "module_hash": module_hash, "entrypoint": ENTRYPOINT,
         "at_frame": 0, "duration_frames": 6,
         "props": {"headline": "", "box_color": "#00ff00"}},
        {"op": "add_vcm_clip", "track_id": "O1", "module_id": MODULE_ID,
         "module_hash": module_hash, "entrypoint": ENTRYPOINT,
         "at_frame": 8, "duration_frames": 3,
         "props": {"headline": "", "box_color": "#0000ff"}},
    ], "mount-vcm")
    request = PreviewIn(project_id=p.project_id, revision=before, frame=3,
                        quality="full", inline=False)
    settings_delivery = {"resolution": f"{W}x{H}", "preset": "veryfast"}

    def frame(req, sample):
        started = time.perf_counter()
        result = preview_tool.preview_impl(s, store, req)
        record_property(f"preview_{sample}_ms", round(1000 * (time.perf_counter() - started), 2))
        assert result["ok"], result
        info = result["data"]
        assert info["revision"] == req.revision and not info["stale"]
        assert info["render_backend"] == "v2-vcm-overlay"
        return info, cv2.imread(info["path"])

    def export_frame():
        result = render_tool.render_export_impl(
            s, store, p.project_id, strict=True, **settings_delivery)
        assert result["ok"], result
        data = result["data"]
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            job = timeline_tool.job_get_impl(s, p.project_id, data["job_id"])["data"]["job"]
            if job["status"] == "completed":
                return _frame_at_index(Path(job["artifacts"]["export"]), request.frame)
            assert job["status"] in {"queued", "running"}, job
            time.sleep(data["poll_interval_ms"] / 1000)
        pytest.fail("VCM export did not finish")

    old_info, old_frame = frame(request, "cold_before")
    assert not old_info["cache_hit"]
    old_delivery = export_frame()

    clip = load_project(s, p.project_id).track("O1").clips[0]
    after = patch(before, [{"op": "set_vcm_props", "clip_id": clip.id,
                            "props": {"box_color": "#ff0000"}}], "update-vcm")
    stale = preview_tool.preview_impl(s, store, request)
    assert not stale["ok"] and stale["error"]["code"] == "CONFLICT"
    updated = request.model_copy(update={"revision": after})
    new_info, new_frame = frame(updated, "cold_after")
    assert not new_info["cache_hit"] and new_info["cache_key"] != old_info["cache_key"]
    assert frame(updated, "warm_after")[0]["cache_hit"]
    new_delivery = export_frame()

    for image, delivery, dominant in (
        (old_frame, old_delivery, _green_dominant),
        (new_frame, new_delivery, _red_dominant),
    ):
        # Preview uses the native 1920x1080 raster, delivery is 640x360.
        scaled = cv2.resize(image, (W, H), interpolation=cv2.INTER_AREA)
        region = np.s_[17:36, 17:36]  # CSS box at 40..120 on the native canvas.
        assert dominant(scaled[region]).mean() > 0.9
        assert dominant(delivery[region]).mean() > 0.9
        difference = np.abs(scaled.astype(np.int16) - delivery.astype(np.int16))
        assert difference.mean() < 12


@needs_browser
def test_two_vcm_layers_match_delivery_in_track_order(tmp_path, record_property):
    s = _settings(tmp_path)
    project = create_project(s, "layered", "youtube_landscape")
    project.canvas.width, project.canvas.height = W, H
    save_revision(s, project)
    footage = _lavfi(s, tmp_path / "footage.mp4", [f"color=0x18233c:s={W}x{H}:r=30:d=1"],
                     ["-c:v", "libx264", "-pix_fmt", "yuv420p"])
    aid = ingest_local(s, project.project_id, footage)["asset_id"]
    manifest = _manifest()
    manifest["canvas"]["fps"] = {"num": 60, "den": 1}
    module_hash, store = _install_module(s, project.project_id, tmp_path, manifest=manifest)

    def patch(revision, ops, request_id):
        request = PatchIn(project_id=project.project_id, base_revision=revision, ops=ops,
                          request_id=request_id, dry_run=True)
        dry = timeline_tool.timeline_patch_impl(s, store, request)
        assert dry["ok"], dry
        result = timeline_tool.timeline_patch_impl(
            s, store, request.model_copy(update={"dry_run": False}))
        assert result["ok"], result
        return result["revision"]

    revision = patch(project.revision, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": aid,
         "at_frame": 0, "duration_frames": 12},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "add_track", "track_id": "O2", "type": "overlay"},
        {"op": "add_vcm_clip", "track_id": "O1", "module_id": MODULE_ID,
         "module_hash": module_hash, "entrypoint": ENTRYPOINT,
         "at_frame": 0, "duration_frames": 10,
         "props": {"headline": "", "box_color": "#00ff00"}},
        {"op": "add_vcm_clip", "track_id": "O2", "module_id": MODULE_ID,
         "module_hash": module_hash, "entrypoint": ENTRYPOINT,
         "at_frame": 2, "duration_frames": 4,
         "props": {"headline": "", "box_color": "#ff000080"}},
    ], "mount-layers")

    def preview(fr, rev=revision):
        result = preview_tool.preview_impl(s, store, PreviewIn(
            project_id=project.project_id, revision=rev, frame=fr,
            quality="full", inline=False, allow_v1_fallback=False))
        assert result["ok"], result
        info = result["data"]
        assert info["render_backend"] == "v2-vcm-overlay"
        temperature = "warm" if info["cache_hit"] else "cold"
        record_property(f"preview_f{fr}_r{rev}_{temperature}_ms", info["render_ms"])
        return info, cv2.imread(info["path"])

    export = render_tool.render_export_impl(
        s, store, project.project_id, strict=True, resolution=f"{W}x{H}", preset="veryfast")
    assert export["ok"], export
    deadline = time.monotonic() + 90
    while True:
        job = timeline_tool.job_get_impl(
            s, project.project_id, export["data"]["job_id"])["data"]["job"]
        if job["status"] == "completed":
            video = Path(job["artifacts"]["export"])
            break
        assert job["status"] in {"queued", "running"}, job
        assert time.monotonic() < deadline, job
        time.sleep(export["data"]["poll_interval_ms"] / 1000)
    assert _decoded_frame_count(video) == 12

    # Inspect both box sites at layer boundaries and an interior frame.
    # The tolerance accommodates the RGB to YUV420p delivery conversion.
    for fr in (1, 2, 5, 6):
        info, image = preview(fr)
        assert not info["cache_hit"]
        delivery = _frame_at_index(video, fr)
        for x in (65, 445):
            active = x == (65 if fr % 2 else 445)
            expected = (0, 127, 128) if active and 2 <= fr < 6 else (
                (0, 255, 0) if active else (60, 35, 24))
            for actual in (image, delivery):
                sample = actual[65:95, x:x + 30].mean(axis=(0, 1))
                assert np.allclose(sample, expected, atol=18), (fr, x, sample, expected)

    unaffected, _ = preview(1)
    before, _ = preview(5)
    assert unaffected["cache_hit"] and before["cache_hit"]
    upper = load_project(s, project.project_id).track("O2").clips[0]
    updated = patch(revision, [{"op": "set_vcm_props", "clip_id": upper.id,
                                "props": {"box_color": "#0000ff80"}}], "edit-top-layer")
    unaffected_after, _ = preview(1, updated)
    changed, edited = preview(5, updated)
    assert unaffected_after["cache_hit"] and unaffected_after["cache_key"] == unaffected["cache_key"]
    assert not changed["cache_hit"] and changed["cache_key"] != before["cache_key"]
    assert np.allclose(edited[65:95, 65:95].mean(axis=(0, 1)), (128, 127, 0), atol=3)


def _build_timeline(s: Settings, project_id: str, footage_id: str,
                    audio_id: str, module_hash: str) -> Project:
    p = load_project(s, project_id)
    ops = [
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "insert_clip", "track_id": "V1", "asset_id": footage_id,
         "at_frame": 0, "duration_frames": A_FRAMES, "src_in": 0},
        {"op": "insert_clip", "track_id": "V1", "asset_id": footage_id,
         "at_frame": A_FRAMES, "duration_frames": B_FRAMES,
         "src_in": A_FRAMES},
        {"op": "insert_clip", "track_id": "A1", "asset_id": audio_id,
         "at_frame": 0, "duration_frames": A_FRAMES + B_FRAMES, "src_in": 0},
        {"op": "add_vcm_clip", "track_id": "O1", "module_id": MODULE_ID,
         "module_hash": module_hash, "entrypoint": ENTRYPOINT,
         "at_frame": VCM_START, "duration_frames": VCM_FRAMES,
         "props": {"headline": "HYBRID DRAFT", "box_color": "#00ff00"}},
    ]
    nxt, _ = apply_ops(p, ops)
    v1 = nxt.track("V1").clips
    vcm_id = nxt.track("O1").clips[-1].id
    tail = [
        {"op": "set_transition", "left_clip_id": v1[0].id,
         "right_clip_id": v1[1].id, "effect_id": "transition.crossfade",
         "duration_frames": XFADE_FRAMES},
        {"op": "set_vcm_props", "clip_id": vcm_id,
         "props": {"headline": "HYBRID EXPORT", "box_color": "#FF0000"}},
        {"op": "set_layout", "clip_id": vcm_id, "preset": "pip_bottom_right"},
    ]
    nxt, _ = apply_ops(nxt, tail)
    return nxt


@needs_browser
def test_hybrid_overlay_export_end_to_end(tmp_path):
    s = _settings(tmp_path)
    p = create_project(s, "hybrid_export", "square_social")
    # Small canvas keeps the browser + ultrafast encode fast; the timeline
    # stays exact rational frames throughout.
    p.canvas.width = W
    p.canvas.height = H
    save_revision(s, p)

    footage = _lavfi(s, tmp_path / "footage_src.mp4",
                     [f"testsrc2=size={W}x{H}:rate=30:duration=16"],
                     ["-pix_fmt", "yuv420p", "-c:v", "libx264",
                      "-preset", "ultrafast"])
    sine = _lavfi(s, tmp_path / "bed_src.wav",
                  ["sine=frequency=440:duration=16"],
                  ["-ar", "48000", "-ac", "1"])
    footage_id = ingest_local(s, p.project_id, footage)["asset_id"]
    audio_id = ingest_local(s, p.project_id, sine)["asset_id"]
    module_hash, store = _install_module(s, p.project_id, tmp_path)

    nxt = _build_timeline(s, p.project_id, footage_id, audio_id, module_hash)

    vcm_clip = nxt.track("O1").clips[-1]
    assert vcm_clip.vcm is not None
    assert vcm_clip.vcm.props == {"headline": "HYBRID EXPORT",
                                  "box_color": "#FF0000"}
    # pip_bottom_right on a 640x360 canvas resolves to full-canvas pixels.
    assert vcm_clip.transform == {"scale": 1.0, "x": W - 520, "y": H - 310}

    nxt.revision = p.revision + 1
    save_revision(s, nxt)
    timeline = load_project(s, p.project_id)
    assets = asset_paths(s, p.project_id)
    meta = get_assets_manifest(s, p.project_id)

    pre = QA.preflight(timeline, {k: str(v) for k, v in assets.items()},
                       meta, s, trust_store=store)
    assert pre["ok"], pre["blocks"]
    assert any("TRANSITION_XFADE" in w for w in pre["warns"])
    assert not [w for w in pre["warns"] if "AS_CUT" in w]

    prepared, prep_assets, prep_meta, report = \
        codevideo_render.prepare_codevideo_project(
            s, timeline, assets, meta, trust_store=store)
    assert report["rendered"] == 1
    assert report["cached"] == 0
    assert report["frames"] == VCM_FRAMES
    assert len(report["assets"]) == 1
    overlay_clip = prepared.track("O1").clips[-1]
    assert overlay_clip.vcm is None
    assert overlay_clip.asset_id.startswith("vcm_")
    overlay = Path(prep_assets[overlay_clip.asset_id])
    assert overlay.is_file() and overlay.suffix == ".mov"
    overlay_streams = _ffprobe_streams(s, overlay)
    assert overlay_streams[0]["codec_name"] == "qtrle"
    assert overlay_streams[0]["pix_fmt"] == "argb"

    out = s.project_dir(p.project_id) / "renders" / "hybrid_export.mp4"
    rendered = ffmpeg_backend.render_project(
        s, prepared, prep_assets, out, crf=30, preset="ultrafast",
        asset_meta=prep_meta)
    assert rendered.is_file() and rendered.stat().st_size > 0

    streams = _ffprobe_streams(s, rendered)
    kinds = [entry.get("codec_type") for entry in streams]
    assert "video" in kinds
    assert "audio" in kinds
    video = next(entry for entry in streams
                 if entry.get("codec_type") == "video")
    assert (video.get("width"), video.get("height")) == (W, H)

    duration = _frames.duration_sec(rendered)
    assert abs(duration - EXPECTED_SEC) < 0.5, duration
    assert _decoded_frame_count(rendered) == EXPECTED_FRAMES

    data, _sr = _dsp.decode_mono(s, rendered)
    assert len(data) > 0
    rms = float(np.sqrt(np.mean(data.astype(np.float64) ** 2)))
    assert rms > 0.05, rms

    # Same timeline without the overlay: identical clock (the fold sits at
    # frame 240, after the overlay window), so same-timestamp frames isolate
    # exactly what the alpha movie added.
    no_overlay, _ = apply_ops(timeline, [{"op": "remove_clip",
                                          "clip_id": vcm_clip.id}])
    base_prepared, base_assets, base_meta, _ = \
        codevideo_render.prepare_codevideo_project(
            s, no_overlay, assets, meta, trust_store=store)
    baseline = s.project_dir(p.project_id) / "renders" / "hybrid_baseline.mp4"
    ffmpeg_backend.render_project(s, base_prepared, base_assets, baseline,
                                  crf=30, preset="ultrafast",
                                  asset_meta=base_meta)

    # NOTE (fixed 2026-12-03, architect-verified): the v1 compositor used to
    # feed overlay inputs with native 0-based timestamps while
    # ``enable=between(t,start,end)`` once sat at the authored start, so overlays
    # starting after 0 froze on the input's last frame (framesync
    # EOF-repeat). ``ffmpeg_backend`` now offsets the secondary clock
    # (``setpts=PTS+start/TB``); the assertions below cover the 0..60
    # window and ``test_video_overlay_starting_past_zero_animates`` covers
    # a start-60 window as the regression proof.
    # Output frames 14/15 sit inside the overlay window (0..60) and before
    # the xfade fold at 240, so output index == authored == local frame.
    # Local 15 is odd: box at module x=40, shifted +120/+50 by the PiP
    # layout -> screen rect x 160..240, y 90..170. Local 14 is even:
    # module x=420 -> screen x 540..620.
    odd_frame, even_frame = 15, 14
    (active,) = (_frame_at_index(rendered, odd_frame),)
    (plain,) = (_frame_at_index(baseline, odd_frame),)
    (active_even,) = (_frame_at_index(rendered, even_frame),)
    (plain_even,) = (_frame_at_index(baseline, even_frame),)
    odd_box = (slice(90, 170), slice(160, 240))
    even_box = (slice(90, 170), slice(540, 620))
    red_active = int(_red_dominant(active[odd_box]).sum())
    red_plain = int(_red_dominant(plain[odd_box]).sum())
    assert red_active - red_plain >= 2000, (red_active, red_plain)
    # Seek parity moves the box: on the even frame it sits in even_box and
    # has left odd_box (CSS fallback position is the odd one, so this also
    # proves seek ran rather than the static fallback showing through).
    red_even_active = int(_red_dominant(active_even[even_box]).sum())
    red_even_plain = int(_red_dominant(plain_even[even_box]).sum())
    assert red_even_active - red_even_plain >= 2000, (
        red_even_active, red_even_plain)
    red_odd_on_even = int(_red_dominant(active_even[odd_box]).sum())
    red_odd_on_even_plain = int(_red_dominant(plain_even[odd_box]).sum())
    assert red_odd_on_even - red_odd_on_even_plain < 500, (
        red_odd_on_even, red_odd_on_even_plain)
    # Far outside the overlay footprint (x < 120) the alpha must be clean:
    # identical footage, no black box, no halo.
    corner = (slice(264, 360), slice(0, 96))
    corner_diff = float(np.mean(np.abs(active[corner].astype(np.int16)
                                        - plain[corner].astype(np.int16))))
    assert corner_diff < 8.0, corner_diff
    # The merged headline prop reaches the page as green text: module
    # (40, 200) shifted +120/+50 by the PiP layout -> output x 160.., y 250...
    band = (slice(245, 295), slice(150, 550))
    green_active = int(_green_dominant(active[band]).sum())
    green_plain = int(_green_dominant(plain[band]).sum())
    assert green_active - green_plain >= 60, (green_active, green_plain)


@needs_browser
def test_transition_role_entrypoint_is_unsupported(tmp_path):
    """A ``transition``-role entrypoint has no frame-input backend (P2 UC7):
    prepare must refuse it as UNSUPPORTED, never render it wrong."""
    s = _settings(tmp_path)
    p = create_project(s, "hybrid_block_tx", "square_social")
    manifest = _manifest(module_id="org.vidcraft.tests.blocked_tx",
                         role="transition", entrypoint="wipe")
    module_hash, store = _install_module(s, p.project_id, tmp_path,
                                         name="tx_mod", manifest=manifest)
    timeline, _ = apply_ops(load_project(s, p.project_id), [
        {"op": "add_vcm_clip", "track_id": "V1",
         "module_id": "org.vidcraft.tests.blocked_tx",
         "module_hash": module_hash, "entrypoint": "wipe",
         "duration_frames": 30,
         "props": {"headline": "x", "box_color": "#FF0000"}},
    ])
    with pytest.raises(DomainError) as caught:
        codevideo_render.prepare_codevideo_project(
            s, timeline, {}, {}, trust_store=store)
    payload = caught.value.payload
    assert payload["code"] == "UNSUPPORTED"
    assert "transition" in payload["message"]
    assert "frame" in payload["message"]


@needs_browser
def test_vcm_clip_effect_and_speed_stay_blocked(tmp_path):
    """Effects / speed have no safe alpha-overlay implementation: preflight
    blocks them on VCM clips instead of silently dropping them."""
    s = _settings(tmp_path)
    p = create_project(s, "hybrid_block_fx", "square_social")
    module_hash, store = _install_module(s, p.project_id, tmp_path,
                                         name="fx_mod")
    timeline, _ = apply_ops(load_project(s, p.project_id), [
        {"op": "add_vcm_clip", "track_id": "V1", "module_id": MODULE_ID,
         "module_hash": module_hash, "entrypoint": ENTRYPOINT,
         "duration_frames": 30,
         "props": {"headline": "x", "box_color": "#FF0000"}},
    ])
    vcm_id = timeline.track("V1").clips[0].id
    timeline, _ = apply_ops(timeline, [
        {"op": "set_speed", "clip_id": vcm_id, "rate": 2.0},
        {"op": "set_effect", "clip_id": vcm_id, "effect_id": "look.saturation",
         "params": {"saturation": 1.2}},
    ])
    rep = QA.preflight(timeline, {}, {}, s, trust_store=store)
    assert rep["ok"] is False
    block = next(b for b in rep["blocks"] if b.startswith("UNSUPPORTED"))
    assert "speed 2" in block
    assert "look.saturation" in block


@pytest.mark.parametrize("fps_den", [1000, 1001])
def test_prepared_vcm_delivery_uses_half_open_overlay_window(tmp_path, fps_den):
    s = _settings(tmp_path)
    project = create_project(s, "vcm_clock", "youtube_landscape")
    project.canvas.width, project.canvas.height = W, H
    project.timebase.fps_num, project.timebase.fps_den = 30000, fps_den
    base = tmp_path / "base.png"
    Image.new("RGB", (W, H), "#18233c").save(base)
    fps = f"30000/{fps_den}"
    overlay = _lavfi(s, tmp_path / "prepared.mov",
                     [f"color=red:s={W}x{H}:r={fps},format=argb"],
                     ["-frames:v", "4", "-c:v", "qtrle"])
    base_id = ingest_local(s, project.project_id, base)["asset_id"]
    overlay_id = ingest_local(s, project.project_id, overlay)["asset_id"]
    timeline, _ = apply_ops(project, [
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "insert_clip", "track_id": "V1", "asset_id": base_id,
         "at_frame": 0, "duration_frames": 34},
        {"op": "insert_clip", "track_id": "O1", "asset_id": overlay_id,
         "at_frame": 26, "duration_frames": 4},
    ])
    meta = get_assets_manifest(s, project.project_id)
    # The generated QTRLE and metadata match the VCM preparation boundary.
    meta[overlay_id] = {"kind": "video", "alpha": True, "vcm": True}
    video = ffmpeg_backend.render_project(
        s, timeline, asset_paths(s, project.project_id), tmp_path / "out.mp4",
        crf=18, preset="ultrafast", asset_meta=meta)
    assert _decoded_frame_count(video) == 34
    for frame in (25, 26, 29, 30):
        image = _frame_at_index(video, frame)
        expected = (0, 0, 255) if 26 <= frame < 30 else (60, 35, 24)
        assert np.allclose(image[50:80, 50:80].mean(axis=(0, 1)), expected, atol=12), frame


def test_video_overlay_starting_past_zero_animates(tmp_path):
    """Regression: a video overlay with ``at_frame`` > 0 must play from its
    head, not freeze (secondary-clock alignment via ``setpts=PTS+start/TB``
    in ``ffmpeg_backend``).

    Static red base isolates overlay motion: any frame-to-frame change
    inside the 60..120 window is the overlay animating.
    """
    from PIL import Image

    s = _settings(tmp_path)
    p = create_project(s, "overlay_offset", "square_social")
    p.canvas.width = W
    p.canvas.height = H
    save_revision(s, p)

    base_png = tmp_path / "base.png"
    Image.new("RGB", (W, H), (120, 20, 20)).save(base_png)
    motion = _lavfi(s, tmp_path / "motion_src.mp4",
                    ["testsrc=size=320x180:rate=30:duration=5"],
                    ["-pix_fmt", "yuv420p", "-c:v", "libx264",
                     "-preset", "ultrafast"])
    base_id = ingest_local(s, p.project_id, base_png)["asset_id"]
    motion_id = ingest_local(s, p.project_id, motion)["asset_id"]

    nxt, _ = apply_ops(load_project(s, p.project_id), [
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "insert_clip", "track_id": "V1", "asset_id": base_id,
         "at_frame": 0, "duration_frames": 150},
        {"op": "insert_clip", "track_id": "O1", "asset_id": motion_id,
         "at_frame": 60, "duration_frames": 60},
    ])
    nxt.revision = p.revision + 1
    save_revision(s, nxt)
    timeline = load_project(s, p.project_id)
    assets = asset_paths(s, p.project_id)
    meta = get_assets_manifest(s, p.project_id)

    out = s.project_dir(p.project_id) / "renders" / "overlay_offset.mp4"
    rendered = ffmpeg_backend.render_project(
        s, timeline, assets, out, crf=30, preset="ultrafast",
        asset_meta=meta)
    assert rendered.is_file()
    assert _decoded_frame_count(rendered) == 150

    early = _frame_at_index(rendered, 70)
    late = _frame_at_index(rendered, 85)
    diff = float(np.mean(np.abs(early.astype(np.int16)
                                - late.astype(np.int16))))
    assert diff > 0.5, diff  # overlay animates inside its window
    # Overlay footprint differs from the flat base (visible, not dropped).
    base_color = np.array([20, 20, 120], dtype=np.int16)  # BGR of RGB(120,20,20)
    corner = late[slice(180, 360), slice(320, 640)]
    assert float(np.mean(np.abs(corner.astype(np.int16)
                                - base_color))) > 10.0


def test_image_overlay_starting_past_zero_is_visible(tmp_path):
    """Image overlays share the secondary-clock branch: a still shifted to
    `start` must show through its window (not dropped, not black)."""
    from PIL import Image

    s = _settings(tmp_path)
    p = create_project(s, "overlay_image_offset", "square_social")
    p.canvas.width = W
    p.canvas.height = H
    save_revision(s, p)

    base_png = tmp_path / "base.png"
    Image.new("RGB", (W, H), (120, 20, 20)).save(base_png)
    logo_png = tmp_path / "logo.png"
    Image.new("RGB", (200, 120), (20, 200, 20)).save(logo_png)
    base_id = ingest_local(s, p.project_id, base_png)["asset_id"]
    logo_id = ingest_local(s, p.project_id, logo_png)["asset_id"]

    nxt, _ = apply_ops(load_project(s, p.project_id), [
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "insert_clip", "track_id": "V1", "asset_id": base_id,
         "at_frame": 0, "duration_frames": 90},
        {"op": "insert_clip", "track_id": "O1", "asset_id": logo_id,
         "at_frame": 30, "duration_frames": 60},
    ])
    nxt.revision = p.revision + 1
    save_revision(s, nxt)
    timeline = load_project(s, p.project_id)

    out = s.project_dir(p.project_id) / "renders" / "overlay_img.mp4"
    rendered = ffmpeg_backend.render_project(
        s, timeline, asset_paths(s, p.project_id), out, crf=30,
        preset="ultrafast", asset_meta=get_assets_manifest(s, p.project_id))
    assert rendered.is_file()
    assert _decoded_frame_count(rendered) == 90
    # Inside the window the overlay footprint differs from the flat base;
    # before it (frame 10) the canvas is untouched base red.
    inside = _frame_at_index(rendered, 60)
    outside = _frame_at_index(rendered, 10)
    base_bgr = np.array([20, 20, 120], dtype=np.int16)  # BGR of RGB(120,20,20)
    assert float(np.mean(np.abs(inside.astype(np.int16)
                                - base_bgr))) > 3.0
    assert float(np.mean(np.abs(outside.astype(np.int16)
                                - base_bgr))) < 8.0

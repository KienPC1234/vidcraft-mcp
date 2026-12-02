"""VCM media slots (H2): real footage inside an HTML composition, host-decoded.

Browser runs are skipped when Playwright's managed Chromium is not configured;
the pure binding/digest tests always run.
"""

from __future__ import annotations

import json
import shutil
import subprocess

import cv2
import pytest

from vidcraft.codevideo.package import build_package, inspect_package
from vidcraft.codevideo.runtime import probe_render
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.models import (
    Canvas,
    Clip,
    Project,
    Timebase,
    Track,
    VcmRef,
)
from vidcraft.render import codevideo_render
from vidcraft.settings import Settings

HAS_BROWSER = bool(probe_render().get("configured"))
HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
needs_render = pytest.mark.skipif(
    not (HAS_BROWSER and HAS_FFMPEG),
    reason="needs Playwright Chromium and ffmpeg")

MODULE_ID = "org.example.slot_frame"
ENTRYPOINT = "frame"
CANVAS = (160, 120)
DURATION = 60  # 2s at 30fps: the bound clip is red for 1s, then blue

HTML = """<!doctype html>
<html>
<head>
<meta charset="utf-8">
<style>
  html, body { margin:0; padding:0; width:100%; height:100%;
               background:transparent; overflow:hidden; }
  #slot { position:absolute; left:0; top:0; width:160px; height:120px;
          object-fit:cover; }
</style>
</head>
<body>
<img id="slot" data-vc-slot="video_slot" alt="">
<script>
  window.VidCraft = { seek: async () => {} };
</script>
</body>
</html>
"""


def _manifest(required: bool = True) -> dict:
    return {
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
            "width": CANVAS[0],
            "height": CANVAS[1],
            "fps": {"num": 30, "den": 1},
            "duration_frames": DURATION,
            "alpha_mode": "straight",
            "color_space": "srgb",
        },
        "entrypoints": [{
            "id": ENTRYPOINT,
            "role": "overlay",
            "entry": "index.html",
            "input_ports": [],
            "output_ports": [{"name": "rgba", "type": "video_frame"}],
        }],
        "media_bindings": [{
            "name": "video_slot",
            "type": "video_slot",
            "required": required,
            "source": "project_asset_id",
            "render_mode": "host_composite",
        }],
        "license": "CC0-1.0",
    }


def _install(s: Settings, project_id: str, tmp_path, style: str) -> tuple[str, TrustStore]:
    src = tmp_path / f"mod_{style}"
    src.mkdir(parents=True)
    (src / "manifest.json").write_text(json.dumps(_manifest()), encoding="utf-8")
    (src / "index.html").write_text(HTML, encoding="utf-8")
    modules = s.project_dir(project_id) / ".vidcraft" / "modules"
    modules.mkdir(parents=True, exist_ok=True)
    package = modules / f"{style}.vcm"
    build_package(src, package)
    sha = inspect_package(package)["sha256"]
    store = TrustStore(tmp_path / f"trust_{style}.json")
    store.approve(sha, level="local", package_id=MODULE_ID)
    return sha, store


def _project(sha: str, bindings: dict) -> Project:
    return Project(
        project_id="prj_slots",
        timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=CANVAS[0], height=CANVAS[1]),
        tracks=[Track(id="V2", type="overlay", clips=[
            Clip(id="vcm", asset_id="", track_id="V2", start_frame=0,
                 duration_frames=DURATION, src_in=0, src_out=DURATION,
                 vcm=VcmRef(module_id=MODULE_ID, module_hash=sha,
                            entrypoint=ENTRYPOINT, bindings=bindings)),
        ])],
    )


def _red_then_blue_video(path) -> None:
    subprocess.run([
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", "color=c=red:s=160x120:d=1:r=30",
        "-f", "lavfi", "-i", "color=c=blue:s=160x120:d=1:r=30",
        "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0",
        "-pix_fmt", "yuv420p", str(path),
    ], check=True, timeout=120)


def test_cache_key_includes_bound_media_digest():
    base = dict(module_hash="a" * 64, entry="index.html",
                entrypoint="frame", props={}, frames=[0, 1, 2],
                width=160, height=120, comp_fps=probe_rate(),
                project_fps=probe_rate())
    k_none = codevideo_render._cache_key(media=None, **base)
    k_a = codevideo_render._cache_key(media={"video_slot": "a" * 64}, **base)
    k_b = codevideo_render._cache_key(media={"video_slot": "b" * 64}, **base)
    assert k_none != k_a != k_b
    assert k_a == codevideo_render._cache_key(
        media={"video_slot": "a" * 64}, **base)


def probe_rate():
    from fractions import Fraction

    return Fraction(30, 1)


@needs_render
def test_bound_video_frames_reach_the_page(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    sha, store = _install(s, "prj_slots", tmp_path, "slots")
    video = tmp_path / "red_blue.mp4"
    _red_then_blue_video(video)
    assets = {"vid": video}
    meta = {"vid": {"kind": "video", "fps_num": 30, "fps_den": 1}}
    project = _project(f"sha256:{sha}", {"video_slot": "vid"})

    prepared, out_assets, out_meta, report = \
        codevideo_render.prepare_codevideo_project(
            s, project, assets, meta, trust_store=store)
    assert report["rendered"] == 1
    assert report["frames"] == DURATION
    assert out_meta[report["assets"][0]]["alpha"] is True

    clip = prepared.track("V2").clips[0]
    assert clip.vcm is None and clip.asset_id

    overlay = out_assets[clip.asset_id]
    cap = cv2.VideoCapture(str(overlay))
    assert cap.isOpened(), "overlay must decode"
    first = None
    last = None
    index = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        if index == 1:
            first = frame.copy()
        last = frame
        index += 1
    cap.release()
    assert first is not None and last is not None
    assert index >= DURATION - 1, index

    # Slot pixel at the top-left is red early (0-1s) and blue late (1-2s):
    # the page painted host-decoded footage, not a blank slot.
    b0, g0, r0 = (int(v) for v in first[10, 10][:3])
    b1, g1, r1 = (int(v) for v in last[10, 10][:3])
    assert r0 > 150 and b0 < 100, (r0, g0, b0)
    assert b1 > 150 and r1 < 100, (r1, g1, b1)


@needs_render
def test_slot_honours_clip_src_in_offset(tmp_path):
    """A clip trimmed into the source starts the slot at that moment."""
    s = Settings(data_dir=tmp_path / "ws3")
    sha, store = _install(s, "prj_slots", tmp_path, "slots3")
    video = tmp_path / "red_blue.mp4"
    _red_then_blue_video(video)  # red 0-1s, blue 1-2s
    project = _project(f"sha256:{sha}", {"video_slot": "vid"})
    # Start the module 1s into its own source and keep 1s: the slot is blue.
    clip = project.track("V2").clips[0]
    clip.src_in = 30
    clip.duration_frames = 30
    clip.src_out = 60
    prepared, out_assets, _meta, report = \
        codevideo_render.prepare_codevideo_project(
            s, project, {"vid": video},
            {"vid": {"kind": "video", "fps_num": 30, "fps_den": 1}},
            trust_store=store)
    overlay = out_assets[prepared.track("V2").clips[0].asset_id]
    cap = cv2.VideoCapture(str(overlay))
    assert cap.isOpened()
    ok, first = cap.read()
    cap.release()
    assert ok
    b, g, r = (int(v) for v in first[10, 10][:3])
    assert b > 150 and r < 100, (r, g, b)


@needs_render
def test_rebinding_invalidates_the_overlay_cache(tmp_path):
    s = Settings(data_dir=tmp_path / "ws2")
    sha, store = _install(s, "prj_slots", tmp_path, "slots2")
    a = tmp_path / "a.mp4"
    b = tmp_path / "b.mp4"
    _red_then_blue_video(a)
    _red_then_blue_video(b)
    # Same bytes are irrelevant: the digest is what the key commits to, so
    # mutate b and prove the second render gets a distinct cache key.
    b.write_bytes(a.read_bytes() + b"\x00")
    meta = {"kind": "video", "fps_num": 30, "fps_den": 1}
    p1 = _project(f"sha256:{sha}", {"video_slot": "a"})
    _, _, _, r1 = codevideo_render.prepare_codevideo_project(
        s, p1, {"a": a}, {"a": meta}, trust_store=store)
    # Force extraction of b as a real video with different content.
    blue = tmp_path / "blue.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                    "-i", "color=c=blue:s=160x120:d=2:r=30",
                    "-pix_fmt", "yuv420p", str(blue)], check=True, timeout=120)
    p2 = _project(f"sha256:{sha}", {"video_slot": "b"})
    _, _, _, r2 = codevideo_render.prepare_codevideo_project(
        s, p2, {"b": blue}, {"b": meta}, trust_store=store)
    assert r1["cache_keys"] != r2["cache_keys"]

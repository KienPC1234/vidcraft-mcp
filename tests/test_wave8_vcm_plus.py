"""Wave 8 Batch VCM-plus (W8-plus): sequential styled folds.

Option A: two disjoint neighbor transitions in ONE timeline, each exactly
covering one overlap, with static-placement styled sides on BOTH folds
(Wave 7 proved two plain folds compose; Wave 8 proved ONE styled fold).
This batch proves styled sides on both folds compose: independent H3
renders (distinct cache keys), sequential surgery against the shifted
clock, both blends pixel-checked, and one exact-duration v1 export.

Option B (shared-clip overlap: one clip's tail feeding two consecutive
transitions) stays UNSUPPORTED: when the first fold exhausts the shared
side's handles the second fold has no window left to decode, and
output-chaining across markers is explicitly out of scope. One
ffmpeg-only refusal test pins that typed refusal.

Browser legs run only when managed Chromium is present; the refusal leg
renders its first fold for real, so it needs the browser too. The v1
export leg needs ffmpeg. Everything else runs everywhere.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

from vidcraft.codevideo.package import build_package, inspect_package
from vidcraft.codevideo.runtime import probe_render
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import (
    Canvas,
    Clip,
    Project,
    Timebase,
    Track,
    Transition,
    VcmRef,
)
from vidcraft.render import codevideo_render
from vidcraft.settings import Settings

HAS_BROWSER = bool(probe_render().get("configured"))
HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
needs_browser = pytest.mark.skipif(
    not (HAS_BROWSER and HAS_FFMPEG),
    reason="needs Playwright Chromium and ffmpeg")

CANVAS = (160, 120)
D = 10
TOL = 16.0
MODULE_ID = "org.example.w8.plus"
ENTRYPOINT = "mix"

TRANSITION_HTML = """<!doctype html>
<html>
<head><meta charset="utf-8"></head>
<body>
<script>
window.VidCraftFx = {
  render: function (progress) {
    var canvas = document.getElementById("vc-fx");
    var ctx = canvas.getContext("2d");
    var a = document.querySelector('[data-vc-slot="a"]');
    var b = document.querySelector('[data-vc-slot="b"]');
    var W = canvas.width, H = canvas.height;
    var p = Math.min(1, Math.max(0, progress));
    ctx.clearRect(0, 0, W, H);
    ctx.drawImage(a, 0, 0, W, H);
    ctx.save();
    ctx.beginPath();
    ctx.rect(0, 0, W * p, H);
    ctx.clip();
    ctx.drawImage(b, 0, 0, W, H);
    ctx.restore();
    return 0;
  }
};
</script>
</body>
</html>
"""


def _manifest() -> dict:
    return {
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": MODULE_ID,
        "version": "1.0.0",
        "runtime": {"type": "browser-html", "entry": "index.html"},
        "canvas": {
            "width": CANVAS[0],
            "height": CANVAS[1],
            "fps": {"num": 30, "den": 1},
            "duration_frames": 30,
            "alpha_mode": "straight",
            "color_space": "srgb",
            "background": "transparent",
        },
        "entrypoints": [{
            "id": ENTRYPOINT,
            "role": "transition",
            "entry": "index.html",
            "input_ports": [
                {"name": "a_frame", "type": "video_frame",
                 "required": True},
                {"name": "b_frame", "type": "video_frame",
                 "required": True},
            ],
            "output_ports": [{"name": "rgba", "type": "video_frame"}],
        }],
        "media_bindings": [],
        "dependencies": [],
        "assets": [],
        "capabilities": ["frame-input"],
        "license": "Apache-2.0",
    }


def _settings(tmp_path) -> Settings:
    return Settings(data_dir=tmp_path / "ws")


def _install(s: Settings, tmp_path, name: str) -> tuple[str, TrustStore]:
    src = tmp_path / f"mod_{name}"
    src.mkdir(parents=True)
    (src / "manifest.json").write_text(
        json.dumps(_manifest(), ensure_ascii=False), encoding="utf-8")
    (src / "index.html").write_text(TRANSITION_HTML, encoding="utf-8")
    modules = s.project_dir("prj_plus") / ".vidcraft" / "modules"
    modules.mkdir(parents=True, exist_ok=True)
    package = modules / f"{name}.vcm"
    build_package(src, package)
    sha = inspect_package(package)["sha256"]
    store = TrustStore(tmp_path / f"trust_{name}.json")
    store.approve(sha, level="local", package_id=_manifest()["id"])
    return f"sha256:{sha}", store


def _prepared_gate(monkeypatch) -> None:
    monkeypatch.setattr(
        codevideo_render, "probe_render",
        lambda: {"configured": True, "reason": "test browser"})


def _clip(clip_id: str, asset: str, *, start: int, duration: int,
         src_in: int = 0, **kwargs) -> Clip:
    return Clip(id=clip_id, asset_id=asset, track_id="V1",
                start_frame=start, duration_frames=duration,
                src_in=src_in, src_out=src_in + duration, **kwargs)


def _halves_png(path: Path, left_rgb: tuple, right_rgb: tuple,
                size: tuple[int, int] = (320, 240),
                horizontal: bool = False) -> bytes:
    img = Image.new("RGB", size, left_rgb)
    overlay = Image.new("RGB", size, right_rgb)
    w, h = size
    if horizontal:
        img.paste(overlay.crop((0, h // 2, w, h)), (0, h // 2))
    else:
        img.paste(overlay.crop((w // 2, 0, w, h)), (w // 2, 0))
    img.save(path, format="PNG")
    return path.read_bytes()


def _png_to_mp4(s: Settings, png: Path, out: Path, frames: int = 30) -> Path:
    subprocess.run(
        [s.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
         "-loop", "1", "-i", str(png),
         "-frames:v", str(frames),
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
         str(out)],
        capture_output=True, text=True, timeout=120, shell=False, check=True)
    return out


def _solid(s: Settings, path: Path, color: str, frames: int) -> None:
    subprocess.run(
        [s.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i",
         f"color=c={color}:s={CANVAS[0]}x{CANVAS[1]}:r=30:d={frames / 30}",
         "-frames:v", str(frames),
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
         str(path)],
        capture_output=True, text=True, timeout=120, shell=False, check=True)


def _read_all_frames(path: Path) -> list:
    cap = cv2.VideoCapture(str(path))
    frames = []
    try:
        while True:
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            frames.append(frame)
    finally:
        cap.release()
    return frames


def _mean_abs_diff(a, b) -> float:
    return float(np.abs(a.astype(np.int16) - b.astype(np.int16)).mean())


def _solid_bgr(color: str):
    return np.full((CANVAS[1], CANVAS[0], 3),
                   {"red": (0, 0, 255), "blue": (255, 0, 0),
                    "green": (0, 255, 0), "magenta": (255, 0, 255),
                    "black": (0, 0, 0)}[color], dtype=np.uint8)


def _two_fold_project(module_hash: str) -> tuple[Project, dict]:
    """Authored timeline: 4 styled sides, 2 disjoint folds.

    Fold 1 consumes L1.tail + R1.head (window [20, 30)); fold 2 consumes
    L2.tail + R2.head (window [100, 110)). All four sides carry static
    placement only, so both folds must bake host-side and compose.
    """
    vcm = VcmRef(module_id=MODULE_ID, module_hash=module_hash,
                 entrypoint=ENTRYPOINT, props={}, bindings={})

    def _marker(mid: str, start: int) -> Clip:
        return Clip(id=mid, asset_id="", track_id="O1",
                    start_frame=start, duration_frames=D,
                    src_in=0, src_out=D, vcm=vcm)

    clips = [
        _clip("L1", "a1", start=0, duration=30,
              transform={"flip": "h"}),
        _clip("R1", "b1", start=30, duration=40,
              transform={"scale": 2.0}),
        _clip("L2", "c2", start=70, duration=40,
              transform={"flip": "v"}),
        _clip("R2", "d2", start=110, duration=40,
              transform={"mode": "fit"}),
    ]
    project = Project(
        project_id="prj_plus",
        timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=CANVAS[0], height=CANVAS[1]),
        tracks=[
            Track(id="V1", type="video", clips=clips),
            Track(id="O1", type="overlay", clips=[
                _marker("m1", 20), _marker("m2", 100)]),
        ],
        transitions=[
            Transition(id="x1", left_clip_id="L1", right_clip_id="R1",
                       duration_frames=D),
            Transition(id="x2", left_clip_id="L2", right_clip_id="R2",
                       duration_frames=D),
        ],
    )
    return project, {"a1": "a1", "b1": "b1", "c2": "c2", "d2": "d2"}


def _two_fold_assets(s: Settings, tmp_path: Path) -> dict:
    left1 = tmp_path / "a1.png"
    _halves_png(left1, (255, 0, 0), (0, 0, 255))
    right1 = tmp_path / "b1.png"
    _halves_png(right1, (0, 255, 0), (255, 0, 255))
    # Horizontal halves: flip-v is visible (vertical halves would not be).
    left2 = tmp_path / "c2.png"
    _halves_png(left2, (255, 0, 0), (0, 0, 255), horizontal=True)
    # Narrow source: mode=fit pads exact black bars top/bottom.
    right2 = tmp_path / "d2.png"
    _halves_png(right2, (0, 255, 0), (255, 0, 255), size=(320, 180))
    assets = {}
    for name, png in (("a1", left1), ("b1", right1),
                      ("c2", left2), ("d2", right2)):
        assets[name] = _png_to_mp4(s, png, tmp_path / f"{name}.mp4")
    return assets


# ------------------------------------------------------- sequential surgery


@needs_browser
def test_two_styled_folds_compose(tmp_path, monkeypatch):
    """Both styled folds consume sequentially against the shifted clock."""
    s = _settings(tmp_path)
    sha, store = _install(s, tmp_path, "plustwo")
    _prepared_gate(monkeypatch)
    assets = _two_fold_assets(s, tmp_path)
    meta = {k: {"kind": "video", "fps_num": 30, "fps_den": 1}
            for k in assets}
    project, _ = _two_fold_project(sha)
    prepared, out_assets, out_meta, report = \
        codevideo_render.prepare_codevideo_project(
            s, project, assets, meta, trust_store=store)
    assert report["rendered"] == 2 and report["cached"] == 0
    assert len(set(report["cache_keys"])) == 2  # style is in the key
    assert list(prepared.transitions) == []
    assert [c.id for c in prepared.track("O1").clips] == []
    video = prepared.track("V1").clips
    assert [c.id for c in video] == ["L1", "m1~xfade", "R1",
                                    "L2", "m2~xfade", "R2"]
    # Gapless: 150 authored - 2*10 folds = 130 frames.
    end = max(c.start_frame + c.duration_frames for c in video)
    assert end == 130
    # m2 sits after the first fold in the shifted clock.
    m2 = video[4]
    assert (m2.start_frame, m2.duration_frames) == (90, D)
    for asset_id in report["assets"]:
        assert out_meta[asset_id] == {"kind": "video", "alpha": False,
                                      "vcm": True}


@needs_browser
def test_two_styled_folds_end_to_end(tmp_path, monkeypatch):
    """Both blends carry their baked styling; the export is exact."""
    s = _settings(tmp_path)
    sha, store = _install(s, tmp_path, "pluse2e")
    _prepared_gate(monkeypatch)
    assets = _two_fold_assets(s, tmp_path)
    meta = {k: {"kind": "video", "fps_num": 30, "fps_den": 1}
            for k in assets}
    project, _ = _two_fold_project(sha)
    prepared, out_assets, out_meta, report = \
        codevideo_render.prepare_codevideo_project(
            s, project, assets, meta, trust_store=store)
    assert report["rendered"] == 2
    assert report["frames"] == 2 * D

    first = _read_all_frames(out_assets[report["assets"][0]])
    second = _read_all_frames(out_assets[report["assets"][1]])
    assert len(first) == len(second) == D

    # Fold 1 progress 0 shows all-A: flipped left (blue|red mirrored).
    assert _mean_abs_diff(first[0][:, :40], _solid_bgr("blue")[:, :40]) < TOL
    assert _mean_abs_diff(first[0][:, -40:], _solid_bgr("red")[:, -40:]) < TOL
    # Fold 1 progress 1 shows all-B: the 2x zoom straddles the halves.
    assert _mean_abs_diff(first[-1][:, :40], _solid_bgr("green")[:, :40]) < TOL
    assert _mean_abs_diff(first[-1][:, -40:],
                          _solid_bgr("magenta")[:, -40:]) < TOL
    # Fold 2 progress 0 shows all-C: flipped-v horizontal halves
    # (top blue, bottom red).
    assert _mean_abs_diff(second[0][:30, 40:-40],
                          _solid_bgr("blue")[:30, 40:-40]) < TOL
    assert _mean_abs_diff(second[0][-30:, 40:-40],
                          _solid_bgr("red")[-30:, 40:-40]) < TOL
    # Fold 2 progress 1 shows all-D: fit pads exact black bars.
    assert _mean_abs_diff(second[-1][:10, :],
                          _solid_bgr("black")[:10, :]) < TOL
    assert _mean_abs_diff(second[-1][-10:, :],
                          _solid_bgr("black")[-10:, :]) < TOL
    mid_left = second[-1][60, :40, :]
    assert _mean_abs_diff(mid_left,
                          _solid_bgr("green")[0, :40, :]) < TOL
    mid_right = second[-1][60, -40:, :]
    assert _mean_abs_diff(mid_right,
                          _solid_bgr("magenta")[0, -40:, :]) < TOL

    # Production export path: the twice-consumed timeline renders to mp4.
    from vidcraft.render import ffmpeg_backend as v1

    v1_out = tmp_path / "hybrid_plus.mp4"
    v1.render_project(s, prepared, out_assets, v1_out,
                      crf=30, preset="ultrafast", asset_meta=out_meta)
    assert v1_out.is_file()
    exported = _read_all_frames(v1_out)
    # Two consumed folds: 150 authored - 20 = 130, plus the one documented
    # v1 rounding frame at a splice at most.
    assert 130 <= len(exported) <= 131, len(exported)
    from vidcraft.media import probe as _probe
    info = _probe.probe(s, v1_out)
    assert abs(float(info["duration"]) - 130 / 30) < 0.12
    # Trimmed sides keep their styling in v1 (frame 0 is the flipped L1').
    assert _mean_abs_diff(exported[0][:, :40],
                          _solid_bgr("blue")[:, :40]) < TOL
    assert _mean_abs_diff(exported[0][:, -40:],
                          _solid_bgr("red")[:, -40:]) < TOL
    # Each exported overlap frame equals its own module output.
    assert _mean_abs_diff(exported[25][:, :40], first[5][:, :40]) < 40.0
    assert _mean_abs_diff(exported[95][:, :40], second[5][:, :40]) < 40.0
    assert _mean_abs_diff(exported[25], _solid_bgr("red")) > 20.0


# ------------------------------------------------------- Option B stays out


@needs_browser
def test_shared_side_handles_exhausted_refuses(tmp_path, monkeypatch):
    """A shared side cannot feed two consecutive folds (no output chaining).

    R1's tail feeds x1 while its head would have to feed x2: after the
    first fold trims R1 to exactly the overlap width, the second fold has
    no handles left to decode and refuses with a typed ``UNSUPPORTED``
    instead of re-rendering consumed pixels. (Option B fallback: kept
    unsupported by design; this test pins the refusal.)
    """
    s = _settings(tmp_path)
    sha, store = _install(s, tmp_path, "plushared")
    _prepared_gate(monkeypatch)
    red = tmp_path / "red.mp4"
    blue = tmp_path / "blue.mp4"
    green = tmp_path / "green.mp4"
    _solid(s, red, "red", frames=30)
    _solid(s, blue, "blue", frames=20)
    _solid(s, green, "green", frames=40)
    vcm = VcmRef(module_id=MODULE_ID, module_hash=sha,
                 entrypoint=ENTRYPOINT, props={}, bindings={})

    def _marker(mid: str, start: int) -> Clip:
        return Clip(id=mid, asset_id="", track_id="O1",
                    start_frame=start, duration_frames=D,
                    src_in=0, src_out=D, vcm=vcm)

    project = Project(
        project_id="prj_plus",
        timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=CANVAS[0], height=CANVAS[1]),
        tracks=[
            Track(id="V1", type="video", clips=[
                _clip("L1", "red", start=0, duration=30),
                _clip("R1", "blue", start=30, duration=20),
                _clip("L2", "green", start=50, duration=40),
            ]),
            Track(id="O1", type="overlay", clips=[
                _marker("m1", 20), _marker("m2", 40)]),
        ],
        transitions=[
            Transition(id="x1", left_clip_id="L1", right_clip_id="R1",
                       duration_frames=D),
            Transition(id="x2", left_clip_id="R1", right_clip_id="L2",
                       duration_frames=D),
        ],
    )
    assets = {"red": red, "blue": blue, "green": green}
    meta = {k: {"kind": "video", "fps_num": 30, "fps_den": 1}
            for k in assets}
    with pytest.raises(DomainError) as exc:
        codevideo_render.prepare_codevideo_project(
            s, project, assets, meta, trust_store=store)
    assert exc.value.payload["code"] == "UNSUPPORTED"
    assert "overlap" in exc.value.payload["message"]

"""Wave 8 Batch D (W8 VCM hybrid): neighbor sides with static placement.

A role=``transition`` VCM clip with no manual bindings that exactly covers
one timeline overlap auto-binds the neighbors (Wave 7). Wave 8 allows ONE
additional honest case: neighbor sides carrying a *static placement*
(``mode`` fill/fit, numeric ``x``/``y`` pan, ``scale``/``scale_x``/
``scale_y`` zoom, ``flip``), baked host-side with the v1 fill/fit geometry
before the module ever sees a frame. Everything else (effects, masks,
motion, speed, rotation, deinterlace, tonemap, expression pans, unknown
keys, shared-clip overlaps) stays ``UNSUPPORTED`` with a typed reason.

Proof ladder: pure-Pillow validator/baker units run everywhere; v1-geometry
cross-checks (ffmpeg only) prove the baker matches the production v1
picture chain within tolerance; the real-Chromium E2E proves the consumed
timeline renders and exports with correct pixels/duration. Browser legs
skip honestly when managed Chromium is absent.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from fractions import Fraction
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
needs_ffmpeg = pytest.mark.skipif(not HAS_FFMPEG, reason="needs ffmpeg")

CANVAS = (160, 120)
D = 10
TOL = 16.0
TRANSITION_MODULE_ID = "org.example.w8.static"
TRANSITION_ENTRYPOINT = "mix"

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
        "id": TRANSITION_MODULE_ID,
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
            "id": TRANSITION_ENTRYPOINT,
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
    modules = s.project_dir("prj_st") / ".vidcraft" / "modules"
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


def _side(asset: str, clip_id: str = "L", **kwargs) -> Clip:
    return _clip(clip_id, asset, start=0, duration=30, **kwargs)


def _neighbor_project(module_hash: str, left: Clip, right: Clip,
                      marker_transform: dict | None = None) -> Project:
    vcm = VcmRef(module_id=TRANSITION_MODULE_ID,
                 module_hash=module_hash,
                 entrypoint=TRANSITION_ENTRYPOINT,
                 props={}, bindings={})
    marker = Clip(id="vx", asset_id="", track_id="O1",
                  start_frame=20, duration_frames=D,
                  src_in=0, src_out=D, vcm=vcm,
                  transform=dict(marker_transform or {}))
    return Project(
        project_id="prj_st",
        timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=CANVAS[0], height=CANVAS[1]),
        tracks=[
            Track(id="V1", type="video", clips=[left, right]),
            Track(id="O1", type="overlay", clips=[marker]),
        ],
        transitions=[Transition(id="x", left_clip_id=left.id,
                                right_clip_id=right.id,
                                duration_frames=D)],
    )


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


def _mean_abs_diff(a, b) -> float:
    return float(np.abs(a.astype(np.int16) - b.astype(np.int16)).mean())


def _solid_bgr(color: str):
    return np.full((CANVAS[1], CANVAS[0], 3),
                   {"red": (0, 0, 255), "blue": (255, 0, 0),
                    "green": (0, 255, 0), "magenta": (255, 0, 255),
                    "black": (0, 0, 0)}[color], dtype=np.uint8)


def _read_first_frame(path: Path):
    cap = cv2.VideoCapture(str(path))
    try:
        ok, frame = cap.read()
        assert ok and frame is not None, f"no decodable frame in {path}"
        return frame
    finally:
        cap.release()


# ------------------------------------------------------- validator/baker units


def test_static_placement_plain_is_none() -> None:
    side = _side("red")
    assert codevideo_render._static_placement("vx", "left", side) is None
    side.transform = {"scale": 1.0}
    got = codevideo_render._static_placement("vx", "left", side)
    assert got == {"mode": "fill", "x": None, "y": None,
                   "sx": 1.0, "sy": 1.0, "flip": "none"}


def test_static_placement_accepts_static_keys() -> None:
    side = _side("red", transform={"mode": "fit", "x": 3, "y": 4.0,
                                   "scale_x": 1.5, "scale_y": 2,
                                   "flip": "hv"})
    got = codevideo_render._static_placement("vx", "left", side)
    assert got == {"mode": "fit", "x": 3.0, "y": 4.0,
                   "sx": 1.5, "sy": 2.0, "flip": "hv"}


@pytest.mark.parametrize("transform,fragment", [
    ({"rotation_deg": 90}, "rotation"),
    ({"deinterlace": True}, "deinterlac"),
    ({"tonemap": "hable"}, "tonemap"),
    ({"x": "(in_w-out_w)/2"}, "expression"),
    ({"y": "H-h"}, "expression"),
    ({"x": float("nan")}, "finite"),
    ({"mode": "stretch"}, "fill/fit"),
    ({"flip": "diagonal"}, "flip"),
    ({"scale": 0}, "zoom"),
    ({"scale": -1.5}, "zoom"),
    ({"scale": 9}, "zoom"),
    ({"scale": "big"}, "scale"),
    ({"zoom": 2}, "unknown"),
])
def test_static_placement_refusals(transform, fragment) -> None:
    side = _side("red", transform=dict(transform))
    with pytest.raises(DomainError) as exc:
        codevideo_render._static_placement("vx", "left", side)
    assert exc.value.payload["code"] == "UNSUPPORTED"
    assert fragment in exc.value.payload["message"]


def test_identity_placement_matches_stretch_on_canvas_aspect() -> None:
    raw = Image.new("RGB", CANVAS, (10, 200, 30)).tobytes("raw", "RGB")
    import io as _io
    buf = _io.BytesIO()
    Image.frombytes("RGB", CANVAS, raw).save(buf, format="PNG")
    png = buf.getvalue()
    plain = codevideo_render._fit_rgba(png, *CANVAS)
    identity = codevideo_render._fit_static_placement(
        png, *CANVAS,
        {"mode": "fill", "x": None, "y": None,
         "sx": 1.0, "sy": 1.0, "flip": "none"},
        clip_id="vx", side_label="left")
    assert identity == plain


def test_flips_are_exact_on_tiny_pattern() -> None:
    # 2x2 RGBA pattern: flip mapping is exact, no resampling involved.
    px = bytes([
        255, 0, 0, 255, 0, 255, 0, 255,
        0, 0, 255, 255, 255, 255, 255, 255,
    ])
    import io as _io
    buf = _io.BytesIO()
    Image.frombytes("RGBA", (2, 2), px).save(buf, format="PNG")
    png = buf.getvalue()
    base = {"mode": "fill", "x": None, "y": None,
            "sx": 1.0, "sy": 1.0, "flip": "none"}
    plain = codevideo_render._fit_static_placement(
        png, 2, 2, dict(base), clip_id="vx", side_label="left")
    assert plain == px
    rows = [px[0:8], px[8:16]]
    for flip, expected in (
            ("h", rows[0][4:8] + rows[0][0:4] + rows[1][4:8] + rows[1][0:4]),
            ("v", rows[1] + rows[0]),
            ("hv", rows[1][4:8] + rows[1][0:4] + rows[0][4:8] + rows[0][0:4])):
        got = codevideo_render._fit_static_placement(
            png, 2, 2, {**base, "flip": flip},
            clip_id="vx", side_label="left")
        assert got == expected, flip


def test_fit_pads_black_on_solids() -> None:
    import io as _io
    buf = _io.BytesIO()
    Image.new("RGB", (320, 180), (255, 0, 0)).save(buf, format="PNG")
    out = codevideo_render._fit_static_placement(
        buf.getvalue(), *CANVAS,
        {"mode": "fit", "x": None, "y": None,
         "sx": 1.0, "sy": 1.0, "flip": "none"},
        clip_id="vx", side_label="left")
    frame = np.frombuffer(out, dtype=np.uint8).reshape(CANVAS[1], CANVAS[0], 4)
    assert (frame[:15, :, :3] == 0).all()  # top pad is exact black
    assert (frame[-15:, :, :3] == 0).all()  # bottom pad is exact black
    mid = frame[60, 80, :3].astype(int)
    assert abs(int(mid[0]) - 255) < 8 and mid[1] < 8 and mid[2] < 8


def test_style_tag_separates_plain_from_styled() -> None:
    kws = dict(module_hash="sha256:" + "a" * 64, entry="index.html",
               entrypoint="mix", props={}, media_digest={"a": "x"},
               duration=D, src_in=0, width=160, height=120,
               project_fps=Fraction(30, 1), author_sha256="s")
    plain = codevideo_render._fx_cache_key(**kws, neighbor_tag="x:L:R:10")
    styled = codevideo_render._fx_cache_key(
        **kws, neighbor_tag="x:L:R:10" + codevideo_render._neighbor_style_tag(
            {"a_frame": {"mode": "fill", "x": None, "y": None,
                         "sx": 1.0, "sy": 1.0, "flip": "h"},
             "b_frame": None}))
    assert styled != plain
    assert codevideo_render._neighbor_style_tag(
        {"a_frame": None, "b_frame": None}) == ""
    other = codevideo_render._neighbor_style_tag(
        {"a_frame": {"mode": "fill", "x": None, "y": None,
                     "sx": 2.0, "sy": 2.0, "flip": "none"},
         "b_frame": None})
    assert other != codevideo_render._neighbor_style_tag(
        {"a_frame": {"mode": "fill", "x": None, "y": None,
                     "sx": 1.0, "sy": 1.0, "flip": "h"},
         "b_frame": None})


def test_capability_mentions_static_placement() -> None:
    reason = codevideo_render.role_capability("transition")["reason"]
    assert "static" in reason


# ------------------------------------------------------------- gate refusals


def test_styled_side_gates_stay_typed(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    sha, store = _install(s, tmp_path, "stgate")
    _prepared_gate(monkeypatch)
    cases = [
        ({"rotation_deg": 45}, "rotation"),
        ({"x": "W-w"}, "expression"),
        ({"mirror": True}, "unknown"),
        ({"scale": 100}, "zoom"),
    ]
    for transform, fragment in cases:
        project = _neighbor_project(
            sha, _side("red", transform=dict(transform)),
            _clip("R", "blue", start=30, duration=30))
        with pytest.raises(DomainError) as exc:
            codevideo_render.prepare_codevideo_project(
                s, project, {}, {}, trust_store=store)
        assert exc.value.payload["code"] == "UNSUPPORTED"
        assert fragment in exc.value.payload["message"]
    for kwargs, fragment in [({"motion": {"x": [{"frame": 0, "value": 1}]}},
                              "motion"),
                             ({"speed": 2.0}, "speed"),
                             ({"effects": [{"id": "look.warm_vlog"}]},
                              "effects")]:
        project = _neighbor_project(
            sha, _side("red", **dict(kwargs)),
            _clip("R", "blue", start=30, duration=30))
        with pytest.raises(DomainError) as exc:
            codevideo_render.prepare_codevideo_project(
                s, project, {}, {}, trust_store=store)
        assert exc.value.payload["code"] == "UNSUPPORTED"
        assert fragment in exc.value.payload["message"]


@needs_ffmpeg
def test_out_of_range_pan_refuses_before_browser(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    sha, store = _install(s, tmp_path, "stpan")
    _prepared_gate(monkeypatch)
    png = tmp_path / "wide.png"
    _halves_png(png, (255, 0, 0), (0, 0, 255), size=(480, 180))
    wide = _png_to_mp4(s, png, tmp_path / "wide.mp4")
    blue = tmp_path / "blue.mp4"
    _halves_png(tmp_path / "b.png", (0, 0, 255), (0, 0, 255))
    _png_to_mp4(s, tmp_path / "b.png", blue)
    project = _neighbor_project(
        sha, _side("wide", transform={"x": 400}),
        _clip("R", "blue", start=30, duration=30))
    assets = {"wide": wide, "blue": blue}
    meta = {k: {"kind": "video", "fps_num": 30, "fps_den": 1} for k in assets}
    with pytest.raises(DomainError) as exc:
        codevideo_render.prepare_codevideo_project(
            s, project, assets, meta, trust_store=store)
    assert exc.value.payload["code"] == "UNSUPPORTED"
    assert "outside" in exc.value.payload["message"]


# --------------------------------------- v1 geometry cross-checks (no browser)


def _v1_frame0(s: Settings, png: Path, transform: dict, tmp_path: Path,
               name: str):
    """Render one styled still through production v1; return frame 0 (BGR)."""
    from vidcraft.render import ffmpeg_backend as v1

    asset = _png_to_mp4(s, png, tmp_path / f"{name}.mp4", frames=8)
    project = Project(
        project_id="prj_st",
        timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=CANVAS[0], height=CANVAS[1]),
        tracks=[Track(id="V1", type="video", clips=[
            _clip("C", "c", start=0, duration=8,
                  transform=dict(transform))])],
    )
    out = tmp_path / f"{name}_v1.mp4"
    v1.render_project(s, project, {"c": asset}, out,
                      crf=18, preset="ultrafast",
                      asset_meta={"c": {"kind": "video", "fps_num": 30,
                                       "fps_den": 1}})
    return _read_first_frame(out)


@needs_ffmpeg
@pytest.mark.parametrize("transform,size,name", [
    ({"flip": "h"}, (320, 240), "flip_h"),
    ({"flip": "v"}, (320, 240), "flip_v"),
    ({"scale": 2.0}, (320, 240), "zoom2"),
    ({"scale_x": 2.0, "scale_y": 1.0}, (320, 240), "zoom_x"),
    ({"mode": "fit"}, (320, 180), "fit"),
    ({"x": 160}, (480, 180), "pan_x"),
    ({"y": 120}, (200, 300), "pan_y"),
])
def test_baker_matches_v1_geometry(tmp_path, transform, size, name):
    """Pillow baking == v1 picture chain for every allowed static key."""
    s = _settings(tmp_path)
    horizontal = name == "pan_y"
    png = tmp_path / f"{name}.png"
    raw = _halves_png(png, (255, 0, 0), (0, 0, 255), size=size,
                      horizontal=horizontal)
    v1_frame = _v1_frame0(s, png, transform, tmp_path, name)
    placement = codevideo_render._static_placement(
        "vx", "left", _side("c", transform=dict(transform)))
    assert placement is not None
    baked = codevideo_render._fit_static_placement(
        raw, *CANVAS, placement, clip_id="vx", side_label="left")
    mine = cv2.cvtColor(
        np.frombuffer(baked, dtype=np.uint8).reshape(CANVAS[1], CANVAS[0], 4),
        cv2.COLOR_RGBA2BGR)
    # Interior crop avoids resampling-boundary pixels on both sides.
    inner = (slice(8, -8), slice(8, -8), slice(None))
    assert _mean_abs_diff(mine[inner], v1_frame[inner]) < TOL, name


# ------------------------------------------------- browser end to end (Chromium)


@needs_browser
def test_static_sides_end_to_end(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    sha, store = _install(s, tmp_path, "ste2e")
    _prepared_gate(monkeypatch)
    left_png = tmp_path / "halves_rb.png"
    _halves_png(left_png, (255, 0, 0), (0, 0, 255))
    right_png = tmp_path / "halves_gm.png"
    _halves_png(right_png, (0, 255, 0), (255, 0, 255))
    left = _png_to_mp4(s, left_png, tmp_path / "left.mp4")
    right = _png_to_mp4(s, right_png, tmp_path / "right.mp4")
    project = _neighbor_project(
        sha,
        _clip("L", "left", start=0, duration=30, transform={"flip": "h"}),
        _clip("R", "right", start=30, duration=30,
              transform={"scale": 2.0}))
    assets = {"left": left, "right": right}
    meta = {k: {"kind": "video", "fps_num": 30, "fps_den": 1} for k in assets}
    prepared, out_assets, out_meta, report = \
        codevideo_render.prepare_codevideo_project(
            s, project, assets, meta, trust_store=store)
    assert report["rendered"] == 1 and report["cached"] == 0
    assert report["frames"] == D
    video = prepared.track("V1").clips
    assert [c.id for c in video] == ["L", "vx~xfade", "R"]
    assert list(prepared.transitions) == []
    assert [c.id for c in prepared.track("O1").clips] == []

    blended = []
    cap = cv2.VideoCapture(str(out_assets[report["assets"][0]]))
    try:
        while True:
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            blended.append(frame)
    finally:
        cap.release()
    assert len(blended) == D
    # progress 0 shows all-A: the flipped left (blue|red mirrored halves).
    first, last = blended[0], blended[-1]
    assert _mean_abs_diff(first[:, :40], _solid_bgr("blue")[:, :40]) < TOL
    assert _mean_abs_diff(first[:, -40:], _solid_bgr("red")[:, -40:]) < TOL
    # progress 1 shows all-B: the 2x zoom center-crop straddles the halves.
    assert _mean_abs_diff(last[:, :40], _solid_bgr("green")[:, :40]) < TOL
    assert _mean_abs_diff(last[:, -40:],
                          _solid_bgr("magenta")[:, -40:]) < TOL

    # Production export path: consumed timeline renders to a real mp4.
    from vidcraft.render import ffmpeg_backend as v1

    v1_out = tmp_path / "hybrid_static.mp4"
    v1.render_project(s, prepared, out_assets, v1_out,
                      crf=30, preset="ultrafast", asset_meta=out_meta)
    assert v1_out.is_file()
    exported = []
    cap = cv2.VideoCapture(str(v1_out))
    try:
        while True:
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            exported.append(frame)
    finally:
        cap.release()
    assert 50 <= len(exported) <= 51, len(exported)
    from vidcraft.media import probe as _probe

    info = _probe.probe(s, v1_out)
    assert abs(float(info["duration"]) - 50 / 30) < 0.12
    assert _mean_abs_diff(exported[0][:, :40],
                          _solid_bgr("blue")[:, :40]) < TOL
    # The trimmed side keeps its own styling in v1 (the flip belongs to
    # the clip, and the H3 input baked the same flip): right quarter red.
    assert _mean_abs_diff(exported[0][:, -40:],
                          _solid_bgr("red")[:, -40:]) < TOL
    assert _mean_abs_diff(exported[-1][:, -40:],
                          _solid_bgr("magenta")[:, -40:]) < TOL
    mid = exported[25]
    assert _mean_abs_diff(mid[:, :40], blended[5][:, :40]) < 40.0
    assert _mean_abs_diff(mid, _solid_bgr("red")) > 20.0


@needs_browser
def test_style_change_rerenders_then_hits(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    sha, store = _install(s, tmp_path, "stkey")
    _prepared_gate(monkeypatch)
    left_png = tmp_path / "l.png"
    _halves_png(left_png, (255, 0, 0), (0, 0, 255))
    right_png = tmp_path / "r.png"
    _halves_png(right_png, (0, 255, 0), (255, 0, 255))
    left = _png_to_mp4(s, left_png, tmp_path / "left.mp4")
    right = _png_to_mp4(s, right_png, tmp_path / "right.mp4")
    assets = {"left": left, "right": right}
    meta = {k: {"kind": "video", "fps_num": 30, "fps_den": 1} for k in assets}

    def _project(transform: dict) -> Project:
        return _neighbor_project(
            sha, _clip("L", "left", start=0, duration=30,
                       transform=dict(transform)),
            _clip("R", "right", start=30, duration=30))

    _, _, _, first = codevideo_render.prepare_codevideo_project(
        s, _project({"flip": "h"}), assets, meta, trust_store=store)
    assert first["rendered"] == 1
    _, _, _, second = codevideo_render.prepare_codevideo_project(
        s, _project({"flip": "none"}), assets, meta, trust_store=store)
    assert second["rendered"] == 1 and second["cached"] == 0
    assert second["cache_keys"] != first["cache_keys"]
    _, _, _, third = codevideo_render.prepare_codevideo_project(
        s, _project({"flip": "none"}), assets, meta, trust_store=store)
    assert third["cached"] == 1 and third["rendered"] == 0

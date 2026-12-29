"""Hybrid VCM overlay path: trusted module -> alpha movie -> FFmpeg composite.

The browser runs are skipped when ``probe_render()`` is not green; the trust,
module resolution and preflight gates stay pure and run everywhere.
"""
from __future__ import annotations

import io
import json
import shutil
import subprocess
from fractions import Fraction

import cv2
import pytest
from PIL import Image

from vidcraft.codevideo.package import build_package, inspect_package
from vidcraft.codevideo.runtime import probe_render
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.errors import DomainError, err
from vidcraft.domain.models import (
    Canvas,
    Clip,
    EffectInstance,
    Project,
    Timebase,
    Track,
    VcmRef,
)
from vidcraft.render import codevideo_render
from vidcraft.render import ffmpeg_backend
from vidcraft.render import qa as QA
from vidcraft.settings import Settings

HAS_BROWSER = bool(probe_render().get("configured"))
HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
needs_browser = pytest.mark.skipif(
    not HAS_BROWSER, reason="Playwright's managed Chromium is not configured")
needs_ffmpeg = pytest.mark.skipif(
    not HAS_FFMPEG, reason="ffmpeg/ffprobe not installed")

MODULE_ID = "org.example.hybrid_overlay"
ENTRYPOINT = "overlay"
CANVAS = (320, 240)
DURATION = 30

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
    top: 10px;
    left: 100px;
    width: 40px;
    height: 40px;
    background: #ff0000;
  }
</style>
</head>
<body>
<div id="box"></div>
<script>
  window.VidCraft = {
    seek: async (frame) => {
      document.getElementById("box").style.left =
        (frame % 2 === 0 ? 100 : 10) + "px";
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
            "background": "transparent",
        },
        "entrypoints": [{
            "id": ENTRYPOINT,
            "role": "overlay",
            "entry": "index.html",
            "input_ports": [],
            "output_ports": [{"name": "rgba", "type": "video_frame"}],
        }],
        "media_bindings": [],
        "dependencies": [],
        "assets": [],
        "capabilities": ["rgba-output", "deterministic-seek"],
        "license": "Apache-2.0",
    }


def _install_module(s: Settings, project_id: str, tmp_path) -> tuple[str, TrustStore]:
    src = tmp_path / "module_src"
    src.mkdir()
    (src / "manifest.json").write_text(
        json.dumps(_manifest(), ensure_ascii=False), encoding="utf-8")
    (src / "index.html").write_text(HTML, encoding="utf-8")
    modules = s.project_dir(project_id) / ".vidcraft" / "modules"
    modules.mkdir(parents=True)
    package = modules / "overlay.vcm"
    build_package(src, package)
    sha = inspect_package(package)["sha256"]
    store = TrustStore(tmp_path / "codevideo_trust.json")
    store.approve(sha, level="local", package_id=MODULE_ID)
    return sha, store


def _install_variant(s: Settings, project_id: str, tmp_path, manifest: dict,
                     name: str) -> tuple[str, TrustStore]:
    """Build one package from a modified manifest and approve its exact hash."""
    src = tmp_path / f"module_{name}"
    src.mkdir(parents=True)
    (src / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    (src / "index.html").write_text(HTML, encoding="utf-8")
    modules = s.project_dir(project_id) / ".vidcraft" / "modules"
    modules.mkdir(parents=True, exist_ok=True)
    package = modules / f"{name}.vcm"
    build_package(src, package)
    sha = inspect_package(package)["sha256"]
    store = TrustStore(tmp_path / f"codevideo_trust_{name}.json")
    store.approve(sha, level="local", package_id=manifest["id"])
    return sha, store


def _base_video(s: Settings, path) -> None:
    subprocess.run(
        [s.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i",
         f"color=c=blue:s={CANVAS[0]}x{CANVAS[1]}:r=30:d=1",
         "-frames:v", str(DURATION),
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)],
        capture_output=True, text=True, timeout=60, shell=False, check=True)


def _project(module_hash: str, *, bindings: dict | None = None) -> Project:
    vcm = VcmRef(
        module_id=MODULE_ID,
        module_hash=module_hash,
        entrypoint=ENTRYPOINT,
        props={"label": "hybrid"},
        bindings=bindings or {},
    )
    return Project(
        project_id="prj_hybrid",
        timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=CANVAS[0], height=CANVAS[1]),
        tracks=[
            Track(id="V1", type="video", clips=[
                Clip(id="base", asset_id="base", track_id="V1",
                     start_frame=0, duration_frames=DURATION,
                     src_in=0, src_out=DURATION),
            ]),
            Track(id="V2", type="overlay", clips=[
                Clip(id="overlay_clip", asset_id="", track_id="V2",
                     start_frame=0, duration_frames=DURATION,
                     # No transform: a prepared VCM overlay is full-canvas and
                     # must land 1:1 at (0,0) by default (not the 480px PiP
                     # default used for footage).
                     vcm=vcm),
            ]),
        ],
    )


def _read_frames(path, count: int = 2):
    cap = cv2.VideoCapture(str(path))
    frames = []
    try:
        for _ in range(count):
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            frames.append(frame)
    finally:
        cap.release()
    return frames


def _redish(pixel) -> bool:
    blue, green, red = (int(v) for v in pixel[:3])
    return red > 150 and red > blue + 80


def _blueish(pixel) -> bool:
    blue, green, red = (int(v) for v in pixel[:3])
    return blue > 150 and blue > red + 80


def test_prepare_without_vcm_returns_inputs_unchanged(tmp_path):
    s = Settings(data_dir=tmp_path / "workspace")
    project = _project("sha256:" + "a" * 64)
    # Drop the module clip: no enabled VCM means the hybrid step is a no-op.
    project.track("V2").clips.clear()
    assets = {"base": tmp_path / "base.mp4"}
    meta = {"base": {"kind": "video"}}
    prepared, out_assets, out_meta, report = \
        codevideo_render.prepare_codevideo_project(s, project, assets, meta)
    assert prepared is project
    assert out_assets is assets
    assert out_meta is meta
    assert report["rendered"] == 0 and report["cached"] == 0


@needs_browser
@needs_ffmpeg
def test_trusted_vcm_prepares_alpha_and_composites_on_raw(tmp_path, monkeypatch):
    s = Settings(data_dir=tmp_path / "workspace")
    sha, store = _install_module(s, "prj_hybrid", tmp_path)
    base = tmp_path / "base.mp4"
    _base_video(s, base)
    project = _project(f"sha256:{sha}")
    assets = {"base": base}
    meta = {"base": {"kind": "video"}}

    prepared, out_assets, out_meta, report = codevideo_render.prepare_codevideo_project(
        s, project, assets, meta, trust_store=store)

    # The caller's canonical timeline is never mutated.
    assert project.track("V2").clips[0].vcm is not None
    assert "base" in assets and len(assets) == 1

    overlay_clip = prepared.track("V2").clips[0]
    assert overlay_clip.vcm is None
    assert overlay_clip.asset_id.startswith("vcm_")
    assert overlay_clip.src_in == 0 and overlay_clip.src_out == DURATION
    assert report["rendered"] == 1 and report["frames"] == DURATION
    assert report["cached"] == 0

    overlay = out_assets[overlay_clip.asset_id]
    assert overlay.exists() and overlay.suffix == ".mov"
    assert out_meta[overlay_clip.asset_id] == {
        "kind": "video", "alpha": True, "vcm": True}

    # The intermediate really carries an alpha plane and decodes cleanly.
    probe = subprocess.run(
        [s.ffprobe_bin, "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=pix_fmt,codec_name", "-of", "json", str(overlay)],
        capture_output=True, text=True, timeout=30, shell=False, check=True)
    stream = json.loads(probe.stdout)["streams"][0]
    assert stream["codec_name"] == "qtrle"
    assert stream["pix_fmt"] == "argb"
    decoded = subprocess.run(
        [s.ffmpeg_bin, "-v", "error", "-i", str(overlay), "-f", "null", "-"],
        capture_output=True, text=True, timeout=60, shell=False)
    assert decoded.returncode == 0, decoded.stderr

    out = tmp_path / "hybrid.mp4"
    rendered = ffmpeg_backend.render_project(
        s, prepared, out_assets, out, asset_meta=out_meta)
    assert rendered.exists() and rendered.stat().st_size > 500

    frames = _read_frames(rendered, 2)
    assert len(frames) == 2
    even, odd = frames
    # Transparent overlay pixels must show the blue base, never a black box.
    assert _blueish(even[120, 160])
    assert _blueish(odd[120, 160])
    # Frame parity moves the 40x40 red box: 100..139 then 10..49.
    assert _redish(even[30, 120])
    assert _blueish(even[30, 30])
    assert _redish(odd[30, 30])
    assert _blueish(odd[30, 120])

    # A second prepare for the same clip is a pure cache hit: the browser
    # executor must not even be constructed.
    class _NoBrowser:
        def __init__(self, *args, **kwargs):
            raise AssertionError("cache hit must not start a browser")

    before = overlay.stat().st_mtime_ns
    monkeypatch.setattr(codevideo_render, "BrowserExecutor", _NoBrowser)
    again, again_assets, again_meta, again_report = \
        codevideo_render.prepare_codevideo_project(
            s, project, assets, meta, trust_store=store)
    assert again_report["rendered"] == 0
    assert again_report["cached"] == 1
    cached_clip = again.track("V2").clips[0]
    assert again_assets[cached_clip.asset_id] == overlay
    assert again_assets[cached_clip.asset_id].stat().st_mtime_ns == before
    assert again_meta[cached_clip.asset_id]["alpha"] is True

    # transform.scale is a fraction of the overlay canvas, not of the 480px
    # footage-PiP default: 0.5 halves the 40px box to 20px at (0,0).
    scaled = _project(f"sha256:{sha}")
    scaled.track("V2").clips[0].transform = {"scale": 0.5}
    scaled_prepared, scaled_assets, scaled_meta, scaled_report = \
        codevideo_render.prepare_codevideo_project(
            s, scaled, assets, meta, trust_store=store)
    assert scaled_report["cached"] == 1
    scaled_out = tmp_path / "hybrid_scaled.mp4"
    ffmpeg_backend.render_project(
        s, scaled_prepared, scaled_assets, scaled_out, asset_meta=scaled_meta)
    scaled_frames = _read_frames(scaled_out, 1)
    assert len(scaled_frames) == 1
    frame = scaled_frames[0]
    assert _redish(frame[20, 60])       # 50..69 x 5..24 after the 0.5 scale
    assert _blueish(frame[20, 120])     # outside the scaled box
    assert _blueish(frame[100, 60])     # below it


@needs_browser
@needs_ffmpeg
def test_untrusted_module_blocks_before_browser(tmp_path):
    s = Settings(data_dir=tmp_path / "workspace")
    sha, _store = _install_module(s, "prj_hybrid", tmp_path)
    empty = TrustStore(tmp_path / "empty_trust.json")
    with pytest.raises(DomainError) as exc:
        codevideo_render.prepare_codevideo_project(
            s, _project(f"sha256:{sha}"), {}, {}, trust_store=empty)
    assert exc.value.payload["code"] == "VCM_UNTRUSTED"
    assert sha in exc.value.payload["message"]


def test_missing_module_blocks(tmp_path):
    s = Settings(data_dir=tmp_path / "workspace")
    project = _project("sha256:" + "0" * 64)
    with pytest.raises(DomainError) as exc:
        codevideo_render.prepare_codevideo_project(s, project, {}, {})
    assert exc.value.payload["code"] == "VCM_MODULE_MISSING"
    assert MODULE_ID in exc.value.payload["message"]


def test_unknown_binding_port_is_a_port_mismatch(tmp_path, monkeypatch):
    s = Settings(data_dir=tmp_path / "workspace")
    sha, store = _install_module(s, "prj_hybrid", tmp_path)
    _prepared_gate(monkeypatch)
    project = _project(f"sha256:{sha}",
                       bindings={"product_video": "base"})
    with pytest.raises(DomainError) as exc:
        codevideo_render.prepare_codevideo_project(
            s, project, {}, {}, trust_store=store)
    # The manifest declares no media slots, so binding one is a precise
    # PORT_MISMATCH — never a silent ignore.
    assert exc.value.payload["code"] == "PORT_MISMATCH"
    assert "product_video" in exc.value.payload["message"]


def test_local_frame_uses_floor_and_project_offset():
    comp24 = Fraction(24, 1)
    project30 = Fraction(30, 1)
    # (src_in + i) * 24/30, floored once: a project-frame offset scales too.
    assert [codevideo_render._local_frame(i, 0, comp24, project30)
            for i in range(5)] == [0, 0, 1, 2, 3]
    assert codevideo_render._local_frame(0, 10, comp24, project30) == 8
    assert codevideo_render._local_frame(3, 10, comp24, project30) == 10

    ntsc = Fraction(30_000, 1001)
    comp30 = Fraction(30, 1)
    assert codevideo_render._local_frame(0, 0, comp30, ntsc) == 0
    assert codevideo_render._local_frame(1, 0, comp30, ntsc) == 1
    assert codevideo_render._local_frame(1000, 0, comp30, ntsc) == 1001


def _prepared_gate(monkeypatch):
    monkeypatch.setattr(
        codevideo_render, "probe_render",
        lambda: {"configured": True, "reason": "test browser"})


def test_missing_entrypoint_blocks_before_browser(tmp_path, monkeypatch):
    s = Settings(data_dir=tmp_path / "workspace")
    sha, store = _install_module(s, "prj_hybrid", tmp_path)
    _prepared_gate(monkeypatch)
    project = _project(f"sha256:{sha}")
    project.track("V2").clips[0].vcm.entrypoint = "not_there"
    with pytest.raises(DomainError) as exc:
        codevideo_render.prepare_codevideo_project(
            s, project, {}, {}, trust_store=store)
    assert exc.value.payload["code"] == "VCM_ENTRYPOINT_MISSING"
    assert "not_there" in exc.value.payload["message"]


def test_required_manifest_slot_without_binding_blocks(
        tmp_path, monkeypatch):
    s = Settings(data_dir=tmp_path / "workspace")
    manifest = _manifest()
    manifest["media_bindings"] = [
        {"name": "product_video", "type": "video_slot", "required": True}]
    sha, store = _install_variant(s, "prj_hybrid", tmp_path, manifest, "media")
    _prepared_gate(monkeypatch)
    with pytest.raises(DomainError) as exc:
        codevideo_render.prepare_codevideo_project(
            s, _project(f"sha256:{sha}"), {}, {}, trust_store=store)
    assert exc.value.payload["code"] == "MISSING_BINDING"
    assert "product_video" in exc.value.payload["message"]


def test_premultiplied_alpha_is_normalized_and_non_srgb_rejected(tmp_path, monkeypatch):
    s = Settings(data_dir=tmp_path / "workspace", allowed_roots=(tmp_path.resolve(),))
    manifest = _manifest()
    manifest["canvas"]["alpha_mode"] = "premultiplied"
    sha, store = _install_variant(s, "prj_hybrid", tmp_path, manifest, "premul")
    _prepared_gate(monkeypatch)
    project = _project(f"sha256:{sha}")
    project.track("V2").clips[0].duration_frames = 1

    # Premultiplied sRGB is accepted and normalized to straight RGBA via from_premultiplied.
    import io
    from PIL import Image

    class _FakeExec:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            pass

        def close(self):
            pass

        def render(self, frame, props=None, media=None):
            buf = io.BytesIO()
            # 50% translucent red stored premultiplied: (128, 0, 0, 128)
            Image.new("RGBA", CANVAS, (128, 0, 0, 128)).save(buf, format="PNG")
            return type("R", (), {"png": buf.getvalue()})()

    captured: list[bytes] = []

    def _fake_encode(settings, frame_dir, pattern, num, den, out, timeout=600):
        captured.append((frame_dir / "frame_000000.png").read_bytes())
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"qtrle-stub")
        return out

    monkeypatch.setattr(codevideo_render, "BrowserExecutor", _FakeExec)
    monkeypatch.setattr(ffmpeg_backend, "encode_alpha_png_sequence", _fake_encode)
    prepared, out_assets, out_meta, _ = codevideo_render.prepare_codevideo_project(
        s, project, {}, {}, trust_store=store)
    assert out_meta[prepared.track("V2").clips[0].asset_id]["alpha"] is True
    assert len(captured) == 1
    with Image.open(io.BytesIO(captured[0])) as norm_img:
        r, g, b, a = norm_img.convert("RGBA").getpixel((0, 0))
        assert (r, g, b, a) == (255, 0, 0, 128)

    # Non-sRGB canvas still raises UNSUPPORTED.
    bad_space = _manifest()
    bad_space["canvas"]["color_space"] = "rec709"
    bad_sha, bad_store = _install_variant(s, "prj_hybrid", tmp_path, bad_space, "rec709")
    with pytest.raises(DomainError) as exc:
        codevideo_render.prepare_codevideo_project(
            s, _project(f"sha256:{bad_sha}"), {}, {}, trust_store=bad_store)
    assert exc.value.payload["code"] == "UNSUPPORTED"
    assert "rec709" in exc.value.payload["message"]


def test_clip_longer_than_module_is_a_frame_range_error(tmp_path, monkeypatch):
    s = Settings(data_dir=tmp_path / "workspace")
    sha, store = _install_module(s, "prj_hybrid", tmp_path)
    _prepared_gate(monkeypatch)
    project = _project(f"sha256:{sha}")
    project.track("V2").clips[0].duration_frames = DURATION + 1
    with pytest.raises(DomainError) as exc:
        codevideo_render.prepare_codevideo_project(
            s, project, {}, {}, trust_store=store)
    assert exc.value.payload["code"] == "VCM_FRAME_RANGE"
    assert "duration_frames" in exc.value.payload["details"]


def test_verified_copy_rejects_changed_bytes(tmp_path):
    from vidcraft.codevideo.package import copy_verified_package

    src = tmp_path / "tiny"
    src.mkdir()
    (src / "manifest.json").write_text(
        json.dumps(_manifest()), encoding="utf-8")
    (src / "index.html").write_text(HTML, encoding="utf-8")
    package = tmp_path / "tiny.vcm"
    build_package(src, package)
    sha = inspect_package(package)["sha256"]

    first = tmp_path / "first.vcm"
    copy_verified_package(package, first, sha)
    assert first.read_bytes() == package.read_bytes()

    tampered = bytearray(package.read_bytes())
    tampered[-1] ^= 0xFF
    package.write_bytes(bytes(tampered))
    with pytest.raises(DomainError) as exc:
        copy_verified_package(package, tmp_path / "second.vcm", sha)
    assert exc.value.payload["code"] == "VCM_UNTRUSTED"
    assert exc.value.payload["details"]["reason"] == "package_changed_after_inspection"


class _Trust:
    def __init__(self, trusted: bool) -> None:
        self.trusted = trusted

    def is_trusted(self, _sha256: str) -> bool:
        return self.trusted


def test_preflight_trust_browser_gate(tmp_path, monkeypatch):
    s = Settings(data_dir=tmp_path / "workspace", allowed_roots=(tmp_path.resolve(),))
    project = _project("sha256:" + "a" * 64)
    base_file = tmp_path / "base.mp4"
    base_file.write_bytes(b"mp4-stub")
    assets = {"base": str(base_file)}
    meta = {"base": {"kind": "video"}}

    monkeypatch.setattr(QA, "probe_render", lambda: {
        "configured": True, "reason": "test browser"})
    ok = QA.preflight(project, assets, meta, s, trust_store=_Trust(True))
    assert ok["ok"] is True

    # Binding on an unresolvable/missing module reports VCM_MODULE_MISSING.
    bound = _project("sha256:" + "a" * 64, bindings={"product_video": "base"})
    missing_mod = QA.preflight(bound, assets, meta, s, trust_store=_Trust(True))
    assert missing_mod["ok"] is False
    assert any(b.startswith("VCM_MODULE_MISSING") for b in missing_mod["blocks"])

    # Valid H2 video_slot binding passes preflight; unknown port returns PORT_MISMATCH.
    manifest = _manifest()
    manifest["media_bindings"] = [{"name": "product_video", "type": "video_slot", "required": True}]
    slot_sha, slot_store = _install_variant(s, "prj_hybrid", tmp_path, manifest, "h2_slot")
    ok_h2 = QA.preflight(
        _project(f"sha256:{slot_sha}", bindings={"product_video": "base"}),
        assets, meta, s, trust_store=slot_store,
    )
    assert ok_h2["ok"] is True, ok_h2
    bad_port = QA.preflight(
        _project(f"sha256:{slot_sha}", bindings={"wrong_port": "base"}),
        assets, meta, s, trust_store=slot_store,
    )
    assert bad_port["ok"] is False
    assert any(b.startswith("PORT_MISMATCH") and "wrong_port" in b for b in bad_port["blocks"])

    untrusted = QA.preflight(project, assets, meta, s, trust_store=_Trust(False))
    assert untrusted["ok"] is False
    assert any(b.startswith("VCM_UNTRUSTED") for b in untrusted["blocks"])

    monkeypatch.setattr(QA, "probe_render", lambda: {
        "configured": False, "reason": "chromium missing"})
    missing = QA.preflight(project, assets, meta, s, trust_store=_Trust(True))
    assert missing["ok"] is False
    assert any(b.startswith("NEEDS_EXTRA") and "chromium missing" in b
               for b in missing["blocks"])


def test_preflight_warns_when_vcm_sits_on_a_video_track(tmp_path, monkeypatch):
    s = Settings(data_dir=tmp_path / "workspace")
    project = _project("sha256:" + "a" * 64)
    moving = project.track("V2").clips.pop()
    moving.track_id = "V1"
    project.track("V1").clips = [moving]
    assets = {"base": str(tmp_path / "base.mp4")}
    meta = {"base": {"kind": "video"}}

    monkeypatch.setattr(QA, "probe_render", lambda: {
        "configured": True, "reason": "test browser"})
    result = QA.preflight(project, assets, meta, s, trust_store=_Trust(True))

    assert result["ok"] is True
    assert any(w.startswith("VCM_ON_VIDEO_TRACK") for w in result["warns"])


def test_preflight_blocks_clip_features_the_overlay_path_ignores(
        tmp_path, monkeypatch):
    s = Settings(data_dir=tmp_path / "workspace")
    project = _project("sha256:" + "a" * 64)
    clip = project.track("V2").clips[0]
    clip.speed = 2.0
    clip.effects = [EffectInstance(id="look.saturation",
                                   params={"saturation": 1.2})]
    clip.masks = [{"id": "track_1", "shape": "rect"}]
    clip.fade_in_frames = 3
    clip.transform = {"blend": "screen", "rotation_deg": 12}
    clip.eq = {"low": -2.0}
    clip.motion = {"brightness": [{"frame": 0, "value": -0.1},
                                  {"frame": 30, "value": 0.1}]}
    assets = {"base": str(tmp_path / "base.mp4")}
    meta = {"base": {"kind": "video"}}

    monkeypatch.setattr(QA, "probe_render", lambda: {
        "configured": True, "reason": "test browser"})
    result = QA.preflight(project, assets, meta, s, trust_store=_Trust(True))

    assert result["ok"] is False
    block = next(b for b in result["blocks"] if b.startswith("UNSUPPORTED"))
    for needle in ("speed 2", "look.saturation", "tracked mask", "fade in/out",
                   "clip EQ", "grade motion (brightness)",
                   "blend mode 'screen'", "transform rotation_deg"):
        assert needle in block


_png_io = io.BytesIO()
Image.new("RGBA", (16, 16), (10, 20, 30, 128)).save(_png_io, format="PNG")
_PNG_BYTES = _png_io.getvalue()


def test_long_render_failure_scales_budget_closes_browser_and_cleans_staging(
        tmp_path, monkeypatch):
    """Phase 6.5B: a long clip gets a scaled budget; mid-loop failure still
    closes the executor and leaves no staging directory behind (no browser
    launch: the fake executor fails deterministically on frame 1)."""
    from types import SimpleNamespace

    from vidcraft.render.browser_executor import SandboxProfile

    s = Settings(
        data_dir=tmp_path / "workspace",
        allowed_roots=(tmp_path.resolve(),),
    )
    manifest = _manifest()
    manifest["canvas"]["duration_frames"] = 900
    sha, store = _install_variant(s, "prj_hybrid", tmp_path, manifest, "long900")
    _prepared_gate(monkeypatch)
    profile = SandboxProfile(helper="bwrap", policy="ISOLATION_BEST_EFFORT")

    info = {
        "policy": "ISOLATION_BEST_EFFORT",
        "enforced": True,
        "helper": "bwrap",
        "limits": "prlimit",
    }

    def fake_isolation(settings_arg, sandbox_arg):
        return (sandbox_arg or profile), info

    seen = {"closed": 0}

    class _FakeExecutor:
        def __init__(self, composition, entry, **kwargs):
            seen["sandbox"] = kwargs["sandbox"]
            seen["closed"] = 0

        def start(self):
            seen["started"] = True

        def render(self, frame, props=None, media=None):
            if frame == 0:
                return SimpleNamespace(png=_PNG_BYTES)
            raise err("BROWSER_RENDER_FAILED", "fake mid-loop failure",
                      location={"frame": frame})

        def close(self):
            seen["closed"] += 1

    monkeypatch.setattr(codevideo_render, "_resolve_isolation", fake_isolation)
    monkeypatch.setattr(codevideo_render, "BrowserExecutor", _FakeExecutor)
    project = _project(f"sha256:{sha}")
    project.canvas.width = 1920
    project.canvas.height = 1080
    for track in project.tracks:
        for clip in track.clips:
            clip.duration_frames = 900
            clip.src_out = 900
    with pytest.raises(DomainError) as exc:
        codevideo_render.prepare_codevideo_project(
            s, project, {}, {}, trust_store=store)
    assert exc.value.payload["code"] == "BROWSER_RENDER_FAILED"
    assert seen["started"] is True
    assert seen["closed"] == 1
    passed = seen["sandbox"]
    assert passed.cpu_sec == 675
    assert passed.wall_seconds == 900
    assert passed.memory_mb == profile.memory_mb
    assert passed.no_net is True
    assert not list((s.data_dir).rglob(".overlay-*"))

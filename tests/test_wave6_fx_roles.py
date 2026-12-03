"""W6-02 H3: user-authored VCM `effect`/`transition` roles in the timeline path.

`src/vidcraft/render/codevideo_render.py` maps VCM roles to executors;
`effect`/`transition` run through the H3 frame-input pipeline (managed
Chromium frame loop over host-decoded RGBA, opaque H.264 out) instead of
being rejected. `src/vidcraft/render/vcm_frame_fx.py` stages one RGBA frame
(effect) or two plus a progress value (transition) as data URIs under the
strict `window.VidCraftFx.render(progress)` contract.

Browser runs are skipped when Playwright's managed Chromium is not
configured; trust/module/binding/contract gates stay pure and run everywhere.
Real renders use real lavfi footage and real Chromium only — no fake frames.

Evidence collected here (browser leg):
* effect output is opaque H.264/yuv420p with exactly `duration` decodable
  frames; frame 0 ~= input (progress 0 veil), the last frame carries the
  progress-1 veil (mean abs diff > 40).
* transition frame 0 ~= A, last frame ~= B (tolerance 12), midpoint differs
  from both (> 40).
* second prepare is a pure file-cache hit (frame renderer patched to raise).
* cache-clear + re-render is byte-identical (single-threaded x264).
* rebinding/prop edits change the cache key; src_in offsets the input.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from types import SimpleNamespace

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
from vidcraft.render.vcm_frame_fx import clear_frame_fx_cache
from vidcraft.settings import Settings

HAS_BROWSER = bool(probe_render().get("configured"))
HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
needs_browser = pytest.mark.skipif(
    not (HAS_BROWSER and HAS_FFMPEG),
    reason="needs Playwright Chromium and ffmpeg")
needs_ffmpeg = pytest.mark.skipif(
    not HAS_FFMPEG, reason="ffmpeg/ffprobe not installed")

CANVAS = (160, 120)
DURATION = 6
EFFECT_MODULE_ID = "org.example.fx.effect"
TRANSITION_MODULE_ID = "org.example.fx.transition"
EFFECT_ENTRYPOINT = "fx"
TRANSITION_ENTRYPOINT = "mix"

#: Progress-driven red veil: progress 0 is a no-op over input A, progress 1
#: paints a strength-scaled half veil. Reads `window.__VCM_PROPS__.strength`.
EFFECT_HTML = """<!doctype html>
<html>
<head><meta charset="utf-8"></head>
<body>
<script>
window.VidCraftFx = {
  render: function (progress) {
    var canvas = document.getElementById("vc-fx");
    var ctx = canvas.getContext("2d");
    var img = document.querySelector('[data-vc-slot="a"]');
    var W = canvas.width, H = canvas.height;
    var params = window.__VCM_PROPS__ || {};
    var strength = (typeof params.strength === "number") ? params.strength : 1;
    var p = Math.min(1, Math.max(0, progress));
    ctx.clearRect(0, 0, W, H);
    ctx.drawImage(img, 0, 0, W, H);
    ctx.fillStyle = "rgba(255,0,0," + (p * strength * 0.5).toFixed(4) + ")";
    ctx.fillRect(0, 0, W, H);
    return 0;
  }
};
</script>
</body>
</html>
"""

#: Two-input wipe: progress 0 shows A fully, progress 1 shows B fully.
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

#: Endpoint equivalence (progress 0 ~= A, 1 ~= B), mean abs per channel.
ENDPOINT_TOL = 12.0
#: Minimum change for an output to count as "different".
DIFFER_TOL = 40.0


def _manifest(module_id: str, entrypoint: str, role: str,
              inputs: list[dict]) -> dict:
    return {
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": module_id,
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
            "id": entrypoint,
            "role": role,
            "entry": "index.html",
            "input_ports": inputs,
            "output_ports": [{"name": "rgba", "type": "video_frame"}],
        }],
        "media_bindings": [],
        "dependencies": [],
        "assets": [],
        "capabilities": ["frame-input"],
        "license": "Apache-2.0",
    }


def _effect_manifest() -> dict:
    return _manifest(EFFECT_MODULE_ID, EFFECT_ENTRYPOINT, "effect", [
        {"name": "src", "type": "video_frame", "required": True},
        {"name": "strength", "type": "scalar", "required": True},
    ])


def _transition_manifest() -> dict:
    return _manifest(TRANSITION_MODULE_ID, TRANSITION_ENTRYPOINT,
                     "transition", [
                         {"name": "a_frame", "type": "video_frame",
                          "required": True},
                         {"name": "b_frame", "type": "video_frame",
                          "required": True},
                     ])


def _settings(tmp_path) -> Settings:
    return Settings(data_dir=tmp_path / "ws")


def _install(s: Settings, project_id: str, tmp_path, name: str,
             manifest: dict, html: str) -> tuple[str, TrustStore]:
    src = tmp_path / f"mod_{name}"
    src.mkdir(parents=True)
    (src / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    (src / "index.html").write_text(html, encoding="utf-8")
    modules = s.project_dir(project_id) / ".vidcraft" / "modules"
    modules.mkdir(parents=True, exist_ok=True)
    package = modules / f"{name}.vcm"
    build_package(src, package)
    sha = inspect_package(package)["sha256"]
    store = TrustStore(tmp_path / f"trust_{name}.json")
    store.approve(sha, level="local", package_id=manifest["id"])
    return f"sha256:{sha}", store


def _project(module_id: str, module_hash: str, entrypoint: str, *,
             bindings: dict, props: dict | None = None,
             duration: int = DURATION, src_in: int = 0,
             canvas: tuple[int, int] = CANVAS,
             transitions: list | None = None,
             local_offset: int = 0) -> Project:
    vcm = VcmRef(
        module_id=module_id,
        module_hash=module_hash,
        entrypoint=entrypoint,
        props=dict(props or {}),
        bindings=dict(bindings),
        local_offset_frames=local_offset,
    )
    return Project(
        project_id="prj_fx",
        timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=canvas[0], height=canvas[1]),
        tracks=[Track(id="V1", type="video", clips=[
            Clip(id="fx", asset_id="", track_id="V1",
                 start_frame=0, duration_frames=duration,
                 src_in=src_in, src_out=src_in + duration, vcm=vcm),
        ])],
        transitions=list(transitions or []),
    )


def _solid(s: Settings, path, color: str, frames: int = 30) -> None:
    subprocess.run(
        [s.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i",
         f"color=c={color}:s={CANVAS[0]}x{CANVAS[1]}:r=30:d={frames / 30}",
         "-frames:v", str(frames),
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
         str(path)],
        capture_output=True, text=True, timeout=120, shell=False, check=True)


def _red_then_blue(path) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error",
         "-f", "lavfi", "-i", f"color=c=red:s={CANVAS[0]}x{CANVAS[1]}:d=1:r=30",
         "-f", "lavfi", "-i", f"color=c=blue:s={CANVAS[0]}x{CANVAS[1]}:d=1:r=30",
         "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0",
         "-pix_fmt", "yuv420p", str(path)],
        check=True, timeout=120)


def _video_meta(kind: str = "video") -> dict:
    return {"kind": kind, "fps_num": 30, "fps_den": 1}


def _prepared_gate(monkeypatch) -> None:
    monkeypatch.setattr(
        codevideo_render, "probe_render",
        lambda: {"configured": True, "reason": "test browser"})


def _read_all_frames(path) -> list:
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
    return float(np.abs(a.astype(np.int16)
                        - b.astype(np.int16)).mean())


def _solid_bgr(color: str):
    return np.full((CANVAS[1], CANVAS[0], 3),
                   {"red": (0, 0, 255), "blue": (255, 0, 0),
                    "green": (0, 255, 0)}[color], dtype=np.uint8)


def _probe_stream(s: Settings, path) -> dict:
    proc = subprocess.run(
        [s.ffprobe_bin, "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=codec_name,pix_fmt,width,height",
         "-of", "json", str(path)],
        capture_output=True, text=True, timeout=30, shell=False, check=True)
    return json.loads(proc.stdout)["streams"][0]


# ------------------------------------------------------- capability/contract


def test_capability_advertises_frame_fx_with_binding_requirements():
    for role, need in (("effect", "one bound video_frame"),
                       ("transition", "two bound video_frame")):
        capability = codevideo_render.role_capability(role)
        assert capability["advertised"] is True
        assert capability["executor"] == "frame-fx"
        assert need in capability["reason"]
    transition = codevideo_render.role_capability("transition")
    assert "auto-bind" in transition["reason"] or "auto-bound" in transition["reason"]
    assert "effect" in codevideo_render.supported_roles()
    assert "transition" in codevideo_render.supported_roles()
    unknown = codevideo_render.role_capability("hologram")
    assert unknown == {"role": "hologram", "advertised": False,
                       "executor": None, "reason": unknown["reason"]}


def _namespace(role: str, inputs) -> tuple:
    manifest = SimpleNamespace(
        canvas=SimpleNamespace(alpha_mode="straight", color_space="srgb"))
    entrypoint = SimpleNamespace(
        id="ep", role=role, entry="index.html", input_ports=list(inputs),
        output_ports=[SimpleNamespace(name="rgba", type="video_frame")])
    return manifest, entrypoint


def _frame_port(name: str, kind: str = "video_frame",
                required: bool = True) -> SimpleNamespace:
    return SimpleNamespace(name=name, type=kind, required=required)


def test_contract_enforces_frame_port_arity() -> None:
    # effect: exactly one required frame input.
    for bad in ([], [_frame_port("a"), _frame_port("b")],
                [_frame_port("a"), _frame_port("b"), _frame_port("c")]):
        manifest, entrypoint = _namespace("effect", bad)
        with pytest.raises(DomainError) as exc:
            codevideo_render.validate_entrypoint_contract(
                manifest, entrypoint, clip_id="c1")
        assert exc.value.payload["code"] == "UNSUPPORTED"
    manifest, entrypoint = _namespace("effect", [_frame_port("src")])
    codevideo_render.validate_entrypoint_contract(
        manifest, entrypoint, clip_id="c1")
    # frame_sequence counts as a frame port; optional ports do not count.
    manifest, entrypoint = _namespace(
        "effect", [_frame_port("seq", kind="frame_sequence"),
                   _frame_port("maybe", required=False)])
    codevideo_render.validate_entrypoint_contract(
        manifest, entrypoint, clip_id="c1")

    # transition: exactly two required frame inputs.
    manifest, entrypoint = _namespace("transition", [_frame_port("a_frame")])
    with pytest.raises(DomainError) as exc:
        codevideo_render.validate_entrypoint_contract(
            manifest, entrypoint, clip_id="c1")
    assert exc.value.payload["code"] == "UNSUPPORTED"
    manifest, entrypoint = _namespace(
        "transition", [_frame_port("a_frame"), _frame_port("b_frame")])
    codevideo_render.validate_entrypoint_contract(
        manifest, entrypoint, clip_id="c1")


def test_contract_rejects_bad_canvas_and_output_for_fx_roles() -> None:
    for role, inputs in (("effect", [_frame_port("src")]),
                         ("transition", [_frame_port("a"), _frame_port("b")])):
        bad_canvas = SimpleNamespace(
            canvas=SimpleNamespace(alpha_mode="premultiplied",
                                   color_space="srgb"))
        _, entrypoint = _namespace(role, inputs)
        with pytest.raises(DomainError) as exc:
            codevideo_render.validate_entrypoint_contract(
                bad_canvas, entrypoint, clip_id="c1")
        assert exc.value.payload["code"] == "UNSUPPORTED"
        bad_space = SimpleNamespace(
            canvas=SimpleNamespace(alpha_mode="straight",
                                   color_space="rec709"))
        with pytest.raises(DomainError) as exc:
            codevideo_render.validate_entrypoint_contract(
                bad_space, entrypoint, clip_id="c1")
        assert exc.value.payload["code"] == "UNSUPPORTED"
        manifest, _ = _namespace(role, inputs)
        no_output = SimpleNamespace(
            id="ep", role=role, entry="index.html", input_ports=inputs,
            output_ports=[SimpleNamespace(name="level", type="scalar")])
        with pytest.raises(DomainError) as exc:
            codevideo_render.validate_entrypoint_contract(
                manifest, no_output, clip_id="c1")
        assert exc.value.payload["code"] == "UNSUPPORTED"


def test_required_frame_ports_keep_manifest_order() -> None:
    ports = [_frame_port("z_last"), _frame_port("a_first")]
    _, entrypoint = _namespace("transition", ports)
    assert codevideo_render._required_frame_ports(entrypoint) == [
        "z_last", "a_first"]
    optional = [_frame_port("maybe", required=False),
                _frame_port("req")]
    _, entrypoint = _namespace("effect", optional)
    assert codevideo_render._required_frame_ports(entrypoint) == ["req"]


def test_fx_progress_rule() -> None:
    assert codevideo_render._fx_progress(0, 1) == 0.0
    assert codevideo_render._fx_progress(0, 4) == 0.0
    assert codevideo_render._fx_progress(3, 4) == 1.0
    assert codevideo_render._fx_progress(1, 4) == pytest.approx(1 / 3)
    assert codevideo_render._fx_progress(2, 4) == pytest.approx(2 / 3)


# ------------------------------------------------------- offline prepare gate


def test_missing_binding_is_unsupported(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    sha, store = _install(s, "prj_fx", tmp_path, "fxmiss",
                          _effect_manifest(), EFFECT_HTML)
    _prepared_gate(monkeypatch)
    project = _project(EFFECT_MODULE_ID, sha, EFFECT_ENTRYPOINT,
                       bindings={}, props={"strength": 0.75})
    with pytest.raises(DomainError) as exc:
        codevideo_render.prepare_codevideo_project(
            s, project, {}, {"vid": _video_meta()}, trust_store=store)
    assert exc.value.payload["code"] == "UNSUPPORTED"
    assert "missing" in exc.value.payload["message"]

    tsha, tstore = _install(s, "prj_fx", tmp_path, "mixmiss",
                            _transition_manifest(), TRANSITION_HTML)
    half = _project(TRANSITION_MODULE_ID, tsha, TRANSITION_ENTRYPOINT,
                    bindings={"a_frame": "a"})
    with pytest.raises(DomainError) as exc2:
        codevideo_render.prepare_codevideo_project(
            s, half, {}, {}, trust_store=tstore)
    assert exc2.value.payload["code"] == "UNSUPPORTED"


def test_extra_binding_is_unsupported(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    sha, store = _install(s, "prj_fx", tmp_path, "fxextra",
                          _effect_manifest(), EFFECT_HTML)
    _prepared_gate(monkeypatch)
    project = _project(EFFECT_MODULE_ID, sha, EFFECT_ENTRYPOINT,
                       bindings={"src": "vid", "zzz": "vid"},
                       props={"strength": 0.75})
    with pytest.raises(DomainError) as exc:
        codevideo_render.prepare_codevideo_project(
            s, project, {}, {"vid": _video_meta()}, trust_store=store)
    assert exc.value.payload["code"] == "UNSUPPORTED"
    assert "extra" in exc.value.payload["message"]


def test_declared_media_slots_are_unsupported(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    manifest = _effect_manifest()
    manifest["media_bindings"] = [{
        "name": "logo", "type": "image_slot", "required": False,
        "source": "project_asset_id", "render_mode": "host_composite"}]
    sha, store = _install(s, "prj_fx", tmp_path, "fxslot",
                          manifest, EFFECT_HTML)
    _prepared_gate(monkeypatch)
    project = _project(EFFECT_MODULE_ID, sha, EFFECT_ENTRYPOINT,
                       bindings={"src": "vid"}, props={"strength": 0.75})
    with pytest.raises(DomainError) as exc:
        codevideo_render.prepare_codevideo_project(
            s, project, {}, {"vid": _video_meta()}, trust_store=store)
    assert exc.value.payload["code"] == "UNSUPPORTED"
    assert "logo" in exc.value.payload["message"]


def test_timeline_crossfade_is_unsupported_followup(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    sha, store = _install(s, "prj_fx", tmp_path, "mixcross",
                          _transition_manifest(), TRANSITION_HTML)
    _prepared_gate(monkeypatch)
    overlap = Transition(id="x", left_clip_id="fx", right_clip_id="other",
                         duration_frames=3)
    project = _project(TRANSITION_MODULE_ID, sha, TRANSITION_ENTRYPOINT,
                       bindings={"a_frame": "a", "b_frame": "b"},
                       transitions=[overlap])
    with pytest.raises(DomainError) as exc:
        codevideo_render.prepare_codevideo_project(
            s, project, {}, {}, trust_store=store)
    assert exc.value.payload["code"] == "UNSUPPORTED"
    assert "side" in exc.value.payload["message"]
    assert "x" in exc.value.payload["message"]


def test_nonzero_local_offset_is_unsupported(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    sha, store = _install(s, "prj_fx", tmp_path, "fxoff",
                          _effect_manifest(), EFFECT_HTML)
    _prepared_gate(monkeypatch)
    project = _project(EFFECT_MODULE_ID, sha, EFFECT_ENTRYPOINT,
                       bindings={"src": "vid"}, props={"strength": 0.75},
                       local_offset=2)
    with pytest.raises(DomainError) as exc:
        codevideo_render.prepare_codevideo_project(
            s, project, {}, {"vid": _video_meta()}, trust_store=store)
    assert exc.value.payload["code"] == "UNSUPPORTED"
    assert "local_offset_frames" in exc.value.payload["message"]


def test_missing_data_prop_is_port_mismatch(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    sha, store = _install(s, "prj_fx", tmp_path, "fxprop",
                          _effect_manifest(), EFFECT_HTML)
    _prepared_gate(monkeypatch)
    project = _project(EFFECT_MODULE_ID, sha, EFFECT_ENTRYPOINT,
                       bindings={"src": "vid"}, props={})
    with pytest.raises(DomainError) as exc:
        codevideo_render.prepare_codevideo_project(
            s, project, {}, {"vid": _video_meta()}, trust_store=store)
    assert exc.value.payload["code"] == "PORT_MISMATCH"
    assert "strength" in exc.value.payload["message"]


def test_untrusted_module_blocked(tmp_path):
    s = _settings(tmp_path)
    sha, _store = _install(s, "prj_fx", tmp_path, "fxuntrusted",
                           _effect_manifest(), EFFECT_HTML)
    empty = TrustStore(tmp_path / "empty_trust.json")
    project = _project(EFFECT_MODULE_ID, sha, EFFECT_ENTRYPOINT,
                       bindings={"src": "vid"}, props={"strength": 0.75})
    with pytest.raises(DomainError) as exc:
        codevideo_render.prepare_codevideo_project(
            s, project, {}, {}, trust_store=empty)
    assert exc.value.payload["code"] == "VCM_UNTRUSTED"


def test_missing_asset_is_media_error(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    sha, store = _install(s, "prj_fx", tmp_path, "fxmedia",
                          _effect_manifest(), EFFECT_HTML)
    _prepared_gate(monkeypatch)
    project = _project(EFFECT_MODULE_ID, sha, EFFECT_ENTRYPOINT,
                       bindings={"src": "ghost"}, props={"strength": 0.75})
    with pytest.raises(DomainError) as exc:
        codevideo_render.prepare_codevideo_project(
            s, project, {}, {}, trust_store=store)
    assert exc.value.payload["code"] == "MEDIA"
    assert "ghost" in exc.value.payload["message"]


def test_odd_canvas_is_unsupported(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    sha, store = _install(s, "prj_fx", tmp_path, "fxodd",
                          _effect_manifest(), EFFECT_HTML)
    _prepared_gate(monkeypatch)
    project = _project(EFFECT_MODULE_ID, sha, EFFECT_ENTRYPOINT,
                       bindings={"src": "vid"}, props={"strength": 0.75},
                       canvas=(161, 120))
    with pytest.raises(DomainError) as exc:
        codevideo_render.prepare_codevideo_project(
            s, project, {}, {"vid": _video_meta()}, trust_store=store)
    assert exc.value.payload["code"] == "UNSUPPORTED"
    assert "yuv420p" in exc.value.payload["message"]


# ------------------------------------------------- author source / cache units


def test_read_author_js_extracts_inline_scripts_in_order(tmp_path):
    comp = tmp_path / "comp"
    comp.mkdir()
    html = ("<!doctype html><html><head>"
            '<script src="vendor.js"></script>'
            "<script>var a = 1;</script>"
            "<script>\nwindow.VidCraftFx = { render: function (p) {"
            " return 0; } };\n</script>"
            "</head><body></body></html>")
    (comp / "index.html").write_bytes(html.encode("utf-8"))
    author_js, source_sha = codevideo_render._read_author_js(
        comp, "index.html", clip_id="c1")
    assert author_js == ("var a = 1;\n;\nwindow.VidCraftFx = { render: "
                         "function (p) { return 0; } };")
    assert "vendor" not in author_js
    assert source_sha == hashlib.sha256(
        html.encode("utf-8")).hexdigest()

    (comp / "fx.js").write_text("window.VidCraftFx = {};", encoding="utf-8")
    raw_js, _ = codevideo_render._read_author_js(comp, "fx.js", clip_id="c1")
    assert raw_js == "window.VidCraftFx = {};"

    with pytest.raises(DomainError) as exc:
        codevideo_render._read_author_js(comp, "missing.html", clip_id="c1")
    assert exc.value.payload["code"] == "VCM_ENTRYPOINT_MISSING"
    with pytest.raises(DomainError) as exc2:
        codevideo_render._read_author_js(comp, "../evil.html", clip_id="c1")
    assert exc2.value.payload["code"] == "BROWSER_LOAD_FAILED"

    (comp / "empty.html").write_text(
        '<html><head><script src="a.js"></script></head></html>',
        encoding="utf-8")
    with pytest.raises(DomainError) as exc3:
        codevideo_render._read_author_js(comp, "empty.html", clip_id="c1")
    assert exc3.value.payload["code"] == "UNSUPPORTED"


def test_fx_cache_key_commits_to_all_inputs():
    from fractions import Fraction

    base = dict(module_hash="a" * 64, entry="index.html",
                entrypoint="fx", props={"strength": 0.75},
                media_digest={"src": "b" * 64}, duration=6, src_in=0,
                width=160, height=120, project_fps=Fraction(30, 1),
                author_sha256="c" * 64)
    key = codevideo_render._fx_cache_key(**base)
    assert key == codevideo_render._fx_cache_key(**base)
    variants = [
        {**base, "props": {"strength": 0.25}},
        {**base, "media_digest": {"src": "d" * 64}},
        {**base, "src_in": 30},
        {**base, "duration": 5},
        {**base, "author_sha256": "e" * 64},
        {**base, "width": 320},
        {**base, "module_hash": "f" * 64},
    ]
    for variant in variants:
        assert codevideo_render._fx_cache_key(**variant) != key


def test_fit_rgba_passthrough_resize_and_garbage():
    image = Image.new("RGB", (160, 120), (0, 0, 255))
    import io as _io
    buf = _io.BytesIO()
    image.save(buf, format="PNG")
    png = buf.getvalue()
    rgba = codevideo_render._fit_rgba(png, 160, 120)
    assert len(rgba) == 160 * 120 * 4
    assert rgba[0:3] == bytes((0, 0, 255))

    small = Image.new("RGB", (8, 4), (255, 0, 0))
    buf = _io.BytesIO()
    small.save(buf, format="PNG")
    fitted = codevideo_render._fit_rgba(buf.getvalue(), 160, 120)
    assert len(fitted) == 160 * 120 * 4
    assert fitted[0:3] == bytes((255, 0, 0))

    with pytest.raises(DomainError) as exc:
        codevideo_render._fit_rgba(b"definitely not a png", 160, 120)
    assert exc.value.payload["code"] == "MEDIA"


@needs_ffmpeg
def test_encode_opaque_png_sequence_decodes(tmp_path):
    s = _settings(tmp_path)
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()
    for index, color in enumerate(((255, 0, 0), (0, 0, 255))):
        Image.new("RGB", (160, 120), color).save(
            frames_dir / f"frame_{index:06d}.png")
    out = codevideo_render._encode_opaque_png_sequence(
        s, frames_dir, "frame_%06d.png", 30, 1, tmp_path / "fx.mp4")
    stream = _probe_stream(s, out)
    assert stream["codec_name"] == "h264"
    assert stream["pix_fmt"] == "yuv420p"
    decoded = _read_all_frames(out)
    assert len(decoded) == 2
    assert _mean_abs_diff(decoded[0], _solid_bgr("red")) < ENDPOINT_TOL
    assert _mean_abs_diff(decoded[1], _solid_bgr("blue")) < ENDPOINT_TOL

    odd_dir = tmp_path / "odd"
    odd_dir.mkdir()
    Image.new("RGB", (161, 120), (0, 255, 0)).save(odd_dir / "frame_000000.png")
    with pytest.raises(DomainError) as exc:
        codevideo_render._encode_opaque_png_sequence(
            s, odd_dir, "frame_%06d.png", 30, 1, tmp_path / "odd.mp4")
    assert exc.value.payload["code"] == "MEDIA"


# ------------------------------------------------------- browser end-to-end


@needs_browser
def test_effect_prepares_opaque_h264_with_progress_veil(tmp_path):
    s = _settings(tmp_path)
    sha, store = _install(s, "prj_fx", tmp_path, "fxe2e",
                          _effect_manifest(), EFFECT_HTML)
    blue = tmp_path / "blue.mp4"
    _solid(s, blue, "blue", frames=DURATION)
    project = _project(EFFECT_MODULE_ID, sha, EFFECT_ENTRYPOINT,
                       bindings={"src": "blue"}, props={"strength": 0.75})
    assets = {"blue": blue}
    meta = {"blue": _video_meta()}

    prepared, out_assets, out_meta, report = \
        codevideo_render.prepare_codevideo_project(
            s, project, assets, meta, trust_store=store)

    assert project.track("V1").clips[0].vcm is not None
    assert assets == {"blue": blue}
    clip = prepared.track("V1").clips[0]
    assert clip.vcm is None and clip.src_in == 0 and clip.src_out == DURATION
    assert report["rendered"] == 1 and report["cached"] == 0
    assert report["frames"] == DURATION

    fx = out_assets[clip.asset_id]
    assert fx.exists() and fx.suffix == ".mp4"
    assert out_meta[clip.asset_id] == {"kind": "video", "alpha": False,
                                       "vcm": True}
    stream = _probe_stream(s, fx)
    assert stream["codec_name"] == "h264"
    assert stream["pix_fmt"] == "yuv420p"
    assert (stream["width"], stream["height"]) == CANVAS

    decoded = _read_all_frames(fx)
    assert len(decoded) == DURATION
    assert _mean_abs_diff(decoded[0], _solid_bgr("blue")) < ENDPOINT_TOL
    assert _mean_abs_diff(decoded[-1], _solid_bgr("blue")) > DIFFER_TOL


@needs_browser
def test_transition_endpoints_and_midpoint(tmp_path):
    s = _settings(tmp_path)
    sha, store = _install(s, "prj_fx", tmp_path, "mixe2e",
                          _transition_manifest(), TRANSITION_HTML)
    red = tmp_path / "red.mp4"
    blue = tmp_path / "blue.mp4"
    _solid(s, red, "red", frames=DURATION)
    _solid(s, blue, "blue", frames=DURATION)
    project = _project(TRANSITION_MODULE_ID, sha, TRANSITION_ENTRYPOINT,
                       bindings={"a_frame": "red", "b_frame": "blue"})
    assets = {"red": red, "blue": blue}
    meta = {"red": _video_meta(), "blue": _video_meta()}

    prepared, out_assets, out_meta, report = \
        codevideo_render.prepare_codevideo_project(
            s, project, assets, meta, trust_store=store)

    assert report["rendered"] == 1
    clip = prepared.track("V1").clips[0]
    assert out_meta[clip.asset_id]["alpha"] is False
    decoded = _read_all_frames(out_assets[clip.asset_id])
    assert len(decoded) == DURATION
    assert _mean_abs_diff(decoded[0], _solid_bgr("red")) < ENDPOINT_TOL
    assert _mean_abs_diff(decoded[-1], _solid_bgr("blue")) < ENDPOINT_TOL
    mid = decoded[DURATION // 2]
    assert _mean_abs_diff(mid, _solid_bgr("red")) > DIFFER_TOL
    assert _mean_abs_diff(mid, _solid_bgr("blue")) > DIFFER_TOL


@needs_browser
def test_second_prepare_is_cache_hit_without_browser(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    sha, store = _install(s, "prj_fx", tmp_path, "fxhit",
                          _effect_manifest(), EFFECT_HTML)
    blue = tmp_path / "blue.mp4"
    _solid(s, blue, "blue", frames=DURATION)
    project = _project(EFFECT_MODULE_ID, sha, EFFECT_ENTRYPOINT,
                       bindings={"src": "blue"}, props={"strength": 0.75})
    assets = {"blue": blue}
    meta = {"blue": _video_meta()}

    prepared, out_assets, _, first = \
        codevideo_render.prepare_codevideo_project(
            s, project, assets, meta, trust_store=store)
    assert first["rendered"] == 1
    fx = out_assets[prepared.track("V1").clips[0].asset_id]
    before = fx.stat().st_mtime_ns

    def _no_browser(*args, **kwargs):
        raise AssertionError("cache hit must not render frames")

    monkeypatch.setattr(codevideo_render, "render_frame_effect", _no_browser)
    monkeypatch.setattr(codevideo_render, "render_frame_transition",
                        _no_browser)
    again, again_assets, again_meta, second = \
        codevideo_render.prepare_codevideo_project(
            s, project, assets, meta, trust_store=store)
    assert second["rendered"] == 0 and second["cached"] == 1
    assert second["cache_keys"] == first["cache_keys"]
    cached_clip = again.track("V1").clips[0]
    assert again_assets[cached_clip.asset_id] == fx
    assert again_assets[cached_clip.asset_id].stat().st_mtime_ns == before
    assert again_meta[cached_clip.asset_id]["alpha"] is False


@needs_browser
def test_frame_fx_rerender_is_byte_identical(tmp_path):
    s = _settings(tmp_path)
    sha, store = _install(s, "prj_fx", tmp_path, "fxdet",
                          _effect_manifest(), EFFECT_HTML)
    blue = tmp_path / "blue.mp4"
    _solid(s, blue, "blue", frames=DURATION)
    project = _project(EFFECT_MODULE_ID, sha, EFFECT_ENTRYPOINT,
                       bindings={"src": "blue"}, props={"strength": 0.75})
    assets = {"blue": blue}
    meta = {"blue": _video_meta()}

    prepared, out_assets, _, _ = codevideo_render.prepare_codevideo_project(
        s, project, assets, meta, trust_store=store)
    first = out_assets[prepared.track("V1").clips[0].asset_id].read_bytes()

    shutil.rmtree(s.shared_cache_dir / "render" / "vcm", ignore_errors=True)
    clear_frame_fx_cache()
    prepared2, out_assets2, _, _ = codevideo_render.prepare_codevideo_project(
        s, project, assets, meta, trust_store=store)
    second = out_assets2[prepared2.track("V1").clips[0].asset_id].read_bytes()
    assert hashlib.sha256(second).hexdigest() == hashlib.sha256(
        first).hexdigest()


@needs_browser
def test_cache_invalidates_on_rebinding_and_props(tmp_path):
    s = _settings(tmp_path)
    sha, store = _install(s, "prj_fx", tmp_path, "fxinv",
                          _effect_manifest(), EFFECT_HTML)
    blue = tmp_path / "blue.mp4"
    red = tmp_path / "red.mp4"
    _solid(s, blue, "blue", frames=DURATION)
    _solid(s, red, "red", frames=DURATION)
    assets = {"blue": blue, "red": red}
    meta = {"blue": _video_meta(), "red": _video_meta()}
    base = dict(bindings={"src": "blue"}, props={"strength": 0.75})

    _, _, _, r1 = codevideo_render.prepare_codevideo_project(
        s, _project(EFFECT_MODULE_ID, sha, EFFECT_ENTRYPOINT, **base),
        assets, meta, trust_store=store)
    rebound = dict(base, bindings={"src": "red"})
    prepared, out_assets, _, r2 = codevideo_render.prepare_codevideo_project(
        s, _project(EFFECT_MODULE_ID, sha, EFFECT_ENTRYPOINT, **rebound),
        assets, meta, trust_store=store)
    assert r1["cache_keys"] != r2["cache_keys"]
    decoded = _read_all_frames(
        out_assets[prepared.track("V1").clips[0].asset_id])
    assert _mean_abs_diff(decoded[0], _solid_bgr("red")) < ENDPOINT_TOL

    retuned = dict(base, props={"strength": 0.25})
    _, _, _, r3 = codevideo_render.prepare_codevideo_project(
        s, _project(EFFECT_MODULE_ID, sha, EFFECT_ENTRYPOINT, **retuned),
        assets, meta, trust_store=store)
    assert r3["cache_keys"] != r1["cache_keys"]


@needs_browser
def test_single_frame_effect_uses_progress_zero(tmp_path):
    s = _settings(tmp_path)
    sha, store = _install(s, "prj_fx", tmp_path, "fxone",
                          _effect_manifest(), EFFECT_HTML)
    blue = tmp_path / "blue.mp4"
    _solid(s, blue, "blue", frames=6)
    project = _project(EFFECT_MODULE_ID, sha, EFFECT_ENTRYPOINT,
                       bindings={"src": "blue"}, props={"strength": 0.75},
                       duration=1)
    prepared, out_assets, _, report = \
        codevideo_render.prepare_codevideo_project(
            s, project, {"blue": blue}, {"blue": _video_meta()},
            trust_store=store)
    assert report["rendered"] == 1 and report["frames"] == 1
    decoded = _read_all_frames(
        out_assets[prepared.track("V1").clips[0].asset_id])
    assert len(decoded) == 1
    assert _mean_abs_diff(decoded[0], _solid_bgr("blue")) < ENDPOINT_TOL


@needs_browser
def test_image_input_effect_renders(tmp_path):
    s = _settings(tmp_path)
    sha, store = _install(s, "prj_fx", tmp_path, "fximg",
                          _effect_manifest(), EFFECT_HTML)
    green = tmp_path / "green.png"
    Image.new("RGB", CANVAS, (0, 255, 0)).save(green)
    project = _project(EFFECT_MODULE_ID, sha, EFFECT_ENTRYPOINT,
                       bindings={"src": "green"}, props={"strength": 0.75},
                       duration=4)
    prepared, out_assets, _, report = \
        codevideo_render.prepare_codevideo_project(
            s, project, {"green": green}, {"green": {"kind": "image"}},
            trust_store=store)
    assert report["rendered"] == 1
    decoded = _read_all_frames(
        out_assets[prepared.track("V1").clips[0].asset_id])
    assert len(decoded) == 4
    assert _mean_abs_diff(decoded[-1], _solid_bgr("green")) > DIFFER_TOL


@needs_browser
def test_effect_honours_src_in_offset(tmp_path):
    s = _settings(tmp_path)
    sha, store = _install(s, "prj_fx", tmp_path, "fxoff2",
                          _effect_manifest(), EFFECT_HTML)
    mixed = tmp_path / "mixed.mp4"
    _red_then_blue(mixed)
    project = _project(EFFECT_MODULE_ID, sha, EFFECT_ENTRYPOINT,
                       bindings={"src": "mixed"}, props={"strength": 0.75},
                       src_in=30)
    prepared, out_assets, _, _ = codevideo_render.prepare_codevideo_project(
        s, project, {"mixed": mixed}, {"mixed": _video_meta()},
        trust_store=store)
    decoded = _read_all_frames(
        out_assets[prepared.track("V1").clips[0].asset_id])
    assert _mean_abs_diff(decoded[0], _solid_bgr("blue")) < ENDPOINT_TOL

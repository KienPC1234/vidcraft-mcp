"""Wave 7 Batch 4 (W7-12): timeline-connected VCM transitions.

A role=``transition`` VCM clip with no manual bindings on an overlay track
whose window exactly covers one timeline transition overlap auto-binds the
neighbors: the host decodes the left tail and right head, the module blends
them, and prepare swaps the fold for the opaque output (sides trimmed, H3
clip inserted, transition removed). Everything outside that contract stays
``UNSUPPORTED``. Browser legs run only when managed Chromium is present;
all gates run everywhere.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import cv2
import numpy as np
import pytest
from fractions import Fraction

from vidcraft.codevideo.package import build_package, inspect_package
from vidcraft.codevideo.runtime import probe_render
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import (
    Canvas,
    Clip,
    EffectInstance,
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
TRANSITION_MODULE_ID = "org.example.w7.neighbor"
TRANSITION_ENTRYPOINT = "mix"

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

ENDPOINT_TOL = 12.0
DIFFER_TOL = 40.0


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
    modules = s.project_dir("prj_nb") / ".vidcraft" / "modules"
    modules.mkdir(parents=True, exist_ok=True)
    package = modules / f"{name}.vcm"
    build_package(src, package)
    sha = inspect_package(package)["sha256"]
    store = TrustStore(tmp_path / f"trust_{name}.json")
    store.approve(sha, level="local", package_id=_manifest()["id"])
    return f"sha256:{sha}", store


def _marker(module_hash: str, **kwargs) -> Clip:
    duration = int(kwargs.pop("duration", D))
    vcm = VcmRef(module_id=TRANSITION_MODULE_ID,
                 module_hash=module_hash,
                 entrypoint=TRANSITION_ENTRYPOINT,
                 props=dict(kwargs.pop("props", {}) or {}),
                 bindings={})
    return Clip(id=kwargs.pop("id", "vx"), asset_id="", track_id="O1",
                start_frame=kwargs.pop("start", 20),
                duration_frames=duration,
                src_in=0, src_out=duration, vcm=vcm,
                **kwargs)


def _project(module_hash: str, left: Clip, right: Clip, marker: Clip,
             transitions: list) -> Project:
    return Project(
        project_id="prj_nb",
        timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=CANVAS[0], height=CANVAS[1]),
        tracks=[
            Track(id="V1", type="video", clips=[left, right]),
            Track(id="O1", type="overlay", clips=[marker]),
        ],
        transitions=list(transitions),
    )


def _clip(clip_id: str, asset: str, *, start: int, duration: int,
          src_in: int = 0, **kwargs) -> Clip:
    return Clip(id=clip_id, asset_id=asset, track_id="V1",
                start_frame=start, duration_frames=duration,
                src_in=src_in, src_out=src_in + duration, **kwargs)


def _solid(s: Settings, path, color: str, frames: int) -> None:
    subprocess.run(
        [s.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i",
         f"color=c={color}:s={CANVAS[0]}x{CANVAS[1]}:r=30:d={frames / 30}",
         "-frames:v", str(frames),
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
         str(path)],
        capture_output=True, text=True, timeout=120, shell=False, check=True)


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
    return float(np.abs(a.astype(np.int16) - b.astype(np.int16)).mean())


def _solid_bgr(color: str):
    return np.full((CANVAS[1], CANVAS[0], 3),
                   {"red": (0, 0, 255), "blue": (255, 0, 0)}[color],
                   dtype=np.uint8)


def _neighbor_project(module_hash: str, **side_kwargs):
    left = _clip("L", "red", start=0, duration=30, **side_kwargs.pop("left", {}))
    right = _clip("R", "blue", start=30, duration=30,
                  **side_kwargs.pop("right", {}))
    marker = _marker(module_hash, **side_kwargs.pop("marker", {}))
    tr = Transition(id="x", left_clip_id="L", right_clip_id="R",
                    duration_frames=D)
    return _project(module_hash, left, right, marker, [tr])


# ------------------------------------------------------- contract/gate units


def test_capability_mentions_neighbor_autobind() -> None:
    capability = codevideo_render.role_capability("transition")
    assert capability["advertised"] is True
    assert capability["executor"] == "frame-fx"
    reason = capability["reason"]
    assert "exactly two" in reason
    assert "auto-bind" in reason or "auto-bound" in reason


def test_neighbor_key_separates_from_manual_ports() -> None:
    kws = dict(module_hash="sha256:" + "a" * 64, entry="index.html",
               entrypoint="mix", props={}, media_digest={"a": "x"},
               duration=D, src_in=0, width=160, height=120,
               project_fps=Fraction(30, 1),
               author_sha256="s")
    manual = codevideo_render._fx_cache_key(**kws)
    auto = codevideo_render._fx_cache_key(neighbor_tag="x:L:R:10", **kws)
    assert manual != auto


def test_marker_on_video_track_refuses(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    sha, store = _install(s, tmp_path, "nbvid")
    _prepared_gate(monkeypatch)
    vcm = VcmRef(module_id=TRANSITION_MODULE_ID, module_hash=sha,
                 entrypoint=TRANSITION_ENTRYPOINT, props={}, bindings={})
    project = Project(
        project_id="prj_nb",
        timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=CANVAS[0], height=CANVAS[1]),
        tracks=[Track(id="V1", type="video", clips=[
            _clip("L", "red", start=0, duration=30),
            Clip(id="vx", asset_id="", track_id="V1",
                 start_frame=20, duration_frames=D,
                 src_in=0, src_out=D, vcm=vcm),
            _clip("R", "blue", start=30, duration=30),
        ])],
        transitions=[Transition(id="x", left_clip_id="L", right_clip_id="R",
                                duration_frames=D)],
    )
    with pytest.raises(DomainError) as exc:
        codevideo_render.prepare_codevideo_project(
            s, project, {}, {}, trust_store=store)
    assert exc.value.payload["code"] == "UNSUPPORTED"


def test_no_match_falls_back_to_missing_bindings(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    sha, store = _install(s, tmp_path, "nbmiss")
    _prepared_gate(monkeypatch)
    left = _clip("L", "red", start=0, duration=30)
    right = _clip("R", "blue", start=30, duration=30)
    marker = _marker(sha)  # window [20, 30) matches nothing (no transitions)
    project = _project(sha, left, right, marker, [])
    with pytest.raises(DomainError) as exc:
        codevideo_render.prepare_codevideo_project(
            s, project, {}, {}, trust_store=store)
    assert exc.value.payload["code"] == "UNSUPPORTED"
    assert "missing" in exc.value.payload["message"]


def test_ambiguous_markers_refuse(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    sha, store = _install(s, tmp_path, "nbamb")
    _prepared_gate(monkeypatch)
    left = _clip("L", "red", start=0, duration=30)
    right = _clip("R", "blue", start=30, duration=30)
    marker = _marker(sha)
    project = _project(sha, left, right, marker, [
        Transition(id="x1", left_clip_id="L", right_clip_id="R",
                   duration_frames=D),
        Transition(id="x2", left_clip_id="L", right_clip_id="R",
                   duration_frames=D),
    ])
    with pytest.raises(DomainError) as exc:
        codevideo_render.prepare_codevideo_project(
            s, project, {}, {}, trust_store=store)
    assert exc.value.payload["code"] == "UNSUPPORTED"
    assert "ambiguous" in exc.value.payload["message"]


@needs_browser
def test_manual_bindings_win_over_match(tmp_path, monkeypatch):
    # Manual bindings are a standalone mix, independent of any timeline
    # transition: with real bound assets it renders the whole asset (start
    # to end), never the left-tail/right-head windows of the overlap.
    s = _settings(tmp_path)
    sha, store = _install(s, tmp_path, "nbman")
    _prepared_gate(monkeypatch)
    red = tmp_path / "red.mp4"
    blue = tmp_path / "blue.mp4"
    _solid(s, red, "red", frames=30)
    _solid(s, blue, "blue", frames=30)
    project = _neighbor_project(sha)
    marker = project.track("O1").clips[0]
    marker.vcm = marker.vcm.model_copy(
        update={"bindings": {"a_frame": "red", "b_frame": "blue"}})
    prepared, out_assets, out_meta, report = \
        codevideo_render.prepare_codevideo_project(
            s, project, {"red": red, "blue": blue},
            {"red": {"kind": "video", "fps_num": 30, "fps_den": 1},
             "blue": {"kind": "video", "fps_num": 30, "fps_den": 1}},
            trust_store=store)
    # Standalone: the marker is swapped in place and the transition stays.
    assert report["rendered"] == 1
    assert len(prepared.transitions) == 1
    assert [c.id for c in prepared.track("O1").clips] == ["vx"]
    assert prepared.track("V1").clips[0].duration_frames == 30


@needs_browser
def test_slip_edit_invalidates_neighbor_cache(tmp_path, monkeypatch):
    # Editing left.src_in (same assets, same overlap) must re-render: the
    # cache tag hashes both side windows (review blocker #1).
    s = _settings(tmp_path)
    sha, store = _install(s, tmp_path, "nbslip")
    _prepared_gate(monkeypatch)
    red = tmp_path / "red.mp4"
    blue = tmp_path / "blue.mp4"
    _solid(s, red, "red", frames=30)
    _solid(s, blue, "blue", frames=30)
    assets = {"red": red, "blue": blue}
    meta = {"red": {"kind": "video", "fps_num": 30, "fps_den": 1},
            "blue": {"kind": "video", "fps_num": 30, "fps_den": 1}}
    project = _neighbor_project(sha)
    _, _, _, first = codevideo_render.prepare_codevideo_project(
        s, project, assets, meta, trust_store=store)
    assert first["rendered"] == 1

    slipped = _neighbor_project(sha, left={"src_in": 5})
    slipped.track("V1").clips[0].src_out = 35
    _, _, _, second = codevideo_render.prepare_codevideo_project(
        s, slipped, assets, meta, trust_store=store)
    assert second["cache_keys"] != first["cache_keys"]
    assert second["rendered"] == 1 and second["cached"] == 0

    # Same window again: a pure cache hit.
    _, _, _, third = codevideo_render.prepare_codevideo_project(
        s, slipped, assets, meta, trust_store=store)
    assert third["cached"] == 1 and third["rendered"] == 0


@needs_browser
def test_neighbor_transition_preserves_explicit_audio(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    sha, store = _install(s, tmp_path, "nbaud")
    _prepared_gate(monkeypatch)
    av = tmp_path / "av.mp4"
    subprocess.run(
        [s.ffmpeg_bin, "-y", "-v", "error",
         "-f", "lavfi", "-i",
         f"color=c=red:s={CANVAS[0]}x{CANVAS[1]}:r=30:d=1",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
         "-c:a", "aac", "-shortest", str(av)],
        check=True, timeout=120)
    blue = tmp_path / "blue.mp4"
    _solid(s, blue, "blue", frames=30)
    project = _neighbor_project(sha)
    project.tracks.append(Track(id="A1", type="audio", clips=[
        Clip(id="bed", asset_id="red", track_id="A1", start_frame=30,
             duration_frames=18, src_in=0, src_out=18)
    ]))
    project.tracks.append(Track(id="T1", type="text", clips=[
        Clip(id="cue", asset_id="", track_id="T1", start_frame=25, duration_frames=12, text="Qua cảnh")
    ]))
    assets = {"red": av, "blue": blue}
    meta = {name: {"kind": "video", "fps_num": 30, "fps_den": 1,
                   "has_audio": name == "red"} for name in assets}
    prepared, out_assets, out_meta, report = codevideo_render.prepare_codevideo_project(
        s, project, assets, meta, trust_store=store)
    assert report["rendered"] == 1
    assert prepared.track("A1").clips[0].start_frame == 20

    from vidcraft.render import ffmpeg_backend
    output = tmp_path / "hybrid.mp4"
    record = {}
    ffmpeg_backend.render_project(s, prepared, out_assets, output, asset_meta=out_meta, record=record)
    assert record["caption_windows"]["cue"] == (20, 10)
    pcm = subprocess.run(
        [s.ffmpeg_bin, "-v", "error", "-i", str(output), "-vn", "-f", "f32le",
         "-ac", "1", "-ar", "48000", "pipe:1"], capture_output=True, check=True, timeout=60,
    ).stdout
    samples = np.frombuffer(pcm, dtype="<f4")
    assert np.abs(samples[1000:28_000]).max() < 0.001
    assert np.abs(samples[35_000:48_000]).mean() > 0.025


@needs_browser
def test_two_disjoint_folds_compose(tmp_path, monkeypatch):
    # Sequential surgery: the second marker resolves against the prepared
    # (already shifted) timeline, not the stale authored one.
    s = _settings(tmp_path)
    sha, store = _install(s, tmp_path, "nbtwo")
    _prepared_gate(monkeypatch)
    red = tmp_path / "red.mp4"
    blue = tmp_path / "blue.mp4"
    green = tmp_path / "green.mp4"
    _solid(s, red, "red", frames=40)
    _solid(s, blue, "blue", frames=40)
    _solid(s, green, "green", frames=40)
    vcm = VcmRef(module_id=TRANSITION_MODULE_ID, module_hash=sha,
                 entrypoint=TRANSITION_ENTRYPOINT, props={}, bindings={})

    def _marker(mid: str, start: int) -> Clip:
        return Clip(id=mid, asset_id="", track_id="O1",
                    start_frame=start, duration_frames=D,
                    src_in=0, src_out=D, vcm=vcm)

    project = Project(
        project_id="prj_nb",
        timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=CANVAS[0], height=CANVAS[1]),
        tracks=[
            Track(id="V1", type="video", clips=[
                _clip("L1", "red", start=0, duration=30),
                _clip("R1", "blue", start=30, duration=40),
                _clip("L2", "blue", start=70, duration=40),
                _clip("R2", "green", start=110, duration=40),
            ]),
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
    assets = {"red": red, "blue": blue, "green": green}
    meta = {k: {"kind": "video", "fps_num": 30, "fps_den": 1}
            for k in assets}
    prepared, out_assets, out_meta, report = \
        codevideo_render.prepare_codevideo_project(
            s, project, assets, meta, trust_store=store)
    assert report["rendered"] == 2
    assert list(prepared.transitions) == []
    ids = [c.id for c in prepared.track("V1").clips]
    assert ids == ["L1", "m1~xfade", "R1", "L2", "m2~xfade", "R2"]
    # Gapless timeline: 150 authored - 2*10 folds = 130 frames.
    end = max(c.start_frame + c.duration_frames
              for c in prepared.track("V1").clips)
    assert end == 130
    assert [c.id for c in prepared.track("O1").clips] == []
    # m2 sits after the first fold in the shifted clock.
    m2 = prepared.track("V1").clips[4]
    assert (m2.start_frame, m2.duration_frames) == (90, D)


def _tiny_wav(path: Path) -> Path:
    """One second of stereo silence (stdlib only; existence + decodable)."""
    import struct
    import wave

    frames = 48000
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(48000)
        handle.writeframes(struct.pack("<%dh" % (frames * 2),
                                       *([0] * frames * 2)))
    return path


def test_styled_sides_refuse(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    sha, store = _install(s, tmp_path, "nbsty")
    _prepared_gate(monkeypatch)
    project = _neighbor_project(
        sha, left={"effects": [EffectInstance(id="look.warm_vlog")]})
    with pytest.raises(DomainError) as exc:
        codevideo_render.prepare_codevideo_project(
            s, project, {}, {}, trust_store=store)
    assert exc.value.payload["code"] == "UNSUPPORTED"
    assert "effects" in exc.value.payload["message"]

    project = _neighbor_project(sha, right={"speed": 2.0})
    with pytest.raises(DomainError) as exc:
        codevideo_render.prepare_codevideo_project(
            s, project, {}, {}, trust_store=store)
    assert exc.value.payload["code"] == "UNSUPPORTED"
    assert "speed" in exc.value.payload["message"]


def test_short_handles_refuse(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    sha, store = _install(s, tmp_path, "nbhan")
    _prepared_gate(monkeypatch)
    left = _clip("L", "red", start=0, duration=D)  # handles == overlap
    right = _clip("R", "blue", start=D, duration=30)
    marker = _marker(sha, start=0, duration=D)
    project = _project(sha, left, right, marker, [
        Transition(id="x", left_clip_id="L", right_clip_id="R",
                   duration_frames=D)])
    with pytest.raises(DomainError) as exc:
        codevideo_render.prepare_codevideo_project(
            s, project, {}, {}, trust_store=store)
    assert exc.value.payload["code"] == "UNSUPPORTED"


def test_styled_marker_refuses(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    sha, store = _install(s, tmp_path, "nbmrk")
    _prepared_gate(monkeypatch)
    project = _neighbor_project(
        sha, marker={"transform": {"x": 10, "y": 10}})
    with pytest.raises(DomainError) as exc:
        codevideo_render.prepare_codevideo_project(
            s, project, {}, {}, trust_store=store)
    assert exc.value.payload["code"] == "UNSUPPORTED"
    assert "marker" in exc.value.payload["message"]


# ------------------------------------------------------- browser end to end


@needs_browser
def test_neighbor_transition_end_to_end(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    sha, store = _install(s, tmp_path, "nbe2e")
    _prepared_gate(monkeypatch)
    red = tmp_path / "red.mp4"
    blue = tmp_path / "blue.mp4"
    _solid(s, red, "red", frames=30)
    _solid(s, blue, "blue", frames=30)
    project = _neighbor_project(sha)
    assets = {"red": red, "blue": blue}
    meta = {"red": {"kind": "video", "fps_num": 30, "fps_den": 1},
            "blue": {"kind": "video", "fps_num": 30, "fps_den": 1}}

    prepared, out_assets, out_meta, report = \
        codevideo_render.prepare_codevideo_project(
            s, project, assets, meta, trust_store=store)

    assert project.track("V1").clips[1].duration_frames == 30
    assert report["rendered"] == 1 and report["cached"] == 0
    assert report["frames"] == D

    video = prepared.track("V1").clips
    assert [c.id for c in video] == ["L", "vx~xfade", "R"]
    left, mid, right = video
    assert (left.duration_frames, left.src_out) == (20, 20)
    assert (mid.start_frame, mid.duration_frames) == (20, D)
    assert (right.start_frame, right.src_in,
            right.duration_frames) == (30, D, 20)
    assert [c.id for c in prepared.track("O1").clips] == []
    assert list(prepared.transitions) == []
    assert out_meta[mid.asset_id] == {"kind": "video", "alpha": False,
                                      "vcm": True}

    blended = _read_all_frames(out_assets[mid.asset_id])
    assert len(blended) == D
    assert _mean_abs_diff(blended[0], _solid_bgr("red")) < ENDPOINT_TOL
    assert _mean_abs_diff(blended[-1], _solid_bgr("blue")) < ENDPOINT_TOL

    # Production export path: the consumed timeline renders to a real mp4.
    from vidcraft.render import ffmpeg_backend as v1

    v1_out = tmp_path / "hybrid.mp4"
    v1.render_project(s, prepared, out_assets, v1_out,
                      crf=30, preset="ultrafast", asset_meta=out_meta)
    assert v1_out.is_file()
    exported = _read_all_frames(v1_out)
    # v1 assembles three segments (L' + H3 + R') and emits one rounding
    # frame at a splice (documented v1 behavior); the authored window is 50
    # frames, so accept the exact 50 plus that single rounding frame and
    # pin the duration instead.
    assert 50 <= len(exported) <= 51, len(exported)
    from vidcraft.media import probe as _probe
    info = _probe.probe(s, v1_out)
    assert abs(float(info["duration"]) - 50 / 30) < 0.12
    assert _mean_abs_diff(exported[0], _solid_bgr("red")) < ENDPOINT_TOL
    assert _mean_abs_diff(exported[-1], _solid_bgr("blue")) < ENDPOINT_TOL
    mid_frame = exported[25]
    # The exported overlap frame must equal the module's own blended output
    # (not merely differ from both endpoints — black or a stale frame would
    # pass that weaker check).
    assert _mean_abs_diff(mid_frame, blended[5]) < 40.0
    assert _mean_abs_diff(mid_frame, _solid_bgr("red")) > DIFFER_TOL
    assert _mean_abs_diff(mid_frame, _solid_bgr("blue")) > DIFFER_TOL


@needs_browser
def test_second_neighbor_prepare_is_cache_hit(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    sha, store = _install(s, tmp_path, "nbhit")
    _prepared_gate(monkeypatch)
    red = tmp_path / "red.mp4"
    blue = tmp_path / "blue.mp4"
    _solid(s, red, "red", frames=30)
    _solid(s, blue, "blue", frames=30)
    project = _neighbor_project(sha)
    assets = {"red": red, "blue": blue}
    meta = {"red": {"kind": "video", "fps_num": 30, "fps_den": 1},
            "blue": {"kind": "video", "fps_num": 30, "fps_den": 1}}

    _, out_assets, _, first = codevideo_render.prepare_codevideo_project(
        s, project, assets, meta, trust_store=store)
    assert first["rendered"] == 1
    fx = out_assets[first["assets"][0]]
    before = fx.stat().st_mtime_ns

    def _no_browser(*args, **kwargs):
        raise AssertionError("cache hit must not render frames")

    monkeypatch.setattr(codevideo_render, "frame_fx_sequence", _no_browser)
    _, again_assets, _, second = codevideo_render.prepare_codevideo_project(
        s, project, assets, meta, trust_store=store)
    assert second["rendered"] == 0 and second["cached"] == 1
    assert second["cache_keys"] == first["cache_keys"]
    assert again_assets[second["assets"][0]].stat().st_mtime_ns == before

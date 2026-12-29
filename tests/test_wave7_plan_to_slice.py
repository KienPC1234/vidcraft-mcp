"""Wave 7 Batch 2: RenderPlanV2 -> VideoSliceSpec bridge (+ differentials).

The adapter (``render.plan_to_slice``) consumes the proven-exact lowering
subset and renders it through the v2 video slice. Differentials run the
SAME project through v1 (``compiler`` + ``ffmpeg_backend``) and through
lower + adapter + slice, and assert agreement; v1 output is never changed
to match v2. Refusals assert UNSUPPORTED with the node id (never silent).
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import (
    Canvas,
    Clip,
    EffectInstance,
    Project,
    Timebase,
    Track,
    Transition,
)
from vidcraft.render import executor_v2_video as v2v
from vidcraft.render import ffmpeg_backend as v1
from vidcraft.render import lowering as _lowering
from vidcraft.render.ir_v2 import validate_plan
from vidcraft.render.lowering import lower_project
from vidcraft.render.plan_to_slice import (
    ADAPTER_SUBSET,
    plan_to_slice,
    render_plan_slice,
)
from vidcraft.settings import Settings

needs_ffmpeg = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
    reason="needs real ffmpeg/ffprobe",
)

W, H = 160, 90


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws")


def _project(tracks: list[Track], **kwargs) -> Project:
    kwargs.setdefault("project_id", "prj_w7bridge")
    return Project(
        timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=W, height=H),
        tracks=tracks,
        **kwargs,
    )


def _clip(clip_id: str, track_id: str, *, start: int = 0, duration: int = 60,
          asset_id: str = "asset_raw", **kwargs) -> Clip:
    src_in = kwargs.pop("src_in", 0)
    src_out = kwargs.pop("src_out", src_in + duration)
    return Clip(id=clip_id, asset_id=asset_id, track_id=track_id,
                start_frame=start, duration_frames=duration,
                src_in=src_in, src_out=src_out, **kwargs)


def _lower(project: Project, asset_meta: dict | None = None):
    plan, diagnostics = lower_project(project, asset_meta=asset_meta or {})
    validate_plan(plan)
    return plan, diagnostics


def _executable(diagnostics: list[dict]) -> bool:
    return not any(d.get("severity") == "block" for d in diagnostics)


def _png(path: Path, color=(200, 60, 60), size=(160, 90)) -> Path:
    Image.new("RGB", size, color).save(path)
    return path


def _fixture_video(s: Settings, path: Path, dur: float = 2.0) -> Path:
    cmd = [s.ffmpeg_bin, "-y", "-v", "error",
           "-f", "lavfi", "-i",
           f"testsrc2=size={W}x{H}:rate=30:duration={dur}",
           "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast",
           str(path)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                          shell=False)
    assert proc.returncode == 0, proc.stderr[-500:]
    return path


def _stereo_wav(s: Settings, path: Path, dur: float = 2.0) -> Path:
    proc = subprocess.run(
        [s.ffmpeg_bin, "-hide_banner", "-v", "error",
         "-f", "lavfi", "-i", f"sine=frequency=440:duration={dur}",
         "-ar", "48000", "-ac", "2", str(path)],
        capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr[:200]
    return path


def _tiny_wav(path: Path) -> Path:
    """One second of stereo silence (stdlib only; existence + decodable)."""
    import struct
    import wave

    frames = 48000
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(48000)
        handle.writeframes(struct.pack("<%dh" % (frames * 2), *([0] * frames * 2)))
    return path


def _code_of(fn) -> str:
    with pytest.raises(DomainError) as exc:
        fn()
    return exc.value.payload["code"]


def _v1_render(s: Settings, project: Project, assets: dict,
               out: Path) -> Path:
    v1.render_project(s, project, assets, out,
                      crf=30, preset="ultrafast", asset_meta={})
    return out


def _grab_mean(path: Path, at: float):
    from vidcraft.render import frames as _frames

    (grab,) = _frames.grab_frames(path, [at])
    import numpy as np

    return np.asarray(grab).astype(float)


# ---------------------------------------------------------------------------
# contract: adapter ids track the slice crossfade family (no drift)
# ---------------------------------------------------------------------------


def test_adapter_ids_match_slice() -> None:
    # Adapter set is the v1-native crossfade only; it must stay a subset of
    # the slice's CPU crossfade family (aliases execute in the slice but v1
    # never folds them, so the bridge refuses them).
    assert _lowering._ADAPTER_XFADE_IDS == frozenset({"transition.crossfade"})
    assert _lowering._ADAPTER_XFADE_IDS <= v2v._CROSSFADE_IDS
    assert set(ADAPTER_SUBSET) == {
        "base-cuts", "transition-crossfade", "constant-speed",
        "partial-window-image-overlay", "audio-gain", "grades",
        "captions", "audio-duck", "audio-loudness", "video-overlay",
        "vcm-render", "motion-masks-fx", "complex-transitions",
        "audio-over-xfade",
    }


# ---------------------------------------------------------------------------
# unit: cuts-only plan converts (gaps pad black, audio maps gain)
# ---------------------------------------------------------------------------


def test_cuts_plan_converts_with_gap_and_gain(tmp_path: Path) -> None:
    a = _png(tmp_path / "a.png")
    b = _png(tmp_path / "b.png", color=(60, 200, 60))
    bed = _tiny_wav(tmp_path / "bed.wav")
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", start=0, duration=30, asset_id="img_a"),
            _clip("v2", "V1", start=50, duration=30, asset_id="img_b"),
        ]),
        Track(id="A1", type="audio", clips=[
            _clip("a1", "A1", start=0, duration=60, asset_id="bed",
                  gain_db=-6.0),
        ]),
    ])
    plan, diagnostics = _lower(
        project, {"img_a": {"kind": "image"}, "img_b": {"kind": "image"}})
    assert _executable(diagnostics), diagnostics
    spec = plan_to_slice(plan, diagnostics,
                         {"img_a": a, "img_b": b, "bed": bed})
    assert [s.kind for s in spec.sources] == ["image", "color", "image"]
    assert [s.duration_frames for s in spec.sources] == [30, 20, 30]
    assert spec.transitions == ["cut", "cut"]
    assert len(spec.audio) == 1
    assert spec.audio[0].gain_db == -6.0
    assert spec.audio[0].start_frame == 0
    assert spec.audio[0].duration_frames == 60
    assert spec.audio[0].src_in_sec == 0.0


def test_exact_speed_maps_to_rational(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    vid = _fixture_video(s, tmp_path / "v.mp4", dur=1.0)
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", duration=30, asset_id="vid",
                  src_in=0, src_out=60, speed=2.0),
        ]),
    ])
    plan, diagnostics = _lower(project)
    assert _executable(diagnostics), diagnostics
    spec = plan_to_slice(plan, diagnostics, {"vid": vid})
    assert spec.sources[0].params["speed_num"] == 2
    assert spec.sources[0].params["speed_den"] == 1


def test_still_speed_is_accepted_and_ignored(tmp_path: Path) -> None:
    # Stills have no time axis: v1 renders still-speed as a no-op, so the
    # adapter accepts an exact rate and ignores it (a curve still refuses:
    # it claims animation).
    a = _png(tmp_path / "a.png")
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", duration=30, asset_id="img_a", speed=2.0),
        ]),
    ])
    plan, diagnostics = _lower(project, {"img_a": {"kind": "image"}})
    assert _executable(diagnostics), diagnostics
    spec = plan_to_slice(plan, diagnostics, {"img_a": a})
    assert spec.sources[0].kind == "image"
    assert spec.sources[0].duration_frames == 30


# ---------------------------------------------------------------------------
# unit: refusals name the feature (never silent)
# ---------------------------------------------------------------------------


def _refuses(project: Project, asset_paths: dict,
             asset_meta: dict | None = None) -> str:
    plan, diagnostics = _lower(project, asset_meta)
    return _code_of(lambda: plan_to_slice(plan, diagnostics, asset_paths))


def _refusal(project: Project, asset_paths: dict,
             asset_meta: dict | None = None) -> dict:
    plan, diagnostics = _lower(project, asset_meta)
    with pytest.raises(DomainError) as exc:
        plan_to_slice(plan, diagnostics, asset_paths)
    return exc.value.payload


def test_refusals_name_the_feature(tmp_path: Path) -> None:
    a = _png(tmp_path / "a.png")
    red = Image.new("RGBA", (40, 40), (255, 0, 0, 255))
    red_path = tmp_path / "red40.png"
    red.save(red_path)
    meta = {"img_a": {"kind": "image"}, "ov": {"kind": "image"}}

    # caption burn stays v1
    assert _refuses(_project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1", duration=30)]),
        Track(id="T1", type="text", clips=[
            _clip("cap", "T1", duration=30, asset_id="", text="hi")]),
    ]), {}) == "UNSUPPORTED"

    # ducking stays v1 (duck node present)
    ducked = _project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1", duration=30)]),
        Track(id="A1", type="audio", clips=[_clip("v", "A1", asset_id="bed")]),
        Track(id="A2", type="audio", clips=[_clip("m", "A2", asset_id="bed")]),
    ])
    ducked.audio_duck = {"voice_track": "A1", "music_tracks": ["A2"]}
    assert _refuses(ducked, {"bed": tmp_path / "b.wav"}) == "UNSUPPORTED"

    # wipe transition stays v1
    assert _refuses(_project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", start=0, duration=30),
            _clip("v2", "V1", start=30, duration=30)]),
    ], transitions=[Transition(id="transition.wipe_left",
                               left_clip_id="v1", right_clip_id="v2",
                               duration_frames=10)]), {}) == "UNSUPPORTED"

    # audio under transitions stays v1 (clock semantics unmodeled)
    assert _refuses(_project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", start=0, duration=30),
            _clip("v2", "V1", start=30, duration=30)]),
        Track(id="A1", type="audio", clips=[
            _clip("a1", "A1", start=0, duration=60, asset_id="bed")]),
    ], transitions=[Transition(id="transition.crossfade",
                               left_clip_id="v1", right_clip_id="v2",
                               duration_frames=10)]),
        {"bed": tmp_path / "b.wav"}) == "UNSUPPORTED"

    # over-handle crossfade stays blocked (v1 would silently cut)
    assert _refuses(_project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", start=0, duration=10),
            _clip("v2", "V1", start=10, duration=30)]),
    ], transitions=[Transition(id="transition.crossfade",
                               left_clip_id="v1", right_clip_id="v2",
                               duration_frames=10)]), {}) == "UNSUPPORTED"

    # video overlay stays v1
    assert _refuses(_project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1", duration=60)]),
        Track(id="O1", type="overlay", clips=[
            _clip("ov", "O1", duration=60, asset_id="ov",
                  transform={"x": 10, "y": 10, "scale": 1.0})]),
    ]), {"ov": red_path, "img_a": a},
        {"ov": {"kind": "video"}}) == "UNSUPPORTED"

    # effect stack on base stays v1
    assert _refuses(_project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", duration=30, asset_id="img_a",
                  effects=[EffectInstance(id="look.warm_vlog")])]),
    ]), {"img_a": a}, meta) == "UNSUPPORTED"

    # speed curve stays v1
    assert _refuses(_project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", duration=30, asset_id="img_a", speed=2.0,
                  speed_curve=[{"frame": 0, "rate": 1.0}])]),
    ]), {"img_a": a}, meta) == "UNSUPPORTED"

    # non-numeric grade stays v1
    assert _refuses(_project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1", duration=30)]),
        Track(id="G1", type="adjustment", clips=[
            Clip(id="g", asset_id="", track_id="G1", start_frame=0,
                 duration_frames=30,
                 effects=[EffectInstance(id="look.warm_vlog")])]),
    ]), {}) == "UNSUPPORTED"

    # grade refuses (DSP unproven vs v1) even without overlays
    assert _refuses(_project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", duration=60, asset_id="img_a")]),
        Track(id="O1", type="overlay", clips=[
            _clip("ov", "O1", duration=60, asset_id="ov",
                  transform={"x": 10, "y": 10, "scale": 40 / 480})]),
        Track(id="G1", type="adjustment", clips=[
            Clip(id="g", asset_id="", track_id="G1", start_frame=0,
                 duration_frames=60,
                 effects=[EffectInstance(id="look.brightness_contrast",
                                         params={"brightness": 0.2})])]),
    ]), {"img_a": a, "ov": red_path}, meta) == "UNSUPPORTED"


def test_refusal_features_are_specific(tmp_path: Path) -> None:
    """Each guard is proven by its own feature id, with real assets.

    Without real paths every refusal would still return UNSUPPORTED from
    ``unknown-source`` — these assertions make the guard itself the reason.
    """
    a = _png(tmp_path / "a.png")
    bed = _tiny_wav(tmp_path / "bed.wav")

    wiped = _project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", start=0, duration=30, asset_id="img_a"),
            _clip("v2", "V1", start=30, duration=30, asset_id="img_a")]),
    ], transitions=[Transition(id="transition.wipe_left",
                               left_clip_id="v1", right_clip_id="v2",
                               duration_frames=10)])
    hit = _refusal(wiped, {"img_a": a}, {"img_a": {"kind": "image"}})
    assert hit["location"]["feature"] == "complex-transitions"

    over = _project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", start=0, duration=10, asset_id="img_a"),
            _clip("v2", "V1", start=10, duration=30, asset_id="img_a")]),
    ], transitions=[Transition(id="transition.crossfade",
                               left_clip_id="v1", right_clip_id="v2",
                               duration_frames=10)])
    hit = _refusal(over, {"img_a": a}, {"img_a": {"kind": "image"}})
    assert hit["location"]["feature"] == "complex-transitions"

    with_audio = _project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", start=0, duration=30, asset_id="img_a"),
            _clip("v2", "V1", start=30, duration=30, asset_id="img_a")]),
        Track(id="A1", type="audio", clips=[
            _clip("a1", "A1", start=0, duration=60, asset_id="bed")]),
    ], transitions=[Transition(id="transition.crossfade",
                               left_clip_id="v1", right_clip_id="v2",
                               duration_frames=10)])
    hit = _refusal(with_audio, {"img_a": a, "bed": bed},
                   {"img_a": {"kind": "image"}})
    assert hit["location"]["feature"] == "audio-over-xfade"

    graded = _project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", start=0, duration=60, asset_id="img_a")]),
        Track(id="G1", type="adjustment", clips=[
            Clip(id="g", asset_id="", track_id="G1", start_frame=10,
                 duration_frames=20,
                 effects=[EffectInstance(id="look.brightness_contrast")])]),
    ])
    # Partial-window grade sits off the encode chain in lowering; the
    # adapter must still refuse it (it used to be silently dropped).
    hit = _refusal(graded, {"img_a": a}, {"img_a": {"kind": "image"}})
    assert hit["location"]["feature"] == "motion-masks-fx"
    assert hit["location"]["node"] == "g"


# ---------------------------------------------------------------------------
# differentials: same project through v1 and through lower+adapter+slice
# ---------------------------------------------------------------------------


@needs_ffmpeg
def test_differential_adapter_crossfade(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    a = _png(tmp_path / "a.png", color=(200, 60, 60))
    b = _png(tmp_path / "b.png", color=(60, 200, 60))
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("c1", "V1", start=0, duration=30, asset_id="img_a"),
            _clip("c2", "V1", start=30, duration=30, asset_id="img_b"),
        ]),
    ], transitions=[Transition(id="transition.crossfade",
                               left_clip_id="c1", right_clip_id="c2",
                               duration_frames=10)])
    assets = {"img_a": a, "img_b": b}
    v1_out = _v1_render(s, project, assets, tmp_path / "v1.mp4")
    plan, diagnostics = _lower(project)
    assert _executable(diagnostics), diagnostics
    v2_out = tmp_path / "v2.mp4"
    result = render_plan_slice(plan, diagnostics, v2_out, settings=s,
                               asset_paths=assets)
    assert result.frame_count == 50
    i1, i2 = v2v.probe_streams(s, v1_out), v2v.probe_streams(s, v2_out)
    assert abs(i1["video_duration"] - i2["video_duration"]) < 0.30

    for at in (0.2, 1.5):  # outside the overlap: identical picture
        f1, f2 = _grab_mean(v1_out, at), _grab_mean(v2_out, at)
        assert abs(f1 - f2).mean() < 8.0


def test_overlay_window_matches_v1_inclusive_end(tmp_path: Path) -> None:
    # v1 enables overlays with enable=gte(t,start)*lt(t,end): the end frame is
    # inclusive. The adapter hands the slice a half-open window extended by
    # one frame, so the visible interval matches (review finding #11).
    a = _png(tmp_path / "a.png")
    red = Image.new("RGBA", (40, 40), (255, 0, 0, 255))
    red_path = tmp_path / "red40.png"
    red.save(red_path)
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("c1", "V1", start=0, duration=90, asset_id="img_a")]),
        Track(id="O1", type="overlay", clips=[
            _clip("ov", "O1", start=20, duration=40, asset_id="ov",
                  transform={"x": 10, "y": 10, "scale": 40 / 480})]),
    ])
    meta = {"img_a": {"kind": "image"}, "ov": {"kind": "image"}}
    plan, diagnostics = _lower(project, meta)
    assert _executable(diagnostics), diagnostics
    spec = plan_to_slice(plan, diagnostics, {"img_a": a, "ov": red_path})
    assert len(spec.overlays) == 1
    ov = spec.overlays[0]
    assert (ov.start_frame, ov.duration_frames) == (20, 41)


def test_audio_src_in_uses_project_rate_like_v1(tmp_path: Path) -> None:
    # v1 never stamps audio nodes, so src_in converts with the PROJECT rate.
    # At 25 fps, src_in=30 -> 1.2 s (a stamped 30 fps rate would give 1.0).
    bed = _tiny_wav(tmp_path / "bed.wav")
    project = Project(
        project_id="prj_w7bridge",
        timebase=Timebase(fps_num=25, fps_den=1),
        canvas=Canvas(width=W, height=H),
        tracks=[
            Track(id="V1", type="video", clips=[
                _clip("c1", "V1", start=0, duration=50, asset_id="img_a")]),
            Track(id="A1", type="audio", clips=[
                _clip("a1", "A1", start=0, duration=50, asset_id="bed",
                      src_in=30)]),
        ])
    a = _png(tmp_path / "a.png")
    plan, diagnostics = _lower(project, {"img_a": {"kind": "image"}})
    assert _executable(diagnostics), diagnostics
    spec = plan_to_slice(plan, diagnostics, {"img_a": a, "bed": bed})
    assert spec.audio[0].src_in_sec == pytest.approx(30 / 25)


def test_image_overlay_bed_drops_like_v1(tmp_path: Path) -> None:
    # The lowering emits an ov~audio bed for the still overlay; v1 keeps
    # beds only with audio-stream proof (stills never carry audio), so the
    # adapter drops it instead of muxing silence-as-signal.
    a = _png(tmp_path / "a.png")
    red = Image.new("RGBA", (40, 40), (255, 0, 0, 255))
    red_path = tmp_path / "red40.png"
    red.save(red_path)
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("c1", "V1", start=0, duration=30, asset_id="img_a"),
        ]),
        Track(id="O1", type="overlay", clips=[
            _clip("ov", "O1", start=0, duration=30, asset_id="ov",
                  transform={"x": 10, "y": 10, "scale": 40 / 480}),
        ]),
    ])
    meta = {"img_a": {"kind": "image"}, "ov": {"kind": "image"}}
    plan, diagnostics = _lower(project, meta)
    assert _executable(diagnostics), diagnostics
    assert "ov~audio" in {n.id for n in plan.nodes}
    spec = plan_to_slice(plan, diagnostics, {"img_a": a, "ov": red_path})
    assert spec.audio == []
    assert len(spec.overlays) == 1


@needs_ffmpeg
def test_differential_adapter_constant_speed(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    src = _fixture_video(s, tmp_path / "src.mp4", dur=2.0)
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("c1", "V1", start=0, duration=30, asset_id="vid",
                  src_in=0, src_out=60, speed=2.0),
        ]),
    ])
    assets = {"vid": src}
    v1_out = _v1_render(s, project, assets, tmp_path / "v1.mp4")
    plan, diagnostics = _lower(project)
    assert _executable(diagnostics), diagnostics
    v2_out = tmp_path / "v2.mp4"
    result = render_plan_slice(plan, diagnostics, v2_out, settings=s,
                               asset_paths=assets)
    assert result.frame_count == 30
    import numpy as np

    f1, f2 = _grab_mean(v1_out, 0.5), _grab_mean(v2_out, 0.5)
    assert abs(np.asarray(f1).astype(int)
               - np.asarray(f2).astype(int)).mean() < 20.0


@needs_ffmpeg
def test_differential_adapter_still_speed_noop(tmp_path: Path) -> None:
    # v1 renders still-speed as a no-op; the adapter accepts and ignores it.
    s = _settings(tmp_path)
    a = _png(tmp_path / "a.png", color=(200, 60, 60))
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("c1", "V1", start=0, duration=30, asset_id="img_a",
                  speed=2.0),
        ]),
    ])
    assets = {"img_a": a}
    v1_out = _v1_render(s, project, assets, tmp_path / "v1.mp4")
    plan, diagnostics = _lower(project)
    assert _executable(diagnostics), diagnostics
    v2_out = tmp_path / "v2.mp4"
    result = render_plan_slice(plan, diagnostics, v2_out, settings=s,
                               asset_paths=assets)
    assert result.frame_count == 30
    import numpy as np

    f1, f2 = _grab_mean(v1_out, 0.5), _grab_mean(v2_out, 0.5)
    assert abs(np.asarray(f1).astype(int)
               - np.asarray(f2).astype(int)).mean() < 8.0


@needs_ffmpeg
def test_differential_adapter_audio_gain(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    a = _png(tmp_path / "a.png")
    bed = _stereo_wav(s, tmp_path / "bed.wav", dur=2.0)
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("c1", "V1", start=0, duration=60, asset_id="img_a"),
        ]),
        Track(id="A1", type="audio", clips=[
            _clip("a1", "A1", start=0, duration=60, asset_id="bed",
                  gain_db=-6.0),
        ]),
    ])
    assets = {"img_a": a, "bed": bed}
    v1_out = _v1_render(s, project, assets, tmp_path / "v1.mp4")
    plan, diagnostics = _lower(project)
    assert _executable(diagnostics), diagnostics
    v2_out = tmp_path / "v2.mp4"
    render_plan_slice(plan, diagnostics, v2_out, settings=s,
                      asset_paths=assets)
    i1, i2 = v2v.probe_streams(s, v1_out), v2v.probe_streams(s, v2_out)
    assert i1["has_audio"] and i2["has_audio"]
    assert abs(i1["audio_duration"] - i2["audio_duration"]) < 0.30
    import re

    def _mean_vol(path: Path) -> float:
        proc = subprocess.run(
            [s.ffmpeg_bin, "-hide_banner", "-i", str(path),
             "-af", "volumedetect", "-f", "null", "-"],
            capture_output=True, text=True, timeout=60)
        m = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", proc.stderr)
        assert m, proc.stderr[-500:]
        return float(m.group(1))

    assert abs(_mean_vol(v1_out) - _mean_vol(v2_out)) < 3.0


def test_grades_refuse_with_reason(tmp_path: Path) -> None:
    # Grade DSP differs between paths (v1 additive eq vs the slice
    # still-stage tonemap: brightness 0.2 renders +51 in v1 but x1.2 in
    # the slice). Mapping would need per-effect proof, so every grade
    # refuses instead of burning an approximate look.
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("c1", "V1", start=0, duration=30, asset_id="img_a"),
        ]),
        Track(id="G1", type="adjustment", clips=[
            Clip(id="g", asset_id="", track_id="G1", start_frame=0,
                 duration_frames=30,
                 effects=[EffectInstance(id="look.brightness_contrast",
                                         params={"brightness": 0.2,
                                                 "contrast": 1.1})]),
        ]),
    ])
    plan, diagnostics = _lower(project)
    assert _executable(diagnostics), diagnostics  # lowering stays general.
    assert _code_of(lambda: plan_to_slice(
        plan, diagnostics, {"img_a": tmp_path / "a.png"})) == "UNSUPPORTED"


@needs_ffmpeg
def test_differential_adapter_partial_window_overlay(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    a = _png(tmp_path / "a.png", color=(200, 60, 60))
    red = Image.new("RGBA", (40, 40), (255, 0, 0, 255))
    red_path = tmp_path / "red40.png"
    red.save(red_path)
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("c1", "V1", start=0, duration=90, asset_id="img_a"),
        ]),
        Track(id="O1", type="overlay", clips=[
            _clip("ov", "O1", start=20, duration=40, asset_id="ov",
                  transform={"x": 10, "y": 10, "scale": 40 / 480}),
        ]),
    ])
    assets = {"img_a": a, "ov": red_path}
    meta = {"img_a": {"kind": "image"}, "ov": {"kind": "image"}}
    v1_out = _v1_render(s, project, assets, tmp_path / "v1.mp4")
    plan, diagnostics = _lower(project, meta)
    assert _executable(diagnostics), diagnostics
    v2_out = tmp_path / "v2.mp4"
    result = render_plan_slice(plan, diagnostics, v2_out, settings=s,
                               asset_paths=assets)
    assert result.frame_count == 90
    import numpy as np

    for at in (0.1, 1.0, 2.5):  # outside, inside, outside the window
        f1, f2 = _grab_mean(v1_out, at), _grab_mean(v2_out, at)
        assert abs(np.asarray(f1).astype(int)
                   - np.asarray(f2).astype(int)).mean() < 8.0


@needs_ffmpeg
def test_differential_adapter_overlay_spanning_xfade(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    a = _png(tmp_path / "a.png", color=(200, 60, 60))
    b = _png(tmp_path / "b.png", color=(60, 200, 60))
    red = Image.new("RGBA", (40, 40), (255, 0, 0, 255))
    red_path = tmp_path / "red40.png"
    red.save(red_path)
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("c1", "V1", start=0, duration=45, asset_id="img_a"),
            _clip("c2", "V1", start=45, duration=45, asset_id="img_b"),
        ]),
        Track(id="O1", type="overlay", clips=[
            _clip("ov", "O1", start=40, duration=40, asset_id="ov",
                  transform={"x": 10, "y": 10, "scale": 40 / 480}),
        ]),
    ], transitions=[Transition(id="transition.crossfade",
                               left_clip_id="c1", right_clip_id="c2",
                               duration_frames=10)])
    assets = {"img_a": a, "img_b": b, "ov": red_path}
    meta = {"img_a": {"kind": "image"}, "img_b": {"kind": "image"},
            "ov": {"kind": "image"}}
    v1_out = _v1_render(s, project, assets, tmp_path / "v1.mp4")
    plan, diagnostics = _lower(project, meta)
    assert _executable(diagnostics), diagnostics
    v2_out = tmp_path / "v2.mp4"
    result = render_plan_slice(plan, diagnostics, v2_out, settings=s,
                               asset_paths=assets)
    # 90 - 10 overlap = 80 frames; window [40, 80) remaps to [40, 70).
    assert result.frame_count == 80
    import numpy as np

    for at in (0.2, 1.5, 2.5):  # before, inside, after the window
        f1, f2 = _grab_mean(v1_out, at), _grab_mean(v2_out, at)
        assert abs(np.asarray(f1).astype(int)
                   - np.asarray(f2).astype(int)).mean() < 12.0

"""Wave 8 Batch C: RenderIR v2 parity for duck / loudness / captions.

Bridges the constant-policy subsets of the v1 project audio policy and
the static full-plan caption burn into the v2 slice:

* ``duck`` — exact v1 sidechain mapping (threshold/ratio/attack/release)
  over stereo voice+music beds (``audio-duck-constant``).
* ``loudness`` — v1 master bus, single-pass and measured two-pass
  (``audio-loudness-single`` / ``audio-loudness-two-pass``).
* ``caption`` — full-plan static text through the v1 ASS writer + libass
  (``caption-static``).

Lowering stays "captured" (typed nodes + block diagnostics — the parity
harness pins that), while the adapter proves the executable subset:
differentials run the SAME project through v1 (``compiler`` +
``ffmpeg_backend``) and through lower + adapter + slice. Karaoke,
caption motion, partial windows, unmapped policy params, empty buses
and ducking under a folded transition refuse with UNSUPPORTED (never
rendered wrong, never silently dropped).
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import (
    Canvas,
    Clip,
    Project,
    Timebase,
    Track,
    Transition,
)
from vidcraft.render import executor_v2_video as v2v
from vidcraft.render import ffmpeg_backend as v1
from vidcraft.render import scan as _scan
from vidcraft.render.ir_v2 import validate_plan
from vidcraft.render.lowering import PARITY, lower_project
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


def _png(path: Path, color=(200, 60, 60), size=(160, 90)) -> Path:
    Image.new("RGB", size, color).save(path)
    return path


def _stereo_wav(s: Settings, path: Path, freq: int = 440,
                dur: float = 2.0) -> Path:
    proc = subprocess.run(
        [s.ffmpeg_bin, "-hide_banner", "-v", "error",
         "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={dur}",
         "-ar", "48000", "-ac", "2", str(path)],
        capture_output=True, text=True, timeout=60, shell=False)
    assert proc.returncode == 0, proc.stderr[:200]
    return path


def _project(tracks: list[Track], **kwargs) -> Project:
    kwargs.setdefault("project_id", "prj_w8v2parity")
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


def _code_of(fn) -> str:
    with pytest.raises(DomainError) as exc:
        fn()
    return exc.value.payload["code"]


def _refusal(project: Project, asset_paths: dict,
             asset_meta: dict | None = None) -> dict:
    plan, diagnostics = lower_project(project, asset_meta=asset_meta)
    validate_plan(plan)
    with pytest.raises(DomainError) as exc:
        plan_to_slice(plan, diagnostics, asset_paths)
    return exc.value.payload


def _mean_volume_db(s: Settings, path: Path) -> float:
    proc = subprocess.run(
        [s.ffmpeg_bin, "-hide_banner", "-i", str(path),
         "-af", "volumedetect", "-f", "null", "-"],
        capture_output=True, text=True, timeout=60, shell=False)
    match = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", proc.stderr)
    assert match, proc.stderr[-500:]
    return float(match.group(1))


def _window_band_db(s: Settings, path: Path, start: float, dur: float,
                   freq: int = 600) -> float:
    """Mean volume of a time window above ``freq`` Hz (steep highpass).

    Isolates the 880 Hz music bed from the 440 Hz voice bed so ducking
    (music gain reduction under voice) reads directly.
    """
    proc = subprocess.run(
        [s.ffmpeg_bin, "-hide_banner", "-ss", f"{start:.3f}", "-i", str(path),
         "-t", f"{dur:.3f}", "-af",
         f"highpass=f={freq},highpass=f={freq},highpass=f={freq},"
         "volumedetect",
         "-f", "null", "-"],
        capture_output=True, text=True, timeout=60, shell=False)
    match = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", proc.stderr)
    assert match, proc.stderr[-500:]
    return float(match.group(1))
    proc = subprocess.run(
        [s.ffmpeg_bin, "-hide_banner", "-i", str(path),
         "-af", "volumedetect", "-f", "null", "-"],
        capture_output=True, text=True, timeout=60, shell=False)
    match = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", proc.stderr)
    assert match, proc.stderr[-500:]
    return float(match.group(1))


def _lufs(s: Settings, path: Path) -> float:
    got = _scan.scan_loudness(s, path)
    assert got["integrated_lufs"] is not None, got
    return float(got["integrated_lufs"])


# ---------------------------------------------------------------------------
# contract: tables advertise the new stages (legacy keys stay refused)
# ---------------------------------------------------------------------------


def test_parity_tables_advertise_new_stages() -> None:
    for feature in ("audio-duck-constant", "audio-loudness-single",
                    "audio-loudness-two-pass", "caption-static"):
        assert v2v.PARITY_V2VIDEO[feature] == "supported", feature
    # Pinned general keys: the raw-dict policies stay refused (the typed
    # adapter path carries the proven subset instead).
    assert v2v.PARITY_V2VIDEO["audio-duck"] == "unsupported"
    assert v2v.PARITY_V2VIDEO["audio-loudness"] == "unsupported"
    assert v2v.RENDERER_VERSION == "vidcraft-v2video/5"
    assert ADAPTER_SUBSET["audio-duck"] == "consumed"
    assert ADAPTER_SUBSET["audio-loudness"] == "consumed"
    assert ADAPTER_SUBSET["captions"] == "consumed"
    assert set(ADAPTER_SUBSET) == {
        "base-cuts", "transition-crossfade", "constant-speed",
        "partial-window-image-overlay", "audio-gain", "grades",
        "captions", "audio-duck", "audio-loudness", "video-overlay",
        "vcm-render", "motion-masks-fx", "complex-transitions",
        "audio-over-xfade",
    }
    # Lowering stays "captured" this batch (parity harness pins it); the
    # adapter proves the executable subset instead of the lowering.
    assert PARITY["audio_duck"] == "captured"
    assert PARITY["audio_loudness"] == "captured"


def test_duck_threshold_formula_matches_v1() -> None:
    # v1: threshold=round(10^(db/20),4) — the slice mirrors it verbatim.
    assert round(10.0 ** (-20.0 / 20.0), 4) == 0.1
    assert v2v.AudioDuckPolicy().threshold_db == -20.0
    assert v2v.AudioDuckPolicy().ratio == 8.0
    assert v2v.AudioLoudnessPolicy().mode == "single"
    assert v2v.LOUDNESS_LRA == 11.0


# ---------------------------------------------------------------------------
# unit: adapter consumes the constant-policy subset (lowering stays captured)
# ---------------------------------------------------------------------------


def test_adapter_consumes_duck_loudness_caption(tmp_path: Path) -> None:
    a = _png(tmp_path / "a.png")
    bed_v = tmp_path / "voice.wav"
    bed_m = tmp_path / "music.wav"
    bed_v.write_bytes(b"\x00" * 64)
    bed_m.write_bytes(b"\x00" * 64)
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("c1", "V1", duration=60, asset_id="img_a")]),
        Track(id="A1", type="audio", clips=[
            _clip("v", "A1", duration=60, asset_id="bed_v")]),
        Track(id="A2", type="audio", clips=[
            _clip("m", "A2", duration=60, asset_id="bed_m")]),
        Track(id="T1", type="text", clips=[
            _clip("cap", "T1", duration=60, asset_id="", text="Hello"),
        ]),
    ])
    project.audio_duck = {"voice_track": "A1", "music_tracks": ["A2"],
                          "threshold_db": -25.0, "ratio": 6.0,
                          "attack_ms": 20, "release_ms": 400}
    project.audio_loudness = {"target_lufs": -16.0, "true_peak": -1.5,
                              "mode": "single"}
    plan, diagnostics = lower_project(
        project, asset_meta={"img_a": {"kind": "image"}})
    validate_plan(plan)
    # Lowering stays captured: the project-level blocks remain (pinned by
    # the parity harness); the adapter proves the subset below.
    assert any(d["severity"] == "block" for d in diagnostics), diagnostics
    spec = plan_to_slice(plan, diagnostics,
                         {"img_a": a, "bed_v": bed_v, "bed_m": bed_m})
    assert spec.duck is not None
    assert (spec.duck.voice_track, spec.duck.threshold_db,
            spec.duck.ratio) == ("A1", -25.0, 6.0)
    assert spec.loudness is not None
    assert (spec.loudness.target_lufs, spec.loudness.mode) == (-16.0,
                                                               "single")
    buses = {c.asset.name: c.bus for c in spec.audio}
    assert buses == {"voice.wav": "voice", "music.wav": "music"}
    assert len(spec.captions) == 1
    assert spec.captions[0].text == "Hello"
    assert spec.captions[0].duration_frames == 60
    assert v2v.ensure_supported(spec) == 60


def test_cache_keys_cover_new_axes(tmp_path: Path) -> None:
    a = _png(tmp_path / "a.png")
    bed = tmp_path / "bed.wav"
    bed.write_bytes(b"\x00" * 64)

    def key(**kw) -> str:
        kw.setdefault("width", W)
        kw.setdefault("height", H)
        kw.setdefault("fps_num", 30)
        kw.setdefault("fps_den", 1)
        kw.setdefault("sources", [v2v.SliceSource(
            kind="image", duration_frames=30, params={"path": str(a)})])
        return v2v.composition_cache_key(v2v.VideoSliceSpec(**kw))

    base = key()
    assert key() == base
    voice = v2v.SliceAudio(asset=bed, start_frame=0, duration_frames=30,
                            bus="voice")
    music = v2v.SliceAudio(asset=bed, start_frame=0, duration_frames=30,
                            bus="music")
    ducked = key(audio=[voice, music],
                 duck=v2v.AudioDuckPolicy(voice_track="A1"))
    assert ducked != base
    assert key(audio=[voice, music],
               duck=v2v.AudioDuckPolicy(threshold_db=-10.0)) != ducked
    assert key(audio=[voice, music], duck=v2v.AudioDuckPolicy(),
               loudness=v2v.AudioLoudnessPolicy()) != ducked
    assert key(captions=[v2v.SliceCaption(
        text="a", start_frame=0, duration_frames=30)]) != base
    assert key(captions=[v2v.SliceCaption(
        text="b", start_frame=0, duration_frames=30)]) != key(
        captions=[v2v.SliceCaption(
            text="a", start_frame=0, duration_frames=30)])
    assert key(audio=[voice, music],
               duck=v2v.AudioDuckPolicy()) != key(
        audio=[voice.model_copy(update={"bus": "music"}), music],
        duck=v2v.AudioDuckPolicy())


# ---------------------------------------------------------------------------
# unit: unmapped params refuse loudly (node + feature, never silent)
# ---------------------------------------------------------------------------


def test_refusals_name_node_and_feature(tmp_path: Path) -> None:
    a = _png(tmp_path / "a.png")
    bed = tmp_path / "bed.wav"
    bed.write_bytes(b"\x00" * 64)
    meta = {"img_a": {"kind": "image"}}
    assets = {"img_a": a, "bed": bed}

    def _ducked_project(**duck) -> Project:
        project = _project([
            Track(id="V1", type="video", clips=[
                _clip("c1", "V1", duration=60, asset_id="img_a")]),
            Track(id="A1", type="audio", clips=[
                _clip("v", "A1", asset_id="bed")]),
            Track(id="A2", type="audio", clips=[
                _clip("m", "A2", asset_id="bed")]),
        ])
        project.audio_duck = {"voice_track": "A1",
                              "music_tracks": ["A2"], **duck}
        return project

    # non-numeric duck ratio stays v1.
    hit = _refusal(_ducked_project(ratio="loud"), assets, meta)
    assert hit["code"] == "UNSUPPORTED"
    assert hit["location"]["feature"] == "audio-duck"
    assert hit["location"]["node"] == "duck"
    # unknown loudness mode stays v1.
    loud = _project([
        Track(id="V1", type="video", clips=[
            _clip("c1", "V1", duration=60, asset_id="img_a")]),
        Track(id="A1", type="audio", clips=[
            _clip("a1", "A1", asset_id="bed")]),
    ])
    loud.audio_loudness = {"target_lufs": -16.0, "mode": "magic"}
    hit = _refusal(loud, assets, meta)
    assert hit["code"] == "UNSUPPORTED"
    assert hit["location"]["feature"] == "audio-loudness"
    assert hit["location"]["node"] == "loudness"
    # karaoke words stay v1.
    karaoke = _project([
        Track(id="V1", type="video", clips=[
            _clip("c1", "V1", duration=60, asset_id="img_a")]),
        Track(id="T1", type="text", clips=[
            _clip("cap", "T1", duration=60, asset_id="",
                  text="Hello world",
                  words=[{"text": "Hello", "start_ms": 0,
                          "end_ms": 500}])]),
    ])
    hit = _refusal(karaoke, assets, meta)
    assert hit["code"] == "UNSUPPORTED"
    assert hit["location"]["feature"] == "captions"
    # caption motion stays v1.
    moved = _project([
        Track(id="V1", type="video", clips=[
            _clip("c1", "V1", duration=60, asset_id="img_a")]),
        Track(id="T1", type="text", clips=[
            _clip("cap", "T1", duration=60, asset_id="", text="Hello",
                  motion={"opacity": [{"frame": 0, "value": 0.0},
                                      {"frame": 30, "value": 1.0}]})]),
    ])
    hit = _refusal(moved, assets, meta)
    assert hit["code"] == "UNSUPPORTED"
    assert hit["location"]["feature"] == "captions"
    # A partial static window survives lowering without widening it.
    partial = _project([
        Track(id="V1", type="video", clips=[
            _clip("c1", "V1", duration=60, asset_id="img_a")]),
        Track(id="T1", type="text", clips=[
            _clip("cap", "T1", start=10, duration=20, asset_id="",
                  text="Hello")]),
    ])
    lowered, diagnostics = lower_project(partial, asset_meta=meta)
    timing = plan_to_slice(lowered, diagnostics, assets).captions[0]
    assert (timing.start_frame, timing.duration_frames) == (10, 20)
    # ducking under a folded transition stays v1 (clock semantics).
    timed = _project([
        Track(id="V1", type="video", clips=[
            _clip("c1", "V1", start=0, duration=45, asset_id="img_a"),
            _clip("c2", "V1", start=45, duration=45, asset_id="img_a")]),
        Track(id="A1", type="audio", clips=[
            _clip("v", "A1", start=0, duration=60, asset_id="bed")]),
        Track(id="A2", type="audio", clips=[
            _clip("m", "A2", start=0, duration=60, asset_id="bed")]),
    ], transitions=[Transition(id="transition.crossfade",
                               left_clip_id="c1", right_clip_id="c2",
                               duration_frames=10)])
    timed.audio_duck = {"voice_track": "A1", "music_tracks": ["A2"]}
    hit = _refusal(timed, assets, meta)
    assert hit["code"] == "UNSUPPORTED"
    assert hit["location"]["feature"] == "audio-over-xfade"


def test_raw_spec_gates_stay_strict(tmp_path: Path) -> None:
    bed = tmp_path / "bed.wav"
    bed.write_bytes(b"\x00" * 64)

    def _slice(**kw) -> v2v.VideoSliceSpec:
        kw.setdefault("width", W)
        kw.setdefault("height", H)
        kw.setdefault("fps_num", 30)
        kw.setdefault("fps_den", 1)
        kw.setdefault("sources", [v2v.SliceSource(
            kind="color", duration_frames=30,
            params={"color": "#112233"})])
        return v2v.VideoSliceSpec(**kw)

    # Legacy raw-dict policies raise (the typed adapter path is separate).
    assert _code_of(lambda: v2v.ensure_supported(
        _slice(audio_duck={"voice_track": "A1"}))) == "UNSUPPORTED"
    assert _code_of(lambda: v2v.ensure_supported(
        _slice(audio_loudness={"target_lufs": -14.0}))) == "UNSUPPORTED"
    # A duck policy without both buses names no executable subset.
    voice_only = _slice(
        audio=[v2v.SliceAudio(asset=bed, start_frame=0,
                               duration_frames=30, bus="voice")],
        duck=v2v.AudioDuckPolicy(voice_track="A1"))
    assert _code_of(lambda: v2v.ensure_supported(voice_only)
                    ) == "UNSUPPORTED"
    # Loudness without audible beds, and unknown modes, refuse.
    assert _code_of(lambda: v2v.ensure_supported(
        _slice(loudness=v2v.AudioLoudnessPolicy()))) == "UNSUPPORTED"
    voice_bed = _slice(
        audio=[v2v.SliceAudio(asset=bed, start_frame=0,
                               duration_frames=30, bus="voice")],
        loudness=v2v.AudioLoudnessPolicy(mode="magic"))
    assert _code_of(lambda: v2v.ensure_supported(voice_bed)
                    ) == "UNSUPPORTED"


# ---------------------------------------------------------------------------
# differentials: same project through v1 and through lower+adapter+slice
# ---------------------------------------------------------------------------


def _duck_project() -> Project:
    # Voice keys compression for the first half second only; the music bed
    # runs the full timeline. The windowed band check below reads the music
    # level inside vs outside the voice window.
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("c1", "V1", duration=60, asset_id="img_a")]),
        Track(id="A1", type="audio", clips=[
            _clip("v", "A1", duration=15, asset_id="bed_v")]),
        Track(id="A2", type="audio", clips=[
            _clip("m", "A2", duration=60, asset_id="bed_m")]),
    ])
    project.audio_duck = {"voice_track": "A1", "music_tracks": ["A2"],
                          "threshold_db": -30.0, "ratio": 8.0,
                          "attack_ms": 20, "release_ms": 400}
    return project


@needs_ffmpeg
def test_differential_duck_constant_policy(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    a = _png(tmp_path / "a.png", color=(200, 60, 60))
    voice = _stereo_wav(s, tmp_path / "voice.wav", freq=440, dur=0.5)
    music = _stereo_wav(s, tmp_path / "music.wav", freq=880)
    assets = {"img_a": a, "bed_v": voice, "bed_m": music}
    project = _duck_project()
    v1_out = tmp_path / "v1duck.mp4"
    v1.render_project(s, project, assets, v1_out,
                      crf=30, preset="ultrafast", asset_meta={})
    plan, diagnostics = lower_project(project)
    validate_plan(plan)
    v2_out = tmp_path / "v2duck.mp4"
    result = render_plan_slice(plan, diagnostics, v2_out, settings=s,
                               asset_paths=assets)
    assert result.frame_count == 60
    i1, i2 = v2v.probe_streams(s, v1_out), v2v.probe_streams(s, v2_out)
    assert i1["has_audio"] and i2["has_audio"]
    assert abs(i1["video_duration"] - i2["video_duration"]) < 0.25
    assert abs(i1["audio_duration"] - i2["audio_duration"]) < 0.30
    # Same sidechain policy both sides (levels agree, not bit-exact: the
    # v1 bed carries its limiter makeup while the slice mirrors the
    # post-duck chain exactly).
    assert abs(_mean_volume_db(s, v1_out) - _mean_volume_db(s, v2_out)
               ) < 2.0
    # Behavioral proof the ducking engages: the 880 Hz music band inside
    # the voice window (0.1-0.4 s) renders much quieter with the sidechain
    # compressing than without a policy. (Overall loudness is NOT the
    # signal: the post-duck limiter adds makeup gain in both v1 and v2, so
    # the ducked mix can read louder overall while the music bed itself is
    # ducked.)
    plain = v2v.VideoSliceSpec(
        width=W, height=H, fps_num=30, fps_den=1,
        sources=[v2v.SliceSource(kind="image", duration_frames=60,
                                  params={"path": str(a)})],
        audio=[v2v.SliceAudio(asset=voice, start_frame=0,
                               duration_frames=15, bus="voice"),
               v2v.SliceAudio(asset=music, start_frame=0,
                               duration_frames=60, bus="music")])
    ref = tmp_path / "plain.mp4"
    v2v.render_slice(plain, ref, settings=s)
    assert _window_band_db(s, v2_out, 0.1, 0.3) < _window_band_db(
        s, ref, 0.1, 0.3) - 3.0
    assert _window_band_db(s, v1_out, 0.1, 0.3) < _window_band_db(
        s, ref, 0.1, 0.3) - 3.0


def _loudness_project(mode: str) -> Project:
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("c1", "V1", duration=60, asset_id="img_a")]),
        Track(id="A1", type="audio", clips=[
            _clip("a1", "A1", duration=60, asset_id="bed")]),
    ])
    project.audio_loudness = {"target_lufs": -16.0, "true_peak": -1.5,
                              "mode": mode}
    return project


@needs_ffmpeg
def test_differential_loudness_single(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    a = _png(tmp_path / "a.png")
    bed = _stereo_wav(s, tmp_path / "bed.wav", freq=440)
    assets = {"img_a": a, "bed": bed}
    project = _loudness_project("single")
    v1_out = tmp_path / "v1loud.mp4"
    v1.render_project(s, project, assets, v1_out,
                      crf=30, preset="ultrafast", asset_meta={})
    plan, diagnostics = lower_project(project)
    validate_plan(plan)
    v2_out = tmp_path / "v2loud.mp4"
    result = render_plan_slice(plan, diagnostics, v2_out, settings=s,
                               asset_paths=assets)
    assert result.frame_count == 60
    i1, i2 = v2v.probe_streams(s, v1_out), v2v.probe_streams(s, v2_out)
    assert i1["has_audio"] and i2["has_audio"]
    assert abs(i1["audio_duration"] - i2["audio_duration"]) < 0.30
    # Both hit the same LUFS target through the same v1 filter position.
    assert abs(_lufs(s, v1_out) - (-16.0)) < 1.5
    assert abs(_lufs(s, v1_out) - _lufs(s, v2_out)) < 1.0


@needs_ffmpeg
def test_differential_loudness_two_pass(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    a = _png(tmp_path / "a.png")
    bed = _stereo_wav(s, tmp_path / "bed.wav", freq=440)
    assets = {"img_a": a, "bed": bed}
    project = _loudness_project("two_pass")
    v1_out = tmp_path / "v1loud2.mp4"
    v1.render_project(s, project, assets, v1_out,
                      crf=30, preset="ultrafast", asset_meta={})
    plan, diagnostics = lower_project(project)
    validate_plan(plan)
    v2_out = tmp_path / "v2loud2.mp4"
    result = render_plan_slice(plan, diagnostics, v2_out, settings=s,
                               asset_paths=assets)
    assert result.frame_count == 60
    i1, i2 = v2v.probe_streams(s, v1_out), v2v.probe_streams(s, v2_out)
    assert i1["has_audio"] and i2["has_audio"]
    assert abs(i1["audio_duration"] - i2["audio_duration"]) < 0.30
    assert abs(_lufs(s, v2_out) - (-16.0)) < 1.5
    assert abs(_lufs(s, v1_out) - _lufs(s, v2_out)) < 1.0


@needs_ffmpeg
def test_differential_caption_static_window(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    a = _png(tmp_path / "a.png", color=(200, 60, 60))
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("c1", "V1", duration=60, asset_id="img_a")]),
        Track(id="T1", type="text", clips=[
            _clip("cap", "T1", start=15, duration=30, asset_id="",
                  text="Hello thế giới", style_id="Punchy"),
        ]),
    ])
    assets = {"img_a": a}
    v1_out = tmp_path / "v1cap.mp4"
    v1.render_project(s, project, assets, v1_out,
                      crf=30, preset="ultrafast", asset_meta={})
    plan, diagnostics = lower_project(
        project, asset_meta={"img_a": {"kind": "image"}})
    validate_plan(plan)
    assert not any(d["severity"] == "block" for d in diagnostics), diagnostics
    v2_out = tmp_path / "v2cap.mp4"
    result = render_plan_slice(plan, diagnostics, v2_out, settings=s,
                               asset_paths=assets)
    assert result.frame_count == 60
    i1, i2 = v2v.probe_streams(s, v1_out), v2v.probe_streams(s, v2_out)
    assert abs(i1["video_duration"] - i2["video_duration"]) < 0.25
    from vidcraft.render import frames as _frames

    import numpy as np

    before, active, after = _frames.grab_frames(v2_out, [0.25, 1.0, 1.75])
    (reference,) = _frames.grab_frames(v1_out, [1.0])
    delta = np.abs(active.astype(int) - before.astype(int))
    assert delta.mean() > 1
    assert np.abs(after.astype(int) - before.astype(int)).mean() < 1
    assert np.abs(reference.astype(int) - active.astype(int)).mean() < 8

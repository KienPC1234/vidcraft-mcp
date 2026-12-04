"""Wave 8 Batch V2-plus: pin the deliberate refusals (no new stages).

Decision record (see docs/engineering/WAVE8_V2_PARITY.md, V2-plus section):

* Duck with an empty music bus keeps refusing (option (a)): v1 renders
  silent here (``ffmpeg_backend._mix_audio`` returns None -> mux without
  audio, mirrored by ``lowering`` ``DUCK_NO_VOICE`` warn + silent mux),
  so muxing silence-as-signal in v2 would look like a successful duck.
  The adapter refuses with ``UNSUPPORTED`` instead.
* Duck under a folded crossfade keeps refusing: the v1 post-xfade output
  clock (``_xfade_shift`` on audio delays) is unmodeled in the slice,
  so the combination names ``audio-over-xfade`` instead of mis-timing.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import Canvas, Clip, Project, Timebase, Track, Transition
from vidcraft.render.ir_v2 import validate_plan
from vidcraft.render.lowering import lower_project
from vidcraft.render.plan_to_slice import plan_to_slice

W, H = 160, 90


def _project(tracks: list[Track], **kwargs) -> Project:
    kwargs.setdefault("project_id", "prj_w8v2plus")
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


def _png(path: Path, color=(200, 60, 60), size=(160, 90)) -> Path:
    Image.new("RGB", size, color).save(path)
    return path


def test_duck_empty_music_bus_refuses_not_silent(tmp_path: Path) -> None:
    """Empty music bus: refuse (UNSUPPORTED), never mux silence-as-signal.

    The music bus holds only a still-image overlay bed: lowering counts
    it as music (so the ``duck`` node is emitted), but the adapter drops
    still beds exactly as v1 does — leaving the bus empty. v1 renders
    silent here; v2 refuses so a video-only output can never pass as a
    successful duck.
    """
    a = _png(tmp_path / "a.png")
    ov_img = _png(tmp_path / "ov.png", size=(480, 270))
    bed_v = tmp_path / "voice.wav"
    bed_v.write_bytes(b"\x00" * 64)
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("c1", "V1", duration=60, asset_id="img_a")]),
        Track(id="A1", type="audio", clips=[
            _clip("v", "A1", duration=60, asset_id="bed_v")]),
        Track(id="V2", type="overlay", clips=[
            _clip("ov", "V2", duration=60, asset_id="img_ov",
                  transform={"x": 0, "y": 0, "scale": 1.0})]),
    ])
    project.audio_duck = {"voice_track": "A1", "music_tracks": ["V2"]}
    plan, diagnostics = lower_project(
        project, asset_meta={"img_a": {"kind": "image"},
                             "img_ov": {"kind": "image"}})
    validate_plan(plan)
    # Lowering captures the duck (music bus = the overlay bed).
    assert next(n for n in plan.nodes if n.id == "duck").kind == "duck"
    with pytest.raises(DomainError) as exc:
        plan_to_slice(plan, diagnostics,
                      {"img_a": a, "img_ov": ov_img, "bed_v": bed_v})
    payload = exc.value.payload
    assert payload["code"] == "UNSUPPORTED"
    assert payload["location"]["feature"] == "audio-duck"
    assert payload["location"]["node"] == "duck"


def test_duck_under_xfade_refuses_naming_node_and_feature(
        tmp_path: Path) -> None:
    """Duck + folded crossfade: refuse, naming node and feature.

    Pins that the combination never silently drops the duck (or mis-times
    it on the unmodeled post-xfade audio clock): one UNSUPPORTED naming
    both the mux node and the ``audio-over-xfade`` feature.
    """
    a = _png(tmp_path / "a.png")
    bed_v = tmp_path / "voice.wav"
    bed_m = tmp_path / "music.wav"
    bed_v.write_bytes(b"\x00" * 64)
    bed_m.write_bytes(b"\x00" * 64)
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("c1", "V1", start=0, duration=45, asset_id="img_a"),
            _clip("c2", "V1", start=45, duration=45, asset_id="img_a")]),
        Track(id="A1", type="audio", clips=[
            _clip("v", "A1", start=0, duration=60, asset_id="bed_v")]),
        Track(id="A2", type="audio", clips=[
            _clip("m", "A2", start=0, duration=60, asset_id="bed_m")]),
    ], transitions=[Transition(id="transition.crossfade",
                               left_clip_id="c1", right_clip_id="c2",
                               duration_frames=10)])
    project.audio_duck = {"voice_track": "A1", "music_tracks": ["A2"]}
    plan, diagnostics = lower_project(
        project, asset_meta={"img_a": {"kind": "image"}})
    validate_plan(plan)
    with pytest.raises(DomainError) as exc:
        plan_to_slice(plan, diagnostics,
                      {"img_a": a, "bed_v": bed_v, "bed_m": bed_m})
    payload = exc.value.payload
    assert payload["code"] == "UNSUPPORTED"
    assert payload["location"]["feature"] == "audio-over-xfade"
    assert payload["location"]["node"] == "mux"

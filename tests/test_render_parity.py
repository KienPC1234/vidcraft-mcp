"""RenderIR parity harness: v1 (compiler+ffmpeg_backend) vs v2 (lowering).

No ffmpeg, no browser, no network. Every test lowers the SAME
:class:`Project` through the v1 compiler (``compile_project``) and the v2
lowerer (``lower_project``) and asserts the editorial semantics match.

Status vocabulary (see ``lowering.PARITY``)
-------------------------------------------
* ``promoted`` — v2 carries the full v1 semantics with no ``block``.
* ``captured`` — v2 carries the full v1 semantics as typed nodes/params but
  keeps a ``block`` because no v2 executor stage consumes them yet.

Nothing is promoted without harness proof, and v1 output is never changed
to match v2: promotion only ever removes a v2 ``block``.
"""
from __future__ import annotations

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
from vidcraft.render import compiler
from vidcraft.render.ir_v2 import validate_plan
from vidcraft.render.lowering import PARITY, lower_project
from vidcraft.render.transitions import NATIVE_XFADE


def _project(tracks: list[Track], **kwargs) -> Project:
    kwargs.setdefault("project_id", "prj_parity")
    return Project(
        timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=640, height=360),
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


def _codes(diagnostics: list[dict], severity: str | None = None) -> list[str]:
    return [d["code"] for d in diagnostics
            if severity is None or d["severity"] == severity]


def _executable(diagnostics: list[dict]) -> bool:
    return not any(d["severity"] == "block" for d in diagnostics)


def _v2_nodes(project: Project, **kwargs):
    plan, diagnostics = lower_project(
        project, asset_meta=kwargs.pop("asset_meta", {}), **kwargs)
    validate_plan(plan)
    return {n.id: n for n in plan.nodes}, diagnostics


# ---------------------------------------------------------------------------
# promoted: video / gaps
# ---------------------------------------------------------------------------

def test_parity_video_gaps_match_v1_segments() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", start=0, duration=30),
            _clip("v2", "V1", start=50, duration=30),
        ]),
    ])
    assert PARITY["video_gaps"] == "promoted"

    v1 = compiler.compile_project(project)
    v1_spans = [(n.start_frame, n.duration_frames, n.kind)
                for n in compiler.video_segments(v1)]

    nodes, diagnostics = _v2_nodes(project)
    assert _executable(diagnostics)
    leaves = sorted(
        ((n.start_frame, n.duration_frames,
          "gap" if n.kind == "color_source" else "video")
         for n in nodes.values()
         if n.kind in ("media_decode", "image_decode", "color_source")
         and n.id.split("_")[0] in ("gap", "v1", "v2")),
        key=lambda row: row[0])
    assert leaves == sorted(v1_spans)


def test_parity_gap_fill_is_black_and_total_matches() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1", duration=60)]),
    ])
    v1 = compiler.compile_project(project)
    nodes, diagnostics = _v2_nodes(project)
    assert _executable(diagnostics)
    assert nodes["encode"].duration_frames == sum(
        n.duration_frames for n in compiler.video_segments(v1))
    assert nodes["mux"].duration_frames == nodes["encode"].duration_frames


# ---------------------------------------------------------------------------
# promoted: full-plan overlays (+ overlay audio beds)
# ---------------------------------------------------------------------------

def test_parity_full_plan_overlay_matches_v1() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1", duration=60)]),
        Track(id="V2", type="overlay", clips=[
            _clip("ov", "V2", duration=60, asset_id="logo", src_in=5,
                  src_out=65),
        ]),
    ])
    assert PARITY["overlays_full_plan"] == "promoted"

    v1 = compiler.compile_project(project)
    v1_over = compiler.overlay_nodes(v1)
    assert len(v1_over) == 1

    nodes, diagnostics = _v2_nodes(project)
    assert _executable(diagnostics)
    over = nodes["ov"]
    assert (over.start_frame, over.duration_frames) == (
        v1_over[0].start_frame, v1_over[0].duration_frames)
    assert over.params["asset_id"] == v1_over[0].params["asset_id"]
    assert (over.params["src_in"], over.params["src_out"]) == (
        v1_over[0].params["src_in"], v1_over[0].params["src_in"] + 60)
    blend = nodes["blend_ov"]
    assert blend.inputs["over"] == "ov"
    # v1 parity: overlay video also feeds the audio bus as a bed.
    assert "ov~audio" in nodes
    assert nodes["ov~audio"].kind == "audio_decode"


def test_parity_partial_overlay_stays_captured() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1", duration=120)]),
        Track(id="V2", type="overlay", clips=[
            _clip("ov_mid", "V2", start=20, duration=60),
        ]),
    ])
    assert PARITY["overlays_partial_window"] == "captured"
    nodes, diagnostics = _v2_nodes(project)
    assert "OVERLAY_WINDOW_NOT_LOWERED" in _codes(diagnostics, "block")
    assert not _executable(diagnostics)
    # Timing is preserved on the standalone blend window (nothing dropped
    # silently: the block is what stops execution, not a re-time).
    assert (nodes["blend_ov_mid"].start_frame,
            nodes["blend_ov_mid"].duration_frames) == (20, 60)


# ---------------------------------------------------------------------------
# promoted/captured: captions (v1 libass burn source)
# ---------------------------------------------------------------------------

def test_parity_full_plan_caption_matches_clip_semantics() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1", duration=60)]),
        Track(id="T1", type="text", clips=[
            Clip(id="cap", asset_id="", track_id="T1", start_frame=0,
                 duration_frames=60, text="Sale đ ơ ư",
                 style_id="punchy_vi", font_family="Inter",
                 words=[{"text": "Sale", "start_ms": 0, "end_ms": 500}],
                 motion={"x": [{"frame": 0, "value": 100.0},
                               {"frame": 60, "value": 400.0}]}),
        ]),
    ])
    assert PARITY["captions_full_plan"] == "promoted"

    v1 = compiler.compile_project(project)
    assert any(n.kind == "text_ass" for n in v1.nodes)

    nodes, diagnostics = _v2_nodes(project)
    assert _executable(diagnostics)
    cap = nodes["cap"]
    assert cap.kind == "caption"
    assert cap.params["text"] == "Sale đ ơ ư"
    assert cap.params["style_id"] == "punchy_vi"
    assert cap.params["font_family"] == "Inter"
    assert cap.params["words"] == [
        {"text": "Sale", "start_ms": 0, "end_ms": 500}]
    assert cap.params["motion"]["x"][1]["value"] == 400.0
    assert (cap.start_frame, cap.duration_frames) == (0, 60)


def test_parity_partial_caption_preserves_base_span() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1", duration=120)]),
        Track(id="T1", type="text", clips=[
            _clip("cap_mid", "T1", start=20, duration=60, asset_id="",
                  text="Hello"),
        ]),
    ])
    assert PARITY["captions_partial_window"] == "promoted"
    nodes, diagnostics = _v2_nodes(project)
    assert _executable(diagnostics)
    assert nodes["blend_cap_mid"].duration_frames == 120
    assert "CAPTION_WINDOW_NOT_LOWERED" not in _codes(diagnostics, "block")
    assert nodes["cap_mid"].params["text"] == "Hello"
    assert (nodes["cap_mid"].start_frame,
            nodes["cap_mid"].duration_frames) == (20, 60)


# ---------------------------------------------------------------------------
# promoted/captured: adjustments (v1 full-frame grades)
# ---------------------------------------------------------------------------

def test_parity_full_plan_adjustment_matches_v1() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1", duration=60)]),
        Track(id="G1", type="adjustment", clips=[
            Clip(id="g1", asset_id="", track_id="G1", start_frame=0,
                 duration_frames=60,
                 effects=[EffectInstance(id="look.warm_vlog")]),
        ]),
    ])
    assert PARITY["adjustments_full_plan"] == "promoted"

    v1 = compiler.compile_project(project)
    v1_grades = compiler.adjustment_nodes(v1)
    assert len(v1_grades) == 1

    nodes, diagnostics = _v2_nodes(project)
    assert _executable(diagnostics)
    grade = nodes["g1"]
    assert grade.kind == "adjustment"
    assert grade.params["effects"] == v1_grades[0].params["effects"]
    assert grade.params["transform"] == v1_grades[0].params["transform"]
    # The grade chains onto the base (duration-preserving filter).
    assert nodes["encode"].inputs["frame"] == "g1"
    assert nodes["encode"].duration_frames == 60


def test_parity_partial_adjustment_stays_captured() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1", duration=120)]),
        Track(id="G1", type="adjustment", clips=[
            Clip(id="g_mid", asset_id="", track_id="G1", start_frame=20,
                 duration_frames=60,
                 effects=[EffectInstance(id="look.warm_vlog")]),
        ]),
    ])
    assert PARITY["adjustments_partial_window"] == "captured"
    nodes, diagnostics = _v2_nodes(project)
    assert "ADJUSTMENT_WINDOW_NOT_LOWERED" in _codes(diagnostics, "block")
    assert nodes["g_mid"].params["effects"] == [{"id": "look.warm_vlog",
                                                 "params": {}}]


# ---------------------------------------------------------------------------
# promoted: audio bus (EQ / fades / layout / space / speed)
# ---------------------------------------------------------------------------

def test_parity_audio_bus_params_match_v1() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1", duration=90)]),
        Track(id="A1", type="audio", clips=[
            _clip("a1", "A1", duration=90, asset_id="aud",
                  gain_db=-3.0, fade_in_frames=5, fade_out_frames=7,
                  audio_layout="mono",
                  eq={"low_db": 3.0, "hp_hz": 80},
                  audio_space={"echo": 0.4}),
        ]),
    ])
    assert PARITY["audio_bus"] == "promoted"

    v1 = compiler.compile_project(project)
    v1_audio = v1.audio_nodes[0]

    nodes, diagnostics = _v2_nodes(project)
    assert _executable(diagnostics)
    v2_audio = nodes["a1"]
    for key in ("asset_id", "src_in", "gain_db", "speed", "eq", "layout",
                "fade_in_frames", "fade_out_frames", "audio_space"):
        assert v2_audio.params[key] == v1_audio.params[key], key
    assert nodes["mux"].inputs["audio"] == "audio_mix_1" or \
        nodes["mux"].inputs["audio"] == "a1"


def test_parity_audio_gain_envelope_and_ramp_stay_captured() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1", duration=60)]),
        Track(id="A1", type="audio", clips=[
            _clip("a_env", "A1", asset_id="aud", duration=60,
                  motion={"gain": [{"frame": 0, "value": -6.0}]}),
            _clip("a_ramp", "A1", asset_id="aud", duration=60,
                  speed_curve=[{"frame": 0, "rate": 1.0},
                               {"frame": 30, "rate": 1.5}]),
        ]),
    ])
    assert PARITY["speed_curves"] == "captured"
    nodes, diagnostics = _v2_nodes(project)
    assert not _executable(diagnostics)
    blocks = {d["node_id"] for d in diagnostics if d["severity"] == "block"}
    assert {"a_env", "a_ramp"} <= blocks
    # Semantics are still captured verbatim on the decode nodes.
    assert nodes["a_env"].params["motion"] == {
        "gain": [{"frame": 0, "value": -6.0}]}
    assert nodes["a_ramp"].params["speed_curve"] == [
        {"frame": 0, "rate": 1.0}, {"frame": 30, "rate": 1.5}]


# ---------------------------------------------------------------------------
# captured: transitions (overlap model + native map)
# ---------------------------------------------------------------------------

def test_parity_transitions_capture_v1_overlap_and_native() -> None:
    project = _project(
        [
            Track(id="V1", type="video", clips=[
                _clip("v1", "V1", start=0, duration=60),
                _clip("v2", "V1", start=60, duration=60),
            ]),
        ],
        transitions=[Transition(id="transition.crossfade",
                                left_clip_id="v1", right_clip_id="v2",
                                duration_frames=12)],
    )
    assert PARITY["transitions"] == "captured"

    nodes, diagnostics = _v2_nodes(project)
    # Crossfade-family with sufficient handles is consumed exactly by the
    # plan->slice adapter (see tests/test_wave7_plan_to_slice.py): no
    # project-level block. The overlap node still carries the v1 rule.
    assert _executable(diagnostics), diagnostics
    node = nodes["tr_v1_v2"]
    assert node.kind == "transition"
    assert node.inputs == {"a": "v1", "b": "v2"}
    assert node.params["effect_id"] == "transition.crossfade"
    assert node.params["native_xfade"] == NATIVE_XFADE["transition.crossfade"]
    assert node.params["overlap"] is True
    assert node.params["duration_frames"] == 12
    # Overlap window: the tail of a joined to the head of b.
    assert (node.start_frame, node.duration_frames) == (48, 12)
    # The concat chain is untouched (v1 compat: no silent re-time).
    concat = next(n for n in nodes.values() if n.kind == "concat")
    assert (concat.start_frame, concat.duration_frames) == (0, 120)


def test_parity_wipe_and_overhandle_stay_blocked() -> None:
    wiped = _project(
        [
            Track(id="V1", type="video", clips=[
                _clip("v1", "V1", start=0, duration=60),
                _clip("v2", "V1", start=60, duration=60),
            ]),
        ],
        transitions=[Transition(id="transition.wipe_left",
                                left_clip_id="v1", right_clip_id="v2",
                                duration_frames=12)],
    )
    _, diagnostics = _v2_nodes(wiped)
    assert "UNSUPPORTED_FEATURE" in _codes(diagnostics, "block")
    assert not _executable(diagnostics)

    # Overlap at (not below) a side handle: the slice refuses with SCHEMA
    # where v1 would silently cut, so lowering keeps the block.
    short = _project(
        [
            Track(id="V1", type="video", clips=[
                _clip("v1", "V1", start=0, duration=10),
                _clip("v2", "V1", start=10, duration=30),
            ]),
        ],
        transitions=[Transition(id="transition.crossfade",
                                left_clip_id="v1", right_clip_id="v2",
                                duration_frames=10)],
    )
    _, diagnostics = _v2_nodes(short)
    assert "UNSUPPORTED_FEATURE" in _codes(diagnostics, "block")
    assert not _executable(diagnostics)


# ---------------------------------------------------------------------------
# captured: ducking + loudness (project audio policy)
# ---------------------------------------------------------------------------

def test_parity_duck_buses_match_v1_grouping() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1", duration=90)]),
        Track(id="A1", type="audio", clips=[
            _clip("voice", "A1", duration=90, asset_id="v"),
        ]),
        Track(id="A2", type="audio", clips=[
            _clip("music", "A2", duration=90, asset_id="m"),
        ]),
    ])
    project.audio_duck = {"voice_track": "A1", "music_tracks": ["A2"],
                          "threshold_db": -25, "ratio": 6.0,
                          "attack_ms": 20, "release_ms": 400}
    assert PARITY["audio_duck"] == "captured"

    nodes, diagnostics = _v2_nodes(project)
    assert "UNSUPPORTED_FEATURE" in _codes(diagnostics, "block")
    duck = nodes["duck"]
    assert duck.kind == "duck"
    # v1 grouping: voice track keys compression of everything else.
    assert nodes[duck.inputs["voice"]].params["asset_id"] == "v"
    assert nodes[duck.inputs["music"]].params["asset_id"] == "m"
    assert duck.params["threshold_db"] == -25
    assert duck.params["ratio"] == 6.0
    assert duck.params["attack_ms"] == 20
    assert duck.params["release_ms"] == 400
    assert nodes["mux"].inputs["audio"] == "duck"


def test_parity_duck_without_music_renders_silent_like_v1() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1", duration=60)]),
        Track(id="A1", type="audio", clips=[
            _clip("voice", "A1", duration=60, asset_id="v"),
        ]),
    ])
    project.audio_duck = {"voice_track": "A1", "music_tracks": ["A2"]}
    nodes, diagnostics = _v2_nodes(project)
    assert "DUCK_NO_VOICE" in _codes(diagnostics, "warn")
    assert "audio" not in nodes["mux"].inputs


def test_parity_loudness_params_match_v1_policy() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1", duration=60)]),
        Track(id="A1", type="audio", clips=[
            _clip("a1", "A1", duration=60, asset_id="aud"),
        ]),
    ])
    project.audio_loudness = {"target_lufs": -16.0, "true_peak": -1.5,
                              "mode": "two_pass"}
    assert PARITY["audio_loudness"] == "captured"

    nodes, diagnostics = _v2_nodes(project)
    assert "UNSUPPORTED_FEATURE" in _codes(diagnostics, "block")
    loud = nodes["loudness"]
    assert loud.kind == "loudness"
    assert loud.params == {"target_lufs": -16.0, "true_peak": -1.5,
                           "mode": "two_pass"}
    assert nodes["mux"].inputs["audio"] == "loudness"


# ---------------------------------------------------------------------------
# captured: clip look stacks (effects / motion / masks / transform / speed)
# ---------------------------------------------------------------------------

def test_parity_effect_stack_matches_v1_picture_order() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", duration=60,
                  effects=[EffectInstance(id="look.warm_vlog")],
                  transform={"mode": "fill", "blend": "screen"},
                  motion={"opacity": [{"frame": 0, "value": 0.0},
                                      {"frame": 15, "value": 1.0}]},
                  masks=[{"id": "m1", "shape": "rect"}]),
        ]),
    ])
    assert PARITY["clip_effects"] == "captured"
    assert PARITY["clip_motion_masks_transform"] == "captured"

    v1 = compiler.compile_project(project)
    v1_video = [n for n in compiler.video_segments(v1)
                if n.kind == "video"][0]

    nodes, diagnostics = _v2_nodes(project)
    assert "UNSUPPORTED_FEATURE" in _codes(diagnostics, "block")
    fx = nodes["fx_v1"]
    assert fx.kind == "effect"
    assert fx.inputs == {"frame": "v1"}
    assert fx.params["effects"] == v1_video.params["effects"]
    assert fx.params["transform"] == v1_video.params["transform"]
    assert fx.params["motion"] == v1_video.params["motion"]
    assert fx.params["masks"] == v1_video.params["masks"]
    # The grade wraps the source in the concat chain (duration-preserving).
    assert (fx.start_frame, fx.duration_frames) == (0, 60)


def test_parity_speed_curve_lives_on_the_decode() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", duration=60, speed=2.0,
                  speed_curve=[{"frame": 0, "rate": 1.0},
                               {"frame": 30, "rate": 2.0}],
                  speed_interp="hold"),
        ]),
    ])
    v1 = compiler.compile_project(project)
    v1_video = [n for n in compiler.video_segments(v1)
                if n.kind == "video"][0]

    nodes, diagnostics = _v2_nodes(project)
    assert "UNSUPPORTED_FEATURE" in _codes(diagnostics, "block")
    src = nodes["v1"]
    assert src.params["speed_curve"] == v1_video.params["speed_curve"]
    assert src.params["speed_interp"] == v1_video.params["speed_interp"]
    assert src.params["speed"] == v1_video.params["speed"]


# ---------------------------------------------------------------------------
# captured: VCM (shape nodes, browser stage still v1)
# ---------------------------------------------------------------------------

def test_parity_vcm_nodes_match_mount_windows() -> None:
    vcm = VcmRef(module_id="org.example.intro",
                 module_hash="sha256:" + "b" * 64, entrypoint="scene",
                 local_offset_frames=7)
    project = _project([
        Track(id="V1", type="video", clips=[
            Clip(id="c1", asset_id="", track_id="V1", start_frame=10,
                 duration_frames=60, src_in=2, src_out=62, vcm=vcm),
        ]),
    ])
    assert PARITY["vcm"] == "captured"
    nodes, diagnostics = _v2_nodes(project)
    assert "VCM_RENDER_NOT_IMPLEMENTED" in _codes(diagnostics, "block")
    assert nodes["c1"].kind == "code_scene"
    assert nodes["c1"].params["module_id"] == "org.example.intro"
    assert nodes["c1"].params["local_offset_frames"] == 7


# ---------------------------------------------------------------------------
# promoted: nested inline (reference, no copy; parent timing wins)
# ---------------------------------------------------------------------------

def _nested_projects() -> tuple[Project, dict[str, Project]]:
    nested = _project([
        Track(id="V1", type="video", clips=[
            _clip("n1", "V1", start=0, duration=30, asset_id="nest_a"),
            _clip("n2", "V1", start=30, duration=30, asset_id="nest_b"),
        ]),
        Track(id="A1", type="audio", clips=[
            _clip("na", "A1", start=0, duration=60, asset_id="nest_au"),
        ]),
    ], project_id="nested")
    parent = _project([
        Track(id="V1", type="video", clips=[
            Clip(id="mount", asset_id="", track_id="V1", start_frame=10,
                 duration_frames=60, src_in=0, src_out=60,
                 sequence_id="nested"),
        ]),
    ], project_id="parent")
    return parent, {"nested": nested}


def test_parity_nested_inline_matches_v1_compiler() -> None:
    parent, seqs = _nested_projects()
    assert PARITY["nested_inline"] == "promoted"

    v1 = compiler.compile_project(parent, seqs)
    v1_inlined = {n.id: (n.start_frame, n.duration_frames)
                  for n in compiler.video_segments(v1)
                  if "~" in n.id}
    v1_audio = {n.id: (n.start_frame, n.duration_frames)
                for n in v1.audio_nodes if "~" in n.id}

    nodes, diagnostics = _v2_nodes(parent, sequences=seqs)
    assert _executable(diagnostics), diagnostics
    v2_video = {nid: (n.start_frame, n.duration_frames)
                for nid, n in nodes.items()
                if nid.startswith("mount~")
                and n.kind in ("media_decode", "image_decode")}
    v2_audio = {nid: (n.start_frame, n.duration_frames)
                for nid, n in nodes.items()
                if nid.startswith("mount~") and n.kind == "audio_decode"}
    assert v2_video == v1_inlined
    assert v2_audio == v1_audio


def test_parity_nested_without_sequences_keeps_legacy_block() -> None:
    parent, _ = _nested_projects()
    _, diagnostics = _v2_nodes(parent)
    assert "UNSUPPORTED_FEATURE" in _codes(diagnostics, "block")
    assert not _executable(diagnostics)


# ---------------------------------------------------------------------------
# promoted: delivery span + profile passthrough
# ---------------------------------------------------------------------------

def test_parity_delivery_span_and_profile_passthrough() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1", duration=60)]),
    ])
    assert PARITY["delivery_span"] == "promoted"
    delivery = {"codec": "h264", "container": "mp4", "crf": 18}
    plan, diagnostics = lower_project(project, asset_meta={}, delivery=delivery)
    validate_plan(plan)
    assert _executable(diagnostics)
    nodes = {n.id: n for n in plan.nodes}
    assert nodes["encode"].duration_frames == 60
    assert nodes["mux"].duration_frames == 60
    assert nodes["encode"].params["delivery"] == delivery
    assert nodes["mux"].params["delivery"] == delivery


# ---------------------------------------------------------------------------
# matrix gate: every PARITY entry is proved by this file
# ---------------------------------------------------------------------------

def test_parity_matrix_covers_all_features() -> None:
    assert set(PARITY) == {
        "video_gaps", "overlays_full_plan", "captions_full_plan",
        "adjustments_full_plan", "audio_bus", "nested_inline",
        "delivery_span", "overlays_partial_window",
        "captions_partial_window", "adjustments_partial_window",
        "transitions", "audio_duck", "audio_loudness", "clip_effects",
        "clip_motion_masks_transform", "speed_curves", "vcm",
    }
    assert set(PARITY.values()) <= {"promoted", "captured"}

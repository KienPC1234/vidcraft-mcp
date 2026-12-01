"""Golden tests for flat timeline -> RenderPlanV2 lowering and render_compile.

No ffmpeg, no browser, no network. Plans are built from Project models directly;
the one MCP test writes a timeline into a temp Settings workspace.
"""
from __future__ import annotations

import hashlib

import pytest

from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import (
    Canvas,
    Clip,
    EffectInstance,
    Project,
    Timebase,
    Track,
    VcmRef,
)
from vidcraft.render.ir_v2 import validate_plan
from vidcraft.render.lowering import lower_project
from vidcraft.settings import Settings
from vidcraft.storage.store import save_revision


def _project(tracks: list[Track], *, project_id: str = "prj_compile",
             revision: int = 3) -> Project:
    return Project(
        project_id=project_id,
        revision=revision,
        timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=640, height=360),
        tracks=tracks,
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


def _raw_only_project() -> Project:
    return _project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1")]),
    ])


def test_raw_vcm_overlay_and_audio_plan() -> None:
    vcm = VcmRef(
        module_id="org.example.card",
        module_hash="sha256:" + "a" * 64,
        entrypoint="card",
        props={"title": "Laptop"},
        bindings={"product_video": "vid_raw"},
    )
    project = _project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1", duration=90)]),
        Track(id="V2", type="overlay", clips=[
            Clip(id="ov1", asset_id="", track_id="V2", start_frame=15,
                 duration_frames=30, vcm=vcm),
        ]),
        Track(id="A1", type="audio", clips=[
            _clip("a1", "A1", duration=90, asset_id="aud_voice"),
            _clip("a2", "A1", duration=90, asset_id="aud_music"),
        ]),
    ])
    meta = {
        "vid_raw": {"kind": "video"},
        "aud_voice": {"kind": "audio"},
        "aud_music": {"kind": "audio"},
    }

    plan, diagnostics = lower_project(project, asset_meta=meta)

    validate_plan(plan)
    kinds = {node.kind for node in plan.nodes}
    assert {"media_decode", "code_overlay", "blend", "audio_decode",
            "audio_mix", "encode", "mux"} <= kinds
    vcm_blocks = [d for d in diagnostics
                  if d["code"] == "VCM_RENDER_NOT_IMPLEMENTED"
                  and d["severity"] == "block"]
    assert vcm_blocks and vcm_blocks[0]["node_id"] == "ov1"
    assert _executable(diagnostics) is False
    assert plan.outputs == ["mux"]
    assert plan.diagnostics == []


def test_raw_only_project_is_executable() -> None:
    plan, diagnostics = lower_project(
        _raw_only_project(), asset_meta={"asset_raw": {"kind": "video"}})

    validate_plan(plan)
    assert _executable(diagnostics) is True
    assert "VCM_RENDER_NOT_IMPLEMENTED" not in _codes(diagnostics)
    assert plan.outputs == ["mux"]
    assert [n.kind for n in plan.nodes].count("media_decode") == 1


def test_two_raw_clips_use_concat() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", start=0, duration=30),
            _clip("v2", "V1", start=30, duration=30),
        ]),
    ])

    plan, diagnostics = lower_project(
        project, asset_meta={"asset_raw": {"kind": "video"}})

    validate_plan(plan)
    concat = next(n for n in plan.nodes if n.kind == "concat")
    assert concat.inputs == {"a": "v1", "b": "v2"}
    assert (concat.start_frame, concat.duration_frames) == (0, 60)
    assert _executable(diagnostics) is True


def test_gap_between_clips_becomes_color_source() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", start=10, duration=20),
            _clip("v2", "V1", start=40, duration=20),
        ]),
    ])

    plan, _ = lower_project(
        project, asset_meta={"asset_raw": {"kind": "video"}})

    validate_plan(plan)
    gaps = {n.id: n for n in plan.nodes
            if n.kind == "color_source" and n.id.startswith("gap_")}
    assert gaps["gap_0_10"].params["color"] == "#000000"
    assert gaps["gap_30_40"].start_frame == 30
    assert gaps["gap_30_40"].duration_frames == 10


def test_unsupported_clip_feature_blocks_but_keeps_source() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", effects=[EffectInstance(id="look.warm_vlog")]),
        ]),
    ])

    plan, diagnostics = lower_project(
        project, asset_meta={"asset_raw": {"kind": "video"}})

    validate_plan(plan)
    blocks = [d for d in diagnostics
              if d["code"] == "UNSUPPORTED_FEATURE" and d["severity"] == "block"]
    assert blocks and blocks[0]["node_id"] == "v1"
    assert _executable(diagnostics) is False
    assert any(n.id == "v1" and n.kind == "media_decode" for n in plan.nodes)


def test_full_range_matches_no_args() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", start=10, duration=20),
            _clip("v2", "V1", start=40, duration=20),
        ]),
    ])
    meta = {"asset_raw": {"kind": "video"}}
    full, full_diagnostics = lower_project(project, asset_meta=meta)
    sliced, sliced_diagnostics = lower_project(
        project, asset_meta=meta,
        range_start=0, range_end=project.duration_frames())

    validate_plan(sliced)
    assert sliced.model_dump() == full.model_dump()
    assert sliced_diagnostics == full_diagnostics
    assert "RANGE_NOT_APPLIED" not in _codes(full_diagnostics + sliced_diagnostics)


def test_mid_range_across_two_clips_is_relative_with_advanced_src_in() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", start=0, duration=60, src_in=0, src_out=60),
            _clip("v2", "V1", start=60, duration=60, src_in=10, src_out=70),
        ]),
    ])

    plan, diagnostics = lower_project(
        project, asset_meta={"asset_raw": {"kind": "video"}},
        range_start=30, range_end=90)

    validate_plan(plan)
    nodes = {n.id: n for n in plan.nodes}
    # v1 loses its first 30 project frames, so it starts at plan 0.
    assert (nodes["v1"].start_frame, nodes["v1"].duration_frames) == (0, 30)
    assert nodes["v1"].params["src_in"] == 30
    assert nodes["v1"].params["src_out"] == 60
    # v2 begins exactly at the range start, so plan 0 maps to project 60.
    assert (nodes["v2"].start_frame, nodes["v2"].duration_frames) == (30, 30)
    assert nodes["v2"].params["src_in"] == 10
    assert nodes["v2"].params["src_out"] == 40
    concat = next(n for n in plan.nodes if n.kind == "concat")
    assert (concat.start_frame, concat.duration_frames) == (0, 60)
    assert _executable(diagnostics)


def test_range_inside_one_clip_emits_single_adjusted_decode() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", start=0, duration=120, src_in=20, src_out=140),
        ]),
    ])

    plan, diagnostics = lower_project(
        project, asset_meta={"asset_raw": {"kind": "video"}},
        range_start=40, range_end=80)

    validate_plan(plan)
    decodes = [n for n in plan.nodes if n.kind == "media_decode"]
    assert len(decodes) == 1
    node = decodes[0]
    assert (node.start_frame, node.duration_frames) == (0, 40)
    assert node.params["src_in"] == 60
    assert node.params["src_out"] == 100
    assert not any(n.kind == "concat" for n in plan.nodes)
    assert _executable(diagnostics)


def test_range_starting_in_gap_emits_black_at_zero() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", start=50, duration=30),
        ]),
    ])

    plan, _ = lower_project(
        project, asset_meta={"asset_raw": {"kind": "video"}},
        range_start=20, range_end=80)

    validate_plan(plan)
    gap = next(n for n in plan.nodes
               if n.kind == "color_source" and n.id.startswith("gap_"))
    assert (gap.start_frame, gap.duration_frames) == (0, 30)
    clip = next(n for n in plan.nodes if n.id == "v1")
    assert (clip.start_frame, clip.duration_frames) == (30, 30)
    assert clip.params["src_in"] == 0


def test_range_clips_both_edges_of_sources() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", start=0, duration=60),
            _clip("v2", "V1", start=80, duration=60),
        ]),
    ])
    meta = {"asset_raw": {"kind": "video"}}

    # Range ends mid-way through v1.
    plan_a, _ = lower_project(project, asset_meta=meta,
                              range_start=0, range_end=40)
    validate_plan(plan_a)
    a = next(n for n in plan_a.nodes if n.id == "v1")
    assert (a.start_frame, a.duration_frames) == (0, 40)
    assert (a.params["src_in"], a.params["src_out"]) == (0, 40)

    # Range starts in the gap after v1 and trims v2's left edge.
    plan_b, _ = lower_project(project, asset_meta=meta,
                              range_start=100, range_end=120)
    validate_plan(plan_b)
    assert "v1" not in {n.id for n in plan_b.nodes}
    b = next(n for n in plan_b.nodes if n.id == "v2")
    assert (b.start_frame, b.duration_frames) == (0, 20)
    assert (b.params["src_in"], b.params["src_out"]) == (20, 40)


def test_range_tail_after_last_base_clip_is_padded_black() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", start=0, duration=60),
            _clip("v2", "V1", start=120, duration=60),
        ]),
    ])

    plan, diagnostics = lower_project(
        project, asset_meta={"asset_raw": {"kind": "video"}},
        range_start=0, range_end=90)

    validate_plan(plan)
    nodes = {n.id: n for n in plan.nodes}
    assert "v2" not in nodes
    assert (nodes["v1"].start_frame, nodes["v1"].duration_frames) == (0, 60)
    tail = nodes["black_tail_60_90"]
    assert tail.kind == "color_source"
    assert (tail.start_frame, tail.duration_frames) == (60, 30)
    concat = nodes["concat_tail_60_90"]
    assert concat.inputs == {"a": "v1", "b": "black_tail_60_90"}
    assert (concat.start_frame, concat.duration_frames) == (0, 90)
    assert nodes["encode"].duration_frames == 90
    assert nodes["mux"].duration_frames == 90
    assert _executable(diagnostics)


def test_range_tail_with_relative_start_is_padded_black() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", start=0, duration=60),
            _clip("v2", "V1", start=120, duration=60),
        ]),
    ])

    plan, _ = lower_project(
        project, asset_meta={"asset_raw": {"kind": "video"}},
        range_start=30, range_end=90)

    validate_plan(plan)
    nodes = {n.id: n for n in plan.nodes}
    assert (nodes["v1"].start_frame, nodes["v1"].duration_frames) == (0, 30)
    assert (nodes["v1"].params["src_in"], nodes["v1"].params["src_out"]) == (30, 60)
    tail = nodes["black_tail_30_60"]
    assert tail.kind == "color_source"
    assert (tail.start_frame, tail.duration_frames) == (30, 30)
    concat = nodes["concat_tail_30_60"]
    assert concat.inputs == {"a": "v1", "b": "black_tail_30_60"}
    assert (concat.start_frame, concat.duration_frames) == (0, 60)
    assert nodes["encode"].duration_frames == 60
    assert nodes["mux"].duration_frames == 60


def test_overlay_and_audio_clips_are_clipped_and_outside_clips_dropped() -> None:
    outside_overlay = _clip(
        "ov_out", "V2", start=5, duration=10,
        effects=[EffectInstance(id="look.warm_vlog")])
    outside_audio = _clip(
        "a_out", "A1", start=5, duration=10, asset_id="aud",
        motion={"gain": [{"frame": 0, "value": -6.0}]})
    project = _project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1", duration=120)]),
        Track(id="V2", type="overlay", clips=[
            outside_overlay,
            _clip("ov_in", "V2", start=20, duration=60, src_in=5, src_out=65),
        ]),
        Track(id="A1", type="audio", clips=[
            outside_audio,
            _clip("a_in", "A1", start=20, duration=60, asset_id="aud", src_in=5,
                  src_out=65),
        ]),
    ])

    plan, diagnostics = lower_project(
        project, asset_meta={"asset_raw": {"kind": "video"}},
        range_start=40, range_end=100)

    validate_plan(plan)
    nodes = {n.id: n for n in plan.nodes}
    assert "ov_out" not in nodes and "a_out" not in nodes
    assert not any(d["node_id"] in {"ov_out", "a_out"} for d in diagnostics)

    assert (nodes["ov_in"].start_frame, nodes["ov_in"].duration_frames) == (0, 40)
    assert (nodes["ov_in"].params["src_in"],
            nodes["ov_in"].params["src_out"]) == (25, 65)
    blend = nodes["blend_ov_in"]
    assert (blend.start_frame, blend.duration_frames) == (0, 40)

    assert (nodes["a_in"].start_frame, nodes["a_in"].duration_frames) == (0, 40)
    assert nodes["a_in"].params["src_in"] == 25


def test_partial_overlay_window_blocks_instead_of_dropping_base_frames() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1", duration=120)]),
        Track(id="V2", type="overlay", clips=[
            _clip("ov_mid", "V2", start=20, duration=60),
        ]),
    ])

    plan, diagnostics = lower_project(
        project, asset_meta={"asset_raw": {"kind": "video"}})

    validate_plan(plan)
    blocks = [d for d in diagnostics
              if d["code"] == "OVERLAY_WINDOW_NOT_LOWERED"]
    assert blocks and blocks[0]["node_id"] == "ov_mid"
    assert _executable(diagnostics) is False


def test_full_plan_overlay_stays_executable() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1", duration=60)]),
        Track(id="V2", type="overlay", clips=[
            _clip("ov_full", "V2", start=0, duration=60),
        ]),
    ])

    plan, diagnostics = lower_project(
        project, asset_meta={"asset_raw": {"kind": "video"}})

    validate_plan(plan)
    assert _executable(diagnostics) is True
    blend = next(n for n in plan.nodes if n.kind == "blend")
    assert (blend.start_frame, blend.duration_frames) == (0, 60)


def test_vcm_clips_in_range_emit_code_nodes_and_block() -> None:
    base_vcm = VcmRef(
        module_id="org.example.intro", module_hash="sha256:" + "b" * 64,
        entrypoint="scene", local_offset_frames=7)
    overlay_vcm = VcmRef(
        module_id="org.example.card", module_hash="sha256:" + "c" * 64,
        entrypoint="card")
    project = _project([
        Track(id="V1", type="video", clips=[
            Clip(id="c1", asset_id="", track_id="V1", start_frame=10,
                 duration_frames=60, src_in=2, src_out=62, vcm=base_vcm),
        ]),
        Track(id="V2", type="overlay", clips=[
            Clip(id="ov1", asset_id="", track_id="V2", start_frame=30,
                 duration_frames=40, vcm=overlay_vcm),
        ]),
    ])

    plan, diagnostics = lower_project(project, range_start=20, range_end=50)

    validate_plan(plan)
    nodes = {n.id: n for n in plan.nodes}
    assert nodes["c1"].kind == "code_scene"
    assert (nodes["c1"].start_frame, nodes["c1"].duration_frames) == (0, 30)
    assert (nodes["c1"].params["src_in"], nodes["c1"].params["src_out"]) == (12, 42)
    assert nodes["c1"].params["local_offset_frames"] == 7
    assert nodes["ov1"].kind == "code_overlay"
    assert (nodes["ov1"].start_frame, nodes["ov1"].duration_frames) == (10, 20)
    assert {d["node_id"] for d in diagnostics
            if d["code"] == "VCM_RENDER_NOT_IMPLEMENTED"} == {"c1", "ov1"}


@pytest.mark.parametrize("start,end", [
    (-1, 10),
    (30, 30),
    (40, 20),
    (60, None),
    (0, 999),
    (0.5, 10),
    (0, "10"),
    (True, 10),
])
def test_invalid_ranges_raise_schema(start, end) -> None:
    project = _raw_only_project()

    with pytest.raises(DomainError) as caught:
        lower_project(project, range_start=start, range_end=end)

    payload = caught.value.payload
    assert payload["code"] == "SCHEMA"
    assert set(payload["location"]) >= {"range_start", "range_end", "duration"}


def test_audio_gain_envelope_and_speed_curve_block() -> None:
    envelope = _clip("a_env", "A1", asset_id="aud", duration=60,
                     motion={"gain": [{"frame": 0, "value": -6.0}]})
    ramp = _clip("a_ramp", "A1", asset_id="aud", duration=60,
                 speed_curve=[{"frame": 0, "rate": 1.0},
                              {"frame": 30, "rate": 1.5}])
    project = _project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1")]),
        Track(id="A1", type="audio", clips=[envelope, ramp]),
    ])

    _, diagnostics = lower_project(project)

    blocks = [d for d in diagnostics if d["severity"] == "block"]
    assert {d["node_id"] for d in blocks} >= {"a_env", "a_ramp"}
    assert not _executable(diagnostics)


def test_muted_audio_track_is_skipped() -> None:
    project = _project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1")]),
        Track(id="A1", type="audio", muted=True,
              clips=[_clip("a1", "A1", asset_id="aud")]),
    ])

    plan, diagnostics = lower_project(project)

    assert "a1" not in {n.id for n in plan.nodes}
    assert not any(n.kind == "audio_mix" for n in plan.nodes)
    assert _executable(diagnostics)
    mux = next(n for n in plan.nodes if n.kind == "mux")
    assert "audio" not in mux.inputs


def test_project_audio_duck_and_loudness_block() -> None:
    project = _project([Track(id="V1", type="video", clips=[_clip("v1", "V1")])])
    project.audio_duck = {"voice_track": "A1", "music_tracks": ["A2"]}
    project.audio_loudness = {"target_lufs": -14.0}

    _, diagnostics = lower_project(project)

    codes = [d["code"] for d in diagnostics]
    assert codes.count("UNSUPPORTED_FEATURE") >= 2
    assert all(d["severity"] == "block" for d in diagnostics
               if d["code"] == "UNSUPPORTED_FEATURE")
    assert not _executable(diagnostics)


def test_mcp_render_compile_dry_run_and_deterministic_plan_id(
        monkeypatch, tmp_path) -> None:
    import vidcraft.mcp.server as m

    settings = Settings(data_dir=tmp_path / "ws")
    monkeypatch.setattr(m, "SETTINGS", settings)
    project = _raw_only_project()
    save_revision(settings, project)

    first = m.render_compile(m.RenderCompileIn(project_id=project.project_id))
    second = m.render_compile(m.RenderCompileIn(project_id=project.project_id))

    assert first["ok"] and second["ok"]
    data = first["data"]
    assert data["timeline_revision"] == project.revision
    assert data["outputs"] == ["mux"]
    assert data["range_frames"] == [0, 60]
    assert data["plan_frames"] == [0, 60]
    assert data["profile"] == "preview"
    assert data["executable"] is True
    assert data["backends"] == ["ffmpeg"]
    assert data["cache"]["reusable_nodes"] == 0
    assert data["cache"]["invalidated_nodes"] == data["node_count"]
    assert data["cache"]["segments"] >= 1
    assert data["cache"]["cached_segments"] == 0
    assert data["cache"]["missing_segments"] == data["cache"]["segments"]
    assert data["estimated_peak_memory_mb"] is None
    assert "VCM_RENDER_NOT_IMPLEMENTED" not in _codes(data["diagnostics"])

    plan, _ = lower_project(
        project, asset_meta={})
    expected = hashlib.sha256(plan.model_dump_json().encode("utf-8")).hexdigest()[:16]
    assert data["plan_id"] == expected
    assert second["data"]["plan_id"] == expected

    refused = m.render_compile(m.RenderCompileIn(project_id=project.project_id,
                                                 dry_run=False))
    assert refused["ok"] is False
    assert refused["error"]["code"] == "UNSUPPORTED"


def test_mcp_render_compile_reports_range_and_plan_frames(
        monkeypatch, tmp_path) -> None:
    import vidcraft.mcp.server as m

    settings = Settings(data_dir=tmp_path / "ws")
    monkeypatch.setattr(m, "SETTINGS", settings)
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", start=0, duration=60),
            _clip("v2", "V1", start=60, duration=60),
        ]),
    ])
    save_revision(settings, project)

    result = m.render_compile(m.RenderCompileIn(
        project_id=project.project_id, range_start=30, range_end=90))

    assert result["ok"]
    data = result["data"]
    assert data["range_frames"] == [30, 90]
    assert data["plan_frames"] == [0, 60]
    sliced, _ = lower_project(
        project, asset_meta={}, range_start=30, range_end=90)
    validate_plan(sliced)
    assert data["node_count"] == len(sliced.nodes)
    expected = hashlib.sha256(
        sliced.model_dump_json().encode("utf-8")).hexdigest()[:16]
    assert data["plan_id"] == expected


def test_mcp_render_compile_reports_resolved_range_with_trailing_gap(
        monkeypatch, tmp_path) -> None:
    import vidcraft.mcp.server as m

    settings = Settings(data_dir=tmp_path / "ws")
    monkeypatch.setattr(m, "SETTINGS", settings)
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", start=0, duration=60),
            _clip("v2", "V1", start=200, duration=60),
        ]),
    ])
    save_revision(settings, project)

    result = m.render_compile(m.RenderCompileIn(
        project_id=project.project_id, range_start=30, range_end=120))

    assert result["ok"]
    data = result["data"]
    # The reported end is the resolved project range; lowering pads the
    # trailing gap with black so the graph covers that full range too.
    assert data["range_frames"] == [30, 120]
    assert data["plan_frames"] == [0, 90]
    sliced, _ = lower_project(
        project, asset_meta={}, range_start=30, range_end=120)
    validate_plan(sliced)
    assert max(n.start_frame + n.duration_frames for n in sliced.nodes) == 90
    assert any(n.id == "black_tail_30_90" for n in sliced.nodes)

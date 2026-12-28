"""Wave-2 verification: facade routing (E), MCP routing (F), RenderIR parity (G).

Characterization tests: they assert the *current, verified* structure so that
future migrations must update these files deliberately. No ffmpeg, no browser,
no network — every test here is pure Python over the timeline/render models.

* (E) every op in ``domain.operations`` routes to exactly one typed handler;
  ``apply_ops`` signature/behavior preserved; ``transaction.py`` is a facade.
* (F) ``mcp/server.py`` contains no tool logic (registration + delegation
  only); every README tool resolves to ``mcp/tools/*``; one envelope shape.
* (G) feature-parity matrix v1 (``compiler`` + ``ffmpeg_backend``) vs v2
  (``lowering``): the authoritative matrix plus differential checks through
  both paths on the same timelines.
"""

from __future__ import annotations

import ast
import inspect
import re
import typing
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "vidcraft"

# ---------------------------------------------------------------------------
# (E) facade routing
# ---------------------------------------------------------------------------

HANDLER_MODULES = ("audio", "clips", "edit", "effects", "motion", "structure", "text")


def _op_tags() -> set[str]:
    """Op tags from the ``Op`` discriminated union (what the API accepts)."""
    from vidcraft.domain import operations as ops

    tags: set[str] = set()

    def _walk(tp) -> None:
        for arg in typing.get_args(tp):
            if isinstance(arg, type) and hasattr(arg, "model_fields"):
                fields = arg.model_fields
                if "op" in fields:
                    default = fields["op"].default
                    if isinstance(default, str):
                        tags.add(default)
            else:
                _walk(arg)

    _walk(ops.Op)
    return tags


def _dispatched_kinds() -> set[str]:
    """Op kinds the coordinator dispatches (``kind == "..."`` branches)."""
    text = (SRC / "timeline" / "handlers" / "coordinator.py").read_text(encoding="utf-8")
    return set(re.findall(r'kind\s*==\s*"([^"]+)"', text))


def test_op_tags_match_coordinator_dispatch_exactly() -> None:
    """Every accepted op routes to exactly one branch; no branch is orphaned."""
    tags = _op_tags()
    dispatched = _dispatched_kinds()
    assert tags, "expected at least one op tag in domain.operations"
    assert dispatched, "expected at least one dispatch branch in coordinator"
    assert tags == dispatched, (
        f"routing drift: untagged branches={sorted(dispatched - tags)} "
        f"undispatched ops={sorted(tags - dispatched)}"
    )


def test_every_handler_is_wired_and_every_wire_resolves() -> None:
    """Each ``handle_*`` defined in a handler family is called by the
    coordinator, and each ``handle_*`` the coordinator calls is defined."""
    import importlib

    defined: set[str] = set()
    for mod in HANDLER_MODULES:
        module = importlib.import_module(f"vidcraft.timeline.handlers.{mod}")
        defined |= {n for n in dir(module) if n.startswith("handle_")}
    assert defined, "expected handler functions in handler families"
    coord = (SRC / "timeline" / "handlers" / "coordinator.py").read_text(encoding="utf-8")
    called = set(re.findall(r"\b(handle_\w+)\b", coord))
    assert defined <= called, f"dead handlers (defined, never dispatched): {sorted(defined - called)}"
    assert called <= defined, f"phantom handlers (dispatched, not defined): {sorted(called - defined)}"


def test_apply_ops_signature_and_envelope_preserved() -> None:
    """``apply_ops(project, ops)`` keeps its signature, impact shape, and the
    unknown-op error contract (UNSUPPORTED + op_index/op location)."""
    from vidcraft.domain.errors import DomainError
    from vidcraft.domain.models import Canvas, Project, Timebase, Track
    from vidcraft.timeline.handlers.coordinator import apply_ops

    assert list(inspect.signature(apply_ops).parameters) == ["project", "ops"]
    project = Project(
        project_id="wave2_sig", timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=640, height=360), tracks=[Track(id="V1", type="video", clips=[])],
    )
    nxt, impact = apply_ops(project, [])
    assert nxt.revision == project.revision  # pure: no revision bump here
    assert set(impact) == {"touched", "duration_frames", "tracks", "asset_edits", "snapped"}
    with pytest.raises(DomainError) as exc:
        apply_ops(project, [{"op": "nope_not_an_op"}])
    assert exc.value.payload.get("code") == "UNSUPPORTED"
    location = exc.value.payload.get("location", {})
    assert location.get("op_index") == 0
    assert location.get("op") == "nope_not_an_op"


def test_transaction_module_is_a_facade() -> None:
    """``timeline/transaction.py`` defines no logic: it re-exports the
    coordinator entry point plus legacy helpers (behavior preserved)."""
    from vidcraft.timeline import transaction as facade
    from vidcraft.timeline.handlers import coordinator

    assert facade.apply_ops is coordinator.apply_ops
    tree = ast.parse((SRC / "timeline" / "transaction.py").read_text(encoding="utf-8"))
    defined = [n.name for n in ast.walk(tree)
               if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
    assert defined == [], f"logic leaked back into the facade: {defined}"


# ---------------------------------------------------------------------------
# (F) MCP server routing
# ---------------------------------------------------------------------------

EXPECTED_TOOLS = frozenset({
    # project / assets / code-video (README: project management + code-video)
    "project_create", "project_list", "project_open", "project_maintain",
    "asset_ingest", "asset_inspect", "asset_provider", "codevideo",
    # timeline + effects + history + jobs
    "timeline_get", "timeline_patch", "effect_catalog", "effect_inspect",
    "timeline_history", "job_get", "job_cancel", "op_catalog", "op_inspect",
    # settings & secrets (status only, never key material)
    "settings_open", "settings_status", "settings_provider_test",
    "settings_capabilities",
    # render
    "render_compile", "render_storyboard", "render_preview", "render_export",
    # interactive project-frame preview (Wave 9)
    "preview",
    # thumbnails (first-class HTML/Pillow workflow: compile/render/preview/package)
    "thumbnail",
    # media analysis / footage / transcription / AI registries
    "media_scan", "footage_analyze", "footage_storyboard", "footage_inspect",
    "footage_select", "footage_search", "footage_track", "footage_detect",
    "transcript_transcribe", "speech_synthesize", "ai_status", "ai_model",
    # QA
    "qa_inspect",
    # advisory director (Brief -> Plan -> EDL; applies via timeline_patch)
    "director",
    "edit_plan",
})


def _server_tool_defs() -> dict[str, ast.FunctionDef]:
    tree = ast.parse((SRC / "mcp" / "server.py").read_text(encoding="utf-8"))

    def _is_tool(deco: ast.expr) -> bool:
        func = deco.func if isinstance(deco, ast.Call) else deco
        return (isinstance(func, ast.Attribute) and func.attr == "tool"
                and isinstance(func.value, ast.Name) and func.value.id == "mcp")

    return {n.name: n for n in ast.walk(tree)
            if isinstance(n, ast.FunctionDef) and any(_is_tool(d) for d in n.decorator_list)}


def test_server_tool_set_matches_readme_list() -> None:
    """Adding or removing a tool requires a deliberate inventory update."""
    assert set(_server_tool_defs()) == EXPECTED_TOOLS


def test_server_tools_contain_no_tool_logic() -> None:
    """Every ``@mcp.tool`` body is a single delegation call into
    ``mcp/tools/*`` (``_t_*`` module attribute). No raises, no I/O, no
    domain imports at call time — registration and routing only."""
    for name, func in _server_tool_defs().items():
        calls = [n for stmt in func.body for n in ast.walk(stmt)
                 if isinstance(n, ast.Call)]
        assert calls, f"tool {name} makes no delegate call"
        for call in calls:
            target = call.func
            assert isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name), (
                f"tool {name} calls something other than a tools-module impl: "
                f"{ast.dump(target)}"
            )
            assert target.value.id.startswith("_t_"), (
                f"tool {name} reaches past mcp/tools/* via {target.value.id}.{target.attr}"
            )
        assert not any(isinstance(n, ast.Raise) for n in ast.walk(func)), (
            f"tool {name} raises directly instead of returning an impl envelope"
        )


def test_tool_impls_share_one_envelope_shape() -> None:
    """Every ``*_impl`` in ``mcp/tools/*`` (except shared ``common.py``)
    returns either ``ok(...)`` / ``fail(...)`` / ``fail_code(...)`` or a dict
    carrying ``ok``. Early SCHEMA/PREFLIGHT errors go through ``fail_code``
    so they carry the full canonical envelope (code/message/location/
    details/recoverable/suggestions)."""
    tools_dir = SRC / "mcp" / "tools"
    factories = {"ok", "fail", "fail_code", "_submit_analysis", "queue_export_from_plan"}

    def direct_nodes(func: ast.FunctionDef):
        pending = list(func.body)
        while pending:
            node = pending.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            yield node
            pending.extend(ast.iter_child_nodes(node))

    checked = 0
    for path in sorted(tools_dir.glob("*.py")):
        if path.name in {"__init__.py", "common.py"}:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for func in [n for n in ast.walk(tree)
                     if isinstance(n, ast.FunctionDef) and n.name.endswith("_impl")]:
            # Names bound in-function to an envelope factory (the one
            # exception: render_storyboard_impl mutates the queue_render()
            # envelope with a "note" before returning it).
            bound: set[str] = set()
            for node in direct_nodes(func):
                if (isinstance(node, ast.Assign) and len(node.targets) == 1
                        and isinstance(node.targets[0], ast.Name)):
                    value = node.value
                    if (isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
                                and value.func.id in factories | {"queue_render", "queue_audio_export", "queue_export_from_plan"}):
                        bound.add(node.targets[0].id)
                    elif (isinstance(value, ast.Dict)
                          and "ok" in {k.value for k in value.keys
                                       if isinstance(k, ast.Constant)}):
                        bound.add(node.targets[0].id)
            for node in [n for n in direct_nodes(func) if isinstance(n, ast.Return)]:
                value = node.value
                assert value is not None, f"{path.name}:{func.name} has a bare return"
                if isinstance(value, ast.Call) and isinstance(value.func, ast.Name):
                    assert value.func.id in factories, (
                        f"{path.name}:{func.name} returns {value.func.id}(...) — "
                        "expected ok()/fail()/fail_code()"
                    )
                elif isinstance(value, ast.Name):
                    assert value.id in bound, (
                        f"{path.name}:{func.name} returns variable {value.id!r} "
                        "not bound to an envelope factory"
                    )
                elif isinstance(value, ast.Dict):
                    keys = {k.value for k in value.keys
                            if isinstance(k, ast.Constant)}
                    assert "ok" in keys, (
                        f"{path.name}:{func.name} returns a dict without 'ok'"
                    )
                else:
                    pytest.fail(
                        f"{path.name}:{func.name} returns a non-envelope "
                        f"{type(value).__name__}"
                    )
                checked += 1
    assert checked > 40, f"expected to check 40+ impl returns, saw {checked}"


# ---------------------------------------------------------------------------
# (G) RenderIR parity matrix + differentials
# ---------------------------------------------------------------------------

from vidcraft.domain.models import (  # noqa: E402
    Canvas,
    Clip,
    EffectInstance,
    Project,
    Timebase,
    Track,
    Transition,
    VcmRef,
)
from vidcraft.render import compiler  # noqa: E402
from vidcraft.render.ir_v2 import validate_plan  # noqa: E402
from vidcraft.render.lowering import PARITY, lower_project  # noqa: E402
from vidcraft.render.transitions import NATIVE_XFADE  # noqa: E402

#: Feature dimension -> {v1 status, v2 status, PARITY keys, executor, evidence}.
#: v1 is the delivery path (``ffmpeg_backend.render_project`` compiles with
#: ``compiler.compile_project``); v2 lowers faithfully but has no executor
#: stage yet, so v2 "captured" means typed nodes + honest ``block``.
FEATURE_MATRIX: dict[str, dict] = {
    "transitions": {
        "v1": "tested", "v2": "captured", "parity": ["transitions"],
        "executor": "v1 (xfade/wipe native map)",
        "evidence": "test_parity_transitions_capture_v1_overlap_and_native",
    },
    "audio (bus EQ/fades/layout/space/speed)": {
        "v1": "tested", "v2": "promoted", "parity": ["audio_bus"],
        "executor": "v1 mix (v2 audio_decode/audio_mix carry same params)",
        "evidence": "test_parity_audio_bus_params_match_v1",
    },
    "audio ducking": {
        "v1": "tested", "v2": "captured", "parity": ["audio_duck"],
        "executor": "v1 sidechain (v2 duck node carries policy, still blocked)",
        "evidence": "test_parity_duck_buses_match_v1_grouping",
    },
    "audio loudness": {
        "v1": "tested", "v2": "captured", "parity": ["audio_loudness"],
        "executor": "v1 loudnorm bus (v2 loudness node carries target/mode)",
        "evidence": "test_parity_loudness_params_match_v1_policy",
    },
    "overlays incl. alpha": {
        "v1": "tested", "v2": "promoted(full-plan)/captured(partial)",
        "parity": ["overlays_full_plan", "overlays_partial_window"],
        "executor": "v1 compositor (straight-alpha QTRLE trusted-overlay "
                    "pre-render lives in v1; v2 blends opaque decodes)",
        "evidence": "test_parity_full_plan_overlay_matches_v1",
    },
    "VCM trusted overlay": {
        "v1": "tested (H1 pre-render + H2 media slots)",
        "v2": "captured", "parity": ["vcm"],
        "executor": "v1 prepare_codevideo_project (trust-gated, cached)",
        "evidence": "test_parity_vcm_nodes_match_mount_windows",
    },
    "speed ramps": {
        "v1": "tested", "v2": "captured", "parity": ["speed_curves"],
        "executor": "v1 setpts/atrim-tempo (v2 decode carries curve, blocked)",
        "evidence": "test_parity_speed_curve_lives_on_the_decode",
    },
    "captions/karaoke": {
        "v1": "tested", "v2": "promoted(full-plan)/captured(partial)",
        "parity": ["captions_full_plan", "captions_partial_window"],
        "executor": "v1 libass burn (v2 caption carries text/words/motion)",
        "evidence": "test_parity_full_plan_caption_matches_clip_semantics",
    },
    "adjustments (full-frame grades)": {
        "v1": "tested", "v2": "promoted(full-plan)/captured(partial)",
        "parity": ["adjustments_full_plan", "adjustments_partial_window"],
        "executor": "v1 filter chain (v2 adjustment node chains onto base)",
        "evidence": "test_parity_full_plan_adjustment_matches_v1 + wave2 differential",
    },
    "clip effect stacks": {
        "v1": "tested", "v2": "captured", "parity": ["clip_effects"],
        "executor": "v1 _picture order (v2 effect node carries stack verbatim)",
        "evidence": "test_parity_effect_stack_matches_v1_picture_order",
    },
    "delivery span/profile": {
        "v1": "tested", "v2": "promoted", "parity": ["delivery_span"],
        "executor": "v1 resolve_delivery (v2 encode/mux carry delivery verbatim)",
        "evidence": "test_parity_delivery_span_and_profile_passthrough",
    },
    "HDR": {
        "v1": "tested (tonemap ingest + uniform 10-bit passthrough)",
        "v2": "captured-via-effect (transform rides the effect node verbatim)",
        "parity": ["clip_motion_masks_transform"],
        "executor": "v1 only; v2 blocks on the transform stack",
        "evidence": "tests/test_hdr_delivery.py + wave2 HDR differential below",
    },
    "nested sequences": {
        "v1": "tested", "v2": "promoted", "parity": ["nested_inline"],
        "executor": "v1 inline (v2 same one-rounding rule, needs sequences)",
        "evidence": "test_parity_nested_inline_matches_v1_compiler",
    },
    "multicam": {
        "v1": "tested (patch-time angle enable/disable; render sees clips)",
        "v2": "promoted-by-construction (no multicam nodes; enabled clips lower)",
        "parity": ["video_gaps"],
        "executor": "v1 (identical enabled-clip lowering in v2)",
        "evidence": "wave2 multicam differential below",
    },
    "masks/tracking-assist": {
        "v1": "tested (tracked masks; classical camera/box tracking assists)",
        "v2": "captured", "parity": ["clip_motion_masks_transform"],
        "executor": "v1 geq-feather composite (v2 effect carries masks verbatim)",
        "evidence": "test_parity_effect_stack_matches_v1_picture_order",
    },
}


def _project(tracks: list[Track], **kwargs) -> Project:
    kwargs.setdefault("project_id", "prj_wave2")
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


def _lower(project: Project, **kwargs):
    plan, diagnostics = lower_project(project, asset_meta=kwargs.pop("asset_meta", {}), **kwargs)
    validate_plan(plan)
    return {n.id: n for n in plan.nodes}, diagnostics


def _codes(diagnostics: list[dict], severity: str | None = None) -> list[str]:
    return [d["code"] for d in diagnostics
            if severity is None or d.get("severity") == severity]


def _executable(diagnostics: list[dict]) -> bool:
    return not any(d.get("severity") == "block" for d in diagnostics)


def test_matrix_covers_lowering_parity() -> None:
    """Every ``lowering.PARITY`` key is claimed by at least one matrix row
    with a matching promoted/captured status; nothing is promoted without
    harness proof. (Several rows share ``clip_motion_masks_transform``:
    HDR, look stacks and tracked masks all ride the same effect wrapper.)"""
    covered: dict[str, list[str]] = {}
    for feature, row in FEATURE_MATRIX.items():
        for key in row["parity"]:
            covered.setdefault(key, []).append(feature)
    assert not (set(PARITY) - set(covered)), (
        f"unclaimed PARITY keys: {sorted(set(PARITY) - set(covered))}")
    assert not (set(covered) - set(PARITY)), (
        f"phantom matrix keys: {sorted(set(covered) - set(PARITY))}")
    for key, features in covered.items():
        for feature in features:
            row_status = FEATURE_MATRIX[feature]["v2"]
            if PARITY[key] == "promoted":
                assert "promoted" in row_status, f"{key}: PARITY promoted but matrix says {row_status}"
            else:
                assert "captured" in row_status, f"{key}: PARITY captured but matrix says {row_status}"
    assert set(PARITY.values()) <= {"promoted", "captured"}


def test_export_actuator_is_v1_only() -> None:
    """Export actually runs the v1 path: ``ffmpeg_backend`` compiles with
    ``compiler`` (never ``lowering``); ``lower_project`` is reachable in
    ``src`` only from the dry-run ``render_compile`` tool, the read-only
    interactive preview evaluator (Wave 9, never an export actuator), and the
    opt-in ``render.plan_to_slice`` bridge (which no MCP delivery tool, CLI
    command, or app service calls — verified below). v2 lowering can therefore
    never silently change delivered bytes."""
    backend_src = (SRC / "render" / "ffmpeg_backend.py").read_text(encoding="utf-8")
    assert "compile_project" in backend_src
    assert "lower_project" not in backend_src and "ir_v2" not in backend_src
    hits = []
    for path in sorted((SRC).rglob("*.py")):
        if path.name in {"lowering.py", "ir_v2.py", "plan_to_slice.py"}:
            continue  # the v2 modules themselves
        text = path.read_text(encoding="utf-8")
        if "lower_project" in text or "render.lowering" in text or "render import lowering" in text:
            hits.append(path.relative_to(SRC).as_posix())
    # Preview evaluates frames (read-only); it must never feed render_export.
    assert set(hits) == {"mcp/tools/render.py", "preview/evaluator.py"}, (
        f"lowering reachable outside dry-run compile/preview: {hits}")
    for path in [SRC / "preview" / "evaluator.py"]:
        text = path.read_text(encoding="utf-8")
        # The preview path may call the v1 renderer to build a reference
        # preview, but it must never reach the delivery/queue surface.
        assert "vidcraft.mcp.tools" not in text and "queue_render" not in text, path
    # The bridge module itself must stay out of every delivery path: no
    # MCP tool, CLI command, or app service may import it (explicit direct
    # calls in tests stay the only consumers).
    for path in list((SRC / "mcp").rglob("*.py")) + [SRC / "cli.py"] + list((SRC / "app").rglob("*.py")):
        if path.name == "__init__.py":
            continue
        text = path.read_text(encoding="utf-8")
        assert "plan_to_slice" not in text, f"adapter reachable from delivery surface: {path}"


# --- differentials: same timeline through both paths -----------------------

def test_diff_plain_video_gap_and_audio_bus() -> None:
    """Plain V1 + gap + EQ/fade/layout audio: both paths executable, same
    spans, same audio params."""
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", start=0, duration=30),
            _clip("v2", "V1", start=50, duration=30),
        ]),
        Track(id="A1", type="audio", clips=[
            _clip("a1", "A1", duration=90, asset_id="aud", gain_db=-3.0,
                  fade_in_frames=5, fade_out_frames=7, audio_layout="mono",
                  eq={"low_db": 3.0, "hp_hz": 80}, audio_space={"echo": 0.4}),
        ]),
    ])
    v1 = compiler.compile_project(project)
    v1_spans = sorted((n.start_frame, n.duration_frames, n.kind)
                      for n in compiler.video_segments(v1))
    nodes, diagnostics = _lower(project)
    assert _executable(diagnostics), diagnostics
    v2_spans = sorted(
        ((n.start_frame, n.duration_frames,
          "gap" if n.kind == "color_source" else "video"))
        for n in nodes.values()
        if n.kind in ("media_decode", "image_decode", "color_source")
        and n.id.split("_")[0] in ("gap", "v1", "v2"))
    assert v2_spans == v1_spans
    v1_audio = v1.audio_nodes[0]
    for key in ("asset_id", "src_in", "gain_db", "speed", "eq", "layout",
                "fade_in_frames", "fade_out_frames", "audio_space"):
        assert nodes["a1"].params[key] == v1_audio.params[key], key


def test_diff_full_plan_overlay_with_straight_alpha() -> None:
    """Full-plan overlay: identical window/asset/src_in on both paths, v2
    blend wiring intact, straight-alpha contract explicit."""
    project = _project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1", duration=60)]),
        Track(id="V2", type="overlay", clips=[
            _clip("ov", "V2", duration=60, asset_id="logo", src_in=5, src_out=65),
        ]),
    ])
    v1 = compiler.compile_project(project)
    v1_over = compiler.overlay_nodes(v1)[0]
    nodes, diagnostics = _lower(project)
    assert _executable(diagnostics), diagnostics
    over = nodes["ov"]
    assert (over.start_frame, over.duration_frames) == (
        v1_over.start_frame, v1_over.duration_frames)
    assert over.params["asset_id"] == v1_over.params["asset_id"]
    # v2 lowers overlay sources as opaque decodes composited by blend; the
    # straight-alpha QTRLE contract belongs to v1's trusted-overlay
    # pre-render (prepare_codevideo_project), not to the v2 graph.
    assert nodes["blend_ov"].inputs == {"base": nodes["blend_ov"].inputs["base"],
                                        "over": "ov"}
    assert nodes["ov~audio"].kind == "audio_decode"  # overlay-video bed, v1 parity


def test_diff_full_plan_caption_unicode_karaoke() -> None:
    """Full-plan caption with non-Latin script + karaoke words + motion:
    v1 burns ASS, v2 carries the same fields and stays executable."""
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
    v1 = compiler.compile_project(project)
    assert any(n.kind == "text_ass" for n in v1.nodes)
    nodes, diagnostics = _lower(project)
    assert _executable(diagnostics), diagnostics
    cap = nodes["cap"]
    assert cap.params["text"] == "Sale đ ơ ư"
    assert cap.params["words"] == [{"text": "Sale", "start_ms": 0, "end_ms": 500}]
    assert cap.params["motion"]["x"][1]["value"] == 400.0


def test_diff_speed_ramp_params_match_with_honest_block() -> None:
    """Variable ramp: the curve rides the v1 node and the v2 decode with
    identical params — but v2 keeps the block (no executor consumes it yet).
    Never a fake success."""
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", duration=60, speed=2.0,
                  speed_curve=[{"frame": 0, "rate": 1.0}, {"frame": 30, "rate": 2.0}],
                  speed_interp="hold"),
        ]),
    ])
    v1 = compiler.compile_project(project)
    v1_video = [n for n in compiler.video_segments(v1) if n.kind == "video"][0]
    nodes, diagnostics = _lower(project)
    assert not _executable(diagnostics)
    assert "UNSUPPORTED_FEATURE" in _codes(diagnostics, "block")
    src = nodes["v1"]
    assert src.params["speed_curve"] == v1_video.params["speed_curve"]
    assert src.params["speed_interp"] == v1_video.params["speed_interp"]
    assert src.params["speed"] == v1_video.params["speed"]


def test_diff_duck_and_loudness_carry_v1_policy_with_block() -> None:
    """Ducking buses group like v1 (voice keys music); loudness carries the
    v1 target/mode; both stay blocked in v2 — mux wiring is still exact."""
    project = _project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1", duration=90)]),
        Track(id="A1", type="audio", clips=[_clip("voice", "A1", duration=90, asset_id="v")]),
        Track(id="A2", type="audio", clips=[_clip("music", "A2", duration=90, asset_id="m")]),
    ])
    project.audio_duck = {"voice_track": "A1", "music_tracks": ["A2"],
                          "threshold_db": -25, "ratio": 6.0,
                          "attack_ms": 20, "release_ms": 400}
    project.audio_loudness = {"target_lufs": -16.0, "true_peak": -1.5, "mode": "two_pass"}
    nodes, diagnostics = _lower(project)
    assert not _executable(diagnostics)
    assert nodes["duck"].params["threshold_db"] == -25
    assert nodes[nodes["duck"].inputs["voice"]].params["asset_id"] == "v"
    assert nodes["loudness"].params == {"target_lufs": -16.0, "true_peak": -1.5, "mode": "two_pass"}
    assert nodes["mux"].inputs["audio"] == "loudness"


def test_diff_transition_is_captured_never_faked() -> None:
    """Transitions lower to overlap nodes with the v1 xfade rule.

    Crossfade-family with sufficient handles is consumed exactly by the
    plan->slice adapter (see tests/test_wave7_plan_to_slice.py): no
    project-level block. Wipes keep the block (plus the node). No silent
    re-time either way."""
    project = _project(
        [Track(id="V1", type="video", clips=[
            _clip("v1", "V1", start=0, duration=60),
            _clip("v2", "V1", start=60, duration=60),
        ])],
        transitions=[Transition(id="transition.crossfade", left_clip_id="v1",
                                right_clip_id="v2", duration_frames=12)],
    )
    nodes, diagnostics = _lower(project)
    assert _executable(diagnostics), diagnostics
    node = nodes["tr_v1_v2"]
    assert node.kind == "transition" and node.inputs == {"a": "v1", "b": "v2"}
    assert node.params["native_xfade"] == NATIVE_XFADE["transition.crossfade"]
    assert node.params["overlap"] is True
    assert (node.start_frame, node.duration_frames) == (48, 12)

    wiped = _project(
        [Track(id="V1", type="video", clips=[
            _clip("v1", "V1", start=0, duration=60),
            _clip("v2", "V1", start=60, duration=60),
        ])],
        transitions=[Transition(id="transition.wipe_left", left_clip_id="v1",
                                right_clip_id="v2", duration_frames=12)],
    )
    _, wipe_diagnostics = _lower(wiped)
    assert "UNSUPPORTED_FEATURE" in _codes(wipe_diagnostics, "block")
    assert not _executable(wipe_diagnostics)


def test_diff_partial_overlay_stays_blocked_with_caption() -> None:
    """A caption can stack on a partial overlay without changing its block."""
    project = _project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1", duration=120)]),
        Track(id="V2", type="overlay", clips=[_clip("ov_mid", "V2", start=20, duration=60)]),
        Track(id="T1", type="text", clips=[
            _clip("cap_mid", "T1", start=20, duration=60, asset_id="", text="Hello"),
        ]),
    ])
    nodes, diagnostics = _lower(project)
    assert not _executable(diagnostics)
    assert "OVERLAY_WINDOW_NOT_LOWERED" in _codes(diagnostics, "block")
    assert nodes["blend_cap_mid"].inputs["base"] == "blend_ov_mid"
    assert "CAPTION_WINDOW_NOT_LOWERED" not in _codes(diagnostics, "block")
    assert (nodes["blend_ov_mid"].start_frame, nodes["blend_ov_mid"].duration_frames) == (20, 60)
    assert nodes["cap_mid"].params["text"] == "Hello"


def test_diff_vcm_mount_window_with_honest_gap_error() -> None:
    """VCM clip: shape node mirrors the mount window (incl. local offset)
    and the v2 path refuses execution with VCM_RENDER_NOT_IMPLEMENTED —
    the browser stage lives in v1 only."""
    vcm = VcmRef(module_id="org.example.intro", module_hash="sha256:" + "b" * 64,
                 entrypoint="scene", local_offset_frames=7)
    project = _project([
        Track(id="V1", type="video", clips=[
            Clip(id="c1", asset_id="", track_id="V1", start_frame=10,
                 duration_frames=60, src_in=2, src_out=62, vcm=vcm),
        ]),
    ])
    nodes, diagnostics = _lower(project)
    assert "VCM_RENDER_NOT_IMPLEMENTED" in _codes(diagnostics, "block")
    assert nodes["c1"].kind == "code_scene"
    assert nodes["c1"].params["local_offset_frames"] == 7


def test_diff_hdr_passthrough_blocks_with_verbatim_transform() -> None:
    """HDR passthrough is a v1 delivery feature (uniform tags, 10-bit).
    v2 carries the transform verbatim on the effect wrapper and blocks —
    the grade is captured, never silently dropped or faked."""
    project = _project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", duration=60,
                  transform={"mode": "fill", "hdr": "passthrough"},
                  effects=[EffectInstance(id="look.warm_vlog")],
                  motion={"opacity": [{"frame": 0, "value": 0.0},
                                      {"frame": 15, "value": 1.0}]},
                  masks=[{"id": "m1", "shape": "rect"}]),
        ]),
    ])
    v1 = compiler.compile_project(project)
    v1_video = [n for n in compiler.video_segments(v1) if n.kind == "video"][0]
    nodes, diagnostics = _lower(project)
    assert not _executable(diagnostics)
    assert "UNSUPPORTED_FEATURE" in _codes(diagnostics, "block")
    fx = nodes["fx_v1"]
    assert fx.params["transform"] == v1_video.params["transform"]
    assert fx.params["transform"]["hdr"] == "passthrough"
    assert fx.params["effects"] == v1_video.params["effects"]
    assert fx.params["motion"] == v1_video.params["motion"]
    assert fx.params["masks"] == v1_video.params["masks"]


def test_diff_full_plan_adjustment_and_delivery_span() -> None:
    """Full-plan grade chains onto the base on both paths with identical
    effect params; the delivery profile rides v2 encode/mux verbatim and the
    graph stays executable."""
    project = _project([
        Track(id="V1", type="video", clips=[_clip("v1", "V1", duration=60)]),
        Track(id="G1", type="adjustment", clips=[
            Clip(id="g1", asset_id="", track_id="G1", start_frame=0,
                 duration_frames=60,
                 effects=[EffectInstance(id="look.warm_vlog")]),
        ]),
    ])
    v1 = compiler.compile_project(project)
    assert len(compiler.adjustment_nodes(v1)) == 1
    delivery = {"codec": "h264", "container": "mp4", "crf": 18}
    plan, diagnostics = lower_project(project, asset_meta={}, delivery=delivery)
    validate_plan(plan)
    assert _executable(diagnostics), diagnostics
    nodes = {n.id: n for n in plan.nodes}
    assert nodes["g1"].params["effects"] == [{"id": "look.warm_vlog", "params": {}}]
    assert nodes["encode"].inputs["frame"] == "g1"
    assert nodes["encode"].params["delivery"] == delivery
    assert nodes["mux"].params["delivery"] == delivery


def test_diff_multicam_resolves_to_enabled_clips_on_both_paths() -> None:
    """Multicam groups resolve at patch time to enabled/disabled flags; both
    compilers lower exactly the enabled angle — identical spans."""
    project = _project(
        [Track(id="V1", type="video", clips=[
            _clip("a1", "V1", start=0, duration=60),
            Clip(id="a2", asset_id="asset_raw", track_id="V1", start_frame=0,
                 duration_frames=60, src_in=0, src_out=60, enabled=False),
        ])],
        multicam_groups=[{"id": "mg_1", "clip_ids": ["a1", "a2"]}],
    )
    v1 = compiler.compile_project(project)
    v1_spans = [(n.start_frame, n.duration_frames) for n in compiler.video_segments(v1)]
    assert v1_spans == [(0, 60)]
    nodes, diagnostics = _lower(project)
    assert _executable(diagnostics), diagnostics
    v2_spans = sorted((n.start_frame, n.duration_frames) for n in nodes.values()
                      if n.kind == "media_decode")
    assert v2_spans == v1_spans

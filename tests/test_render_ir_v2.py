"""RenderIR v2 contract tests (master plan v3.6 §36)."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import Timebase
from vidcraft.render.ir_v2 import (
    IRNodeV2,
    RenderPlanV2,
    plan_warnings,
    toposort,
    validate_plan,
)


def _tb() -> Timebase:
    return Timebase(fps_num=30, fps_den=1)


def _plan(nodes: list[IRNodeV2], outputs: list[str] | None = None,
          **kwargs) -> RenderPlanV2:
    return RenderPlanV2(
        project_revision=7,
        width=1920,
        height=1080,
        timebase=kwargs.pop("timebase", _tb()),
        nodes=nodes,
        outputs=outputs if outputs is not None else ["mux"],
        **kwargs,
    )


def _error(plan: RenderPlanV2, code: str) -> dict:
    with pytest.raises(DomainError) as caught:
        validate_plan(plan)
    payload = caught.value.payload
    assert payload["code"] == code, payload
    assert payload["message"]
    assert isinstance(payload["location"], dict)
    assert payload["suggestions"], "every error carries a fix hint"
    return payload


def _graph() -> RenderPlanV2:
    """raw -> transform2d -> blend <- code_overlay -> encode -> mux <- audio_mix."""
    return _plan([
        IRNodeV2(id="raw", kind="media_decode",
                 params={"asset_id": "footage_01", "stream": "v0"}),
        IRNodeV2(id="scale", kind="transform2d", inputs={"frame": "raw"},
                 params={"fit": "cover"}),
        IRNodeV2(id="ov", kind="code_overlay", alpha_mode="straight",
                 params={"module": "product-showcase", "entry": "product_card"}),
        IRNodeV2(id="mix", kind="blend", inputs={"base": "scale", "over": "ov"}),
        IRNodeV2(id="enc", kind="encode", inputs={"frame": "mix"},
                 params={"profile": "1080p_h264"}),
        IRNodeV2(id="voice", kind="audio_decode", params={"asset_id": "voice_01"}),
        IRNodeV2(id="amix", kind="audio_mix", inputs={"a": "voice"}),
        IRNodeV2(id="mux", kind="mux", inputs={"video": "enc", "audio": "amix"}),
    ], outputs=["mux"])


def test_valid_hybrid_graph_and_toposort() -> None:
    plan = _graph()
    assert validate_plan(plan) is plan
    order = toposort(plan)
    assert set(order) == {node.id for node in plan.nodes}
    position = {node_id: i for i, node_id in enumerate(order)}
    for node in plan.nodes:
        for source in node.inputs.values():
            assert position[source] < position[node.id], (source, node.id)
    assert position["raw"] < position["scale"] < position["mix"] < position["enc"]
    assert position["ov"] < position["mix"]
    assert position["voice"] < position["amix"] < position["mux"]


def test_audio_into_video_input_is_port_mismatch() -> None:
    plan = _plan([
        IRNodeV2(id="voice", kind="audio_decode"),
        IRNodeV2(id="scale", kind="transform2d", inputs={"frame": "voice"}),
    ], outputs=["scale"])
    payload = _error(plan, "PORT_MISMATCH")
    assert payload["location"]["node_id"] == "scale"
    assert payload["location"]["port"] == "frame"
    assert payload["location"]["expected"] == "video_frame"
    assert payload["location"]["actual"] == "audio_samples"


def test_missing_required_input_raises() -> None:
    plan = _plan([
        IRNodeV2(id="raw", kind="media_decode"),
        IRNodeV2(id="mix", kind="blend", inputs={"base": "raw"}),
    ], outputs=["mix"])
    payload = _error(plan, "PORT_MISMATCH")
    assert payload["location"]["node_id"] == "mix"
    assert payload["location"]["port"] == "over"


def test_unknown_input_port_name_raises() -> None:
    plan = _plan([
        IRNodeV2(id="raw", kind="media_decode"),
        IRNodeV2(id="scale", kind="transform2d", inputs={"src": "raw"}),
    ], outputs=["scale"])
    payload = _error(plan, "PORT_MISMATCH")
    assert payload["location"]["port"] == "src"


def test_missing_referenced_node_raises() -> None:
    plan = _plan([
        IRNodeV2(id="scale", kind="transform2d", inputs={"frame": "ghost"}),
    ], outputs=["scale"])
    payload = _error(plan, "SCHEMA")
    assert payload["location"]["source"] == "ghost"


def test_duplicate_node_id_raises() -> None:
    plan = _plan([
        IRNodeV2(id="raw", kind="media_decode"),
        IRNodeV2(id="raw", kind="image_decode"),
    ], outputs=["raw"])
    payload = _error(plan, "SCHEMA")
    assert payload["location"]["node_id"] == "raw"


def test_cycle_raises() -> None:
    plan = _plan([
        IRNodeV2(id="a", kind="transform2d", inputs={"frame": "b"}),
        IRNodeV2(id="b", kind="transform2d", inputs={"frame": "a"}),
    ], outputs=["a"])
    payload = _error(plan, "SCHEMA")
    assert set(payload["location"]["nodes"]) == {"a", "b"}
    with pytest.raises(DomainError) as caught:
        toposort(plan)
    assert caught.value.payload["code"] == "SCHEMA"


def test_self_reference_raises() -> None:
    plan = _plan([
        IRNodeV2(id="a", kind="transform2d", inputs={"frame": "a"}),
    ], outputs=["a"])
    _error(plan, "SCHEMA")


def test_output_references_unknown_node() -> None:
    plan = _plan([IRNodeV2(id="raw", kind="media_decode")], outputs=["missing"])
    payload = _error(plan, "SCHEMA")
    assert payload["location"]["output"] == "missing"


def test_unknown_kind_raises() -> None:
    plan = _plan([IRNodeV2(id="x", kind="magic_filter")], outputs=["x"])
    payload = _error(plan, "SCHEMA")
    assert payload["location"]["kind"] == "magic_filter"


def test_optional_input_may_be_omitted() -> None:
    plan = _plan([
        IRNodeV2(id="voice", kind="audio_decode"),
        IRNodeV2(id="amix", kind="audio_mix", inputs={"a": "voice"}),
        IRNodeV2(id="raw", kind="media_decode"),
        IRNodeV2(id="enc", kind="encode", inputs={"frame": "raw"}),
        IRNodeV2(id="mux", kind="mux", inputs={"video": "enc"}),
    ], outputs=["mux"])
    assert validate_plan(plan) is plan


def test_invalid_plan_timebase_rejected() -> None:
    plan = _plan([IRNodeV2(id="raw", kind="media_decode")], outputs=["raw"],
                 timebase=Timebase(fps_num=0, fps_den=1))
    payload = _error(plan, "SCHEMA")
    assert payload["location"]["fps_num"] == 0


def test_invalid_node_timebase_rejected() -> None:
    plan = _plan([
        IRNodeV2(id="raw", kind="media_decode",
                 timebase=Timebase(fps_num=30000, fps_den=0)),
    ], outputs=["raw"])
    payload = _error(plan, "SCHEMA")
    assert payload["location"]["node_id"] == "raw"


def test_diamond_toposort_is_deterministic() -> None:
    def diamond() -> RenderPlanV2:
        return _plan([
            IRNodeV2(id="sink", kind="blend",
                     inputs={"base": "b_right", "over": "a_right"}),
            IRNodeV2(id="b_right", kind="transform2d", inputs={"frame": "root"}),
            IRNodeV2(id="a_right", kind="color_correct", inputs={"frame": "root"}),
            IRNodeV2(id="root", kind="media_decode"),
        ], outputs=["sink"])

    assert toposort(diamond()) == ["root", "a_right", "b_right", "sink"]
    assert toposort(diamond()) == toposort(diamond())


def test_pydantic_rejects_negative_timing() -> None:
    with pytest.raises(ValidationError):
        IRNodeV2(id="a", kind="media_decode", start_frame=-1)
    with pytest.raises(ValidationError):
        IRNodeV2(id="a", kind="media_decode", duration_frames=-1)
    with pytest.raises(ValidationError):
        IRNodeV2(id="", kind="media_decode")
    with pytest.raises(ValidationError):
        IRNodeV2(id="a", kind="")
    with pytest.raises(ValidationError):
        RenderPlanV2(project_revision=1, width=0, height=1080, timebase=_tb(),
                     nodes=[], outputs=[])


def test_warnings_are_non_fatal_and_specific() -> None:
    plan = _plan([
        IRNodeV2(id="raw", kind="media_decode"),
        IRNodeV2(id="orphan", kind="image_decode"),
        IRNodeV2(id="enc", kind="encode", inputs={"frame": "raw"}),
        # mux omits its optional audio input and leaves orphan unwired.
        IRNodeV2(id="mux", kind="mux", inputs={"video": "enc"}),
    ], outputs=["mux"])
    warnings = plan_warnings(plan)
    codes = {(w["code"], w.get("node_id"), w.get("port")) for w in warnings}
    assert ("OPTIONAL_INPUT_UNCONNECTED", "mux", "audio") in codes
    assert ("UNREACHABLE_NODE", "orphan", None) in codes
    assert not any(w.get("node_id") in {"raw", "enc", "mux"}
                   and w["code"] == "UNREACHABLE_NODE" for w in warnings)


def test_sink_chain_is_ordering_only_and_typed_edges_still_checked() -> None:
    # mux.video = encode is the one allowed ordering-only edge.
    plan = _plan([
        IRNodeV2(id="raw", kind="media_decode"),
        IRNodeV2(id="enc", kind="encode", inputs={"frame": "raw"}),
        IRNodeV2(id="amix", kind="audio_mix", inputs={"a": "nope"}),
    ], outputs=["enc"])
    payload = _error(plan, "SCHEMA")
    assert payload["location"]["source"] == "nope"

    # a non-sink may not consume a sink's (file) artifact
    bad = _plan([
        IRNodeV2(id="raw", kind="media_decode"),
        IRNodeV2(id="enc", kind="encode", inputs={"frame": "raw"}),
        IRNodeV2(id="scaled", kind="transform2d", inputs={"frame": "enc"}),
    ], outputs=["scaled"])
    _error(bad, "PORT_MISMATCH")


def test_only_mux_video_may_consume_encode() -> None:
    raw = IRNodeV2(id="raw", kind="media_decode")
    enc = IRNodeV2(id="enc", kind="encode", inputs={"frame": "raw"})

    # encode.frame = mux is nonsense: encode has no typed output for that port
    _error(_plan([
        raw, enc,
        IRNodeV2(id="mux", kind="mux", inputs={"video": "enc"}),
        IRNodeV2(id="bad", kind="encode", inputs={"frame": "mux"}),
    ], outputs=["mux"]), "PORT_MISMATCH")

    # only the video port carries the ordering hand-off
    _error(_plan([
        raw, enc,
        IRNodeV2(id="mux", kind="mux", inputs={"video": "enc", "audio": "enc"}),
    ], outputs=["mux"]), "PORT_MISMATCH")

    # self-reference is rejected as SCHEMA before the edge rules apply
    _error(_plan([
        IRNodeV2(id="mux", kind="mux", inputs={"video": "mux"}),
    ], outputs=["mux"]), "SCHEMA")

    # mux.video = encode plus a typed audio edge stays valid
    plan = _plan([
        raw, enc,
        IRNodeV2(id="voice", kind="audio_decode"),
        IRNodeV2(id="amix", kind="audio_mix", inputs={"a": "voice"}),
        IRNodeV2(id="mux", kind="mux", inputs={"video": "enc", "audio": "amix"}),
    ], outputs=["mux"])
    assert validate_plan(plan) is plan


def test_node_alpha_and_color_space_are_declared() -> None:
    node = IRNodeV2(id="ov", kind="code_overlay", alpha_mode="premultiplied",
                    color_space="rec709")
    assert node.alpha_mode == "premultiplied"
    assert node.color_space == "rec709"
    with pytest.raises(ValidationError):
        IRNodeV2(id="ov", kind="code_overlay", alpha_mode="assoc")

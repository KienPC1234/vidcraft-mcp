"""RenderIR v2: backend-neutral typed DAG (master plan v3.6 §20, §24, §36, §37).

This module is pure models + validation + ordering. It does not run ffmpeg,
a browser, or lower a timeline; a later compiler emits ``RenderPlanV2`` and an
executor consumes it.

Port contract
-------------
Every node kind declares named ports in ``NODE_PORTS``::

    NODE_PORTS[kind]["inputs"][port_name]  -> IRPort(required unless optional=True)
    NODE_PORTS[kind]["outputs"][port_name] -> IRPort

An edge is written ``IRNodeV2.inputs[port_name] = producer_node_id`` — the
source *port* is not named on the edge. The producer port is resolved as:

1. an output port whose name equals the consumer's input port name, else
2. the producer's only output port (so ``blend.base`` may come from
   ``media_decode.frame``), else
3. if the producer declares several outputs and none matches by name, the
   edge is ambiguous -> ``PORT_MISMATCH``.

Types must match exactly, with one documented widening for the compositor:
``video_frame`` may feed a ``frame_sequence`` input (one frame per frame).
Everything else — notably ``audio_samples`` into ``video_frame`` — is
``PORT_MISMATCH``.

Time semantics
--------------
Every node's ``start_frame``/``duration_frames`` is its position in the
project timeline (``[start_frame, start_frame + duration_frames)``). The
executor must honor those fields for **every** node, including sources and
pipeline nodes: they are not hints, and a backend may not silently re-time a
node from its inputs.

``concat`` is **sequential time concatenation**, not a blend: ``a`` occupies
the first ``duration_frames`` of the node and ``b`` follows in time order, so
its node range covers both inputs left-to-right. Use ``blend`` for spatial
overlap (base + over on the same frames); use ``concat`` to join two spans
end-to-end. A concat over overlapping inputs is not a crossfade and must not
be treated as one.

Sinks: ``encode`` and ``mux`` declare no output ports. Their artifacts are
files, which is not a ``PortType``. Exactly one ordering-only edge is allowed:
``mux.video = encode`` — mux consumes encode's job as a dependency, and the
edge skips type checking because encode has no typed output. Every other edge
whose producer is a sink is ``PORT_MISMATCH``: a file artifact cannot feed a
working node, and a second sink-to-sink edge (e.g. ``encode.frame = mux``)
would mean nothing.

``composite`` takes ``layers: frame_sequence``, meaning one producer that
yields an already-ordered layer stack (the video_frame widening above lets a
single-frame producer stand in for a one-frame sequence). No v2 node emits a
``frame_sequence`` yet; composite is the forward-compatible consumer for the
compositor/sequence pass. ``transition.progress`` is optional: when omitted the
backend derives progress from ``params`` (``{"progress": 0..1}``).

Semantic parity with the v1 executor (``compiler.compile_project`` +
``ffmpeg_backend.render_project``)
---------------------------------------------------------------
v2 carries the same editorial meaning as v1, only earlier (typed graph
instead of ffmpeg strings):

* ``effect`` wraps one source with the v1 ``_picture`` order — user
  transform, motion (x/y/scale/opacity keyframes), tone/effect stack, then
  tracked masks — so ``params`` round-trips ``effects``, ``transform``,
  ``motion``, ``masks``, ``speed``, ``speed_curve`` and ``speed_interp``.
* ``caption`` is one timed text clip (the v1 libass burn source). ``params``
  carry ``text``, ``style_id``, ``font_family``, ``words`` (karaoke) and
  ``motion``; the executor burns it ASS-equivalently on its window.
* ``adjustment`` is one full-frame grade (v1 adjustment track): ``params``
  carry ``effects`` + ``transform`` and the node covers the clip window.
* ``transition`` is an overlap, not a concat: ``a`` contributes its tail,
  ``b`` its head, and the node range is the overlap window. The output is
  shorter than ``a + b`` by ``duration_frames`` (the v1 xfade rule
  ``out = A[0:da-d] + xfade(A_tail, B_head) + B[d:]``). ``params`` name the
  v1 ``Transition`` (``transition_id``, ``effect_id``, ``left_clip_id``,
  ``right_clip_id``) plus the native xfade filter when one exists.
* ``duck`` is the v1 sidechain policy: ``voice`` keys compression of
  ``music`` with ``threshold_db``/``ratio``/``attack_ms``/``release_ms``.
* ``loudness`` is the v1 master bus (single-pass ``loudnorm`` by default,
  ``mode: two_pass`` measures the bed first, then applies linear gain).

Cache nodes are intentionally absent: there is no concrete port type for a
cache payload yet, and inventing one would overstate what the executor can do.
"""
from __future__ import annotations

import heapq
from typing import Any, Literal

from pydantic import BaseModel, Field

from vidcraft.domain.errors import err
from vidcraft.domain.models import Timebase

PortType = Literal[
    "video_frame",
    "frame_sequence",
    "audio_samples",
    "mask_frame",
    "text",
    "scalar",
    "vector2",
    "color",
    "signal_track",
]

AlphaMode = Literal["straight", "premultiplied", "opaque"]
ColorSpace = Literal["srgb", "rec709"]


class IRPort(BaseModel):
    name: str = Field(min_length=1)
    type: PortType
    optional: bool = False


class IRNodeV2(BaseModel):
    id: str = Field(min_length=1)
    kind: str = Field(min_length=1)
    inputs: dict[str, str] = Field(default_factory=dict)  # input port -> node id
    params: dict[str, Any] = Field(default_factory=dict)
    start_frame: int = Field(default=0, ge=0)
    duration_frames: int = Field(default=0, ge=0)
    timebase: Timebase | None = None
    alpha_mode: AlphaMode = "opaque"
    color_space: ColorSpace = "srgb"
    backend_hint: str = ""


class RenderPlanV2(BaseModel):
    schema_version: str = "2.0"
    project_revision: int
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    timebase: Timebase
    nodes: list[IRNodeV2]
    outputs: list[str]
    diagnostics: list[dict[str, Any]] = Field(default_factory=list)


def _port(name: str, type_: PortType, optional: bool = False) -> IRPort:
    return IRPort(name=name, type=type_, optional=optional)


def _sink() -> dict[str, IRPort]:
    return {}


_VF: PortType = "video_frame"
_AS: PortType = "audio_samples"

#: kind -> {"inputs": {port: IRPort}, "outputs": {port: IRPort}}
NODE_PORTS: dict[str, dict[str, dict[str, IRPort]]] = {
    "media_decode": {"inputs": {}, "outputs": {"frame": _port("frame", _VF)}},
    "image_decode": {"inputs": {}, "outputs": {"frame": _port("frame", _VF)}},
    "color_source": {"inputs": {}, "outputs": {"frame": _port("frame", _VF)}},
    "code_scene": {"inputs": {}, "outputs": {"frame": _port("frame", _VF)}},
    "code_overlay": {"inputs": {}, "outputs": {"frame": _port("frame", _VF)}},
    # concat = sequential time concatenation (a then b), NOT a crossfade.
    "concat": {
        "inputs": {"a": _port("a", _VF), "b": _port("b", _VF)},
        "outputs": {"frame": _port("frame", _VF)},
    },
    "transform2d": {"inputs": {"frame": _port("frame", _VF)},
                    "outputs": {"frame": _port("frame", _VF)}},
    "color_correct": {"inputs": {"frame": _port("frame", _VF)},
                      "outputs": {"frame": _port("frame", _VF)}},
    "blend": {
        "inputs": {"base": _port("base", _VF), "over": _port("over", _VF)},
        "outputs": {"frame": _port("frame", _VF)},
    },
    # layers = one producer carrying the ordered layer stack (see module doc).
    "composite": {"inputs": {"layers": _port("layers", "frame_sequence")},
                  "outputs": {"frame": _port("frame", _VF)}},
    "audio_decode": {"inputs": {}, "outputs": {"samples": _port("samples", _AS)}},
    "audio_mix": {
        "inputs": {"a": _port("a", _AS), "b": _port("b", _AS, optional=True)},
        "outputs": {"samples": _port("samples", _AS)},
    },
    "encode": {"inputs": {"frame": _port("frame", _VF)}, "outputs": _sink()},
    "mux": {
        "inputs": {"video": _port("video", "frame_sequence"),
                   "audio": _port("audio", _AS, optional=True)},
        "outputs": _sink(),
    },
    "mask": {"inputs": {"frame": _port("frame", _VF)},
             "outputs": {"mask": _port("mask", "mask_frame")}},
    "transition": {
        "inputs": {"a": _port("a", _VF), "b": _port("b", _VF),
                   "progress": _port("progress", "scalar", optional=True)},
        "outputs": {"frame": _port("frame", _VF)},
    },
    # One timed text clip (v1 libass burn source); composited by the executor.
    "caption": {"inputs": {}, "outputs": {"frame": _port("frame", _VF)}},
    # Full-frame grade (v1 adjustment track) over the clip window.
    "adjustment": {"inputs": {"frame": _port("frame", _VF)},
                   "outputs": {"frame": _port("frame", _VF)}},
    # Generic clip look stack in v1 _picture order (transform -> motion ->
    # tone/effects -> masks); params carry the whole stack verbatim.
    "effect": {"inputs": {"frame": _port("frame", _VF)},
               "outputs": {"frame": _port("frame", _VF)}},
    # Project audio policy (v1 audio_duck / audio_loudness).
    "duck": {
        "inputs": {"voice": _port("voice", _AS),
                   "music": _port("music", _AS, optional=True)},
        "outputs": {"samples": _port("samples", _AS)},
    },
    "loudness": {"inputs": {"samples": _port("samples", _AS)},
                 "outputs": {"samples": _port("samples", _AS)}},
}

NODE_KINDS: frozenset[str] = frozenset(NODE_PORTS)

#: Documented widening: a single video frame may satisfy a sequence input.
_WIDENING: frozenset[tuple[str, str]] = frozenset({("video_frame", "frame_sequence")})


def _schema(message: str, location: dict[str, Any], hint: str) -> Exception:
    return err("SCHEMA", message, location=location, suggestions=[{"hint": hint}])


def _mismatch(message: str, location: dict[str, Any], hint: str) -> Exception:
    return err("PORT_MISMATCH", message, location=location,
               suggestions=[{"hint": hint}])


def _check_timebase(tb: Timebase, node_id: str | None) -> None:
    if tb.fps_num <= 0 or tb.fps_den <= 0:
        location: dict[str, Any] = {"fps_num": tb.fps_num, "fps_den": tb.fps_den}
        if node_id is not None:
            location["node_id"] = node_id
        raise _schema(
            f"Timebase must be positive, got {tb.fps_num}/{tb.fps_den}",
            location,
            "use fps_num > 0 and fps_den > 0, e.g. 30000/1001",
        )


def _is_compatible(source: str, target: str) -> bool:
    return source == target or (source, target) in _WIDENING


def _check_edge(plan_node: IRNodeV2, source: IRNodeV2, port: IRPort) -> None:
    """Type-check ``plan_node.port <- source`` using the resolution rules."""
    source_ports = NODE_PORTS[source.kind]["outputs"]
    location = {"node_id": plan_node.id, "port": port.name, "source": source.id}

    if not source_ports:
        # Sinks produce files, not PortType values. The single documented
        # hand-off is mux consuming the encode job as an ordering dependency.
        ordering_only = (plan_node.kind == "mux" and source.kind == "encode"
                         and port.name == "video")
        if ordering_only:
            return
        raise _mismatch(
            f"{plan_node.id}.{port.name} cannot consume {source.id}: "
            f"{source.kind} has no output ports",
            location,
            "the only sink ordering edge is mux.video = encode; every other "
            "input needs a typed producer (e.g. transform2d, audio_mix)",
        )

    if port.name in source_ports:
        source_port = source_ports[port.name]
    elif len(source_ports) == 1:
        source_port = next(iter(source_ports.values()))
    else:
        raise _mismatch(
            f"{plan_node.id}.{port.name} -> {source.id}: {source.kind} has "
            f"several outputs {sorted(source_ports)} and none is named "
            f"'{port.name}'",
            location,
            f"rename the input port to one of {sorted(source_ports)} or "
            "insert an adapter node",
        )

    if not _is_compatible(source_port.type, port.type):
        raise _mismatch(
            f"{plan_node.id}.{port.name} expects {port.type} but {source.id}."
            f"{source_port.name} produces {source_port.type}",
            {**location, "expected": port.type, "actual": source_port.type},
            "wire a producer of the expected port type, or add a converter node",
        )


def validate_plan(plan: RenderPlanV2) -> RenderPlanV2:
    """Validate the DAG and return ``plan`` unchanged.

    Raises ``DomainError`` with code ``SCHEMA`` (structure, kinds, references,
    cycles, timebase, bounds) or ``PORT_MISMATCH`` (port names, arity, types).
    """
    _check_timebase(plan.timebase, None)
    if plan.width <= 0 or plan.height <= 0:
        raise _schema(
            f"Plan canvas must be positive, got {plan.width}x{plan.height}",
            {"width": plan.width, "height": plan.height},
            "set width and height in pixels, e.g. 1920x1080",
        )

    nodes: dict[str, IRNodeV2] = {}
    for node in plan.nodes:
        if node.id in nodes:
            raise _schema(
                f"Duplicate node id '{node.id}'",
                {"node_id": node.id},
                "give every node a unique id",
            )
        nodes[node.id] = node

    for node in plan.nodes:
        if node.start_frame < 0 or node.duration_frames < 0:
            raise _schema(
                f"{node.id} has negative timing "
                f"(start_frame={node.start_frame}, "
                f"duration_frames={node.duration_frames})",
                {"node_id": node.id},
                "timing is integer frames >= 0",
            )
        if node.timebase is not None:
            _check_timebase(node.timebase, node.id)
        if node.kind not in NODE_PORTS:
            raise _schema(
                f"Unknown node kind '{node.kind}' on {node.id}",
                {"node_id": node.id, "kind": node.kind},
                f"use one of {sorted(NODE_KINDS)}",
            )

    for node in plan.nodes:
        declared = NODE_PORTS[node.kind]["inputs"]
        for port_name, source_id in node.inputs.items():
            port = declared.get(port_name)
            if port is None:
                raise _mismatch(
                    f"{node.id} ({node.kind}) has no input port '{port_name}'",
                    {"node_id": node.id, "port": port_name},
                    f"connect one of {sorted(declared) or 'nothing (this kind has no inputs)'}",
                )
            if source_id == node.id:
                raise _schema(
                    f"{node.id} consumes its own output on '{port_name}'",
                    {"node_id": node.id, "port": port_name},
                    "wire the port to a different node",
                )
            source = nodes.get(source_id)
            if source is None:
                raise _schema(
                    f"{node.id}.{port_name} references missing node '{source_id}'",
                    {"node_id": node.id, "port": port_name, "source": source_id},
                    "add the producer node or fix the reference",
                )
            _check_edge(node, source, port)

        for port_name, port in declared.items():
            if not port.optional and port_name not in node.inputs:
                raise _mismatch(
                    f"{node.id} ({node.kind}) is missing required input "
                    f"'{port_name}' ({port.type})",
                    {"node_id": node.id, "port": port_name,
                     "expected": port.type},
                    f"wire {node.id}.{port_name} to a producer of {port.type}",
                )

    for out_id in plan.outputs:
        if out_id not in nodes:
            raise _schema(
                f"Plan output '{out_id}' is not a node",
                {"output": out_id},
                "list output node ids only, e.g. ['mux']",
            )

    _toposort(plan.nodes)  # raises SCHEMA on a cycle
    return plan


def _dependencies(node: IRNodeV2, ids: set[str]) -> set[str]:
    return {src for src in node.inputs.values() if src in ids and src != node.id}


def _toposort(nodes: list[IRNodeV2]) -> list[str]:
    """Kahn's algorithm, smallest node id first at every step (deterministic)."""
    ids = {node.id for node in nodes}
    deps = {node.id: _dependencies(node, ids) for node in nodes}
    consumers: dict[str, list[str]] = {node_id: [] for node_id in ids}
    for node_id, wants in deps.items():
        for source in wants:
            consumers[source].append(node_id)

    ready = [node_id for node_id, wants in deps.items() if not wants]
    heapq.heapify(ready)
    order: list[str] = []
    while ready:
        current = heapq.heappop(ready)
        order.append(current)
        for consumer in consumers[current]:
            deps[consumer].discard(current)
            if not deps[consumer]:
                heapq.heappush(ready, consumer)

    if len(order) != len(ids):
        pending = sorted(ids - set(order))
        raise _schema(
            f"Render graph has a cycle among {pending}",
            {"nodes": pending},
            "break the loop: a node may not (directly or indirectly) feed itself",
        )
    return order


def toposort(plan: RenderPlanV2) -> list[str]:
    """Return node ids in dependency order; ``SCHEMA`` for an invalid plan."""
    validate_plan(plan)
    return _toposort(plan.nodes)


def plan_warnings(plan: RenderPlanV2) -> list[dict[str, Any]]:
    """Non-fatal observations. Never raises for warning-worthy input."""
    warnings: list[dict[str, Any]] = []
    nodes: dict[str, IRNodeV2] = {}
    for node in plan.nodes:
        nodes.setdefault(node.id, node)

    for node in plan.nodes:
        spec = NODE_PORTS.get(node.kind)
        if spec is None:
            continue
        for port_name, port in spec["inputs"].items():
            if port.optional and port_name not in node.inputs:
                warnings.append({
                    "code": "OPTIONAL_INPUT_UNCONNECTED",
                    "severity": "warn",
                    "node_id": node.id,
                    "port": port_name,
                    "message": f"{node.id}.{port_name} is optional and unconnected",
                })

    reachable: set[str] = set()
    stack = [out_id for out_id in plan.outputs if out_id in nodes]
    while stack:
        node_id = stack.pop()
        if node_id in reachable:
            continue
        reachable.add(node_id)
        stack.extend(src for src in nodes[node_id].inputs.values() if src in nodes)

    for node in plan.nodes:
        if node.id not in reachable:
            warnings.append({
                "code": "UNREACHABLE_NODE",
                "severity": "warn",
                "node_id": node.id,
                "message": f"{node.id} does not feed any plan output",
            })
    return warnings

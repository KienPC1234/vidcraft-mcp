"""VCM multi-scene composition system (EXP-09/10, Wave 2 foundation).

Typed scene graph for reusable code-generated videos: a ``Composition`` holds
ordered ``Scene`` entries; scenes hold ``Layer`` entries (media, component,
or nested precomposition); every duration is integer frames in the
composition timebase. This module is pure models + timing resolution — it
never renders, never touches the browser, and never duplicates timeline
semantics (the project timeline stays the editorial source of truth).

Determinism: ``flatten`` maps nested precompositions to absolute frame
windows in one deterministic pass (scenes in order, layers sorted by id for
ties). Rendering frame N never requires frames 0..N-1: each window carries
its own ``(composition_id, scene_id, local_frame)`` address. Stateful
simulations are out of scope — compositions declaring ``stateful: true``
are rejected with ``UNSUPPORTED`` instead of silently mis-rendered.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from vidcraft.domain.errors import err

LayerKind = Literal["media", "component", "precomp", "audio_cue"]


def _schema(message: str, location: dict[str, Any], hint: str):
    return err("SCHEMA", message, location=location,
               suggestions=[{"hint": hint}])


class Timebase(BaseModel):
    fps_num: int = Field(default=30, gt=0)
    fps_den: int = Field(default=1, gt=0)


class Layer(BaseModel):
    """One addressable element inside a scene."""

    id: str = Field(min_length=1, max_length=80)
    kind: LayerKind = "media"
    #: media: project asset id; component: registered component name;
    #: precomp: nested composition id; audio_cue: asset id.
    ref: str = Field(min_length=1, max_length=200)
    #: Scene-local window (integer frames).
    start_frame: int = Field(ge=0)
    duration_frames: int = Field(gt=0, le=864000)
    #: JSON-safe params (component props / media fit / cue gain).
    params: dict[str, Any] = Field(default_factory=dict)
    opacity: float = Field(default=1.0, ge=0.0, le=1.0)


class Scene(BaseModel):
    """One scene: fixed duration, background, layer stack."""

    id: str = Field(min_length=1, max_length=80)
    duration_frames: int = Field(gt=0, le=864000)
    background: str = Field(default="#000000")
    layers: list[Layer] = Field(default_factory=list)
    #: Transition into the NEXT scene (transition registry id + overlap).
    transition_out: str = ""
    transition_frames: int = Field(default=0, ge=0)
    params: dict[str, Any] = Field(default_factory=dict)

    @field_validator("layers")
    @classmethod
    def _unique_layers(cls, value: list[Layer]) -> list[Layer]:
        ids = [layer.id for layer in value]
        if len(set(ids)) != len(ids):
            raise ValueError("layer ids must be unique within a scene")
        return value

    @model_validator(mode="after")
    def _layers_fit_scene(self):
        for layer in self.layers:
            if layer.start_frame + layer.duration_frames > self.duration_frames:
                raise ValueError(
                    f"layer {layer.id} window exceeds scene "
                    f"{self.id} duration {self.duration_frames}")
        if self.transition_frames > self.duration_frames:
            raise ValueError("transition_frames exceeds scene duration")
        return self


class SceneWindow(BaseModel):
    """Flattened address: absolute project frames + local scene frame."""

    composition_id: str
    scene_id: str
    start_frame: int
    duration_frames: int
    layer_id: str = ""
    layer_kind: str = ""
    layer_ref: str = ""
    params: dict[str, Any] = Field(default_factory=dict)


class Composition(BaseModel):
    """Reusable multi-scene composition (editable source, no bytes)."""

    id: str = Field(min_length=1, max_length=120)
    schema_version: str = "vcm-composition/1"
    timebase: Timebase = Field(default_factory=Timebase)
    width: int = Field(default=1920, gt=0, le=8192)
    height: int = Field(default=1080, gt=0, le=8192)
    scenes: list[Scene] = Field(min_length=1)
    #: Shared design tokens (colors, font stacks) by name.
    tokens: dict[str, str] = Field(default_factory=dict)
    stateful: bool = False

    @field_validator("scenes")
    @classmethod
    def _unique_scenes(cls, value: list[Scene]) -> list[Scene]:
        ids = [scene.id for scene in value]
        if len(set(ids)) != len(ids):
            raise ValueError("scene ids must be unique within a composition")
        return value

    def total_frames(self) -> int:
        """Sum of scene durations (transitions overlap, not extend)."""
        return sum(scene.duration_frames for scene in self.scenes)

    def scene_windows(self) -> list[SceneWindow]:
        """Scene-level absolute windows in order (no layer expansion)."""
        out: list[SceneWindow] = []
        cursor = 0
        for scene in self.scenes:
            out.append(SceneWindow(composition_id=self.id, scene_id=scene.id,
                                   start_frame=cursor,
                                   duration_frames=scene.duration_frames))
            cursor += scene.duration_frames
        return out


def flatten(composition: Composition,
            library: dict[str, Composition] | None = None) -> list[SceneWindow]:
    """Expand scenes + nested precomps into absolute layer windows.

    ``library`` maps composition id -> Composition for ``precomp`` layers.
    Nested compositions are time-mapped 1:1 (no implicit retime: a layer
    window whose duration differs from the nested total is ``SCHEMA``).
    Cycles raise ``SCHEMA``. Output is sorted by (start_frame, layer id) —
    deterministic across runs and processes.
    """
    if composition.stateful:
        raise err("UNSUPPORTED",
                  f"composition {composition.id!r} declares stateful "
                  "simulation; deterministic frame evaluation is required",
                  location={"composition_id": composition.id},
                  suggestions=[{"hint": "set stateful=false or provide a "
                                        "checkpointed replay contract"}])
    lib = dict(library or {})
    lib[composition.id] = composition
    out: list[SceneWindow] = []
    cursor = 0
    for scene in composition.scenes:
        for layer in sorted(scene.layers,
                           key=lambda lay: (lay.start_frame, lay.id)):
            if layer.kind == "precomp":
                nested = lib.get(layer.ref)
                if nested is None:
                    raise _schema(
                        f"precomp layer {layer.id!r} references unknown "
                        f"composition {layer.ref!r}",
                        {"layer_id": layer.id, "ref": layer.ref},
                        "add the nested composition to `library`")
                _assert_acyclic(nested, lib, stack=[composition.id])
                total = nested.total_frames()
                if total != layer.duration_frames:
                    raise _schema(
                        f"precomp {layer.ref!r} total {total} != layer window "
                        f"{layer.duration_frames} (no implicit retime)",
                        {"layer_id": layer.id, "ref": layer.ref},
                        "size the layer window to the nested total")
                sub = flatten(nested, lib)
                for win in sub:
                    out.append(SceneWindow(
                        composition_id=win.composition_id,
                        scene_id=win.scene_id,
                        start_frame=cursor + layer.start_frame
                        + win.start_frame,
                        duration_frames=win.duration_frames,
                        layer_id=f"{layer.id}/{win.layer_id or win.scene_id}",
                        layer_kind=win.layer_kind or "scene",
                        layer_ref=win.layer_ref,
                        params={**win.params, **layer.params}))
            else:
                out.append(SceneWindow(
                    composition_id=composition.id, scene_id=scene.id,
                    start_frame=cursor + layer.start_frame,
                    duration_frames=layer.duration_frames,
                    layer_id=layer.id, layer_kind=layer.kind,
                    layer_ref=layer.ref, params=dict(layer.params)))
        cursor += scene.duration_frames
    out.sort(key=lambda w: (w.start_frame, w.layer_id))
    return out


def _assert_acyclic(comp: Composition, lib: dict[str, Composition],
                    stack: list[str]) -> None:
    for scene in comp.scenes:
        for layer in scene.layers:
            if layer.kind != "precomp":
                continue
            if layer.ref in stack:
                raise _schema(
                    f"composition cycle: {' -> '.join([*stack, layer.ref])}",
                    {"ref": layer.ref, "stack": stack},
                    "nested compositions must form a DAG")
            nested = lib.get(layer.ref)
            if nested is not None:
                _assert_acyclic(nested, lib, [*stack, layer.ref])

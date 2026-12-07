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
    lib = {**(library or {}), composition.id: composition}
    out: list[SceneWindow] = []

    def visit(comp: Composition, offset: int, prefix: str,
              inherited: dict[str, Any], stack: tuple[str, ...]) -> None:
        if comp.id in stack:
            raise _schema(
                f"composition cycle: {' -> '.join((*stack, comp.id))}",
                {"ref": comp.id, "stack": list(stack)},
                "nested compositions must form a DAG")
        if comp.stateful:
            raise err("UNSUPPORTED",
                      f"composition {comp.id!r} declares stateful simulation",
                      location={"composition_id": comp.id},
                      suggestions=[{"hint": "use deterministic frame evaluation"}])
        start = offset
        for scene in comp.scenes:
            for layer in scene.layers:
                layer_start = start + layer.start_frame
                layer_path = f"{prefix}{layer.id}"
                params = {**layer.params, **inherited}
                if layer.kind != "precomp":
                    out.append(SceneWindow(
                        composition_id=comp.id, scene_id=scene.id,
                        start_frame=layer_start, duration_frames=layer.duration_frames,
                        layer_id=layer_path, layer_kind=layer.kind,
                        layer_ref=layer.ref, params=params))
                    continue
                nested = lib.get(layer.ref)
                if nested is None:
                    raise _schema(
                        f"precomp layer {layer.id!r} references unknown composition {layer.ref!r}",
                        {"layer_id": layer.id, "ref": layer.ref},
                        "add the nested composition to library")
                if nested.total_frames() != layer.duration_frames:
                    raise _schema(
                        f"precomp {layer.ref!r} total {nested.total_frames()} != layer window "
                        f"{layer.duration_frames} (no implicit retime)",
                        {"layer_id": layer.id, "ref": layer.ref},
                        "size the layer window to the nested total")
                left, right = comp.timebase, nested.timebase
                if left.fps_num * right.fps_den != right.fps_num * left.fps_den:
                    raise _schema("precomp frame rate differs from the parent",
                                  {"layer_id": layer.id, "ref": layer.ref},
                                  "use the parent composition frame rate")
                visit(nested, layer_start, f"{layer_path}/", params, (*stack, comp.id))
            start += scene.duration_frames

    visit(composition, 0, "", {}, ())
    out.sort(key=lambda window: (window.start_frame, window.layer_id))
    return out

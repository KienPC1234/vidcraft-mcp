"""Compile a typed scene graph into deterministic HTML for the browser renderer."""
from __future__ import annotations

import html
import json
import re
from pathlib import Path

from vidcraft.codevideo import components, composition as graph
from vidcraft.codevideo.composition import Composition
from vidcraft.domain.errors import DomainError, err


def _schema(message: str, location: dict, hint: str) -> DomainError:
    return err("SCHEMA", message, location=location, suggestions=[{"hint": hint}])


def _motion_attrs(params: dict) -> str:
    """Constrained deterministic animation primitive (no arbitrary JS).

    ``layer.params["motion"]`` may carry ``rotate_deg_per_frame`` and/or
    ``translate_x_px_per_frame`` (finite numbers, bounded). The staged seek
    script applies ``transform: translateX(local*tx) rotate(local*rot)`` to
    the layer wrapper, so animation is a pure function of the local frame:
    deterministic, random-access, wall-clock free.
    """
    motion = params.get("motion")
    if not isinstance(motion, dict):
        return ""
    try:
        rot = float(motion.get("rotate_deg_per_frame", 0.0))
        tx = float(motion.get("translate_x_px_per_frame", 0.0))
    except (TypeError, ValueError):
        raise _schema("layer motion values must be numbers",
                      {"motion": motion},
                      "use finite rotate_deg_per_frame / "
                      "translate_x_px_per_frame") from None
    for value in (rot, tx):
        if value != value or value in (float("inf"), float("-inf")):
            raise _schema("layer motion values must be finite",
                          {"motion": motion},
                          "use finite numbers")
    if abs(rot) > 360 or abs(tx) > 4096:
        raise _schema("layer motion exceeds bounds (|rot|<=360, |tx|<=4096)",
                      {"motion": motion},
                      "keep per-frame motion within bounds")
    if rot == 0.0 and tx == 0.0:
        return ""
    return f' data-motion="1" data-rot="{rot}" data-tx="{tx}"'


#: Scene background allow-list: strict hex (staged into an attribute/style).
_HEX_BG = re.compile(r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?")


def _attr(value: object) -> str:
    """Escape one interpolated value for a double-quoted HTML attribute."""
    return html.escape(str(value), quote=True)


def _safe_background(raw: object, *, scene_id: str) -> str:
    """Scene backgrounds must be #RRGGBB[AA] (or the keyword transparent).

    Anything else is SCHEMA: an unvalidated string would land inside a
    ``style``/attribute context in the staged page.
    """
    bg = str(raw or "#000000")
    if bg == "transparent":
        return bg
    if _HEX_BG.fullmatch(bg):
        return bg
    raise _schema(f"scene {scene_id!r} background {bg!r} is not "
                  "#RRGGBB[AA] or transparent",
                  {"scene_id": scene_id, "background": bg},
                  "use a hex color such as #101828")


def _scene_section(comp_id: str,
                   scene: graph.Scene,
                   media_slots: dict[str, str], start: int) -> str:
    """Render one scene to a hidden section (components server-side)."""
    parts: list[str] = []
    for layer in scene.layers:
        opacity = f"opacity:{layer.opacity};" if layer.opacity < 1.0 else ""
        motion = _motion_attrs(dict(layer.params or {}))
        window = f' data-layer-start="{layer.start_frame}" data-layer-duration="{layer.duration_frames}"'
        if layer.kind == "media":
            slot = f"slot-{len(media_slots)}"
            media_slots[slot] = layer.ref
            parts.append(
                f'<img data-vc-slot="{_attr(slot)}" class="lyr" '
                f'style="{opacity}"{motion}{window}/>')
        elif layer.kind == "component":
            try:
                snippet = components.render_component(layer.ref,
                                                       dict(layer.params))
            except Exception as exc:  # noqa: BLE001 - typed below
                raise _schema(
                    f"unknown component {layer.ref!r} in scene {scene.id!r}: "
                    + " ".join(str(exc).split())[:200],
                    {"scene_id": scene.id, "layer_id": layer.id},
                    "use one of the names in codevideo.components.COMPONENTS"
                ) from exc
            parts.append(f'<div class="lyr" style="{opacity}"{motion}{window}>'
                         f"{snippet}</div>")
        elif layer.kind == "precomp":
            parts.append(
                f'<div class="lyr nested" data-precomp="{_attr(layer.ref)}" '
                f'style="{opacity}"{motion}{window}></div>')
        else:  # audio_cue: no pixels, listed in result metadata.
            parts.append(f"<!-- audio:{_attr(layer.ref)} -->")
    bg = _safe_background(scene.background, scene_id=scene.id)
    inner = "\n".join(parts)
    return (f'<section class="scene" data-comp="{_attr(comp_id)}" '
            f'data-scene="{_attr(scene.id)}" data-start="{start}" '
            f'data-duration="{scene.duration_frames}" style="background:{_attr(bg)}">'
            f'{inner}</section>')


_SEEK_JS = """
(() => {
  const templates = new Map(
    Array.from(document.querySelectorAll("template[data-composition]"),
      item => [item.dataset.composition, Array.from(item.content.children)])
  );

  function show(container, composition, frame) {
    const scene = templates.get(composition).find(section => {
      const start = Number(section.dataset.start);
      return start <= frame && frame < start + Number(section.dataset.duration);
    });
    if (!scene) {
      container.replaceChildren();
      return 0;
    }
    const active = scene.cloneNode(true);
    const local = frame - Number(scene.dataset.start);
    for (const layer of Array.from(active.children)) {
      const layerFrame = local - Number(layer.dataset.layerStart);
      if (layerFrame < 0 || layerFrame >= Number(layer.dataset.layerDuration)) {
        layer.remove();
        continue;
      }
      if (layer.dataset.precomp) show(layer, layer.dataset.precomp, layerFrame);
      if (layer.dataset.motion) {
        const rot = Number(layer.dataset.rot) * layerFrame;
        const tx = Number(layer.dataset.tx) * layerFrame;
        layer.style.transform = `translateX(${tx}px) rotate(${rot}deg)`;
      }
      if (layer.dataset.vcSlot) {
        const uri = (window.__VCM_MEDIA__ || {})[layer.dataset.vcSlot];
        if (uri) layer.src = uri;
      }
    }
    container.replaceChildren(active);
    return local;
  }

  const stage = document.querySelector("main");
  window.VidCraft = { seek(frame) {
    window.__VCM_FRAME__ = show(stage, stage.dataset.root, frame);
    return frame;
  }};
  window.VidCraft.seek(0);
})();
"""


def stage_composition(stage: Path, composition: Composition,
                      library: dict[str, Composition]) -> dict:
    """Stage only the root and its referenced compositions."""
    lib = {**library, composition.id: composition}
    flattened = graph.flatten(composition, lib)
    media_slots: dict[str, str] = {}
    templates: dict[str, str] = {}

    def compile_template(cid: str) -> None:
        if cid in templates:
            return
        comp = lib[cid]
        sections = [_scene_section(cid, scene, media_slots, window.start_frame)
                    for scene, window in zip(comp.scenes, comp.scene_windows())]
        templates[cid] = (f'<template data-composition="{_attr(cid)}">'
                          + "".join(sections) + "</template>")
        for scene in comp.scenes:
            for layer in scene.layers:
                if layer.kind == "precomp":
                    compile_template(layer.ref)

    compile_template(composition.id)
    windows = [{"start": window.start_frame, "dur": window.duration_frames,
                "comp": window.composition_id, "scene": window.scene_id,
                "cues": [layer.ref for layer in scene.layers if layer.kind == "audio_cue"]}
               for scene, window in zip(composition.scenes, composition.scene_windows())]
    table = {"windows": windows, "media_slots": media_slots,
             "total": composition.total_frames()}
    page = ("<!doctype html><html><head><meta charset=\"utf-8\">"
            "<style>html,body{margin:0;width:100%;height:100%;overflow:hidden}"
            ".scene,.lyr{position:absolute;inset:0;width:100%;height:100%}"
            "</style></head><body>"
            f'<main data-root="{_attr(composition.id)}"></main>'
            + "".join(templates.values())
            + f"<script>{_SEEK_JS}</script></body></html>")
    (stage / "entry.html").write_text(page, encoding="utf-8")
    (stage / "table.json").write_text(
        json.dumps(table, sort_keys=True, ensure_ascii=False), encoding="utf-8")
    return {**table, "audio_windows": [window for window in flattened
                                      if window.layer_kind == "audio_cue"]}

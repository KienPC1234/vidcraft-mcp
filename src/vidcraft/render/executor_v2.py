"""RenderIR v2 minimal still executor (EXP-07, Wave 3 foundation).

Executes a documented subset of ``RenderPlanV2`` to a single still ``PIL``
frame at plan canvas size. This is the first real executor stage: every node
kind it claims is genuinely evaluated, and every other kind fails loudly with
``UNSUPPORTED`` instead of a silent fallback.

Supported node kinds
--------------------
* ``color_source`` — ``params["color"]`` hex (default ``#808080``); full canvas.
* ``image_decode`` — ``params["asset_id"]`` resolved through the caller-supplied
  ``images`` map (caller-loaded ``PIL.Image``; this module never reads disk);
  ``params["fit"]`` is ``cover`` (default) or ``fit``.
* ``transform2d`` — ``params`` ``scale`` (0.01..8.0, default 1.0),
  ``dx``/``dy`` pixels (default 0), ``opacity`` (0..1, default 1.0). Non-zero
  ``rotate_deg`` is ``UNSUPPORTED`` (no silent snap to zero).
* ``blend`` — straight-alpha compositing in ``normal``/``multiply``/
  ``screen``/``overlay``/``darken``/``lighten``/``add`` (sRGB-direct, see
  ``render.compositing``); ``params["opacity"]`` 0..1 (default 1.0).
* ``color_correct`` — numeric ``brightness``/``contrast``/``saturation``
  executed through the ``image_dsp`` verbs.
* ``adjustment`` — full-frame grade: ``params["effects"]`` is an
  ``image_dsp`` stack (unknown verbs are ``UNSUPPORTED``); optional
  ``params["transform"]`` placement (scale/dx/dy/opacity).
* ``effect`` — ``params["effect_id"]`` in the ``fx.*`` code-effect registry
  (``render.code_effects``); clip-stack replay without an actionable
  ``fx.*`` id stays ``UNSUPPORTED``.
* ``transition`` — ``params["transition_id"]`` mapped through
  ``TRANSITION_MAP`` (crossfade/dip/wipe); ``params["progress"]`` 0..1
  (default 0.5). Unmapped ids (notably ``transition.cut``, which has no
  overlap window) are ``UNSUPPORTED`` — never faked with a fade.
* ``composite`` — single-producer passthrough (the documented ``video_frame``
  widening for ``frame_sequence``).
* ``caption`` — ``params["text"]`` (1..280 chars) rasterized through the
  thumbnail text pipeline (outline / shadow / gradient supported via the same
  ``TextStyle`` fields); optional ``params["style"]`` mapping.
* ``encode`` — still-preview passthrough of its ``frame`` input (file encoding
  is out of scope for the still stage).

Honest limits (also emitted as result warnings):

* Time is collapsed: every node is evaluated once at its full canvas extent.
  Range/overlap spans (``concat``) and audio (``audio_decode``, ``audio_mix``,
  ``duck``, ``loudness``) plus ``mux``, ``mask``, ``color_source``-adjacent
  ``code_scene``/``code_overlay`` remain ``UNSUPPORTED`` in the still stage.
  V1 (``compiler`` + ``ffmpeg_backend``) remains the delivery path; the
  motion executor (multi-frame evaluation) is a later slice.
"""
from __future__ import annotations

from typing import Any

from PIL import Image
from pydantic import BaseModel, Field

from vidcraft.domain.errors import err
from vidcraft.render import code_effects, compositing
from vidcraft.render import ir_v2
from vidcraft.render import image_dsp
from vidcraft.render.design_tokens import CanvasSpec, Color, TextStyle
from vidcraft.render.thumbnail import (
    ColorBackground,
    TextLayer,
    ThumbnailSpec,
    render_thumbnail,
)

STILL_KINDS = frozenset({
    "color_source", "image_decode", "transform2d", "blend",
    "composite", "caption", "encode", "color_correct", "adjustment",
    "effect", "transition",
})

#: v1 transition ids the still stage can execute honestly. Anything else —
#: notably transitions with no CPU implementation — stays ``UNSUPPORTED``.
#: `transition.cut` is intentionally absent: a cut has no overlap window, so
#: executing it as a blend would be a silent semantic change.
TRANSITION_MAP = {
    "transition.crossfade": ("tx.crossfade", {}),
    "transition.dip_to_black": ("tx.dip_black", {}),
    "transition.wipe_left": ("tx.wipe", {"direction": "left"}),
    "transition.wipe_right": ("tx.wipe", {"direction": "right"}),
    "transition.wipe_up": ("tx.wipe", {"direction": "up"}),
    "transition.wipe_down": ("tx.wipe", {"direction": "down"}),
}


def _unsupported(node_id: str, kind: str, hint: str):
    return err("UNSUPPORTED",
               f"v2 still executor does not implement node kind {kind!r} "
               f"(node {node_id!r})",
               location={"node_id": node_id, "kind": kind},
               suggestions=[{"hint": hint}])


class StillResult(BaseModel):
    """One evaluated still frame plus execution metadata."""

    model_config = {"arbitrary_types_allowed": True}

    image: Any = Field(repr=False)
    width: int
    height: int
    executed: list[str] = Field(default_factory=list)
    warnings: list[dict[str, Any]] = Field(default_factory=list)


def supported_report(plan: ir_v2.RenderPlanV2) -> dict[str, Any]:
    """Report which plan nodes this stage can / cannot execute (no I/O)."""
    ir_v2.validate_plan(plan)
    supported = [n.id for n in plan.nodes if n.kind in STILL_KINDS]
    unsupported = [{"node_id": n.id, "kind": n.kind}
                   for n in plan.nodes if n.kind not in STILL_KINDS]
    return {"supported": supported, "unsupported": unsupported,
            "executable": not unsupported}


def _node(node_map: dict[str, ir_v2.IRNodeV2], node_id: str) -> ir_v2.IRNodeV2:
    return node_map[node_id]


def _resolve_effect_id(params: dict[str, Any]) -> str | None:
    """Find the actionable code-effect id in v2 effect params, if any."""
    if isinstance(params.get("effect_id"), str):
        return str(params["effect_id"])
    raw = params.get("effects")
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict) \
                    and str(item.get("id", "")).startswith("fx."):
                return str(item["id"])
    return None


def _opacity(params: dict[str, Any], node_id: str) -> float:
    opacity = float(params.get("opacity", 1.0))
    if not 0.0 <= opacity <= 1.0:
        raise err("SCHEMA", f"opacity {opacity} out of 0..1",
                  location={"node_id": node_id, "opacity": opacity},
                  suggestions=[{"hint": "keep opacity in 0..1"}])
    return opacity


def _apply_placement(img: Image.Image, params: dict[str, Any], node_id: str,
                     width: int, height: int) -> Image.Image:
    """Shared scale/translate/opacity placement for still nodes."""
    if float(params.get("rotate_deg", 0.0)) != 0.0:
        raise _unsupported(node_id, "placement",
                           "rotation is not implemented in the still stage")
    scale = float(params.get("scale", 1.0))
    if not 0.01 <= scale <= 8.0:
        raise err("SCHEMA", f"scale {scale} out of 0.01..8.0",
                  location={"node_id": node_id, "scale": scale},
                  suggestions=[{"hint": "keep scale in 0.01..8.0"}])
    opacity = _opacity(params, node_id)
    dx, dy = int(params.get("dx", 0)), int(params.get("dy", 0))
    layer = img.resize((max(1, int(img.width * scale)),
                        max(1, int(img.height * scale))),
                       Image.Resampling.LANCZOS)
    if opacity < 1.0:
        alpha = layer.getchannel("A").point(lambda v: int(v * opacity))
        layer.putalpha(alpha)
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    canvas.alpha_composite(layer, ((width - layer.width) // 2 + dx,
                                  (height - layer.height) // 2 + dy))
    return canvas


#: image_dsp verbs the still stage executes (mirror of apply_stack).
STACK_VERBS = frozenset({
    "crop_rect", "rotate", "sharpen", "denoise", "vignette", "grain",
    "flip", "exposure", "brightness", "contrast", "saturation",
    "grayscale", "warm", "white_balance", "hsl", "levels", "curves",
    "masked_tone",
})


def _apply_stack(img: Image.Image, stack: Any, node_id: str) -> Image.Image:
    """Run an image_dsp edit stack; unknown verbs stay ``UNSUPPORTED``."""
    if not isinstance(stack, list):
        raise err("SCHEMA", "effects stack must be a list of {op, params}",
                  location={"node_id": node_id},
                  suggestions=[{"hint": "pass e.g. "
                                        "[{op: brightness, params: {value: 0.1}}]"}])
    for item in stack:
        if not isinstance(item, dict) or item.get("op") not in STACK_VERBS:
            raise _unsupported(
                node_id, "adjustment",
                f"stack verb {item.get('op') if isinstance(item, dict) else item!r} "
                "is not implemented in the still stage")
        if not isinstance(item.get("params"), dict):
            raise err("SCHEMA", "each stack entry needs op + params dict",
                      location={"node_id": node_id},
                      suggestions=[{"hint": "use {op: name, params: {...}}"}])
    try:
        return image_dsp.apply_stack(img.convert("RGB"),
                                     [dict(item) for item in stack])
    except (KeyError, TypeError, ValueError) as exc:
        raise err("SCHEMA", f"invalid stack entry: {exc}",
                  location={"node_id": node_id},
                  suggestions=[{"hint": "check param shapes for the verb"}]) from exc


def _color(params: dict[str, Any], key: str, default: str) -> tuple[int, ...]:
    raw = params.get(key, default)
    try:
        return Color(hex=str(raw)).rgba()
    except Exception:
        raise err("SCHEMA", f"param {key!r} must be #RRGGBB[AA], got {raw!r}",
                  location={"param": key, "value": raw},
                  suggestions=[{"hint": "use e.g. #FF0000"}]) from None


def _fit_canvas(img: Image.Image, width: int, height: int,
                fit: str) -> Image.Image:
    frame = img.convert("RGBA")
    if fit == "fit":
        ratio = min(width / frame.width, height / frame.height)
        resized = frame.resize((max(1, int(frame.width * ratio)),
                                max(1, int(frame.height * ratio))),
                               Image.Resampling.LANCZOS)
        canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        canvas.alpha_composite(resized, ((width - resized.width) // 2,
                                        (height - resized.height) // 2))
        return canvas
    ratio = max(width / frame.width, height / frame.height)
    resized = frame.resize((max(1, int(frame.width * ratio)),
                            max(1, int(frame.height * ratio))),
                           Image.Resampling.LANCZOS)
    left = (resized.width - width) // 2
    top = (resized.height - height) // 2
    return resized.crop((left, top, left + width, top + height))


def execute_still(plan: ir_v2.RenderPlanV2,
                  images: dict[str, Image.Image] | None = None) -> StillResult:
    """Evaluate the still-supported subset of ``plan`` to one frame."""
    ir_v2.validate_plan(plan)
    order = ir_v2.toposort(plan)
    node_map = {node.id: node for node in plan.nodes}
    width, height = plan.width, plan.height
    frames: dict[str, Image.Image] = {}
    warnings: list[dict[str, Any]] = []
    if any(n.duration_frames != (node_map[order[0]].duration_frames)
           for n in plan.nodes) or len({n.start_frame for n in plan.nodes}) > 1:
        warnings.append({"code": "TIME_COLLAPSED", "severity": "warn",
                         "message": "still stage evaluates every node once; "
                                    "start/duration spans are not modeled"})

    for node_id in order:
        node = node_map[node_id]
        params = dict(node.params)
        if node.kind == "color_source":
            frames[node_id] = Image.new("RGBA", (width, height),
                                        _color(params, "color", "#808080"))
        elif node.kind == "image_decode":
            asset_id = str(params.get("asset_id", ""))
            supplied = (images or {}).get(asset_id)
            if supplied is None:
                raise err("SCHEMA",
                          f"image_decode {node_id!r} needs images[{asset_id!r}]",
                          location={"node_id": node_id, "asset_id": asset_id},
                          suggestions=[{"hint": "pass the decoded PIL image "
                                                "in `images`"}])
            fit = str(params.get("fit", "cover"))
            if fit not in ("cover", "fit"):
                raise err("SCHEMA", f"fit must be cover|fit, got {fit!r}",
                          location={"node_id": node_id, "fit": fit},
                          suggestions=[{"hint": "use cover or fit"}])
            frames[node_id] = _fit_canvas(supplied, width, height, fit)
        elif node.kind == "transform2d":
            src = frames[_node(node_map, node_id).inputs["frame"]]
            frames[node_id] = _apply_placement(src, params, node_id,
                                               width, height)
        elif node.kind == "blend":
            base = frames[node.inputs["base"]].convert("RGBA")
            over = frames[node.inputs["over"]].convert("RGBA")
            mode = str(params.get("mode", "normal"))
            if mode not in ("normal", "multiply", "screen", "overlay",
                            "darken", "lighten", "add"):
                raise _unsupported(node_id, node.kind,
                                   f"blend mode {mode!r} is not implemented")
            opacity = _opacity(params, node_id)
            if over.size != base.size:
                over = _fit_canvas(over, base.width, base.height, "fit")
            frames[node_id] = compositing.blend(base, over,
                                               mode=mode,  # type: ignore[arg-type]
                                               opacity=opacity)
        elif node.kind == "color_correct":
            src = frames[node.inputs["frame"]]
            stack = []
            for key in ("brightness", "contrast", "saturation"):
                if key in params:
                    try:
                        value = float(params[key])
                    except (TypeError, ValueError):
                        raise err("SCHEMA",
                                  f"color_correct.{key} must be numeric",
                                  location={"node_id": node_id},
                                  suggestions=[{"hint": "use a number"}]) from None
                    stack.append({"op": key, "params": {"value": value}})
            frames[node_id] = _apply_stack(src, stack, node_id)
        elif node.kind == "adjustment":
            src = frames[node.inputs["frame"]]
            graded = _apply_stack(src, params.get("effects", []), node_id)
            placement = params.get("transform")
            if isinstance(placement, dict) and placement:
                graded = _apply_placement(graded, dict(placement), node_id,
                                          width, height)
            frames[node_id] = graded
        elif node.kind == "effect":
            src = frames[node.inputs["frame"]]
            effect_id = _resolve_effect_id(params)
            if effect_id is None:
                raise _unsupported(node_id, node.kind,
                                   "no actionable fx.* effect_id in params; "
                                   "clip-stack replay without a code effect "
                                   "stays unimplemented")
            raw_extra = params.get("params")
            extra: dict[str, Any] = dict(raw_extra) \
                if isinstance(raw_extra, dict) else {}
            fx_params = {k: v for k, v in params.items()
                         if k not in ("effect_id", "effects", "params")}
            frames[node_id] = code_effects.apply_effect(
                effect_id, src, {**fx_params, **extra})
        elif node.kind == "transition":
            a = frames[node.inputs["a"]]
            b = frames[node.inputs["b"]]
            tid = str(params.get("transition_id",
                                 params.get("effect_id", "")))
            mapped = TRANSITION_MAP.get(tid)
            if mapped is None:
                raise _unsupported(node_id, node.kind,
                                   f"transition {tid!r} has no CPU "
                                   "implementation; never faked with a fade")
            tx_id, base_params = mapped
            merged = dict(base_params)
            extra_params = params.get("params")
            if isinstance(extra_params, dict):
                for key, value in extra_params.items():
                    merged[str(key)] = value
            progress = params.get("progress", 0.5)
            try:
                progress_f = float(progress)
            except (TypeError, ValueError):
                raise err("SCHEMA", "transition progress must be 0..1",
                          location={"node_id": node_id},
                          suggestions=[{"hint": "pass params.progress"}]) from None
            frames[node_id] = code_effects.apply_transition(
                tx_id, a, b, progress_f, merged)
        elif node.kind == "composite":
            frames[node_id] = frames[node.inputs["layers"]]
        elif node.kind == "caption":
            text = str(params.get("text", ""))
            if not text.strip() or len(text) > 280:
                raise err("SCHEMA",
                          "caption params.text must be 1..280 chars",
                          location={"node_id": node_id},
                          suggestions=[{"hint": "pass the title string"}])
            style_kwargs: dict[str, Any] = {}
            raw_style = params.get("style")
            if isinstance(raw_style, dict):
                for key in ("size_px", "weight", "align", "outline_px",
                            "shadow_px", "line_height", "lang"):
                    if key in raw_style:
                        style_kwargs[key] = raw_style[key]
                for key in ("fill", "gradient_to", "outline", "shadow"):
                    if key in raw_style:
                        style_kwargs[key] = Color(hex=str(raw_style[key]))
                if "font_stack" in raw_style and isinstance(
                        raw_style["font_stack"], list):
                    style_kwargs["font_stack"] = [
                        str(f) for f in raw_style["font_stack"]]
            style = TextStyle(**style_kwargs)
            spec = ThumbnailSpec(
                canvas=CanvasSpec(width=width, height=height),
                background=ColorBackground(color=Color(hex="#00000000")),
                layers=[TextLayer(text=text, style=style,
                                  center_x=float(params.get("center_x", 0.5)),
                                  center_y=float(params.get("center_y", 0.5)))])
            result = render_thumbnail(spec)
            frames[node_id] = result.image.convert("RGBA")
            warnings.extend(result.warnings)
        elif node.kind == "encode":
            frames[node_id] = frames[node.inputs["frame"]]
        else:
            raise _unsupported(node_id, node.kind,
                               "wait for the EXP-08 motion slice or flatten "
                               "in v1")

    if not plan.outputs:
        raise err("SCHEMA", "plan has no outputs",
                  location={},
                  suggestions=[{"hint": "list output node ids"}])
    last = frames[plan.outputs[-1]]
    return StillResult(image=last, width=width, height=height,
                       executed=order, warnings=warnings)

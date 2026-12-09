"""Validators for keyframes, curves, masks, transforms (pure, no I/O)."""
from __future__ import annotations

from typing import Any, cast

from vidcraft.domain import errors as E

TRANSFORM_RANGES = {
    "scale": (0.1, 8.0), "scale_x": (0.1, 8.0), "scale_y": (0.1, 8.0),
    "rotation_deg": (-180.0, 180.0), "x": (-8192.0, 8192.0), "y": (-8192.0, 8192.0),
}
TRANSFORM_BLENDS = ("normal", "screen", "multiply", "add", "darken", "lighten")

MOTION_RANGES = {
    "scale": (0.1, 4.0), "x": (-8192.0, 8192.0), "y": (-8192.0, 8192.0),
    "gain": (-60.0, 24.0),
    "brightness": (-1.0, 1.0), "contrast": (0.0, 2.0), "saturation": (0.0, 2.0),
}
GRADE_PROPS = ("brightness", "contrast", "saturation")


def validate_mask_track(raw: list, shape: str, params: dict, clip_id: str) -> list[dict]:
    """Tracked-mask keyframes: >=2 sorted unique frames, per-shape geometry."""
    from vidcraft.domain import errors as _E

    if shape not in ("rect", "ellipse", "polygon"):
        raise _E.err("SCHEMA", f"mask shape '{shape}' must be rect|ellipse|polygon",
                     location={"clip_id": clip_id})
    try:
        feather = float(params.get("feather_px", 20.0))
        value = float(params.get("value", 0.5))
    except (TypeError, ValueError):
        raise _E.err("SCHEMA", "mask feather_px/value must be numbers",
                     location={"clip_id": clip_id})
    if not 0 <= feather <= 200:
        raise _E.err("SCHEMA", "mask feather_px out of range [0, 200]",
                     location={"clip_id": clip_id})
    effect = str(params.get("effect", "darken"))
    if effect not in ("brighten", "darken", "blur"):
        raise _E.err("SCHEMA", "mask effect must be brighten|darken|blur",
                     location={"clip_id": clip_id})
    if effect == "blur":
        if not 0 <= value <= 50:
            raise _E.err("SCHEMA", "mask blur value out of range [0, 50] px",
                         location={"clip_id": clip_id})
    elif not -2.0 <= value <= 2.0:
        raise _E.err("SCHEMA", "mask tone value out of range [-2, 2] EV",
                     location={"clip_id": clip_id})
    params["feather_px"] = feather
    params["value"] = value
    params["effect"] = effect
    params["invert"] = bool(params.get("invert", False))
    if not isinstance(raw, list) or len(raw) < 2:
        raise _E.err("SCHEMA", "mask_track needs at least 2 keyframes",
                     location={"clip_id": clip_id},
                     suggestions=[{"hint": "first + last position is enough for a straight move"}])
    clean: list[dict[str, Any]] = []
    for i, k in enumerate(raw):
        if not isinstance(k, dict):
            raise _E.err("SCHEMA", f"mask keyframe {i} must be an object",
                         location={"clip_id": clip_id})
        try:
            fr = int(k["frame"])
        except (KeyError, TypeError, ValueError):
            raise _E.err("SCHEMA", f"mask keyframe {i} needs a numeric frame",
                         location={"clip_id": clip_id})
        if fr < 0:
            raise _E.err("SCHEMA", f"mask keyframe frame {fr} must be >= 0",
                         location={"clip_id": clip_id})
        interp = k.get("interp", "linear")
        if interp not in ("linear", "hold", "smooth"):
            raise _E.err("SCHEMA", f"mask interp '{interp}' must be linear|hold|smooth",
                         location={"clip_id": clip_id})
        if shape == "polygon":
            pts = k.get("points")
            if (not isinstance(pts, (list, tuple)) or not 3 <= len(pts) <= 64
                    or any(not isinstance(q, (list, tuple)) or len(q) != 2
                           or not all(isinstance(v, (int, float)) and 0.0 <= v <= 1.0 for v in q)
                           for q in pts)):
                raise _E.err("SCHEMA", f"mask keyframe {i} needs 3..64 [x,y] points in 0..1",
                             location={"clip_id": clip_id})
            clean.append({"frame": fr, "points": [[float(v) for v in q] for q in pts],
                          "interp": interp})
        else:
            try:
                x, y, w, h = (float(k["x"]), float(k["y"]),
                              float(k["w"]), float(k["h"]))
            except (KeyError, TypeError, ValueError):
                raise _E.err("SCHEMA", f"mask keyframe {i} needs numeric x,y,w,h",
                             location={"clip_id": clip_id})
            if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0 and 0.0 < w <= 1.0 and 0.0 < h <= 1.0):
                raise _E.err("SCHEMA", f"mask keyframe {i}: x,y in 0..1, w,h in (0, 1]",
                             location={"clip_id": clip_id})
            clean.append({"frame": fr, "x": x, "y": y, "w": w, "h": h,
                          "interp": interp})
    clean.sort(key=lambda k: k["frame"])
    frames = [k["frame"] for k in clean]
    if len(set(frames)) != len(frames):
        raise _E.err("SCHEMA", "mask keyframe frames must be unique",
                     location={"clip_id": clip_id})
    return clean


def validate_speed_curve(raw: list, clip_id: str, dur_frames: int) -> list[dict]:
    """Ramp keyframes: >=2 sorted unique clip-local frames in [0, dur]."""
    if not isinstance(raw, list) or len(raw) < 2:
        raise E.err("SCHEMA", "speed_curve needs at least 2 keyframes",
                    location={"clip_id": clip_id},
                    suggestions=[{"hint": "first + last rate is enough for a straight ramp"}])
    clean: list[dict[str, Any]] = []
    for i, k in enumerate(raw):
        if not isinstance(k, dict):
            raise E.err("SCHEMA", f"speed keyframe {i} must be an object",
                        location={"clip_id": clip_id})
        try:
            fr = int(k["frame"])
            rate = float(k["rate"])
        except (KeyError, TypeError, ValueError):
            raise E.err("SCHEMA", f"speed keyframe {i} needs numeric frame/rate",
                        location={"clip_id": clip_id})
        if fr < 0 or fr > dur_frames:
            raise E.err("SCHEMA", f"speed keyframe {i} frame {fr} outside [0, {dur_frames}]",
                        location={"clip_id": clip_id})
        if not 0.25 <= rate <= 4.0:
            raise E.err("SCHEMA", f"speed keyframe {i} rate {rate} out of range [0.25, 4]",
                        location={"clip_id": clip_id})
        clean.append({"frame": fr, "rate": rate})
    clean.sort(key=lambda k: k["frame"])
    frames = [k["frame"] for k in clean]
    if len(set(frames)) != len(frames):
        raise E.err("SCHEMA", "speed keyframe frames must be unique",
                    location={"clip_id": clip_id})
    return clean


def validate_silence_ranges(raw: list, clip_id: str, dur_frames: int) -> list[tuple[int, int]]:
    """Silence spans (clip-local, half-open) -> sorted, merged pairs."""
    if not isinstance(raw, list) or not raw:
        raise E.err("SCHEMA", "remove_silence needs a non-empty ranges list",
                    location={"clip_id": clip_id},
                    suggestions=[{"ranges": [{"start_frame": 0, "end_frame": 10}]}])
    spans: list[list[int]] = []
    for i, r in enumerate(raw):
        if not isinstance(r, dict):
            raise E.err("SCHEMA", f"silence range {i} must be an object",
                        location={"clip_id": clip_id})
        try:
            s, e = int(r["start_frame"]), int(r["end_frame"])
        except (KeyError, TypeError, ValueError):
            raise E.err("SCHEMA", f"silence range {i} needs integer start_frame/end_frame",
                        location={"clip_id": clip_id})
        if e <= s:
            raise E.err("SCHEMA", f"silence range {i} end_frame must be > start_frame",
                        location={"clip_id": clip_id},
                        details={"range": [s, e]})
        s2, e2 = max(0, s), min(int(dur_frames), e)
        if e2 <= s2:
            raise E.err("SCHEMA",
                        f"silence range {i} [{s},{e}) is outside clip [0,{dur_frames})",
                        location={"clip_id": clip_id})
        spans.append([s2, e2])
    spans.sort()
    merged = [spans[0]]
    for s, e in spans[1:]:
        if s <= merged[-1][1]:  # overlap or touch: one cut
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    removed = sum(e - s for s, e in merged)
    if removed >= dur_frames:
        raise E.err("SCHEMA", "remove_silence would erase the whole clip",
                    location={"clip_id": clip_id},
                    details={"removed_frames": removed, "duration_frames": dur_frames},
                    suggestions=[{"op": "ripple_delete", "clip_id": clip_id}])
    return [(s, e) for s, e in merged]


def validate_keyframes(raw: list, prop: str, clip_id: str) -> list[dict]:
    """Keyframes: sorted unique frames >= 0, values in property range."""
    if not raw:
        raise E.err("SCHEMA", "motion needs at least one keyframe",
                    location={"clip_id": clip_id, "property": prop})
    from pydantic import ValidationError as _VE

    from vidcraft.domain.models import MotionKeyframe as _MK
    clean: list[dict[str, Any]] = []
    for i, k in enumerate(raw):
        # Typed shape gate first: unknown keys and non-integer frames are
        # rejected with a field path instead of silently coerced.
        if isinstance(k, dict):
            try:
                _MK.model_validate(k)
            except _VE as ve:
                raise E.err("SCHEMA",
                            f"keyframe {i} invalid: {ve.errors(include_url=False)[0]['msg']}",
                            location={"clip_id": clip_id, "property": prop,
                                      "field": f"keyframes[{i}]"},
                            details={"violations": ve.errors(include_url=False)[:3]},
                            suggestions=[{"hint": "keyframes are "
                                          "{frame:int>=0, value:number, interp:linear|hold|smooth}"}])
        if isinstance(k, dict):
            fr, val, interp = k.get("frame"), k.get("value"), k.get("interp", "linear")
        else:
            fr, val, interp = k.frame, k.value, k.interp
        try:
            fr = int(cast(Any, fr))
            val = float(cast(Any, val))
        except (TypeError, ValueError):
            raise E.err("SCHEMA", f"keyframe {i} needs numeric frame/value",
                        location={"clip_id": clip_id, "property": prop})
        if fr < 0:
            raise E.err("SCHEMA", f"keyframe frame {fr} must be >= 0",
                        location={"clip_id": clip_id, "property": prop})
        if interp not in ("linear", "hold", "smooth"):
            raise E.err("SCHEMA", f"interp '{interp}' must be linear|hold|smooth",
                        location={"clip_id": clip_id, "property": prop})
        if prop == "opacity":
            if val not in (0.0, 1.0):
                raise E.err("SCHEMA",
                            f"opacity keyframes are fade endpoints (0|1), got {val}",
                            location={"clip_id": clip_id},
                            suggestions=[{"hint": "use 0->1 for fade in, 1->0 for fade out"}])
        else:
            lo, hi = MOTION_RANGES[prop]
            if not lo <= val <= hi:
                raise E.err("SCHEMA", f"{prop}={val} out of range [{lo},{hi}]",
                            location={"clip_id": clip_id, "property": prop})
        clean.append({"frame": fr, "value": val, "interp": interp})
    clean.sort(key=lambda k: k["frame"])
    frames = [k["frame"] for k in clean]
    if len(set(frames)) != len(frames):
        raise E.err("SCHEMA", f"duplicate keyframe frames on {prop}",
                    location={"clip_id": clip_id})
    return clean


def validate_effect_params(effect_id: str, params: dict, clip_id: str) -> None:
    """Effect params must match the catalog spec (unknown keys rejected).

    Unknown spec shapes are never a reason to reject: only ``int``/``float``/
    ``str`` entries with explicit bounds are value-checked. Anything else
    falls through to the backend, which owns its own coercion.
    """
    from vidcraft.effects.registry import inspect_effect
    try:
        spec = inspect_effect(effect_id).params or {}
    except Exception:  # noqa: BLE001 — unknown ids are rejected upstream
        return
    params = params or {}
    unknown = [k for k in params if k not in spec]
    if unknown:
        raise E.err("SCHEMA", f"Unknown params for {effect_id}: {sorted(unknown)}",
                    location={"clip_id": clip_id, "effect_id": effect_id,
                              "field": f"params.{sorted(unknown)[0]}"},
                    details={"unknown": sorted(unknown)},
                    suggestions=[{"params": sorted(spec)}])
    for key, rule in spec.items():
        if key not in params or not isinstance(rule, dict):
            continue
        want, val = rule.get("type", ""), params[key]
        if want == "int" and not (isinstance(val, int) and not isinstance(val, bool)):
            raise E.err("SCHEMA", f"params.{key} must be int",
                        location={"clip_id": clip_id, "effect_id": effect_id,
                                  "field": f"params.{key}"})
        if want == "float" and not isinstance(val, (int, float)):
            raise E.err("SCHEMA", f"params.{key} must be a number",
                        location={"clip_id": clip_id, "effect_id": effect_id,
                                  "field": f"params.{key}"})
        if want == "str" and not isinstance(val, str):
            raise E.err("SCHEMA", f"params.{key} must be a string",
                        location={"clip_id": clip_id, "effect_id": effect_id,
                                  "field": f"params.{key}"})
        if want in ("int", "float") and isinstance(val, (int, float)):
            lo, hi = rule.get("min"), rule.get("max")
            if (lo is not None and val < lo) or (hi is not None and val > hi):
                raise E.err("SCHEMA",
                            f"params.{key}={val} out of range [{lo},{hi}]",
                            location={"clip_id": clip_id, "effect_id": effect_id,
                                      "field": f"params.{key}"})


def validate_transform(t: dict, clip_id: str) -> None:
    allowed = {"mode", "x", "y", "scale", "scale_x", "scale_y", "rotation_deg",
               "flip", "deinterlace", "blend", "tonemap", "hdr"}
    for k in t:
        if k not in allowed:
            raise E.err("SCHEMA", f"Unknown transform key '{k}'",
                        location={"clip_id": clip_id},
                        suggestions=[{"keys": sorted(allowed)}])
    if "mode" in t and t["mode"] not in ("fit", "fill"):
        raise E.err("SCHEMA", "transform.mode must be fit|fill",
                    location={"clip_id": clip_id})
    if "flip" in t and t["flip"] not in ("none", "h", "v", "hv"):
        raise E.err("SCHEMA", "transform.flip must be none|h|v|hv",
                    location={"clip_id": clip_id})
    if "blend" in t and t["blend"] not in ("normal", "screen", "multiply",
                                           "add", "darken", "lighten"):
        raise E.err("SCHEMA", "transform.blend must be normal|screen|multiply|add|darken|lighten",
                    location={"clip_id": clip_id})
    if "deinterlace" in t and not isinstance(t["deinterlace"], bool):
        raise E.err("SCHEMA", "transform.deinterlace must be true/false",
                    location={"clip_id": clip_id})
    if "tonemap" in t:
        tm = t["tonemap"]
        if tm is True:
            t["tonemap"] = "hable"
        elif tm is False:
            t["tonemap"] = False
        elif tm not in ("hable", "mobius", "reinhard", "clip", "linear", "gamma"):
            raise E.err("SCHEMA", "transform.tonemap must be true/false or "
                        "hable|mobius|reinhard|clip|linear|gamma",
                        location={"clip_id": clip_id},
                        suggestions=[{"hint": "HDR ingest is tonemapped to SDR delivery; "
                                              "use transform.hdr=passthrough for HDR output"}])
    if "hdr" in t:
        if t["hdr"] not in ("passthrough", False, None, ""):
            raise E.err("SCHEMA", "transform.hdr must be passthrough (or omitted)",
                        location={"clip_id": clip_id})
        if not t["hdr"]:
            t.pop("hdr", None)
        elif t.get("tonemap"):
            raise E.err("SCHEMA", "transform.hdr=passthrough conflicts with tonemap "
                                  "(pick HDR delivery or SDR tonemap, not both)",
                        location={"clip_id": clip_id})
    for k, (lo, hi) in TRANSFORM_RANGES.items():
        if k in t:
            try:
                v = float(t[k])
            except (TypeError, ValueError):
                raise E.err("SCHEMA", f"transform.{k} must be a number",
                            location={"clip_id": clip_id})
            if not lo <= v <= hi:
                raise E.err("SCHEMA", f"transform.{k}={v} out of range [{lo},{hi}]",
                            location={"clip_id": clip_id})
            t[k] = v


def validate_words(raw: list, clip_id: str) -> list[dict]:
    """Manual karaoke timings: non-empty text, ordered, non-overlapping."""
    if not isinstance(raw, list) or not raw:
        raise E.err("SCHEMA", "caption_words needs a non-empty words list",
                    location={"clip_id": clip_id})
    clean: list[dict[str, Any]] = []
    for i, w in enumerate(raw):
        if not isinstance(w, dict):
            raise E.err("SCHEMA", "words[%d] must be {text, start_ms, end_ms}" % i,
                        location={"clip_id": clip_id})
        try:
            st, en = float(w["start_ms"]), float(w["end_ms"])
        except (KeyError, TypeError, ValueError):
            raise E.err("SCHEMA", "words[%d] needs numeric start_ms/end_ms" % i,
                        location={"clip_id": clip_id})
        txt = str(w.get("text", ""))
        if not txt.strip() or en <= st or st < 0:
            raise E.err("SCHEMA", "words[%d] has empty text or bad range" % i,
                        location={"clip_id": clip_id})
        clean.append({"text": txt, "start_ms": st, "end_ms": en})
    clean.sort(key=lambda w: w["start_ms"])
    for a, b in zip(clean, clean[1:]):
        if b["start_ms"] < a["end_ms"]:
            raise E.err("SCHEMA", "karaoke words must not overlap",
                        location={"clip_id": clip_id})
    return clean


def validate_clip_matte(
    asset_id: Any,
    mode: Any,
    src_in: Any,
    feather_px: Any,
    clip_id: str,
) -> tuple[str, str, int, float]:
    """Validate set_clip_matte parameters (pure, no I/O)."""
    import math

    aid = str(asset_id or "").strip()
    if not aid:
        raise E.err("SCHEMA", "set_clip_matte needs a non-empty asset_id",
                    location={"clip_id": clip_id, "field": "asset_id"})
    m_mode = str(mode or "luma")
    if m_mode not in ("alpha", "alpha_inv", "luma", "luma_inv"):
        raise E.err("SCHEMA",
                    f"matte mode '{m_mode}' must be alpha|alpha_inv|luma|luma_inv",
                    location={"clip_id": clip_id, "field": "mode"})
    if isinstance(src_in, bool):
        raise E.err("SCHEMA", "matte src_in must be an integer >= 0",
                    location={"clip_id": clip_id, "field": "src_in"})
    try:
        m_src_in = int(src_in)
    except (TypeError, ValueError):
        raise E.err("SCHEMA", "matte src_in must be an integer >= 0",
                    location={"clip_id": clip_id, "field": "src_in"}) from None
    if m_src_in < 0:
        raise E.err("SCHEMA", f"matte src_in {m_src_in} must be >= 0",
                    location={"clip_id": clip_id, "field": "src_in"})
    if isinstance(feather_px, bool):
        raise E.err("SCHEMA", "matte feather_px must be a number in [0, 128]",
                    location={"clip_id": clip_id, "field": "feather_px"})
    try:
        m_feather = float(feather_px)
    except (TypeError, ValueError):
        raise E.err("SCHEMA", "matte feather_px must be a number in [0, 128]",
                    location={"clip_id": clip_id, "field": "feather_px"}) from None
    if not math.isfinite(m_feather) or not 0.0 <= m_feather <= 128.0:
        raise E.err("SCHEMA", f"matte feather_px {m_feather} out of range [0, 128]",
                    location={"clip_id": clip_id, "field": "feather_px"})
    return aid, m_mode, m_src_in, m_feather

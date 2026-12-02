"""Non-destructive image edit stacks (v3.4 §5). Asset-level, ordered, typed.

Parameters are UI-normalized deltas with documented ffmpeg mappings — e.g.
temperature is a normalized warm/cool shift, NOT Kelvin. Geometry ops always
apply before tone ops regardless of append order (pipeline §5.3).
"""
from __future__ import annotations

from vidcraft.domain.errors import err

GEOMETRY_OPS = ("crop_rect", "rotate", "flip")

# op -> {param: (min, max)} ; enums validated separately
IMAGE_OPS: dict[str, dict] = {
    "exposure": {"params": {"ev": (-3.0, 3.0)}},
    "brightness": {"params": {"value": (-1.0, 1.0)}},
    "contrast": {"params": {"value": (0.1, 4.0)}},
    "saturation": {"params": {"value": (0.0, 3.0)}},
    "warm": {"params": {"value": (-1.0, 1.0)}},
    "grayscale": {"params": {}},
    "white_balance": {"params": {"temp": (-1.0, 1.0), "tint": (-1.0, 1.0)}},
    "hsl": {"params": {"hue_deg": (-180.0, 180.0),
                       "saturation": (0.0, 3.0), "lightness": (-1.0, 1.0)}},
    "levels": {"params": {"black": (0.0, 0.95), "white": (0.05, 1.0),
                          "gamma": (0.1, 4.0)}},
    "rotate": {"params": {"degrees": (-45.0, 45.0)}},
    "flip": {"params": {}},
    "crop_rect": {"params": {}},
    "curves": {"params": {}},
    "masked_tone": {"params": {}},
    "sharpen": {"params": {"amount": (0.0, 5.0), "radius": (0.0, 10.0)}},
    "denoise": {"params": {"strength": (0.0, 1.0)}},
    "vignette": {"params": {"strength": (0.0, 1.0)}},
    "grain": {"params": {"amount": (0.0, 1.0)}},
}


def validate_image_ops(operations: list[dict]) -> list[dict]:
    """Validate + normalize a stack. Raises DomainError with field-level detail."""
    if not isinstance(operations, list) or not operations:
        raise err("SCHEMA", "image_adjust needs a non-empty operations list",
                  location={"op": "image_adjust"})
    clean: list[dict] = []
    for i, item in enumerate(operations):
        if not isinstance(item, dict) or "op" not in item:
            raise err("SCHEMA", f"operations[{i}] must be {{op, params}}",
                      location={"index": i})
        name = item["op"]
        spec = IMAGE_OPS.get(name)
        if spec is None:
            raise err("UNSUPPORTED", f"Unknown image op '{name}'",
                      location={"index": i, "op": name},
                      suggestions=[{"op": k} for k in sorted(IMAGE_OPS)])
        params = dict(item.get("params", {}) or {})
        for pname, (lo, hi) in spec["params"].items():
            if pname not in params:
                raise err("SCHEMA", f"operations[{i}].{name} missing param '{pname}'",
                          location={"index": i, "op": name})
            try:
                v = float(params[pname])
            except (TypeError, ValueError):
                raise err("SCHEMA", f"operations[{i}].{name}.{pname} must be a number",
                          location={"index": i, "op": name})
            if not lo <= v <= hi:
                raise err("SCHEMA",
                          f"operations[{i}].{name}.{pname}={v} out of range [{lo},{hi}]",
                          location={"index": i, "op": name})
            params[pname] = v
        if name == "rotate":
            v = float(params["degrees"])
            params["auto_crop"] = bool((item.get("params", {}) or {}).get("auto_crop", False))
        if name == "flip":
            d = str(item.get("params", {}).get("direction", "h")).lower()
            if d not in ("h", "v", "hv"):
                raise err("SCHEMA", "flip direction must be h|v|hv",
                          location={"index": i, "op": name})
            params["direction"] = d
        if name == "crop_rect":
            r = (item.get("params", {}) or {}).get("rect_norm")
            if (not isinstance(r, (list, tuple)) or len(r) != 4
                    or not all(isinstance(x, (int, float)) and 0.0 <= x <= 1.0 for x in r)
                    or r[2] <= 0 or r[3] <= 0 or r[0] + r[2] > 1.0 or r[1] + r[3] > 1.0):
                raise err("SCHEMA",
                          "crop_rect needs rect_norm=[x,y,w,h] in 0..1 inside the frame",
                          location={"index": i, "op": name})
            params["rect_norm"] = [float(x) for x in r]
        if name == "curves":
            ch = (item.get("params", {}) or {}).get("channel", "rgb")
            if ch not in ("rgb", "r", "g", "b"):
                raise err("SCHEMA", "curves channel must be rgb|r|g|b",
                          location={"index": i, "op": name})
            pts = (item.get("params", {}) or {}).get("points")
            params["channel"] = ch
            params["points"] = _validate_curve_points(pts, i)
        if name == "masked_tone":
            params.update(_validate_mask((item.get("params", {}) or {}), i))
        if name == "levels":
            black = float(params["black"])
            white = float(params["white"])
            if black >= white:
                raise err("SCHEMA",
                          f"operations[{i}].levels needs black < white",
                          location={"index": i, "op": name})
        clean.append({"op": name, "params": params})
    return normalize_stack(clean)


def normalize_stack(stack: list[dict]) -> list[dict]:
    """Pipeline order: geometry first (stable), tone after (§5.3)."""
    return sorted(stack, key=lambda o: 0 if o["op"] in GEOMETRY_OPS else 1)


def inscribed_scale(w: int, h: int, degrees: float) -> float:
    """Largest centered axis-aligned crop (original aspect) fully inside a
    frame rotated by degrees. Binary search; shared by the Pillow and ffmpeg
    executors so both agree on geometry."""
    import math

    a = math.radians(abs(float(degrees)) % 90.0)
    if a < 1e-9 or w <= 0 or h <= 0:
        return 1.0
    ca, sa = math.cos(a), math.sin(a)

    def inside(scale: float) -> bool:
        cw, ch = w * scale / 2.0, h * scale / 2.0
        for sx, sy in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
            px, py = sx * cw, sy * ch
            if abs(px * ca + py * sa) > w / 2.0 + 0.5:
                return False
            if abs(-px * sa + py * ca) > h / 2.0 + 0.5:
                return False
        return True

    lo, hi = 0.0, 1.0
    for _ in range(24):
        mid = (lo + hi) / 2.0
        if inside(mid):
            lo = mid
        else:
            hi = mid
    return max(0.05, lo)


def _validate_curve_points(pts, index: int) -> list[list[float]]:
    if not isinstance(pts, (list, tuple)) or not 2 <= len(pts) <= 16:
        raise err("SCHEMA", "curves needs 2..16 [x, y] points in 0..1",
                  location={"index": index, "op": "curves"})
    clean = []
    for p in pts:
        if (not isinstance(p, (list, tuple)) or len(p) != 2
                or not all(isinstance(v, (int, float)) and 0.0 <= v <= 1.0 for v in p)):
            raise err("SCHEMA", "curve points must be [x, y] in 0..1",
                      location={"index": index, "op": "curves"})
        clean.append([float(p[0]), float(p[1])])
    xs = [p[0] for p in clean]
    if any(b <= a for a, b in zip(xs, xs[1:])):
        raise err("SCHEMA", "curve x must be strictly increasing",
                  location={"index": index, "op": "curves"})
    return clean


def _validate_mask(p: dict, index: int) -> dict:
    shape = p.get("shape", "ellipse")
    if shape not in ("ellipse", "rect", "linear", "polygon"):
        raise err("SCHEMA", "mask shape must be ellipse|rect|linear|polygon "
                            "(polygon renders in the Pillow path; video warns and skips)",
                  location={"index": index, "op": "masked_tone"})
    effect = p.get("effect", "darken")
    if effect not in ("brighten", "darken", "blur"):
        raise err("SCHEMA", "mask effect must be brighten|darken|blur",
                  location={"index": index, "op": "masked_tone"})
    try:
        feather = float(p.get("feather_px", 20))
        value = float(p.get("value", 0.5 if effect != "blur" else 5.0))
    except (TypeError, ValueError):
        raise err("SCHEMA", "mask feather_px/value must be numbers",
                  location={"index": index, "op": "masked_tone"})
    if not 0 <= feather <= 200:
        raise err("SCHEMA", "mask feather_px out of range [0, 200]",
                  location={"index": index, "op": "masked_tone"})
    if effect == "blur":
        if not 0 <= value <= 50:
            raise err("SCHEMA", "mask blur value out of range [0, 50] px",
                      location={"index": index, "op": "masked_tone"})
    elif not -2.0 <= value <= 2.0:
        raise err("SCHEMA", "mask tone value out of range [-2, 2] EV",
                  location={"index": index, "op": "masked_tone"})
    out: dict = {"shape": shape, "feather_px": feather, "effect": effect,
                 "value": value, "invert": bool(p.get("invert", False))}
    if shape == "polygon":
        pts = p.get("points")
        if (not isinstance(pts, (list, tuple)) or len(pts) < 3 or len(pts) > 64
                or any(not isinstance(q, (list, tuple)) or len(q) != 2
                       or not all(isinstance(v, (int, float)) and 0.0 <= v <= 1.0 for v in q)
                       for q in pts)):
            raise err("SCHEMA", "polygon needs 3..64 [x,y] points in 0..1",
                      location={"index": index, "op": "masked_tone"})
        out["points"] = [[float(v) for v in q] for q in pts]
        out["feather_px"] = feather
        out["invert"] = bool(p.get("invert", False))
        out["effect"] = effect
        out["value"] = value
        return out
    if shape in ("ellipse", "rect"):
        r = p.get("rect_norm")
        if (not isinstance(r, (list, tuple)) or len(r) != 4
                or not all(isinstance(x, (int, float)) and 0.0 <= x <= 1.0 for x in r)
                or r[2] <= 0 or r[3] <= 0 or r[0] + r[2] > 1.0 or r[1] + r[3] > 1.0):
            raise err("SCHEMA", "mask needs rect_norm=[x,y,w,h] in 0..1",
                      location={"index": index, "op": "masked_tone"})
        out["rect_norm"] = [float(x) for x in r]
    else:  # linear gradient ramp across the frame
        try:
            angle = float(p.get("angle_deg", 0.0))
        except (TypeError, ValueError):
            raise err("SCHEMA", "mask angle_deg must be a number",
                      location={"index": index, "op": "masked_tone"})
        out["angle_deg"] = angle % 360.0
    return out

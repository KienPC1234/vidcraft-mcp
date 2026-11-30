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
    "rotate": {"params": {"degrees": (-45.0, 45.0)}},
    "flip": {"params": {}},
    "crop_rect": {"params": {}},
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
        clean.append({"op": name, "params": params})
    return normalize_stack(clean)


def normalize_stack(stack: list[dict]) -> list[dict]:
    """Pipeline order: geometry first (stable), tone after (§5.3)."""
    return sorted(stack, key=lambda o: 0 if o["op"] in GEOMETRY_OPS else 1)

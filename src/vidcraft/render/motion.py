"""Keyframe interpolation to ffmpeg timeline expressions (v3.4 §9).

Pure string building, fully unit-testable without ffmpeg. Inputs are clip-
local seconds; callers add the clip start offset for absolute timeline time.
Easing: linear, hold (step), smooth (smoothstep). Extrapolation: hold edges.
"""
from __future__ import annotations


def _seg(k0: dict, k1: dict, var: str) -> str:
    t0, t1 = k0["t"], k1["t"]
    a, b = k0["value"], k1["value"]
    inter = k1.get("interp", "linear")
    if inter == "hold" or t1 <= t0:
        return f"({a!r})"
    u = f"(({var}-{t0!r})/({t1!r}-{t0!r}))"
    if inter == "smooth":
        # smoothstep u*u*(3-2u)
        return f"({a!r}+({b!r}-{a!r})*({u}*{u}*(3-2*{u})))"
    return f"({a!r}+({b!r}-{a!r})*{u})"


def build_expr(keys: list[dict], var: str = "t") -> str:
    """Nested if() chain evaluating the piecewise curve at `var`.

    keys: [{t (sec), value, interp}] sorted ascending; single key -> constant.
    """
    if len(keys) == 1:
        return f"({keys[0]['value']!r})"
    expr = f"({keys[-1]['value']!r})"  # hold last
    for k0, k1 in reversed(list(zip(keys, keys[1:]))):
        expr = f"if(lt({var},{k1['t']!r}),{_seg(k0, k1, var)},{expr})"
    k0 = keys[0]
    return f"if(lt({var},{k0['t']!r}),({k0['value']!r}),{expr})"


def normalize_keys(raw: list[dict], fps: float, start_frame: int) -> list[dict]:
    """Clip frames -> absolute seconds. Output sorted by time."""
    out = [{"t": round(start_frame / fps + k["frame"] / fps, 4),
           "value": k["value"], "interp": k.get("interp", "linear")}
           for k in raw]
    return sorted(out, key=lambda k: k["t"])


def zoompan_params(keys: list[dict], n_frames: int) -> tuple[float, float]:
    """Ken Burns zoom from first to last scale keyframe (linearized)."""
    return float(keys[0]["value"]), float(keys[-1]["value"])


def fade_hint(keys: list[dict]) -> tuple[float | None, float | None]:
    """Opacity 0/1 keyframes -> (fade_in_end_t, fade_out_start_t).

    Only exact 0/1 endpoints are meaningful (alpha fades); anything else was
    rejected at validation, so this just locates the transitions.
    """
    t_in = t_out = None
    for i in range(1, len(keys)):
        a, b = keys[i - 1]["value"], keys[i]["value"]
        if a == 0.0 and b == 1.0 and t_in is None:
            t_in = keys[i]["t"]
        if a == 1.0 and b == 0.0:
            t_out = keys[i - 1]["t"]
    return t_in, t_out


def ramp_rate_at(keys: list[dict], frame: float, interp: str) -> float:
    """Playback rate at a clip-local frame. Piecewise-linear by default;
    hold steps on the left value. Edges hold (no extrapolation)."""
    ks = sorted(keys, key=lambda k: k["frame"])
    if frame <= ks[0]["frame"]:
        return float(ks[0]["rate"])
    if frame >= ks[-1]["frame"]:
        return float(ks[-1]["rate"])
    for a, b in zip(ks, ks[1:]):
        if a["frame"] <= frame <= b["frame"]:
            if interp == "hold" or b["frame"] == a["frame"]:
                return float(a["rate"])
            u = (frame - a["frame"]) / (b["frame"] - a["frame"])
            return float(a["rate"]) + (float(b["rate"]) - float(a["rate"])) * u
    return float(ks[-1]["rate"])


def ramp_pieces(curve: list[dict], interp: str, dur_frames: int,
                fps: float) -> list[dict]:
    """Split a clip into constant-rate pieces for rendering.

    Bounds at 0, each interior keyframe frame, and dur. Piece rate is the
    interval mean (trapezoid for linear, left value for hold) — a documented
    approximation of the true continuous ramp (QA warns RAMP_APPROX).
    Returns [{out_sec, read_sec, rate}]; input offsets accumulate in order.
    """
    bounds = [0.0]
    for k in sorted(curve, key=lambda k: k["frame"]):
        f = max(0.0, min(float(dur_frames), float(k["frame"])))
        if f > bounds[-1]:
            bounds.append(f)
    if bounds[-1] < float(dur_frames):
        bounds.append(float(dur_frames))
    pieces = []
    for b0, b1 in zip(bounds, bounds[1:]):
        if b1 - b0 <= 1e-9:
            continue
        r0 = ramp_rate_at(curve, b0, interp)
        r1 = ramp_rate_at(curve, b1, interp)
        mean = r0 if interp == "hold" else (r0 + r1) / 2.0
        out_sec = (b1 - b0) / fps
        pieces.append({"out_sec": out_sec, "read_sec": out_sec * mean,
                       "rate": mean})
    return pieces


def ramp_total_read_frames(curve: list[dict], interp: str, dur_frames: int,
                           fps: float) -> float:
    """Source frames consumed by a ramp (for handle checks)."""
    return sum(p["read_sec"] for p in ramp_pieces(curve, interp, dur_frames, fps)) * fps

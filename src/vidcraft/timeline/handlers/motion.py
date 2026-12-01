"""Motion/speed/grade ops: speed curves, keyframes, fades, transforms."""
from __future__ import annotations

from vidcraft.domain import errors as E

from .context import OpCtx, cid, must_find_unlocked, op_get
from .validators import (
    GRADE_PROPS,
    validate_keyframes,
    validate_speed_curve,
    validate_transform,
)


def handle_set_speed(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    _t, c = must_find_unlocked(nxt, cid(op), "set_speed")
    r = float(op_get(op, "rate"))
    if not 0.25 <= r <= 4.0:
        raise E.err("SCHEMA", f"rate {r} out of range [0.25, 4]",
                    location={"clip_id": c.id})
    c.speed = r
    c.speed_curve = []  # constant wins; the ramp is cleared
    ctx.touched.append(c.id)


def handle_set_speed_curve(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    track, c = must_find_unlocked(nxt, cid(op), "set_speed_curve")
    if track.type not in ("video", "audio", "overlay"):
        raise E.err("SCHEMA", "speed_curve needs a video, audio, or overlay clip",
                    location={"clip_id": c.id, "track_id": track.id})
    if getattr(c, "sequence_id", "") or "":
        raise E.err("SCHEMA", "speed_curve on a mount clip itself is meaningless; "
                              "ramp the nested project's clips instead",
                    location={"clip_id": c.id}, recoverable=True)
    eids = {e.id for e in (c.effects or [])}
    if eids & {"time.freeze", "time.reverse"}:
        raise E.err("SCHEMA", "speed_curve cannot combine with freeze/reverse",
                    location={"clip_id": c.id}, recoverable=True)
    interp = op_get(op, "interp", "linear")
    if interp not in ("linear", "hold"):
        raise E.err("SCHEMA", "speed_curve interp must be linear|hold",
                    location={"clip_id": c.id})
    raw = list(op_get(op, "keyframes", []))
    keys = validate_speed_curve(raw, c.id, c.duration_frames)
    c.speed_curve = keys
    c.speed_interp = interp
    ctx.touched.append(c.id)


def handle_set_fade(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    _t, c = must_find_unlocked(nxt, cid(op), "set_fade")
    fi = int(op_get(op, "fade_in_frames", 0))
    fo = int(op_get(op, "fade_out_frames", 0))
    if fi < 0 or fo < 0 or fi + fo > c.duration_frames:
        raise E.err("SCHEMA",
                    f"fades ({fi}+{fo}) exceed clip duration {c.duration_frames}",
                    location={"clip_id": c.id})
    c.fade_in_frames = fi
    c.fade_out_frames = fo
    ctx.touched.append(c.id)


def handle_set_transform(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    _t, c = must_find_unlocked(nxt, cid(op), "set_transform")
    t = op_get(op, "transform")
    if not isinstance(t, dict):
        raise E.err("SCHEMA", "transform must be an object",
                    location={"clip_id": c.id})
    t = dict(t)  # copy: validation normalizes (tonemap, numeric coercion)
    validate_transform(t, c.id)
    merged = {**c.transform, **t}
    if "tonemap" in t and not t["tonemap"]:
        merged.pop("tonemap", None)  # explicit off clears a previous flag
    c.transform = merged
    ctx.touched.append(c.id)


def handle_motion_add(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    _t, c = must_find_unlocked(nxt, cid(op), "motion_add")
    prop = op_get(op, "property")
    if prop not in ("scale", "x", "y", "opacity", "gain", *GRADE_PROPS):
        raise E.err("SCHEMA", f"Unknown motion property '{prop}'",
                    location={"clip_id": c.id},
                    suggestions=[{"property": ["scale", "x", "y", "opacity", "gain",
                                               *GRADE_PROPS]}])
    if prop == "gain" and _t.type != "audio":
        raise E.err("SCHEMA", "motion gain envelopes need an audio clip",
                    location={"clip_id": c.id, "track_id": _t.id})
    if prop in GRADE_PROPS and _t.type not in ("video", "overlay"):
        raise E.err("SCHEMA",
                    f"motion {prop} needs a video, overlay, or image clip "
                    f"(track {_t.id} is {_t.type})",
                    location={"clip_id": c.id, "track_id": _t.id},
                    suggestions=[{"hint": "grades animate picture; use gain for audio"}])
    mode = op_get(op, "mode", "append")
    if mode not in ("append", "replace"):
        raise E.err("SCHEMA", "motion mode must be append|replace",
                    location={"clip_id": c.id})
    raw = op_get(op, "keyframes")
    keys = validate_keyframes(list(raw) if isinstance(raw, list) else [], prop, c.id)
    cur = dict(c.motion or {})
    cur[prop] = keys if mode == "replace" else sorted(
        (cur.get(prop, []) or []) + keys, key=lambda k: k["frame"])
    frames = [k["frame"] for k in cur[prop]]
    if len(set(frames)) != len(frames):
        raise E.err("SCHEMA", f"duplicate keyframe frames on {prop}",
                    location={"clip_id": c.id})
    c.motion = cur
    ctx.touched.append(c.id)


def handle_motion_clear(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    _t, c = must_find_unlocked(nxt, cid(op), "motion_clear")
    prop = op_get(op, "property", "")
    if prop:
        c.motion = {k: v for k, v in (c.motion or {}).items() if k != prop}
    else:
        c.motion = {}
    ctx.touched.append(c.id)

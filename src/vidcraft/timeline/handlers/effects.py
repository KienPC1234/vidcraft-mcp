"""Effects/transitions/masks ops."""
from __future__ import annotations

from typing import Literal, cast

from vidcraft.domain import errors as E
from vidcraft.domain.models import MatteRef, Transition

from .context import OpCtx, cid, must_find_unlocked, op_get
from .validators import validate_clip_matte, validate_effect_params, validate_mask_track


def handle_set_effect(ctx: OpCtx, op, kind: str) -> None:
    nxt = ctx.nxt
    _t, c = must_find_unlocked(nxt, cid(op), kind)
    eid = op_get(op, "effect_id")
    if eid in ("time.freeze", "time.reverse") and (getattr(c, "speed_curve", []) or []):
        raise E.err("SCHEMA", f"{eid} cannot combine with speed_curve",
                    location={"clip_id": c.id}, recoverable=True)
    params = op_get(op, "params", {})
    validate_effect_params(eid, dict(params or {}), c.id)
    c.effects = [e for e in c.effects if e.id != eid]
    from vidcraft.domain.models import EffectInstance

    c.effects.append(EffectInstance(id=eid, params=dict(params or {})))
    ctx.touched.append(c.id)


def handle_remove_effect(ctx: OpCtx, op, kind: str) -> None:
    nxt = ctx.nxt
    _t, c = must_find_unlocked(nxt, cid(op), kind)
    eid = op_get(op, "effect_id")
    c.effects = [e for e in c.effects if e.id != eid]
    ctx.touched.append(c.id)


def handle_set_transition(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    left_id = op_get(op, "left_clip_id")
    right_id = op_get(op, "right_clip_id")
    eid = op_get(op, "effect_id", "transition.crossfade")
    dur = int(op_get(op, "duration_frames", 12))
    if dur < 0:
        raise E.err("SCHEMA", "transition duration must be >= 0",
                    location={"left": left_id, "right": right_id})
    must_find_unlocked(nxt, left_id, "set_transition")
    must_find_unlocked(nxt, right_id, "set_transition")
    raw_params = op_get(op, "params", {})
    if raw_params is None:
        raw_params = {}
    if not isinstance(raw_params, dict):
        raise E.err("SCHEMA", "transition params must be an object",
                    location={"left": left_id, "right": right_id})
    unknown = sorted(set(raw_params) - {"audio_crossfade", "audio_crossfade_tracks"})
    if unknown:
        raise E.err(
            "SCHEMA",
            f"unsupported transition params: {', '.join(unknown)}",
            location={"left": left_id, "right": right_id, "unknown": unknown},
            suggestions=[{"params": {"audio_crossfade": True}}],
        )
    if "audio_crossfade" in raw_params and not isinstance(
            raw_params["audio_crossfade"], bool):
        raise E.err(
            "SCHEMA",
            "transition params.audio_crossfade must be a boolean",
            location={"left": left_id, "right": right_id},
        )
    if "audio_crossfade_tracks" in raw_params:
        tracks = raw_params["audio_crossfade_tracks"]
        if (not isinstance(tracks, list) or len(tracks) > 32
                or any(not isinstance(tid, str) or not tid.strip() or len(tid) > 64
                       for tid in tracks)):
            raise E.err(
                "SCHEMA",
                "transition params.audio_crossfade_tracks must be a list of up to 32 track ids",
                location={"left": left_id, "right": right_id},
            )
        if len(set(tracks)) != len(tracks):
            raise E.err(
                "SCHEMA",
                "transition params.audio_crossfade_tracks contains duplicate track ids",
                location={"left": left_id, "right": right_id},
            )
    params = dict(raw_params)
    nxt.transitions = [
        t for t in nxt.transitions if not (t.left_clip_id == left_id and t.right_clip_id == right_id)
    ]
    nxt.transitions.append(
        Transition(id=eid, left_clip_id=left_id, right_clip_id=right_id,
                   duration_frames=dur, params=params)
    )
    ctx.touched.append(f"{left_id}->{right_id}")


def handle_mask_track_add(ctx: OpCtx, op) -> None:
    from .context import new_id

    nxt = ctx.nxt
    track, c = must_find_unlocked(nxt, cid(op), "mask_track_add")
    if track.type not in ("video", "overlay"):
        raise E.err("SCHEMA", "mask_track_add needs a video or overlay clip",
                    location={"clip_id": c.id, "track_id": track.id})
    shape = op_get(op, "shape", "rect")
    raw = list(op_get(op, "keyframes", []))
    params = {
        "feather_px": op_get(op, "feather_px", 20.0),
        "invert": op_get(op, "invert", False),
        "effect": op_get(op, "effect", "darken"),
        "value": op_get(op, "value", 0.5),
    }
    keys = validate_mask_track(raw, shape, params, c.id)
    entry = {"id": new_id("mask"), "shape": shape, "keyframes": keys,
             **params}
    c.masks = list(c.masks or []) + [entry]
    ctx.touched.append(f"{c.id}:{entry['id']}")


def handle_mask_track_clear(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    _t, c = must_find_unlocked(nxt, cid(op), "mask_track_clear")
    mid = op_get(op, "mask_id", "")
    if mid:
        c.masks = [m for m in (c.masks or []) if m.get("id") != mid]
    else:
        c.masks = []
    ctx.touched.append(c.id)


def handle_set_clip_matte(ctx: OpCtx, op) -> None:
    """Attach an alpha or luma track matte to an overlay clip."""
    nxt = ctx.nxt
    track, c = must_find_unlocked(nxt, cid(op), "set_clip_matte")
    if track.type != "overlay":
        raise E.err("SCHEMA", "set_clip_matte is only valid on overlay track clips",
                    location={"clip_id": c.id, "track_id": track.id})
    if not c.asset_id and c.vcm is None:
        raise E.err("SCHEMA", "set_clip_matte needs a video, image, or VCM overlay clip",
                    location={"clip_id": c.id, "track_id": track.id})
    aid, mode, src_in, feather_px = validate_clip_matte(
        op_get(op, "asset_id", ""),
        op_get(op, "mode", "luma"),
        op_get(op, "src_in", 0),
        op_get(op, "feather_px", 0.0),
        c.id,
    )
    typed_mode = cast(Literal["alpha", "alpha_inv", "luma", "luma_inv"], mode)
    c.matte = MatteRef(
        asset_id=aid,
        mode=typed_mode,
        src_in=src_in,
        feather_px=feather_px,
        enabled=True,
    )
    ctx.touched.append(c.id)


def handle_clear_clip_matte(ctx: OpCtx, op) -> None:
    """Remove the track matte from an overlay clip."""
    nxt = ctx.nxt
    _t, c = must_find_unlocked(nxt, cid(op), "clear_clip_matte")
    c.matte = None
    ctx.touched.append(c.id)

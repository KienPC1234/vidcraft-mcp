"""Clip lifecycle ops: insert/remove/split/trim/move/duplicate/replace/ripple/silence."""
from __future__ import annotations

from fractions import Fraction

from vidcraft.domain import errors as E
from vidcraft.domain import timemap as _tm
from vidcraft.domain.image_edits import validate_image_ops
from vidcraft.domain.models import Clip

from .context import (
    OpCtx,
    cid,
    create_clip_id,
    clip_at,
    ensure_unlocked,
    must_find_unlocked,
    new_id,
    op_get,
    ripple_remove,
    snap_frame,
    snap_tol,
    split_clip,
)
from .validators import validate_silence_ranges


def _edit_rates(ctx: OpCtx, c: Clip) -> tuple[Fraction | None, Fraction | None]:
    """(proj_rate, src_rate) for rate-aware src math, else (None, None).

    Mirrors the commit-boundary stamping in ``mcp/tools/timeline.py``
    (``_stamp_src_rates`` reads ``fps_num``/``fps_den`` off the asset
    manifest into ``Clip.src_rate_num/den``): a clip carries a usable source
    rate exactly when :func:`timemap.has_src_rate` holds. Otherwise — or
    when the project timebase is unparseable — callers keep the legacy 1:1
    advance byte-identically.
    """
    try:
        proj = _tm.project_rate(ctx.nxt)
    except (ValueError, TypeError, AttributeError):
        return None, None
    src = _tm.clip_src_rate(c)
    if src is None:
        return None, None
    return proj, src


def _clip_speed_curve(c: Clip):
    """Speed/curve/interp triple for :func:`timemap.consumed_src_frames`."""
    try:
        speed = float(getattr(c, "speed", 1.0) or 1.0)
    except (TypeError, ValueError):
        speed = 1.0
    curve = list(getattr(c, "speed_curve", None) or [])
    interp = str(getattr(c, "speed_interp", None) or "linear")
    return speed, curve, interp


def handle_insert_clip(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    tid = op_get(op, "track_id")
    track = ensure_unlocked(nxt, tid, "insert_clip")
    asset_id = op_get(op, "asset_id")
    at = op_get(op, "at_frame")
    dur = op_get(op, "duration_frames")
    if dur is None or dur <= 0:
        raise E.err(
            "SCHEMA",
            "duration_frames must be > 0 (images need explicit duration)",
            message_vi="Thiếu duration_frames > 0 (ảnh phải ghi rõ số frames)",
            location={"track_id": track.id},
            suggestions=[{"op": "insert_clip", "duration_frames": 90}],
        )
    if at is None:
        at = max([c.start_frame + c.duration_frames for c in track.clips], default=0)
    else:
        tol = snap_tol(op)
        if tol > 0:
            fixed, to = snap_frame(nxt, track.id, int(at), tol)
            if fixed != int(at):
                ctx.snapped.append({"op": "insert_clip", "requested": int(at),
                                    "applied": fixed, "snapped_to": to})
            at = fixed
    clip = Clip(
        id=create_clip_id(nxt, op, "clip"),
        asset_id=asset_id,
        track_id=track.id,
        src_in=int(op_get(op, "src_in", 0) or 0),
        src_out=int(op_get(op, "src_in", 0) or 0) + int(dur),
        start_frame=int(at),
        duration_frames=int(dur),
        text=op_get(op, "text", "") or "",
        style_id=op_get(op, "style_id", "") or "",
        template_instance_id=str(op_get(op, "template_instance_id", "") or ""),
        template_role=str(op_get(op, "template_role", "") or ""),
        enabled=bool(op_get(op, "enabled", True)),
    )
    track.clips.append(clip)
    ctx.touched.append(clip.id)


def handle_remove_clip(ctx: OpCtx, op) -> None:
    from .context import purge_clip_from_groups

    nxt = ctx.nxt
    _t, c = must_find_unlocked(nxt, cid(op), "remove_clip")
    _t.clips = [x for x in _t.clips if x.id != c.id]
    purge_clip_from_groups(nxt, c.id)
    nxt.transitions = [
        t for t in nxt.transitions
        if t.left_clip_id != c.id and t.right_clip_id != c.id
    ]
    ctx.touched.append(c.id)


def handle_split_at(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    _t, c = must_find_unlocked(nxt, cid(op, "clip_id"), "split_at")
    at = int(op_get(op, "at_frame"))
    if not (c.start_frame < at < c.start_frame + c.duration_frames):
        raise E.err(
            "SCHEMA",
            "split point outside clip",
            message_vi="Điểm split nằm ngoài clip",
            location={"clip_id": c.id},
            details={"at_frame": at, "span": [c.start_frame, c.start_frame + c.duration_frames]},
        )
    right_id = op_get(op, "right_clip_id")
    if right_id is not None:
        try:
            ctx.nxt.find_clip(str(right_id))
        except KeyError:
            pass
        else:
            raise E.err("CONFLICT", "Clip ID already exists",
                        location={"clip_id": str(right_id)},
                        suggestions=[{"action": "choose an unused right_clip_id"}])
    right = split_clip(_t, c, at, ctx.nxt.timebase,
                       right_id=str(right_id) if right_id is not None else None)
    ctx.touched += [c.id, right.id]


def handle_trim(ctx: OpCtx, op, kind: str) -> None:
    nxt = ctx.nxt
    _t, c = must_find_unlocked(nxt, cid(op), kind)
    ns = op_get(op, "start_frame")
    nd = op_get(op, "duration_frames")
    proj, src = _edit_rates(ctx, c)
    if ns is not None:
        delta = int(ns) - c.start_frame
        if proj is not None and src is not None and delta != 0:
            if delta >= 0:
                # Trim-left is a split that drops the left half: advance by
                # what the dropped window CONSUMED (speed/curve + src/proj
                # ratio, floored once), not by the raw timeline offset.
                new_src_in = _tm.split_right_src_in(c, delta, proj, src)
            else:
                # Extending left reveals earlier source: walk the same
                # consumption curve backwards (unclamped, like the legacy
                # ``src_in += delta`` it replaces).
                speed, curve, interp = _clip_speed_curve(c)
                back = _tm.consumed_src_frames(-delta, speed, proj, src,
                                               curve, interp)
                new_src_in = c.src_in - int(back // 1)
            c.src_in = new_src_in
        else:
            c.src_in += delta
        c.start_frame = int(ns)
        c.duration_frames -= delta
    if nd is not None:
        c.duration_frames = int(nd)
        if proj is not None and src is not None:
            speed, curve, interp = _clip_speed_curve(c)
            consumed = _tm.consumed_src_frames(int(nd), speed, proj, src,
                                               curve, interp)
            c.src_out = c.src_in + int(consumed // 1)
        else:
            c.src_out = c.src_in + int(nd)
    if c.duration_frames <= 0:
        raise E.err("SCHEMA", "trim results in empty clip", location={"clip_id": c.id})
    ctx.touched.append(c.id)


def handle_move_clip(ctx: OpCtx, op, kind: str) -> None:
    nxt = ctx.nxt
    _t, c = must_find_unlocked(nxt, cid(op), kind)
    to_track = op_get(op, "to_track_id")
    to_frame = op_get(op, "to_frame")
    if to_track:
        ensure_unlocked(nxt, to_track, "move_clip")
        _t.clips = [x for x in _t.clips if x.id != c.id]
        dest = nxt.track(to_track)
        c.track_id = dest.id
        dest.clips.append(c)
    if to_frame is not None:
        c.start_frame = int(to_frame)
        tol = snap_tol(op)
        if tol > 0:
            fixed, to = snap_frame(nxt, c.track_id, c.start_frame, tol,
                                   exclude_clip_id=c.id)
            if fixed != c.start_frame:
                ctx.snapped.append({"op": "move_clip", "clip_id": c.id,
                                    "requested": c.start_frame, "applied": fixed,
                                    "snapped_to": to})
            c.start_frame = fixed
    ctx.touched.append(c.id)


def handle_replace_clip(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    _t, c = must_find_unlocked(nxt, cid(op), "replace_clip")
    aid = op_get(op, "asset_id")
    c.asset_id = aid
    c.src_out = c.src_in + c.duration_frames
    ctx.touched.append(c.id)


def handle_duplicate_clip(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    _t, c = must_find_unlocked(nxt, cid(op), "duplicate_clip")
    at = op_get(op, "at_frame")
    if at is None:
        at = c.start_frame + c.duration_frames
    else:
        tol = snap_tol(op)
        if tol > 0:
            fixed, to = snap_frame(nxt, c.track_id, int(at), tol)
            if fixed != int(at):
                ctx.snapped.append({"op": "duplicate_clip", "requested": int(at),
                                    "applied": fixed, "snapped_to": to})
            at = fixed
    dup = c.model_copy(deep=True)
    dup.id = new_id("clip")
    dup.start_frame = int(at)
    _t.clips.append(dup)
    ctx.touched.append(dup.id)


def handle_ripple_delete(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    track, c = must_find_unlocked(nxt, cid(op), "ripple_delete")
    ripple_remove(nxt, track, c)
    ctx.touched.append(c.id)


def handle_remove_silence(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    track, c = must_find_unlocked(nxt, cid(op), "remove_silence")
    raw = op_get(op, "ranges", [])
    spans = validate_silence_ranges(raw, c.id, c.duration_frames)
    origin, created, removed = c.start_frame, [], 0
    for a, b in reversed(spans):
        target = clip_at(track, origin + a)
        if target is None:  # pragma: no cover - validated above
            raise E.err("SCHEMA", "silence range lost its clip",
                        location={"clip_id": c.id})
        if target.start_frame < origin + a:
            target = split_clip(track, target, origin + a, ctx.nxt.timebase)
            created.append(target.id)
        if origin + b < target.start_frame + target.duration_frames:
            created.append(split_clip(track, target, origin + b,
                                      ctx.nxt.timebase).id)
        removed += ripple_remove(nxt, track, target)
    lineage = {c.id, *created}
    ctx.touched += [x.id for x in track.clips if x.id in lineage]
    lab = op_get(op, "label", "")
    ctx.touched.append(f"remove_silence:{lab}:{removed}f" if lab
                       else f"remove_silence:{removed}f")


def handle_image_adjust(ctx: OpCtx, op) -> None:
    aid = op_get(op, "asset_id")
    mode = op_get(op, "apply_mode", "append")
    if mode not in ("append", "replace"):
        raise E.err("SCHEMA", "apply_mode must be append|replace",
                    location={"asset_id": aid})
    raw = op_get(op, "operations")
    stack = validate_image_ops(raw if isinstance(raw, list) else [])
    ctx.asset_edits.append({"asset_id": aid, "stack": stack, "mode": mode})
    ctx.touched.append(aid)

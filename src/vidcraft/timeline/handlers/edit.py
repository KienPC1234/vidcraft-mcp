"""Frame-accurate edit ops: slip/slide/roll/jcut/multicam."""
from __future__ import annotations

from vidcraft.domain import errors as E

from .context import (
    OpCtx,
    cid,
    ensure_unlocked,
    must_find,
    must_find_unlocked,
    new_id,
    op_get,
)


def handle_slip(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    _t, c = must_find_unlocked(nxt, cid(op), "slip")
    d = int(op_get(op, "delta_frames"))
    if c.src_in + d < 0:
        raise E.err("SCHEMA", f"slip {d}f runs before source start",
                    location={"clip_id": c.id})
    c.src_in += d
    c.src_out += d
    ctx.touched.append(c.id)


def handle_slide(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    track, c = must_find_unlocked(nxt, cid(op), "slide")
    d = int(op_get(op, "delta_frames"))
    if d == 0:
        ctx.touched.append(c.id)
    else:
        ordered = sorted(track.clips, key=lambda x: x.start_frame)
        i = next(k for k, x in enumerate(ordered) if x.id == c.id)
        prev = ordered[i - 1] if i > 0 else None
        nxtc = ordered[i + 1] if i + 1 < len(ordered) else None
        if d > 0:
            if nxtc is None or nxtc.start_frame != c.start_frame + c.duration_frames:
                raise E.err("SCHEMA", "slide right needs an adjacent next clip",
                            location={"clip_id": c.id})
            if nxtc.duration_frames - d <= 0:
                raise E.err("SCHEMA", "slide exceeds next clip duration",
                            location={"clip_id": c.id})
            c.start_frame += d
            nxtc.start_frame += d
            nxtc.duration_frames -= d
            nxtc.src_in += d
        else:
            if prev is None or prev.start_frame + prev.duration_frames != c.start_frame:
                raise E.err("SCHEMA", "slide left needs an adjacent previous clip",
                            location={"clip_id": c.id})
            if prev.duration_frames + d <= 0:
                raise E.err("SCHEMA", "slide exceeds previous clip duration",
                            location={"clip_id": c.id})
            c.start_frame += d
            prev.duration_frames += d
        ctx.touched.append(c.id)


def handle_roll(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    left_id = op_get(op, "left_clip_id")
    right_id = op_get(op, "right_clip_id")
    d = int(op_get(op, "delta_frames"))
    lt, left = must_find(nxt, left_id)
    _rt, right = must_find(nxt, right_id)
    if lt.id != _rt.id:
        raise E.err("SCHEMA", "roll clips must share a track",
                    location={"left": left_id, "right": right_id})
    ensure_unlocked(nxt, lt.id, "roll")
    if right.start_frame != left.start_frame + left.duration_frames:
        raise E.err("SCHEMA", "roll clips must be adjacent (no gap)",
                    location={"left": left_id, "right": right_id})
    if left.duration_frames + d <= 0 or right.duration_frames - d <= 0:
        raise E.err("SCHEMA", f"roll {d}f exceeds a side duration",
                    location={"left": left_id, "right": right_id})
    if right.src_in + d < 0:
        raise E.err("SCHEMA", "roll runs before right source start",
                    location={"right": right_id})
    left.duration_frames += d
    left.src_out += d
    right.start_frame += d
    right.duration_frames -= d
    right.src_in += d
    ctx.touched.append(f"{left_id}>{right_id}")


def handle_jcut(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    vid = op_get(op, "video_clip_id")
    aid_ = op_get(op, "audio_clip_id")
    fv = int(op_get(op, "at_video_frame"))
    fa = int(op_get(op, "at_audio_frame"))
    vt, vc = must_find_unlocked(nxt, vid, "jcut")
    at_, ac = must_find_unlocked(nxt, aid_, "jcut")
    if vt.type != "video":
        raise E.err("SCHEMA", "jcut video_clip_id must be on a video track",
                    location={"clip_id": vid, "track_id": vt.id})
    if at_.type != "audio":
        raise E.err("SCHEMA", "jcut audio_clip_id must be on an audio track",
                    location={"clip_id": aid_, "track_id": at_.id})
    for _c, _f, _name in ((vc, fv, "at_video_frame"), (ac, fa, "at_audio_frame")):
        if not (_c.start_frame < _f < _c.start_frame + _c.duration_frames):
            raise E.err("SCHEMA", f"jcut {_name} outside clip",
                        location={"clip_id": _c.id},
                        details={_name: _f, "span": [_c.start_frame,
                                                     _c.start_frame + _c.duration_frames]})
    for _c, _f in ((vc, fv), (ac, fa)):
        off = _f - _c.start_frame
        right = _c.model_copy(deep=True)
        right.id = new_id("clip")
        right.start_frame = _f
        right.duration_frames = _c.duration_frames - off
        right.src_in = _c.src_in + off
        _c.duration_frames = off
        _c.src_out = _c.src_in + off
        if _c.id == vc.id:
            vt.clips.append(right)
        else:
            at_.clips.append(right)
        ctx.touched += [_c.id, right.id]
    offset = fa - fv
    kind_label = "cut_aligned" if offset == 0 else ("j_cut" if offset > 0 else "l_cut")
    ctx.touched.append(f"jcut:{kind_label}:{offset:+d}f")


def handle_multicam_group(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    raw_ids = op_get(op, "clip_ids", [])
    ids = list(raw_ids)
    if len(ids) < 2:
        raise E.err("SCHEMA", "multicam_group needs at least 2 clips",
                    location={})
    found = [must_find_unlocked(nxt, cid_, "multicam_group") for cid_ in ids]
    tracks = {t.id for t, _c in found}
    if len(tracks) != 1:
        raise E.err("SCHEMA", "multicam_group angles must share one track",
                    location={"clip_ids": ids})
    t0 = found[0][0]
    if t0.type != "video":
        raise E.err("SCHEMA", "multicam_group angles must be video clips",
                    location={"track_id": t0.id})
    starts = max(c.start_frame for _t, c in found)
    ends = min(c.start_frame + c.duration_frames for _t, c in found)
    if starts >= ends:
        raise E.err("SCHEMA", "multicam_group angles need a common overlap",
                    location={"clip_ids": ids},
                    suggestions=[{"hint": "align the angles on the same range first"}])
    gid = new_id("mcam")
    nxt.multicam_groups.append({"id": gid, "clip_ids": list(ids)})
    order = {cid_: i for i, cid_ in enumerate(ids)}
    first = min((c for _t, c in found),
                key=lambda c: (c.start_frame, order.get(c.id, 0)))
    for _t, c in found:
        c.enabled = (c.id == first.id)
    ctx.touched += [gid] + ids


def handle_multicam_cut(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    gid = op_get(op, "group_id")
    f = int(op_get(op, "at_frame"))
    angle = op_get(op, "angle_clip_id")
    grp = next((g for g in nxt.multicam_groups if g.get("id") == gid), None)
    if grp is None:
        raise E.err("NOT_FOUND", f"Multicam group {gid} not found",
                    location={"group_id": gid})
    members = list(grp.get("clip_ids", []) or [])
    if angle not in members:
        raise E.err("SCHEMA", "multicam_cut angle must be a member of the group",
                    location={"group_id": gid, "angle_clip_id": angle})
    resolved = []
    for cid_ in members:
        t, c = must_find(nxt, cid_)
        ensure_unlocked(nxt, t.id, "multicam_cut")
        if not (c.start_frame < f < c.start_frame + c.duration_frames):
            raise E.err("SCHEMA", "multicam_cut frame must lie strictly inside every angle",
                        location={"group_id": gid, "clip_id": cid_},
                        details={"at_frame": f, "span": [c.start_frame,
                                                         c.start_frame + c.duration_frames]},
                        suggestions=[{"hint": "split_at each angle at this frame first"}])
        resolved.append((t, c))
    left_ids, right_ids = [], []
    for t, c in resolved:
        off = f - c.start_frame
        right = c.model_copy(deep=True)
        right.id = new_id("clip")
        right.start_frame = f
        right.duration_frames = c.duration_frames - off
        right.src_in = c.src_in + off
        right.enabled = (c.id == angle)
        c.duration_frames = off
        c.src_out = c.src_in + off
        t.clips.append(right)
        left_ids.append(c.id)
        right_ids.append(right.id)
        ctx.touched += [c.id, right.id]
    grp["clip_ids"] = left_ids
    ngid = new_id("mcam")
    nxt.multicam_groups.append({"id": ngid, "clip_ids": right_ids})
    ctx.touched += [f"multicam_cut:{gid}->{ngid}"]

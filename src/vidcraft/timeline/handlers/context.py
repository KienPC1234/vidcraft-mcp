"""Shared per-call context + pure helpers for timeline op handlers.

The coordinator owns the cloned :class:`Project`; handlers only mutate
through this context. No module-level mutable state lives here.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from fractions import Fraction

from vidcraft.domain import errors as E
from vidcraft.domain import timemap as _tm
from vidcraft.domain.models import Clip, Project, Track


@dataclass
class OpCtx:
    """Per-apply_ops mutable state (one instance per patch, never global)."""

    nxt: Project
    touched: list[str] = field(default_factory=list)
    snapped: list[dict] = field(default_factory=list)
    asset_edits: list[dict] = field(default_factory=list)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def op_get(op, name: str, default=None):
    """Read an op field from a Pydantic model or a plain dict."""
    if hasattr(op, name):
        return getattr(op, name)
    if isinstance(op, dict):
        return op.get(name, default)
    return default


def cid(op, key: str = "clip_id") -> str:
    if hasattr(op, key):
        return getattr(op, key)
    return op[key]


def must_find(project: Project, clip_id: str):
    try:
        return project.find_clip(clip_id)
    except KeyError:
        raise E.err("NOT_FOUND", f"Clip {clip_id} not found", location={"clip_id": clip_id})


def create_clip_id(project: Project, op, prefix: str) -> str:
    selected = op_get(op, "clip_id")
    if selected is None:
        return new_id(prefix)
    try:
        project.find_clip(selected)
    except KeyError:
        return selected
    raise E.err("CONFLICT", "Clip ID already exists",
                location={"clip_id": selected},
                suggestions=[{"action": "choose an unused clip_id"}])


def ensure_unlocked(nxt: Project, track_id: str, op_name: str) -> Track:
    try:
        track = nxt.track(track_id)
    except KeyError:
        raise E.err("NOT_FOUND", f"Track {track_id} not found",
                    location={"track_id": track_id})
    if track.locked:
        raise E.err(
            "POLICY", f"Track {track_id} is locked ({op_name} refused)",
            message_vi=f"Track {track_id} đang khóa, mở khóa trước khi {op_name}",
            location={"track_id": track_id},
            suggestions=[{"op": "set_lock", "track_id": track_id, "locked": False}],
        )
    return track


def must_find_unlocked(nxt: Project, clip_id: str, op_name: str):
    track, clip = must_find(nxt, clip_id)
    ensure_unlocked(nxt, track.id, op_name)
    return track, clip


def clip_at(track: Track, frame: int) -> Clip | None:
    for x in track.clips:
        if x.start_frame <= frame < x.start_frame + x.duration_frames:
            return x
    return None


def _coerce_proj_rate(proj_rate) -> Fraction | None:
    """Caller-supplied project rate -> Fraction; None when unknown.

    Accepts a Fraction, a (num, den) pair, or an object carrying a timebase
    (Project) / fps_num+fps_den (Timebase) so handlers can pass ``ctx.nxt``
    directly. Anything unparseable means "no project rate known".
    """
    if proj_rate is None:
        return None
    if isinstance(proj_rate, Fraction):
        return proj_rate if proj_rate > 0 else None
    if isinstance(proj_rate, (tuple, list)) and len(proj_rate) == 2:
        try:
            r = Fraction(int(proj_rate[0]), int(proj_rate[1]))
            return r if r > 0 else None
        except (TypeError, ValueError, ZeroDivisionError):
            return None
    try:
        tb = getattr(proj_rate, "timebase", proj_rate)
        r = Fraction(int(getattr(tb, "fps_num")), int(getattr(tb, "fps_den", 1)))
        return r if r > 0 else None
    except (TypeError, ValueError, ZeroDivisionError, AttributeError):
        return None


def split_clip(track: Track, c: Clip, at: int,
               proj_rate=None, *, right_id: str | None = None) -> Clip:
    """Split `c` at absolute frame `at`; return the new right-hand clip.

    Rate-aware: the right half's ``src_in`` advances by what the left half
    CONSUMED (``timemap.split_right_src_in`` — speed/curve scaled, floored
    once), not by the raw timeline offset. ``proj_rate`` is the project
    timebase (Fraction, (num, den), Timebase or Project); when omitted — or
    when the clip carries no usable source rate — the split falls back to the
    legacy 1:1 advance, byte-identical to before. Speed 1 with matching
    source/project rates is exactly the legacy value by construction.
    """
    offset = at - c.start_frame
    right = c.model_copy(deep=True)
    right.id = right_id or new_id("clip")
    right.start_frame = at
    right.duration_frames = c.duration_frames - offset
    proj = _coerce_proj_rate(proj_rate)
    src_rate = _tm.clip_src_rate(c)
    if proj is not None and src_rate is not None:
        right.src_in = _tm.split_right_src_in(c, offset, proj, src_rate)
    else:
        right.src_in = c.src_in + offset
    c.duration_frames = offset
    c.src_out = right.src_in
    track.clips.append(right)
    return right


def ripple_remove(nxt: Project, track: Track, c: Clip) -> int:
    """Delete `c` and shift later clips on the SAME track left."""
    span = c.duration_frames
    track.clips = [x for x in track.clips if x.id != c.id]
    nxt.transitions = [
        t for t in nxt.transitions
        if t.left_clip_id != c.id and t.right_clip_id != c.id
    ]
    for x in track.clips:
        if x.start_frame >= c.start_frame + span:
            x.start_frame -= span
            x.src_in = max(0, x.src_in)
    return span


def purge_clip_from_groups(nxt: Project, clip_id: str) -> None:
    kept = []
    for g in nxt.multicam_groups or []:
        ids = [cid_ for cid_ in (g.get("clip_ids", []) or []) if cid_ != clip_id]
        if len(ids) >= 2:
            kept.append({"id": g.get("id", ""), "clip_ids": ids})
    nxt.multicam_groups = kept


def require_vcm(clip: Clip, op_name: str):
    if clip.vcm is None:
        raise E.err(
            "SCHEMA",
            f"{op_name} needs a code-video clip; {clip.id} has no vcm reference",
            location={"clip_id": clip.id},
            suggestions=[{"op": "add_vcm_clip",
                          "hint": "add the module clip first, then edit its "
                                  "props/bindings/module"}],
        )
    return clip.vcm


def vcm_bindings(raw, track_id: str) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise E.err("SCHEMA", "vcm bindings must be an object of port -> asset_id",
                    location={"track_id": track_id},
                    suggestions=[{"bindings": {"product_video": "asset_laptop_01"}}])
    out: dict[str, str] = {}
    for port, aid in raw.items():
        port = str(port or "").strip()
        if not port:
            raise E.err("SCHEMA", "vcm binding ports must be non-empty",
                        location={"track_id": track_id},
                        suggestions=[{"bindings": {"product_video": "asset_laptop_01"}}])
        if not isinstance(aid, str):
            raise E.err("SCHEMA", f"vcm binding '{port}' must map to an asset id string",
                        location={"track_id": track_id, "port": port},
                        suggestions=[{"bindings": {port: "asset_laptop_01"}}])
        if aid:
            out[port] = aid
    return out


def snap_tol(op) -> int:
    try:
        v = op.snap_frames if hasattr(op, "snap_frames") else (op.get("snap_frames", 0) or 0)
    except Exception:  # noqa: BLE001
        return 0
    try:
        return max(0, min(120, int(v)))
    except (TypeError, ValueError):
        return 0


def snap_frame(nxt: Project, track_id: str, frame: int, tol: int,
               exclude_clip_id: str = "") -> tuple[int, str]:
    """Snap `frame` to the nearest edge/marker within `tol` frames (pure)."""
    cands: list[tuple[int, str]] = [(0, "timeline_start")]
    try:
        track = nxt.track(track_id)
    except KeyError:
        track = None
    if track is not None:
        for c in track.clips:
            if c.id == exclude_clip_id:
                continue
            cands.append((c.start_frame, f"clip_start:{c.id}"))
            cands.append((c.start_frame + c.duration_frames, f"clip_end:{c.id}"))
    for m in nxt.markers or []:
        try:
            cands.append((int(m.get("frame", 0)), f"marker:{m.get('label', '')}"))
        except (TypeError, ValueError):
            continue
    best, best_desc, best_d = frame, "", tol + 1
    for cf, desc in cands:
        d = abs(cf - frame)
        if d <= tol and (d < best_d or (d == best_d and cf < best)):
            best, best_desc, best_d = cf, desc, d
    return best, best_desc

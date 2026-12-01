"""Atomic timeline transaction: all-or-nothing patch + dry-run + diff (master §7.3)."""
from __future__ import annotations

import uuid

from vidcraft.domain import errors as E
from vidcraft.domain.image_edits import validate_image_ops
from vidcraft.domain.models import Clip, Project, Track, Transition, VcmRef


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _group_of(project: Project) -> dict[str, str]:
    """clip_id -> multicam group id (angles of one take may overlap)."""
    out: dict[str, str] = {}
    for g in project.multicam_groups or []:
        for cid in g.get("clip_ids", []) or []:
            out[cid] = g.get("id", "")
    return out


def _check_no_overlap(track: Track, group_of: dict[str, str] | None = None) -> None:
    if track.type in ("audio", "text", "overlay"):
        return  # mixed (audio), stacked (overlay) or concurrent (captions) by design
    group_of = group_of or {}
    spans = sorted(
        [(c.start_frame, c.start_frame + c.duration_frames, c.id) for c in track.clips if c.enabled],
    )
    for (s1, e1, i1), (s2, e2, i2) in zip(spans, spans[1:]):
        same_group = group_of.get(i1) and group_of.get(i1) == group_of.get(i2)
        if s2 < e1 and not same_group:
            raise E.err(
                "OVERLAP",
                f"Clips overlap on track {track.id}",
                message_vi=f"Clip chồng lấn trên track {track.id}",
                location={"track_id": track.id, "clip_id": i1},
                details={"span_a": [s1, e1], "span_b": [s2, e2]},
                suggestions=[{"op": "move_clip", "hint": "move second clip to end frame"}],
            )
        # same-group angles share a take: only one may be enabled per range;
        # group/cut ops enforce this, manual enable flips are caught by QA.


def _split_clip(track: Track, c: Clip, at: int) -> Clip:
    """Split `c` at absolute frame `at`; return the new right-hand clip.

    Shared by split_at and remove_silence so both keep identical source-window
    semantics: the left keeps src_in, the right starts at src_in+offset.
    Callers own bounds checks and touched-id bookkeeping.
    """
    offset = at - c.start_frame
    right = c.model_copy(deep=True)
    right.id = _new_id("clip")
    right.start_frame = at
    right.duration_frames = c.duration_frames - offset
    right.src_in = c.src_in + offset
    c.duration_frames = offset
    c.src_out = c.src_in + offset
    track.clips.append(right)
    return right


def _ripple_remove(nxt: Project, track: Track, c: Clip) -> int:
    """Delete `c` and shift later clips on the SAME track left by its span.

    Shared by ripple_delete and remove_silence. Source windows of the
    neighbours are untouched (position shifts, not content). Returns the span.
    """
    span = c.duration_frames
    track.clips = [x for x in track.clips if x.id != c.id]
    nxt.transitions = [
        t for t in nxt.transitions
        if t.left_clip_id != c.id and t.right_clip_id != c.id
    ]
    for x in track.clips:
        if x.start_frame >= c.start_frame + span:
            x.start_frame -= span
            x.src_in = max(0, x.src_in)  # position shifts; source untouched
    return span


def _clip_at(track: Track, frame: int) -> Clip | None:
    for x in track.clips:
        if x.start_frame <= frame < x.start_frame + x.duration_frames:
            return x
    return None


def apply_ops(project: Project, ops: list) -> tuple[Project, dict]:
    """Apply ops on a clone. Returns (new_project, impact). Raises DomainError."""
    nxt: Project = project.model_copy(deep=True)
    touched: list[str] = []
    snapped: list[dict] = []
    asset_edits: list[dict] = []  # image_adjust stacks, persisted to manifest on commit

    _op_ctx = {"index": -1, "kind": "?"}
    try:
        for op_index, op in enumerate(ops):
            _op_ctx["index"] = op_index
            kind = op.op if isinstance(op, object) and hasattr(op, "op") else op.get("op")
            _op_ctx["kind"] = kind if isinstance(kind, str) else str(kind)

            if kind == "insert_clip":
                tid = op.track_id if hasattr(op, "track_id") else op["track_id"]
                track = _ensure_unlocked(nxt, tid, "insert_clip")
                asset_id = op.asset_id if hasattr(op, "asset_id") else op["asset_id"]
                at = op.at_frame if hasattr(op, "at_frame") else op.get("at_frame")
                dur = op.duration_frames if hasattr(op, "duration_frames") else op.get("duration_frames")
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
                    tol = _snap_tol(op)
                    if tol > 0:
                        fixed, to = _snap_frame(nxt, track.id, int(at), tol)
                        if fixed != int(at):
                            snapped.append({"op": "insert_clip", "requested": int(at),
                                            "applied": fixed, "snapped_to": to})
                        at = fixed
                clip = Clip(
                    id=_new_id("clip"),
                    asset_id=asset_id,
                    track_id=track.id,
                    src_in=int(op.src_in if hasattr(op, "src_in") else op.get("src_in", 0) or 0),
                    src_out=int(op.src_in if hasattr(op, "src_in") else op.get("src_in", 0) or 0) + int(dur),
                    start_frame=int(at),
                    duration_frames=int(dur),
                    text=op.text if hasattr(op, "text") else op.get("text", "") or "",
                    style_id=op.style_id if hasattr(op, "style_id") else op.get("style_id", "") or "",
                    enabled=bool(op.enabled if hasattr(op, "enabled") else op.get("enabled", True)),
                )
                track.clips.append(clip)
                touched.append(clip.id)

            elif kind == "remove_clip":
                _t, c = _must_find_unlocked(nxt, _cid(op), "remove_clip")
                _t.clips = [x for x in _t.clips if x.id != c.id]
                _purge_clip_from_groups(nxt, c.id)
                nxt.transitions = [
                    t
                    for t in nxt.transitions
                    if t.left_clip_id != c.id and t.right_clip_id != c.id
                ]
                touched.append(c.id)

            elif kind == "split_at":
                _t, c = _must_find_unlocked(nxt, _cid(op, "clip_id"), "split_at")
                at = int(op.at_frame if hasattr(op, "at_frame") else op["at_frame"])
                if not (c.start_frame < at < c.start_frame + c.duration_frames):
                    raise E.err(
                        "SCHEMA",
                        "split point outside clip",
                        message_vi="Điểm split nằm ngoài clip",
                        location={"clip_id": c.id},
                        details={"at_frame": at, "span": [c.start_frame, c.start_frame + c.duration_frames]},
                    )
                right = _split_clip(_t, c, at)
                touched += [c.id, right.id]

            elif kind == "trim":
                _t, c = _must_find_unlocked(nxt, _cid(op), kind)
                ns = op.start_frame if hasattr(op, "start_frame") else op.get("start_frame")
                nd = op.duration_frames if hasattr(op, "duration_frames") else op.get("duration_frames")
                if ns is not None:
                    delta = int(ns) - c.start_frame
                    c.start_frame = int(ns)
                    c.src_in += delta
                    c.duration_frames -= delta
                if nd is not None:
                    c.duration_frames = int(nd)
                    c.src_out = c.src_in + int(nd)
                if c.duration_frames <= 0:
                    raise E.err("SCHEMA", "trim results in empty clip", location={"clip_id": c.id})
                touched.append(c.id)

            elif kind == "move_clip":
                _t, c = _must_find_unlocked(nxt, _cid(op), kind)
                to_track = op.to_track_id if hasattr(op, "to_track_id") else op.get("to_track_id")
                to_frame = op.to_frame if hasattr(op, "to_frame") else op.get("to_frame")
                if to_track:
                    _ensure_unlocked(nxt, to_track, "move_clip")
                    _t.clips = [x for x in _t.clips if x.id != c.id]
                    dest = nxt.track(to_track)
                    c.track_id = dest.id
                    dest.clips.append(c)
                if to_frame is not None:
                    c.start_frame = int(to_frame)
                    tol = _snap_tol(op)
                    if tol > 0:
                        fixed, to = _snap_frame(nxt, c.track_id, c.start_frame, tol,
                                                exclude_clip_id=c.id)
                        if fixed != c.start_frame:
                            snapped.append({"op": "move_clip", "clip_id": c.id,
                                            "requested": c.start_frame, "applied": fixed,
                                            "snapped_to": to})
                        c.start_frame = fixed
                touched.append(c.id)

            elif kind == "set_gain":
                _t, c = _must_find_unlocked(nxt, _cid(op), kind)
                g = float(op.gain_db if hasattr(op, "gain_db") else op["gain_db"])
                if not -60 <= g <= 24:
                    raise E.err("SCHEMA", "gain_db out of range [-60,24]", location={"clip_id": c.id})
                c.gain_db = g
                touched.append(c.id)

            elif kind == "set_effect":
                _t, c = _must_find_unlocked(nxt, _cid(op), kind)
                eid = op.effect_id if hasattr(op, "effect_id") else op["effect_id"]
                if eid in ("time.freeze", "time.reverse") and (getattr(c, "speed_curve", []) or []):
                    raise E.err("SCHEMA", f"{eid} cannot combine with speed_curve",
                                location={"clip_id": c.id}, recoverable=True)
                params = op.params if hasattr(op, "params") else op.get("params", {})
                c.effects = [e for e in c.effects if e.id != eid]
                from vidcraft.domain.models import EffectInstance

                c.effects.append(EffectInstance(id=eid, params=dict(params or {})))
                touched.append(c.id)

            elif kind == "remove_effect":
                _t, c = _must_find_unlocked(nxt, _cid(op), kind)
                eid = op.effect_id if hasattr(op, "effect_id") else op["effect_id"]
                c.effects = [e for e in c.effects if e.id != eid]
                touched.append(c.id)

            elif kind == "set_transition":
                left_id = op.left_clip_id if hasattr(op, "left_clip_id") else op["left_clip_id"]
                right_id = op.right_clip_id if hasattr(op, "right_clip_id") else op["right_clip_id"]
                eid = op.effect_id if hasattr(op, "effect_id") else op.get("effect_id", "transition.crossfade")
                dur = int(op.duration_frames if hasattr(op, "duration_frames") else op.get("duration_frames", 12))
                if dur < 0:
                    raise E.err("SCHEMA", "transition duration must be >= 0",
                                location={"left": left_id, "right": right_id})
                # transitions link two clips: refuse when either side is locked
                _must_find_unlocked(nxt, left_id, "set_transition")
                _must_find_unlocked(nxt, right_id, "set_transition")
                nxt.transitions = [
                    t for t in nxt.transitions if not (t.left_clip_id == left_id and t.right_clip_id == right_id)
                ]
                nxt.transitions.append(
                    Transition(id=eid, left_clip_id=left_id, right_clip_id=right_id, duration_frames=dur)
                )
                touched.append(f"{left_id}->{right_id}")

            elif kind == "add_text":
                track_id = op.track_id if hasattr(op, "track_id") else op.get("track_id", "T1")
                try:
                    track = nxt.track(track_id)
                except KeyError:
                    track = Track(id=track_id, type="text", clips=[])
                    nxt.tracks.append(track)
                else:
                    _ensure_unlocked(nxt, track.id, "add_text")
                text = op.text if hasattr(op, "text") else op["text"]
                clip = Clip(
                    id=_new_id("txt"),
                    asset_id="",
                    track_id=track.id,
                    start_frame=int(op.start_frame if hasattr(op, "start_frame") else op.get("start_frame", 0)),
                    duration_frames=int(
                        op.duration_frames if hasattr(op, "duration_frames") else op.get("duration_frames", 60)
                    ),
                    text=text,
                    style_id=op.style_id if hasattr(op, "style_id") else op.get("style_id", ""),
                )
                track.clips.append(clip)
                touched.append(clip.id)

            elif kind == "replace_clip":
                _t, c = _must_find_unlocked(nxt, _cid(op), "replace_clip")
                aid = op.asset_id if hasattr(op, "asset_id") else op["asset_id"]
                c.asset_id = aid
                c.src_out = c.src_in + c.duration_frames  # handles rechecked at render
                touched.append(c.id)

            elif kind == "duplicate_clip":
                _t, c = _must_find_unlocked(nxt, _cid(op), "duplicate_clip")
                at = op.at_frame if hasattr(op, "at_frame") else op.get("at_frame")
                if at is None:
                    at = c.start_frame + c.duration_frames
                else:
                    tol = _snap_tol(op)
                    if tol > 0:
                        fixed, to = _snap_frame(nxt, c.track_id, int(at), tol)
                        if fixed != int(at):
                            snapped.append({"op": "duplicate_clip", "requested": int(at),
                                            "applied": fixed, "snapped_to": to})
                        at = fixed
                dup = c.model_copy(deep=True)
                dup.id = _new_id("clip")
                dup.start_frame = int(at)
                _t.clips.append(dup)
                touched.append(dup.id)

            elif kind == "add_marker":
                frame = int(op.frame if hasattr(op, "frame") else op["frame"])
                if frame < 0:
                    raise E.err("SCHEMA", "marker frame must be >= 0",
                                location={"frame": frame})
                nxt.markers.append({
                    "frame": frame,
                    "label": op.label if hasattr(op, "label") else op.get("label", ""),
                    "color": op.color if hasattr(op, "color") else op.get("color", "blue"),
                })
                touched.append(f"marker@{frame}")

            elif kind == "set_speed":
                _t, c = _must_find_unlocked(nxt, _cid(op), "set_speed")
                r = float(op.rate if hasattr(op, "rate") else op["rate"])
                if not 0.25 <= r <= 4.0:
                    raise E.err("SCHEMA", f"rate {r} out of range [0.25, 4]",
                                location={"clip_id": c.id})
                c.speed = r
                c.speed_curve = []  # constant wins; the ramp is cleared
                touched.append(c.id)

            elif kind == "set_speed_curve":
                track, c = _must_find_unlocked(nxt, _cid(op), "set_speed_curve")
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
                interp = op.interp if hasattr(op, "interp") else op.get("interp", "linear")
                if interp not in ("linear", "hold"):
                    raise E.err("SCHEMA", "speed_curve interp must be linear|hold",
                                location={"clip_id": c.id})
                raw = list(op.keyframes if hasattr(op, "keyframes") else op.get("keyframes", []))
                keys = _validate_speed_curve(raw, c.id, c.duration_frames)
                c.speed_curve = keys
                c.speed_interp = interp
                touched.append(c.id)

            elif kind == "set_fade":
                _t, c = _must_find_unlocked(nxt, _cid(op), "set_fade")
                fi = int(op.fade_in_frames if hasattr(op, "fade_in_frames") else op.get("fade_in_frames", 0))
                fo = int(op.fade_out_frames if hasattr(op, "fade_out_frames") else op.get("fade_out_frames", 0))
                if fi < 0 or fo < 0 or fi + fo > c.duration_frames:
                    raise E.err("SCHEMA",
                                f"fades ({fi}+{fo}) exceed clip duration {c.duration_frames}",
                                location={"clip_id": c.id})
                c.fade_in_frames = fi
                c.fade_out_frames = fo
                touched.append(c.id)

            elif kind == "set_transform":
                _t, c = _must_find_unlocked(nxt, _cid(op), "set_transform")
                t = op.transform if hasattr(op, "transform") else op["transform"]
                if not isinstance(t, dict):
                    raise E.err("SCHEMA", "transform must be an object",
                                location={"clip_id": c.id})
                t = dict(t)  # copy: validation normalizes (tonemap, numeric coercion)
                _validate_transform(t, c.id)
                merged = {**c.transform, **t}
                if "tonemap" in t and not t["tonemap"]:
                    merged.pop("tonemap", None)  # explicit off clears a previous flag
                c.transform = merged
                touched.append(c.id)

            elif kind == "set_lock":
                tid = op.track_id if hasattr(op, "track_id") else op["track_id"]
                try:
                    track = nxt.track(tid)
                except KeyError:
                    raise E.err("NOT_FOUND", f"Track {tid} not found",
                                location={"track_id": tid})
                track.locked = bool(op.locked if hasattr(op, "locked") else op["locked"])
                touched.append(tid)

            elif kind == "add_track":
                tid = op.track_id if hasattr(op, "track_id") else op["track_id"]
                ttype = op.type if hasattr(op, "type") else op["type"]
                if ttype not in ("video", "overlay", "audio", "text", "adjustment"):
                    raise E.err("SCHEMA", f"Unknown track type '{ttype}'",
                                location={"track_id": tid})
                try:
                    nxt.track(tid)
                    raise E.err("SCHEMA", f"Track {tid} already exists",
                                location={"track_id": tid})
                except KeyError:
                    pass
                nxt.tracks.append(Track(id=tid, type=ttype))  # type: ignore[arg-type]
                touched.append(tid)

            elif kind == "image_adjust":
                aid = op.asset_id if hasattr(op, "asset_id") else op["asset_id"]
                mode = op.apply_mode if hasattr(op, "apply_mode") else op.get("apply_mode", "append")
                if mode not in ("append", "replace"):
                    raise E.err("SCHEMA", "apply_mode must be append|replace",
                                location={"asset_id": aid})
                raw = op.operations if hasattr(op, "operations") else op["operations"]
                stack = validate_image_ops(raw if isinstance(raw, list) else [])
                asset_edits.append({"asset_id": aid, "stack": stack, "mode": mode})
                touched.append(aid)

            elif kind == "import_srt":
                raise E.err("UNSUPPORTED",
                            "import_srt is expanded server-side (timeline_patch) into add_text ops",
                            location={}, recoverable=True,
                            suggestions=[{"hint": "call timeline_patch; the server expands SRT cues"}])

            elif kind == "ripple_delete":
                track, c = _must_find_unlocked(nxt, _cid(op), "ripple_delete")
                _ripple_remove(nxt, track, c)
                touched.append(c.id)

            elif kind == "remove_silence":
                track, c = _must_find_unlocked(nxt, _cid(op), "remove_silence")
                raw = op.ranges if hasattr(op, "ranges") else op.get("ranges", [])
                spans = _validate_silence_ranges(raw, c.id, c.duration_frames)
                origin, created, removed = c.start_frame, [], 0
                # Expand to split_at + ripple_delete semantics, walking the
                # spans from the END: cutting the tail first keeps every
                # earlier clip-local span at its original absolute frame.
                for a, b in reversed(spans):
                    target = _clip_at(track, origin + a)
                    if target is None:  # pragma: no cover - validated above
                        raise E.err("SCHEMA", "silence range lost its clip",
                                    location={"clip_id": c.id})
                    if target.start_frame < origin + a:
                        target = _split_clip(track, target, origin + a)
                        created.append(target.id)
                    if origin + b < target.start_frame + target.duration_frames:
                        created.append(_split_clip(track, target, origin + b).id)
                    removed += _ripple_remove(nxt, track, target)
                lineage = {c.id, *created}
                touched += [x.id for x in track.clips if x.id in lineage]
                lab = op.label if hasattr(op, "label") else op.get("label", "")
                touched.append(f"remove_silence:{lab}:{removed}f" if lab
                               else f"remove_silence:{removed}f")

            elif kind == "slip":
                _t, c = _must_find_unlocked(nxt, _cid(op), "slip")
                d = int(op.delta_frames if hasattr(op, "delta_frames") else op["delta_frames"])
                if c.src_in + d < 0:
                    raise E.err("SCHEMA", f"slip {d}f runs before source start",
                                location={"clip_id": c.id})
                c.src_in += d
                c.src_out += d
                touched.append(c.id)

            elif kind == "slide":
                track, c = _must_find_unlocked(nxt, _cid(op), "slide")
                d = int(op.delta_frames if hasattr(op, "delta_frames") else op["delta_frames"])
                if d == 0:
                    touched.append(c.id)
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
                    touched.append(c.id)

            elif kind == "roll":
                left_id = op.left_clip_id if hasattr(op, "left_clip_id") else op["left_clip_id"]
                right_id = op.right_clip_id if hasattr(op, "right_clip_id") else op["right_clip_id"]
                d = int(op.delta_frames if hasattr(op, "delta_frames") else op["delta_frames"])
                lt, left = _must_find(nxt, left_id)
                _rt, right = _must_find(nxt, right_id)
                if lt.id != _rt.id:
                    raise E.err("SCHEMA", "roll clips must share a track",
                                location={"left": left_id, "right": right_id})
                _ensure_unlocked(nxt, lt.id, "roll")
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
                touched.append(f"{left_id}>{right_id}")

            elif kind == "set_eq":
                _t, c = _must_find_unlocked(nxt, _cid(op), "set_eq")
                eq = {
                    "low": float(op.low_db if hasattr(op, "low_db") else op.get("low_db", 0.0)),
                    "mid": float(op.mid_db if hasattr(op, "mid_db") else op.get("mid_db", 0.0)),
                    "high": float(op.high_db if hasattr(op, "high_db") else op.get("high_db", 0.0)),
                    "hp": float(op.hp_hz if hasattr(op, "hp_hz") else op.get("hp_hz", 0.0)),
                    "lp": float(op.lp_hz if hasattr(op, "lp_hz") else op.get("lp_hz", 0.0)),
                    "denoise": float(op.denoise if hasattr(op, "denoise") else op.get("denoise", 0.0)),
                    "comp_threshold": float(op.comp_threshold_db if hasattr(op, "comp_threshold_db") else op.get("comp_threshold_db", -20.0)),
                    "comp_ratio": float(op.comp_ratio if hasattr(op, "comp_ratio") else op.get("comp_ratio", 0.0)),
                    "comp_attack": float(op.comp_attack_ms if hasattr(op, "comp_attack_ms") else op.get("comp_attack_ms", 20.0)),
                    "comp_release": float(op.comp_release_ms if hasattr(op, "comp_release_ms") else op.get("comp_release_ms", 200.0)),
                }
                for k in ("low", "mid", "high"):
                    if not -24.0 <= eq[k] <= 24.0:
                        raise E.err("SCHEMA", f"eq.{k}={eq[k]} out of range [-24, 24] dB",
                                    location={"clip_id": c.id})
                for k in ("hp", "lp"):
                    if eq[k] < 0 or eq[k] > 20000:
                        raise E.err("SCHEMA", f"eq.{k}={eq[k]} out of range [0, 20000] Hz",
                                    location={"clip_id": c.id})
                if eq["hp"] and eq["lp"] and eq["hp"] >= eq["lp"]:
                    raise E.err("SCHEMA", "eq.hp must be below eq.lp",
                                location={"clip_id": c.id})
                if not 0.0 <= eq["denoise"] <= 1.0:
                    raise E.err("SCHEMA", f"eq.denoise {eq['denoise']} out of range [0, 1]",
                                location={"clip_id": c.id})
                if eq["comp_ratio"] != 0.0 and not 1.0 <= eq["comp_ratio"] <= 20.0:
                    raise E.err("SCHEMA", f"eq.comp_ratio {eq['comp_ratio']} out of range [1, 20] (0 = off)",
                                location={"clip_id": c.id})
                if not -60.0 <= eq["comp_threshold"] <= 0.0:
                    raise E.err("SCHEMA", "eq.comp_threshold out of range [-60, 0] dB",
                                location={"clip_id": c.id})
                c.eq = eq
                touched.append(c.id)

            elif kind == "set_ducking":
                voice = op.voice_track if hasattr(op, "voice_track") else op.get("voice_track", "A1")
                music = op.music_tracks if hasattr(op, "music_tracks") else op.get("music_tracks", [])
                if not music:
                    nxt.audio_duck = {}
                else:
                    thr = float(op.threshold_db if hasattr(op, "threshold_db") else op.get("threshold_db", -20.0))
                    ratio = float(op.ratio if hasattr(op, "ratio") else op.get("ratio", 8.0))
                    atk = float(op.attack_ms if hasattr(op, "attack_ms") else op.get("attack_ms", 20.0))
                    rel = float(op.release_ms if hasattr(op, "release_ms") else op.get("release_ms", 400.0))
                    if not -60.0 <= thr <= 0.0:
                        raise E.err("SCHEMA", f"threshold_db {thr} out of range [-60, 0]",
                                    location={})
                    if not 1.0 <= ratio <= 20.0:
                        raise E.err("SCHEMA", f"ratio {ratio} out of range [1, 20]",
                                    location={})
                    nxt.audio_duck = {"voice_track": voice, "music_tracks": list(music),
                                      "threshold_db": thr, "ratio": ratio,
                                      "attack_ms": atk, "release_ms": rel}
                touched.append("audio_duck")

            elif kind == "set_loudness":
                enabled = op.enabled if hasattr(op, "enabled") else op.get("enabled", True)
                if not enabled:
                    nxt.audio_loudness = {}
                else:
                    target = float(op.target_lufs if hasattr(op, "target_lufs") else op.get("target_lufs", -14.0))
                    peak = float(op.true_peak if hasattr(op, "true_peak") else op.get("true_peak", -1.5))
                    if not -30.0 <= target <= -8.0:
                        raise E.err("SCHEMA", f"target_lufs {target} out of range [-30, -8]",
                                    location={})
                    if not -9.0 <= peak <= -0.1:
                        raise E.err("SCHEMA", f"true_peak {peak} out of range [-9, -0.1] dBTP",
                                    location={})
                    mode = op.mode if hasattr(op, "mode") else op.get("mode", "single")
                    if mode not in ("single", "two_pass"):
                        raise E.err("SCHEMA", "loudness mode must be single|two_pass",
                                    location={})
                    nxt.audio_loudness = {"target_lufs": target, "true_peak": peak,
                                          "mode": mode}
                touched.append("audio_loudness")

            elif kind == "motion_add":
                _t, c = _must_find_unlocked(nxt, _cid(op), "motion_add")
                prop = op.property if hasattr(op, "property") else op["property"]
                if prop not in ("scale", "x", "y", "opacity", "gain", *_GRADE_PROPS):
                    raise E.err("SCHEMA", f"Unknown motion property '{prop}'",
                                location={"clip_id": c.id},
                                suggestions=[{"property": ["scale", "x", "y", "opacity", "gain",
                                                           *_GRADE_PROPS]}])
                if prop == "gain" and _t.type != "audio":
                    raise E.err("SCHEMA", "motion gain envelopes need an audio clip",
                                location={"clip_id": c.id, "track_id": _t.id})
                if prop in _GRADE_PROPS and _t.type not in ("video", "overlay"):
                    raise E.err("SCHEMA",
                                f"motion {prop} needs a video, overlay, or image clip "
                                f"(track {_t.id} is {_t.type})",
                                location={"clip_id": c.id, "track_id": _t.id},
                                suggestions=[{"hint": "grades animate picture; use gain for audio"}])
                mode = op.mode if hasattr(op, "mode") else op.get("mode", "append")
                if mode not in ("append", "replace"):
                    raise E.err("SCHEMA", "motion mode must be append|replace",
                                location={"clip_id": c.id})
                raw = op.keyframes if hasattr(op, "keyframes") else op["keyframes"]
                keys = _validate_keyframes(list(raw) if isinstance(raw, list) else [], prop, c.id)
                cur = dict(c.motion or {})
                cur[prop] = keys if mode == "replace" else sorted(
                    (cur.get(prop, []) or []) + keys, key=lambda k: k["frame"])
                # re-validate merged timeline (no duplicate frames across appends)
                frames = [k["frame"] for k in cur[prop]]
                if len(set(frames)) != len(frames):
                    raise E.err("SCHEMA", f"duplicate keyframe frames on {prop}",
                                location={"clip_id": c.id})
                c.motion = cur
                touched.append(c.id)

            elif kind == "motion_clear":
                _t, c = _must_find_unlocked(nxt, _cid(op), "motion_clear")
                prop = op.property if hasattr(op, "property") else op.get("property", "")
                if prop:
                    c.motion = {k: v for k, v in (c.motion or {}).items() if k != prop}
                else:
                    c.motion = {}
                touched.append(c.id)

            elif kind == "caption_words":
                _t, c = _must_find_unlocked(nxt, _cid(op), "caption_words")
                if _t.type != "text":
                    raise E.err("SCHEMA", "caption_words needs a text-track clip",
                                location={"clip_id": c.id})
                raw = op.words if hasattr(op, "words") else op.get("words", [])
                if not isinstance(raw, list) or not raw:
                    raise E.err("SCHEMA", "caption_words needs a non-empty words list",
                                location={"clip_id": c.id})
                mode = op.mode if hasattr(op, "mode") else op.get("mode", "replace")
                if mode not in ("append", "replace"):
                    raise E.err("SCHEMA", "caption_words mode must be append|replace",
                                location={"clip_id": c.id})
                words = _validate_words(raw, c.id)
                c.words = words if mode == "replace" else sorted(
                    (c.words or []) + words, key=lambda w: w["start_ms"])
                touched.append(c.id)

            elif kind == "set_channels":
                _t, c = _must_find_unlocked(nxt, _cid(op), "set_channels")
                layout = op.layout if hasattr(op, "layout") else op.get("layout", "stereo")
                if layout not in ("stereo", "mono", "swap", "invert_left", "invert_right"):
                    raise E.err("SCHEMA",
                                "layout must be stereo|mono|swap|invert_left|invert_right",
                                location={"clip_id": c.id})
                c.audio_layout = layout
                touched.append(c.id)

            elif kind == "set_audio_space":
                _t, c = _must_find_unlocked(nxt, _cid(op), "set_audio_space")
                echo = float(op.echo if hasattr(op, "echo") else op.get("echo", 0.0))
                rev = float(op.reverb if hasattr(op, "reverb") else op.get("reverb", 0.0))
                room = float(op.room if hasattr(op, "room") else op.get("room", 0.0))
                damp = float(op.damping if hasattr(op, "damping") else op.get("damping", 0.0))
                dly = float(op.delay_ms if hasattr(op, "delay_ms") else op.get("delay_ms", 180.0))
                if not 0.0 <= echo <= 1.0:
                    raise E.err("SCHEMA", f"echo {echo} out of range [0, 1]",
                                location={"clip_id": c.id})
                if not 0.0 <= rev <= 1.0:
                    raise E.err("SCHEMA", f"reverb {rev} out of range [0, 1]",
                                location={"clip_id": c.id})
                if not 0.0 <= room <= 1.0:
                    raise E.err("SCHEMA", f"room {room} out of range [0, 1]",
                                location={"clip_id": c.id})
                if not 0.0 <= damp <= 1.0:
                    raise E.err("SCHEMA", f"damping {damp} out of range [0, 1]",
                                location={"clip_id": c.id})
                if not 20.0 <= dly <= 500.0:
                    raise E.err("SCHEMA", f"delay_ms {dly} out of range [20, 500]",
                                location={"clip_id": c.id})
                c.audio_space = {"echo": echo, "reverb": rev, "room": room,
                                 "damping": damp, "delay_ms": dly}
                touched.append(c.id)

            elif kind == "mount_sequence":
                tid = op.track_id if hasattr(op, "track_id") else op["track_id"]
                track = _ensure_unlocked(nxt, tid, "mount_sequence")
                if track.type != "video":
                    raise E.err("UNSUPPORTED", "mount_sequence is video-track only in Batch B",
                                location={"track_id": tid},
                                suggestions=[{"hint": "mount on V1; overlay mounts are P3"}])
                target = op.project_id if hasattr(op, "project_id") else op["project_id"]
                if not target or target == nxt.project_id:
                    raise E.err("SCHEMA", "mount_sequence needs another existing project id",
                                location={"sequence_id": target or ""},
                                suggestions=[{"hint": "project_create first, then mount its id"}])
                dur = int(op.duration_frames if hasattr(op, "duration_frames") else op.get("duration_frames", 0))
                if dur <= 0:
                    raise E.err("SCHEMA", "mount_sequence duration_frames must be > 0",
                                location={"sequence_id": target})
                at = op.at_frame if hasattr(op, "at_frame") else op.get("at_frame")
                if at is None:
                    at = max([c.start_frame + c.duration_frames for c in track.clips], default=0)
                else:
                    tol = _snap_tol(op)
                    if tol > 0:
                        fixed, to = _snap_frame(nxt, track.id, int(at), tol)
                        if fixed != int(at):
                            snapped.append({"op": "mount_sequence", "requested": int(at),
                                            "applied": fixed, "snapped_to": to})
                        at = fixed
                src_in = int(op.src_in if hasattr(op, "src_in") else op.get("src_in", 0))
                if src_in < 0:
                    raise E.err("SCHEMA", "mount_sequence src_in must be >= 0",
                                location={"sequence_id": target})
                clip = Clip(
                    id=_new_id("clip"),
                    asset_id="",
                    track_id=track.id,
                    sequence_id=target,
                    src_in=src_in,
                    src_out=src_in + dur,
                    start_frame=int(at),
                    duration_frames=dur,
                )
                track.clips.append(clip)
                touched.append(clip.id)

            elif kind == "add_vcm_clip":
                tid = op.track_id if hasattr(op, "track_id") else op["track_id"]
                track = _ensure_unlocked(nxt, tid, "add_vcm_clip")
                if track.type not in ("video", "overlay"):
                    raise E.err(
                        "UNSUPPORTED",
                        "add_vcm_clip needs a video or overlay track",
                        location={"track_id": track.id},
                        details={"track_type": track.type},
                        suggestions=[{"hint": "put the module clip on V1/V2; "
                                              "audio-only modules are not supported yet"}],
                    )
                module_id = str(op.module_id if hasattr(op, "module_id")
                                else op.get("module_id", "") or "").strip()
                module_hash = str(op.module_hash if hasattr(op, "module_hash")
                                  else op.get("module_hash", "") or "").strip()
                entrypoint = str(op.entrypoint if hasattr(op, "entrypoint")
                                 else op.get("entrypoint", "scene") or "scene").strip()
                for fname, fval in (("module_id", module_id),
                                    ("module_hash", module_hash),
                                    ("entrypoint", entrypoint)):
                    if not fval:
                        raise E.err(
                            "SCHEMA",
                            f"add_vcm_clip needs a non-empty {fname}",
                            location={"track_id": track.id},
                            suggestions=[{"hint": "build/register the module locally first, "
                                                  "then pass its id, hash and entrypoint"}],
                        )
                dur = int(op.duration_frames if hasattr(op, "duration_frames")
                          else op.get("duration_frames", 0))
                if dur <= 0:
                    raise E.err("SCHEMA", "add_vcm_clip duration_frames must be > 0",
                                location={"track_id": track.id},
                                suggestions=[{"op": "add_vcm_clip", "duration_frames": 120}])
                src_in = int(op.src_in if hasattr(op, "src_in") else op.get("src_in", 0) or 0)
                if src_in < 0:
                    raise E.err("SCHEMA", "add_vcm_clip src_in must be >= 0",
                                location={"track_id": track.id},
                                suggestions=[{"src_in": 0}])
                props = op.props if hasattr(op, "props") else op.get("props", {})
                if not isinstance(props, dict):
                    raise E.err("SCHEMA", "add_vcm_clip props must be an object",
                                location={"track_id": track.id},
                                suggestions=[{"props": {"title": "text"}}])
                raw_bindings = op.bindings if hasattr(op, "bindings") else op.get("bindings", {})
                bindings = _vcm_bindings(raw_bindings, track.id)
                requested_at = op.at_frame if hasattr(op, "at_frame") else op.get("at_frame")
                at = requested_at
                if at is None:
                    at = max([c.start_frame + c.duration_frames for c in track.clips], default=0)
                if int(at) < 0:
                    raise E.err("SCHEMA", "add_vcm_clip at_frame must be >= 0",
                                location={"track_id": track.id},
                                suggestions=[{"at_frame": 0}])
                if requested_at is not None:
                    tol = _snap_tol(op)
                    if tol > 0:
                        fixed, to = _snap_frame(nxt, track.id, int(at), tol)
                        if fixed != int(at):
                            snapped.append({"op": "add_vcm_clip", "requested": int(at),
                                            "applied": fixed, "snapped_to": to})
                        at = fixed
                clip = Clip(
                    id=_new_id("clip"),
                    asset_id="",
                    track_id=track.id,
                    src_in=src_in,
                    src_out=src_in + dur,
                    start_frame=int(at),
                    duration_frames=dur,
                    vcm=VcmRef(module_id=module_id, module_hash=module_hash,
                               entrypoint=entrypoint, props=dict(props),
                               bindings=bindings),
                )
                track.clips.append(clip)
                # same policy as insert_clip: reject same-track overlap on video
                # (audio/text/overlay stacking is allowed by _check_no_overlap)
                _check_no_overlap(track, _group_of(nxt))
                touched.append(clip.id)

            elif kind == "set_vcm_props":
                _t, c = _must_find_unlocked(nxt, _cid(op), "set_vcm_props")
                vcm = _require_vcm(c, "set_vcm_props")
                props = op.props if hasattr(op, "props") else op.get("props")
                if not isinstance(props, dict):
                    raise E.err("SCHEMA", "set_vcm_props props must be an object",
                                location={"clip_id": c.id},
                                suggestions=[{"props": {"title": "text"}}])
                mode = op.mode if hasattr(op, "mode") else op.get("mode", "merge")
                if mode not in ("merge", "replace"):
                    raise E.err("SCHEMA", "set_vcm_props mode must be merge|replace",
                                location={"clip_id": c.id},
                                suggestions=[{"mode": "merge"}])
                if mode == "replace":
                    vcm.props = dict(props)
                else:
                    merged = dict(vcm.props or {})
                    for k, v in props.items():
                        if v is None:
                            merged.pop(k, None)  # None deletes a key (master §35)
                        else:
                            merged[k] = v  # shallow: nested objects replaced whole
                    vcm.props = merged
                touched.append(c.id)

            elif kind == "set_vcm_binding":
                _t, c = _must_find_unlocked(nxt, _cid(op), "set_vcm_binding")
                vcm = _require_vcm(c, "set_vcm_binding")
                port = str(op.port if hasattr(op, "port") else op.get("port", "") or "").strip()
                if not port:
                    raise E.err("SCHEMA", "set_vcm_binding port must be non-empty",
                                location={"clip_id": c.id},
                                suggestions=[{"hint": "use an input port declared by "
                                                      "the module entrypoint"}])
                aid = op.asset_id if hasattr(op, "asset_id") else op.get("asset_id", "")
                if not isinstance(aid, str):
                    raise E.err("SCHEMA", "set_vcm_binding asset_id must be a string",
                                location={"clip_id": c.id, "port": port},
                                suggestions=[{"asset_id": ""}])
                bindings = dict(vcm.bindings or {})
                if aid == "":
                    bindings.pop(port, None)
                else:
                    bindings[port] = aid
                vcm.bindings = bindings
                touched.append(c.id)

            elif kind == "set_vcm_module":
                _t, c = _must_find_unlocked(nxt, _cid(op), "set_vcm_module")
                vcm = _require_vcm(c, "set_vcm_module")
                module_id = str(op.module_id if hasattr(op, "module_id")
                                else op.get("module_id", "") or "").strip()
                module_hash = str(op.module_hash if hasattr(op, "module_hash")
                                  else op.get("module_hash", "") or "").strip()
                entrypoint = str(op.entrypoint if hasattr(op, "entrypoint")
                                 else op.get("entrypoint", "scene") or "scene").strip()
                for fname, fval in (("module_id", module_id),
                                    ("module_hash", module_hash),
                                    ("entrypoint", entrypoint)):
                    if not fval:
                        raise E.err("SCHEMA", f"set_vcm_module needs a non-empty {fname}",
                                    location={"clip_id": c.id},
                                    suggestions=[{"op": "add_vcm_clip",
                                                  "hint": "create a new clip instead of "
                                                          "retargeting to an unnamed module"}])
                # timing (start/duration/src_in), props and bindings stay put
                vcm.module_id = module_id
                vcm.module_hash = module_hash
                vcm.entrypoint = entrypoint
                touched.append(c.id)

            elif kind == "multicam_group":
                ids = list(op.clip_ids if hasattr(op, "clip_ids") else op.get("clip_ids", []))
                if len(ids) < 2:
                    raise E.err("SCHEMA", "multicam_group needs at least 2 clips",
                                location={})
                found = [_must_find_unlocked(nxt, cid, "multicam_group") for cid in ids]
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
                gid = _new_id("mcam")
                nxt.multicam_groups.append({"id": gid, "clip_ids": list(ids)})
                order = {cid: i for i, cid in enumerate(ids)}
                first = min((c for _t, c in found),
                            key=lambda c: (c.start_frame, order.get(c.id, 0)))
                for _t, c in found:
                    c.enabled = (c.id == first.id)
                touched += [gid] + ids

            elif kind == "multicam_cut":
                gid = op.group_id if hasattr(op, "group_id") else op["group_id"]
                f = int(op.at_frame if hasattr(op, "at_frame") else op["at_frame"])
                angle = op.angle_clip_id if hasattr(op, "angle_clip_id") else op["angle_clip_id"]
                grp = next((g for g in nxt.multicam_groups if g.get("id") == gid), None)
                if grp is None:
                    raise E.err("NOT_FOUND", f"Multicam group {gid} not found",
                                location={"group_id": gid})
                members = list(grp.get("clip_ids", []) or [])
                if angle not in members:
                    raise E.err("SCHEMA", "multicam_cut angle must be a member of the group",
                                location={"group_id": gid, "angle_clip_id": angle})
                resolved = []
                for cid in members:
                    t, c = _must_find(nxt, cid)
                    _ensure_unlocked(nxt, t.id, "multicam_cut")
                    if not (c.start_frame < f < c.start_frame + c.duration_frames):
                        raise E.err("SCHEMA", "multicam_cut frame must lie strictly inside every angle",
                                    location={"group_id": gid, "clip_id": cid},
                                    details={"at_frame": f, "span": [c.start_frame,
                                                                     c.start_frame + c.duration_frames]},
                                    suggestions=[{"hint": "split_at each angle at this frame first"}])
                    resolved.append((t, c))
                left_ids, right_ids = [], []
                for t, c in resolved:
                    off = f - c.start_frame
                    right = c.model_copy(deep=True)
                    right.id = _new_id("clip")
                    right.start_frame = f
                    right.duration_frames = c.duration_frames - off
                    right.src_in = c.src_in + off
                    right.enabled = (c.id == angle)
                    c.duration_frames = off
                    c.src_out = c.src_in + off
                    t.clips.append(right)
                    left_ids.append(c.id)
                    right_ids.append(right.id)
                    touched += [c.id, right.id]
                grp["clip_ids"] = left_ids
                ngid = _new_id("mcam")
                nxt.multicam_groups.append({"id": ngid, "clip_ids": right_ids})
                touched += [f"multicam_cut:{gid}->{ngid}"]

            elif kind == "mask_track_add":
                track, c = _must_find_unlocked(nxt, _cid(op), "mask_track_add")
                if track.type not in ("video", "overlay"):
                    raise E.err("SCHEMA", "mask_track_add needs a video or overlay clip",
                                location={"clip_id": c.id, "track_id": track.id})
                shape = op.shape if hasattr(op, "shape") else op.get("shape", "rect")
                raw = list(op.keyframes if hasattr(op, "keyframes") else op.get("keyframes", []))
                params = {
                    "feather_px": op.feather_px if hasattr(op, "feather_px") else op.get("feather_px", 20.0),
                    "invert": op.invert if hasattr(op, "invert") else op.get("invert", False),
                    "effect": op.effect if hasattr(op, "effect") else op.get("effect", "darken"),
                    "value": op.value if hasattr(op, "value") else op.get("value", 0.5),
                }
                keys = _validate_mask_track(raw, shape, params, c.id)
                entry = {"id": _new_id("mask"), "shape": shape, "keyframes": keys,
                         **params}
                c.masks = list(c.masks or []) + [entry]
                touched.append(f"{c.id}:{entry['id']}")

            elif kind == "mask_track_clear":
                _t, c = _must_find_unlocked(nxt, _cid(op), "mask_track_clear")
                mid = op.mask_id if hasattr(op, "mask_id") else op.get("mask_id", "")
                if mid:
                    c.masks = [m for m in (c.masks or []) if m.get("id") != mid]
                else:
                    c.masks = []
                touched.append(c.id)

            elif kind == "set_caption_font":
                _t, c = _must_find_unlocked(nxt, _cid(op), "set_caption_font")
                if _t.type != "text":
                    raise E.err("SCHEMA", "set_caption_font needs a text-track clip",
                                location={"clip_id": c.id, "track_id": _t.id})
                fam = op.family if hasattr(op, "family") else op.get("family", "")
                fam = str(fam or "").strip()
                if len(fam) > 64 or any(ord(ch) < 32 for ch in fam):
                    raise E.err("SCHEMA", "font family must be 0..64 printable chars",
                                location={"clip_id": c.id})
                c.font_family = fam
                touched.append(c.id)

            elif kind == "jcut":
                vid = op.video_clip_id if hasattr(op, "video_clip_id") else op["video_clip_id"]
                aid_ = op.audio_clip_id if hasattr(op, "audio_clip_id") else op["audio_clip_id"]
                fv = int(op.at_video_frame if hasattr(op, "at_video_frame") else op["at_video_frame"])
                fa = int(op.at_audio_frame if hasattr(op, "at_audio_frame") else op["at_audio_frame"])
                vt, vc = _must_find_unlocked(nxt, vid, "jcut")
                at_, ac = _must_find_unlocked(nxt, aid_, "jcut")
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
                    right.id = _new_id("clip")
                    right.start_frame = _f
                    right.duration_frames = _c.duration_frames - off
                    right.src_in = _c.src_in + off
                    _c.duration_frames = off
                    _c.src_out = _c.src_in + off
                    if _c.id == vc.id:
                        vt.clips.append(right)
                    else:
                        at_.clips.append(right)
                    touched += [_c.id, right.id]
                offset = fa - fv
                kind_label = "cut_aligned" if offset == 0 else ("j_cut" if offset > 0 else "l_cut")
                touched.append(f"jcut:{kind_label}:{offset:+d}f")

            else:
                raise E.err("UNSUPPORTED", f"Unknown op {kind}", location={})

        group_of = _group_of(nxt)
        for t in nxt.tracks:
            _check_no_overlap(t, group_of)
            for c in t.clips:
                if c.duration_frames <= 0:
                    raise E.err("SCHEMA", "Clip has no duration", location={"clip_id": c.id})
                has_asset = bool(c.asset_id)
                has_seq = bool(getattr(c, "sequence_id", "") or "")
                has_vcm = getattr(c, "vcm", None) is not None
                if has_vcm and (has_asset or has_seq):
                    raise E.err(
                        "SCHEMA",
                        "VCM clips cannot also carry asset_id / sequence_id "
                        "(exactly one source per clip)",
                        location={"clip_id": c.id},
                        suggestions=[{"hint": "set asset_id/sequence_id to empty, or "
                                              "drop the vcm reference"}],
                    )
                if t.type == "video" and not has_vcm and has_asset == has_seq:
                    raise E.err("SCHEMA", "Video clips need exactly one of asset_id / sequence_id",
                                location={"clip_id": c.id})
                if has_seq and t.type != "video":
                    raise E.err("SCHEMA", "Sequence mounts live on video tracks only",
                                location={"clip_id": c.id, "track_id": t.id})

    except E.DomainError as _e:
        _loc = _e.payload.setdefault("location", {})
        _loc.setdefault("op_index", _op_ctx["index"])
        _loc.setdefault("op", _op_ctx["kind"])
        raise
    impact = {
        "touched": touched,
        "duration_frames": nxt.duration_frames(),
        "tracks": len(nxt.tracks),
        "asset_edits": asset_edits,
        "snapped": snapped,
    }
    return nxt, impact


_TRANSFORM_RANGES = {
    "scale": (0.1, 8.0), "scale_x": (0.1, 8.0), "scale_y": (0.1, 8.0),
    "rotation_deg": (-180.0, 180.0), "x": (-8192.0, 8192.0), "y": (-8192.0, 8192.0),
}
_TRANSFORM_BLENDS = ("normal", "screen", "multiply", "add", "darken", "lighten")


_MOTION_RANGES = {
    "scale": (0.1, 4.0), "x": (-8192.0, 8192.0), "y": (-8192.0, 8192.0),
    "gain": (-60.0, 24.0),
    # keyframed grade (video/overlay/image only): eq units, neutral is
    # brightness 0, contrast 1, saturation 1
    "brightness": (-1.0, 1.0), "contrast": (0.0, 2.0), "saturation": (0.0, 2.0),
}
_GRADE_PROPS = ("brightness", "contrast", "saturation")


def _validate_mask_track(raw: list, shape: str, params: dict, clip_id: str) -> list[dict]:
    """Tracked-mask keyframes: >=2 sorted unique frames, per-shape geometry.

    Unlike static masked_tone (which must sit fully inside the frame),
    tracked boxes may hang off-frame — subjects legitimately exit the shot.
    Size renders from the first keyframe; later resizes warn in QA.
    """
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
    clean = []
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


def _validate_speed_curve(raw: list, clip_id: str, dur_frames: int) -> list[dict]:
    """Ramp keyframes: >=2 sorted unique clip-local frames in [0, dur],
    rates in [0.25, 4]. Returns sorted [{frame, rate}]."""
    if not isinstance(raw, list) or len(raw) < 2:
        raise E.err("SCHEMA", "speed_curve needs at least 2 keyframes",
                    location={"clip_id": clip_id},
                    suggestions=[{"hint": "first + last rate is enough for a straight ramp"}])
    clean = []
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


def _validate_silence_ranges(raw: list, clip_id: str, dur_frames: int) -> list[tuple[int, int]]:
    """Silence spans (clip-local frames, half-open) -> sorted, merged pairs.

    Overlapping and touching spans merge; spans that partly hang off the clip
    clamp to [0, dur_frames). A backwards span, a span fully outside the clip,
    an empty list, or a set that would erase the whole clip is refused.
    """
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


def _validate_keyframes(raw: list, prop: str, clip_id: str) -> list[dict]:
    """Keyframes: sorted unique frames >= 0, values in property range,
    interp in {linear, hold, smooth}. Opacity is fade-based: 0/1 endpoints
    only, because fades are the only exact alpha primitive in M1."""
    if not raw:
        raise E.err("SCHEMA", "motion needs at least one keyframe",
                    location={"clip_id": clip_id, "property": prop})
    clean = []
    for i, k in enumerate(raw):
        if isinstance(k, dict):
            fr, val, interp = k.get("frame"), k.get("value"), k.get("interp", "linear")
        else:
            fr, val, interp = k.frame, k.value, k.interp
        try:
            fr = int(fr)
            val = float(val)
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
            lo, hi = _MOTION_RANGES[prop]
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


def _validate_transform(t: dict, clip_id: str) -> None:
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
            t["tonemap"] = False  # explicit off, consistent with deinterlace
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
            t.pop("hdr", None)  # explicit off clears the flag
        elif t.get("tonemap"):
            raise E.err("SCHEMA", "transform.hdr=passthrough conflicts with tonemap "
                                  "(pick HDR delivery or SDR tonemap, not both)",
                        location={"clip_id": clip_id})
    for k, (lo, hi) in _TRANSFORM_RANGES.items():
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


def _validate_words(raw: list, clip_id: str) -> list[dict]:
    """Manual karaoke timings: non-empty text, ordered, non-overlapping.
    The backend never invents word boundaries."""
    if not isinstance(raw, list) or not raw:
        raise E.err("SCHEMA", "caption_words needs a non-empty words list",
                    location={"clip_id": clip_id})
    clean = []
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


def _cid(op, key: str = "clip_id") -> str:
    return op.__getattribute__(key) if hasattr(op, key) else op[key]


def _require_vcm(clip: Clip, op_name: str) -> VcmRef:
    """Return the clip's VCM reference or fail with a fixable schema error."""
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


def _vcm_bindings(raw, track_id: str) -> dict[str, str]:
    """Validate port -> asset_id bindings; empty asset ids are not stored."""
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


def _purge_clip_from_groups(nxt: Project, clip_id: str) -> None:
    """Drop a removed clip from multicam groups; dissolve groups below 2."""
    kept = []
    for g in nxt.multicam_groups or []:
        ids = [cid for cid in (g.get("clip_ids", []) or []) if cid != clip_id]
        if len(ids) >= 2:
            kept.append({"id": g.get("id", ""), "clip_ids": ids})
    nxt.multicam_groups = kept


def _snap_tol(op) -> int:
    """Snap tolerance in frames (0 = off, clamped to 0..120)."""
    try:
        v = op.snap_frames if hasattr(op, "snap_frames") else (op.get("snap_frames", 0) or 0)
    except Exception:  # noqa: BLE001
        return 0
    try:
        return max(0, min(120, int(v)))
    except (TypeError, ValueError):
        return 0


def _snap_frame(nxt: Project, track_id: str, frame: int, tol: int,
                exclude_clip_id: str = "") -> tuple[int, str]:
    """Snap `frame` to the nearest edge/marker within `tol` frames.

    Candidates: 0, clip start/end edges on the same track (excluding the
    moving clip itself), and project markers. Returns (frame, description).
    Pure helper — never mutates.
    """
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


def _must_find(project: Project, clip_id: str):
    try:
        return project.find_clip(clip_id)
    except KeyError:
        raise E.err("NOT_FOUND", f"Clip {clip_id} not found", location={"clip_id": clip_id})


def _ensure_unlocked(nxt: Project, track_id: str, op_name: str) -> Track:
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


def _must_find_unlocked(nxt: Project, clip_id: str, op_name: str):
    track, clip = _must_find(nxt, clip_id)
    _ensure_unlocked(nxt, track.id, op_name)
    return track, clip

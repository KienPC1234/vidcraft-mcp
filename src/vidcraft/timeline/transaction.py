"""Atomic timeline transaction: all-or-nothing patch + dry-run + diff (master §7.3)."""
from __future__ import annotations

import uuid

from vidcraft.domain import errors as E
from vidcraft.domain.models import Clip, Project, Track, Transition


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _check_no_overlap(track: Track) -> None:
    spans = sorted(
        [(c.start_frame, c.start_frame + c.duration_frames, c.id) for c in track.clips if c.enabled],
    )
    for (s1, e1, i1), (s2, e2, _i2) in zip(spans, spans[1:]):
        if s2 < e1:
            raise E.err(
                "OVERLAP",
                f"Clips overlap on track {track.id}",
                message_vi=f"Clip chồng lấn trên track {track.id}",
                location={"track_id": track.id, "clip_id": i1},
                details={"span_a": [s1, e1], "span_b": [s2, e2]},
                suggestions=[{"op": "move_clip", "hint": "move second clip to end frame"}],
            )


def apply_ops(project: Project, ops: list) -> tuple[Project, dict]:
    """Apply ops on a clone. Returns (new_project, impact). Raises DomainError."""
    nxt: Project = project.model_copy(deep=True)
    touched: list[str] = []

    for op in ops:
        kind = op.op if isinstance(op, object) and hasattr(op, "op") else op.get("op")

        if kind == "insert_clip":
            try:
                track = nxt.track(op.track_id if hasattr(op, "track_id") else op["track_id"])
            except KeyError:
                raise E.err("NOT_FOUND", f"Track {op} not found", location={})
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
            clip = Clip(
                id=_new_id("clip"),
                asset_id=asset_id,
                track_id=track.id,
                src_in=int(getattr(op, "src_in", 0) or 0),
                src_out=int(getattr(op, "src_in", 0) or 0) + int(dur),
                start_frame=int(at),
                duration_frames=int(dur),
                text=getattr(op, "text", "") or "",
                style_id=getattr(op, "style_id", "") or "",
            )
            track.clips.append(clip)
            touched.append(clip.id)

        elif kind == "remove_clip":
            _t, c = _must_find(nxt, _cid(op))
            t2, _ = _must_find(nxt, _cid(op))
            t2.clips = [x for x in t2.clips if x.id != c.id]
            nxt.transitions = [
                t
                for t in nxt.transitions
                if t.left_clip_id != c.id and t.right_clip_id != c.id
            ]
            touched.append(c.id)

        elif kind == "split_at":
            _t, c = _must_find(nxt, _cid(op, "clip_id"))
            at = int(op.at_frame if hasattr(op, "at_frame") else op["at_frame"])
            if not (c.start_frame < at < c.start_frame + c.duration_frames):
                raise E.err(
                    "SCHEMA",
                    "split point outside clip",
                    message_vi="Điểm split nằm ngoài clip",
                    location={"clip_id": c.id},
                    details={"at_frame": at, "span": [c.start_frame, c.start_frame + c.duration_frames]},
                )
            offset = at - c.start_frame
            right = c.model_copy(deep=True)
            right.id = _new_id("clip")
            right.start_frame = at
            right.duration_frames = c.duration_frames - offset
            right.src_in = c.src_in + offset
            c.duration_frames = offset
            c.src_out = c.src_in + offset
            _t.clips.append(right)
            touched += [c.id, right.id]

        elif kind == "trim":
            _t, c = _must_find(nxt, _cid(op))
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
            _t, c = _must_find(nxt, _cid(op))
            to_track = op.to_track_id if hasattr(op, "to_track_id") else op.get("to_track_id")
            to_frame = op.to_frame if hasattr(op, "to_frame") else op.get("to_frame")
            if to_track:
                _t.clips = [x for x in _t.clips if x.id != c.id]
                dest = nxt.track(to_track)
                c.track_id = dest.id
                dest.clips.append(c)
            if to_frame is not None:
                c.start_frame = int(to_frame)
            touched.append(c.id)

        elif kind == "set_gain":
            _t, c = _must_find(nxt, _cid(op))
            g = float(op.gain_db if hasattr(op, "gain_db") else op["gain_db"])
            if not -60 <= g <= 24:
                raise E.err("SCHEMA", "gain_db out of range [-60,24]", location={"clip_id": c.id})
            c.gain_db = g
            touched.append(c.id)

        elif kind == "set_effect":
            _t, c = _must_find(nxt, _cid(op))
            eid = op.effect_id if hasattr(op, "effect_id") else op["effect_id"]
            params = op.params if hasattr(op, "params") else op.get("params", {})
            c.effects = [e for e in c.effects if e.id != eid]
            from vidcraft.domain.models import EffectInstance

            c.effects.append(EffectInstance(id=eid, params=dict(params or {})))
            touched.append(c.id)

        elif kind == "remove_effect":
            _t, c = _must_find(nxt, _cid(op))
            eid = op.effect_id if hasattr(op, "effect_id") else op["effect_id"]
            c.effects = [e for e in c.effects if e.id != eid]
            touched.append(c.id)

        elif kind == "set_transition":
            left_id = op.left_clip_id if hasattr(op, "left_clip_id") else op["left_clip_id"]
            right_id = op.right_clip_id if hasattr(op, "right_clip_id") else op["right_clip_id"]
            eid = op.effect_id if hasattr(op, "effect_id") else op.get("effect_id", "transition.crossfade")
            dur = int(op.duration_frames if hasattr(op, "duration_frames") else op.get("duration_frames", 12))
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

        else:
            raise E.err("UNSUPPORTED", f"Unknown op {kind}", location={})

    for t in nxt.tracks:
        _check_no_overlap(t)
        for c in t.clips:
            if c.duration_frames <= 0:
                raise E.err("SCHEMA", "Clip has no duration", location={"clip_id": c.id})

    impact = {
        "touched": touched,
        "duration_frames": nxt.duration_frames(),
        "tracks": len(nxt.tracks),
    }
    return nxt, impact


def _cid(op, key: str = "clip_id") -> str:
    return op.__getattribute__(key) if hasattr(op, key) else op[key]


def _must_find(project: Project, clip_id: str):
    try:
        return project.find_clip(clip_id)
    except KeyError:
        raise E.err("NOT_FOUND", f"Clip {clip_id} not found", location={"clip_id": clip_id})

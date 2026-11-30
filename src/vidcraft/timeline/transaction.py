"""Atomic timeline transaction: all-or-nothing patch + dry-run + diff (master §7.3)."""
from __future__ import annotations

import uuid

from vidcraft.domain import errors as E
from vidcraft.domain.image_edits import validate_image_ops
from vidcraft.domain.models import Clip, Project, Track, Transition


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _check_no_overlap(track: Track) -> None:
    if track.type == "audio":
        return  # audio clips overlap by design; mixed on one bus (v3.4 §11.1)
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
    asset_edits: list[dict] = []  # image_adjust stacks, persisted to manifest on commit

    for op in ops:
        kind = op.op if isinstance(op, object) and hasattr(op, "op") else op.get("op")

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
            _t, c = _must_find_unlocked(nxt, _cid(op), "remove_clip")
            _t.clips = [x for x in _t.clips if x.id != c.id]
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
            _validate_transform(dict(t), c.id)
            c.transform = {**c.transform, **dict(t)}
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
        "asset_edits": asset_edits,
    }
    return nxt, impact


_TRANSFORM_RANGES = {
    "scale": (0.1, 8.0), "scale_x": (0.1, 8.0), "scale_y": (0.1, 8.0),
    "rotation_deg": (-180.0, 180.0), "x": (-8192.0, 8192.0), "y": (-8192.0, 8192.0),
}


def _validate_transform(t: dict, clip_id: str) -> None:
    allowed = {"mode", "x", "y", "scale", "scale_x", "scale_y", "rotation_deg", "flip"}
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


def _cid(op, key: str = "clip_id") -> str:
    return op.__getattribute__(key) if hasattr(op, key) else op[key]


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

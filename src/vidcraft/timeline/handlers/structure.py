"""Structure/project-level ops: locks, tracks, mounts, VCM, multicam handled in edit."""
from __future__ import annotations

import json
from typing import Literal

from vidcraft.domain import errors as E
from vidcraft.domain.models import Clip, Track, VcmRef

from .context import (
    OpCtx,
    cid,
    create_clip_id,
    ensure_unlocked,
    must_find_unlocked,
    new_id,
    op_get,
    require_vcm,
    snap_frame,
    snap_tol,
    vcm_bindings,
)
from vidcraft.timeline.invariants import check_no_overlap, group_of

MAX_VCM_PROPS_BYTES = 512 * 1024


def _check_vcm_props_size(props: dict, location: dict[str, str]) -> None:
    try:
        size = len(json.dumps(props, ensure_ascii=False, allow_nan=False).encode("utf-8"))
    except (TypeError, ValueError) as exc:
        raise E.err(
            "SCHEMA",
            f"VCM props must be JSON-serializable: {exc}",
            location=location,
        ) from None
    if size > MAX_VCM_PROPS_BYTES:
        raise E.err(
            "SCHEMA",
            "VCM props payload exceeds 512 KiB limit",
            location=location,
            details={"size_bytes": size, "limit_bytes": MAX_VCM_PROPS_BYTES},
        )


def handle_set_lock(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    tid = op_get(op, "track_id")
    try:
        track = nxt.track(tid)
    except KeyError:
        raise E.err("NOT_FOUND", f"Track {tid} not found",
                    location={"track_id": tid})
    track.locked = bool(op_get(op, "locked"))
    ctx.touched.append(tid)


def handle_add_track(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    tid = op_get(op, "track_id")
    ttype = op_get(op, "type")
    if ttype not in ("video", "overlay", "audio", "text", "adjustment"):
        raise E.err("SCHEMA", f"Unknown track type '{ttype}'",
                    location={"track_id": tid})
    try:
        nxt.track(tid)
        raise E.err("SCHEMA", f"Track {tid} already exists",
                    location={"track_id": tid})
    except KeyError:
        pass
    nxt.tracks.append(Track(  # type: ignore[arg-type]
        id=tid, type=ttype,
        template_instance_id=str(op_get(op, "template_instance_id", "") or ""),
        template_role=str(op_get(op, "template_role", "") or ""),
    ))
    ctx.touched.append(tid)


def handle_remove_track(ctx: OpCtx, op) -> None:
    track = ensure_unlocked(ctx.nxt, op_get(op, "track_id"), "remove_track")
    duck = ctx.nxt.audio_duck
    if track.clips or track.id == duck.get("voice_track") or track.id in (duck.get("music_tracks") or []):
        raise E.err("POLICY", "Remove clips and ducking references before removing this track",
                    location={"track_id": track.id})
    ctx.nxt.tracks.remove(track)
    ctx.touched.append(track.id)


def handle_move_track(ctx: OpCtx, op) -> None:
    track = ensure_unlocked(ctx.nxt, op_get(op, "track_id"), "move_track")
    anchor = ensure_unlocked(ctx.nxt, op_get(op, "before_track_id"), "move_track")
    if track.type not in ("overlay", "adjustment") or track.type != anchor.type:
        raise E.err("SCHEMA", "Reorder two tracks of the same overlay or adjustment type",
                    location={"track_id": track.id, "before_track_id": anchor.id})
    if track.id != anchor.id:
        ctx.nxt.tracks.remove(track)
        ctx.nxt.tracks.insert(ctx.nxt.tracks.index(anchor), track)
    ctx.touched.append(track.id)


def handle_set_track_mute(ctx: OpCtx, op) -> None:
    track = ensure_unlocked(ctx.nxt, op_get(op, "track_id"), "set_track_mute")
    if track.type not in ("audio", "overlay", "adjustment"):
        raise E.err("UNSUPPORTED", "Mute is available for audio, overlay and adjustment tracks",
                    location={"track_id": track.id})
    track.muted = op_get(op, "muted")
    ctx.touched.append(track.id)


def handle_mount_sequence(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    tid = op_get(op, "track_id")
    track = ensure_unlocked(nxt, tid, "mount_sequence")
    if track.type != "video":
        raise E.err("UNSUPPORTED", "mount_sequence is video-track only in Batch B",
                    location={"track_id": tid},
                    suggestions=[{"hint": "mount on V1; overlay mounts are P3"}])
    target = op_get(op, "project_id")
    if not target or target == nxt.project_id:
        raise E.err("SCHEMA", "mount_sequence needs another existing project id",
                    location={"sequence_id": target or ""},
                    suggestions=[{"hint": "project_create first, then mount its id"}])
    dur = int(op_get(op, "duration_frames", 0))
    if dur <= 0:
        raise E.err("SCHEMA", "mount_sequence duration_frames must be > 0",
                    location={"sequence_id": target})
    at = op_get(op, "at_frame")
    if at is None:
        at = max([c.start_frame + c.duration_frames for c in track.clips], default=0)
    else:
        tol = snap_tol(op)
        if tol > 0:
            fixed, to = snap_frame(nxt, track.id, int(at), tol)
            if fixed != int(at):
                ctx.snapped.append({"op": "mount_sequence", "requested": int(at),
                                    "applied": fixed, "snapped_to": to})
            at = fixed
    src_in = int(op_get(op, "src_in", 0))
    if src_in < 0:
        raise E.err("SCHEMA", "mount_sequence src_in must be >= 0",
                    location={"sequence_id": target})
    clip = Clip(
        id=new_id("clip"),
        asset_id="",
        track_id=track.id,
        sequence_id=target,
        src_in=src_in,
        src_out=src_in + dur,
        start_frame=int(at),
        duration_frames=dur,
    )
    track.clips.append(clip)
    ctx.touched.append(clip.id)


def handle_add_vcm_clip(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    tid = op_get(op, "track_id")
    track = ensure_unlocked(nxt, tid, "add_vcm_clip")
    if track.type not in ("video", "overlay"):
        raise E.err(
            "UNSUPPORTED",
            "add_vcm_clip needs a video or overlay track",
            location={"track_id": track.id},
            details={"track_type": track.type},
            suggestions=[{"hint": "put the module clip on V1/V2; "
                                  "audio-only modules are not supported yet"}],
        )
    module_id = str(op_get(op, "module_id", "") or "").strip()
    module_hash = str(op_get(op, "module_hash", "") or "").strip()
    entrypoint = str(op_get(op, "entrypoint", "scene") or "scene").strip()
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
    dur = int(op_get(op, "duration_frames", 0))
    if dur <= 0:
        raise E.err("SCHEMA", "add_vcm_clip duration_frames must be > 0",
                    location={"track_id": track.id},
                    suggestions=[{"op": "add_vcm_clip", "duration_frames": 120}])
    src_in = int(op_get(op, "src_in", 0) or 0)
    if src_in < 0:
        raise E.err("SCHEMA", "add_vcm_clip src_in must be >= 0",
                    location={"track_id": track.id},
                    suggestions=[{"src_in": 0}])
    props = op_get(op, "props", {})
    if not isinstance(props, dict):
        raise E.err("SCHEMA", "add_vcm_clip props must be an object",
                    location={"track_id": track.id},
                    suggestions=[{"props": {"title": "text"}}])
    _check_vcm_props_size(props, {"track_id": track.id})
    backend_raw = str(op_get(op, "backend", "vcm") or "vcm").strip()
    if backend_raw not in ("vcm", "remotion"):
        raise E.err("SCHEMA", "add_vcm_clip backend must be vcm|remotion",
                    location={"track_id": track.id},
                    suggestions=[{"backend": "vcm"}])
    backend: Literal["vcm", "remotion"] = "remotion" if backend_raw == "remotion" else "vcm"
    raw_bindings = op_get(op, "bindings", {})
    bindings = vcm_bindings(raw_bindings, track.id)
    requested_at = op_get(op, "at_frame")
    at = requested_at
    if at is None:
        at = max([c.start_frame + c.duration_frames for c in track.clips], default=0)
    if int(at) < 0:
        raise E.err("SCHEMA", "add_vcm_clip at_frame must be >= 0",
                    location={"track_id": track.id},
                    suggestions=[{"at_frame": 0}])
    if requested_at is not None:
        tol = snap_tol(op)
        if tol > 0:
            fixed, to = snap_frame(nxt, track.id, int(at), tol)
            if fixed != int(at):
                ctx.snapped.append({"op": "add_vcm_clip", "requested": int(at),
                                    "applied": fixed, "snapped_to": to})
            at = fixed
    clip = Clip(
        id=create_clip_id(nxt, op, "clip"),
        asset_id="",
        track_id=track.id,
        src_in=src_in,
        src_out=src_in + dur,
        start_frame=int(at),
        duration_frames=dur,
        vcm=VcmRef(module_id=module_id, module_hash=module_hash,
                   entrypoint=entrypoint, backend=backend,
                   props=dict(props), bindings=bindings),
    )
    track.clips.append(clip)
    check_no_overlap(track, group_of(nxt))
    ctx.touched.append(clip.id)


def handle_set_vcm_props(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    _t, c = must_find_unlocked(nxt, cid(op), "set_vcm_props")
    vcm = require_vcm(c, "set_vcm_props")
    props = op_get(op, "props")
    if not isinstance(props, dict):
        raise E.err("SCHEMA", "set_vcm_props props must be an object",
                    location={"clip_id": c.id},
                    suggestions=[{"props": {"title": "text"}}])
    _check_vcm_props_size(props, {"clip_id": c.id})
    mode = op_get(op, "mode", "merge")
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
                merged.pop(k, None)
            else:
                merged[k] = v
        _check_vcm_props_size(merged, {"clip_id": c.id})
        vcm.props = merged
    ctx.touched.append(c.id)


def handle_set_vcm_binding(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    _t, c = must_find_unlocked(nxt, cid(op), "set_vcm_binding")
    vcm = require_vcm(c, "set_vcm_binding")
    port = str(op_get(op, "port", "") or "").strip()
    if not port:
        raise E.err("SCHEMA", "set_vcm_binding port must be non-empty",
                    location={"clip_id": c.id},
                    suggestions=[{"hint": "use an input port declared by "
                                          "the module entrypoint"}])
    aid = op_get(op, "asset_id", "")
    if not isinstance(aid, str):
        raise E.err("SCHEMA", "set_vcm_binding asset_id must be a string",
                    location={"clip_id": c.id, "port": port},
                    suggestions=[{"asset_id": ""}])
    # Typed gate: the pair must form a valid MediaBinding (extra=forbid).
    from pydantic import ValidationError as _VE

    from vidcraft.domain.models import MediaBinding as _MB
    try:
        _MB.model_validate({"port": port, "asset_id": aid})
    except _VE as ve:
        raise E.err("SCHEMA",
                    f"set_vcm_binding invalid: {ve.errors(include_url=False)[0]['msg']}",
                    location={"clip_id": c.id, "port": port,
                              "field": "bindings.<port>"},
                    details={"violations": ve.errors(include_url=False)[:3]})
    bindings = dict(vcm.bindings or {})
    if aid == "":
        bindings.pop(port, None)
    else:
        bindings[port] = aid
    vcm.bindings = bindings
    ctx.touched.append(c.id)


def handle_set_vcm_module(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    _t, c = must_find_unlocked(nxt, cid(op), "set_vcm_module")
    vcm = require_vcm(c, "set_vcm_module")
    module_id = str(op_get(op, "module_id", "") or "").strip()
    module_hash = str(op_get(op, "module_hash", "") or "").strip()
    entrypoint = str(op_get(op, "entrypoint", "scene") or "scene").strip()
    backend_raw = op_get(op, "backend", None)
    if backend_raw is not None:
        backend_raw = str(backend_raw).strip()
        if backend_raw not in ("vcm", "remotion"):
            raise E.err("SCHEMA", "set_vcm_module backend must be vcm|remotion",
                        location={"clip_id": c.id}, suggestions=[{"backend": "vcm"}])
    for fname, fval in (("module_id", module_id),
                        ("module_hash", module_hash),
                        ("entrypoint", entrypoint)):
        if not fval:
            raise E.err("SCHEMA", f"set_vcm_module needs a non-empty {fname}",
                        location={"clip_id": c.id},
                        suggestions=[{"op": "add_vcm_clip",
                                      "hint": "create a new clip instead of "
                                              "retargeting to an unnamed module"}])
    vcm.module_id = module_id
    vcm.module_hash = module_hash
    vcm.entrypoint = entrypoint
    if backend_raw is not None:
        vcm.backend = "remotion" if backend_raw == "remotion" else "vcm"
    ctx.touched.append(c.id)


def handle_set_template_meta(ctx: OpCtx, op) -> None:
    """Project-level template provenance and brand-kit tokens (additive, P04)."""
    nxt = ctx.nxt
    tid = str(op_get(op, "template_id", "") or "")
    if tid:
        nxt.template_id = tid
        nxt.template_version = str(op_get(op, "template_version", "") or "")
        inst = str(op_get(op, "template_instance_id", "") or "")
        if inst:
            nxt.template_instance_id = inst
        nxt.template_aspect = str(op_get(op, "template_aspect", "") or "")
        params = op_get(op, "template_params", {})
        nxt.template_params = dict(params) if isinstance(params, dict) else {}
    brand_kit = op_get(op, "brand_kit", None)
    if brand_kit is not None:
        if not isinstance(brand_kit, dict):
            raise E.err("SCHEMA", "brand_kit must be an object",
                        location={"op": "set_template_meta"})
        nxt.brand_kit = dict(brand_kit)
    ctx.touched.append("template_meta")

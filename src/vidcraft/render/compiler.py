"""Compile Project -> RenderPlan. Pure function, no ffmpeg here.

The backend renders EXACTLY this plan (no second timeline walk), so there is
one place where editorial decisions become render decisions.

Batch B: nested sequences inline here (reference, no copy). The mounted
project's video/audio/overlay segments map into parent frames (parent timing
wins, one rounding per boundary). Nested text and nested transitions flatten
to cuts — qa.preflight warns so the flattening is never silent.
"""
from __future__ import annotations

import math
from fractions import Fraction
from typing import cast

from vidcraft.domain import timemap
from vidcraft.domain.models import Clip, Project
from vidcraft.domain.sequences import (
    MAX_SEQUENCE_DEPTH,
    nested_to_parent,
    parent_span_of_nested,
)
from vidcraft.render.ir import IRNode, NodeKind, RenderPlan


def _fps(p: Project) -> Fraction:
    return Fraction(p.timebase.fps_num, max(p.timebase.fps_den, 1))


def _remap_curve(curve: list, interp: str, cs: int, a: int, b: int,
                 ps: int, pe: int, pf: Fraction, nf: Fraction,
                 zero: Fraction) -> list[dict]:
    """Remap nested ramp keyframes into the parent node's frame space.

    Rates are unitless (unchanged); frames map through nested_to_parent with
    the repo's one-rounding-per-boundary rule. Edge rates are synthesized at
    the node bounds so a window holding a constant edge rate still ramps
    correctly instead of collapsing to speed=1."""
    from vidcraft.render import motion as _motion

    if not curve:
        return []
    keys = list(curve)
    ra = _motion.ramp_rate_at(keys, a - cs, interp)
    rb = _motion.ramp_rate_at(keys, b - cs, interp)
    out = [{"frame": 0, "rate": ra}]
    for k in keys:
        nfr = cs + int(k["frame"])
        if a < nfr < b:
            out.append({"frame": nested_to_parent(nfr, zero, pf, nf) - ps,
                        "rate": float(k["rate"])})
    out.append({"frame": pe - ps, "rate": rb})
    out.sort(key=lambda k: k["frame"])
    return out


def direct_audio_source_rate(clip: Clip, media: dict) -> Fraction | None:
    """Recognize a video source stamp without mistaking the legacy 30/1 default for audio."""
    if media.get("kind") != "video" or media.get("has_video") is False:
        return None
    rate = timemap.clip_src_rate(clip)
    try:
        probed = timemap.fraction_rate(media.get("fps_num"), media.get("fps_den"))
    except (TypeError, ValueError):
        return None
    return rate if rate == probed else None


def compile_project(p: Project, sequences: dict[str, Project] | None = None,
                    *, asset_meta: dict | None = None) -> RenderPlan:
    seqs = sequences or {}
    nodes: list[IRNode] = []
    overlays: list[IRNode] = []
    grades: list[IRNode] = []
    audio: list[IRNode] = []
    has_text = False
    vtrack = next((t for t in p.tracks if t.type == "video"), None)
    vclips = sorted([c for c in (vtrack.clips if vtrack else []) if c.enabled],
                    key=lambda c: c.start_frame)
    cursor = 0
    for c in vclips:
        if c.start_frame > cursor:  # gaps are valid entities (master §9.5)
            nodes.append(IRNode(
                id=f"gap_{cursor}_{c.start_frame}", kind="gap",
                params={"fill": "black"},
                start_frame=cursor, duration_frames=c.start_frame - cursor,
            ))
        if (getattr(c, "sequence_id", "") or ""):
            v, o, a = _inline_sequence(p, c, seqs, ancestry=(p.project_id,))
            nodes.extend(v)
            overlays.extend(o)
            audio.extend(a)
        else:
            nodes.append(_video_node(p, c))
        cursor = c.start_frame + c.duration_frames

    for t in p.tracks:
        if t.muted:
            continue
        if t.type == "overlay":
            for c in sorted([c for c in t.clips if c.enabled], key=lambda c: c.start_frame):
                ov_params: dict = {
                    "asset_id": c.asset_id,
                    "src_in": c.src_in, "speed": c.speed,
                    "speed_curve": [dict(k) for k in (c.speed_curve or [])],
                    "speed_interp": getattr(c, "speed_interp", "linear") or "linear",
                    "motion": dict(c.motion or {}),
                    "transform": dict(c.transform or {}),
                }
                matte_ref = getattr(c, "matte", None)
                if matte_ref is not None and getattr(matte_ref, "enabled", True):
                    ov_params["matte"] = matte_ref.model_dump(mode="json")
                overlays.append(IRNode(
                    id=c.id, kind="overlay",
                    params=ov_params,
                    start_frame=c.start_frame, duration_frames=c.duration_frames,
                ))
                if c.asset_id:
                    # Overlay video may carry sound: emit a bed node; the
                    # backend keeps it only when the manifest confirms a
                    # video asset with an audio stream (else picture-only,
                    # same as before — never a loud failure on images).
                    audio.append(IRNode(
                        id=f"{c.id}~audio", kind="audio",
                        params={"asset_id": c.asset_id, "gain_db": 0.0,
                                "speed": c.speed, "track_id": t.id,
                                "src_in": c.src_in,
                                "speed_curve": [dict(k) for k in (c.speed_curve or [])],
                                "speed_interp": getattr(c, "speed_interp", "linear") or "linear",
                                "motion": {}, "overlay_audio": True,
                                "fade_in_frames": 0, "fade_out_frames": 0},
                        start_frame=c.start_frame, duration_frames=c.duration_frames,
                    ))
        elif t.type == "adjustment":
            for c in sorted([c for c in t.clips if c.enabled], key=lambda c: c.start_frame):
                grades.append(IRNode(
                    id=c.id, kind="adjustment",
                    params={"effects": [e.model_dump() for e in c.effects],
                            "transform": dict(c.transform or {})},
                    start_frame=c.start_frame, duration_frames=c.duration_frames,
                ))
        elif t.type == "audio":
            for c in sorted([c for c in t.clips if c.enabled], key=lambda c: c.start_frame):
                source_rate = direct_audio_source_rate(c, (asset_meta or {}).get(c.asset_id, {}))
                seek = timemap.seek_for_node(c, _fps(p)) if source_rate is not None else {}
                audio.append(IRNode(
                    id=c.id, kind="audio",
                    params={"asset_id": c.asset_id, "gain_db": c.gain_db,
                            "speed": c.speed, "track_id": t.id,
                            "src_in": c.src_in,
                            "speed_curve": [dict(k) for k in (c.speed_curve or [])],
                            "speed_interp": getattr(c, "speed_interp", "linear") or "linear",
                            "motion": dict(c.motion or {}),
                            "eq": dict(c.eq or {}), "layout": c.audio_layout,
                            "audio_space": dict(c.audio_space or {}),
                            "audio_clean": dict(c.audio_clean or {}),
                            "fade_in_frames": c.fade_in_frames,
                            "fade_out_frames": c.fade_out_frames,
                            **seek},
                    start_frame=c.start_frame, duration_frames=c.duration_frames,
                ))
        elif t.type == "text":
            has_text = any(c.enabled and c.text.strip() for c in t.clips)

    # Opt-in audio crossfade: V1 video embedded audio is normally picture-only
    # (preflight warns AUDIO_OF_VIDEO_IGNORED). When a transition explicitly
    # opts into params.audio_crossfade, mix the embedded audio of its V1
    # endpoint clips so the backend can fade it across the video overlap.
    # Default timelines emit nothing new (byte-identical plans).
    from vidcraft.render.transitions import (
        applied_audio_crossfade_pairs,
        applied_audio_crossfade_track_links,
    )

    opted_pairs = applied_audio_crossfade_pairs(p)
    opted_ids = {cid for pair in opted_pairs for cid in pair}
    if opted_ids:
        for c in vclips:
            if c.id not in opted_ids or c.sequence_id or c.vcm is not None:
                continue
            if not c.asset_id:
                continue
            info = (asset_meta or {}).get(c.asset_id, {}) or {}
            if info.get("kind") != "video" or not info.get("has_audio"):
                continue
            if any(node.id in (c.id, f"{c.id}~audio") for node in audio):
                continue
            # Avoid doubling the same source audio when an explicit audio
            # clip already mixes the same asset/window (overlap check). Only
            # the overlapped timeline windows are removed from the embedded
            # bed; non-overlapped portions (and crossfade handles) stay.
            c_start = int(c.start_frame)
            c_end = c_start + int(c.duration_frames)
            overlaps: list[tuple[int, int]] = []
            for anode in audio:
                ap = anode.params or {}
                if ap.get("overlay_audio", False) or ap.get("asset_id") != c.asset_id:
                    continue
                if int(ap.get("src_in", 0) or 0) != int(c.src_in or 0):
                    continue
                a_start = int(anode.start_frame)
                a_end = a_start + int(anode.duration_frames)
                ov_start, ov_end = max(c_start, a_start), min(c_end, a_end)
                if ov_end > ov_start:
                    overlaps.append((ov_start, ov_end))
            merged: list[tuple[int, int]] = []
            for ov_start, ov_end in sorted(overlaps):
                if merged and ov_start <= merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], ov_end))
                else:
                    merged.append((ov_start, ov_end))
            pieces: list[tuple[int, int]] = []
            cursor = c_start
            for ov_start, ov_end in merged:
                if ov_start > cursor:
                    pieces.append((cursor, ov_start))
                cursor = max(cursor, ov_end)
            if cursor < c_end:
                pieces.append((cursor, c_end))
            for frag_idx, (frag_start, frag_end) in enumerate(pieces):
                delta = frag_start - c_start
                frag_dur = frag_end - frag_start
                frag_clip = c
                curve = [dict(k) for k in (c.speed_curve or [])]
                if curve and (delta or frag_dur != int(c.duration_frames)):
                    curve = _remap_curve(
                        curve, getattr(c, "speed_interp", "linear") or "linear",
                        0, delta, delta + frag_dur,
                        delta, delta + frag_dur,
                        Fraction(1, 1), Fraction(1, 1), Fraction(0, 1))
                src_in = int(c.src_in)
                if delta:
                    src_rate = timemap.clip_src_rate(c)
                    proj_rate = _fps(p)
                    if src_rate is not None:
                        consumed = timemap.consumed_src_frames(
                            delta, float(c.speed or 1.0), proj_rate, src_rate,
                            list(c.speed_curve or []),
                            getattr(c, "speed_interp", "linear") or "linear")
                        src_in += int(consumed)
                    else:
                        src_in += int(round(delta * float(c.speed or 1.0)))
                    frag_clip = c.model_copy(update={
                        "src_in": src_in,
                        "duration_frames": frag_dur,
                        "speed_curve": curve,
                    })
                motion = dict(c.motion or {})
                if delta and isinstance(motion.get("gain"), list):
                    gain = []
                    for key in motion["gain"]:
                        if isinstance(key, dict):
                            item = dict(key)
                            item["frame"] = int(item.get("frame", 0)) - delta
                            gain.append(item)
                    motion["gain"] = gain
                source_rate = direct_audio_source_rate(frag_clip, info)
                seek = (timemap.seek_for_node(frag_clip, _fps(p))
                        if source_rate is not None else {})
                node_id = (f"{c.id}~audio" if frag_idx == 0
                           else f"{c.id}~audio~{frag_idx + 1}")
                audio.append(IRNode(
                    id=node_id, kind="audio",
                    params={
                        "asset_id": c.asset_id, "gain_db": c.gain_db,
                        "speed": c.speed, "track_id": c.track_id,
                        "src_in": src_in,
                        "speed_curve": curve,
                        "speed_interp": getattr(c, "speed_interp", "linear") or "linear",
                        "motion": motion,
                        "eq": dict(c.eq or {}), "layout": c.audio_layout,
                        "audio_space": dict(c.audio_space or {}),
                        "audio_clean": dict(c.audio_clean or {}),
                        # Edge fades only apply where the fragment touches the
                        # original clip edge.
                        "fade_in_frames": (c.fade_in_frames if frag_start == c_start else 0),
                        "fade_out_frames": (c.fade_out_frames if frag_end == c_end else 0),
                        "source_clip_id": c.id,
                        **seek,
                    },
                    start_frame=frag_start, duration_frames=frag_dur,
                ))

    # Explicit audio-track opt-in: link clips only to the applied transitions
    # that explicitly list their track and whose side window they match. The
    # backend then crossfades only the audio tied to that transition span.
    audio_xfade_links = applied_audio_crossfade_track_links(p)
    if audio_xfade_links:
        vclip_by_id = {c.id: c for c in vclips}
        for anode in audio:
            ap = anode.params or {}
            if ap.get("overlay_audio"):
                continue
            tid = ap.get("track_id")
            node_window = (int(anode.start_frame), int(anode.duration_frames))
            matched: list[list[str]] = []
            for (left_id, right_id), tracks in audio_xfade_links.items():
                if tid not in tracks:
                    continue
                side_windows = []
                for cid in (left_id, right_id):
                    vc = vclip_by_id.get(cid)
                    if vc is not None:
                        side_windows.append((int(vc.start_frame), int(vc.duration_frames)))
                if node_window in side_windows:
                    matched.append([left_id, right_id])
            if matched:
                ap["audio_crossfade_linked"] = True
                ap["audio_crossfade_links"] = sorted(matched)

    return RenderPlan(
        revision=p.revision, width=p.canvas.width, height=p.canvas.height,
        fps_num=p.timebase.fps_num, fps_den=p.timebase.fps_den,
        nodes=nodes + overlays + grades + ([IRNode(id="captions", kind="text_ass")] if has_text else []),
        audio_nodes=audio,
    )


def _inline_sequence(parent: Project, mount: Clip,
                     seqs: dict[str, Project],
                     ancestry: tuple[str, ...]) -> tuple[list[IRNode], list[IRNode], list[IRNode]]:
    """Inline one mount clip into (video, overlay, audio) node lists.

    Raises RuntimeError on dangling refs, cycles, or depth overflow —
    qa.preflight blocks these first; this is the backstop, never a fallback.
    """
    sid = mount.sequence_id
    if sid not in seqs:
        raise RuntimeError(f"Dangling sequence mount {mount.id} -> {sid} (relink first)")
    if sid in ancestry:
        raise RuntimeError(f"Sequence cycle: {' -> '.join([*ancestry, sid])}")
    if len(ancestry) > MAX_SEQUENCE_DEPTH:
        raise RuntimeError(f"Sequence nesting deeper than {MAX_SEQUENCE_DEPTH}")
    nested = seqs[sid]
    pf, nf = _fps(parent), _fps(nested)
    need_nested = math.ceil(Fraction(mount.duration_frames) * nf / pf)
    lo, hi = mount.src_in, mount.src_in + need_nested
    zero = parent_span_of_nested(mount.start_frame, mount.src_in, pf, nf)

    video: list[IRNode] = []
    overlays: list[IRNode] = []
    audios: list[IRNode] = []
    nvtrack = next((t for t in nested.tracks if t.type == "video"), None)
    nclips = sorted([c for c in (nvtrack.clips if nvtrack else []) if c.enabled],
                    key=lambda c: c.start_frame)
    cursor = mount.start_frame
    for nc in nclips:
        if (getattr(nc, "sequence_id", "") or ""):
            a = max(nc.start_frame, lo)
            b = min(nc.start_frame + nc.duration_frames, hi)
            if b <= a:
                continue
            ps = nested_to_parent(a, zero, pf, nf)
            pe = nested_to_parent(b, zero, pf, nf)
            if pe <= ps:
                continue
            if ps > cursor:  # nested gap before the sub-mount window
                video.append(IRNode(id=f"gap_{mount.id}_{cursor}_{ps}", kind="gap",
                                    params={"fill": "black"},
                                    start_frame=cursor, duration_frames=ps - cursor))
            sub = Clip(id=f"{mount.id}~{nc.id}", asset_id="", track_id=mount.track_id,
                       sequence_id=nc.sequence_id,
                       src_in=nc.src_in + (a - nc.start_frame),
                       src_out=nc.src_in + (b - nc.start_frame),
                       start_frame=ps, duration_frames=pe - ps)
            v, o, au = _inline_sequence(nested, sub, seqs, (*ancestry, sid))
            video.extend(v)
            overlays.extend(o)
            audios.extend(au)
            cursor = pe
            continue
        a, b = max(nc.start_frame, lo), min(nc.start_frame + nc.duration_frames, hi)
        if b <= a:
            continue
        ps = nested_to_parent(a, zero, pf, nf)
        pe = nested_to_parent(b, zero, pf, nf)
        if pe <= ps:
            continue
        if ps > cursor:  # nested gap inside the mounted range
            video.append(IRNode(id=f"gap_{mount.id}_{cursor}_{ps}", kind="gap",
                                params={"fill": "black"},
                                start_frame=cursor, duration_frames=ps - cursor))
        if getattr(nc, "speed_curve", []) or []:
            curve = _remap_curve(nc.speed_curve,
                                 getattr(nc, "speed_interp", "linear") or "linear",
                                 nc.start_frame, a, b, ps, pe, pf, nf, zero)
        else:
            curve = []
        video.append(IRNode(
            id=f"{mount.id}~{nc.id}",
            kind="video",
            params={
                "asset_id": nc.asset_id,
                "src_in": nc.src_in + (a - nc.start_frame),
                "duration_frames": pe - ps,
                "speed": nc.speed,
                "speed_curve": curve,
                "speed_interp": getattr(nc, "speed_interp", "linear") or "linear",
                "effects": [e.model_dump() for e in nc.effects],
                "transform": dict(nc.transform or {}),
                "motion": dict(nc.motion or {}),
                "masks": [dict(m) for m in (nc.masks or [])],
            },
            start_frame=ps, duration_frames=pe - ps,
        ))
        cursor = pe
    end = mount.start_frame + mount.duration_frames
    if cursor < end:  # tail gap (nested shorter than the mounted window)
        video.append(IRNode(id=f"gap_{mount.id}_{cursor}_{end}", kind="gap",
                            params={"fill": "black"},
                            start_frame=cursor, duration_frames=end - cursor))

    overlays.extend(_inline_tracks(nested, "overlay", mount, pf, nf, zero, lo, hi, sid))
    overlays.extend(_inline_tracks(nested, "adjustment", mount, pf, nf, zero, lo, hi, sid))
    audios.extend(_inline_tracks(nested, "audio", mount, pf, nf, zero, lo, hi, sid))
    # Nested overlay video may carry sound: same bed-node rule as direct
    # overlays (backend keeps it only with manifest proof of audio).
    for t in nested.tracks:
        if t.type != "overlay" or t.muted:
            continue
        for c in sorted([c for c in t.clips if c.enabled], key=lambda c: c.start_frame):
            if not c.asset_id:
                continue
            a, b = max(c.start_frame, lo), min(c.start_frame + c.duration_frames, hi)
            if b <= a:
                continue
            ps = nested_to_parent(a, zero, pf, nf)
            pe = nested_to_parent(b, zero, pf, nf)
            if pe <= ps:
                continue
            audios.append(IRNode(
                id=f"{mount.id}~{c.id}~audio", kind="audio",
                params={"asset_id": c.asset_id, "gain_db": 0.0,
                        "speed": c.speed, "track_id": f"{t.id}~{sid}",
                        "src_in": c.src_in + (a - c.start_frame),
                        "speed_curve": _remap_curve(
                            getattr(c, "speed_curve", []) or [],
                            getattr(c, "speed_interp", "linear") or "linear",
                            c.start_frame, a, b, ps, pe, pf, nf, zero),
                        "speed_interp": getattr(c, "speed_interp", "linear") or "linear",
                        "motion": {}, "overlay_audio": True,
                        "fade_in_frames": 0, "fade_out_frames": 0},
                start_frame=ps, duration_frames=pe - ps,
            ))
    return video, overlays, audios


def _inline_tracks(nested: Project, kind: str, mount: Clip,
                   pf: Fraction, nf: Fraction, zero: Fraction,
                   lo: int, hi: int, sid: str) -> list[IRNode]:
    """Map nested overlay/audio clips into parent frames (window [lo, hi))."""
    out: list[IRNode] = []
    scale = pf / nf
    for t in nested.tracks:
        if t.type != kind or t.muted:
            continue
        for c in sorted([c for c in t.clips if c.enabled], key=lambda c: c.start_frame):
            a, b = max(c.start_frame, lo), min(c.start_frame + c.duration_frames, hi)
            if b <= a:
                continue
            ps = nested_to_parent(a, zero, pf, nf)
            pe = nested_to_parent(b, zero, pf, nf)
            if pe <= ps:
                continue
            if kind == "audio":
                out.append(IRNode(                    id=f"{mount.id}~{c.id}", kind="audio",
                    params={"asset_id": c.asset_id, "gain_db": c.gain_db,
                            "speed": c.speed, "track_id": f"{t.id}~{sid}",
                            "src_in": c.src_in + (a - c.start_frame),
                            "speed_curve": _remap_curve(
                                getattr(c, "speed_curve", []) or [],
                                getattr(c, "speed_interp", "linear") or "linear",
                                c.start_frame, a, b, ps, pe, pf, nf, zero),
                            "speed_interp": getattr(c, "speed_interp", "linear") or "linear",
                            "motion": dict(c.motion or {}),
                            "eq": dict(c.eq or {}), "layout": c.audio_layout,
                            "audio_space": dict(c.audio_space or {}),
                            "audio_clean": dict(c.audio_clean or {}),
                            "fade_in_frames": int(round(c.fade_in_frames * scale)),
                            "fade_out_frames": int(round(c.fade_out_frames * scale))},
                    start_frame=ps, duration_frames=pe - ps,
                ))
            else:
                # Callers only inline "overlay"/"adjustment"/"audio" tracks,
                # so kind_out is always a valid NodeKind at runtime; the cast
                # only guides the type checker (mypy cannot see the callers).
                kind_out = cast(NodeKind,
                                "overlay" if kind == "overlay" else kind)
                params_out: dict = {"asset_id": c.asset_id,
                            "src_in": c.src_in + (a - c.start_frame), "speed": c.speed,
                            "speed_curve": _remap_curve(
                                getattr(c, "speed_curve", []) or [],
                                getattr(c, "speed_interp", "linear") or "linear",
                                c.start_frame, a, b, ps, pe, pf, nf, zero),
                            "speed_interp": getattr(c, "speed_interp", "linear") or "linear",
                            "motion": dict(c.motion or {}),
                            "transform": dict(c.transform or {})}
                if kind == "adjustment":
                    kind_out = "adjustment"
                    params_out = {"effects": [e.model_dump() for e in c.effects],
                                  "transform": dict(c.transform or {})}
                else:
                    matte_ref = getattr(c, "matte", None)
                    if matte_ref is not None and getattr(matte_ref, "enabled", True):
                        matte_dump = matte_ref.model_dump(mode="json")
                        matte_dump["src_in"] = int(matte_dump.get("src_in", 0) or 0) + (a - c.start_frame)
                        params_out["matte"] = matte_dump
                out.append(IRNode(
                    id=f"{mount.id}~{c.id}", kind=kind_out,
                    params=params_out,
                    start_frame=ps, duration_frames=pe - ps,
                ))
    return out


def _video_node(p: Project, c: Clip) -> IRNode:
    from vidcraft.domain import timemap as _tm

    params = {
        "asset_id": c.asset_id,
        "src_in": c.src_in,
        "duration_frames": c.duration_frames,
        "speed": c.speed,
        "speed_curve": [dict(k) for k in (c.speed_curve or [])],
        "speed_interp": getattr(c, "speed_interp", "linear") or "linear",
        "effects": [e.model_dump() for e in c.effects],
        "transform": dict(c.transform or {}),
        "motion": dict(c.motion or {}),
        "masks": [dict(m) for m in (c.masks or [])],
    }
    # P1-01 source timebase: rational seek metadata rides along; the backend
    # keeps its legacy ``src_in / project_fps`` seek until it opts in, so a
    # clip without a usable src_rate emits byte-identical params ({} added).
    params.update(_tm.seek_for_node(c, _tm.project_rate(p)))
    return IRNode(
        id=c.id, kind="video",
        params=params,
        start_frame=c.start_frame, duration_frames=c.duration_frames,
    )


def video_segments(plan: RenderPlan) -> list[IRNode]:
    """Ordered V1 segments (video + gap) for concat. Single source of order."""
    return [n for n in plan.nodes if n.kind in ("video", "gap")]


def overlay_nodes(plan: RenderPlan) -> list[IRNode]:
    return [n for n in plan.nodes if n.kind == "overlay"]


def adjustment_nodes(plan: RenderPlan) -> list[IRNode]:
    return [n for n in plan.nodes if n.kind == "adjustment"]

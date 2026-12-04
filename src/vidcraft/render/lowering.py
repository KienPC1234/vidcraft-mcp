"""Partial, pure timeline -> RenderPlanV2 lowering (v3.6 §17-§19, §24, §36, §37).

This module does not render, probe, or touch the filesystem. It turns one flat
canonical :class:`~vidcraft.domain.models.Project` into a structurally valid
:class:`~vidcraft.render.ir_v2.RenderPlanV2` and reports everything it cannot
lower faithfully instead of faking success.

Diagnostic contract
-------------------
Every diagnostic is a plain dict::

    {"code": str,
     "severity": "block" | "fail" | "warn",
     "node_id": str | None,
     "message": str,
     "fix_hint": str}

``message`` is the canonical English text. A ``block`` means the plan is not
executable as written; ``warn`` means the plan is useful but some information
was omitted. The plan's own ``diagnostics`` field stays empty (the caller owns
the list) so the plan hash only covers graph content.

Range contract
--------------
``range_start``/``range_end`` select a half-open project interval
``[range_start, range_end)``. Every enabled source on the lowered tracks is
intersected with that interval, and **plan times are range-relative**: plan
frame 0 corresponds to project frame ``range_start``. A source clipped on its
left edge advances ``src_in`` by the number of trimmed frames, and
``src_out = src_in + duration``. The default range ``(0, duration)`` shifts
nothing, so a full-project compile is unchanged. An invalid range (non-integer,
negative, empty, or past the project duration) raises ``SCHEMA``; a valid range
is always applied.

Known limits (deliberately explicit)
------------------------------------
* Only the first video track is lowered; later video tracks are ignored.
* Nested ``sequence_id`` mounts inline when ``sequences`` is provided
  (reference, no copy; parent timing wins via ``domain.sequences`` — the
  same one-rounding-per-boundary rule as the v1 compiler). Without
  ``sequences`` mounts are skipped with a block. Nested text and nested
  transitions flatten to cuts with a warn (v1 parity: the v1 compiler
  flattens them too). VCM clips emit a ``code_scene`` / ``code_overlay``
  node for shape validation but are always blocked: the v2 executor has no
  browser stage yet. The working hybrid path is v1
  ``render_preview``/``render_export`` plus ``prepare_codevideo_project``.
* Transitions, project ducking/loudness, clip effect stacks, masks, motion,
  speed curves and non-static transforms are captured as typed v2 nodes
  (``transition`` / ``duck`` / ``loudness`` / ``effect``) with the same
  parameters the v1 executor consumes, but stay ``block`` until a v2
  executor stage consumes them — see ``PARITY``. A trailing gap inside a
  range is padded with black so the graph covers the full resolved range.
  A base overrun (``base_end > plan_len``) is left visible instead of being
  silently shrunk. The ``render.plan_to_slice`` adapter consumes a
  proven-exact subset without a block (crossfade-family transitions with
  sufficient handles, exactly-rational constant speeds, static integer
  image-overlay placements); everything else keeps its block.

Parity contract (v1 ``compiler`` + ``ffmpeg_backend`` vs v2)
-----------------------------------------------------------
``PARITY`` maps each feature to ``promoted`` (lowered, no block: the graph
carries the full v1 semantics) or ``captured`` (lowered as typed nodes with
identical parameters, still ``block`` because no v2 executor stage consumes
them yet). ``tests/test_render_parity.py`` is the differential harness: it
lowers the same projects through v1 and v2 and asserts the matrix holds.
Nothing is promoted without harness proof, and v1 rendering is untouched —
promotion only ever removes a v2 ``block``, never changes v1 bytes.
"""
from __future__ import annotations

from fractions import Fraction
from math import ceil
from typing import Any

from vidcraft.domain.errors import err
from vidcraft.domain.models import Clip, Project, Transition
from vidcraft.domain.sequences import (
    MAX_SEQUENCE_DEPTH,
    nested_to_parent,
    parent_span_of_nested,
)
from vidcraft.render.ir_v2 import IRNodeV2, RenderPlanV2, validate_plan
from vidcraft.render.transitions import NATIVE_XFADE

BLACK = "#000000"

#: Feature -> promotion status. ``promoted`` = lowered with no block;
#: ``captured`` = typed v2 nodes carry the full v1 semantics but a ``block``
#: remains until a v2 executor stage consumes them. The parity harness
#: (tests/test_render_parity.py) asserts this table against both compilers.
PARITY: dict[str, str] = {
    "video_gaps": "promoted",
    "overlays_full_plan": "promoted",
    "captions_full_plan": "promoted",
    "adjustments_full_plan": "promoted",
    "audio_bus": "promoted",
    "nested_inline": "promoted",
    "delivery_span": "promoted",
    "overlays_partial_window": "captured",
    "captions_partial_window": "captured",
    "adjustments_partial_window": "captured",
    "transitions": "captured",
    "audio_duck": "captured",
    "audio_loudness": "captured",
    "clip_effects": "captured",
    "clip_motion_masks_transform": "captured",
    "speed_curves": "captured",
    "vcm": "captured",
}

Diagnostic = dict[str, Any]


def _diag(code: str, severity: str, node_id: str | None,
          message: str, fix_hint: str) -> Diagnostic:
    return {
        "code": code,
        "severity": severity,
        "node_id": node_id,
        "message": message,
        "fix_hint": fix_hint,
    }


def _resolve_range(project: Project, range_start: int,
                   range_end: int | None) -> tuple[int, int]:
    """Validate and resolve a half-open frame range for ``project``.

    ``range_end=None`` means the project duration. Both bounds must be plain
    integers and satisfy ``0 <= range_start < range_end <= duration``; anything
    else is a ``SCHEMA`` error (never a silent full-project fallback).
    """
    duration = project.duration_frames()
    resolved_end = duration if range_end is None else range_end
    location = {
        "range_start": range_start,
        "range_end": resolved_end,
        "duration": duration,
    }
    if (isinstance(range_start, bool) or not isinstance(range_start, int)
            or isinstance(resolved_end, bool)
            or not isinstance(resolved_end, int)):
        raise err(
            "SCHEMA",
            "range_start and range_end must be integer frame numbers",
            location=location,
            suggestions=[{"hint": "use whole frames in the project timebase"}],
        )
    if not 0 <= range_start < resolved_end <= duration:
        raise err(
            "SCHEMA",
            f"range [{range_start}, {resolved_end}) is invalid for project "
            f"duration {duration}",
            location=location,
            suggestions=[{
                "hint": "require 0 <= range_start < range_end <= duration",
            }],
        )
    return range_start, resolved_end


def _clip_window(clip: Clip, range_start: int,
                 range_end: int) -> tuple[int, int, int, int] | None:
    """Intersect ``clip`` with the range, in range-relative plan frames.

    Returns ``(start, duration, src_in, src_out)`` or ``None`` when the clip
    does not intersect ``[range_start, range_end)``. Plan frame 0 is project
    frame ``range_start`` and ``src_in`` advances by the trimmed left edge.
    """
    a = max(clip.start_frame, range_start)
    b = min(clip.start_frame + clip.duration_frames, range_end)
    if b <= a:
        return None
    start = a - range_start
    duration = b - a
    src_in = clip.src_in + (a - clip.start_frame)
    return start, duration, src_in, src_in + duration


def _asset_kind(asset_meta: dict | None, asset_id: str) -> str:
    info = (asset_meta or {}).get(asset_id) or {}
    return str(info.get("kind", ""))


def _exact_rational_speed(speed: Any, speed_curve: list) -> tuple[int, int] | None:
    """Exact integer ratio for a constant speed, else None.

    The v2 video slice maps sources with exact rational rates (never float
    division as the source of truth); a float speed whose value is not
    exactly representable as a small rational stays blocked. Curves always
    ride the params and always stay blocked (they win over the rate).
    """
    if speed_curve:
        return None
    if isinstance(speed, bool) or not isinstance(speed, (int, float)):
        return None
    if not speed > 0:
        return None
    frac = Fraction(speed).limit_denominator(1000)
    if frac.numerator <= 0 or float(frac) != float(speed):
        return None
    return frac.numerator, frac.denominator


def _unsupported_features(clip: Clip, *,
                          skip: frozenset[str] = frozenset()) -> list[str]:
    """Named clip features this lowerer does not implement yet.

    ``skip`` omits features a downstream stage consumes from the node
    params (e.g. static overlay placement carried on the blend node):
    skipping never drops information, it only avoids a block the consumer
    proves exact.
    """
    features: list[str] = []
    if clip.effects:
        features.append("effects")
    if clip.masks:
        features.append("masks")
    if clip.motion:
        features.append("motion")
    if clip.speed != 1.0:
        if _exact_rational_speed(clip.speed,
                                 list(clip.speed_curve or [])) is None:
            features.append("speed")
    if clip.transform:
        features.append("transform")
    if clip.speed_curve:
        features.append("speed_curve")
    return [f for f in features if f not in skip]


def _report_unsupported_clip(clip: Clip, diagnostics: list[Diagnostic], *,
                             skip: frozenset[str] = frozenset()) -> None:
    features = _unsupported_features(clip, skip=skip)
    if not features:
        return
    diagnostics.append(_diag(
        "UNSUPPORTED_FEATURE", "block", clip.id,
        f"v2 lowering does not implement {', '.join(features)} on clip "
        f"{clip.id}; the source node is emitted without them",
        "flatten the clip in v1 (or wait for v2 effect lowering) before "
        "expecting an executable plan",
    ))


def _report_unsupported_audio_clip(clip: Clip,
                                   diagnostics: list[Diagnostic]) -> None:
    """Audio-only features that the v2 audio nodes do not carry yet."""
    features: list[str] = []
    if clip.motion:
        features.append("gain envelope/motion")
    if clip.speed_curve:
        features.append("speed_curve")
    if clip.effects:
        features.append("effects")
    if getattr(clip, "audio_clean", None):
        features.append("audio_clean")
    if not features:
        return
    diagnostics.append(_diag(
        "UNSUPPORTED_FEATURE", "block", clip.id,
        f"v2 lowering does not implement {', '.join(features)} on audio clip "
        f"{clip.id}; the decode node is emitted without them",
        "bake the envelope/effects in v1 (or wait for v2 audio lowering) "
        "before expecting an executable plan",
    ))


def _static_overlay_placement(clip: Clip, asset_kind: str) -> dict[str, Any] | None:
    """Exact static placement for an image overlay, or None.

    The v2 video slice pastes native-size images at integer ``(dx, dy)``
    with full opacity; the v1 backend renders an overlay at ``(x, y)``
    scaled to ``480 * scale`` px wide. The two agree exactly only for
    image assets with integer x/y, a positive numeric scale, and no
    motion/masks/effects/speed — anything else returns None and keeps the
    existing block. Opacity has no static v1 overlay equivalent (v1 fades
    ride motion keyframes only), so any motion at all returns None.
    """
    if asset_kind != "image":
        return None
    if (clip.vcm is not None or clip.masks or clip.effects
            or clip.speed_curve or clip.speed != 1.0):
        return None
    if clip.motion:
        return None
    tf = clip.transform or {}
    if set(tf) - {"x", "y", "scale"}:
        return None
    try:
        x, y = tf["x"], tf["y"]
    except KeyError:
        return None
    if (isinstance(x, bool) or isinstance(y, bool)
            or not isinstance(x, int) or not isinstance(y, int)):
        return None
    scale = tf.get("scale", 1.0)
    if (isinstance(scale, bool) or not isinstance(scale, (int, float))
            or not scale > 0):
        return None
    return {"x": x, "y": y, "scale": float(scale)}


def _source_node(clip: Clip, asset_meta: dict | None,
                 diagnostics: list[Diagnostic], *, overlay: bool,
                 start_frame: int, duration_frames: int,
                 src_in: int, src_out: int) -> IRNodeV2 | None:
    """Emit the decode/code source for ``clip`` at its range-relative window."""
    if clip.vcm is not None:
        kind = "code_overlay" if overlay else "code_scene"
        diagnostics.append(_diag(
            "VCM_RENDER_NOT_IMPLEMENTED", "block", clip.id,
            f"VCM module {clip.vcm.module_id}:{clip.vcm.entrypoint} is not "
            "executable in the v2 lowering yet",
            "the v2 executor has no browser stage yet; render through "
            "render_preview/render_export, which pre-renders trusted VCM "
            "overlays in v1",
        ))
        return IRNodeV2(
            id=clip.id,
            kind=kind,
            params={
                "module_id": clip.vcm.module_id,
                "module_hash": clip.vcm.module_hash,
                "entrypoint": clip.vcm.entrypoint,
                "props": dict(clip.vcm.props or {}),
                "bindings": dict(clip.vcm.bindings or {}),
                # local_offset_frames stays as authored.  src_in/src_out are
                # project-frame windows; a browser executor must map them to
                # local frames with the module's canvas fps (the same
                # floor((src_in+i)*comp_fps/project_fps) rule as H1).
                "local_offset_frames": clip.vcm.local_offset_frames,
                "src_in": src_in,
                "src_out": src_out,
            },
            start_frame=start_frame,
            duration_frames=duration_frames,
            alpha_mode="straight" if overlay else "opaque",
        )

    if not clip.asset_id:
        return None

    kind = "image_decode" if _asset_kind(asset_meta, clip.asset_id) == "image" \
        else "media_decode"
    return IRNodeV2(
        id=clip.id,
        kind=kind,
        params={
            "asset_id": clip.asset_id,
            "src_in": src_in,
            # Stamped source rate (VFR-safe mixed-rate mapping; the v2 slice
            # floors source frames with this rate, defaulting to the project
            # rate when the stamp is absent).
            "src_rate_num": clip.src_rate_num,
            "src_rate_den": clip.src_rate_den,
            # Constant rate plus the variable ramp (wins over speed, v1
            # parity: compiler.compile_project carries both on every node).
            "speed": clip.speed,
            "speed_curve": [dict(k) for k in (clip.speed_curve or [])],
            "speed_interp": getattr(clip, "speed_interp", "linear") or "linear",
            "src_out": src_out,
        },
        start_frame=start_frame,
        duration_frames=duration_frames,
    )


def _black_node(duration: int) -> IRNodeV2:
    span = max(int(duration), 1)
    return IRNodeV2(
        id=f"black_0_{span}", kind="color_source",
        params={"color": BLACK}, start_frame=0, duration_frames=span,
    )


def _needs_effect(clip: Clip) -> bool:
    """Clips needing an ``effect`` wrapper (v1 ``_picture`` order)."""
    return bool(clip.effects or clip.masks or clip.motion or clip.transform)


def _effect_wrap(clip: Clip, source: IRNodeV2, *,
                 start_frame: int, duration_frames: int) -> IRNodeV2:
    """Wrap ``source`` with its look stack; passthrough when there is none.

    The ``effect`` node carries ``effects``/``transform``/``motion``/``masks``
    verbatim (the v1 executor order is transform -> motion -> tone stack ->
    tracked masks). The caller owns list appends: both ``source`` and the
    returned node belong in the graph. Plain clips return ``source``
    unchanged, keeping existing ``concat``/``blend`` wiring byte-identical.
    """
    if not _needs_effect(clip):
        return source
    return IRNodeV2(
        id=f"fx_{clip.id}", kind="effect",
        inputs={"frame": source.id},
        params={
            "clip_id": clip.id,
            "effects": [e.model_dump() for e in clip.effects],
            "transform": dict(clip.transform or {}),
            "motion": dict(clip.motion or {}),
            "masks": [dict(m) for m in (clip.masks or [])],
        },
        start_frame=start_frame,
        duration_frames=duration_frames,
    )


def _concat_chain(entries: list[IRNodeV2]) -> tuple[list[IRNodeV2], IRNodeV2]:
    """Join source nodes in time order; return (all nodes, chain tail)."""
    nodes = list(entries)
    tail = entries[0]
    for index, nxt in enumerate(entries[1:], start=1):
        start = min(tail.start_frame, nxt.start_frame)
        tail = IRNodeV2(
            id=f"concat_{index}", kind="concat",
            inputs={"a": tail.id, "b": nxt.id},
            start_frame=start,
            duration_frames=tail.duration_frames + nxt.duration_frames,
        )
        nodes.append(tail)
    return nodes, tail


def _fps(project: Project) -> Fraction:
    return Fraction(project.timebase.fps_num, max(project.timebase.fps_den, 1))


def _remap_nested_curve(curve: list, interp: str, cs: int, a: int, b: int,
                        ps: int, pe: int, pf: Fraction, nf: Fraction,
                        zero: Fraction) -> list[dict]:
    """Remap nested ramp keyframes into parent frame space (v1 rule).

    Same one-rounding-per-boundary rule as the v1 compiler: edge rates are
    synthesized at the node bounds so a window holding a constant edge rate
    still ramps correctly. Local import keeps the rule in one module.
    """
    from vidcraft.render.compiler import _remap_curve

    return _remap_curve(curve, interp, cs, a, b, ps, pe, pf, nf, zero)


def _emit_windowed_source(clip: Clip, asset_meta: dict | None,
                          entries: list[IRNodeV2], lowered: dict[str, str],
                          diagnostics: list[Diagnostic], *, overlay: bool,
                          start: int, duration: int,
                          src_in: int, src_out: int,
                          skip_features: frozenset[str] = frozenset(),
                          ) -> IRNodeV2 | None:
    """Emit a decode/code source plus its ``effect`` wrapper (if any)."""
    _report_unsupported_clip(clip, diagnostics, skip=skip_features)
    node = _source_node(
        clip, asset_meta, diagnostics, overlay=overlay,
        start_frame=start, duration_frames=duration,
        src_in=src_in, src_out=src_out,
    )
    if node is None:
        return None
    entries.append(node)
    wrapped = _effect_wrap(
        clip, node,
        start_frame=start, duration_frames=duration,
    )
    if wrapped is not node:
        entries.append(wrapped)
        node = wrapped
    lowered[clip.id] = node.id
    return node


def _inline_mount(parent: Project, mount: Clip,
                  sequences: dict[str, Project] | None,
                  ancestry: tuple[str, ...],
                  asset_meta: dict | None,
                  entries: list[IRNodeV2], lowered: dict[str, str],
                  diagnostics: list[Diagnostic], *,
                  nested_overlays: list[Clip] | None,
                  nested_audios: list[Clip] | None,
                  nested_adjustments: list[Clip] | None,
                  range_start: int, range_end: int,
                  start: int, duration: int, cursor: int) -> int:
    """Inline one nested mount into the base chain; return the new cursor.

    Timing mirrors the v1 compiler exactly: the mount is a pure window
    ``[src_in, src_in + need)`` into the mounted project, parent timing wins
    with one rounding per boundary (``nested_to_parent``). Pieces are then
    intersected with the visible (range-clipped) mount window; the range trim
    advances ``src_in`` scaled by ``nf/pf`` (exact when timebases match — the
    same convention as the v1 fade remap). Nested text and nested transitions
    flatten to cuts with a warn (v1 parity). Without ``sequences`` (or on a
    dangling ref) the legacy skip + ``block`` applies.
    """
    sid = mount.sequence_id
    if sequences is None or sid not in sequences:
        diagnostics.append(_diag(
            "UNSUPPORTED_FEATURE", "block", mount.id,
            f"nested sequence mount {sid} on clip {mount.id} "
            "is not lowered to RenderIR v2",
            "inline or flatten the sequence in v1 for now",
        ))
        return max(cursor, start + duration)
    if sid in ancestry:
        raise RuntimeError(
            f"Sequence cycle: {' -> '.join([*ancestry, sid])}")
    if len(ancestry) > MAX_SEQUENCE_DEPTH:
        raise RuntimeError(
            f"Sequence nesting deeper than {MAX_SEQUENCE_DEPTH}")
    nested = sequences[sid]
    pf, nf = _fps(parent), _fps(nested)
    need_nested = ceil(Fraction(mount.duration_frames) * nf / pf)
    lo, hi = mount.src_in, mount.src_in + need_nested
    zero = parent_span_of_nested(mount.start_frame, mount.src_in, pf, nf)
    # Visible mount window in parent project frames (already range-clipped
    # by the caller into range-relative [start, start + duration)).
    vs, ve = range_start + start, range_start + start + duration

    new_cursor = cursor

    def _place(ps: int, pe: int, emit) -> None:
        """Intersect parent-frame [ps, pe) with the visible window + emit."""
        nonlocal new_cursor
        qs, qe = max(ps, vs), min(pe, ve)
        if qe <= qs:
            return
        if qs - range_start > new_cursor:
            entries.append(IRNodeV2(
                id=f"gap_{mount.id}_{new_cursor}_{qs - range_start}",
                kind="color_source", params={"color": BLACK},
                start_frame=new_cursor,
                duration_frames=qs - range_start - new_cursor,
            ))
        emit(qs - range_start, qe - qs)
        new_cursor = max(new_cursor, qe - range_start)

    nvtrack = next((t for t in nested.tracks if t.type == "video"), None)
    nclips = sorted(
        [c for c in (nvtrack.clips if nvtrack else []) if c.enabled],
        key=lambda c: (c.start_frame, c.id))
    for nc in nclips:
        if nc.sequence_id:
            a = max(nc.start_frame, lo)
            b = min(nc.start_frame + nc.duration_frames, hi)
            if b <= a:
                continue
            ps = nested_to_parent(a, zero, pf, nf)
            pe = nested_to_parent(b, zero, pf, nf)
            if pe <= ps:
                continue
            qs, qe = max(ps, vs), min(pe, ve)
            if qe <= qs:
                continue
            if qs - range_start > new_cursor:
                entries.append(IRNodeV2(
                    id=f"gap_{mount.id}_{new_cursor}_{qs - range_start}",
                    kind="color_source", params={"color": BLACK},
                    start_frame=new_cursor,
                    duration_frames=qs - range_start - new_cursor,
                ))
            sub = Clip(
                id=f"{mount.id}~{nc.id}", asset_id="", track_id=mount.track_id,
                sequence_id=nc.sequence_id,
                src_in=nc.src_in + (a - nc.start_frame),
                src_out=nc.src_in + (b - nc.start_frame),
                start_frame=qs, duration_frames=qe - qs)
            new_cursor = _inline_mount(
                nested, sub, sequences, (*ancestry, sid),
                asset_meta, entries, lowered, diagnostics,
                nested_overlays=nested_overlays,
                nested_audios=nested_audios,
                nested_adjustments=nested_adjustments,
                range_start=range_start, range_end=range_end,
                start=qs - range_start, duration=qe - qs,
                cursor=new_cursor,
            )
            continue
        a = max(nc.start_frame, lo)
        b = min(nc.start_frame + nc.duration_frames, hi)
        if b <= a:
            continue
        ps = nested_to_parent(a, zero, pf, nf)
        pe = nested_to_parent(b, zero, pf, nf)
        if pe <= ps:
            continue
        src_in = nc.src_in + (a - nc.start_frame)
        src_out = nc.src_in + (b - nc.start_frame)
        curve = _remap_nested_curve(
            list(nc.speed_curve or []),
            getattr(nc, "speed_interp", "linear") or "linear",
            nc.start_frame, a, b, ps, pe, pf, nf, zero)

        def _emit(s: int, d: int, _nc=nc, _src=src_in, _out=src_out,
                  _curve=curve, _ps=ps) -> None:
            trim = s - (_ps - range_start)
            extra = int(Fraction(max(trim, 0)) * nf / pf) if pf else 0
            sub_clip = _nc.model_copy(update={
                "id": f"{mount.id}~{_nc.id}",
                "track_id": mount.track_id,
                "start_frame": s + range_start,
                "duration_frames": d,
                "src_in": _src + extra,
                "src_out": _src + d + extra,
                "speed_curve": _curve,
            })
            _report_unsupported_clip(sub_clip, diagnostics)
            node = _source_node(
                sub_clip, asset_meta, diagnostics, overlay=False,
                start_frame=s, duration_frames=d,
                src_in=_src + extra, src_out=_src + d + extra,
            )
            if node is None:
                diagnostics.append(_diag(
                    "UNSUPPORTED_FEATURE", "block", sub_clip.id,
                    f"clip {sub_clip.id} has no asset_id or vcm source",
                    "assign an ingested asset or a built .vcm module",
                ))
                return
            entries.append(node)
            wrapped = _effect_wrap(
                sub_clip, node,
                start_frame=s, duration_frames=d)
            if wrapped is not node:
                entries.append(wrapped)
                node = wrapped
            lowered[sub_clip.id] = node.id

        _place(ps, pe, _emit)

    end = start + duration
    if new_cursor < end:
        entries.append(IRNodeV2(
            id=f"gap_{mount.id}_{new_cursor}_{end}", kind="color_source",
            params={"color": BLACK},
            start_frame=new_cursor, duration_frames=end - new_cursor,
        ))
        new_cursor = end

    for track in nested.tracks:
        if track.type not in ("overlay", "audio", "adjustment"):
            continue
        for c in sorted([c for c in track.clips if c.enabled],
                        key=lambda c: (c.start_frame, c.id)):
            a = max(c.start_frame, lo)
            b = min(c.start_frame + c.duration_frames, hi)
            if b <= a:
                continue
            ps = nested_to_parent(a, zero, pf, nf)
            pe = nested_to_parent(b, zero, pf, nf)
            if pe <= ps:
                continue
            qs, qe = max(ps, vs), min(pe, ve)
            if qe <= qs:
                continue
            trim = qs - ps
            extra = int(Fraction(max(trim, 0)) * nf / pf) if pf else 0
            remapped = c.model_copy(update={
                "id": f"{mount.id}~{c.id}",
                "track_id": f"{track.id}~{sid}",
                "start_frame": qs,
                "duration_frames": qe - qs,
                "src_in": c.src_in + (a - c.start_frame) + extra,
                "src_out": c.src_in + (b - c.start_frame) + extra,
                "fade_in_frames": int(round(c.fade_in_frames * pf / nf)),
                "fade_out_frames": int(round(c.fade_out_frames * pf / nf)),
                "speed_curve": _remap_nested_curve(
                    list(c.speed_curve or []),
                    getattr(c, "speed_interp", "linear") or "linear",
                    c.start_frame, a, b, ps, pe, pf, nf, zero),
            })
            if track.type == "overlay":
                assert nested_overlays is not None
                nested_overlays.append(remapped)
            elif track.type == "audio":
                assert nested_audios is not None
                nested_audios.append(remapped)
            else:
                assert nested_adjustments is not None
                nested_adjustments.append(remapped)

    for track in nested.tracks:
        if track.type == "text":
            if any(c.enabled and c.text.strip() for c in track.clips):
                diagnostics.append(_diag(
                    "NESTED_FLATTENED", "warn", mount.id,
                    f"nested text in {sid} flattens to cuts at mount "
                    f"{mount.id} (v1 parity)",
                    "burn nested captions before mounting, or wait for "
                    "caption lowering over mounts",
                ))
                break
    if nested.transitions:
        diagnostics.append(_diag(
            "NESTED_FLATTENED", "warn", mount.id,
            f"{len(nested.transitions)} nested transition(s) in {sid} "
            f"flatten to cuts at mount {mount.id} (v1 parity)",
            "bake nested transitions before mounting",
        ))
    return new_cursor


def _lower_base(project: Project, asset_meta: dict | None,
                diagnostics: list[Diagnostic], *, range_start: int,
                range_end: int, sequences: dict[str, Project] | None = None,
                nested_overlays: list[Clip] | None = None,
                nested_audios: list[Clip] | None = None,
                nested_adjustments: list[Clip] | None = None,
                ) -> tuple[list[IRNodeV2], IRNodeV2, dict[str, str]]:
    """Lower the base video track; return (nodes, tail, clip_id -> node_id)."""
    span = range_end - range_start
    video_tracks = [t for t in project.tracks if t.type == "video"]
    if not video_tracks:
        black = _black_node(span)
        return [black], black, {}

    base_track = video_tracks[0]
    for ignored in video_tracks[1:]:
        diagnostics.append(_diag(
            "UNSUPPORTED_FEATURE", "warn", None,
            f"only the first video track ({base_track.id}) is lowered; "
            f"track {ignored.id} is ignored",
            "flatten or merge the extra video tracks in v1 before compiling v2",
        ))

    entries: list[IRNodeV2] = []
    lowered: dict[str, str] = {}
    cursor = 0
    clips = sorted((c for c in base_track.clips if c.enabled),
                   key=lambda c: (c.start_frame, c.id))
    for clip in clips:
        window = _clip_window(clip, range_start, range_end)
        if window is None:
            continue  # outside the requested range: do not emit or diagnose
        start, duration, src_in, src_out = window

        if clip.sequence_id:
            cursor = _inline_mount(
                project, clip, sequences, (project.project_id,),
                asset_meta, entries, lowered, diagnostics,
                nested_overlays=nested_overlays,
                nested_audios=nested_audios,
                nested_adjustments=nested_adjustments,
                range_start=range_start, range_end=range_end,
                start=start, duration=duration, cursor=cursor,
            )
            continue

        if start > cursor:
            entries.append(IRNodeV2(
                id=f"gap_{cursor}_{start}", kind="color_source",
                params={"color": BLACK},
                start_frame=cursor,
                duration_frames=start - cursor,
            ))

        node = _emit_windowed_source(
            clip, asset_meta, entries, lowered, diagnostics, overlay=False,
            start=start, duration=duration, src_in=src_in, src_out=src_out,
        )
        if node is None:
            diagnostics.append(_diag(
                "UNSUPPORTED_FEATURE", "block", clip.id,
                f"clip {clip.id} has no asset_id or vcm source",
                "assign an ingested asset or a built .vcm module to the clip",
            ))
        cursor = max(cursor, start + duration)

    if not entries:
        black = _black_node(span)
        return [black], black, lowered

    nodes, tail = _concat_chain(entries)
    return nodes, tail, lowered


def _overlay_entries(project: Project, extra: list[Clip] | None = None,
                     ) -> list[tuple[int, int, str, Clip]]:
    """Top-level overlays, then nested-mount overlays (v1 compiler order).

    v1 inlines nested overlays while walking the video mounts, before the
    direct overlay tracks — so nested entries sort first here too.
    """
    ordered: list[tuple[int, int, str, Clip]] = []
    for clip in extra or []:
        ordered.append((clip.start_frame, -1, clip.id, clip))
    for track_index, track in enumerate(project.tracks):
        if track.type != "overlay":
            continue
        for clip in track.clips:
            if clip.enabled:
                ordered.append((clip.start_frame, track_index, clip.id, clip))
    ordered.sort(key=lambda row: (row[0], row[1], row[2]))
    return ordered


def _lower_overlays(project: Project, asset_meta: dict | None, base: IRNodeV2,
                    nodes: list[IRNodeV2], diagnostics: list[Diagnostic], *,
                    range_start: int, range_end: int,
                    extra: list[Clip] | None = None,
                    beds: list[tuple[tuple[int, int, str], Clip]] | None = None,
                    ) -> IRNodeV2:
    plan_len = range_end - range_start
    for _, _, _, clip in _overlay_entries(project, extra):
        window = _clip_window(clip, range_start, range_end)
        if window is None:
            continue  # outside the requested range: not emitted/diagnosed
        start, duration, src_in, src_out = window

        kind = _asset_kind(asset_meta, clip.asset_id)
        placement = _static_overlay_placement(clip, kind)
        skip: frozenset[str] = (frozenset({"transform"})
                                if placement is not None else frozenset())

        if (start != 0 or duration != plan_len) and placement is None:
            # blend only carries the overlap window, and the graph has no
            # slice node yet: base frames before/after a partial overlay
            # would be dropped. Stacking full-plan overlays is fine.
            # (Static image placements skip this block: the v2 slice
            # composites them over their output-frame window —
            # see render.plan_to_slice.)
            diagnostics.append(_diag(
                "OVERLAY_WINDOW_NOT_LOWERED", "block", clip.id,
                f"overlay clip {clip.id} covers plan frames {start}.."
                f"{start + duration} of {plan_len}; v2 cannot preserve "
                "base frames outside an overlay window yet",
                "flatten partial overlays in v1 or wait for a slice/"
                "composite lowering pass",
            ))

        if clip.sequence_id and "~" not in clip.id:
            diagnostics.append(_diag(
                "UNSUPPORTED_FEATURE", "block", clip.id,
                f"nested sequence mount {clip.sequence_id} on overlay "
                f"clip {clip.id} is not lowered to RenderIR v2",
                "inline or flatten the sequence in v1 for now",
            ))
            continue

        over = _emit_windowed_source(
            clip, asset_meta, nodes, {}, diagnostics, overlay=True,
            start=start, duration=duration,
            src_in=src_in, src_out=src_out,
            skip_features=skip,
        )
        if over is None:
            diagnostics.append(_diag(
                "UNSUPPORTED_FEATURE", "block", clip.id,
                f"overlay clip {clip.id} has no asset_id or vcm source",
                "assign an ingested asset or a built .vcm module to the clip",
            ))
            continue

        blend = IRNodeV2(
            id=f"blend_{clip.id}", kind="blend",
            inputs={"base": base.id, "over": over.id},
            params={"clip_id": clip.id, "asset_id": clip.asset_id,
                    "asset_kind": kind, "placement": placement},
            # Static placements ride a full-plan blend over the intact
            # base chain; the over node keeps its own (partial) window
            # and the consumer clips per-frame windows itself. The old
            # truncating blend stays for everything else (with its block:
            # base frames outside a partial window would be dropped).
            start_frame=0 if placement is not None else start,
            duration_frames=(plan_len if placement is not None
                             else duration),
        )
        nodes.append(blend)
        base = blend
        # Overlay video may carry sound (v1 parity: the v1 compiler emits
        # a bed node; the backend keeps it only with manifest proof of an
        # audio stream). The bed joins the audio mix below.
        if beds is not None and clip.asset_id and clip.vcm is None:
            beds.append(((clip.start_frame, 0, f"{clip.id}~audio"), Clip(
                id=f"{clip.id}~audio", asset_id=clip.asset_id,
                track_id=clip.track_id,
                src_in=src_in, src_out=src_out,
                start_frame=clip.start_frame,
                duration_frames=clip.duration_frames,
                speed=clip.speed,
                speed_curve=[dict(k) for k in (clip.speed_curve or [])],
                speed_interp=getattr(clip, "speed_interp", "linear")
                or "linear",
            )))
    return base


def _lower_audio(project: Project, diagnostics: list[Diagnostic], *,
                 range_start: int,
                 range_end: int,
                 extra: list[Clip] | None = None,
                 beds: list[tuple[tuple[int, int, str], Clip]] | None = None,
                 asset_meta: dict | None = None,
                 bed_ids: frozenset[str] = frozenset(),
                 ) -> tuple[list[IRNodeV2], list[IRNodeV2],
                            dict[str, str], dict[str, str]]:
    """Lower audio clips plus overlay beds; return (nodes, tail, clip->node).

    Ordering mirrors the v1 compiler: nested-mount audio first (in mount
    order), then direct track clips, then overlay-video beds.
    """
    ordered: list[tuple[int, int, str, Clip]] = []
    clip_tracks: dict[str, str] = {}
    for clip in extra or []:
        ordered.append((clip.start_frame, -1, clip.id, clip))
        clip_tracks[clip.id] = clip.track_id
    for track_index, track in enumerate(project.tracks):
        if track.type != "audio" or track.muted:
            continue
        for clip in track.clips:
            if clip.enabled:
                ordered.append((clip.start_frame, track_index, clip.id, clip))
                clip_tracks[clip.id] = track.id
    for (sort_key, bed) in beds or []:
        ordered.append((*sort_key, bed))
        clip_tracks[bed.id] = bed.track_id
    ordered.sort(key=lambda row: (row[0], row[1], row[2]))

    nodes: list[IRNodeV2] = []
    lowered: dict[str, str] = {}
    decodes: list[IRNodeV2] = []
    for _, _, _, clip in ordered:
        window = _clip_window(clip, range_start, range_end)
        if window is None:
            continue  # outside the requested range: not emitted/diagnosed
        start, duration, src_in, _src_out = window

        if clip.sequence_id and "~" not in clip.id:
            diagnostics.append(_diag(
                "UNSUPPORTED_FEATURE", "block", clip.id,
                f"nested sequence mount {clip.sequence_id} on audio clip "
                f"{clip.id} is not lowered to RenderIR v2",
                "inline or flatten the sequence in v1 for now",
            ))
            continue
        if not clip.asset_id:
            diagnostics.append(_diag(
                "UNSUPPORTED_FEATURE", "block", clip.id,
                f"audio clip {clip.id} has no asset_id",
                "assign an ingested audio asset to the clip",
            ))
            continue
        _report_unsupported_audio_clip(clip, diagnostics)

        node = IRNodeV2(
            id=clip.id, kind="audio_decode",
            params={
                "asset_id": clip.asset_id,
                "asset_kind": _asset_kind(asset_meta, clip.asset_id),
                # Overlay beds ride the video overlay mapping (the adapter
                # drops still-image beds exactly as v1 does); bed_ids comes
                # from the bed construction site, never guessed by suffix.
                "overlay_bed": clip.id in bed_ids,
                "src_in": src_in,
                "src_rate_num": clip.src_rate_num,
                "src_rate_den": clip.src_rate_den,
                "gain_db": clip.gain_db,
                # Variable ramp wins over the constant rate; the per-frame
                # gain envelope rides in motion (v1 ``_apply_gain_envelope``).
                "speed": clip.speed,
                "speed_curve": [dict(k) for k in (clip.speed_curve or [])],
                "speed_interp": getattr(clip, "speed_interp", "linear")
                or "linear",
                "motion": dict(clip.motion or {}),
                "eq": dict(clip.eq or {}),
                "layout": clip.audio_layout,
                "fade_in_frames": clip.fade_in_frames,
                "fade_out_frames": clip.fade_out_frames,
                "audio_space": dict(clip.audio_space or {}),
                "audio_clean": dict(getattr(clip, "audio_clean", {}) or {}),
            },
            start_frame=start,
            duration_frames=duration,
        )
        nodes.append(node)
        lowered[clip.id] = node.id
        decodes.append(node)
    return nodes, decodes, lowered, clip_tracks


def _mix_chain(decodes: list[IRNodeV2], nodes: list[IRNodeV2],
               counter: int) -> tuple[IRNodeV2 | None, int]:
    """Mix decode nodes in order; return (tail, next counter)."""
    tail: IRNodeV2 | None = None
    for node in decodes:
        if tail is None:
            tail = node
            continue
        counter += 1
        start = min(tail.start_frame, node.start_frame)
        end = max(tail.start_frame + tail.duration_frames,
                  node.start_frame + node.duration_frames)
        mix = IRNodeV2(
            id=f"audio_mix_{counter}", kind="audio_mix",
            inputs={"a": tail.id, "b": node.id},
            start_frame=start, duration_frames=max(end - start, 0),
        )
        nodes.append(mix)
        tail = mix
    return tail, counter


def _chain_audio_policy(project: Project, decode_nodes: list[IRNodeV2],
                        clip_tracks: dict[str, str],
                        nodes: list[IRNodeV2],
                        diagnostics: list[Diagnostic]) -> IRNodeV2 | None:
    """Apply the project ducking + loudness policy; return the master tail.

    Voice bus = clips on ``voice_track``; every other clip rides the music
    bus (v1 parity: unlisted tracks ride music, and an empty music_tracks
    list means "everything not voice"). An unsatisfiable duck (either bus
    empty after range clipping) renders silent like v1 (mux without audio)
    with a ``DUCK_NO_VOICE`` warn. Loudness wraps the ducked (or plain)
    master as a ``loudness`` node carrying the v1 target/mode parameters.
    """
    duck = project.audio_duck or {}
    loud = project.audio_loudness or {}
    if not decode_nodes:
        return None
    if not duck:
        tail, _ = _mix_chain(decode_nodes, nodes, 0)
        master = tail
    else:
        voice_track = duck.get("voice_track")
        voice = [n for n in decode_nodes
                 if clip_tracks.get(n.id) == voice_track]
        music = [n for n in decode_nodes
                 if clip_tracks.get(n.id) != voice_track]
        if not voice or not music:
            diagnostics.append(_diag(
                "DUCK_NO_VOICE", "warn", None,
                "voice/music ducking is set but one bus has no audible "
                "clips in this range; v2 renders silent like v1",
                "put voice clips on the voice track and bed clips elsewhere",
            ))
            return None
        tail_v, counter = _mix_chain(voice, nodes, 0)
        tail_m, counter = _mix_chain(music, nodes, counter)
        assert tail_v is not None and tail_m is not None
        start = min(tail_v.start_frame, tail_m.start_frame)
        end = max(tail_v.start_frame + tail_v.duration_frames,
                  tail_m.start_frame + tail_m.duration_frames)
        duck_node = IRNodeV2(
            id="duck", kind="duck",
            inputs={"voice": tail_v.id, "music": tail_m.id},
            params={
                "voice_track": voice_track,
                "music_tracks": list(duck.get("music_tracks", []) or []),
                "threshold_db": duck.get("threshold_db", -20.0),
                "ratio": duck.get("ratio", 8.0),
                "attack_ms": duck.get("attack_ms", 20),
                "release_ms": duck.get("release_ms", 400),
            },
            start_frame=start, duration_frames=max(end - start, 0),
        )
        nodes.append(duck_node)
        master = duck_node
    if loud and master is not None:
        loud_node = IRNodeV2(
            id="loudness", kind="loudness",
            inputs={"samples": master.id},
            params={
                "target_lufs": loud.get("target_lufs", -14.0),
                "true_peak": loud.get("true_peak", -1.5),
                "mode": loud.get("mode", "single"),
            },
            start_frame=master.start_frame,
            duration_frames=master.duration_frames,
        )
        nodes.append(loud_node)
        master = loud_node
    return master


def _lower_captions(project: Project, base: IRNodeV2,
                    nodes: list[IRNodeV2], diagnostics: list[Diagnostic], *,
                    range_start: int, range_end: int) -> IRNodeV2:
    """Lower text clips to ``caption`` nodes (v1 libass burn source).

    Each enabled non-blank text clip becomes a timed ``caption`` node
    carrying ``text``/``style_id``/``font_family``/``words``/``motion`` —
    the same fields the v1 ASS writer consumes. Full-plan captions stack
    onto the base like overlays; partial captions stay standalone (timing
    intact) with a ``block`` until a slice/composite pass exists.
    """
    plan_len = range_end - range_start
    for track in project.tracks:
        if track.type != "text":
            continue
        clips = sorted((c for c in track.clips if c.enabled),
                       key=lambda c: (c.start_frame, c.id))
        for clip in clips:
            if not clip.text.strip():
                continue
            window = _clip_window(clip, range_start, range_end)
            if window is None:
                continue
            start, duration, _src_in, _src_out = window
            node = IRNodeV2(
                id=clip.id, kind="caption",
                params={
                    "clip_id": clip.id,
                    "text": clip.text,
                    "style_id": clip.style_id,
                    "font_family": clip.font_family,
                    "words": [dict(w) for w in (clip.words or [])],
                    "motion": dict(clip.motion or {}),
                },
                start_frame=start, duration_frames=duration,
                alpha_mode="straight",
            )
            nodes.append(node)
            if start == 0 and duration == plan_len:
                blend = IRNodeV2(
                    id=f"blend_{clip.id}", kind="blend",
                    inputs={"base": base.id, "over": node.id},
                    start_frame=start, duration_frames=duration,
                )
                nodes.append(blend)
                base = blend
            else:
                diagnostics.append(_diag(
                    "CAPTION_WINDOW_NOT_LOWERED", "block", clip.id,
                    f"caption clip {clip.id} covers plan frames {start}.."
                    f"{start + duration} of {plan_len}; v2 cannot preserve "
                    "base frames outside a caption window yet",
                    "flatten partial captions in v1 or wait for a slice/"
                    "composite lowering pass",
                ))
    return base


def _adjustment_entries(project: Project,
                        extra: list[Clip] | None = None,
                        ) -> list[Clip]:
    """Nested-mount adjustments first, then direct tracks (v1 order)."""
    ordered = list(extra or [])
    for track in project.tracks:
        if track.type != "adjustment":
            continue
        ordered.extend(sorted(
            (c for c in track.clips if c.enabled),
            key=lambda c: (c.start_frame, c.id)))
    return ordered


def _lower_adjustments(project: Project, base: IRNodeV2,
                       nodes: list[IRNodeV2], diagnostics: list[Diagnostic],
                       *, range_start: int, range_end: int,
                       extra: list[Clip] | None = None) -> IRNodeV2:
    """Lower adjustment clips to full-frame ``adjustment`` filters.

    Full-plan grades chain onto the base (duration-preserving, like the v1
    filter); partial grades stay fanned out from the base with a ``block``.
    """
    plan_len = range_end - range_start
    for clip in _adjustment_entries(project, extra):
        window = _clip_window(clip, range_start, range_end)
        if window is None:
            continue
        start, duration, _src_in, _src_out = window
        node = IRNodeV2(
            id=clip.id, kind="adjustment",
            inputs={"frame": base.id},
            params={
                "clip_id": clip.id,
                "effects": [e.model_dump() for e in clip.effects],
                "transform": dict(clip.transform or {}),
            },
            start_frame=start, duration_frames=duration,
        )
        nodes.append(node)
        if start == 0 and duration == plan_len:
            base = node
        else:
            diagnostics.append(_diag(
                "ADJUSTMENT_WINDOW_NOT_LOWERED", "block", clip.id,
                f"adjustment clip {clip.id} covers plan frames {start}.."
                f"{start + duration} of {plan_len}; v2 cannot preserve "
                "base frames outside a grade window yet",
                "flatten partial grades in v1 or wait for a slice/"
                "composite lowering pass",
            ))
    return base


#: Transition ids the v2 plan->slice adapter executes honestly. Only the
#: v1-native ``transition.crossfade`` maps to a real ffmpeg xfade; aliases
#: (``crossfade``/``tx.crossfade``) are accepted by the slice's CPU tests
#: but v1 never folds them, so the adapter must not consume them. The
#: subset relation to ``executor_v2_video._CROSSFADE_IDS`` is pinned by
#: ``tests/test_wave7_plan_to_slice.py``.
_ADAPTER_XFADE_IDS = frozenset({"transition.crossfade"})


def _transition_executable(tr: Transition, left: IRNodeV2 | None,
                           right: IRNodeV2 | None) -> bool:
    """Whether the plan->slice adapter consumes this transition exactly.

    Crossfade-family only, with clean params, a positive overlap, and both
    handles exceeding the overlap (the slice refuses ``<=`` handles with
    SCHEMA where v1 would silently cut). Anything else keeps the
    project-level block.
    """
    if tr.id not in _ADAPTER_XFADE_IDS:
        return False
    if dict(tr.params or {}):
        return False
    d = tr.duration_frames
    if isinstance(d, bool) or not isinstance(d, int) or d <= 0:
        return False
    if left is None or right is None:
        return False
    return left.duration_frames > d and right.duration_frames > d


def _lower_transitions(project: Project, lowered: dict[str, str],
                       nodes: list[IRNodeV2],
                       diagnostics: list[Diagnostic]) -> bool:
    """Capture project transitions as overlap ``transition`` nodes.

    ``a`` is the left tail, ``b`` the right head, and the node range is the
    overlap window — the v1 xfade rule
    (``out = A[0:da-d] + xfade(A_tail, B_head) + B[d:]`` shrinks output by
    ``d``). Endpoints outside the lowered range (or range edge) are skipped
    silently. Returns True when the project-level block must stay: any
    emitted transition the plan->slice adapter cannot consume exactly.

    ``diagnostics`` is otherwise untouched: the project-level block is
    emitted by lower_project.
    """
    del diagnostics  # project-level block is emitted by lower_project.
    by_id = {node.id: node for node in nodes}
    keep_block = False
    for tr in project.transitions:
        left = by_id.get(lowered.get(tr.left_clip_id, ""))
        right = by_id.get(lowered.get(tr.right_clip_id, ""))
        if left is None or right is None:
            continue
        d = max(int(tr.duration_frames), 0)
        start = max(left.start_frame, right.start_frame - d)
        node = IRNodeV2(
            id=f"tr_{tr.left_clip_id}_{tr.right_clip_id}", kind="transition",
            inputs={"a": left.id, "b": right.id},
            params={
                "transition_id": tr.id,
                "effect_id": tr.id,
                "duration_frames": d,
                "left_clip_id": tr.left_clip_id,
                "right_clip_id": tr.right_clip_id,
                "transition_params": dict(tr.params or {}),
                "native_xfade": NATIVE_XFADE.get(tr.id),
                "overlap": True,
            },
            start_frame=start,
            duration_frames=max(right.start_frame - start, 0),
        )
        nodes.append(node)
        if not _transition_executable(tr, left, right):
            keep_block = True
    return keep_block


def lower_project(project: Project, *, asset_meta: dict | None = None,
                  range_start: int = 0,
                  range_end: int | None = None,
                  sequences: dict[str, Project] | None = None,
                  delivery: dict | None = None,
                  ) -> tuple[RenderPlanV2, list[dict]]:
    """Lower one flat project to a validated ``RenderPlanV2`` plus diagnostics.

    ``range_start``/``range_end`` select a half-open project interval; plan
    times are range-relative (plan frame 0 == project frame ``range_start``).
    The default range is the full project. ``sequences`` maps project id to
    :class:`Project` for nested-mount inline (``None`` keeps the legacy
    skip + ``block``). ``delivery`` is carried verbatim onto the
    ``encode``/``mux`` params for profile parity. ``validate_plan`` runs
    before return and its ``SCHEMA``/``PORT_MISMATCH`` exceptions propagate:
    this function never hands back an invalid graph.
    """
    range_start, range_end = _resolve_range(project, range_start, range_end)
    diagnostics: list[Diagnostic] = []

    # Transition verdict arrives from _lower_transitions below (handle check
    # needs lowered node durations); the project-level block is conditional.
    if project.audio_duck:
        diagnostics.append(_diag(
            "UNSUPPORTED_FEATURE", "block", None,
            "project-level voice/music ducking is not lowered to RenderIR v2",
            "bake the ducking in v1 until the v2 audio policy node exists",
        ))
    if project.audio_loudness:
        diagnostics.append(_diag(
            "UNSUPPORTED_FEATURE", "block", None,
            "project-level loudness normalization is not lowered to "
            "RenderIR v2",
            "bake loudness in v1 until the v2 master-bus node exists",
        ))

    nested_overlays: list[Clip] = []
    nested_audios: list[Clip] = []
    nested_adjustments: list[Clip] = []

    nodes, base, lowered = _lower_base(
        project, asset_meta, diagnostics,
        range_start=range_start, range_end=range_end,
        sequences=sequences,
        nested_overlays=nested_overlays,
        nested_audios=nested_audios,
        nested_adjustments=nested_adjustments,
    )
    beds: list[tuple[tuple[int, int, str], Clip]] = []
    base = _lower_overlays(
        project, asset_meta, base, nodes, diagnostics,
        range_start=range_start, range_end=range_end,
        extra=nested_overlays, beds=beds,
    )
    base = _lower_captions(
        project, base, nodes, diagnostics,
        range_start=range_start, range_end=range_end,
    )
    base = _lower_adjustments(
        project, base, nodes, diagnostics,
        range_start=range_start, range_end=range_end,
        extra=nested_adjustments,
    )
    tr_blocked = _lower_transitions(project, lowered, nodes, diagnostics)
    if tr_blocked:
        diagnostics.append(_diag(
            "UNSUPPORTED_FEATURE", "block", None,
            f"{len(project.transitions)} transition(s) are not lowered to "
            "RenderIR v2",
            "remove transitions or render through v1 until the v2 transition "
            "pass exists",
        ))

    # A range may extend past the last base entry (trailing gap). Pad the base
    # chain with black so the graph covers the full resolved range; an overrun
    # (base_end > plan_len) is left visible rather than silently shrunk.
    plan_len = range_end - range_start
    base_end = base.start_frame + base.duration_frames
    if base_end < plan_len:
        tail = IRNodeV2(
            id=f"black_tail_{base_end}_{plan_len}", kind="color_source",
            params={"color": BLACK}, start_frame=base_end,
            duration_frames=plan_len - base_end,
        )
        nodes.append(tail)
        base = IRNodeV2(
            id=f"concat_tail_{base_end}_{plan_len}", kind="concat",
            inputs={"a": base.id, "b": tail.id},
            start_frame=base.start_frame,
            duration_frames=base.duration_frames + tail.duration_frames,
        )
        nodes.append(base)

    audio_nodes, decodes, _audio_lowered, clip_tracks = _lower_audio(
        project, diagnostics, range_start=range_start, range_end=range_end,
        extra=nested_audios, beds=beds, asset_meta=asset_meta,
        bed_ids=frozenset(clip.id for _, clip in beds),
    )
    audio = _chain_audio_policy(
        project, decodes, clip_tracks, audio_nodes, diagnostics)
    nodes.extend(audio_nodes)

    base_end = base.start_frame + base.duration_frames
    encode_params = {"delivery": dict(delivery)} if delivery else {}
    encode = IRNodeV2(
        id="encode", kind="encode", inputs={"frame": base.id},
        params=encode_params,
        start_frame=0, duration_frames=max(base_end, 1),
    )
    mux_inputs = {"video": "encode"}
    mux_params = {"delivery": dict(delivery)} if delivery else {}
    mux_end = encode.duration_frames
    if audio is not None:
        mux_inputs["audio"] = audio.id
        mux_end = max(mux_end, audio.start_frame + audio.duration_frames)
    mux = IRNodeV2(
        id="mux", kind="mux", inputs=mux_inputs,
        params=mux_params,
        start_frame=0, duration_frames=max(mux_end, 1),
    )
    nodes.extend([encode, mux])

    plan = RenderPlanV2(
        project_revision=project.revision,
        width=project.canvas.width,
        height=project.canvas.height,
        timebase=project.timebase,
        nodes=nodes,
        outputs=["mux"],
        diagnostics=[],
    )
    validate_plan(plan)
    return plan, diagnostics

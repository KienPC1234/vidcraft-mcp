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
* Nested ``sequence_id`` clips are skipped.  VCM clips emit a ``code_scene`` /
  ``code_overlay`` node for shape validation but are always blocked: the v2
  executor has no browser stage yet.  The working hybrid path is v1
  ``render_preview``/``render_export`` plus ``prepare_codevideo_project``.
* Transitions, effects, masks, motion, speed curves, non-identity transforms,
  text/caption tracks and adjustment tracks are not lowered.
* A trailing gap inside a range is padded with black so the graph covers the
  full resolved range. A base overrun (``base_end > plan_len``) is left visible
  instead of being silently shrunk.
"""
from __future__ import annotations

from typing import Any

from vidcraft.domain.errors import err
from vidcraft.domain.models import Clip, Project
from vidcraft.render.ir_v2 import IRNodeV2, RenderPlanV2, validate_plan

BLACK = "#000000"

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


def _unsupported_features(clip: Clip) -> list[str]:
    """Named clip features this lowerer does not implement yet."""
    features: list[str] = []
    if clip.effects:
        features.append("effects")
    if clip.masks:
        features.append("masks")
    if clip.motion:
        features.append("motion")
    if clip.speed != 1.0:
        features.append("speed")
    if clip.transform:
        features.append("transform")
    if clip.speed_curve:
        features.append("speed_curve")
    return features


def _report_unsupported_clip(clip: Clip, diagnostics: list[Diagnostic]) -> None:
    features = _unsupported_features(clip)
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
    if not features:
        return
    diagnostics.append(_diag(
        "UNSUPPORTED_FEATURE", "block", clip.id,
        f"v2 lowering does not implement {', '.join(features)} on audio clip "
        f"{clip.id}; the decode node is emitted without them",
        "bake the envelope/effects in v1 (or wait for v2 audio lowering) "
        "before expecting an executable plan",
    ))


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
            "speed": clip.speed,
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


def _lower_base(project: Project, asset_meta: dict | None,
                diagnostics: list[Diagnostic], *, range_start: int,
                range_end: int) -> tuple[list[IRNodeV2], IRNodeV2]:
    span = range_end - range_start
    video_tracks = [t for t in project.tracks if t.type == "video"]
    if not video_tracks:
        black = _black_node(span)
        return [black], black

    base_track = video_tracks[0]
    for ignored in video_tracks[1:]:
        diagnostics.append(_diag(
            "UNSUPPORTED_FEATURE", "warn", None,
            f"only the first video track ({base_track.id}) is lowered; "
            f"track {ignored.id} is ignored",
            "flatten or merge the extra video tracks in v1 before compiling v2",
        ))

    entries: list[IRNodeV2] = []
    cursor = 0
    clips = sorted((c for c in base_track.clips if c.enabled),
                   key=lambda c: (c.start_frame, c.id))
    for clip in clips:
        window = _clip_window(clip, range_start, range_end)
        if window is None:
            continue  # outside the requested range: do not emit or diagnose
        start, duration, src_in, src_out = window

        if clip.sequence_id:
            diagnostics.append(_diag(
                "UNSUPPORTED_FEATURE", "block", clip.id,
                f"nested sequence mount {clip.sequence_id} on clip {clip.id} "
                "is not lowered to RenderIR v2",
                "inline or flatten the sequence in v1 for now",
            ))
            cursor = max(cursor, start + duration)
            continue

        if start > cursor:
            entries.append(IRNodeV2(
                id=f"gap_{cursor}_{start}", kind="color_source",
                params={"color": BLACK},
                start_frame=cursor,
                duration_frames=start - cursor,
            ))

        _report_unsupported_clip(clip, diagnostics)
        node = _source_node(
            clip, asset_meta, diagnostics, overlay=False,
            start_frame=start, duration_frames=duration,
            src_in=src_in, src_out=src_out,
        )
        if node is None:
            diagnostics.append(_diag(
                "UNSUPPORTED_FEATURE", "block", clip.id,
                f"clip {clip.id} has no asset_id or vcm source",
                "assign an ingested asset or a built .vcm module to the clip",
            ))
        else:
            entries.append(node)
        cursor = max(cursor, start + duration)

    if not entries:
        black = _black_node(span)
        return [black], black

    nodes, tail = _concat_chain(entries)
    return nodes, tail


def _lower_overlays(project: Project, asset_meta: dict | None, base: IRNodeV2,
                    nodes: list[IRNodeV2], diagnostics: list[Diagnostic], *,
                    range_start: int, range_end: int) -> IRNodeV2:
    plan_len = range_end - range_start
    for track in project.tracks:
        if track.type != "overlay":
            continue
        clips = sorted((c for c in track.clips if c.enabled),
                       key=lambda c: (c.start_frame, c.id))
        for clip in clips:
            window = _clip_window(clip, range_start, range_end)
            if window is None:
                continue  # outside the requested range: not emitted/diagnosed
            start, duration, src_in, src_out = window

            if start != 0 or duration != plan_len:
                # blend only carries the overlap window, and the graph has no
                # slice node yet: base frames before/after a partial overlay
                # would be dropped. Stacking full-plan overlays is fine.
                diagnostics.append(_diag(
                    "OVERLAY_WINDOW_NOT_LOWERED", "block", clip.id,
                    f"overlay clip {clip.id} covers plan frames {start}.."
                    f"{start + duration} of {plan_len}; v2 cannot preserve "
                    "base frames outside an overlay window yet",
                    "flatten partial overlays in v1 or wait for a slice/"
                    "composite lowering pass",
                ))

            if clip.sequence_id:
                diagnostics.append(_diag(
                    "UNSUPPORTED_FEATURE", "block", clip.id,
                    f"nested sequence mount {clip.sequence_id} on overlay "
                    f"clip {clip.id} is not lowered to RenderIR v2",
                    "inline or flatten the sequence in v1 for now",
                ))
                continue

            _report_unsupported_clip(clip, diagnostics)
            over = _source_node(
                clip, asset_meta, diagnostics, overlay=True,
                start_frame=start, duration_frames=duration,
                src_in=src_in, src_out=src_out,
            )
            if over is None:
                diagnostics.append(_diag(
                    "UNSUPPORTED_FEATURE", "block", clip.id,
                    f"overlay clip {clip.id} has no asset_id or vcm source",
                    "assign an ingested asset or a built .vcm module to the clip",
                ))
                continue

            nodes.append(over)
            blend = IRNodeV2(
                id=f"blend_{clip.id}", kind="blend",
                inputs={"base": base.id, "over": over.id},
                start_frame=start,
                duration_frames=duration,
            )
            nodes.append(blend)
            base = blend
    return base


def _lower_audio(project: Project, diagnostics: list[Diagnostic], *,
                 range_start: int,
                 range_end: int) -> tuple[list[IRNodeV2], IRNodeV2 | None]:
    ordered: list[tuple[int, int, str, Clip]] = []
    for track_index, track in enumerate(project.tracks):
        if track.type != "audio" or track.muted:
            continue
        for clip in track.clips:
            if clip.enabled:
                ordered.append((clip.start_frame, track_index, clip.id, clip))
    ordered.sort(key=lambda row: (row[0], row[1], row[2]))

    nodes: list[IRNodeV2] = []
    tail: IRNodeV2 | None = None
    mixed = 0
    for _, _, _, clip in ordered:
        window = _clip_window(clip, range_start, range_end)
        if window is None:
            continue  # outside the requested range: not emitted/diagnosed
        start, duration, src_in, _src_out = window

        if clip.sequence_id:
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
                "src_in": src_in,
                "gain_db": clip.gain_db,
                "speed": clip.speed,
                "eq": dict(clip.eq or {}),
                "layout": clip.audio_layout,
                "fade_in_frames": clip.fade_in_frames,
                "fade_out_frames": clip.fade_out_frames,
                "audio_space": dict(clip.audio_space or {}),
            },
            start_frame=start,
            duration_frames=duration,
        )
        nodes.append(node)
        if tail is None:
            tail = node
            continue

        mixed += 1
        start = min(tail.start_frame, node.start_frame)
        end = max(tail.start_frame + tail.duration_frames,
                  node.start_frame + node.duration_frames)
        mix = IRNodeV2(
            id=f"audio_mix_{mixed}", kind="audio_mix",
            inputs={"a": tail.id, "b": node.id},
            start_frame=start, duration_frames=max(end - start, 0),
        )
        nodes.append(mix)
        tail = mix
    return nodes, tail


def _report_unlowered_tracks(project: Project,
                             diagnostics: list[Diagnostic]) -> None:
    for track in project.tracks:
        if track.type == "text":
            if any(c.enabled and c.text.strip() for c in track.clips):
                diagnostics.append(_diag(
                    "UNSUPPORTED_FEATURE", "warn", None,
                    f"text track {track.id} has enabled text but text_ass is "
                    "not lowered to RenderIR v2",
                    "keep captions in v1 until a caption node is implemented",
                ))
        elif track.type == "adjustment":
            if any(c.enabled for c in track.clips):
                diagnostics.append(_diag(
                    "UNSUPPORTED_FEATURE", "warn", None,
                    f"adjustment track {track.id} is not lowered to RenderIR v2",
                    "bake the grade per clip in v1 for now",
                ))


def lower_project(project: Project, *, asset_meta: dict | None = None,
                   range_start: int = 0,
                   range_end: int | None = None) -> tuple[RenderPlanV2, list[dict]]:
    """Lower one flat project to a validated ``RenderPlanV2`` plus diagnostics.

    ``range_start``/``range_end`` select a half-open project interval; plan
    times are range-relative (plan frame 0 == project frame ``range_start``).
    The default range is the full project. ``validate_plan`` runs before return
    and its ``SCHEMA``/``PORT_MISMATCH`` exceptions propagate: this function
    never hands back an invalid graph.
    """
    range_start, range_end = _resolve_range(project, range_start, range_end)
    diagnostics: list[Diagnostic] = []

    if project.transitions:
        diagnostics.append(_diag(
            "UNSUPPORTED_FEATURE", "block", None,
            f"{len(project.transitions)} transition(s) are not lowered to "
            "RenderIR v2",
            "remove transitions or render through v1 until the v2 transition "
            "pass exists",
        ))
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

    _report_unlowered_tracks(project, diagnostics)

    nodes, base = _lower_base(
        project, asset_meta, diagnostics,
        range_start=range_start, range_end=range_end,
    )
    base = _lower_overlays(
        project, asset_meta, base, nodes, diagnostics,
        range_start=range_start, range_end=range_end,
    )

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

    audio_nodes, audio = _lower_audio(
        project, diagnostics, range_start=range_start, range_end=range_end,
    )
    nodes.extend(audio_nodes)

    base_end = base.start_frame + base.duration_frames
    encode = IRNodeV2(
        id="encode", kind="encode", inputs={"frame": base.id},
        start_frame=0, duration_frames=max(base_end, 1),
    )
    mux_inputs = {"video": "encode"}
    mux_end = encode.duration_frames
    if audio is not None:
        mux_inputs["audio"] = audio.id
        mux_end = max(mux_end, audio.start_frame + audio.duration_frames)
    mux = IRNodeV2(
        id="mux", kind="mux", inputs=mux_inputs,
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

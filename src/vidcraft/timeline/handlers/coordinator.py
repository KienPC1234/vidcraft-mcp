"""Coordinator: apply_ops dispatch + final invariants (only place mutating a clone)."""
from __future__ import annotations

from vidcraft.domain import errors as E
from vidcraft.domain.models import Project

from .audio import (
    handle_set_audio_clean,
    handle_set_audio_space,
    handle_set_channels,
    handle_set_ducking,
    handle_set_eq,
    handle_set_gain,
    handle_set_loudness,
)
from .clips import (
    handle_duplicate_clip,
    handle_image_adjust,
    handle_insert_clip,
    handle_move_clip,
    handle_remove_clip,
    handle_remove_silence,
    handle_replace_clip,
    handle_ripple_delete,
    handle_split_at,
    handle_trim,
)
from .context import OpCtx
from .edit import (
    handle_jcut,
    handle_multicam_cut,
    handle_multicam_group,
    handle_roll,
    handle_slide,
    handle_slip,
)
from .effects import (
    handle_clear_clip_matte,
    handle_mask_track_add,
    handle_mask_track_clear,
    handle_remove_effect,
    handle_set_clip_matte,
    handle_set_effect,
    handle_set_transition,
)
from .motion import (
    handle_motion_add,
    handle_motion_clear,
    handle_set_fade,
    handle_set_layout,
    handle_set_speed,
    handle_set_speed_curve,
    handle_set_transform,
)
from .structure import (
    handle_add_track,
    handle_add_vcm_clip,
    handle_mount_sequence,
    handle_move_track,
    handle_remove_track,
    handle_set_lock,
    handle_set_track_mute,
    handle_set_vcm_binding,
    handle_set_template_meta,
    handle_set_vcm_module,
    handle_set_vcm_props,
)
from .text import (
    handle_add_marker,
    handle_add_text,
    handle_caption_words,
    handle_import_srt,
    handle_set_caption_font,
    handle_set_text,
)


def apply_ops(project: Project, ops: list) -> tuple[Project, dict]:
    """Apply ops on a clone. Returns (new_project, impact). Raises DomainError."""
    from vidcraft.timeline.invariants import validate_project

    nxt: Project = project.model_copy(deep=True)
    ctx = OpCtx(nxt=nxt)

    op_ctx = {"index": -1, "kind": "?"}
    try:
        for op_index, op in enumerate(ops):
            op_ctx["index"] = op_index
            kind = op.op if isinstance(op, object) and hasattr(op, "op") else op.get("op")
            op_ctx["kind"] = kind if isinstance(kind, str) else str(kind)

            if kind == "insert_clip":
                handle_insert_clip(ctx, op)
            elif kind == "remove_clip":
                handle_remove_clip(ctx, op)
            elif kind == "split_at":
                handle_split_at(ctx, op)
            elif kind == "trim":
                handle_trim(ctx, op, kind)
            elif kind == "move_clip":
                handle_move_clip(ctx, op, kind)
            elif kind == "set_gain":
                handle_set_gain(ctx, op, kind)
            elif kind == "set_effect":
                handle_set_effect(ctx, op, kind)
            elif kind == "remove_effect":
                handle_remove_effect(ctx, op, kind)
            elif kind == "set_transition":
                handle_set_transition(ctx, op)
            elif kind == "add_text":
                handle_add_text(ctx, op)
            elif kind == "set_text":
                handle_set_text(ctx, op)
            elif kind == "replace_clip":
                handle_replace_clip(ctx, op)
            elif kind == "duplicate_clip":
                handle_duplicate_clip(ctx, op)
            elif kind == "add_marker":
                handle_add_marker(ctx, op)
            elif kind == "set_speed":
                handle_set_speed(ctx, op)
            elif kind == "set_speed_curve":
                handle_set_speed_curve(ctx, op)
            elif kind == "set_fade":
                handle_set_fade(ctx, op)
            elif kind == "set_transform":
                handle_set_transform(ctx, op)
            elif kind == "set_layout":
                handle_set_layout(ctx, op)
            elif kind == "set_lock":
                handle_set_lock(ctx, op)
            elif kind == "add_track":
                handle_add_track(ctx, op)
            elif kind == "remove_track":
                handle_remove_track(ctx, op)
            elif kind == "move_track":
                handle_move_track(ctx, op)
            elif kind == "set_track_mute":
                handle_set_track_mute(ctx, op)
            elif kind == "image_adjust":
                handle_image_adjust(ctx, op)
            elif kind == "import_srt":
                handle_import_srt(ctx, op)
            elif kind == "ripple_delete":
                handle_ripple_delete(ctx, op)
            elif kind == "remove_silence":
                handle_remove_silence(ctx, op)
            elif kind == "slip":
                handle_slip(ctx, op)
            elif kind == "slide":
                handle_slide(ctx, op)
            elif kind == "roll":
                handle_roll(ctx, op)
            elif kind == "set_eq":
                handle_set_eq(ctx, op)
            elif kind == "set_ducking":
                handle_set_ducking(ctx, op)
            elif kind == "set_loudness":
                handle_set_loudness(ctx, op)
            elif kind == "motion_add":
                handle_motion_add(ctx, op)
            elif kind == "motion_clear":
                handle_motion_clear(ctx, op)
            elif kind == "caption_words":
                handle_caption_words(ctx, op)
            elif kind == "set_channels":
                handle_set_channels(ctx, op)
            elif kind == "set_audio_space":
                handle_set_audio_space(ctx, op)
            elif kind == "set_audio_clean":
                handle_set_audio_clean(ctx, op)
            elif kind == "mount_sequence":
                handle_mount_sequence(ctx, op)
            elif kind == "add_vcm_clip":
                handle_add_vcm_clip(ctx, op)
            elif kind == "set_vcm_props":
                handle_set_vcm_props(ctx, op)
            elif kind == "set_vcm_binding":
                handle_set_vcm_binding(ctx, op)
            elif kind == "set_vcm_module":
                handle_set_vcm_module(ctx, op)
            elif kind == "multicam_group":
                handle_multicam_group(ctx, op)
            elif kind == "multicam_cut":
                handle_multicam_cut(ctx, op)
            elif kind == "mask_track_add":
                handle_mask_track_add(ctx, op)
            elif kind == "mask_track_clear":
                handle_mask_track_clear(ctx, op)
            elif kind == "set_clip_matte":
                handle_set_clip_matte(ctx, op)
            elif kind == "clear_clip_matte":
                handle_clear_clip_matte(ctx, op)
            elif kind == "set_caption_font":
                handle_set_caption_font(ctx, op)
            elif kind == "jcut":
                handle_jcut(ctx, op)
            elif kind == "set_template_meta":
                handle_set_template_meta(ctx, op)
            else:
                raise E.err("UNSUPPORTED", f"Unknown op {kind}", location={})

        validate_project(nxt)
    except E.DomainError as _e:
        _loc = _e.payload.setdefault("location", {})
        _loc.setdefault("op_index", op_ctx["index"])
        _loc.setdefault("op", op_ctx["kind"])
        raise
    impact = {
        "touched": ctx.touched,
        "duration_frames": nxt.duration_frames(),
        "tracks": len(nxt.tracks),
        "asset_edits": ctx.asset_edits,
        "snapped": ctx.snapped,
    }
    return nxt, impact

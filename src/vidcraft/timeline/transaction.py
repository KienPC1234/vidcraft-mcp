"""Atomic timeline transaction: all-or-nothing patch + dry-run + diff (master §7.3).

Facade: the implementation lives in :mod:`handlers` (coordinator + families)
and :mod:`invariants`. This module only re-exports the public entry point
plus legacy helpers so existing imports keep working with zero behavior change.
"""
from __future__ import annotations

from vidcraft.timeline.handlers.context import (  # noqa: F401
    clip_at as _clip_at,
    ensure_unlocked as _ensure_unlocked,
    must_find as _must_find,
    must_find_unlocked as _must_find_unlocked,
    new_id as _new_id,
    purge_clip_from_groups as _purge_clip_from_groups,
    require_vcm as _require_vcm,
    ripple_remove as _ripple_remove,
    snap_frame as _snap_frame,
    snap_tol as _snap_tol,
    split_clip as _split_clip,
    vcm_bindings as _vcm_bindings,
)
from vidcraft.timeline.handlers.coordinator import apply_ops
from vidcraft.timeline.handlers.validators import (  # noqa: F401
    GRADE_PROPS as _GRADE_PROPS,
    MOTION_RANGES as _MOTION_RANGES,
    TRANSFORM_RANGES as _TRANSFORM_RANGES,
    validate_keyframes as _validate_keyframes,
    validate_mask_track as _validate_mask_track,
    validate_silence_ranges as _validate_silence_ranges,
    validate_speed_curve as _validate_speed_curve,
    validate_transform as _validate_transform,
    validate_words as _validate_words,
)
from vidcraft.timeline.invariants import (  # noqa: F401
    check_no_overlap as _check_no_overlap,
    group_of as _group_of,
)

__all__ = [
    "apply_ops",
    "_clip_at",
    "_ensure_unlocked",
    "_must_find",
    "_must_find_unlocked",
    "_new_id",
    "_purge_clip_from_groups",
    "_require_vcm",
    "_ripple_remove",
    "_snap_frame",
    "_snap_tol",
    "_split_clip",
    "_vcm_bindings",
    "_GRADE_PROPS",
    "_MOTION_RANGES",
    "_TRANSFORM_RANGES",
    "_validate_keyframes",
    "_validate_mask_track",
    "_validate_silence_ranges",
    "_validate_speed_curve",
    "_validate_transform",
    "_validate_words",
    "_check_no_overlap",
    "_group_of",
]

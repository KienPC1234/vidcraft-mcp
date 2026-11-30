"""Canonical transition -> native ffmpeg xfade mapping (single source of truth).

Used by the render backend (which xfade to build) and by QA (which ids have
a tested native path vs hard-cut fallback). transition.cut needs no filter.
"""
from __future__ import annotations

NATIVE_XFADE: dict[str, str] = {
    "transition.crossfade": "fade",
    "transition.dip_to_black": "fadeblack",
    "transition.wipe_left": "wipeleft",
    "transition.wipe_right": "wiperight",
    "transition.wipe_up": "wipeup",
    "transition.wipe_down": "wipedown",
    "transition.slide_left": "slideleft",
    "transition.slide_right": "slideright",
}


def natives() -> set[str]:
    return set(NATIVE_XFADE) | {"transition.cut"}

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



def _applied_crossfade_entries(project) -> list[tuple[object, str, str, int, int]]:
    """Applied crossfade transitions with their Transition object."""
    vtrack = next((t for t in project.tracks if t.type == "video"), None)
    # Backend folds only the first video track's enabled clips; transitions
    # referencing overlay/audio/text clips are hard cuts and must not alter
    # the rendered caption clock or opt-in audio decisions.
    clips = {
        c.id: c for c in (vtrack.clips if vtrack is not None else [])
        if getattr(c, "enabled", True)
    }
    ordered = sorted(
        enumerate(project.transitions),
        key=lambda pair: (
            int(clips[pair[1].left_clip_id].start_frame)
            if pair[1].left_clip_id in clips else 10**12,
            pair[0],
        ),
    )
    out: list[tuple[object, str, str, int, int]] = []
    used_tail: set[str] = set()
    used_head: set[str] = set()
    for _idx, tr in ordered:
        if getattr(tr, "id", "") not in NATIVE_XFADE:
            continue
        d = int(getattr(tr, "duration_frames", 0) or 0)
        if d <= 0:
            continue
        if tr.left_clip_id in used_tail or tr.right_clip_id in used_head:
            continue
        left = clips.get(tr.left_clip_id)
        right = clips.get(tr.right_clip_id)
        if left is None or right is None:
            continue
        if not getattr(left, "enabled", True) or not getattr(right, "enabled", True):
            continue
        # Mount transitions never match the inlined nested segment ids at the
        # backend (m1~inner), so the V1 backend renders them as hard cuts.
        if getattr(left, "sequence_id", "") or getattr(right, "sequence_id", ""):
            continue
        if int(right.start_frame) != int(left.start_frame) + int(left.duration_frames):
            continue
        if int(left.duration_frames) <= d or int(right.duration_frames) <= d:
            continue
        out.append((tr, left.id, right.id, d,
                    int(left.start_frame) + int(left.duration_frames)))
        used_tail.add(left.id)
        used_head.add(right.id)
    return out


def applied_crossfade_transitions(project) -> list[tuple[str, str, int, int]]:
    """Crossfade transitions the v1 backend will fold, in application order.

    Returns ``(left_id, right_id, duration_frames, left_boundary_frame)``.
    Mirrors ``_apply_transitions`` core checks (native id, positive duration,
    enabled adjacent clips, strict handles ``duration > overlap``, one
    transition per clip side, no sequence-mount transitions) without
    rendering. Shared by caption timing QA and opt-in audio crossfade so
    diagnostics match the rendered clock.
    """
    return [(left, right, d, boundary)
            for _tr, left, right, d, boundary in _applied_crossfade_entries(project)]


def applied_audio_crossfade_track_links(project) -> dict[tuple[str, str], set[str]]:
    """Applied audio-crossfade pairs -> explicitly listed audio track ids."""
    links: dict[tuple[str, str], set[str]] = {}
    for tr, left, right, _d, _b in _applied_crossfade_entries(project):
        params = getattr(tr, "params", None) or {}
        if not bool(params.get("audio_crossfade")):
            continue
        links[(left, right)] = {
            str(tid) for tid in (params.get("audio_crossfade_tracks") or [])
        }
    return links


def applied_audio_crossfade_pairs(project) -> set[tuple[str, str]]:
    """Pairs whose opt-in audio_crossfade transition will actually fold."""
    return set(applied_audio_crossfade_track_links(project))

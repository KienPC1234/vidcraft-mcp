"""Preflight + post-export QA with severity gates (master §20). M1: static checks only."""

from __future__ import annotations

from vidcraft.domain.models import Project


def _effect_renders(effect_id: str) -> bool:
    """True when the backend has a tested implementation path for this id."""
    try:
        from vidcraft.effects.registry import load_catalog

        ef = load_catalog().get(effect_id)
        return bool(ef) and any(i.status == "tested" for i in ef.implementations)
    except Exception:  # noqa: BLE001 — QA never blocks on registry errors
        return True


def preflight(project: Project, assets: dict) -> dict:
    blocks: list[str] = []
    warns: list[str] = []
    if not project.tracks:
        blocks.append("EMPTY_PROJECT: no tracks")
    for t in project.tracks:
        for c in t.clips:
            if c.duration_frames <= 0:
                blocks.append(f"EMPTY_CLIP: {c.id}")
            if t.type == "video" and c.asset_id and c.asset_id not in assets:
                blocks.append(f"MISSING_ASSET: {c.id} -> {c.asset_id}")
            for e in c.effects:
                if e.id.startswith("shader.") or e.id.startswith("gpu."):
                    warns.append(f"GPU_EFFECT_NO_FALLBACK_YET: {c.id} {e.id}")
                elif not _effect_renders(e.id):
                    warns.append(f"EFFECT_NOT_RENDERED: {c.id} {e.id} renders as no-op in M1")
            # text overflow guard: >3 lines or >120 chars on one card likely overflows 9:16 safe
            if t.type == "text" and c.text:
                lines = c.text.split("\n")
                if len(lines) > 3 or any(len(x) > 60 for x in lines):
                    warns.append(f"TEXT_OVERFLOW_RISK: {c.id} ({len(lines)} lines) may exceed safe area")
    for tr in project.transitions:
        if tr.duration_frames < 0:
            blocks.append(f"BAD_TRANSITION: {tr.left_clip_id}->{tr.right_clip_id}")
        if tr.duration_frames > 0:
            # handle check: transition needs source handles on both sides (master §9.5)
            try:
                _l_track, left = project.find_clip(tr.left_clip_id)
                _r_track, right = project.find_clip(tr.right_clip_id)
                need = tr.duration_frames
                # M1 renders transitions as cuts, so insufficient handles = warn, not block
                if left.duration_frames < need or right.duration_frames < need:
                    warns.append(
                        f"TRANSITION_HANDLE_SHORT_M1_AS_CUT: {tr.left_clip_id}->{tr.right_clip_id} "
                        f"needs {need}f handles"
                    )
                else:
                    warns.append(
                        f"TRANSITION_AS_CUT_M1: {tr.left_clip_id}->{tr.right_clip_id} "
                        "rendered as cut; xfade lands in M4"
                    )
            except KeyError:
                blocks.append(f"BAD_TRANSITION_REF: {tr.left_clip_id}->{tr.right_clip_id}")
    # empty timeline guard
    if project.duration_frames() <= 0:
        blocks.append("EMPTY_TIMELINE: duration is 0")
    return {"ok": not blocks, "blocks": blocks, "warns": warns}

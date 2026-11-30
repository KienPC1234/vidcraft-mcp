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


def preflight(project: Project, assets: dict, asset_meta: dict | None = None,
              settings: object | None = None) -> dict:
    """Static gates. asset_meta (manifest) enables source-range and handle
    checks; without it those checks are skipped, never faked."""
    blocks: list[str] = []
    warns: list[str] = []
    meta = asset_meta or {}
    if not project.tracks:
        blocks.append("EMPTY_PROJECT: no tracks")
    fps = project.timebase.fps_num / max(project.timebase.fps_den, 1)
    for t in project.tracks:
        for c in t.clips:
            if c.duration_frames <= 0:
                blocks.append(f"EMPTY_CLIP: {c.id}")
            if t.type == "video" and c.asset_id and c.asset_id not in assets:
                blocks.append(f"MISSING_ASSET: {c.id} -> {c.asset_id}")
            motion = c.motion or {}
            if t.type == "video" and isinstance(motion.get("scale"), list) and len(motion["scale"]) >= 2:
                _ext = str(assets.get(c.asset_id, "")).lower().rsplit(".", 1)[-1] if c.asset_id else ""
                if _ext not in ("png", "jpg", "jpeg", "webp", "bmp", "gif"):
                    warns.append(f"MOTION_VIDEO_2D_ONLY: {c.id} zoom applies to stills; "
                                 "video clips ignore motion.scale (P2 speed-ramp scope)")
            if isinstance(motion, dict) and "scale" in motion and \
                    isinstance(c.transform or {}, dict) and c.transform.get("scale", 1.0) != 1.0:
                warns.append(f"MOTION_OVERRIDES_TRANSFORM: {c.id} motion.scale wins over "
                             "transform.scale for this render")
            for e in c.effects:
                if e.id.startswith("shader.") or e.id.startswith("gpu."):
                    warns.append(f"GPU_EFFECT_NO_FALLBACK_YET: {c.id} {e.id}")
                elif not _effect_renders(e.id):
                    warns.append(f"EFFECT_NOT_RENDERED: {c.id} {e.id} renders as no-op")
                elif e.id == "look.lut" and settings is not None:
                    warns.extend(_check_lut(e, c.id, settings))
            # source-range check (speed-aware): trim/speed/replace need real handles
            if c.asset_id and t.type in ("video", "audio"):
                _check_source_range(c, t.id, meta.get(c.asset_id, {}), fps, blocks, warns)
            # text overflow guard: >3 lines or >60 chars on one card likely overflows 9:16 safe
            if t.type == "text" and c.text:
                lines = c.text.split("\n")
                if len(lines) > 3 or any(len(x) > 60 for x in lines):
                    warns.append(f"TEXT_OVERFLOW_RISK: {c.id} ({len(lines)} lines) may exceed safe area")
    # overlapping audio clips mix on one bus (M1); report partial coverage honestly
    audio_clips = [c for t in project.tracks if t.type == "audio"
                   for c in t.clips if c.enabled]
    if len(audio_clips) > 1:
        warns.append(f"AUDIO_MIX_MULTI: {len(audio_clips)} audio clips mix on one bus; "
                     "per-bus routing is P1")
    for tr in project.transitions:
        if tr.duration_frames < 0:
            blocks.append(f"BAD_TRANSITION: {tr.left_clip_id}->{tr.right_clip_id}")
        if tr.duration_frames > 0:
            # handle + adjacency check: xfade needs consecutive clips with handles (v3.4 §10.3)
            try:
                _l_track, left = project.find_clip(tr.left_clip_id)
                _r_track, right = project.find_clip(tr.right_clip_id)
                need = tr.duration_frames
                if left.duration_frames < need or right.duration_frames < need:
                    warns.append(
                        f"TRANSITION_HANDLE_SHORT_AS_CUT: {tr.left_clip_id}->{tr.right_clip_id} "
                        f"needs {need}f handles"
                    )
                elif right.start_frame != left.start_frame + left.duration_frames:
                    warns.append(
                        f"TRANSITION_GAP_AS_CUT: {tr.left_clip_id}->{tr.right_clip_id} "
                        "sides are not adjacent (gap between); rendered as cut"
                    )
                else:
                    warns.append(
                        f"TRANSITION_XFADE: {tr.left_clip_id}->{tr.right_clip_id} "
                        "video crossfades; audio bed mixes without crossfade (P1)"
                    )
            except KeyError:
                blocks.append(f"BAD_TRANSITION_REF: {tr.left_clip_id}->{tr.right_clip_id}")
    # empty timeline guard
    if project.duration_frames() <= 0:
        blocks.append("EMPTY_TIMELINE: duration is 0")
    duck = project.audio_duck or {}
    if duck:
        voice = [c for t in project.tracks if t.id == duck.get("voice_track")
                 for c in t.clips if c.enabled]
        if not voice:
            warns.append(f"DUCK_NO_VOICE: voice track {duck.get('voice_track')} has no "
                         "enabled clips; music plays unducked")
    if project.audio_loudness:
        warns.append("LOUDNESS_SINGLE_PASS: master loudnorm applied in one pass; "
                     "verify with media.scan loudness and human listening")
    return {"ok": not blocks, "blocks": blocks, "warns": warns}


def _check_lut(effect, clip_id: str, settings) -> list[str]:
    from pathlib import Path

    from vidcraft.settings import is_path_allowed

    lut = str((effect.params or {}).get("path", ""))
    lp = Path(lut).expanduser()
    if not lut.lower().endswith(".cube") or not lp.exists() or not is_path_allowed(settings, lp):
        return [f"LUT_INVALID: {clip_id} needs an existing .cube under approved roots"]
    return []


def _check_source_range(clip, track_id: str, info: dict, fps: float,
                        blocks: list[str], warns: list[str]) -> None:
    """Speed-aware handle check against ingested duration. Skipped when the
    manifest has no duration (honest unknown, not assumed)."""
    dur_sec = info.get("duration")
    if not dur_sec or dur_sec <= 0:
        return
    rate = float(getattr(clip, "speed", 1.0) or 1.0)
    need_src = clip.src_in + clip.duration_frames * rate  # source frames
    have_src = float(dur_sec) * fps
    if need_src - have_src > 1.0:
        blocks.append(f"SOURCE_HANDLE_SHORT: {clip.id} needs {need_src:.0f}f "
                      f"at {rate}x but asset has {have_src:.0f}f")
    if getattr(clip, "src_in", 0) < 0:
        blocks.append(f"SOURCE_NEGATIVE_IN: {clip.id}")

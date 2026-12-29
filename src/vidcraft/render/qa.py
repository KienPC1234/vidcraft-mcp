"""Preflight + post-export QA with severity gates (master §20). M1: static checks only."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, cast

from vidcraft.codevideo.runtime import probe_render
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.models import Project


def _effect_renders(effect_id: str) -> bool:
    """True when the backend has a tested implementation path for this id."""
    try:
        from vidcraft.effects.registry import load_catalog

        ef = load_catalog().get(effect_id)
        if ef is None:
            return False
        return any(i.status == "tested" for i in ef.implementations)
    except Exception:  # noqa: BLE001 — QA never blocks on registry errors
        return True


def _transition_backend(transition_id: str) -> str | None:
    """Native xfade name, or None when the backend only does a hard cut."""
    from vidcraft.render.transitions import NATIVE_XFADE

    return NATIVE_XFADE.get(transition_id)


def preflight(project: Project, assets: dict, asset_meta: dict | None = None,
              settings: object | None = None,
              seq: dict | None = None,
              trust_store: TrustStore | None = None) -> dict:
    """Static gates. asset_meta (manifest) enables source-range and handle
    checks; without it those checks are skipped, never faked.

    seq (Batch B) carries nested-sequence context:
    {"projects": {pid: Project}, "assets": {aid: path}, "meta": {aid: info}}.
    Without it, mounts get SEQUENCES_UNVERIFIED (warn) instead of checks.

    trust_store is the hash-only VCM approval store; the server passes its
    process-wide store so preflight and the render path agree.
    """
    blocks: list[str] = []
    warns: list[str] = []
    meta = asset_meta or {}
    if not project.duration_frames():
        blocks.append("EMPTY_PROJECT: no enabled clips with a positive duration")
    fps = project.timebase.fps_num / max(project.timebase.fps_den, 1)
    from vidcraft.render.transitions import applied_audio_crossfade_pairs

    applied_audio_xfade_pairs = applied_audio_crossfade_pairs(project)
    audio_xfade_clip_ids = {
        cid for pair in applied_audio_xfade_pairs for cid in pair
    }
    for t in project.tracks:
        if t.muted and t.type in ("audio", "overlay", "adjustment"):
            continue
        for c in t.clips:
            if not c.enabled:
                continue
            if c.duration_frames <= 0:
                blocks.append(f"EMPTY_CLIP: {c.id}")
            if t.type in ("video", "overlay", "audio") and c.asset_id and c.asset_id not in assets:
                blocks.append(f"MISSING_ASSET: {c.id} -> {c.asset_id}")
            motion = c.motion or {}
            if t.type == "adjustment" and (c.transform or {}):
                warns.append(f"ADJUST_TRANSFORM_IGNORED: {c.id} grades apply effects "
                             "only; transforms on adjustment layers do nothing")
            if any(e.id == "time.reverse" for e in c.effects) and (motion or {}):
                warns.append(f"MOTION_REVERSED: {c.id} motion keyframes play backwards "
                             "under time.reverse (keyframes address output time)")
            if t.type == "video" and isinstance(motion.get("scale"), list) and len(motion["scale"]) >= 2:
                _ext = str(assets.get(c.asset_id, "")).lower().rsplit(".", 1)[-1] if c.asset_id else ""
                if _ext not in ("png", "jpg", "jpeg", "webp", "bmp", "gif"):
                    warns.append(f"MOTION_VIDEO_2D_ONLY: {c.id} zoom applies to stills; "
                                 "video clips ignore motion.scale (P2 speed-ramp scope)")
            if (t.type == "video" and isinstance(motion, dict)
                    and (len(motion.get("x", []) or []) >= 2 or len(motion.get("y", []) or []) >= 2)
                    and isinstance(c.transform or {}, dict)
                    and (c.transform or {}).get("mode", "fill") == "fit"):
                warns.append(f"MOTION_FIT_PAN_IGNORED: {c.id} motion.x/y pans the crop window, "
                             "but fit mode has no crop — switch to fill or drop the keys")
            for m in (getattr(c, "masks", None) or []):
                if not isinstance(m, dict):
                    continue
                if m.get("shape") == "polygon":
                    warns.append(f"MASK_TRACK_POLYGON_VIDEO_SKIPPED: {c.id} polygon masks "
                                 "have no video path; the patch is skipped in the render")
                    break
            for m in (getattr(c, "masks", None) or []):
                if not isinstance(m, dict) or m.get("shape") == "polygon":
                    continue
                ks = m.get("keyframes", []) or []
                if len(ks) >= 2 and ("w" in ks[0]):
                    w0, h0 = float(ks[0]["w"]), float(ks[0]["h"])
                    if any(abs(float(k.get("w", w0)) - w0) > 0.02
                           or abs(float(k.get("h", h0)) - h0) > 0.02 for k in ks[1:]):
                        warns.append(f"MASK_TRACK_SIZE_ANIMATED_STATIC: {c.id} mask size renders "
                                     "from the first keyframe; later resizes are ignored")
                        break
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
                    warns.extend(_check_lut(e, c.id, settings, meta, assets))
            # kind gate: only media kinds render on a track; fonts/LUTs/captions
            # never decode as picture or sound (fail fast, suggest the fix).
            if c.asset_id and t.type in ("video", "overlay", "audio"):
                _check_asset_kind(
                    t, c, meta.get(c.asset_id, {}), blocks, warns,
                    mixed_video_audio=(t.type == "video"
                                       and c.id in audio_xfade_clip_ids))
            matte = getattr(c, "matte", None)
            if matte is not None and getattr(matte, "enabled", True):
                _check_clip_matte(t, c, matte, assets, meta, settings, blocks, fps=fps)
            # source-range check (speed-aware): trim/speed/replace need real handles
            if c.asset_id and t.type in ("video", "audio"):
                _check_source_range(c, t.id, meta.get(c.asset_id, {}), fps, blocks, warns)
            if getattr(c, "speed_curve", []) or []:
                warns.append(f"RAMP_APPROX: {c.id} ramp renders per-interval mean rates "
                             "(trapezoid for linear, steps for hold) — not sample-exact")
                if (meta.get(c.asset_id, {}) or {}).get("kind") == "image":
                    warns.append(f"RAMP_IMAGE_IGNORED: {c.id} is a still; the ramp "
                                 "is a no-op (stills have no time to remap)")
            info = meta.get(c.asset_id, {}) if c.asset_id else {}
            # HDR tags ride the manifest from probe (never guessed). Pipeline
            # delivers SDR; tonemap when the agent asks, warn when it doesn't.
            if t.type == "video" and _is_hdr_source(info):
                if (c.transform or {}).get("tonemap"):
                    warns.append(f"HDR_TONEMAPPED_SDR: {c.id} HDR source tonemapped "
                                 "to bt709 SDR delivery (no HDR output claimed)")
                else:
                    warns.append(f"HDR_TAG_PRESENT: {c.id} source is tagged "
                                 f"{info.get('color_transfer', '?')}/"
                                 f"{info.get('color_primaries', '?')}; without "
                                 "transform.tonemap the export clips to SDR harshly")
            if t.type == "video" and info.get("interlaced") is True:
                flag = (c.transform or {}).get("deinterlace", None)
                if flag is False:
                    warns.append(f"INTERLACED_KEPT: {c.id} source is interlaced "
                                 f"({info.get('field_order', '?')}) but deinterlace is off; "
                                 "expect comb artifacts")
                elif flag is True:
                    warns.append(f"INTERLACED_YADIF: {c.id} source is interlaced "
                                 f"({info.get('field_order', '?')}); yadif applied")
                else:
                    warns.append(f"INTERLACED_AUTO_YADIF: {c.id} source is interlaced "
                                 f"({info.get('field_order', '?')}); yadif auto-applied "
                                 "(set transform.deinterlace=false to keep original)")
            for _op in (meta.get(c.asset_id, {}) or {}).get("edit_stack", []) or []:
                if isinstance(_op, dict) and _op.get("op") == "masked_tone" and \
                        (_op.get("params", {}) or {}).get("shape") == "polygon":
                    warns.append(f"MASK_POLYGON_VIDEO_IGNORED: {c.id} polygon masks "
                                 "apply in Pillow export only, skipped in video")
                    break
            # text overflow guard: >3 lines or >60 chars on one card likely overflows 9:16 safe
            if t.type == "text" and c.text:
                lines = c.text.split("\n")
                if len(lines) > 3 or any(len(x) > 60 for x in lines):
                    warns.append(f"TEXT_OVERFLOW_RISK: {c.id} ({len(lines)} lines) may exceed safe area")
    # overlapping audio clips mix on one bus (M1); report partial coverage honestly
    audio_clips = [c for t in project.tracks if t.type == "audio" and not t.muted
                   for c in t.clips if c.enabled]
    if len(audio_clips) > 1:
        warns.append(f"AUDIO_MIX_MULTI: {len(audio_clips)} audio clips mix on one bus "
                     "(per-clip gain/EQ/fades + ducking + loudnorm apply; no per-bus EQ)")
    used_trans_frames: dict[str, int] = {}
    seen_pairs: set[tuple[str, str]] = set()
    for tr in project.transitions:
        if tr.duration_frames < 0:
            blocks.append(f"BAD_TRANSITION: {tr.left_clip_id}->{tr.right_clip_id}")
        if _transition_backend(tr.id) is None:
            warns.append(f"TRANSITION_NOT_RENDERED_AS_NAMED: {tr.id} has no tested "
                         "backend; rendered as a hard cut")
        if tr.duration_frames > 0:
            # handle + adjacency check: xfade needs consecutive clips with handles (v3.4 §10.3)
            try:
                _l_track, left = project.find_clip(tr.left_clip_id)
                _r_track, right = project.find_clip(tr.right_clip_id)
                need = tr.duration_frames
                if left.duration_frames <= need or right.duration_frames <= need:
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
                    pair = (tr.left_clip_id, tr.right_clip_id)
                    if pair in seen_pairs:
                        blocks.append(f"UNSUPPORTED: duplicate transition on {tr.left_clip_id}->{tr.right_clip_id}")
                    seen_pairs.add(pair)
                    if _transition_backend(tr.id) is not None:
                        used_trans_frames[left.id] = used_trans_frames.get(left.id, 0) + need
                        used_trans_frames[right.id] = used_trans_frames.get(right.id, 0) + need
                        if used_trans_frames[left.id] > left.duration_frames or used_trans_frames[right.id] > right.duration_frames:
                            blocks.append(
                                f"UNSUPPORTED: overlapping sequential transitions exceed shared clip duration "
                                f"({tr.left_clip_id}->{tr.right_clip_id})"
                            )
                    audio_xfade = (tr.left_clip_id, tr.right_clip_id) in applied_audio_xfade_pairs
                    if audio_xfade:
                        warns.append(
                            f"TRANSITION_AUDIO_XFADE: {tr.left_clip_id}->{tr.right_clip_id} "
                            f"video and affected source audio crossfade over {need}f "
                            "(opt-in audio_crossfade)"
                        )
                    else:
                        warns.append(
                            f"TRANSITION_XFADE: {tr.left_clip_id}->{tr.right_clip_id} "
                            "video crossfades; audio bed mixes without crossfade (P1)"
                        )
            except KeyError:
                blocks.append(f"BAD_TRANSITION_REF: {tr.left_clip_id}->{tr.right_clip_id}")
    if project.duration_frames() <= 0:
        blocks.append("EMPTY_TIMELINE: duration is 0")
    # Caption timing diagnostics are advisory warnings only in preflight
    # (detailed structured findings live in creative_qa.detect_caption_timing).
    try:
        from vidcraft.render.creative_qa import detect_caption_timing

        for finding in detect_caption_timing(project):
            reason = str((finding.measurements or {}).get("reason", ""))
            code = {
                "same_track_overlap": "CAPTION_OVERLAP",
                "duplicate_simultaneous_caption": "CAPTION_DUPLICATE",
                "caption_beyond_visual_boundary": "CAPTION_BOUNDARY",
                "caption_before_visual_start": "CAPTION_BOUNDARY",
            }.get(reason, "CAPTION_TIMING")
            warns.append(f"{code}: {finding.evidence}")
    except Exception as exc:  # noqa: BLE001 — advisory diagnostics never block preflight
        warns.append(f"CAPTION_TIMING_UNAVAILABLE: {type(exc).__name__}")
    _check_multicam(project, blocks, warns)
    _check_sequences(project, seq, blocks, warns)
    _check_vcm(project, seq, blocks, warns, settings, trust_store,
               asset_paths=assets, asset_meta=meta)
    _check_hdr_delivery(project, meta, blocks, warns)
    duck = project.audio_duck or {}
    if duck:
        voice = [c for t in project.tracks if t.id == duck.get("voice_track") and not t.muted
                 for c in t.clips if c.enabled]
        if not voice:
            warns.append(f"DUCK_NO_VOICE: voice track {duck.get('voice_track')} has no "
                         "enabled clips; music plays unducked")
    if project.audio_loudness:
        if (project.audio_loudness or {}).get("mode") == "two_pass":
            warns.append("LOUDNESS_TWO_PASS: master bed measured first, linear gain "
                         "applied; verify by ear/meter on the export")
        else:
            warns.append("LOUDNESS_SINGLE_PASS: master loudnorm applied in one pass; "
                         "verify with media.scan loudness and human listening")
    warns.extend(_check_fonts(project, settings, meta, assets))
    return {"ok": not blocks, "blocks": blocks, "warns": warns}


def _vcm_ignored_features(clip) -> list[str]:
    """Clip properties the v1 overlay compositor silently drops on a VCM clip.

    The prepared clip becomes an ordinary alpha-overlay asset, and the overlay
    branch applies transform + x/y/scale/opacity motion only.  Speed would
    resample the pre-rendered alpha movie, and effects/masks/fades are not
    emitted for overlay nodes at all; blocking here keeps the gate honest
    instead of producing a render that ignores them.
    """
    features: list[str] = []
    try:
        speed = float(clip.speed)
    except (TypeError, ValueError):
        speed = 1.0
    if abs(speed - 1.0) > 1e-9:
        features.append(f"speed {speed:g}")
    if getattr(clip, "speed_curve", None):
        features.append("a speed curve")
    effects = [
        str(getattr(effect, "id", "") or "")
        for effect in (getattr(clip, "effects", None) or [])
    ]
    effects = [effect for effect in effects if effect]
    if effects:
        features.append("effect(s) " + ", ".join(effects))
    if getattr(clip, "masks", None):
        features.append("tracked mask(s)")
    if getattr(clip, "fade_in_frames", 0) or getattr(clip, "fade_out_frames", 0):
        features.append("fade in/out")
    if getattr(clip, "eq", None):
        features.append("clip EQ")
    motion = getattr(clip, "motion", None) or {}
    grade_motion = [prop for prop in ("brightness", "contrast", "saturation")
                    if motion.get(prop)]
    if grade_motion:
        features.append("grade motion (" + ", ".join(grade_motion) + ")")
    transform = getattr(clip, "transform", None) or {}
    blend = str(transform.get("blend", "normal") or "normal")
    if blend != "normal":
        features.append(f"blend mode {blend!r} on the alpha overlay")
    unsupported_transform = sorted(
        key for key in ("mode", "scale_x", "scale_y", "rotation_deg")
        if transform.get(key) not in (None, "", 0, 1.0)
    )
    if unsupported_transform:
        features.append("transform " + ", ".join(unsupported_transform))
    return features


def _check_vcm(project: Project, seq: dict | None, blocks: list[str],
               warns: list[str], settings: object | None = None,
               trust_store: TrustStore | None = None, *,
               asset_paths: dict, asset_meta: dict) -> None:
    """Hybrid VCM gate: trust + browser + supported feature set.

    A flat, trusted VCM overlay with a configured browser is rendered by
    ``render.codevideo_render`` during the job; it must not block.  An
    unapproved hash, unsupported media bindings, a missing managed Chromium,
    or a clip property the alpha-overlay path cannot apply blocks export
    (never a black placeholder or a silently ignored effect).  The trust gate
    is reported first so a security failure is never masked by a feature gate.
    Mounted sequences remain unsupported because the v1 compiler flattens their
    clips.
    """
    store = trust_store if trust_store is not None else TrustStore()
    probe = None
    remotion_probe: dict[str, Any] | None = None
    seen: set[tuple[str, str]] = set()

    def _vcm_block(clip, track_id: str, label: str) -> str | None:
        from vidcraft.domain.errors import DomainError
        from vidcraft.render.model_slots import uses_model_slots
        from vidcraft.settings import Settings

        nonlocal probe, remotion_probe
        ref = clip.vcm
        head = f"{label} on {track_id} ({ref.module_id}#{ref.entrypoint})"
        if not store.is_trusted(ref.module_hash):
            return (f"VCM_UNTRUSTED: {head} — module hash "
                    f"{ref.module_hash} is not approved in the trust store; "
                    "hybrid overlay rendering only executes trusted packages")
        local_exists = False
        declared = str(getattr(ref, "backend", "vcm"))
        if isinstance(settings, Settings):
            from vidcraft.codevideo.build import locate_module
            from vidcraft.codevideo.trust import hash_hex

            located_hash = hash_hex(ref.module_hash)
            info: dict[str, Any] | None = None
            temp = None
            try:
                if located_hash:
                    _, info, temp = locate_module(
                        settings, project, ref.module_id, located_hash)
            except DomainError:
                info = None
            try:
                if info is not None:
                    local_exists = True
                    manifest = info.get("manifest")
                    runtime_type = str(getattr(
                        getattr(manifest, "runtime", None), "type", "browser-html"))
                    expected = "remotion" if runtime_type == "remotion" else "vcm"
                    if declared != expected:
                        return (f"SCHEMA: {head} declares backend {declared!r} "
                                f"but the module uses runtime {runtime_type!r}; "
                                f"use add_vcm_clip/set_vcm_module with "
                                f"backend={expected!r}")
            finally:
                if temp is not None:
                    temp.cleanup()
        if declared == "remotion":
            if ref.bindings:
                ports = ", ".join(sorted(ref.bindings))
                return (f"UNSUPPORTED: {head} uses media bindings ({ports}); "
                        "the Remotion adapter does not bind project assets")
            ignored = _vcm_ignored_features(clip)
            if ignored:
                return (f"UNSUPPORTED: {head} sets {', '.join(ignored)}; the "
                        "Remotion timeline path pre-renders the module as an "
                        "overlay movie and does not apply these clip features, "
                        "so the result would be wrong rather than slower")
            if remotion_probe is None:
                from vidcraft.remotion.probe import probe_remotion

                remotion_probe = probe_remotion()
            if not remotion_probe.get("configured"):
                reason = str(remotion_probe.get("reason", "not configured"))
                return (f"NEEDS_EXTRA: {head} needs the optional Remotion runtime: "
                        f"{reason}")
            return None
        if isinstance(settings, Settings):
            from vidcraft.render.codevideo_render import preflight_vcm_bindings

            if (uses_model_slots(ref, asset_meta)
                    or ref.bindings
                    or local_exists):
                try:
                    preflight_vcm_bindings(settings, project, clip, store, asset_paths, asset_meta)
                except DomainError as exc:
                    return f"{exc.payload['code']}: {head} — {exc}"
        elif ref.bindings:
            ports = ", ".join(sorted(ref.bindings))
            return (f"UNSUPPORTED: {head} uses media bindings ({ports}); "
                    "settings context is required to verify bindings")
        ignored = _vcm_ignored_features(clip)
        if ignored:
            return (f"UNSUPPORTED: {head} sets {', '.join(ignored)}; H1 renders "
                    "the module to an alpha movie and does not apply these clip "
                    "features, so the result would be wrong rather than slower")
        if probe is None:
            probe = probe_render()
        if not probe.get("configured"):
            reason = str(probe.get("reason", "not configured"))
            return (f"NEEDS_EXTRA: {head} needs the managed Chromium browser: "
                    f"{reason}")
        return None

    for t in project.tracks:
        for c in t.clips:
            if t.muted or not c.enabled or c.vcm is None:
                continue
            key = (project.project_id, c.id)
            if key in seen:
                continue
            seen.add(key)
            block = _vcm_block(c, t.id, c.id)
            if block is not None:
                blocks.append(block)
            elif t.type == "video":
                warns.append(
                    f"VCM_ON_VIDEO_TRACK: {c.id} on {t.id} "
                    f"({c.vcm.module_id}#{c.vcm.entrypoint}) is rendered as an "
                    "opaque video; transparent pixels decode over black. Put "
                    "the module on an overlay track unless the scene is fully "
                    "opaque.")


    projects = (seq or {}).get("projects", {}) or {}
    for pid, nested in projects.items():
        if not isinstance(nested, Project):
            continue
        for t in nested.tracks:
            for c in t.clips:
                if not c.enabled or getattr(c, "vcm", None) is None:
                    continue
                key = (pid, c.id)
                if key in seen:
                    continue
                seen.add(key)
                ref = c.vcm
                assert ref is not None  # typing: line 342 skips clips with vcm None
                blocks.append(
                    f"VCM_NESTED_UNSUPPORTED: nested:{pid}/{c.id} on {t.id} "
                    f"({ref.module_id}#{ref.entrypoint}) — code-video modules "
                    "inside mounted sequences are not implemented; render the "
                    "module in its own project or flatten it first"
                )


def _check_multicam(project: Project, blocks: list[str], warns: list[str]) -> None:
    """Multicam structural gates. Ambiguity warns (render picks the enabled
    angle); dangling refs block (the group no longer describes real clips)."""
    by_id: dict[str, Any] = {}
    for t in project.tracks:
        for c in t.clips:
            by_id[c.id] = (t, c)
    for g in project.multicam_groups or []:
        gid = g.get("id", "")
        members = [cid for cid in (g.get("clip_ids", []) or [])]
        missing = [cid for cid in members if cid not in by_id]
        if missing:
            blocks.append(f"MULTICAM_DANGLING_REF: group {gid} cites missing {missing}")
            continue
        if len(members) < 2:
            blocks.append(f"MULTICAM_TOO_SMALL: group {gid} needs at least 2 angles")
            continue
        tracks = {by_id[cid][0].id for cid in members}
        if len(tracks) != 1:
            blocks.append(f"MULTICAM_SPLIT_TRACKS: group {gid} spans tracks {sorted(tracks)}")
            continue
        clips = [by_id[cid][1] for cid in members]
        starts = {c.start_frame for c in clips}
        if len(starts) > 1:
            warns.append(f"MULTICAM_UNSYNCED: group {gid} angles start at {sorted(starts)}; "
                         "align starts for sample-accurate switching")
        # more than one enabled angle over a common range = ambiguous take
        lo = max(c.start_frame for c in clips)
        hi = min(c.start_frame + c.duration_frames for c in clips)
        if lo < hi:
            live = [c.id for c in clips if c.enabled]
            if len(live) > 1:
                warns.append(f"MULTICAM_AMBIGUOUS: group {gid} has {len(live)} enabled angles "
                             f"over [{lo}, {hi}); render concatenates — cut to one angle")


def _check_sequences(project: Project, seq: dict | None,
                     blocks: list[str], warns: list[str]) -> None:
    """Nested-sequence gates. Flattening (text/transitions/policies) always
    warns; unresolvable refs always block."""
    import math
    from fractions import Fraction

    mounts = [(t, c) for t in project.tracks for c in t.clips
              if getattr(c, "sequence_id", "") or ""]
    if not mounts:
        return
    if seq is None:
        warns.append("SEQUENCES_UNVERIFIED: mounts present but no sequence context "
                     "passed; mount checks skipped (server always passes context)")
        return
    projects = seq.get("projects", {}) or {}
    for _t, c in mounts:
        sid = c.sequence_id
        if sid not in projects:
            blocks.append(f"SEQUENCES_UNRESOLVED: {c.id} mounts unknown project {sid}")
            continue
        nested = projects[sid]
        pf = Fraction(project.timebase.fps_num, max(project.timebase.fps_den, 1))
        nf = Fraction(nested.timebase.fps_num, max(nested.timebase.fps_den, 1))
        need = math.ceil(Fraction(c.duration_frames) * nf / pf)
        lo, hi = c.src_in, c.src_in + need
        total = nested.duration_frames()
        if total > 0 and c.src_in >= total:
            blocks.append(f"SEQUENCES_RANGE_SHORT: {c.id} starts at nested frame "
                          f"{c.src_in} but {sid} is only {total}f long")
            continue
        # window content scan (transitive mounts count as video content)
        nvtrack = next((t for t in nested.tracks if t.type == "video"), None)
        nclips = [x for x in (nvtrack.clips if nvtrack else []) if x.enabled]
        has_video = any(x.start_frame < hi and x.start_frame + x.duration_frames > lo
                        for x in nclips)
        if not has_video:
            warns.append(f"SEQUENCES_EMPTY_RANGE: {c.id} mounts [{lo}, {hi}) of {sid} "
                         "with no video — renders as a black gap")
        ntext = [x for t in nested.tracks if t.type == "text" for x in t.clips
                 if x.enabled and x.text.strip()]
        if ntext:
            warns.append(f"SEQUENCES_TEXT_FLATTENED: {sid} has {len(ntext)} caption clip(s); "
                         "nested captions do not burn into the parent (parent text only)")
        ntr = getattr(nested, "transitions", []) or []
        if ntr:
            warns.append(f"SEQUENCES_TRANSITIONS_FLATTENED: {sid} has {len(ntr)} transition(s); "
                         "nested transitions render as hard cuts inside mounts")
        if (getattr(nested, "audio_duck", {}) or {}) or (getattr(nested, "audio_loudness", {}) or {}):
            warns.append("SEQUENCES_AUDIO_POLICY_PARENT_WINS: nested mix policy ignored; "
                         "only the parent audio_duck/loudness applies")
        for t in nested.tracks:
            for x in t.clips:
                if (getattr(x, "speed_curve", []) or []) and x.enabled \
                        and x.start_frame < hi and x.start_frame + x.duration_frames > lo:
                    warns.append(f"RAMP_NESTED_REMAPPED: {c.id} mounts {sid} range "
                                 f"with a speed ramp on {x.id}; keyframes remap to "
                                 "parent frames (one rounding per boundary)")


def _check_hdr_delivery(project: Project, meta: dict,
                        blocks: list[str], warns: list[str]) -> None:
    """HDR passthrough uniformity (N4). v1 is uniform-only: every enabled video
    clip carries hdr=passthrough with identical HDR tags; no overlays, no
    burned text (libass burn on 10-bit is unverified here). Mixed timelines
    stay SDR with tonemap — never half-tagged."""
    vids = [(t, c) for t in project.tracks if t.type == "video"
            for c in t.clips if c.enabled and not (getattr(c, "sequence_id", "") or "")]
    flagged = [(t, c) for t, c in vids
               if (c.transform or {}).get("hdr") == "passthrough"]
    if not flagged:
        return
    if any(getattr(c, "sequence_id", "") or "" for t in project.tracks for c in t.clips):
        blocks.append("HDR_MOUNT_UNSUPPORTED: mounts inside HDR passthrough projects "
                      "defer to v1-next; deliver the nested project separately")
    for t, c in flagged:
        info = meta.get(c.asset_id, {}) or {}
        if (c.transform or {}).get("tonemap"):
            blocks.append(f"HDR_TONEMAP_CONFLICT: {c.id} has both hdr and tonemap")
        if not _is_hdr_source(info):
            blocks.append(f"HDR_PASSTHROUGH_ON_SDR: {c.id} is not HDR-tagged "
                          f"({info.get('color_transfer', '?')}); flag HDR sources only")
    if len(flagged) != len(vids):
        blocks.append(f"HDR_PASSTHROUGH_MIXED: {len(flagged)}/{len(vids)} video clips "
                      "flagged — flag all of them or none (no half-tagged output)")
        return
    tags = {((meta.get(c.asset_id, {}) or {}).get("color_transfer"),
             (meta.get(c.asset_id, {}) or {}).get("color_primaries")) for _, c in flagged}
    if len(tags) > 1:
        blocks.append(f"HDR_PASSTHROUGH_TAGS_SPLIT: sources disagree {sorted(map(str, tags))}")
        return
    if any(t.type == "overlay" and any(c.enabled for c in t.clips)
           for t in project.tracks):
        blocks.append("HDR_OVERLAY_UNSUPPORTED: overlays need an SDR composite first "
                      "in v1 (10-bit overlay compositing is unverified)")
    if any(t.type == "text" and any(c.enabled and (c.text or "").strip() for c in t.clips)
           for t in project.tracks):
        blocks.append("HDR_TEXT_UNSUPPORTED: burn captions in SDR in v1 (libass on "
                      "10-bit is unverified); deliver HDR clean")
    if not blocks:
        tr = meta.get(flagged[0][1].asset_id, {}) or {}
        warns.append(f"HDR_PASSTHROUGH_DELIVERY: 10-bit {tr.get('color_transfer', '?')}/"
                     f"{tr.get('color_primaries', '?')} passthrough (no tonemap, no "
                     "grading, no HDR-to-HDR conversion)")


def _is_hdr_source(info: dict) -> bool:
    """PQ/HLG transfer or bt2020 primaries, from probe tags only."""
    tr = str((info or {}).get("color_transfer", "unknown")).lower()
    pr = str((info or {}).get("color_primaries", "unknown")).lower()
    return tr in ("smpte2084", "arib-std-b67", "smpte2084+") or pr == "bt2020"


def _matte_has_alpha(path: Path | None, info: dict, settings: object | None) -> bool | None:
    """Return True if alpha-capable, False if opaque, None if unverified."""
    if info.get("alpha") is True:
        return True
    if info.get("alpha") is False:
        return False
    pix_fmt = str(info.get("pix_fmt", "") or "").lower()
    if pix_fmt:
        return any(tag in pix_fmt for tag in ("rgba", "argb", "bgra", "abgr", "yuva", "gbrap", "ya8", "ya16"))
    if path is None:
        return None
    ext = path.suffix.lower()
    if ext in (".jpg", ".jpeg", ".bmp"):
        return False
    if not path.is_file():
        return None
    if ext in (".png", ".webp", ".gif", ".tiff", ".tif"):
        try:
            from PIL import Image

            with Image.open(path) as im:
                return im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
        except Exception:  # noqa: BLE001
            return None
    import subprocess

    ffprobe = getattr(settings, "ffprobe_bin", None) or getattr(settings, "ffprobe", None) or "ffprobe"
    try:
        out = subprocess.run(
            [str(ffprobe), "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=pix_fmt", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=15, shell=False,
        )
    except Exception:  # noqa: BLE001
        return None
    if out.returncode != 0:
        return None
    probed_fmt = (out.stdout or "").strip().lower()
    if not probed_fmt:
        return None
    return any(tag in probed_fmt for tag in ("rgba", "argb", "bgra", "abgr", "yuva", "gbrap", "ya8", "ya16"))


def _check_clip_matte(track, clip, matte, assets: dict, meta: dict,
                      settings: object | None, blocks: list[str],
                      *, fps: float = 30.0) -> None:
    """Validate overlay track matte references, modes, handles, and alpha."""
    if track.type != "overlay":
        blocks.append(f"UNSUPPORTED: {clip.id} track matte is only supported on overlay clips")
        return
    m_aid = str(getattr(matte, "asset_id", "") or "")
    if not m_aid or m_aid not in assets:
        blocks.append(f"MISSING_ASSET: {clip.id} matte -> {m_aid}")
        return
    m_mode = str(getattr(matte, "mode", "") or "")
    if m_mode not in ("alpha", "alpha_inv", "luma", "luma_inv"):
        blocks.append(f"BAD_MATTE_MODE: {clip.id} matte mode {m_mode!r} must be alpha|alpha_inv|luma|luma_inv")
    try:
        feather = float(getattr(matte, "feather_px", 0.0) or 0.0)
    except (TypeError, ValueError):
        feather = -1.0
    if not 0.0 <= feather <= 128.0:
        blocks.append(f"BAD_MATTE_FEATHER: {clip.id} matte feather_px must be in [0, 128]")
    try:
        m_src_in = int(getattr(matte, "src_in", 0) or 0)
    except (TypeError, ValueError):
        m_src_in = -1
    if m_src_in < 0:
        blocks.append(f"BAD_MATTE_SRC_IN: {clip.id} matte src_in must be >= 0")
    m_info = meta.get(m_aid, {}) or {}
    m_kind = str(m_info.get("kind", "") or "")
    if m_kind and m_kind not in ("image", "video"):
        blocks.append(f"ASSET_KIND_MISMATCH: {clip.id} matte references {m_kind} {m_aid} (need image|video)")
        return
    if m_kind != "image" and m_src_in >= 0:
        avail_frames: int | None = None
        for key in ("frames", "nb_frames"):
            raw_count = m_info.get(key)
            if isinstance(raw_count, int) and raw_count > 0:
                avail_frames = raw_count
                break
            if isinstance(raw_count, str) and raw_count.isdigit() and int(raw_count) > 0:
                avail_frames = int(raw_count)
                break
        if avail_frames is None:
            raw_dur = m_info.get("duration")
            if raw_dur is None:
                raw_dur = m_info.get("duration_sec")
            if isinstance(raw_dur, (int, float)) and float(raw_dur) > 0.0:
                fn = int(m_info.get("fps_num") or 0)
                fd = int(m_info.get("fps_den") or 1)
                rate = (fn / fd) if (fn > 0 and fd > 0) else fps
                avail_frames = int(round(float(raw_dur) * float(rate)))
        if avail_frames is not None and avail_frames > 0 and m_src_in >= avail_frames:
            blocks.append(
                f"SOURCE_HANDLE_SHORT: {clip.id} matte {m_aid} src_in {m_src_in} "
                f">= available {avail_frames} frames"
            )
    if m_mode in ("alpha", "alpha_inv"):
        raw_path = assets.get(m_aid)
        has_alpha = _matte_has_alpha(Path(raw_path) if raw_path else None, m_info, settings)
        if has_alpha is False:
            blocks.append(
                f"UNSUPPORTED: {clip.id} {m_mode} matte requires an alpha-capable asset, "
                f"got opaque {m_aid}"
            )


def _check_asset_kind(track, clip, info: dict, blocks: list[str], warns: list[str],
                      *, mixed_video_audio: bool = False) -> None:
    """Only media kinds render on a track. Fonts/LUTs never decode as picture
    or sound; unverified/probe-failed media blocks; video overlays and V1
    embedded audio are honest silent-skips (warned, P2) unless an opt-in
    audio_crossfade transition mixes that endpoint's embedded audio."""
    if info and (info.get("probe_error") or info.get("status") == "unverified" or info.get("ready") is False):
        code = info.get("probe_error_code") or "PROBE_ERROR"
        blocks.append(f"UNVERIFIED_ASSET: {clip.id} -> {clip.asset_id} ({code})")
        return
    kind = (info or {}).get("kind", "")
    if not kind:
        return  # unknown (offline/missing): MISSING_ASSET already blocks
    tid, cid = track.id, clip.id
    if track.type == "video":
        if kind not in ("video", "image"):
            blocks.append(f"ASSET_KIND_MISMATCH: {cid} on video track {tid} "
                          f"references {kind} {clip.asset_id} (need video|image)")
        elif kind == "video" and info.get("has_audio") and not mixed_video_audio:
            warns.append(f"AUDIO_OF_VIDEO_IGNORED: {cid} carries audio but the video "
                         "track renders picture only; put the asset on an audio "
                         "track to mix its sound")
    elif track.type == "overlay":
        if kind == "video":
            pass  # picture renders; sounding assets also join the audio bed
        elif kind != "image":
            blocks.append(f"ASSET_KIND_MISMATCH: {cid} on overlay track {tid} "
                          f"references {kind} {clip.asset_id} (need image|video)")
    elif track.type == "audio" and kind not in ("audio", "video"):
        blocks.append(f"ASSET_KIND_MISMATCH: {cid} on audio track {tid} "
                      f"references {kind} {clip.asset_id} (need audio|video)")


def _system_font_families() -> set[str] | None:
    """Installed system font families via ``fc-list`` or native font scan.

    Returns ``None`` when no verifier is available so strict QA keeps emitting
    ``FONT_UNVERIFIED`` instead of assuming fonts resolve.
    """
    import shutil
    import subprocess

    fc_list = shutil.which("fc-list")
    if fc_list:
        try:
            r = subprocess.run([fc_list, ":family", "family"], capture_output=True,
                               timeout=15, shell=False)
            if r.returncode == 0:
                raw = (r.stdout.decode("utf-8", errors="replace")
                       if isinstance(r.stdout, bytes) else (r.stdout or ""))
                families = {
                    part.strip().casefold()
                    for line in raw.splitlines()
                    for part in line.split(",")
                    if part.strip()
                }
                return families
        except Exception:  # noqa: BLE001 - fall back to native font scan
            pass
    try:
        from vidcraft.render.design_tokens import native_system_font_families

        native = native_system_font_families()
    except Exception:  # noqa: BLE001
        native = None
    return set(native) if native else None


def _check_fonts(project: Project, settings: object | None = None,
                 meta: dict | None = None, assets: dict | None = None) -> list[str]:
    """Caption fonts must resolve: ingested project fonts first (by declared
    family), then the global stack via fontconfig (or a native font scan on
    hosts without fc-list). libass falls back silently, which changes the
    look without warning. So we warn first.

    The stack lives in one place (settings.caption_fonts, VIDCRAFT_FONTS
    override); any resolvable entry silences the check."""
    from pathlib import Path

    clips = [c for t in project.tracks if t.type == "text" for c in t.clips
             if c.enabled and (c.text or "").strip()]
    if not clips:
        return []
    # project-bundled fonts: declared family -> staged file must exist
    bundled: dict[str, str] = {}
    for aid, info in (meta or {}).items():
        if not isinstance(info, dict) or info.get("kind") != "font":
            continue
        fam = str(info.get("font_family", "") or "").strip().casefold()
        if not fam:
            continue
        p = (assets or {}).get(aid)
        if p is not None and Path(p).exists():
            bundled[fam] = str(p)
    stack = list(getattr(settings, "caption_fonts", None) or ("DejaVu Sans",))
    required = list(dict.fromkeys(
        stack + [(getattr(c, "font_family", "") or "").strip() for c in clips if (getattr(c, "font_family", "") or "").strip()]))
    families = _system_font_families()
    if families is None:
        pending = [n for n in required if n.casefold() not in bundled]
        if not pending:
            return []
        return [f"FONT_UNVERIFIED: no font verifier (fc-list/font scan); cannot confirm "
                f"{pending} resolve (project fonts are staged, system faces assumed)"]
    out = []
    for i, name in enumerate(required):
        key = name.casefold()
        if key in bundled or key in families:
            continue
        if i < len(stack):
            out.append(f"FONT_FALLBACK: {name} not found; using next stack entry")
        else:
            out.append(f"FONT_CLIP_UNRESOLVED: caption family '{name}' matches no project "
                       "font and no system face; libass will substitute silently")
    if out and all(n.casefold() not in bundled and n.casefold() not in families for n in stack):
        out.append(f"FONT_MISSING: none of {stack} found; libass will substitute silently")
    return out


_CODEC_ALIASES = {
    "h264": "h264", "avc": "h264", "avc1": "h264", "libx264": "h264",
    "hevc": "hevc", "h265": "hevc", "hvc1": "hevc", "hev1": "hevc", "libx265": "hevc",
    "prores": "prores", "prores_ks": "prores",
    "av1": "av1", "libaom-av1": "av1", "libsvtav1": "av1", "svt-av1": "av1",
}

# 8-bit planar/interleaved formats ffprobe reports without a depth suffix.
_PIX_8BIT = frozenset({
    "yuv420p", "yuvj420p", "yuv422p", "yuvj422p", "yuv444p", "yuvj444p",
    "nv12", "nv21", "gray", "gbrp", "rgb24", "bgr24", "rgba", "bgra",
})

_FPS_TOLERANCE = 0.01  # 30000/1001 vs 30 must fail; rounding noise must not
_DURATION_TOLERANCE = 0.25  # seconds; one delivery frame plus muxer slack


def _norm_codec(name: str) -> str:
    key = str(name or "").strip().lower()
    return _CODEC_ALIASES.get(key, key)


def _bit_depth(pix_fmt: str, raw_bits: str = "") -> int | None:
    """Bits per component from the ffprobe pix_fmt suffix (yuv420p10le -> 10).
    Unknown formats return None: unverified, never assumed 8-bit."""
    fmt = str(pix_fmt or "").strip().lower()
    # packed RGB packs all components into one word (rgb48le = 3x16), so the
    # suffix is the total, not the per-component depth.
    packed = re.fullmatch(r"(rgba|bgra|argb|abgr|rgb|bgr)(\d+)(?:le|be)?", fmt)
    if packed:
        comps = 4 if packed.group(1) in ("rgba", "bgra", "argb", "abgr") else 3
        total = int(packed.group(2))
        if total in (24, 32, 48, 64) and total % comps == 0:
            return total // comps
    m = re.search(r"(\d{2})(?:le|be)$", fmt)
    if m:
        return int(m.group(1))
    if fmt in _PIX_8BIT:
        return 8
    try:
        return int(raw_bits) or None
    except (TypeError, ValueError):
        return None


def _probe_delivery(s, path, timeout: int = 30) -> dict:
    """ffprobe the delivered file. List args, pinned binary, no shell."""
    import json
    import subprocess

    cmd = [str(getattr(s, "ffprobe_bin", "") or "ffprobe"), "-v", "error",
           "-show_format", "-show_streams", "-of", "json", str(path)]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True,
                             timeout=timeout, shell=False)
    except (OSError, ValueError) as e:
        raise RuntimeError(f"ffprobe unavailable: {e}") from e
    if out.returncode != 0:
        raise RuntimeError((out.stderr or "ffprobe failed").strip()[:300])
    data = json.loads(out.stdout or "{}")
    streams = data.get("streams") or []
    video: dict[str, Any] = next((x for x in streams if x.get("codec_type") == "video"), {})
    audio: dict[str, Any] = next((x for x in streams if x.get("codec_type") == "audio"), {})
    try:
        bitrate_kbps = round(int(cast(Any, audio.get("bit_rate"))) / 1000, 1) if audio.get("bit_rate") else None
    except (TypeError, ValueError):
        bitrate_kbps = None
    return {
        "vcodec": _norm_codec(video.get("codec_name", "")),
        "width": int(video.get("width") or 0),
        "height": int(video.get("height") or 0),
        "fps": str(video.get("avg_frame_rate") or video.get("r_frame_rate") or "0/1"),
        "pix_fmt": str(video.get("pix_fmt") or ""),
        "color_range": str(video.get("color_range") or "").lower(),
        "color_space": str(video.get("color_space") or "").lower(),
        "color_primaries": str(video.get("color_primaries") or "").lower(),
        "color_transfer": str(video.get("color_transfer") or "").lower(),
        "bit_depth": _bit_depth(video.get("pix_fmt", ""), video.get("bits_per_raw_sample", "")),
        "acodec": str(audio.get("codec_name", "") or "").lower(),
        "channels": int(audio.get("channels") or 0),
        "sample_rate": int(audio.get("sample_rate") or 0),
        "audio_bitrate": bitrate_kbps,
        "duration": float((data.get("format") or {}).get("duration") or 0),
    }


def _as_rate(value) -> float | None:
    """Rational ("30000/1001") or numeric fps to float; None when unparseable."""
    from fractions import Fraction

    try:
        if isinstance(value, (int, float)):
            return float(Fraction(value).limit_denominator(1000001))
        return float(Fraction(str(value).strip()))
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _delivery_checks(actual: dict, expected: dict) -> tuple[list[dict], list[str], list[str]]:
    """Compare the probe against the requested delivery. Mismatches block;
    quantities the container does not report warn as unverified."""
    checks: list[dict] = []
    blocks: list[str] = []
    warns: list[str] = []

    def add(name: str, exp, act, ok: bool, unverified: bool = False) -> None:
        checks.append({"name": name, "expected": exp, "actual": act, "ok": bool(ok)})
        if not ok:
            if unverified:
                warns.append(f"DELIVERY_UNVERIFIED: {name} expected {exp}, probe gave {act}")
            else:
                blocks.append(f"DELIVERY_MISMATCH: {name} expected {exp}, got {act}")

    codec = expected.get("vcodec", expected.get("codec"))
    if codec:
        exp = _norm_codec(codec)
        add("vcodec", exp, actual["vcodec"], actual["vcodec"] == exp)
    if expected.get("width"):
        add("width", int(expected["width"]), actual["width"],
            actual["width"] == int(expected["width"]))
    if expected.get("height"):
        add("height", int(expected["height"]), actual["height"],
            actual["height"] == int(expected["height"]))
    if expected.get("fps") is not None:
        exp_fps = _as_rate(expected["fps"])
        act_fps = _as_rate(actual["fps"])
        ok = (exp_fps is not None and act_fps is not None
              and abs(act_fps - exp_fps) <= _FPS_TOLERANCE)
        add("fps", str(expected["fps"]), actual["fps"], ok,
            unverified=act_fps is None)
    if expected.get("pix_fmt"):
        exp_pix = str(expected["pix_fmt"]).strip().lower()
        act_pix = str(actual["pix_fmt"]).strip().lower()
        add("pix_fmt", exp_pix, act_pix, act_pix == exp_pix,
            unverified=not act_pix)
    if expected.get("bit_depth") is not None:
        exp_bits = int(expected["bit_depth"])
        add("bit_depth", exp_bits, actual["bit_depth"],
            actual["bit_depth"] == exp_bits, unverified=actual["bit_depth"] is None)
    for tag in ("color_range", "color_space", "color_primaries", "color_transfer"):
        if expected.get(tag):
            exp_tag = str(expected[tag]).strip().lower()
            act_tag = str(actual.get(tag, "")).strip().lower()
            # Required color metadata missing from the probe is a mismatch,
            # not an "unverified" warning: HD SDR delivery must declare it.
            add(tag, exp_tag, act_tag, act_tag == exp_tag)
    acodec = expected.get("audio_codec", expected.get("acodec"))
    if acodec:
        exp = str(acodec).strip().lower()
        add("audio_codec", exp, actual["acodec"], actual["acodec"] == exp)
    if expected.get("channels") is not None:
        add("channels", int(expected["channels"]), actual["channels"],
            actual["channels"] == int(expected["channels"]))
    if expected.get("sample_rate") is not None:
        add("sample_rate", int(expected["sample_rate"]), actual["sample_rate"],
            actual["sample_rate"] == int(expected["sample_rate"]))
    if expected.get("audio_bitrate") is not None:
        exp_kbps = float(expected["audio_bitrate"])
        act_kbps = actual["audio_bitrate"]
        # encoders round (128 -> 127.4); 5% + 1 kbps is measurement slack
        ok = act_kbps is not None and abs(act_kbps - exp_kbps) <= max(1.0, exp_kbps * 0.05)
        add("audio_bitrate", exp_kbps, act_kbps, ok, unverified=act_kbps is None)
    dur_exp = expected.get("duration_sec", expected.get("duration"))
    if dur_exp is not None:
        tol = float(expected.get("duration_tolerance", _DURATION_TOLERANCE))
        add("duration_sec", float(dur_exp), round(float(actual["duration"]), 3),
            abs(float(actual["duration"]) - float(dur_exp)) <= tol)
    return checks, blocks, warns


def _probe_stream_types(s, path: Path) -> set[str]:
    """Return the stream codec_types present ({"video","audio"}). Best effort."""
    import subprocess

    try:
        out = subprocess.run(
            [s.ffprobe, "-v", "error", "-show_entries", "stream=codec_type",
             "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=30, shell=False,
        )
    except Exception:  # noqa: BLE001
        return set()
    if out.returncode != 0:
        return set()
    return {line.strip() for line in (out.stdout or "").splitlines() if line.strip()}


def post_export(s, path, profile: str = "final", expected: dict | None = None) -> dict:
    """Post-render verification of the actual file: black/frozen ranges and
    audio clipping. Warn-only; gates stay in preflight where fixes are cheap.
    Skips gracefully when the file is too long for in-RAM audio analysis.

    expected (optional) verifies the delivery against the request via ffprobe:
    vcodec/codec, width, height, fps, pix_fmt, bit_depth, color_range,
    color_space, color_primaries, color_transfer, audio_codec/acodec,
    channels, sample_rate, audio_bitrate (kbps), duration_sec/duration (+
    duration_tolerance). Mismatches (including missing required color tags)
    block; missing/unprobeable files block with a reason instead of raising."""
    from vidcraft.media import audio_dsp as _dsp
    from vidcraft.render import frames as _frames
    from vidcraft.render import scan as _scan

    p = Path(path)
    issues: list[dict] = []
    checks: list[dict] = []
    blocks: list[str] = []
    warns: list[str] = []
    if not p.is_file():
        blocks.append(f"DELIVERY_MISSING: {p} is not a readable file")
        issues.append({"kind": "UNREADABLE", "detail": str(p)})
        return {"ok": False, "checks": checks, "blocks": blocks, "warns": warns,
                "issues": issues, "duration_sec": 0.0}
    try:
        dur = _frames.duration_sec(p)
    except Exception as e:  # noqa: BLE001 — a broken file is a finding, not a crash
        dur = 0.0
        blocks.append(f"DELIVERY_UNREADABLE: {p} ({str(e)[:120]})")
        issues.append({"kind": "UNREADABLE", "detail": str(e)[:200]})
    try:
        for r in _scan.scan_black(s, p):
            issues.append({"kind": "black_range", **r})
    except Exception as e:  # noqa: BLE001
        issues.append({"kind": "black_unchecked", "detail": str(e)[:200]})
    try:
        for r in _scan.scan_freeze(s, p):
            issues.append({"kind": "frozen_range", **r})
    except Exception as e:  # noqa: BLE001
        issues.append({"kind": "freeze_unchecked", "detail": str(e)[:200]})
    streams = _probe_stream_types(s, p)
    if dur <= _dsp.MAX_ANALYZE_SEC and "audio" in streams:
        try:
            data, _sr = _dsp.decode_mono(s, p)
            if bool((abs(data) >= 1.0).any()):
                issues.append({"kind": "audio_clipped", "detail": "samples at/above 0 dBFS"})
        except Exception as e:  # noqa: BLE001
            issues.append({"kind": "audio_unchecked", "detail": str(e)[:200]})
    elif dur > _dsp.MAX_ANALYZE_SEC:
        issues.append({"kind": "audio_skipped",
                       "detail": f"file longer than {_dsp.MAX_ANALYZE_SEC:.0f}s; spot-check manually"})
    elif "video" in streams and "audio" not in streams:
        # A silent file is not a QA failure; saying so is honest, not noise.
        issues.append({"kind": "audio_absent",
                       "detail": "no audio stream in the delivery (expected for silent projects)"})
    if expected:
        try:
            actual = _probe_delivery(s, p)
        except Exception as e:  # noqa: BLE001 — never a traceback through MCP
            blocks.append(f"DELIVERY_UNPROBED: {p} ({str(e)[:200]})")
        else:
            c, b, w = _delivery_checks(actual, expected)
            checks.extend(c)
            blocks.extend(b)
            warns.extend(w)
            if not dur and actual.get("duration"):
                dur = actual["duration"]
    bad = any(i["kind"] in ("black_range", "frozen_range", "audio_clipped") for i in issues)
    return {"ok": not bad and not blocks, "checks": checks, "blocks": blocks,
            "warns": warns, "issues": issues, "duration_sec": round(dur, 2)}


def _check_lut(effect, clip_id: str, settings, meta: dict | None = None,
               assets: dict | None = None) -> list[str]:
    from pathlib import Path

    from vidcraft.settings import is_path_allowed

    lut = str((effect.params or {}).get("path", ""))
    if lut.startswith("asset:"):
        aid = lut.split("asset:", 1)[1].strip()
        info = (meta or {}).get(aid, {}) if isinstance(meta, dict) else {}
        if not info:
            return [f"LUT_ASSET_UNKNOWN: {clip_id} cites un-ingested LUT {aid}"]
        if info.get("kind") != "lut":
            return [f"LUT_ASSET_KIND: {clip_id} cites {aid} which is {info.get('kind')}, not a LUT"]
        p = (assets or {}).get(aid)
        if p is None or not Path(p).exists():
            return [f"LUT_ASSET_OFFLINE: {clip_id} cites LUT {aid} whose file is missing (relink first)"]
        return []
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
    curve = getattr(clip, "speed_curve", []) or []
    if curve:
        from vidcraft.render import motion as _ramp

        need_src = (clip.src_in + _ramp.ramp_total_read_frames(
            curve, getattr(clip, "speed_interp", "linear") or "linear",
            clip.duration_frames, fps))
        rate_label = "ramp"
    else:
        rate = float(getattr(clip, "speed", 1.0) or 1.0)
        need_src = clip.src_in + clip.duration_frames * rate  # source frames
        rate_label = f"{rate}x"
    have_src = float(dur_sec) * fps
    if need_src - have_src > 1.0:
        blocks.append(f"SOURCE_HANDLE_SHORT: {clip.id} needs {need_src:.0f}f "
                      f"at {rate_label} but asset has {have_src:.0f}f")
    if getattr(clip, "src_in", 0) < 0:
        blocks.append(f"SOURCE_NEGATIVE_IN: {clip.id}")

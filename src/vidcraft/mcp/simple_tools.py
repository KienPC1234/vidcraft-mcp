"""Simple Mode MCP tool implementations (10 creator-facing orchestrators).

Every handler reuses existing application, timeline, preview, QA, AI, and
render job services directly without MCP-to-MCP stdio calls or bypassing
revision locks, idempotency journals, rights checks, or strict QA.
"""
from __future__ import annotations

import math
import uuid
from collections.abc import Mapping
from fractions import Fraction
from pathlib import Path
from typing import Annotated, Any, Literal

from fastmcp import Context
from pydantic import Field, TypeAdapter

from vidcraft.app.execution import (
    inspect_project_qa,
    load_edit_revision,
    preview_action_core,
)
from vidcraft.domain.errors import DomainError, err
from vidcraft.domain.models import Project
from vidcraft.mcp.session import SESSION_MANAGER, SessionManager, SessionState
from vidcraft.mcp.simple_contracts import (
    SimpleAddTitleOp,
    SimpleAppendOp,
    SimpleAudioGainOp,
    SimpleCaptionCue,
    SimpleEditOp,
    SimpleInsertOp,
    SimpleMotionOp,
    SimpleMoveOp,
    SimpleRemoveOp,
    SimpleRemoveSilenceOp,
    SimpleReorderOp,
    SimpleSpeedOp,
    SimpleSplitOp,
    SimpleTrackMuteOp,
    SimpleTranscriptOp,
    SimpleTransitionOp,
    SimpleTrimOp,
)
from vidcraft.settings import Settings, is_path_allowed
from vidcraft.storage.store import list_revisions, load_project

_TRACK_BY_KIND = {"video": "V1", "audio": "A1", "overlay": "O1"}
_DEFAULT_TRANSITION_MAP = {
    "cut": "transition.cut",
    "crossfade": "transition.crossfade",
    "dip_to_black": "transition.dip_to_black",
    "wipe_left": "transition.wipe_left",
    "wipe_right": "transition.wipe_right",
    "wipe_up": "transition.wipe_up",
}
_EXPORT_PROFILE_MAP: dict[str, dict[str, Any]] = {
    "standard": {},
    "tiktok": {"resolution": "1080p", "fps": "30"},
    "shorts": {"resolution": "1080p", "fps": "30"},
    "reels": {"resolution": "1080p", "fps": "30"},
    "1080p": {"resolution": "1080p"},
    "4k": {"resolution": "4k"},
}


def _fps_fraction(project: Project) -> Fraction:
    return Fraction(int(project.timebase.fps_num), max(int(project.timebase.fps_den), 1))


def _frames_to_sec(frames: int, fps: Fraction) -> float:
    return round(float(Fraction(int(frames), 1) / fps), 4)


def _sec_to_frames(sec: float, fps: Fraction, *, min_frames: int = 0) -> int:
    if not math.isfinite(sec):
        raise err("SCHEMA", "Timing value in seconds must be finite")
    exact = Fraction(str(sec)) * fps
    val = int(round(float(exact)))
    return max(min_frames, val)


def _pick_timing(
    sec_val: float | None,
    frame_val: int | None,
    fps: Fraction,
    *,
    field_name: str,
    min_frames: int = 0,
) -> int | None:
    if sec_val is not None and frame_val is not None:
        raise err(
            "SCHEMA",
            f"Ambiguous timing for {field_name}: provide seconds OR frames, not both",
            location={"field": field_name},
            suggestions=[{"action": f"omit either {field_name}_sec or {field_name}_frames"}],
        )
    if frame_val is not None:
        val = int(frame_val)
        if val < min_frames:
            raise err("SCHEMA", f"{field_name}_frames must be >= {min_frames}", location={"field": field_name})
        return val
    if sec_val is not None:
        val = _sec_to_frames(float(sec_val), fps, min_frames=min_frames)
        return val
    return None


def _compact_ok(
    *,
    summary: str = "",
    session_id: str = "",
    project_id: str = "",
    revision: int | None = None,
    warnings: list[str] | None = None,
    next_actions: list[str] | None = None,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {"ok": True}
    if session_id:
        out["session_id"] = session_id
    if project_id:
        out["project_id"] = project_id
    if revision is not None:
        out["revision"] = int(revision)
    if summary:
        out["summary"] = summary
    if data:
        out["data"] = data
    if warnings:
        out["warnings"] = list(warnings)
    if next_actions:
        out["next_actions"] = list(next_actions)
    return out


def _compact_error(payload: Mapping[str, Any], *, session_id: str = "", project_id: str = "") -> dict[str, Any]:
    err_body = dict(payload or {})
    if session_id and not (err_body.get("location") or {}).get("session_id"):
        loc = dict(err_body.get("location") or {})
        loc["session_id"] = session_id
        err_body["location"] = loc
    if project_id and not (err_body.get("location") or {}).get("project_id"):
        loc = dict(err_body.get("location") or {})
        loc["project_id"] = project_id
        err_body["location"] = loc
    return {"ok": False, "error": err_body}


def _wrap_exception(exc: Exception, *, session_id: str = "", project_id: str = "") -> dict[str, Any]:
    from vidcraft.mcp.tools.common import fail

    if isinstance(exc, DomainError):
        return _compact_error(dict(exc.payload), session_id=session_id, project_id=project_id)
    res = fail(exc)
    return _compact_error(res.get("error") or {}, session_id=session_id, project_id=project_id)


def _compact_asset(aid: str, info: dict[str, Any], *, detail: str = "normal") -> dict[str, Any]:
    item: dict[str, Any] = {
        "asset_id": aid,
        "kind": info.get("kind", "unknown"),
        "name": info.get("name") or Path(str(info.get("rel_path") or info.get("source_path") or aid)).name,
        "status": info.get("status", "ready"),
    }
    if info.get("duration") is not None:
        item["duration_sec"] = round(float(info["duration"]), 3)
    if info.get("width") and info.get("height"):
        item["dimensions"] = [int(info["width"]), int(info["height"])]
    if detail == "detailed":
        for key in ("codec", "fps_num", "fps_den", "sample_rate", "channels", "mode", "rel_path", "source_path"):
            if key in info and info[key] is not None:
                item[key] = info[key]
    return item


def _existing_clip_ids(project: Project) -> set[str]:
    return {clip.id for track in project.tracks for clip in track.clips}


def _resolve_clip_ref(ref: str, created_clips: list[str]) -> str:
    if ref == "$prev":
        if not created_clips:
            raise err("SCHEMA", "Reference '$prev' requires an earlier created clip in the same batch")
        return created_clips[-1]
    if ref.startswith("$") and ref[1:].isdigit():
        idx = int(ref[1:])
        if idx < 0 or idx >= len(created_clips):
            raise err("SCHEMA", f"Reference {ref!r} is out of range for batch created clips ({len(created_clips)})")
        return created_clips[idx]
    return ref


def _asset_default_duration_frames(info: dict[str, Any] | None, fps: Fraction) -> int:
    if not info:
        return max(1, int(round(3.0 * float(fps))))
    dur = float(info.get("duration") or 0.0)
    if dur > 0.0:
        return _sec_to_frames(dur, fps, min_frames=1)
    return max(1, int(round(3.0 * float(fps))))


def compile_simple_edits(
    settings: Settings,
    project: Project,
    edits: list[SimpleEditOp],
) -> tuple[list[dict[str, Any]], list[str], str]:
    """Compile typed SimpleEditOp items into atomic timeline_patch operations."""
    from vidcraft.app.assets import get_assets_manifest

    if not edits:
        raise err("SCHEMA", "edits must contain at least one operation")
    try:
        typed_edits: list[SimpleEditOp] = TypeAdapter(list[SimpleEditOp]).validate_python(edits)
    except Exception as exc:  # noqa: BLE001
        raise err("SCHEMA", f"Invalid simple edit operation: {exc}", location={"edits": len(edits)}) from None
    fps = _fps_fraction(project)
    meta = get_assets_manifest(settings, project.project_id)
    used_ids = _existing_clip_ids(project)
    existing_tracks = {t.id for t in project.tracks}
    ensured_tracks: set[str] = set(existing_tracks)
    ops: list[dict[str, Any]] = []
    created_clip_ids: list[str] = []
    summaries: list[str] = []

    def _next_clip_id(explicit: str | None, idx: int) -> str:
        if explicit:
            if explicit in used_ids:
                raise err("SCHEMA", f"clip_id {explicit!r} already exists on the timeline", location={"clip_id": explicit})
            used_ids.add(explicit)
            return explicit
        seq = idx + 1
        while True:
            cand = f"c_r{project.revision}_{seq}"
            seq += 1
            if cand not in used_ids:
                used_ids.add(cand)
                return cand

    def _ensure_track(track_id: str, track_type: str) -> None:
        if track_id not in ensured_tracks:
            ops.append({"op": "add_track", "track_id": track_id, "type": track_type})
            ensured_tracks.add(track_id)

    for idx, edit in enumerate(typed_edits):
        if isinstance(edit, (SimpleAppendOp, SimpleInsertOp)):
            if edit.asset_id not in meta:
                raise err(
                    "NOT_FOUND",
                    f"Asset {edit.asset_id!r} is not in project {project.project_id!r}",
                    location={"asset_id": edit.asset_id},
                    suggestions=[{"action": "video_media", "params": {"action": "list"}}],
                )
            track_id = _TRACK_BY_KIND[edit.track]
            _ensure_track(track_id, edit.track)
            in_fr = _pick_timing(edit.in_sec, edit.in_frames, fps, field_name="in", min_frames=0) or 0
            dur_fr = _pick_timing(edit.duration_sec, edit.duration_frames, fps, field_name="duration", min_frames=1)
            if dur_fr is None:
                dur_fr = max(1, _asset_default_duration_frames(meta.get(edit.asset_id), fps) - in_fr)
            at_frame: int | None = None
            if isinstance(edit, SimpleInsertOp):
                at_frame = _pick_timing(edit.at_sec, edit.at_frames, fps, field_name="at", min_frames=0)
            cid = _next_clip_id(edit.clip_id, idx)
            created_clip_ids.append(cid)
            ops.append({
                "op": "insert_clip",
                "track_id": track_id,
                "asset_id": edit.asset_id,
                "clip_id": cid,
                "at_frame": at_frame,
                "duration_frames": dur_fr,
                "src_in": in_fr,
            })
            summaries.append(f"{edit.type} {edit.asset_id}->{cid}")
            continue

        if isinstance(edit, SimpleTrimOp):
            cid = _resolve_clip_ref(edit.clip_id, created_clip_ids)
            start_fr = _pick_timing(edit.start_sec, edit.start_frames, fps, field_name="start", min_frames=0)
            dur_fr = _pick_timing(edit.duration_sec, edit.duration_frames, fps, field_name="duration", min_frames=1)
            trim_in_fr = _pick_timing(edit.in_sec, edit.in_frames, fps, field_name="in", min_frames=0)
            out_fr = _pick_timing(edit.out_sec, edit.out_frames, fps, field_name="out", min_frames=1)
            if all(v is None for v in (start_fr, dur_fr, trim_in_fr, out_fr)):
                raise err("SCHEMA", "trim requires at least one of start, duration, in, or out")
            payload: dict[str, Any] = {"op": "trim", "clip_id": cid}
            if start_fr is not None:
                payload["start_frame"] = start_fr
            if dur_fr is not None:
                payload["duration_frames"] = dur_fr
            if trim_in_fr is not None:
                payload["src_in"] = trim_in_fr
            if out_fr is not None:
                payload["src_out"] = out_fr
            ops.append(payload)
            summaries.append(f"trim {cid}")
            continue

        if isinstance(edit, SimpleSplitOp):
            cid = _resolve_clip_ref(edit.clip_id, created_clip_ids)
            at_fr = _pick_timing(edit.at_sec, edit.at_frames, fps, field_name="at", min_frames=1)
            if at_fr is None:
                raise err("SCHEMA", "split requires at_sec or at_frames")
            ops.append({"op": "split_at", "clip_id": cid, "at_frame": at_fr})
            summaries.append(f"split {cid}@{at_fr}")
            continue

        if isinstance(edit, SimpleMoveOp):
            cid = _resolve_clip_ref(edit.clip_id, created_clip_ids)
            to_fr = _pick_timing(edit.to_sec, edit.to_frames, fps, field_name="to", min_frames=0)
            if to_fr is None and not edit.to_track_id:
                raise err("SCHEMA", "move requires to_sec, to_frames, or to_track_id")
            payload = {"op": "move_clip", "clip_id": cid}
            if edit.to_track_id:
                payload["to_track_id"] = edit.to_track_id
            if to_fr is not None:
                payload["to_frame"] = to_fr
            ops.append(payload)
            summaries.append(f"move {cid}")
            continue

        if isinstance(edit, SimpleRemoveOp):
            cid = _resolve_clip_ref(edit.clip_id, created_clip_ids)
            ops.append({"op": "ripple_delete" if edit.ripple else "remove_clip", "clip_id": cid})
            summaries.append(f"remove {cid}")
            continue

        if isinstance(edit, SimpleReorderOp):
            try:
                track = project.track(edit.track_id)
            except KeyError:
                raise err("NOT_FOUND", f"Track {edit.track_id!r} not found", location={"track_id": edit.track_id}) from None
            current_ids = [c.id for c in track.clips]
            if len(edit.clip_ids) != len(set(edit.clip_ids)):
                raise err("SCHEMA", "reorder clip_ids must be unique")
            if set(edit.clip_ids) != set(current_ids):
                raise err(
                    "SCHEMA",
                    f"reorder clip_ids must include every clip currently on track {edit.track_id}",
                    location={"track_id": edit.track_id},
                    details={"expected_clip_ids": current_ids},
                )
            by_id = {c.id: c for c in track.clips}
            cursor = min((c.start_frame for c in track.clips), default=0)
            for cid in edit.clip_ids:
                ops.append({"op": "move_clip", "clip_id": cid, "to_frame": cursor})
                cursor += by_id[cid].duration_frames
            summaries.append(f"reorder {edit.track_id} ({len(edit.clip_ids)} clips)")
            continue

        if isinstance(edit, SimpleTransitionOp):
            left = _resolve_clip_ref(edit.left_clip_id, created_clip_ids)
            right = _resolve_clip_ref(edit.right_clip_id, created_clip_ids)
            eff = _DEFAULT_TRANSITION_MAP.get(edit.effect, edit.effect)
            if not eff.startswith("transition."):
                eff = f"transition.{eff}"
            dur_fr = _pick_timing(edit.duration_sec, edit.duration_frames, fps, field_name="duration", min_frames=0)
            if dur_fr is None:
                dur_fr = 0 if eff == "transition.cut" else max(1, int(round(0.4 * float(fps))))
            ops.append({
                "op": "set_transition",
                "left_clip_id": left,
                "right_clip_id": right,
                "effect_id": eff,
                "duration_frames": dur_fr,
            })
            summaries.append(f"transition {left}->{right} ({eff})")
            continue

        if isinstance(edit, SimpleAudioGainOp):
            cid = _resolve_clip_ref(edit.clip_id, created_clip_ids)
            ops.append({"op": "set_gain", "clip_id": cid, "gain_db": float(edit.gain_db)})
            summaries.append(f"gain {cid}={edit.gain_db}dB")
            continue

        if isinstance(edit, SimpleTrackMuteOp):
            ops.append({"op": "set_track_mute", "track_id": edit.track_id, "muted": bool(edit.muted)})
            summaries.append(f"{'mute' if edit.muted else 'unmute'} {edit.track_id}")
            continue

        if isinstance(edit, SimpleAddTitleOp):
            start_fr = _pick_timing(edit.start_sec, edit.start_frames, fps, field_name="start", min_frames=0)
            dur_fr = _pick_timing(edit.duration_sec, edit.duration_frames, fps, field_name="duration", min_frames=1)
            cid = _next_clip_id(edit.clip_id, idx)
            created_clip_ids.append(cid)
            ops.append({
                "op": "add_text",
                "track_id": edit.track_id,
                "clip_id": cid,
                "text": edit.text,
                "start_frame": 0 if start_fr is None else start_fr,
                "duration_frames": max(1, int(round(3.0 * float(fps)))) if dur_fr is None else dur_fr,
                "style_id": edit.style,
                "lang": edit.lang,
            })
            summaries.append(f"add_title {cid}")
            continue

        if isinstance(edit, SimpleMotionOp):
            cid = _resolve_clip_ref(edit.clip_id, created_clip_ids)
            try:
                _tr, target_clip = project.find_clip(cid)
                end_fr = max(1, int(target_clip.duration_frames) - 1)
            except KeyError:
                # Try inferred duration from prior batch insert/append when referencing created clip.
                matched_dur = next(
                    (
                        int(item.get("duration_frames", 30))
                        for item in reversed(ops)
                        if item.get("op") in ("insert_clip", "add_text") and item.get("clip_id") == cid
                    ),
                    max(1, int(round(3.0 * float(fps)))),
                )
                end_fr = max(1, matched_dur - 1)
            ops.append({
                "op": "motion_add",
                "clip_id": cid,
                "property": edit.property,
                "mode": edit.mode,
                "keyframes": [
                    {"frame": 0, "value": float(edit.start_value), "interp": edit.interp},
                    {"frame": end_fr, "value": float(edit.end_value), "interp": edit.interp},
                ],
            })
            summaries.append(f"motion {cid}.{edit.property}")
            continue

        if isinstance(edit, SimpleSpeedOp):
            cid = _resolve_clip_ref(edit.clip_id, created_clip_ids)
            ops.append({"op": "set_speed", "clip_id": cid, "rate": float(edit.rate)})
            summaries.append(f"speed {cid}={edit.rate}x")
            continue

        if isinstance(edit, SimpleRemoveSilenceOp):
            cid = _resolve_clip_ref(edit.clip_id, created_clip_ids)
            if edit.ranges_sec is not None and edit.ranges_frames is not None:
                raise err("SCHEMA", "Provide either ranges_sec OR ranges_frames, not both")
            compiled_ranges: list[dict[str, int]] = []
            if edit.ranges_frames is not None:
                for pair in edit.ranges_frames:
                    if len(pair) != 2 or int(pair[1]) <= int(pair[0]) or int(pair[0]) < 0:
                        raise err("SCHEMA", f"Invalid frame silence range: {pair}")
                    compiled_ranges.append({"start_frame": int(pair[0]), "end_frame": int(pair[1])})
            elif edit.ranges_sec is not None:
                for fpair in edit.ranges_sec:
                    if len(fpair) != 2:
                        raise err("SCHEMA", f"Invalid second silence range: {fpair}")
                    s_fr = _sec_to_frames(float(fpair[0]), fps, min_frames=0)
                    e_fr = _sec_to_frames(float(fpair[1]), fps, min_frames=1)
                    if e_fr <= s_fr:
                        raise err("SCHEMA", f"Empty or inverted silence range after quantization: {fpair}")
                    compiled_ranges.append({"start_frame": s_fr, "end_frame": e_fr})
            else:
                raise err("SCHEMA", "remove_silence requires ranges_sec or ranges_frames")
            ops.append({"op": "remove_silence", "clip_id": cid, "ranges": compiled_ranges})
            summaries.append(f"remove_silence {cid} ({len(compiled_ranges)} spans)")
            continue

        if isinstance(edit, SimpleTranscriptOp):
            from vidcraft.app.transcript_edit import (
                compile_delete_by_transcript,
                compile_trim_sentence,
                detect_fillers,
                detect_repeated_sentences,
            )
            from vidcraft.media import transcripts as _transcripts

            target_asset = edit.asset_id
            if not target_asset:
                manifest = get_assets_manifest(settings, project.project_id)
                candidates = [
                    aid for aid in manifest
                    if _transcripts.transcript_path(settings, project.project_id, aid).exists()
                ]
                if len(candidates) != 1:
                    raise err(
                        "SCHEMA",
                        "transcript edit requires asset_id (or exactly one asset with a transcript)",
                        location={"asset_id": edit.asset_id},
                    )
                target_asset = candidates[0]
            if edit.action == "trim":
                if edit.start_ms is None or edit.end_ms is None:
                    raise err("SCHEMA", "transcript trim requires start_ms and end_ms")
                plan = compile_trim_sentence(
                    project, float(edit.start_ms), float(edit.end_ms),
                    asset_id=target_asset, track_id="V1",
                )
                ops.extend(plan["ops"])
                summaries.append(
                    f"trim_sentence {target_asset} [{edit.start_ms},{edit.end_ms}]ms"
                )
                continue
            view = _transcripts.load_editable_transcript(settings, project.project_id, target_asset)
            cues = list(view.get("cues") or [])
            ranges_ms: list[dict[str, Any]] = []
            if edit.start_ms is not None or edit.end_ms is not None:
                if edit.start_ms is None or edit.end_ms is None or edit.end_ms <= edit.start_ms:
                    raise err("SCHEMA", "transcript range needs 0 <= start_ms < end_ms")
                ranges_ms.append({"start_ms": float(edit.start_ms),
                                  "end_ms": float(edit.end_ms)})
            candidates_list: list[dict[str, Any]] = []
            if edit.cleanup in ("fillers", "all"):
                candidates_list.extend(detect_fillers(
                    cues, min_confidence=float(edit.min_confidence)))
            if edit.cleanup in ("repeats", "all"):
                candidates_list.extend(detect_repeated_sentences(
                    cues, min_confidence=float(edit.min_confidence)))
            plan = compile_delete_by_transcript(
                project, cues=cues, asset_id=target_asset,
                cue_indices=list(edit.cue_indices or []),
                ranges_ms=ranges_ms or None,
                candidates=candidates_list or None,
                min_confidence=float(edit.min_confidence) if candidates_list else None,
                track_id="V1",
            )
            ops.extend(plan["ops"])
            summaries.append(
                f"transcript_{edit.cleanup} {target_asset} ({len(plan['cuts'])} cuts)"
            )

    return ops, created_clip_ids, "; ".join(summaries[:6])


class SimpleToolsService:
    """Cohesive handler object bound to Settings/TrustStore getters and SessionManager."""

    def __init__(
        self,
        *,
        get_settings: Any,
        get_trust_store: Any,
        session_manager: SessionManager | None = None,
    ) -> None:
        self._get_settings = get_settings
        self._get_trust_store = get_trust_store
        self.sessions = session_manager or SESSION_MANAGER

    def _resolve_target(
        self,
        *,
        session_id: str = "",
        project_id: str = "",
        expected_revision: int | None = None,
    ) -> tuple[Settings, SessionState | None, Project]:
        s = self._get_settings()
        st: SessionState | None = None
        if session_id:
            st = self.sessions.get_session(session_id)
            if project_id and project_id != st.project_id:
                raise err(
                    "POLICY",
                    f"Session {session_id!r} is bound to project {st.project_id!r}, not {project_id!r}",
                    location={"session_id": session_id, "project_id": project_id},
                )
            pid = st.project_id
        elif project_id:
            pid = project_id
        else:
            raise err(
                "SCHEMA",
                "Pass session_id (recommended) or project_id",
                suggestions=[{"action": "video_project", "params": {"action": "open"}}],
            )
        proj = load_edit_revision(s, pid, expected_revision)
        return s, st, proj

    def _project_summary(self, project: Project, *, missing: list[str] | None = None, detail: str = "normal") -> dict[str, Any]:
        fps = _fps_fraction(project)
        dur_frames = project.duration_frames()
        summary: dict[str, Any] = {
            "project_id": project.project_id,
            "revision": project.revision,
            "profile": project.profile_id,
            "canvas": [project.canvas.width, project.canvas.height],
            "fps": float(round(float(fps), 3)),
            "duration_sec": _frames_to_sec(dur_frames, fps),
            "duration_frames": dur_frames,
            "tracks": [
                {
                    "id": t.id,
                    "type": t.type,
                    "clips": len(t.clips),
                    "muted": t.muted,
                    "locked": t.locked,
                }
                for t in project.tracks
            ],
        }
        if missing:
            summary["missing_assets"] = list(missing)
        if project.template_id:
            summary["template"] = {
                "id": project.template_id,
                "version": project.template_version,
                "instance_id": project.template_instance_id,
                "aspect": project.template_aspect,
            }
        if project.brand_kit:
            summary["brand_kit_name"] = str(project.brand_kit.get("name") or "")
        if detail == "detailed":
            summary["clip_ids"] = [
                {
                    "clip_id": c.id,
                    "track_id": t.id,
                    "start_sec": _frames_to_sec(c.start_frame, fps),
                    "duration_sec": _frames_to_sec(c.duration_frames, fps),
                    **({"asset_id": c.asset_id} if c.asset_id else {}),
                    **({"text": c.text[:80]} if c.text else {}),
                }
                for t in project.tracks
                for c in t.clips[:50]
            ]
        return summary

    # 1. video_project
    def video_project(
        self,
        *,
        action: Literal[
            "create", "open", "list", "inspect", "close_session",
            "template_list", "template_inspect", "template_preview",
            "apply_template", "brand_kit_get", "brand_kit_set",
        ] = "open",
        project_id: str = "",
        session_id: str = "",
        name: str = "Untitled",
        profile: str = "short_vertical",
        media_mode: Literal["copy", "link"] = "copy",
        media_paths: list[str] | None = None,
        detail: Literal["summary", "normal", "detailed"] = "normal",
        template_id: str = "",
        template_params: dict[str, Any] | None = None,
        aspect: str = "",
        instance_id: str = "default",
        brand_kit: dict[str, Any] | None = None,
        captions: list[SimpleCaptionCue] | None = None,
        base_revision: Annotated[int | None, Field(ge=1)] = None,
        request_id: str = "",
    ) -> dict[str, Any]:
        from vidcraft.app.assets import ingest_local
        from vidcraft.app.projects import create_project, list_profiles, list_projects, open_project

        s = self._get_settings()
        try:
            if action == "template_list":
                from vidcraft.templates.service import list_templates

                catalog = list_templates()
                templates = [
                    {
                        "id": t["id"], "name": t["name"], "version": t["version"],
                        "supported_aspects": t["supported_aspects"],
                        "required_capabilities": t["required_capabilities"],
                        "fallback": t["fallback"],
                        "description": t["description"],
                    }
                    for t in catalog["templates"]
                ]
                return _compact_ok(
                    summary=f"{len(templates)} template(s) available",
                    data={"templates": templates, "caption_presets": catalog["caption_presets"]},
                    next_actions=["video_project"],
                )

            if action == "template_inspect":
                from vidcraft.templates.service import template_details

                if not template_id:
                    return _compact_error(err("SCHEMA", "template_inspect requires template_id").payload)
                tpl_detail = template_details(
                    template_id, aspect=aspect or None,
                    overrides=template_params or {},
                )
                return _compact_ok(
                    summary=f"{tpl_detail['name']} v{tpl_detail['version']}",
                    data=tpl_detail,
                )

            if action == "template_preview":
                import base64

                from vidcraft.app.brand_kit import load_brand_kit
                from vidcraft.templates.service import preview_template

                if not template_id:
                    return _compact_error(err("SCHEMA", "template_preview requires template_id").payload)
                preview_kit = brand_kit
                if preview_kit is None and project_id:
                    loaded_preview = load_brand_kit(s, project_id)
                    preview_kit = loaded_preview.model_dump(mode="json") if loaded_preview else None
                cue_dicts = [
                    c.model_dump(exclude_none=True) if hasattr(c, "model_dump") else c
                    for c in (captions or [])
                ]
                png, meta = preview_template(
                    template_id, aspect=aspect or "9:16",
                    overrides=template_params or {}, brand_kit=preview_kit,
                    captions=cue_dicts or None,
                )
                meta["png_base64"] = base64.b64encode(png).decode("ascii")
                return _compact_ok(
                    summary=f"Template preview {meta['template_name']} ({meta['aspect']})",
                    data=meta,
                )

            if action == "brand_kit_get":
                from vidcraft.app.brand_kit import load_brand_kit

                _s, st, p = self._resolve_target(session_id=session_id, project_id=project_id)
                fetched_kit = load_brand_kit(s, p.project_id, project=p)
                return _compact_ok(
                    session_id=st.session_id if st else "",
                    project_id=p.project_id,
                    revision=p.revision,
                    summary=f"Brand kit {'present' if fetched_kit else 'not set'}",
                    data={"brand_kit": fetched_kit.model_dump(mode="json") if fetched_kit else None},
                )

            if action == "brand_kit_set":
                from vidcraft.app.brand_kit import load_brand_kit, set_brand_kit

                _s, st, p = self._resolve_target(session_id=session_id, project_id=project_id)
                if brand_kit is None:
                    return _compact_error(
                        err("SCHEMA", "brand_kit_set requires brand_kit").payload,
                        session_id=st.session_id if st else "",
                        project_id=p.project_id,
                    )
                expected = base_revision if base_revision is not None else (
                    st.last_revision if st else p.revision
                )
                res = set_brand_kit(
                    s, p.project_id, brand_kit, base_revision=expected,
                    request_id=request_id,
                )
                new_rev = int(res["revision"])
                self.sessions.update_revision(
                    st.session_id if st else "", p.project_id, new_rev,
                    parent_revision=p.revision, summary="Update brand kit",
                )
                saved_kit = load_brand_kit(s, p.project_id)
                return _compact_ok(
                    session_id=st.session_id if st else "",
                    project_id=p.project_id,
                    revision=new_rev,
                    summary="Brand kit saved",
                    data={"brand_kit": saved_kit.model_dump(mode="json") if saved_kit else None},
                    next_actions=["video_project", "video_edit"],
                )

            if action == "apply_template":
                from vidcraft.templates.service import apply_template

                if not template_id:
                    return _compact_error(err("SCHEMA", "apply_template requires template_id").payload)
                _s, st, p = self._resolve_target(session_id=session_id, project_id=project_id)
                expected = base_revision if base_revision is not None else (
                    st.last_revision if st else p.revision
                )
                cue_dicts = [
                    c.model_dump(exclude_none=True) if hasattr(c, "model_dump") else c
                    for c in (captions or [])
                ]
                res = apply_template(
                    s, self._get_trust_store(), p.project_id, template_id,
                    base_revision=expected, overrides=template_params or {},
                    aspect=aspect or None, instance_id=instance_id or "default",
                    brand_kit=brand_kit, captions=cue_dicts or None,
                    request_id=request_id,
                )
                new_rev = int(res["revision"])
                self.sessions.update_revision(
                    st.session_id if st else "", p.project_id, new_rev,
                    parent_revision=p.revision,
                    summary=f"Apply template {res['template_id']} v{res['template_version']}",
                )
                return _compact_ok(
                    session_id=st.session_id if st else "",
                    project_id=p.project_id,
                    revision=new_rev,
                    summary=f"Applied {res['template_name']} v{res['template_version']} ({res['aspect']})",
                    data={
                        "template_id": res["template_id"],
                        "template_version": res["template_version"],
                        "instance_id": res["instance_id"],
                        "aspect": res["aspect"],
                        "effective_params": res["effective_params"],
                        "compatibility": res["compatibility"],
                        "manifest": res["manifest"],
                        "op_count": res["op_count"],
                    },
                    warnings=res.get("warnings"),
                    next_actions=["video_preview", "video_export"],
                )

            if action == "list":
                projects = list_projects(s)
                if detail == "summary":
                    items = [
                        {"project_id": p.get("project_id"), "name": p.get("name"), "revision": p.get("current_revision")}
                        for p in projects
                    ]
                else:
                    items = projects
                profiles = list_profiles()
                return _compact_ok(
                    summary=f"{len(projects)} project(s) in workspace",
                    data={
                        "projects": items,
                        "profiles": [pr["id"] for pr in profiles] if detail == "summary" else profiles,
                    },
                    next_actions=["video_project"],
                )

            if action == "close_session":
                if not session_id:
                    return _compact_error(err("SCHEMA", "close_session requires session_id").payload)
                closed = self.sessions.close_session(session_id)
                if not closed:
                    return _compact_error(err("NOT_FOUND", f"Session {session_id!r} not found", location={"session_id": session_id}).payload)
                return _compact_ok(session_id=session_id, summary="Session closed; project saved on disk", data={"closed": True})

            if action == "create":
                p = create_project(
                    s, name, profile, media_mode=media_mode,
                    brand_kit=brand_kit or "",
                )
                ingested: list[dict[str, Any]] = []
                failed_media: list[dict[str, Any]] = []
                ingested_ids: list[str] = []
                for raw_path in media_paths or []:
                    try:
                        meta = ingest_local(s, p.project_id, Path(raw_path).expanduser(), mode=media_mode, strict_probe=True)
                        ingested.append(_compact_asset(meta["asset_id"], meta, detail=detail))
                        ingested_ids.append(meta["asset_id"])
                    except DomainError as exc:
                        failed_media.append({"path": raw_path, "error": dict(exc.payload)})
                    except Exception as exc:  # noqa: BLE001
                        failed_media.append({"path": raw_path, "error": {"code": "MEDIA", "message": str(exc)[:300]}})

                st = self.sessions.open_session(
                    p.project_id,
                    p.revision,
                    asset_ids=ingested_ids,
                    summary=f"Created project {p.project_id}",
                )
                warnings: list[str] = []
                if failed_media:
                    warnings.append(f"{len(failed_media)} media file(s) failed validation; inspect data.failed_media")
                data: dict[str, Any] = {**self._project_summary(p, detail=detail)}
                if ingested:
                    data["ingested"] = ingested
                if failed_media:
                    data["failed_media"] = failed_media
                    data["partial_failure"] = True
                next_acts = ["video_edit"] if ingested_ids else ["video_media"]
                return _compact_ok(
                    session_id=st.session_id,
                    project_id=p.project_id,
                    revision=p.revision,
                    summary=f"Created {p.project_id} ({len(ingested)} media ingested)",
                    data=data,
                    warnings=warnings,
                    next_actions=next_acts,
                )

            if action == "open":
                if not project_id:
                    return _compact_error(err("SCHEMA", "open requires project_id", suggestions=[{"action": "video_project", "params": {"action": "list"}}]).payload)
                info = open_project(s, project_id)
                p = load_project(s, project_id)
                st = self.sessions.open_session(project_id, p.revision, summary=f"Opened {project_id}")
                warnings = []
                if info.get("missing"):
                    warnings.append(f"{len(info['missing'])} missing asset(s) detected")
                return _compact_ok(
                    session_id=st.session_id,
                    project_id=project_id,
                    revision=p.revision,
                    summary=f"Opened {project_id} at revision {p.revision}",
                    data=self._project_summary(p, missing=info.get("missing"), detail=detail),
                    warnings=warnings,
                    next_actions=["video_edit", "video_preview"],
                )

            if action == "inspect":
                _s, insp_st, p = self._resolve_target(session_id=session_id, project_id=project_id)
                return _compact_ok(
                    session_id=insp_st.session_id if insp_st else "",
                    project_id=p.project_id,
                    revision=p.revision,
                    summary=f"Project {p.project_id} revision {p.revision}",
                    data=self._project_summary(p, detail=detail),
                    next_actions=["video_edit", "video_preview", "video_export"],
                )

            return _compact_error(err("SCHEMA", f"Unsupported action {action!r}").payload)
        except Exception as exc:  # noqa: BLE001
            return _wrap_exception(exc, session_id=session_id, project_id=project_id)

    # 2. video_media
    def video_media(
        self,
        *,
        session_id: str = "",
        project_id: str = "",
        action: Literal["ingest", "list", "inspect"] = "list",
        paths: list[str] | None = None,
        mode: Literal["project", "copy", "link"] = "project",
        asset_ids: list[str] | None = None,
        kind: str = "",
        detail: Literal["summary", "normal", "detailed"] = "normal",
        offset: int = 0,
        limit: int = 25,
    ) -> dict[str, Any]:
        from vidcraft.app.assets import _resolve_asset, get_assets_manifest, ingest_local

        try:
            s, st, p = self._resolve_target(session_id=session_id, project_id=project_id)
            sid = st.session_id if st else ""
            if action == "ingest":
                if not paths:
                    return _compact_error(
                        err("SCHEMA", "ingest requires at least one file path in paths").payload,
                        session_id=sid,
                        project_id=p.project_id,
                    )
                ingested: list[dict[str, Any]] = []
                failed: list[dict[str, Any]] = []
                new_ids: list[str] = []
                for raw_path in paths:
                    try:
                        meta = ingest_local(s, p.project_id, Path(raw_path).expanduser(), mode=mode, strict_probe=True)
                        ingested.append(_compact_asset(meta["asset_id"], meta, detail=detail))
                        new_ids.append(meta["asset_id"])
                    except DomainError as exc:
                        failed.append({"path": raw_path, "error": dict(exc.payload)})
                    except Exception as exc:  # noqa: BLE001
                        failed.append({"path": raw_path, "error": {"code": "MEDIA", "message": str(exc)[:300]}})

                if st is not None and new_ids:
                    st.record_assets(new_ids)
                if not ingested:
                    first_err = failed[0]["error"]
                    first_details = dict(first_err.get("details") or {})
                    first_details["failed"] = failed
                    first_err["details"] = first_details
                    return _compact_error(first_err, session_id=sid, project_id=p.project_id)
                warnings = [f"{len(failed)} file(s) failed validation"] if failed else []
                data: dict[str, Any] = {"ingested": ingested}
                if failed:
                    data["failed"] = failed
                return _compact_ok(
                    session_id=sid,
                    project_id=p.project_id,
                    revision=p.revision,
                    summary=f"Ingested {len(ingested)} asset(s)" + (f" ({len(failed)} failed)" if failed else ""),
                    data=data,
                    warnings=warnings,
                    next_actions=["video_edit"],
                )

            if action in ("list", "inspect"):
                manifest = get_assets_manifest(s, p.project_id)
                if kind:
                    kinds = {k.strip().lower() for k in kind.split(",") if k.strip()}
                    manifest = {aid: info for aid, info in manifest.items() if str(info.get("kind", "")).lower() in kinds}
                missing_ids: list[str] = []
                if asset_ids is not None:
                    missing_ids = [aid for aid in asset_ids if aid not in manifest]
                    selected = [(aid, manifest[aid]) for aid in dict.fromkeys(asset_ids) if aid in manifest]
                else:
                    selected = list(manifest.items())
                page = selected[offset: offset + limit]
                assets_out = []
                for aid, info in page:
                    row = _compact_asset(aid, info, detail=detail)
                    resolved = _resolve_asset(s, p.project_id, info)
                    row["file_present"] = resolved.is_file()
                    assets_out.append(row)
                next_off = offset + len(page)
                data = {"assets": assets_out, "total": len(selected)}
                if next_off < len(selected):
                    data["next_offset"] = next_off
                if missing_ids:
                    data["missing_asset_ids"] = missing_ids
                return _compact_ok(
                    session_id=sid,
                    project_id=p.project_id,
                    revision=p.revision,
                    summary=f"{len(assets_out)} asset(s) returned (total {len(selected)})",
                    data=data,
                )

            return _compact_error(err("SCHEMA", f"Unsupported action {action!r}").payload, session_id=sid, project_id=p.project_id)
        except Exception as exc:  # noqa: BLE001
            return _wrap_exception(exc, session_id=session_id, project_id=project_id)

    # 3. video_edit (propose / apply with session proposals & idempotency)
    def video_edit(
        self,
        *,
        session_id: str = "",
        project_id: str = "",
        mode: Literal["propose", "apply"] = "propose",
        proposal_id: str = "",
        base_revision: int | None = None,
        request_id: str = "",
        edits: list[SimpleEditOp] | None = None,
        detail: Literal["summary", "normal", "detailed"] = "normal",
    ) -> dict[str, Any]:
        from vidcraft.mcp.contracts import PatchIn
        from vidcraft.mcp.tools.timeline import timeline_patch_impl

        try:
            s = self._get_settings()
            trust = self._get_trust_store()
            st = self.sessions.get_session(session_id) if session_id else None
            pid = st.project_id if st else project_id
            if not pid:
                raise err("SCHEMA", "Pass session_id (recommended) or project_id", suggestions=[{"action": "video_project"}])
            if st and project_id and project_id != st.project_id:
                raise err("POLICY", f"Session {session_id!r} belongs to {st.project_id!r}, not {project_id!r}")

            if mode == "propose":
                if not edits:
                    raise err("SCHEMA", "propose mode requires non-empty edits")
                expected_rev = base_revision if base_revision is not None else (st.last_revision if st else None)
                proj = load_edit_revision(s, pid, expected_rev)
                ops, created_clips, summary = compile_simple_edits(s, proj, edits)
                patch_res = timeline_patch_impl(
                    s,
                    trust,
                    PatchIn(
                        project_id=pid,
                        base_revision=proj.revision,
                        ops=ops,
                        dry_run=True,
                    ),
                )
                if not patch_res.get("ok"):
                    return _compact_error(patch_res["error"], session_id=session_id, project_id=pid)
                impact = (patch_res.get("data") or {}).get("impact") or {}
                prop_id = ""
                if st is not None:
                    prop = self.sessions.store_proposal(
                        st.session_id,
                        pid,
                        base_revision=proj.revision,
                        ops=ops,
                        impact=impact,
                        summary=summary,
                        created_clip_ids=created_clips,
                    )
                    prop_id = prop.proposal_id
                    st.last_revision = proj.revision
                data: dict[str, Any] = {
                    "mode": "propose",
                    "base_revision": proj.revision,
                    "would_be_revision": proj.revision + 1,
                    "op_count": len(ops),
                }
                if prop_id:
                    data["proposal_id"] = prop_id
                if created_clips:
                    data["created_clip_ids"] = created_clips
                if detail == "detailed":
                    data["impact"] = impact
                return _compact_ok(
                    session_id=st.session_id if st else "",
                    project_id=pid,
                    revision=proj.revision,
                    summary=f"Proposal ready ({len(ops)} ops): {summary}",
                    data=data,
                    warnings=patch_res.get("warnings"),
                    next_actions=["video_edit"],
                )

            if mode == "apply":
                if proposal_id:
                    if not st:
                        raise err("SCHEMA", "Applying a proposal_id requires session_id")
                    prop = self.sessions.get_proposal(st.session_id, pid, proposal_id)
                    if edits:
                        raise err("SCHEMA", "Pass either proposal_id OR direct edits, not both")
                    if prop.applied:
                        if request_id and request_id != prop.applied_request_id:
                            raise err(
                                "IDEMPOTENCY_CONFLICT",
                                f"Proposal {proposal_id!r} was already applied under a different request_id",
                                location={"proposal_id": proposal_id, "project_id": pid},
                            )
                        replay = dict(prop.applied_result or {})
                        replay["idempotent_replay"] = True
                        return _compact_ok(
                            session_id=st.session_id,
                            project_id=pid,
                            revision=int(replay.get("new_revision", st.last_revision)),
                            summary=f"Replayed already-applied proposal {proposal_id}",
                            data=replay,
                            next_actions=["video_preview", "video_history"],
                        )
                    target_base_rev = prop.base_revision if base_revision is None else int(base_revision)
                    if target_base_rev != prop.base_revision:
                        raise err("CONFLICT", "base_revision mismatches proposal base_revision")
                    req_id = request_id or f"prop-{proposal_id}"
                    ops = prop.ops
                    created_clips = list(prop.created_clip_ids)
                    summary = prop.summary
                else:
                    if not edits:
                        raise err("SCHEMA", "apply mode requires proposal_id or edits")
                    expected_rev = base_revision if base_revision is not None else (st.last_revision if st else None)
                    if expected_rev is None:
                        raise err("SCHEMA", "Stateless apply without session_id requires base_revision")
                    proj = load_edit_revision(s, pid, expected_rev)
                    target_base_rev = proj.revision
                    ops, created_clips, summary = compile_simple_edits(s, proj, edits)
                    req_id = request_id or f"edit-{uuid.uuid4().hex[:12]}"

                patch_res = timeline_patch_impl(
                    s,
                    trust,
                    PatchIn(
                        project_id=pid,
                        base_revision=target_base_rev,
                        ops=ops,
                        request_id=req_id,
                        dry_run=False,
                    ),
                )
                if not patch_res.get("ok"):
                    return _compact_error(patch_res["error"], session_id=session_id, project_id=pid)

                new_rev = int(patch_res["revision"])
                self.sessions.update_revision(
                    st.session_id if st else "",
                    pid,
                    new_rev,
                    parent_revision=target_base_rev,
                    summary=summary,
                    clip_ids=created_clips,
                )
                applied_data: dict[str, Any] = {
                    "mode": "apply",
                    "new_revision": new_rev,
                    "request_id": req_id,
                }
                if (patch_res.get("data") or {}).get("idempotent_replay"):
                    applied_data["idempotent_replay"] = True
                if created_clips:
                    applied_data["created_clip_ids"] = created_clips
                if detail == "detailed":
                    applied_data["impact"] = (patch_res.get("data") or {}).get("impact") or {}
                if proposal_id and st is not None:
                    applied_data["proposal_id"] = proposal_id
                    self.sessions.mark_proposal_applied(
                        st.session_id, proposal_id, request_id=req_id, result=applied_data,
                    )
                return _compact_ok(
                    session_id=st.session_id if st else "",
                    project_id=pid,
                    revision=new_rev,
                    summary=f"Applied revision {new_rev}: {summary}",
                    data=applied_data,
                    warnings=patch_res.get("warnings"),
                    next_actions=["video_preview", "video_export", "video_history"],
                )

            return _compact_error(err("SCHEMA", f"Unsupported mode {mode!r}").payload, session_id=session_id, project_id=pid)
        except Exception as exc:  # noqa: BLE001
            return _wrap_exception(exc, session_id=session_id, project_id=project_id)

    def _wait_if_job(self, settings: Settings, project_id: str, res: dict[str, Any], wait_ms: int, st: SessionState | None, ctx: Any = None) -> dict[str, Any]:
        from vidcraft.mcp.tools.timeline import job_get_impl

        data = res.get("data") or {}
        job_id = str(data.get("job_id") or "")
        if st is not None and job_id:
            st.record_job(job_id)
        if not job_id or wait_ms <= 0:
            return res
        if data.get("status") in ("completed", "failed", "cancelled"):
            return res
        polled = job_get_impl(settings, project_id, job_id, wait_ms=min(30_000, max(0, int(wait_ms))), ctx=ctx)
        return polled if polled.get("ok") else res

    # 4. video_analyze
    def video_analyze(
        self,
        *,
        session_id: str = "",
        project_id: str = "",
        action: Literal["scan", "transcribe", "search", "footage", "detect", "capabilities", "shorts"] = "scan",
        asset_id: str = "",
        kinds: list[str] | None = None,
        query: str = "",
        search_mode: Literal["keyword", "semantic", "transcript", "transcript_semantic"] = "keyword",
        language: str = "",
        offset: int = 0,
        limit: int = 20,
        wait_ms: int = 5000,
        ctx: Any = None,
    ) -> dict[str, Any]:
        from vidcraft.mcp.contracts import (
            FootageAnalyzeIn,
            FootageDetectIn,
            FootageSearchIn,
            MediaScanIn,
            TranscriptTranscribeIn,
        )
        from vidcraft.mcp.tools.media import (
            ai_status_impl,
            footage_analyze_impl,
            footage_detect_impl,
            footage_search_impl,
            media_scan_impl,
            transcript_transcribe_impl,
        )

        try:
            if action == "capabilities":
                res = ai_status_impl()
                if not res.get("ok"):
                    return _compact_error(res["error"], session_id=session_id, project_id=project_id)
                return _compact_ok(
                    session_id=session_id,
                    project_id=project_id,
                    summary="Local AI backend and weight availability",
                    data=res.get("data") or {},
                )

            s, st, p = self._resolve_target(session_id=session_id, project_id=project_id)
            sid = st.session_id if st else ""

            if action == "scan":
                if not asset_id:
                    raise err("SCHEMA", "scan requires asset_id")
                res = media_scan_impl(s, MediaScanIn(project_id=p.project_id, asset_id=asset_id, kinds=kinds or ["silence"]))
                if not res.get("ok"):
                    return _compact_error(res["error"], session_id=sid, project_id=p.project_id)
                return _compact_ok(
                    session_id=sid,
                    project_id=p.project_id,
                    revision=p.revision,
                    summary=f"Scanned {asset_id}",
                    data=res.get("data") or {},
                    next_actions=["video_edit"],
                )

            if action == "search":
                res = footage_search_impl(
                    s,
                    FootageSearchIn(
                        project_id=p.project_id,
                        query=query,
                        mode=search_mode,
                        asset_id=asset_id,
                        offset=max(0, int(offset)),
                        limit=min(50, max(1, int(limit))),
                        language=language or None,
                    ),
                )
                if not res.get("ok"):
                    return _compact_error(res["error"], session_id=sid, project_id=p.project_id)
                res = self._wait_if_job(s, p.project_id, res, wait_ms, st, ctx=ctx)
                data = res.get("data") or {}
                if "job" in data:
                    job = data["job"]
                    return _compact_ok(
                        session_id=sid,
                        project_id=p.project_id,
                        revision=p.revision,
                        summary=f"Search job {job.get('job_id')} status={job.get('status')}",
                        data={"job": job},
                        next_actions=["video_status"] if job.get("status") not in ("completed", "failed", "cancelled") else [],
                    )
                return _compact_ok(
                    session_id=sid,
                    project_id=p.project_id,
                    revision=p.revision,
                    summary=f"Search ({search_mode}) returned results",
                    data=data,
                )

            if action == "transcribe":
                if not asset_id:
                    raise err("SCHEMA", "transcribe requires asset_id")
                res = transcript_transcribe_impl(s, TranscriptTranscribeIn(project_id=p.project_id, asset_id=asset_id, language=language))
                if not res.get("ok"):
                    return _compact_error(res["error"], session_id=sid, project_id=p.project_id)
                res = self._wait_if_job(s, p.project_id, res, wait_ms, st, ctx=ctx)
                data = res.get("data") or {}
                job = data.get("job") or data
                return _compact_ok(
                    session_id=sid,
                    project_id=p.project_id,
                    revision=p.revision,
                    summary=f"Transcription {job.get('status', 'queued')}",
                    data={"job": job},
                    next_actions=["video_caption" if job.get("status") == "completed" else "video_status"],
                )

            if action == "footage":
                if not asset_id:
                    raise err("SCHEMA", "footage analysis requires asset_id")
                res = footage_analyze_impl(
                    s,
                    FootageAnalyzeIn(project_id=p.project_id, asset_id=asset_id, kinds=kinds or ["shots", "quality"]),
                )
                if not res.get("ok"):
                    return _compact_error(res["error"], session_id=sid, project_id=p.project_id)
                res = self._wait_if_job(s, p.project_id, res, wait_ms, st, ctx=ctx)
                data = res.get("data") or {}
                job = data.get("job") or data
                return _compact_ok(
                    session_id=sid,
                    project_id=p.project_id,
                    revision=p.revision,
                    summary=f"Footage analysis {job.get('status', 'queued')}",
                    data={"job": job},
                )

            if action == "detect":
                if not asset_id:
                    raise err("SCHEMA", "detect requires asset_id")
                res = footage_detect_impl(s, FootageDetectIn(project_id=p.project_id, asset_id=asset_id))
                if not res.get("ok"):
                    return _compact_error(res["error"], session_id=sid, project_id=p.project_id)
                res = self._wait_if_job(s, p.project_id, res, wait_ms, st, ctx=ctx)
                data = res.get("data") or {}
                job = data.get("job") or data
                return _compact_ok(
                    session_id=sid,
                    project_id=p.project_id,
                    revision=p.revision,
                    summary=f"Object detection {job.get('status', 'queued')}",
                    data={"job": job},
                )

            if action == "shorts":
                if not asset_id:
                    raise err("SCHEMA", "shorts requires asset_id")
                from vidcraft.app.podcast_shorts import run_podcast_shorts

                mode = query if query in (
                    "plan", "create", "create_and_preview", "create_and_export"
                ) else "plan"
                result = run_podcast_shorts(
                    s, p.project_id,
                    {"mode": mode, "asset_id": asset_id,
                     "max_candidates": max(1, min(5, int(limit)))},
                )
                if not result.get("ok"):
                    return _compact_error(result.get("error") or {}, session_id=sid, project_id=p.project_id)
                data = result.get("data") or {}
                summary = (
                    f"{len(data.get('candidates', []))} short candidate(s)"
                    if mode == "plan" else
                    f"Created {data.get('count', 0)} short variant(s)"
                )
                return _compact_ok(
                    session_id=sid,
                    project_id=p.project_id,
                    revision=p.revision,
                    summary=summary,
                    data=data,
                    next_actions=["video_preview"] if mode != "plan" else ["video_analyze"],
                )

            return _compact_error(err("SCHEMA", f"Unsupported action {action!r}").payload, session_id=sid, project_id=p.project_id)
        except Exception as exc:  # noqa: BLE001
            return _wrap_exception(exc, session_id=session_id, project_id=project_id)

    # 5. video_caption
    def video_caption(
        self,
        *,
        session_id: str = "",
        project_id: str = "",
        action: Literal["add", "import_srt", "from_transcript", "update", "export_srt", "list", "translate"] = "add",
        mode: Literal["propose", "apply"] = "apply",
        track_id: str = "T1",
        clip_id: str = "",
        text: str = "",
        start_sec: float | None = None,
        duration_sec: float | None = None,
        start_frames: int | None = None,
        duration_frames: int | None = None,
        cues: list[SimpleCaptionCue] | None = None,
        srt_path: str = "",
        asset_id: str = "",
        style: str | None = None,
        font_family: str | None = None,
        lang: str | None = None,
        export_path: str = "",
        base_revision: int | None = None,
        request_id: str = "",
    ) -> dict[str, Any]:
        # ``None`` means "unchanged" for update; add/import keep the historical
        # defaults when the caller omits them.
        supplied_style, supplied_lang = style, lang
        style = style or "caption.punchy_vi"
        lang = lang or "en"
        from vidcraft.media import transcripts as _tr
        from vidcraft.mcp.contracts import PatchIn
        from vidcraft.mcp.tools.timeline import timeline_patch_impl
        from vidcraft.render.captions import cues_to_ops
        from vidcraft.render.subtitles import write_srt

        try:
            s, st, p = self._resolve_target(
                session_id=session_id,
                project_id=project_id,
                expected_revision=None,
            )
            sid = st.session_id if st else ""
            fps = _fps_fraction(p)

            if action == "list":
                items = [
                    {
                        "clip_id": c.id,
                        "track_id": t.id,
                        "text": c.text,
                        "start_sec": _frames_to_sec(c.start_frame, fps),
                        "duration_sec": _frames_to_sec(c.duration_frames, fps),
                        "style": c.style_id,
                        "font_family": c.font_family,
                        "lang": c.lang,
                    }
                    for t in p.tracks
                    if t.type == "text"
                    for c in t.clips[:100]
                ]
                return _compact_ok(
                    session_id=sid,
                    project_id=p.project_id,
                    revision=p.revision,
                    summary=f"{len(items)} caption clip(s)",
                    data={"captions": items},
                )

            if action == "export_srt":
                dest = Path(export_path).expanduser() if export_path else (s.project_dir(p.project_id) / "exports" / f"captions_r{p.revision}.srt")
                proj_resolved = s.project_dir(p.project_id).resolve()
                if not dest.resolve().is_relative_to(proj_resolved) and not is_path_allowed(s, dest):
                    raise err("POLICY", "Subtitle export path must stay inside the project or approved roots", location={"export_path": str(dest)})
                dest.parent.mkdir(parents=True, exist_ok=True)
                out_file = write_srt(p, fps, dest)
                return _compact_ok(
                    session_id=sid,
                    project_id=p.project_id,
                    revision=p.revision,
                    summary=f"Exported captions SRT to {out_file.name}",
                    data={"path": str(out_file)},
                )

            expected_rev = base_revision if base_revision is not None else (st.last_revision if st else p.revision)
            p = load_edit_revision(s, p.project_id, expected_rev)

            ops: list[dict[str, Any]] = []
            created_ids: list[str] = []
            used_ids = _existing_clip_ids(p)

            def _alloc_id(idx: int) -> str:
                n = idx + 1
                while True:
                    cand = f"cap_r{p.revision}_{n}"
                    n += 1
                    if cand not in used_ids:
                        used_ids.add(cand)
                        return cand

            if action == "add":
                if cues:
                    try:
                        typed_cues: list[SimpleCaptionCue] = TypeAdapter(list[SimpleCaptionCue]).validate_python(cues)
                    except Exception as exc:  # noqa: BLE001
                        raise err("SCHEMA", f"Invalid caption cue: {exc}") from None
                    for idx, cue in enumerate(typed_cues):
                        st_fr = _pick_timing(cue.start_sec, cue.start_frames, fps, field_name="cue.start", min_frames=0)
                        end_fr = _pick_timing(cue.end_sec, cue.end_frames, fps, field_name="cue.end", min_frames=1)
                        if st_fr is None or end_fr is None or end_fr <= st_fr:
                            raise err("SCHEMA", "Each cue requires valid start and end timestamps (end > start)")
                        cid = _alloc_id(idx)
                        created_ids.append(cid)
                        ops.append({
                            "op": "add_text",
                            "track_id": track_id,
                            "clip_id": cid,
                            "text": cue.text,
                            "start_frame": st_fr,
                            "duration_frames": end_fr - st_fr,
                            "style_id": style,
                            "lang": cue.lang or lang,
                        })
                        if font_family:
                            ops.append({"op": "set_caption_font", "clip_id": cid, "family": font_family})
                    summary = f"Add {len(cues)} caption(s)"
                else:
                    if not text.strip():
                        raise err("SCHEMA", "add requires text or non-empty cues")
                    st_fr = _pick_timing(start_sec, start_frames, fps, field_name="start", min_frames=0)
                    dur_fr = _pick_timing(duration_sec, duration_frames, fps, field_name="duration", min_frames=1)
                    cid = _alloc_id(0)
                    created_ids.append(cid)
                    ops.append({
                        "op": "add_text",
                        "track_id": track_id,
                        "clip_id": cid,
                        "text": text,
                        "start_frame": 0 if st_fr is None else st_fr,
                        "duration_frames": max(1, int(round(3.0 * float(fps)))) if dur_fr is None else dur_fr,
                        "style_id": style,
                        "lang": lang,
                    })
                    if font_family:
                        ops.append({"op": "set_caption_font", "clip_id": cid, "family": font_family})
                    summary = f"Add caption {cid}"

            elif action == "import_srt":
                if not srt_path:
                    raise err("SCHEMA", "import_srt requires srt_path")
                ops.append({
                    "op": "import_srt",
                    "track_id": track_id,
                    "path": srt_path,
                    "lang": lang,
                    "style_id": style,
                })
                summary = f"Import subtitles from {Path(srt_path).name}"

            elif action == "from_transcript":
                if not asset_id:
                    raise err("SCHEMA", "from_transcript requires asset_id")
                page = _tr.read_page(s, p.project_id, asset_id, 0, 500)
                raw_cues = [c for c in (page.get("cues") or []) if "start_ms" in c and "end_ms" in c and c["end_ms"] > c["start_ms"]]
                if not raw_cues:
                    raise err(
                        "NOT_FOUND",
                        f"No timed transcript cues attached to {asset_id!r}; transcribe or attach SRT first (never guesses word timing)",
                        location={"asset_id": asset_id},
                        suggestions=[{"action": "video_analyze", "params": {"action": "transcribe", "asset_id": asset_id}}],
                    )
                expanded = cues_to_ops(raw_cues, track_id, int(p.timebase.fps_num), int(p.timebase.fps_den), style_id=style, lang=str(page.get("language") or lang))
                for idx, item in enumerate(expanded):
                    cid = _alloc_id(idx)
                    item["clip_id"] = cid
                    created_ids.append(cid)
                    ops.append(item)
                    if font_family:
                        ops.append({"op": "set_caption_font", "clip_id": cid, "family": font_family})
                summary = f"Build {len(expanded)} captions from transcript of {asset_id}"

            elif action == "translate":
                if not cues:
                    raise err("SCHEMA", "translate requires translated cues")
                from vidcraft.app.transcript_edit import compile_caption_translation

                try:
                    tr_cues: list[SimpleCaptionCue] = TypeAdapter(list[SimpleCaptionCue]).validate_python(cues)
                except Exception as exc:  # noqa: BLE001
                    raise err("SCHEMA", f"Invalid translated cue: {exc}") from None
                translated: list[dict[str, Any]] = []
                has_explicit_timing = any(
                    c.start_sec is not None or c.start_frames is not None
                    or c.end_sec is not None or c.end_frames is not None
                    for c in tr_cues
                )
                for idx, cue in enumerate(tr_cues):
                    tr_item: dict[str, Any] = {"text": cue.text, "cue_index": idx}
                    if cue.lang:
                        tr_item["lang"] = cue.lang
                    if has_explicit_timing:
                        st_fr = _pick_timing(cue.start_sec, cue.start_frames, fps,
                                             field_name="cue.start", min_frames=0)
                        end_fr = _pick_timing(cue.end_sec, cue.end_frames, fps,
                                              field_name="cue.end", min_frames=1)
                        if st_fr is None or end_fr is None or end_fr <= st_fr:
                            raise err("SCHEMA",
                                      "translated cues need valid start/end timestamps "
                                      "(or omit all timings to preserve source timing)")
                        tr_item["start_frame"] = st_fr
                        tr_item["duration_frames"] = end_fr - st_fr
                    translated.append(tr_item)
                target_track = "T2" if track_id == "T1" else f"{track_id}_tr"
                plan = compile_caption_translation(
                    p, translated,
                    source_track_id=track_id, target_track_id=target_track,
                    lang=lang, style_id=style,
                    mode="replace", preserve_timing=not has_explicit_timing,
                )
                for op in plan["ops"]:
                    ops.append(op)
                for map_item in plan["mapping"]:
                    created_ids.append(str(map_item["clip_id"]))
                    if font_family:
                        ops.append({"op": "set_caption_font",
                                    "clip_id": map_item["clip_id"], "family": font_family})
                summary = f"Translate {len(plan['mapping'])} caption(s) -> {lang}"

            elif action == "update":
                if not clip_id:
                    raise err("SCHEMA", "update requires clip_id")
                try:
                    t_cur, c_cur = p.find_clip(clip_id)
                except KeyError:
                    raise err("NOT_FOUND", f"Caption clip {clip_id!r} not found", location={"clip_id": clip_id}) from None
                if t_cur.type != "text":
                    raise err("SCHEMA", f"Clip {clip_id!r} is on track {t_cur.id!r}, not a text track")
                new_text = text if text else c_cur.text
                new_start = _pick_timing(start_sec, start_frames, fps, field_name="start", min_frames=0)
                new_dur = _pick_timing(duration_sec, duration_frames, fps, field_name="duration", min_frames=1)
                resolved_start = c_cur.start_frame if new_start is None else new_start
                resolved_dur = c_cur.duration_frames if new_dur is None else new_dur
                resolved_style = supplied_style if supplied_style else (c_cur.style_id or style)
                resolved_font = c_cur.font_family if font_family is None else font_family
                resolved_lang = supplied_lang if supplied_lang else c_cur.lang
                ops.append({"op": "remove_clip", "clip_id": clip_id})
                ops.append({
                    "op": "add_text",
                    "track_id": t_cur.id,
                    "clip_id": clip_id,
                    "text": new_text,
                    "start_frame": resolved_start,
                    "duration_frames": resolved_dur,
                    "style_id": resolved_style,
                    "lang": resolved_lang,
                })
                if resolved_font:
                    ops.append({"op": "set_caption_font", "clip_id": clip_id, "family": resolved_font})
                if c_cur.words and new_text == c_cur.text:
                    ops.append({"op": "caption_words", "clip_id": clip_id, "words": c_cur.words, "mode": "replace"})
                summary = f"Updated caption {clip_id}"

            else:
                return _compact_error(err("SCHEMA", f"Unsupported action {action!r}").payload, session_id=sid, project_id=p.project_id)

            is_dry = mode == "propose"
            req_id = "" if is_dry else (request_id or f"cap-{uuid.uuid4().hex[:12]}")
            patch_res = timeline_patch_impl(
                s,
                self._get_trust_store(),
                PatchIn(
                    project_id=p.project_id,
                    base_revision=p.revision,
                    ops=ops,
                    request_id=req_id,
                    dry_run=is_dry,
                ),
            )
            if not patch_res.get("ok"):
                return _compact_error(patch_res["error"], session_id=sid, project_id=p.project_id)
            if is_dry:
                return _compact_ok(
                    session_id=sid,
                    project_id=p.project_id,
                    revision=p.revision,
                    summary=f"Dry-run ok: {summary}",
                    data={"mode": "propose", "would_be_revision": p.revision + 1, "op_count": len(ops)},
                    next_actions=["video_caption"],
                )
            new_rev = int(patch_res["revision"])
            self.sessions.update_revision(sid, p.project_id, new_rev, parent_revision=p.revision, summary=summary, clip_ids=created_ids)
            return _compact_ok(
                session_id=sid,
                project_id=p.project_id,
                revision=new_rev,
                summary=summary,
                data={"new_revision": new_rev, **({"created_clip_ids": created_ids} if created_ids else {})},
                warnings=patch_res.get("warnings"),
                next_actions=["video_preview", "video_export"],
            )
        except Exception as exc:  # noqa: BLE001
            return _wrap_exception(exc, session_id=session_id, project_id=project_id)

    # 6. video_preview
    def video_preview(
        self,
        *,
        session_id: str = "",
        project_id: str = "",
        kind: Literal["frame", "storyboard", "video"] = "frame",
        frame: int | None = None,
        timestamp_sec: float | None = None,
        quality: Literal["draft", "standard", "full"] = "standard",
        n_frames: int = 6,
        resolution: str = "",
        wait_ms: int = 15000,
        revision: int | None = None,
        ctx: Any = None,
    ) -> dict[str, Any]:
        from vidcraft.mcp.tools.render import render_preview_impl, render_storyboard_impl

        try:
            s, st, p = self._resolve_target(session_id=session_id, project_id=project_id, expected_revision=revision)
            sid = st.session_id if st else ""
            fps = _fps_fraction(p)

            if kind == "frame":
                fr = _pick_timing(timestamp_sec, frame, fps, field_name="frame", min_frames=0)
                if fr is None:
                    fr = 0
                pdata, rev, warns, _next = preview_action_core(
                    s,
                    self._get_trust_store(),
                    action="frame",
                    project_id=p.project_id,
                    revision=p.revision,
                    frame=fr,
                    quality=quality,
                    session_id="",
                    inline=False,
                )
                return _compact_ok(
                    session_id=sid,
                    project_id=p.project_id,
                    revision=rev,
                    summary=f"Preview frame {fr} ({pdata.get('width')}x{pdata.get('height')}, backend={pdata.get('render_backend')})",
                    data={
                        "kind": "frame",
                        "frame_index": pdata.get("frame_index"),
                        "path": pdata.get("path"),
                        "image_uri": pdata.get("image_uri"),
                        "width": pdata.get("width"),
                        "height": pdata.get("height"),
                        "render_backend": pdata.get("render_backend"),
                        "cache_hit": pdata.get("cache_hit"),
                        "renderer_telemetry": pdata.get("renderer_telemetry") or pdata.get("telemetry") or {},
                    },
                    warnings=warns,
                    next_actions=["video_edit", "video_export"],
                )

            if kind == "video":
                kwargs: dict[str, Any] = {"revision": p.revision}
                if resolution:
                    kwargs["resolution"] = resolution
                res = render_preview_impl(s, self._get_trust_store(), p.project_id, **kwargs)
                if not res.get("ok"):
                    return _compact_error(res["error"], session_id=sid, project_id=p.project_id)
                res = self._wait_if_job(s, p.project_id, res, wait_ms, st, ctx=ctx)
                data = res.get("data") or {}
                job = data.get("job") or data
                status = str(job.get("status") or "")
                art = (job.get("artifacts") or {}).get("preview") or ""
                out_data: dict[str, Any] = {"kind": "video", "status": status}
                if job.get("job_id"):
                    out_data["job_id"] = job["job_id"]
                if art:
                    out_data["path"] = art
                for key in ("poll_interval_ms", "progress", "estimate_sec", "eta_sec"):
                    if key in job:
                        out_data[key] = job[key]
                if status in ("failed", "cancelled", "interrupted"):
                    return _compact_error(
                        err(
                            "CANCELLED" if status in ("cancelled", "interrupted") else "INTERNAL",
                            str(job.get("error") or f"Video preview job {status}"),
                            location={"job_id": str(job.get("job_id") or "")},
                            details={"status": status, "job_id": job.get("job_id")},
                            suggestions=[{"action": "video_status"}, {"action": "video_preview"}],
                        ).payload,
                        session_id=sid,
                        project_id=p.project_id,
                    )
                return _compact_ok(
                    session_id=sid,
                    project_id=p.project_id,
                    revision=p.revision,
                    summary=f"Video preview {status}" + (f": {Path(art).name}" if art else ""),
                    data=out_data,
                    warnings=res.get("warnings"),
                    next_actions=["video_export"] if status == "completed" else ["video_status", "video_cancel"],
                )

            if kind == "storyboard":
                res = render_storyboard_impl(s, self._get_trust_store(), p.project_id, n=n_frames, revision=p.revision)
                if res.get("ok") and (res.get("data") or {}).get("job_id") and wait_ms > 0:
                    waited = self._wait_if_job(s, p.project_id, res, wait_ms, st, ctx=ctx)
                    wdata = waited.get("data") or {}
                    wjob = wdata.get("job") or {}
                    if wjob.get("status") == "completed":
                        res = render_storyboard_impl(s, self._get_trust_store(), p.project_id, n=n_frames, revision=p.revision)
                    else:
                        res = waited
                if not res.get("ok"):
                    return _compact_error(res["error"], session_id=sid, project_id=p.project_id)
                data = res.get("data") or {}
                return _compact_ok(
                    session_id=sid,
                    project_id=p.project_id,
                    revision=p.revision,
                    summary="Storyboard ready" if "sheet" in data else "Storyboard job queued",
                    data={"kind": "storyboard", **data},
                    warnings=res.get("warnings"),
                    next_actions=["video_export"] if "sheet" in data else ["video_status"],
                )

            return _compact_error(err("SCHEMA", f"Unsupported preview kind {kind!r}").payload, session_id=sid, project_id=p.project_id)
        except Exception as exc:  # noqa: BLE001
            return _wrap_exception(exc, session_id=session_id, project_id=project_id)

    # 7. video_export
    def video_export(
        self,
        *,
        session_id: str = "",
        project_id: str = "",
        format: Literal["mp4", "audio_only"] = "mp4",
        profile: Literal["standard", "tiktok", "shorts", "reels", "1080p", "4k"] = "standard",
        subtitles: bool = False,
        strict_qa: bool = True,
        commercial: bool | None = None,
        allow_fallbacks: list[str] | None = None,
        review_token: str = "",
        wait_ms: int = 20000,
        revision: int | None = None,
        ctx: Any = None,
    ) -> dict[str, Any]:
        from vidcraft.mcp.tools.render import render_export_impl

        try:
            s, st, p = self._resolve_target(session_id=session_id, project_id=project_id, expected_revision=revision)
            sid = st.session_id if st else ""
            qa_out, qa_rev = inspect_project_qa(
                s,
                self._get_trust_store(),
                project_id=p.project_id,
                revision=p.revision,
                strict=bool(strict_qa),
                allow_fallbacks=list(allow_fallbacks or []),
                commercial=commercial,
            )
            pre = qa_out.get("preflight") or {}
            if not pre.get("ok"):
                return _compact_error(
                    err(
                        "PREFLIGHT",
                        "; ".join(pre.get("blocks") or ["Export blocked by QA preflight"]),
                        location={"project_id": p.project_id},
                        details={"status": "review_required", "blocks": pre.get("blocks") or [], "warns": pre.get("warns") or []},
                        suggestions=[{"action": "resolve preflight/rights blocks before exporting"}],
                    ).payload,
                    session_id=sid,
                    project_id=p.project_id,
                )

            computed_token = str(qa_out.get("review_token") or "")
            if review_token and review_token != computed_token:
                raise err(
                    "CONFLICT",
                    "review_token does not match current project state or QA policy",
                    location={"project_id": p.project_id},
                    details={"current_revision": qa_rev},
                )
            delivery = dict(_EXPORT_PROFILE_MAP.get(profile) or {})
            res = render_export_impl(
                s,
                self._get_trust_store(),
                p.project_id,
                audio_only=(format == "audio_only"),
                subtitles=bool(subtitles),
                strict=bool(strict_qa),
                allow_fallbacks=list(allow_fallbacks or []),
                commercial=commercial,
                revision=p.revision,
                review_token=computed_token,
                **delivery,
            )
            if not res.get("ok"):
                return _compact_error(res["error"], session_id=sid, project_id=p.project_id)
            res = self._wait_if_job(s, p.project_id, res, wait_ms, st, ctx=ctx)
            data = res.get("data") or {}
            job = data.get("job") or data
            status = str(job.get("status") or "")
            artifacts = job.get("artifacts") or {}
            art_key = "audio" if format == "audio_only" else "export"
            out_path = str(artifacts.get(art_key) or "")

            post_qa: dict[str, Any] | None = None
            if status == "completed":
                if not out_path or not Path(out_path).is_file():
                    raise err("INTERNAL", "Export reported completed without output artifact")
                post_out, _post_rev = inspect_project_qa(
                    s,
                    self._get_trust_store(),
                    project_id=p.project_id,
                    artifact=out_path,
                    profile="final",
                    revision=p.revision,
                    strict=False,
                    commercial=commercial,
                )
                post_qa = post_out.get("post_export")

            out_data: dict[str, Any] = {"status": status, "format": format}
            if job.get("job_id"):
                out_data["job_id"] = job["job_id"]
            if out_path:
                out_data["path"] = out_path
            if artifacts.get("subtitles"):
                out_data["subtitles_path"] = artifacts["subtitles"]
            if post_qa is not None:
                out_data["post_export_ok"] = bool(post_qa.get("ok", True))
                out_data["post_export"] = {
                    "ok": bool(post_qa.get("ok", True)),
                    "blocks": list(post_qa.get("blocks") or []),
                    "warns": list(post_qa.get("warns") or []),
                }
            for key in ("poll_interval_ms", "progress", "estimate_sec", "eta_sec"):
                if key in job:
                    out_data[key] = job[key]
            if status in ("failed", "cancelled", "interrupted"):
                return _compact_error(
                    err(
                        "CANCELLED" if status in ("cancelled", "interrupted") else "INTERNAL",
                        str(job.get("error") or f"Export job {status}"),
                        location={"job_id": str(job.get("job_id") or "")},
                        details={"status": status, "job_id": job.get("job_id"), "format": format},
                        suggestions=[{"action": "video_status"}, {"action": "video_export"}],
                    ).payload,
                    session_id=sid,
                    project_id=p.project_id,
                )
            post_warns = list(pre.get("warns") or [])
            if post_qa is not None:
                post_warns.extend(str(item) for item in (post_qa.get("warns") or []))

            return _compact_ok(
                session_id=sid,
                project_id=p.project_id,
                revision=p.revision,
                summary=f"Export {status}" + (f": {Path(out_path).name}" if out_path else ""),
                data=out_data,
                warnings=post_warns,
                next_actions=["video_status", "video_cancel"] if status in ("queued", "running") else ["video_history"],
            )
        except Exception as exc:  # noqa: BLE001
            return _wrap_exception(exc, session_id=session_id, project_id=project_id)

    # 8. video_history
    def video_history(
        self,
        *,
        session_id: str = "",
        project_id: str = "",
        action: Literal["list", "inspect", "undo", "revert"] = "list",
        revision: int | None = None,
        base_revision: int | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        from vidcraft.mcp.contracts import HistoryIn
        from vidcraft.mcp.tools.timeline import timeline_history_impl

        try:
            s, st, p = self._resolve_target(session_id=session_id, project_id=project_id)
            sid = st.session_id if st else ""
            cur = p.revision
            revs = [r for r in list_revisions(s, p.project_id) if r <= cur]
            clamped = max(1, min(50, int(limit)))

            if action == "list":
                notes = {n["revision"]: n for n in self.sessions.recent_revision_notes(p.project_id, limit=clamped)}
                entries = [
                    {
                        "revision": r,
                        **({"summary": notes[r]["summary"], "session_id": notes[r]["session_id"]} if r in notes else {}),
                    }
                    for r in reversed(revs[-clamped:])
                ]
                return _compact_ok(
                    session_id=sid,
                    project_id=p.project_id,
                    revision=cur,
                    summary=f"{len(revs)} revision(s); current={cur}",
                    data={"current_revision": cur, "revisions": entries, "total": len(revs)},
                    next_actions=["video_history"] if len(revs) > 1 else [],
                )

            if action == "inspect":
                target = cur if revision is None else int(revision)
                snap_proj = load_project(s, p.project_id) if target == cur else load_edit_revision(s, p.project_id)
                if target != cur:
                    from vidcraft.storage.store import _snapshot_source
                    import json as _json

                    snap = _snapshot_source(s, p.project_id, target)
                    if snap is None:
                        raise err("NOT_FOUND", f"Revision {target} snapshot not found", location={"revision": target})
                    snap_proj = Project.model_validate(_json.loads(snap.read_text(encoding="utf-8")))
                return _compact_ok(
                    session_id=sid,
                    project_id=p.project_id,
                    revision=cur,
                    summary=f"Revision {target} snapshot",
                    data=self._project_summary(snap_proj, detail="detailed"),
                )

            if action == "undo":
                expected = base_revision if base_revision is not None else (st.last_revision if st else cur)
                if expected != cur:
                    raise err(
                        "CONFLICT",
                        f"Project moved to revision {cur} outside this session (expected {expected}); inspect history before reverting",
                        location={"project_id": p.project_id},
                        details={"current_revision": cur, "expected_revision": expected},
                        suggestions=[{"action": "video_history", "params": {"action": "list"}}],
                    )
                owner_note = self.sessions.revision_info(p.project_id, cur)
                if st and owner_note and owner_note.session_id and owner_note.session_id != st.session_id:
                    raise err(
                        "CONFLICT",
                        f"Revision {cur} was created by session {owner_note.session_id!r}; refusing automatic cross-session undo",
                        location={"project_id": p.project_id, "revision": cur},
                        details={"current_revision": cur, "owner_session_id": owner_note.session_id},
                        suggestions=[{"action": "video_history", "params": {"action": "list"}}],
                    )
                if cur <= 1 or len(revs) < 2:
                    raise err("SCHEMA", "Already at initial revision; nothing to undo", location={"revision": cur})
                target_rev = owner_note.parent_revision if (owner_note and owner_note.parent_revision < cur) else revs[-2]
                res = timeline_history_impl(
                    s,
                    HistoryIn(project_id=p.project_id, action="revert", revision=target_rev, base_revision=cur),
                )
                if not res.get("ok"):
                    return _compact_error(res["error"], session_id=sid, project_id=p.project_id)
                new_rev = int(res["revision"])
                self.sessions.update_revision(sid, p.project_id, new_rev, parent_revision=cur, summary=f"Undo r{cur} -> r{target_rev}")
                return _compact_ok(
                    session_id=sid,
                    project_id=p.project_id,
                    revision=new_rev,
                    summary=f"Undid revision {cur} -> restored state from {target_rev} as revision {new_rev}",
                    data={"restored_from": target_rev, "previous_revision": cur, "new_revision": new_rev},
                    next_actions=["video_preview"],
                )

            if action == "revert":
                if not revision:
                    raise err("SCHEMA", "revert requires revision")
                expected = base_revision if base_revision is not None else (st.last_revision if st else cur)
                res = timeline_history_impl(
                    s,
                    HistoryIn(project_id=p.project_id, action="revert", revision=int(revision), base_revision=expected),
                )
                if not res.get("ok"):
                    return _compact_error(res["error"], session_id=sid, project_id=p.project_id)
                new_rev = int(res["revision"])
                self.sessions.update_revision(sid, p.project_id, new_rev, parent_revision=cur, summary=f"Revert to r{revision}")
                return _compact_ok(
                    session_id=sid,
                    project_id=p.project_id,
                    revision=new_rev,
                    summary=f"Reverted to revision {revision} (new revision {new_rev})",
                    data=res.get("data") or {},
                    next_actions=["video_preview"],
                )

            return _compact_error(err("SCHEMA", f"Unsupported action {action!r}").payload, session_id=sid, project_id=p.project_id)
        except Exception as exc:  # noqa: BLE001
            return _wrap_exception(exc, session_id=session_id, project_id=project_id)

    # 9. video_status
    def video_status(
        self,
        *,
        session_id: str = "",
        project_id: str = "",
        job_id: str = "",
        wait_ms: int = 0,
        include_capabilities: bool = False,
        detail: Literal["summary", "normal", "detailed"] = "summary",
        ctx: Any = None,
    ) -> dict[str, Any]:
        from vidcraft.mcp.tools.settings_tools import settings_capabilities_impl
        from vidcraft.mcp.tools.timeline import job_get_impl

        s = self._get_settings()
        try:
            data: dict[str, Any] = {}
            warnings: list[str] = []
            rev: int | None = None
            sid = ""
            pid = project_id
            current_project: Project | None = None

            if session_id:
                st = self.sessions.get_session(session_id)
                sid = st.session_id
                pid = st.project_id
                if project_id and project_id != pid:
                    raise err("POLICY", f"Session {session_id!r} belongs to {pid!r}, not {project_id!r}")
                p = load_edit_revision(s, pid)
                current_project = p
                rev = p.revision
                data["project"] = self._project_summary(p, detail=detail)
                data["session"] = {
                    "session_id": sid,
                    "last_revision": st.last_revision,
                    "recent_jobs": list(st.recent_jobs[-5:]),
                    "pending_proposals": sum(1 for prop in st.proposals.values() if not prop.applied),
                }
            elif pid:
                p = load_edit_revision(s, pid)
                current_project = p
                rev = p.revision
                data["project"] = self._project_summary(p, detail=detail)
            else:
                data["active_sessions"] = self.sessions.list_sessions()
            if current_project is not None:
                from vidcraft.app.director_revision import load_creative_reviews

                data["creative_reviews"] = load_creative_reviews(
                    s, current_project.project_id,
                    revision=current_project.revision,
                )[-20:]

            if job_id:
                if not pid:
                    raise err("SCHEMA", "Pass session_id or project_id alongside job_id")
                jres = job_get_impl(s, pid, job_id, wait_ms=min(30_000, max(0, int(wait_ms))), ctx=ctx)
                if not jres.get("ok"):
                    return _compact_error(jres["error"], session_id=sid, project_id=pid)
                data["job"] = (jres.get("data") or {}).get("job") or {}

            if include_capabilities:
                caps = settings_capabilities_impl(s)
                if caps.get("ok"):
                    cdata = caps.get("data") or {}
                    data["capabilities"] = {
                        "ffmpeg": cdata.get("ffmpeg"),
                        "hardware": cdata.get("hardware"),
                        "storage": cdata.get("storage"),
                        "ai_backends": cdata.get("ai_backends"),
                        "mode": "simple",
                    }
                    # Preserve top-level capability keys for setup verification parity.
                    for k in ("ffmpeg", "hardware", "storage"):
                        if k in cdata:
                            data[k] = cdata[k]

            return _compact_ok(
                session_id=sid,
                project_id=pid,
                revision=rev,
                summary=f"Status for {pid}" if pid else "Simple MCP session status",
                data=data,
                warnings=warnings,
                next_actions=["video_preview", "video_export"] if pid and not job_id else None,
            )
        except Exception as exc:  # noqa: BLE001
            return _wrap_exception(exc, session_id=session_id, project_id=project_id)

    # 10. video_cancel
    def video_cancel(
        self,
        *,
        session_id: str = "",
        project_id: str = "",
        job_id: str = "",
    ) -> dict[str, Any]:
        from vidcraft.mcp.tools.timeline import job_cancel_impl

        try:
            s, st, p = self._resolve_target(session_id=session_id, project_id=project_id)
            sid = st.session_id if st else ""
            if not job_id:
                raise err("SCHEMA", "video_cancel requires job_id")
            res = job_cancel_impl(s, p.project_id, job_id)
            if not res.get("ok"):
                return _compact_error(res["error"], session_id=sid, project_id=p.project_id)
            d = res.get("data") or {}
            cancelled = bool(d.get("cancelled", False))
            return _compact_ok(
                session_id=sid,
                project_id=p.project_id,
                revision=p.revision,
                summary=d.get("note") or ("Cancellation requested" if cancelled else "Job already finished"),
                data={
                    "job_id": job_id,
                    "status": d.get("status"),
                    "cancelled": cancelled,
                    "timeline_revision": p.revision,
                    "cleanup": "Partial outputs excluded from verified artifacts; timeline untouched",
                },
                next_actions=["video_status"],
            )
        except Exception as exc:  # noqa: BLE001
            return _wrap_exception(exc, session_id=session_id, project_id=project_id)


def register_simple_tools(
    server: Any,
    *,
    get_settings: Any,
    get_trust_store: Any,
    session_manager: SessionManager | None = None,
) -> SimpleToolsService:
    """Register the 10 curated Simple Mode tools on a FastMCP server instance."""
    svc = SimpleToolsService(
        get_settings=get_settings,
        get_trust_store=get_trust_store,
        session_manager=session_manager,
    )

    @server.tool()
    def video_project(
        action: Literal[
            "create", "open", "list", "inspect", "close_session",
            "template_list", "template_inspect", "template_preview",
            "apply_template", "brand_kit_get", "brand_kit_set",
        ] = "open",
        project_id: str = "",
        session_id: str = "",
        name: str = "Untitled",
        profile: str = "short_vertical",
        media_mode: Literal["copy", "link"] = "copy",
        media_paths: list[str] | None = None,
        detail: Literal["summary", "normal", "detailed"] = "normal",
        template_id: str = "",
        template_params: dict[str, Any] | None = None,
        aspect: str = "",
        instance_id: str = "default",
        brand_kit: dict[str, Any] | None = None,
        captions: list[SimpleCaptionCue] | None = None,
        base_revision: Annotated[int | None, Field(ge=1)] = None,
        request_id: str = "",
    ) -> dict:
        """Create/open/list/inspect projects, manage sessions, or apply P04 templates and brand kits."""
        return svc.video_project(
            action=action, project_id=project_id, session_id=session_id,
            name=name, profile=profile, media_mode=media_mode,
            media_paths=media_paths, detail=detail,
            template_id=template_id, template_params=template_params,
            aspect=aspect, instance_id=instance_id, brand_kit=brand_kit,
            captions=captions, base_revision=base_revision,
            request_id=request_id,
        )

    @server.tool()
    def video_media(
        session_id: str = "",
        project_id: str = "",
        action: Literal["ingest", "list", "inspect"] = "list",
        paths: list[str] | None = None,
        mode: Literal["project", "copy", "link"] = "project",
        asset_ids: list[str] | None = None,
        kind: str = "",
        detail: Literal["summary", "normal", "detailed"] = "normal",
        offset: Annotated[int, Field(ge=0)] = 0,
        limit: Annotated[int, Field(ge=1, le=100)] = 25,
    ) -> dict:
        """Ingest local media files or inspect project assets with pagination."""
        return svc.video_media(
            session_id=session_id, project_id=project_id, action=action,
            paths=paths, mode=mode, asset_ids=asset_ids, kind=kind,
            detail=detail, offset=offset, limit=limit,
        )

    @server.tool()
    def video_edit(
        session_id: str = "",
        project_id: str = "",
        mode: Literal["propose", "apply"] = "propose",
        proposal_id: str = "",
        base_revision: Annotated[int | None, Field(ge=1)] = None,
        request_id: str = "",
        edits: list[SimpleEditOp] | None = None,
        detail: Literal["summary", "normal", "detailed"] = "normal",
    ) -> dict:
        """Propose or apply typed batch timeline edits with revision checks and idempotency."""
        return svc.video_edit(
            session_id=session_id, project_id=project_id, mode=mode,
            proposal_id=proposal_id, base_revision=base_revision,
            request_id=request_id, edits=edits, detail=detail,
        )

    @server.tool()
    def video_analyze(
        session_id: str = "",
        project_id: str = "",
        action: Literal["scan", "transcribe", "search", "footage", "detect", "capabilities", "shorts"] = "scan",
        asset_id: str = "",
        kinds: list[str] | None = None,
        query: str = "",
        search_mode: Literal["keyword", "semantic", "transcript", "transcript_semantic"] = "keyword",
        language: str = "",
        offset: Annotated[int, Field(ge=0)] = 0,
        limit: Annotated[int, Field(ge=1, le=50)] = 20,
        wait_ms: Annotated[int, Field(ge=0, le=30000)] = 5000,
        ctx: Context | None = None,
    ) -> dict:
        """Run DSP signal scans, footage analysis, local transcription, search, or check AI availability."""
        return svc.video_analyze(
            session_id=session_id, project_id=project_id, action=action,
            asset_id=asset_id, kinds=kinds, query=query, search_mode=search_mode,
            language=language, offset=offset, limit=limit, wait_ms=wait_ms, ctx=ctx,
        )

    @server.tool()
    def video_caption(
        session_id: str = "",
        project_id: str = "",
        action: Literal["add", "import_srt", "from_transcript", "update", "export_srt", "list", "translate"] = "add",
        mode: Literal["propose", "apply"] = "apply",
        track_id: str = "T1",
        clip_id: str = "",
        text: str = "",
        start_sec: float | None = None,
        duration_sec: float | None = None,
        start_frames: int | None = None,
        duration_frames: int | None = None,
        cues: list[SimpleCaptionCue] | None = None,
        srt_path: str = "",
        asset_id: str = "",
        style: str | None = None,
        font_family: str | None = None,
        lang: str | None = None,
        export_path: str = "",
        base_revision: Annotated[int | None, Field(ge=1)] = None,
        request_id: str = "",
    ) -> dict:
        """Add, update, import, list, or export Unicode/Vietnamese captions transactionally."""
        return svc.video_caption(
            session_id=session_id, project_id=project_id, action=action,
            mode=mode, track_id=track_id, clip_id=clip_id, text=text,
            start_sec=start_sec, duration_sec=duration_sec,
            start_frames=start_frames, duration_frames=duration_frames,
            cues=cues, srt_path=srt_path, asset_id=asset_id, style=style,
            font_family=font_family, lang=lang, export_path=export_path,
            base_revision=base_revision, request_id=request_id,
        )

    @server.tool()
    def video_preview(
        session_id: str = "",
        project_id: str = "",
        kind: Literal["frame", "storyboard", "video"] = "frame",
        frame: Annotated[int | None, Field(ge=0)] = None,
        timestamp_sec: Annotated[float | None, Field(ge=0)] = None,
        quality: Literal["draft", "standard", "full"] = "standard",
        n_frames: Annotated[int, Field(ge=1, le=12)] = 6,
        resolution: str = "",
        wait_ms: Annotated[int, Field(ge=0, le=30000)] = 15000,
        revision: Annotated[int | None, Field(ge=1)] = None,
        ctx: Context | None = None,
    ) -> dict:
        """Render a frame PNG (preferred), contact sheet storyboard, or low-res video preview."""
        return svc.video_preview(
            session_id=session_id, project_id=project_id, kind=kind,
            frame=frame, timestamp_sec=timestamp_sec, quality=quality,
            n_frames=n_frames, resolution=resolution, wait_ms=wait_ms,
            revision=revision, ctx=ctx,
        )

    @server.tool()
    def video_export(
        session_id: str = "",
        project_id: str = "",
        format: Literal["mp4", "audio_only"] = "mp4",
        profile: Literal["standard", "tiktok", "shorts", "reels", "1080p", "4k"] = "standard",
        subtitles: bool = False,
        strict_qa: bool = True,
        commercial: bool | None = None,
        allow_fallbacks: list[str] | None = None,
        review_token: str = "",
        wait_ms: Annotated[int, Field(ge=0, le=30000)] = 20000,
        revision: Annotated[int | None, Field(ge=1)] = None,
        ctx: Context | None = None,
    ) -> dict:
        """Run strict preflight/rights QA, export verified MP4 or audio-only, and verify output."""
        return svc.video_export(
            session_id=session_id, project_id=project_id, format=format,
            profile=profile, subtitles=subtitles, strict_qa=strict_qa,
            commercial=commercial, allow_fallbacks=allow_fallbacks,
            review_token=review_token, wait_ms=wait_ms, revision=revision, ctx=ctx,
        )

    @server.tool()
    def video_history(
        session_id: str = "",
        project_id: str = "",
        action: Literal["list", "inspect", "undo", "revert"] = "list",
        revision: Annotated[int | None, Field(ge=1)] = None,
        base_revision: Annotated[int | None, Field(ge=1)] = None,
        limit: Annotated[int, Field(ge=1, le=50)] = 10,
    ) -> dict:
        """List revisions, inspect a snapshot, undo the last edit, or revert safely."""
        return svc.video_history(
            session_id=session_id, project_id=project_id, action=action,
            revision=revision, base_revision=base_revision, limit=limit,
        )

    @server.tool()
    def video_status(
        session_id: str = "",
        project_id: str = "",
        job_id: str = "",
        wait_ms: Annotated[int, Field(ge=0, le=30000)] = 0,
        include_capabilities: bool = False,
        detail: Literal["summary", "normal", "detailed"] = "summary",
        ctx: Context | None = None,
    ) -> dict:
        """Inspect session/project state, wait for job progress, or check runtime capabilities."""
        return svc.video_status(
            session_id=session_id, project_id=project_id, job_id=job_id,
            wait_ms=wait_ms, include_capabilities=include_capabilities,
            detail=detail, ctx=ctx,
        )

    @server.tool()
    def video_cancel(
        session_id: str = "",
        project_id: str = "",
        job_id: str = "",
    ) -> dict:
        """Cancel a queued or running background job cleanly without altering timeline state."""
        return svc.video_cancel(session_id=session_id, project_id=project_id, job_id=job_id)

    return svc


__all__ = [
    "SimpleToolsService",
    "compile_simple_edits",
    "register_simple_tools",
]

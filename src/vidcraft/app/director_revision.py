"""Assemble review evidence, projected preflight, and post-edit QA for Director workflows."""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from vidcraft.app.assets import expand_import_srt, get_assets_manifest
from vidcraft.domain.errors import err, require_revision
from vidcraft.domain.models import Clip, Project, Track
from vidcraft.settings import Settings
from vidcraft.storage.idempotency import has_entry
from vidcraft.storage.locks import project_lock
from vidcraft.storage.project_id import validate_project_id
from vidcraft.storage.store import load_project, write_json

_PENDING_ID_OPS = frozenset({"insert_clip", "add_text", "add_vcm_clip"})
_MAX_CREATIVE_REVIEWS = 100

_SUGGESTED_CORRECTIONS: dict[str, tuple[str, bool]] = {
    "EMPTY_PROJECT": (
        "Insert at least one enabled video, image, or text clip with positive duration.",
        False,
    ),
    "EMPTY_TIMELINE": (
        "Ensure at least one enabled clip has duration_frames > 0.",
        False,
    ),
    "EMPTY_CLIP": (
        "Set duration_frames > 0 or remove the empty clip.",
        True,
    ),
    "MISSING_ASSET": (
        "Ingest or relink the missing asset, or replace_clip with an existing manifest asset_id.",
        False,
    ),
    "SOURCE_HANDLE_SHORT": (
        "Trim clip duration_frames or adjust src_in/speed so required frames fit within the asset duration.",
        True,
    ),
    "SOURCE_NEGATIVE_IN": (
        "Set src_in >= 0 on the cited clip.",
        True,
    ),
    "TRANSITION_HANDLE_SHORT_AS_CUT": (
        "Extend adjacent clip durations or reduce transition duration_frames to fit both handles.",
        True,
    ),
    "TRANSITION_GAP_AS_CUT": (
        "Move the right clip so right.start_frame == left.start_frame + left.duration_frames, or remove the transition.",
        True,
    ),
    "TRANSITION_NOT_RENDERED_AS_NAMED": (
        "Use a supported native transition id (for example transition.crossfade) or allow the fallback explicitly.",
        True,
    ),
    "TRANSITION_XFADE": (
        "Verify audio bed levels across the transition; video crossfades while audio mixes without crossfade.",
        False,
    ),
    "BAD_TRANSITION": (
        "Set transition duration_frames >= 0 or remove the invalid transition.",
        True,
    ),
    "BAD_TRANSITION_REF": (
        "Ensure both left_clip_id and right_clip_id exist on the timeline before adding a transition.",
        True,
    ),
    "VCM_UNTRUSTED": (
        "Request trust for the VCM module_hash via codevideo(action='trust_request') and approve it via CLI.",
        False,
    ),
    "VCM_ON_VIDEO_TRACK": (
        "Move the VCM clip to an overlay track (for example O1) unless the scene is fully opaque.",
        True,
    ),
    "VCM_NESTED_UNSUPPORTED": (
        "Render the VCM module in the parent project rather than inside a mounted sequence.",
        False,
    ),
    "FONT_MISSING": (
        "Attach a bundled project font via project_maintain(action='font_attach') or install a configured caption font.",
        False,
    ),
    "FONT_CLIP_UNRESOLVED": (
        "Attach the requested font via project_maintain(action='font_attach') or update font_family via set_caption_font.",
        True,
    ),
    "FONT_UNVERIFIED": (
        "Attach a bundled project font via project_maintain(action='font_attach') or install fontconfig (fc-list).",
        False,
    ),
    "FONT_FALLBACK": (
        "Attach the primary caption font or accept the fallback stack entry.",
        False,
    ),
    "EFFECT_NOT_RENDERED": (
        "Remove the unsupported effect or replace it with a tested effect from effect_catalog.",
        True,
    ),
    "GPU_EFFECT_NO_FALLBACK_YET": (
        "Remove the GPU/shader effect or explicitly allow the fallback.",
        True,
    ),
    "ASSET_KIND_MISMATCH": (
        "Replace the clip asset with a media asset compatible with the target track type.",
        False,
    ),
    "AUDIO_OF_VIDEO_IGNORED": (
        "Insert the video asset onto an audio track (for example A1) if its audio should be mixed.",
        True,
    ),
    "AUDIO_MIX_MULTI": (
        "Review combined audio track levels, ducking, and loudness normalization across concurrent audio clips.",
        False,
    ),
    "TEXT_OVERFLOW_RISK": (
        "Shorten caption lines or split long text across multiple clips (<= 3 lines, <= 60 chars/line).",
        True,
    ),
    "LICENSE_DENIED": (
        "Replace the denied asset with an ALLOWED asset via director(action='plan_assets'/'acquire_assets').",
        False,
    ),
    "LICENSE_NOT_APPROVED": (
        "Acquire or approve a commercially licensed asset before commercial export.",
        False,
    ),
    "LICENSE_UNVERIFIED": (
        "Verify and record asset license status before commercial distribution.",
        False,
    ),
    "LUT_ASSET_UNKNOWN": (
        "Ingest the .cube LUT asset before referencing it in look.lut.",
        False,
    ),
    "LUT_ASSET_KIND": (
        "Reference a LUT (.cube) asset instead of a non-LUT asset in look.lut.",
        False,
    ),
    "LUT_ASSET_OFFLINE": (
        "Relink the offline LUT asset file before rendering.",
        False,
    ),
    "LUT_INVALID": (
        "Provide an existing .cube LUT file inside approved roots.",
        False,
    ),
    "NEEDS_EXTRA": (
        "Configure the managed Chromium browser required to render VCM clips.",
        False,
    ),
    "UNSUPPORTED": (
        "Remove or adjust the unsupported clip/transition property cited in evidence.",
        False,
    ),
    "DELIVERY_MISSING": (
        "Re-run render_export to generate the deliverable file before running post_edit_qa.",
        False,
    ),
    "DELIVERY_UNREADABLE": (
        "Re-run render_export; the existing artifact is unreadable or corrupt.",
        False,
    ),
    "DELIVERY_UNPROBED": (
        "Verify ffprobe availability and re-export the deliverable.",
        False,
    ),
    "DELIVERY_MISMATCH": (
        "Re-export using delivery settings matching the project profile and expected parameters.",
        False,
    ),
    "PREVIEW_SAMPLE_FAILED": (
        "Inspect the cited sample frame and fix upstream preflight or render errors before exporting.",
        False,
    ),
    "PREVIEW_CACHE_STALE": (
        "Re-render preview frames for the current revision; cached output was stale or mismatched.",
        False,
    ),
    "POST_EXPORT_BLACK_RANGE": (
        "Inspect the black video interval in the exported artifact and fix gap/opacity/footage issues.",
        False,
    ),
    "POST_EXPORT_FROZEN_RANGE": (
        "Inspect the frozen video interval in the exported artifact and verify source motion/duration.",
        False,
    ),
    "POST_EXPORT_AUDIO_CLIPPED": (
        "Reduce clip gain or enable loudness limiting to eliminate 0 dBFS audio clipping.",
        True,
    ),
}


def prepare_proposal(settings: Settings, project_id: str, base_revision: int,
                     request_id: str, ops: list[dict]) -> list[dict]:
    if has_entry(settings, project_id, request_id):
        raise err("IDEMPOTENCY_CONFLICT", "Choose a request_id that has not been used by a timeline patch")
    prepared: list[dict] = []
    for op in ops:
        if op.get("op") == "import_srt":
            captions, _ = expand_import_srt(settings, project_id, op)
            prepared.extend(captions)
        else:
            prepared.append(dict(op))
        if len(prepared) > 200:
            raise err("SCHEMA", "Proposal expands to more than 200 timeline operations")
    if not prepared:
        raise err("SCHEMA", "Proposal produced no timeline operations")
    assets = get_assets_manifest(settings, project_id)
    for index, op in enumerate(prepared):
        if op.get("op") in {"insert_clip", "replace_clip"}:
            asset = op.get("asset_id")
            if not isinstance(asset, str) or asset not in assets:
                raise err("NOT_FOUND", "Proposed shot must reference an ingested asset")
        if op.get("op") in _PENDING_ID_OPS and not op.get("clip_id"):
            identity = json.dumps([project_id, base_revision, request_id, index], ensure_ascii=True)
            digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
            op["clip_id"] = f"proposal_{digest}"
    return prepared


class RevisionFinding(BaseModel):
    code: str
    severity: Literal["block", "warn"]
    revision: int
    time_range: list[int] | None = None
    affected_layer: str | None = None
    evidence: str
    suggested_correction: str
    revalidation_required: bool = True
    deterministic_correction: bool = False
    requires_review: bool = True


class CreativeReviewIn(BaseModel):
    """Typed subjective creative review attached separately from deterministic technical QA."""

    model_config = ConfigDict(extra="forbid")

    reviewer: str = Field(min_length=1, max_length=128)
    verdict: Literal["approved", "revise", "comment"]
    composition: str = Field(default="", max_length=2000)
    pacing: str = Field(default="", max_length=2000)
    typography: str = Field(default="", max_length=2000)
    relevance: str = Field(default="", max_length=2000)
    pronunciation: str = Field(default="", max_length=2000)
    notes: str = Field(default="", max_length=2000)
    frame_refs: list[Annotated[str, Field(min_length=1, max_length=256)]] = Field(
        default_factory=list,
        max_length=16,
    )
    # Additive P05 Studio frame pins (optional; legacy review entries omit them).
    frame: int | None = Field(default=None, ge=0)
    timestamp_ms: int | None = Field(default=None, ge=0)
    comment_id: str = Field(default="", max_length=64)

    @field_validator("reviewer")
    @classmethod
    def _non_blank_reviewer(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("reviewer must not be blank")
        return cleaned


def _extract_code(message: str) -> str:
    prefix, _, _ = message.partition(":")
    code = prefix.strip()
    return code if re.fullmatch(r"[A-Z][A-Z_0-9]+", code) else "PREFLIGHT_FINDING"


def _suggestion_for(code: str) -> tuple[str, bool]:
    return _SUGGESTED_CORRECTIONS.get(
        code,
        ("Review the cited issue, then verify it after applying the chosen edits.", False),
    )


def _token_pattern(token: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![A-Za-z0-9_.-]){re.escape(token)}(?![A-Za-z0-9_.-])")


def _locate_finding_context(
    code: str,
    message: str,
    project: Project | None,
) -> tuple[list[int] | None, str | None]:
    if project is None:
        return None, None
    clip_map: dict[str, tuple[Track, Clip]] = {}
    track_map: dict[str, Track] = {}
    for track in project.tracks:
        track_map[track.id] = track
        for clip in track.clips:
            clip_map[clip.id] = (track, clip)

    rest = message.partition(":")[2].strip() if ":" in message else message
    # 1. Transition pair: left_clip->right_clip
    trans_match = re.search(r"([A-Za-z0-9_.-]+)->([A-Za-z0-9_.-]+)", rest)
    if trans_match:
        left_id, right_id = trans_match.group(1), trans_match.group(2)
        if left_id in clip_map and right_id in clip_map:
            lt, lc = clip_map[left_id]
            rt, rc = clip_map[right_id]
            lo = min(lc.start_frame, rc.start_frame)
            hi = max(lc.start_frame + lc.duration_frames, rc.start_frame + rc.duration_frames)
            layer = f"{lt.id}/{lc.id}->{rc.id}" if lt.id == rt.id else f"{lt.id}/{lc.id}->{rt.id}/{rc.id}"
            return [lo, hi], layer

    # 2. First token directly matches a clip id
    tokens = rest.split()
    first_tok = tokens[0].rstrip(",;)") if tokens else ""
    if first_tok and first_tok in clip_map:
        t, c = clip_map[first_tok]
        return [c.start_frame, c.start_frame + c.duration_frames], f"{t.id}/{c.id}"

    # 3. Any clip id present as a distinct token in message body
    for cid in sorted(clip_map, key=len, reverse=True):
        if _token_pattern(cid).search(rest):
            t, c = clip_map[cid]
            return [c.start_frame, c.start_frame + c.duration_frames], f"{t.id}/{c.id}"

    # 4. License findings cite asset_id
    if code.startswith("LICENSE_") and first_tok:
        for t in project.tracks:
            for c in t.clips:
                if c.enabled and c.asset_id == first_tok:
                    return [c.start_frame, c.start_frame + c.duration_frames], f"{t.id}/{c.id}"

    # 5. Font findings map to matching text clips or text track
    if code == "FONT_CLIP_UNRESOLVED":
        fam_match = re.search(r"caption family '([^']+)'", rest)
        if fam_match:
            fam = fam_match.group(1)
            for t in project.tracks:
                if t.type != "text":
                    continue
                for c in t.clips:
                    if c.enabled and c.font_family == fam:
                        return [c.start_frame, c.start_frame + c.duration_frames], f"{t.id}/{c.id}"
    if code in {"FONT_MISSING", "FONT_UNVERIFIED", "FONT_FALLBACK"}:
        text_clips = [
            (t, c)
            for t in project.tracks if t.type == "text" and not t.muted
            for c in t.clips if c.enabled and (c.text or "").strip()
        ]
        if len(text_clips) == 1:
            t, c = text_clips[0]
            return [c.start_frame, c.start_frame + c.duration_frames], f"{t.id}/{c.id}"
        if text_clips:
            lo = min(c.start_frame for _, c in text_clips)
            hi = max(c.start_frame + c.duration_frames for _, c in text_clips)
            tracks = sorted({t.id for t, _ in text_clips})
            return [lo, hi], tracks[0] if len(tracks) == 1 else ",".join(tracks)

    # 6. Track id match
    for tid in sorted(track_map, key=len, reverse=True):
        if _token_pattern(tid).search(rest):
            t = track_map[tid]
            enabled = [c for c in t.clips if c.enabled]
            span = (
                [min(c.start_frame for c in enabled), max(c.start_frame + c.duration_frames for c in enabled)]
                if enabled
                else None
            )
            return span, t.id

    return None, None


def _build_finding(
    severity: Literal["block", "warn"],
    message: str,
    revision: int,
    *,
    project: Project | None = None,
    code_override: str | None = None,
    time_range_override: list[int] | None = None,
    affected_layer_override: str | None = None,
    revalidation_required: bool = True,
) -> RevisionFinding:
    code = code_override or _extract_code(message)
    suggested_correction, deterministic = _suggestion_for(code)
    time_range, affected_layer = _locate_finding_context(code, message, project)
    if time_range_override is not None:
        time_range = time_range_override
    if affected_layer_override is not None:
        affected_layer = affected_layer_override
    return RevisionFinding(
        code=code,
        severity=severity,
        revision=revision,
        time_range=time_range,
        affected_layer=affected_layer,
        evidence=message,
        suggested_correction=suggested_correction,
        revalidation_required=revalidation_required,
        deterministic_correction=deterministic,
    )


def findings_from_preflight(
    preflight: dict,
    revision: int,
    *,
    project: Project | None = None,
    revalidation_required: bool = True,
) -> list[RevisionFinding]:
    """Convert preflight blocks and warns into structured RevisionFinding entries."""
    findings: list[RevisionFinding] = []
    groups: tuple[tuple[Literal["block", "warn"], list[str]], ...] = (
        ("block", list(preflight.get("blocks", []))),
        ("warn", list(preflight.get("warns", []))),
    )
    for severity, messages in groups:
        for message in messages:
            findings.append(
                _build_finding(
                    severity,
                    message,
                    revision,
                    project=project,
                    revalidation_required=revalidation_required,
                )
            )
    return findings


def findings_from_post_export(
    post_export: dict,
    revision: int,
    *,
    project: Project | None = None,
) -> list[RevisionFinding]:
    """Convert post_export blocks, warns, and quality issues into RevisionFinding entries."""
    findings: list[RevisionFinding] = []
    for message in list(post_export.get("blocks", [])):
        findings.append(_build_finding("block", str(message), revision, project=project))
    for message in list(post_export.get("warns", [])):
        findings.append(_build_finding("warn", str(message), revision, project=project))
    fps = (
        project.timebase.fps_num / max(project.timebase.fps_den, 1)
        if project is not None
        else 30.0
    )
    for issue in list(post_export.get("issues", [])):
        kind = str(issue.get("kind") or "")
        if kind not in {"black_range", "frozen_range", "audio_clipped"}:
            continue
        code = f"POST_EXPORT_{kind.upper()}"
        start_sec = issue.get("start")
        end_sec = issue.get("end")
        time_range: list[int] | None = None
        if isinstance(start_sec, (int, float)) and isinstance(end_sec, (int, float)):
            lo = max(0, int(round(float(start_sec) * fps)))
            hi = max(lo + 1, int(round(float(end_sec) * fps)))
            time_range = [lo, hi]
        detail = issue.get("detail") or f"{kind} detected in exported artifact"
        findings.append(
            _build_finding(
                "warn",
                f"{code}: {detail}",
                revision,
                project=project,
                code_override=code,
                time_range_override=time_range,
                affected_layer_override="export",
            )
        )
    return findings


def diff_findings(
    base_findings: list[RevisionFinding],
    post_findings: list[RevisionFinding],
) -> tuple[list[RevisionFinding], list[RevisionFinding]]:
    """Return (introduced_findings, resolved_findings) comparing base vs post-edit findings."""
    base_counts = Counter((f.severity, f.code, f.evidence) for f in base_findings)
    post_counts = Counter((f.severity, f.code, f.evidence) for f in post_findings)

    introduced: list[RevisionFinding] = []
    seen_base = Counter(base_counts)
    for finding in post_findings:
        key = (finding.severity, finding.code, finding.evidence)
        if seen_base[key] > 0:
            seen_base[key] -= 1
        else:
            introduced.append(finding)

    resolved: list[RevisionFinding] = []
    seen_post = Counter(post_counts)
    for finding in base_findings:
        key = (finding.severity, finding.code, finding.evidence)
        if seen_post[key] > 0:
            seen_post[key] -= 1
        else:
            resolved.append(finding)

    return introduced, resolved


def revision_plan(
    patch: dict,
    dry_run: dict,
    preflight: dict,
    *,
    base_project: Project | None = None,
    post_edit_preflight: dict | None = None,
    post_edit_project: Project | None = None,
) -> dict:
    revision = patch["base_revision"]
    would_be_revision = dry_run["would_be_revision"]
    base_findings = findings_from_preflight(preflight, revision, project=base_project)

    if post_edit_preflight is None:
        return {
            "base_revision": revision,
            "would_be_revision": would_be_revision,
            "impact": dry_run["impact"],
            "assessment_scope": "base_revision",
            "impact_is_provisional": True,
            "base_findings": [finding.model_dump(mode="json") for finding in base_findings],
            "technical_findings": [finding.model_dump(mode="json") for finding in base_findings],
            "creative_review": "pending",
            "proposed_patch": {**patch, "dry_run": False},
        }

    post_findings = findings_from_preflight(
        post_edit_preflight,
        would_be_revision,
        project=post_edit_project,
    )
    introduced, resolved = diff_findings(base_findings, post_findings)
    combined = [*base_findings, *introduced]
    return {
        "base_revision": revision,
        "would_be_revision": would_be_revision,
        "impact": dry_run["impact"],
        "assessment_scope": "base_and_projected_revision",
        "impact_is_provisional": False,
        "base_findings": [finding.model_dump(mode="json") for finding in base_findings],
        "post_edit_findings": [finding.model_dump(mode="json") for finding in post_findings],
        "introduced_findings": [finding.model_dump(mode="json") for finding in introduced],
        "resolved_findings": [finding.model_dump(mode="json") for finding in resolved],
        "post_edit_preflight": {
            "ok": bool(post_edit_preflight.get("ok", False)),
            "blocks": list(post_edit_preflight.get("blocks", [])),
            "warns": list(post_edit_preflight.get("warns", [])),
        },
        "technical_findings": [finding.model_dump(mode="json") for finding in combined],
        "creative_review": "pending",
        "proposed_patch": {**patch, "dry_run": False},
    }


def _merge_ranges(intervals: list[tuple[int, int]]) -> list[list[int]]:
    if not intervals:
        return []
    ordered = sorted((min(a, b), max(a, b)) for a, b in intervals if a != b or a >= 0)
    merged: list[list[int]] = [[ordered[0][0], ordered[0][1]]]
    for start, end in ordered[1:]:
        if start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def compute_region_diff(prev_project: Project, curr_project: Project) -> dict[str, Any]:
    """Compare two committed project revisions and report changed vs untouched regions."""
    prev_tracks = {t.id: t for t in prev_project.tracks}
    curr_tracks = {t.id: t for t in curr_project.tracks}
    prev_clips: dict[str, tuple[str, Clip]] = {
        c.id: (t.id, c) for t in prev_project.tracks for c in t.clips
    }
    curr_clips: dict[str, tuple[str, Clip]] = {
        c.id: (t.id, c) for t in curr_project.tracks for c in t.clips
    }

    changed_clips: list[dict[str, Any]] = []
    unchanged_clips: list[dict[str, Any]] = []
    changed_tracks: set[str] = set()
    raw_ranges: list[tuple[int, int]] = []

    for cid, (curr_tid, curr_clip) in curr_clips.items():
        curr_span = [curr_clip.start_frame, curr_clip.start_frame + curr_clip.duration_frames]
        if cid not in prev_clips:
            changed_clips.append({
                "clip_id": cid,
                "track_id": curr_tid,
                "change": "added",
                "time_range": curr_span,
            })
            changed_tracks.add(curr_tid)
            raw_ranges.append((curr_span[0], curr_span[1]))
            continue
        prev_tid, prev_clip = prev_clips[cid]
        if prev_tid != curr_tid or prev_clip.model_dump(mode="json") != curr_clip.model_dump(mode="json"):
            prev_span = [prev_clip.start_frame, prev_clip.start_frame + prev_clip.duration_frames]
            entry: dict[str, Any] = {
                "clip_id": cid,
                "track_id": curr_tid,
                "change": "modified",
                "time_range": curr_span,
            }
            if prev_span != curr_span:
                entry["previous_time_range"] = prev_span
            if prev_tid != curr_tid:
                entry["previous_track_id"] = prev_tid
            changed_clips.append(entry)
            changed_tracks.add(curr_tid)
            changed_tracks.add(prev_tid)
            raw_ranges.append((curr_span[0], curr_span[1]))
            raw_ranges.append((prev_span[0], prev_span[1]))
        else:
            unchanged_clips.append({
                "clip_id": cid,
                "track_id": curr_tid,
                "time_range": curr_span,
            })

    for cid, (prev_tid, prev_clip) in prev_clips.items():
        if cid not in curr_clips:
            prev_span = [prev_clip.start_frame, prev_clip.start_frame + prev_clip.duration_frames]
            changed_clips.append({
                "clip_id": cid,
                "track_id": prev_tid,
                "change": "removed",
                "time_range": prev_span,
            })
            changed_tracks.add(prev_tid)
            raw_ranges.append((prev_span[0], prev_span[1]))

    for tid in set(prev_tracks) | set(curr_tracks):
        pt = prev_tracks.get(tid)
        ct = curr_tracks.get(tid)
        if pt is None or ct is None:
            changed_tracks.add(tid)
        elif (pt.type, pt.muted, pt.locked) != (ct.type, ct.muted, ct.locked):
            changed_tracks.add(tid)

    prev_track_order = [t.id for t in prev_project.tracks]
    curr_track_order = [t.id for t in curr_project.tracks]
    track_order_changed = prev_track_order != curr_track_order
    if track_order_changed:
        prev_pos = {tid: idx for idx, tid in enumerate(prev_track_order)}
        curr_pos = {tid: idx for idx, tid in enumerate(curr_track_order)}
        for tid in set(prev_pos) & set(curr_pos):
            if prev_pos[tid] != curr_pos[tid]:
                changed_tracks.add(tid)
                for c in curr_tracks[tid].clips:
                    if c.enabled:
                        raw_ranges.append((c.start_frame, c.start_frame + c.duration_frames))

    project_policies_changed: list[str] = []
    if (prev_project.audio_duck or {}) != (curr_project.audio_duck or {}):
        project_policies_changed.append("audio_duck")
        duck_tracks: set[str] = set()
        for policy in (prev_project.audio_duck or {}, curr_project.audio_duck or {}):
            vt = policy.get("voice_track")
            if isinstance(vt, str) and vt:
                duck_tracks.add(vt)
            for mt in policy.get("music_tracks") or []:
                if isinstance(mt, str) and mt:
                    duck_tracks.add(mt)
        if not duck_tracks:
            duck_tracks = {t.id for t in curr_project.tracks if t.type == "audio"}
        for tid in duck_tracks:
            if tid in curr_tracks or tid in prev_tracks:
                changed_tracks.add(tid)
            if tid in curr_tracks:
                for c in curr_tracks[tid].clips:
                    if c.enabled:
                        raw_ranges.append((c.start_frame, c.start_frame + c.duration_frames))
    if (prev_project.audio_loudness or {}) != (curr_project.audio_loudness or {}):
        project_policies_changed.append("audio_loudness")
        for t in curr_project.tracks:
            if t.type == "audio":
                changed_tracks.add(t.id)
                for c in t.clips:
                    if c.enabled:
                        raw_ranges.append((c.start_frame, c.start_frame + c.duration_frames))
        for t in prev_project.tracks:
            if t.type == "audio":
                changed_tracks.add(t.id)

    prev_trans = {
        (tr.left_clip_id, tr.right_clip_id): tr.model_dump(mode="json")
        for tr in prev_project.transitions
    }
    curr_trans = {
        (tr.left_clip_id, tr.right_clip_id): tr.model_dump(mode="json")
        for tr in curr_project.transitions
    }
    for pair in set(prev_trans) ^ set(curr_trans):
        _record_transition_change(pair, prev_clips, curr_clips, changed_tracks, raw_ranges)
    for pair in set(prev_trans) & set(curr_trans):
        if prev_trans[pair] != curr_trans[pair]:
            _record_transition_change(pair, prev_clips, curr_clips, changed_tracks, raw_ranges)

    unchanged_tracks = sorted(t for t in curr_tracks if t not in changed_tracks)
    return {
        "previous_revision": prev_project.revision,
        "revision": curr_project.revision,
        "track_order_changed": track_order_changed,
        "project_policies_changed": project_policies_changed,
        "changed_tracks": sorted(changed_tracks),
        "unchanged_tracks": unchanged_tracks,
        "changed_clips": changed_clips,
        "unchanged_clips": unchanged_clips,
        "changed_ranges": _merge_ranges(raw_ranges),
    }


def _record_transition_change(
    pair: tuple[str, str],
    prev_clips: dict[str, tuple[str, Clip]],
    curr_clips: dict[str, tuple[str, Clip]],
    changed_tracks: set[str],
    raw_ranges: list[tuple[int, int]],
) -> None:
    spans: list[tuple[int, int]] = []
    for cid in pair:
        hit = curr_clips.get(cid) or prev_clips.get(cid)
        if hit is not None:
            tid, clip = hit
            changed_tracks.add(tid)
            spans.append((clip.start_frame, clip.start_frame + clip.duration_frames))
    if spans:
        raw_ranges.append((min(s[0] for s in spans), max(s[1] for s in spans)))


def creative_reviews_path(settings: Settings, project_id: str) -> Path:
    return settings.project_dir(project_id) / "meta" / "creative_reviews.json"


def _read_creative_review_entries(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return []
    if isinstance(raw, dict):
        items = raw.get("reviews", [])
        return [dict(item) for item in items if isinstance(item, dict)] if isinstance(items, list) else []
    if isinstance(raw, list):
        return [dict(item) for item in raw if isinstance(item, dict)]
    return []


def load_creative_reviews(
    settings: Settings,
    project_id: str,
    *,
    revision: int | None = None,
) -> list[dict[str, Any]]:
    """Read persisted subjective creative reviews, optionally scoped to one revision."""
    validate_project_id(project_id)
    entries = _read_creative_review_entries(creative_reviews_path(settings, project_id))
    if revision is None:
        return entries
    return [entry for entry in entries if entry.get("revision") == revision]


def _persist_creative_review(
    settings: Settings,
    project_id: str,
    review: CreativeReviewIn,
    revision: int,
) -> dict[str, Any]:
    path = creative_reviews_path(settings, project_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = _read_creative_review_entries(path)
    entry: dict[str, Any] = {
        "kind": "subjective_creative_review",
        "revision": int(revision),
        "created_at": datetime.now(timezone.utc).isoformat(),
        **review.model_dump(mode="json"),
    }
    entries = (existing + [entry])[-_MAX_CREATIVE_REVIEWS:]
    write_json(path, {"schema_version": 1, "reviews": entries})
    return {
        "project_id": project_id,
        "revision": int(revision),
        "attached": entry,
        "creative_reviews": [item for item in entries if item.get("revision") == int(revision)],
        "total_reviews": len(entries),
    }


def attach_creative_review(
    settings: Settings,
    project_id: str,
    raw_review: dict[str, Any],
    *,
    revision: int | None = None,
) -> dict[str, Any]:
    """Validate and atomically persist a subjective creative review under project_lock."""
    validate_project_id(project_id)
    try:
        review = CreativeReviewIn.model_validate(raw_review)
    except ValidationError as exc:
        raise err(
            "SCHEMA",
            f"Invalid creative_review: {exc.errors(include_url=False)[:3]}",
            location={"project_id": project_id},
        ) from None

    with project_lock(settings, project_id):
        try:
            project = load_project(settings, project_id)
        except FileNotFoundError:
            raise err(
                "NOT_FOUND",
                "Project does not exist in this workspace",
                location={"project_id": project_id},
            ) from None
        require_revision(project_id, project.revision, revision)
        return _persist_creative_review(settings, project_id, review, project.revision)


def attach_revision_comment(
    settings: Settings,
    project_id: str,
    target_revision: int,
    raw_review: dict[str, Any],
) -> dict[str, Any]:
    """Persist a Studio frame comment pinned to an existing revision.

    Current revision goes through the same storage/validation as
    ``attach_creative_review``; historical revisions are accepted when a
    snapshot exists so before/after review notes never get lost.
    """
    from vidcraft.storage.store import _snapshot_source, list_revisions

    validate_project_id(project_id)
    try:
        review = CreativeReviewIn.model_validate(raw_review)
    except ValidationError as exc:
        raise err(
            "SCHEMA",
            f"Invalid creative_review: {exc.errors(include_url=False)[:3]}",
            location={"project_id": project_id},
        ) from None
    with project_lock(settings, project_id):
        try:
            project = load_project(settings, project_id)
        except FileNotFoundError:
            raise err(
                "NOT_FOUND",
                "Project does not exist in this workspace",
                location={"project_id": project_id},
            ) from None
        rev = int(target_revision)
        if rev != project.revision:
            known = set(list_revisions(settings, project_id))
            if rev not in known or _snapshot_source(settings, project_id, rev) is None:
                raise err("NOT_FOUND", f"Revision {rev} not found",
                          location={"project_id": project_id, "revision": rev})
        return _persist_creative_review(settings, project_id, review, rev)

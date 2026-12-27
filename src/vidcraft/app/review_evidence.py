"""Multimodal review evidence collector for Director workflows (W13-07).

Collects deterministic visual keyframes, before/after pixel diffs, bounded
mixed audio slices (<= 60.0 s), signal metrics, caption-to-audio coverage
checks, and structured findings without inventing subjective aesthetic verdicts.
"""
from __future__ import annotations

import math
import subprocess
import uuid
import wave
from collections.abc import Sequence
from fractions import Fraction
from pathlib import Path
from typing import Any, Literal

import numpy as np
from PIL import Image
from pydantic import BaseModel, Field

from vidcraft.app.assets import _resolve_asset, get_assets_manifest
from vidcraft.app.director_revision import (
    compute_region_diff,
    findings_from_preflight,
)
from vidcraft.app.execution import (
    inspect_project_qa,
    preview_action_core,
    seq_context,
    write_frame_artifact,
)
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.errors import DomainError, err, require_revision
from vidcraft.domain.models import Clip, Project
from vidcraft.media import audio_dsp, transcripts
from vidcraft.preview.contracts import PreviewContext
from vidcraft.preview.service import get_service
from vidcraft.render import scan
from vidcraft.render.audio_export import render_audio_only, usable_audio_nodes
from vidcraft.render.subtitles import remap_captions
from vidcraft.render.transitions import NATIVE_XFADE
from vidcraft.settings import Settings
from vidcraft.storage.project_id import validate_project_id
from vidcraft.storage.store import (
    _snapshot_source,
    assets_snapshot_path,
    load_project,
    sha256_file,
)

MAX_SAMPLE_FRAMES = 8
MAX_AUDIO_SLICE_SEC = 60.0
_DIFF_CHANNEL_THRESHOLD = 8
_SHADOW_CLIP_LUMA = 16.0
_HIGHLIGHT_CLIP_LUMA = 235.0
_LUMA_RGB_WEIGHTS = np.array([0.299, 0.587, 0.114], dtype=np.float64)


class VisualFrameDiff(BaseModel):
    before_artifact: str
    before_image_uri: str = ""
    before_sha256: str = ""
    after_artifact: str
    after_image_uri: str = ""
    after_sha256: str = ""
    mae_rgb: float
    changed_ratio: float
    changed_bbox: list[int] | None = None
    size_mismatch: bool = False


class VisualFrameEvidence(BaseModel):
    frame_index: int
    authored_frame: int | None = None
    timestamp_sec: float
    timestamp_rational: str
    artifact_path: str = ""
    image_uri: str = ""
    sha256: str = ""
    width: int = 0
    height: int = 0
    render_backend: str = ""
    cache_hit: bool = False
    active_clip_ids: list[str] = Field(default_factory=list)
    active_caption_ids: list[str] = Field(default_factory=list)
    active_vcm_layer_ids: list[str] = Field(default_factory=list)
    mean_luma: float | None = None
    clip_count: int = 0
    shadow_clip_pct: float | None = None
    highlight_clip_pct: float | None = None
    visual_warnings: list[str] = Field(default_factory=list)
    visual_limitations: list[dict[str, Any]] = Field(default_factory=list)
    error: dict[str, Any] | None = None
    diff: VisualFrameDiff | None = None


class CaptionAudioCoverage(BaseModel):
    clip_id: str
    track_id: str
    start_sec: float
    end_sec: float
    status: Literal["covered", "during_silence", "extends_past_audio_end", "outside_inspected_slice"]
    silent_overlap_ratio: float | None = None


class AudioEvidence(BaseModel):
    present: bool
    artifact_path: str = ""
    sha256: str = ""
    time_range_sec: list[float] = Field(default_factory=list)
    duration_sec: float = 0.0
    sample_rate: int = 0
    channels: int = 0
    integrated_lufs: float | None = None
    true_peak_dbtp: float | None = None
    lra: float | None = None
    rms_dbfs: float | None = None
    peak_dbfs: float | None = None
    clipping_samples: int = 0
    silence_intervals: list[dict[str, float]] = Field(default_factory=list)
    rms_envelope_1s_dbfs: list[float] = Field(default_factory=list)
    caption_coverage: list[CaptionAudioCoverage] = Field(default_factory=list)
    transcript_status: dict[str, Any] = Field(default_factory=dict)
    bounded_note: str = ""


class EvidenceFinding(BaseModel):
    revision: int
    frame_range: list[int] | None = None
    time_range_sec: list[float] | None = None
    target_id: str | None = None
    category: Literal["preflight", "visual", "audio", "caption_sync", "diff", "transcript", "creative"]
    severity: Literal["block", "warn", "info"]
    evidence: str
    suggested_op: str | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    needs_human_review: bool = False


class ReviewEvidenceBundle(BaseModel):
    project_id: str
    revision: int
    previous_revision: int | None = None
    fps_num: int
    fps_den: int
    authored_duration_frames: int
    rendered_duration_frames: int
    rendered_duration_sec: float
    preflight: dict[str, Any] = Field(default_factory=dict)
    region_diff: dict[str, Any] | None = None
    visual_samples: list[VisualFrameEvidence] = Field(default_factory=list)
    audio: AudioEvidence | None = None
    findings: list[EvidenceFinding] = Field(default_factory=list)


def _fps_fraction(project: Project) -> Fraction:
    return Fraction(max(int(project.timebase.fps_num), 1), max(int(project.timebase.fps_den), 1))


def _frame_to_sec(frame: int, fps: Fraction) -> float:
    return round(float(Fraction(frame) / fps), 6)


def _applied_transition_folds(project: Project) -> list[tuple[int, int]]:
    """Compute applied (boundary_frame, overlap_frames) pairs matching backend folding rules."""
    vtrack = next((t for t in project.tracks if t.type == "video"), None)
    if vtrack is None:
        return []
    clips_by_id: dict[str, Clip] = {c.id: c for c in vtrack.clips if c.enabled}
    folds: list[tuple[int, int]] = []
    used: dict[str, int] = {}
    seen_pairs: set[tuple[str, str]] = set()
    for tr in project.transitions:
        if tr.duration_frames <= 0 or tr.id not in NATIVE_XFADE:
            continue
        left = clips_by_id.get(tr.left_clip_id)
        right = clips_by_id.get(tr.right_clip_id)
        if left is None or right is None:
            continue
        need = int(tr.duration_frames)
        if left.duration_frames < need or right.duration_frames < need:
            continue
        if right.start_frame != left.start_frame + left.duration_frames:
            continue
        pair = (tr.left_clip_id, tr.right_clip_id)
        if pair in seen_pairs:
            continue
        if used.get(left.id, 0) + need > left.duration_frames:
            continue
        if used.get(right.id, 0) + need > right.duration_frames:
            continue
        seen_pairs.add(pair)
        used[left.id] = used.get(left.id, 0) + need
        used[right.id] = used.get(right.id, 0) + need
        folds.append((right.start_frame, need))
    return sorted(folds)


def _rendered_frame_count(project: Project, folds: list[tuple[int, int]]) -> int:
    authored = int(project.duration_frames())
    if authored <= 0:
        return 0
    folded = sum(overlap for _, overlap in folds)
    return max(1, authored - folded)


def _authored_to_rendered(frame: int, folds: list[tuple[int, int]]) -> int:
    shift = sum(overlap for boundary, overlap in folds if boundary <= frame)
    return max(0, frame - shift)


def _rendered_to_authored_approx(rendered_frame: int, folds: list[tuple[int, int]]) -> int:
    authored = rendered_frame
    for boundary, overlap in sorted(folds):
        if authored >= boundary - overlap:
            authored += overlap
    return authored


def _auto_select_sample_frames(
    project: Project,
    folds: list[tuple[int, int]],
    rendered_frames: int,
) -> list[int]:
    """Select up to 8 representative keyframes on the rendered clock."""
    if rendered_frames <= 0:
        return []
    last = rendered_frames - 1
    priority: list[int] = [0, last]

    # Transition midpoints on rendered clock.
    shift = 0
    for boundary, overlap in sorted(folds):
        mid = boundary - shift - max(1, overlap // 2)
        priority.append(max(0, min(last, mid)))
        shift += overlap

    # Active caption midpoints on rendered clock.
    remapped = remap_captions(project, folds)
    for track in remapped.tracks:
        if track.type != "text" or track.muted:
            continue
        for clip in track.clips:
            if clip.enabled and clip.duration_frames > 0 and (clip.text or "").strip():
                mid = clip.start_frame + clip.duration_frames // 2
                priority.append(max(0, min(last, mid)))

    # Scene / clip boundaries across visual tracks.
    boundaries: list[int] = []
    for track in project.tracks:
        if track.muted or track.type not in ("video", "overlay", "adjustment"):
            continue
        for clip in track.clips:
            if not clip.enabled or clip.duration_frames <= 0:
                continue
            r_start = max(0, min(last, _authored_to_rendered(clip.start_frame, folds)))
            r_mid = max(0, min(last, _authored_to_rendered(clip.start_frame + clip.duration_frames // 2, folds)))
            boundaries.extend([r_start, r_mid])

    selected: list[int] = []
    seen: set[int] = set()
    for candidate in [*priority, *boundaries]:
        if candidate not in seen:
            seen.add(candidate)
            selected.append(candidate)
        if len(selected) >= MAX_SAMPLE_FRAMES:
            break
    return sorted(selected)


def _active_layers_at_frame(
    project: Project,
    remapped_captions: Project,
    rendered_frame: int,
    authored_frame: int | None,
    folds: list[tuple[int, int]],
) -> tuple[list[str], list[str], list[str]]:
    check_authored = authored_frame if authored_frame is not None else _rendered_to_authored_approx(rendered_frame, folds)
    clip_ids: list[str] = []
    vcm_ids: list[str] = []
    for track in project.tracks:
        if track.muted or track.type == "text":
            continue
        for clip in track.clips:
            if not clip.enabled or clip.duration_frames <= 0:
                continue
            if clip.start_frame <= check_authored < clip.start_frame + clip.duration_frames:
                if clip.vcm is not None:
                    vcm_ids.append(clip.id)
                else:
                    clip_ids.append(clip.id)

    caption_ids: list[str] = []
    for track in remapped_captions.tracks:
        if track.muted or track.type != "text":
            continue
        for clip in track.clips:
            if not clip.enabled or clip.duration_frames <= 0 or not (clip.text or "").strip():
                continue
            if clip.start_frame <= rendered_frame < clip.start_frame + clip.duration_frames:
                caption_ids.append(clip.id)

    return clip_ids, caption_ids, vcm_ids


def _pixel_diagnostics(image_path: Path) -> tuple[float, int, float, float, int]:
    with Image.open(image_path) as img:
        rgb = np.asarray(img.convert("RGB"), dtype=np.float64)
    luma = rgb @ _LUMA_RGB_WEIGHTS
    mean_luma = round(float(luma.mean()), 2)
    shadow_mask = luma <= _SHADOW_CLIP_LUMA
    highlight_mask = luma >= _HIGHLIGHT_CLIP_LUMA
    clip_count = int(np.count_nonzero(shadow_mask | highlight_mask))
    shadow_pct = round(float(np.mean(shadow_mask)) * 100.0, 2)
    highlight_pct = round(float(np.mean(highlight_mask)) * 100.0, 2)
    return mean_luma, clip_count, shadow_pct, highlight_pct, int(luma.size)


def _compute_frame_diff(
    before_path: Path,
    after_path: Path,
    *,
    before_uri: str = "",
    after_uri: str = "",
    before_sha: str = "",
    after_sha: str = "",
) -> VisualFrameDiff:
    with Image.open(before_path) as b_img, Image.open(after_path) as a_img:
        b_rgb_img = b_img.convert("RGB")
        a_rgb_img = a_img.convert("RGB")
        size_mismatch = b_rgb_img.size != a_rgb_img.size
        if size_mismatch:
            b_rgb_img = b_rgb_img.resize(a_rgb_img.size, Image.Resampling.BILINEAR)
        b_arr = np.asarray(b_rgb_img, dtype=np.int16)
        a_arr = np.asarray(a_rgb_img, dtype=np.int16)

    diff = np.abs(a_arr - b_arr)
    mae_rgb = round(float(diff.mean()), 4)
    changed_mask = diff.max(axis=2) > _DIFF_CHANNEL_THRESHOLD
    changed_pixels = int(np.count_nonzero(changed_mask))
    changed_ratio = round(changed_pixels / float(changed_mask.size), 6) if changed_mask.size else 0.0
    changed_bbox: list[int] | None = None
    if changed_pixels > 0:
        ys, xs = np.where(changed_mask)
        x0, y0 = int(np.min(xs)), int(np.min(ys))
        x1, y1 = int(np.max(xs)), int(np.max(ys))
        changed_bbox = [x0, y0, x1 - x0 + 1, y1 - y0 + 1]

    return VisualFrameDiff(
        before_artifact=str(before_path),
        before_image_uri=before_uri,
        before_sha256=before_sha,
        after_artifact=str(after_path),
        after_image_uri=after_uri,
        after_sha256=after_sha,
        mae_rgb=mae_rgb,
        changed_ratio=changed_ratio,
        changed_bbox=changed_bbox,
        size_mismatch=size_mismatch,
    )


def _load_revision_context(
    settings: Settings,
    project_id: str,
    revision: int,
    trust_store: TrustStore,
) -> tuple[Project, dict[str, Any], dict[str, Any], dict[str, Any], list[str]]:
    import json

    snap = _snapshot_source(settings, project_id, revision)
    if snap is None:
        raise err(
            "NOT_FOUND",
            f"Revision {revision} not found",
            location={"project_id": project_id, "revision": revision},
        )
    proj = Project.model_validate(json.loads(snap.read_text(encoding="utf-8")))
    proj.project_id = project_id

    live_meta = get_assets_manifest(settings, project_id)
    snap_meta_path = assets_snapshot_path(settings, project_id, revision)
    if snap_meta_path.is_file():
        past_meta = json.loads(snap_meta_path.read_text(encoding="utf-8"))
        meta = dict(live_meta)
        for aid, info in meta.items():
            merged = dict(info)
            if aid in past_meta and isinstance(past_meta[aid], dict):
                for key in ("edit_stack", "edit_stack_version"):
                    merged.pop(key, None)
                    if key in past_meta[aid]:
                        merged[key] = past_meta[aid][key]
            meta[aid] = merged
        for aid, info in past_meta.items():
            if aid not in meta and isinstance(info, dict):
                meta[aid] = dict(info)
    else:
        meta = dict(live_meta)

    resolved_paths = {aid: _resolve_asset(settings, project_id, info) for aid, info in meta.items()}
    assets: dict[str, Any] = {aid: path for aid, path in resolved_paths.items() if path.is_file()}
    seq = seq_context(settings, proj)
    if seq:
        assets.update(seq["assets"])
        meta.update(seq["meta"])
    dependencies = [proj, *(seq["projects"].values() if seq else [])]
    module_hashes = sorted({
        trust_store.require_trusted(clip.vcm.module_hash, package_id=clip.vcm.module_id)
        for dep in dependencies
        for track in dep.tracks
        if not track.muted
        for clip in track.clips
        if clip.enabled and clip.vcm is not None
    })
    return proj, assets, meta, seq, module_hashes


def _review_artifacts_dir(settings: Settings, project_id: str) -> Path:
    project_root = settings.project_dir(project_id).resolve()
    if project_root != settings.data_dir.resolve() / project_id:
        raise err("POLICY", "Review artifacts directory escapes the workspace")
    review_dir = project_root / "renders" / "review_evidence"
    review_dir.mkdir(parents=True, exist_ok=True)
    if not review_dir.resolve().is_relative_to(project_root):
        raise err("POLICY", "Review artifacts directory escapes the project root")
    return review_dir


def _validate_time_range(
    time_range_sec: Sequence[float] | None,
    project_duration_sec: float,
) -> tuple[float, float, str]:
    if time_range_sec is None:
        end = min(project_duration_sec, MAX_AUDIO_SLICE_SEC)
        note = (
            f"Auto-bounded audio slice to first {MAX_AUDIO_SLICE_SEC:.1f}s of {project_duration_sec:.2f}s timeline."
            if project_duration_sec > MAX_AUDIO_SLICE_SEC
            else ""
        )
        return 0.0, max(0.0, end), note

    if len(time_range_sec) != 2:
        raise err(
            "SCHEMA",
            "time_range_sec must be [start_sec, end_sec]",
            location={"time_range_sec": list(time_range_sec)},
        )
    start_sec = float(time_range_sec[0])
    end_sec = float(time_range_sec[1])
    if not (math.isfinite(start_sec) and math.isfinite(end_sec)):
        raise err("SCHEMA", "time_range_sec bounds must be finite numbers")
    if start_sec < 0.0 or end_sec <= start_sec:
        raise err(
            "SCHEMA",
            "time_range_sec must satisfy 0.0 <= start_sec < end_sec",
            location={"time_range_sec": [start_sec, end_sec]},
        )
    span = end_sec - start_sec
    if span > MAX_AUDIO_SLICE_SEC:
        raise err(
            "POLICY",
            f"Requested audio slice duration {span:.2f}s exceeds maximum {MAX_AUDIO_SLICE_SEC:.1f}s per call",
            location={"time_range_sec": [start_sec, end_sec]},
            suggestions=[{"hint": "Request an audio slice <= 60.0s via time_range_sec=[start, end]"}],
        )
    if project_duration_sec > 0.0 and start_sec >= project_duration_sec:
        raise err(
            "SCHEMA",
            f"time_range_sec start {start_sec:.2f}s is past project duration {project_duration_sec:.2f}s",
            location={"time_range_sec": [start_sec, end_sec], "duration_sec": project_duration_sec},
        )
    eff_end = min(end_sec, project_duration_sec) if project_duration_sec > 0.0 else end_sec
    return start_sec, eff_end, ""


def _read_pcm16_metrics(
    wav_path: Path,
    *,
    slice_start_sec: float,
) -> tuple[int, int, float, float, float, int, list[float], list[dict[str, float]]]:
    with wave.open(str(wav_path), "rb") as wf:
        sample_rate = wf.getframerate()
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        n_frames = wf.getnframes()
        raw_bytes = wf.readframes(n_frames)
    if sampwidth != 2:
        raise err("MEDIA", f"Expected PCM16 WAV preview, got sample width {sampwidth}")

    samples = np.frombuffer(raw_bytes, dtype=np.int16)
    norm = samples.astype(np.float64) / 32768.0
    duration_sec = round(n_frames / float(max(sample_rate, 1)), 4)
    clipping_samples = int(np.count_nonzero(np.abs(norm) >= 0.999))
    peak = float(np.abs(norm).max()) if norm.size else 0.0
    rms = float(np.sqrt(np.mean(norm ** 2))) if norm.size else 0.0
    peak_dbfs = round(20.0 * math.log10(peak), 2) if peak > 0.0 else -99.0
    rms_dbfs = round(20.0 * math.log10(rms), 2) if rms > 0.0 else -99.0

    mono = norm.reshape(-1, channels).mean(axis=1) if channels > 1 else norm
    rms_env: list[float] = []
    if mono.size and sample_rate > 0:
        for offset in range(0, mono.size, sample_rate):
            chunk = mono[offset : offset + sample_rate]
            if chunk.size < max(1, int(sample_rate * 0.05)) and rms_env:
                break
            chunk_rms = float(np.sqrt(np.mean(chunk ** 2)))
            db = round(20.0 * math.log10(chunk_rms), 2) if chunk_rms > 0.0 else -99.0
            rms_env.append(db)

    np_silence = audio_dsp.silence_ranges(
        mono.astype(np.float32),
        sample_rate,
        threshold_db=-35.0,
        min_sec=0.4,
    )
    shifted_silence = [
        {
            "start": round(slice_start_sec + float(item["start"]), 3),
            "end": round(slice_start_sec + float(item["end"]), 3),
            "duration": round(float(item["duration"]), 3),
        }
        for item in np_silence
    ]
    return (
        sample_rate,
        channels,
        duration_sec,
        rms_dbfs,
        peak_dbfs,
        clipping_samples,
        rms_env,
        shifted_silence,
    )


def _merge_silence_intervals(
    ff_silence: list[dict[str, Any]],
    np_silence: list[dict[str, float]],
    slice_start_sec: float,
) -> list[dict[str, float]]:
    intervals: list[tuple[float, float]] = []
    for item in ff_silence:
        intervals.append((slice_start_sec + float(item["start"]), slice_start_sec + float(item["end"])))
    for item in np_silence:
        intervals.append((float(item["start"]), float(item["end"])))
    if not intervals:
        return []
    intervals.sort()
    merged: list[tuple[float, float]] = [intervals[0]]
    for st, en in intervals[1:]:
        prev_st, prev_en = merged[-1]
        if st <= prev_en + 0.05:
            merged[-1] = (prev_st, max(prev_en, en))
        else:
            merged.append((st, en))
    return [
        {
            "start": round(st, 3),
            "end": round(en, 3),
            "duration": round(max(0.0, en - st), 3),
        }
        for st, en in merged
    ]


def _caption_audio_coverage(
    remapped_captions: Project,
    fps: Fraction,
    audio_end_sec: float,
    slice_start_sec: float,
    slice_end_sec: float,
    silence_intervals: list[dict[str, float]],
) -> list[CaptionAudioCoverage]:
    coverage: list[CaptionAudioCoverage] = []
    for track in remapped_captions.tracks:
        if track.muted or track.type != "text":
            continue
        for clip in track.clips:
            if not clip.enabled or clip.duration_frames <= 0 or not (clip.text or "").strip():
                continue
            cap_start = float(Fraction(clip.start_frame) / fps)
            cap_end = float(Fraction(clip.start_frame + clip.duration_frames) / fps)
            if cap_end > audio_end_sec + 0.05:
                coverage.append(
                    CaptionAudioCoverage(
                        clip_id=clip.id,
                        track_id=track.id,
                        start_sec=round(cap_start, 3),
                        end_sec=round(cap_end, 3),
                        status="extends_past_audio_end",
                    )
                )
                continue
            ov_start = max(cap_start, slice_start_sec)
            ov_end = min(cap_end, slice_end_sec)
            if ov_end <= ov_start:
                coverage.append(
                    CaptionAudioCoverage(
                        clip_id=clip.id,
                        track_id=track.id,
                        start_sec=round(cap_start, 3),
                        end_sec=round(cap_end, 3),
                        status="outside_inspected_slice",
                    )
                )
                continue
            ov_dur = ov_end - ov_start
            silent_dur = 0.0
            for sil in silence_intervals:
                s_lo = max(ov_start, float(sil["start"]))
                s_hi = min(ov_end, float(sil["end"]))
                if s_hi > s_lo:
                    silent_dur += s_hi - s_lo
            silent_ratio = round(min(1.0, silent_dur / max(ov_dur, 1e-6)), 3)
            status: Literal["covered", "during_silence"] = (
                "during_silence" if silent_ratio >= 0.8 else "covered"
            )
            coverage.append(
                CaptionAudioCoverage(
                    clip_id=clip.id,
                    track_id=track.id,
                    start_sec=round(cap_start, 3),
                    end_sec=round(cap_end, 3),
                    status=status,
                    silent_overlap_ratio=silent_ratio,
                )
            )
    return coverage


def _inspect_audio_slice(
    settings: Settings,
    project: Project,
    assets: dict[str, Any],
    meta: dict[str, Any],
    seq: dict[str, Any],
    remapped_captions: Project,
    *,
    slice_start_sec: float,
    slice_end_sec: float,
    bounded_note: str,
) -> tuple[AudioEvidence, list[EvidenceFinding]]:
    findings: list[EvidenceFinding] = []
    fps = _fps_fraction(project)
    audio_clips = [
        c for t in project.tracks if t.type == "audio" and not t.muted for c in t.clips if c.enabled
    ]
    if not audio_clips:
        return AudioEvidence(present=False, bounded_note="No enabled audio clips on timeline."), findings

    seq_projects = seq.get("projects") if seq else None
    path_assets = {aid: Path(p) for aid, p in assets.items()}
    usable = usable_audio_nodes(project, path_assets, seq_projects)
    if not usable:
        findings.append(
            EvidenceFinding(
                revision=project.revision,
                category="audio",
                severity="warn",
                evidence="Audio clips exist on timeline, but no usable audio source files were resolved.",
                suggested_op="project_maintain(action='relink') or replace_clip",
                confidence=1.0,
                needs_human_review=False,
            )
        )
        return AudioEvidence(present=False, bounded_note="Audio clips exist but sources are missing."), findings

    review_dir = _review_artifacts_dir(settings, project.project_id)
    tmp_mix = review_dir / f".mix_r{project.revision}_{uuid.uuid4().hex[:8]}.wav"
    start_ms = int(round(slice_start_sec * 1000))
    end_ms = int(round(slice_end_sec * 1000))
    slice_wav = review_dir / f"audio_r{project.revision}_{start_ms}_{end_ms}.wav"

    try:
        render_audio_only(
            settings,
            project,
            path_assets,
            tmp_mix,
            sequences=seq_projects,
            asset_meta=meta,
        )
        slice_dur = max(0.05, slice_end_sec - slice_start_sec)
        cmd = [
            settings.ffmpeg_bin,
            "-hide_banner",
            "-v",
            "error",
            "-y",
            "-ss",
            f"{slice_start_sec:.6f}",
            "-t",
            f"{slice_dur:.6f}",
            "-i",
            str(tmp_mix),
            "-acodec",
            "pcm_s16le",
            "-ar",
            "48000",
            "-ac",
            "2",
            str(slice_wav),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120, shell=False)
        if proc.returncode != 0 or not slice_wav.is_file():
            raise err(
                "MEDIA",
                f"Failed to extract bounded audio slice: {(proc.stderr or '')[:240]}",
                location={"project_id": project.project_id},
            )
    finally:
        tmp_mix.unlink(missing_ok=True)

    loudness = scan.scan_loudness(settings, slice_wav)
    ff_silence = scan.scan_silence(settings, slice_wav, threshold_db=-35.0, min_sec=0.4)
    (
        sample_rate,
        channels,
        duration_sec,
        rms_dbfs,
        peak_dbfs,
        clipping_samples,
        rms_env,
        np_silence,
    ) = _read_pcm16_metrics(slice_wav, slice_start_sec=slice_start_sec)
    silence_intervals = _merge_silence_intervals(ff_silence, np_silence, slice_start_sec)

    audio_end_sec = round(
        max(
            (
                float(Fraction(c.start_frame + c.duration_frames) / fps)
                for c in audio_clips
            ),
            default=0.0,
        ),
        6,
    )
    cap_cov = _caption_audio_coverage(
        remapped_captions,
        fps,
        audio_end_sec,
        slice_start_sec,
        slice_end_sec,
        silence_intervals,
    )

    audio_asset_ids = sorted({c.asset_id for c in audio_clips if c.asset_id})
    present_tr: list[str] = []
    missing_tr: list[str] = []
    for aid in audio_asset_ids:
        tpath = transcripts.transcript_path(settings, project.project_id, aid)
        if tpath.is_file() or bool(meta.get(aid, {}).get("has_transcript")):
            present_tr.append(aid)
        else:
            missing_tr.append(aid)
    transcript_status = {
        "present_asset_ids": present_tr,
        "missing_asset_ids": missing_tr,
        "all_present": bool(audio_asset_ids) and not missing_tr,
        "note": (
            "STT transcripts attached for all audio assets."
            if (audio_asset_ids and not missing_tr)
            else "One or more audio assets have no attached transcript (never fabricated)."
        ),
    }

    if clipping_samples > 0:
        findings.append(
            EvidenceFinding(
                revision=project.revision,
                time_range_sec=[round(slice_start_sec, 3), round(slice_end_sec, 3)],
                target_id="audio_mix",
                category="audio",
                severity="warn",
                evidence=(
                    f"Audio slice [{slice_start_sec:.2f}s, {slice_end_sec:.2f}s] has "
                    f"{clipping_samples} samples with |x| >= 0.999 (peak {peak_dbfs} dBFS)."
                ),
                suggested_op="set_gain or set_loudness",
                confidence=1.0,
                needs_human_review=True,
            )
        )
    elif peak_dbfs >= -1.2:
        findings.append(
            EvidenceFinding(
                revision=project.revision,
                time_range_sec=[round(slice_start_sec, 3), round(slice_end_sec, 3)],
                target_id="audio_mix",
                category="audio",
                severity="warn",
                evidence=(
                    f"Audio slice [{slice_start_sec:.2f}s, {slice_end_sec:.2f}s] reaches "
                    f"limiter ceiling (peak {peak_dbfs} dBFS, rms {rms_dbfs} dBFS)."
                ),
                suggested_op="set_gain (lower gain_db for headroom)",
                confidence=0.9,
                needs_human_review=True,
            )
        )
    if peak_dbfs <= -60.0:
        findings.append(
            EvidenceFinding(
                revision=project.revision,
                time_range_sec=[round(slice_start_sec, 3), round(slice_end_sec, 3)],
                target_id="audio_mix",
                category="audio",
                severity="warn",
                evidence=(
                    f"Audio slice [{slice_start_sec:.2f}s, {slice_end_sec:.2f}s] is near-silent "
                    f"(peak {peak_dbfs} dBFS, rms {rms_dbfs} dBFS)."
                ),
                suggested_op="Inspect audio clip gain_db, track mute state, or source stream.",
                confidence=0.95,
                needs_human_review=True,
            )
        )
    for cov in cap_cov:
        if cov.status == "extends_past_audio_end":
            findings.append(
                EvidenceFinding(
                    revision=project.revision,
                    time_range_sec=[cov.start_sec, cov.end_sec],
                    target_id=f"{cov.track_id}/{cov.clip_id}",
                    category="caption_sync",
                    severity="warn",
                    evidence=(
                        f"Caption {cov.clip_id} ends at {cov.end_sec:.2f}s, past audio end "
                        f"at {audio_end_sec:.2f}s."
                    ),
                    suggested_op="trim or split_at on caption to fit audio end",
                    confidence=0.95,
                    needs_human_review=True,
                )
            )
        elif cov.status == "during_silence":
            findings.append(
                EvidenceFinding(
                    revision=project.revision,
                    time_range_sec=[cov.start_sec, cov.end_sec],
                    target_id=f"{cov.track_id}/{cov.clip_id}",
                    category="caption_sync",
                    severity="warn",
                    evidence=(
                        f"Caption {cov.clip_id} [{cov.start_sec:.2f}s, {cov.end_sec:.2f}s] "
                        f"falls during silence (silent_overlap_ratio={cov.silent_overlap_ratio})."
                    ),
                    suggested_op="Align caption window with spoken audio or inspect silence.",
                    confidence=0.85,
                    needs_human_review=True,
                )
            )
    if missing_tr:
        findings.append(
            EvidenceFinding(
                revision=project.revision,
                target_id=",".join(missing_tr),
                category="transcript",
                severity="info",
                evidence=f"No STT transcript attached for audio asset(s): {', '.join(missing_tr)}.",
                suggested_op="transcript_transcribe or project_maintain(action='transcript_attach')",
                confidence=1.0,
                needs_human_review=False,
            )
        )

    evidence = AudioEvidence(
        present=True,
        artifact_path=str(slice_wav),
        sha256=sha256_file(slice_wav),
        time_range_sec=[round(slice_start_sec, 3), round(slice_end_sec, 3)],
        duration_sec=duration_sec,
        sample_rate=sample_rate,
        channels=channels,
        integrated_lufs=loudness.get("integrated_lufs"),
        true_peak_dbtp=loudness.get("true_peak_dbtp"),
        lra=loudness.get("lra"),
        rms_dbfs=rms_dbfs,
        peak_dbfs=peak_dbfs,
        clipping_samples=clipping_samples,
        silence_intervals=silence_intervals,
        rms_envelope_1s_dbfs=rms_env,
        caption_coverage=cap_cov,
        transcript_status=transcript_status,
        bounded_note=bounded_note,
    )
    return evidence, findings


def collect_review_evidence(
    settings: Settings,
    trust_store: TrustStore | None,
    *,
    project_id: str,
    revision: int | None = None,
    previous_revision: int | None = None,
    sample_frames: list[int] | None = None,
    time_range_sec: Sequence[float] | None = None,
    include_visual: bool = True,
    include_audio: bool = True,
    strict: bool = True,
    commercial: bool | None = None,
    allow_fallbacks: list[str] | None = None,
) -> ReviewEvidenceBundle:
    """Collect multimodal visual + audio review evidence for a committed revision."""
    if not project_id:
        raise err("SCHEMA", "collect_review_evidence needs project_id", location={"project_id": ""})
    validate_project_id(project_id)
    store = trust_store if trust_store is not None else TrustStore()

    try:
        live_project = load_project(settings, project_id)
    except FileNotFoundError:
        raise err(
            "NOT_FOUND",
            "Project does not exist in this workspace",
            location={"project_id": project_id},
        ) from None
    require_revision(project_id, live_project.revision, revision)
    project = live_project

    fps = _fps_fraction(project)
    folds = _applied_transition_folds(project)
    authored_frames = int(project.duration_frames())
    rendered_frames = _rendered_frame_count(project, folds)
    rendered_duration_sec = _frame_to_sec(rendered_frames, fps)
    remapped_captions = remap_captions(project, folds)

    # Validate time_range_sec early so invalid/unbounded ranges fail with SCHEMA/POLICY.
    slice_start_sec, slice_end_sec, bounded_note = _validate_time_range(
        time_range_sec, rendered_duration_sec
    )

    # Validate explicit sample_frames before executing renders.
    chosen_frames: list[int] = []
    if sample_frames is not None and len(sample_frames) > 0:
        if len(sample_frames) > MAX_SAMPLE_FRAMES:
            raise err(
                "SCHEMA",
                f"sample_frames supports at most {MAX_SAMPLE_FRAMES} frames per call",
                location={"sample_frames": list(sample_frames)},
            )
        for frame in sample_frames:
            if frame < 0 or frame >= rendered_frames:
                raise err(
                    "SCHEMA",
                    f"sample_frame {frame} out of rendered range [0, {rendered_frames})",
                    location={"frame": frame, "rendered_duration_frames": rendered_frames},
                )
        chosen_frames = list(dict.fromkeys(int(f) for f in sample_frames))
    elif include_visual:
        chosen_frames = _auto_select_sample_frames(project, folds, rendered_frames)

    qa_data, _qa_rev = inspect_project_qa(
        settings,
        store,
        project_id=project_id,
        revision=project.revision,
        strict=bool(strict),
        commercial=commercial,
        allow_fallbacks=list(allow_fallbacks or []),
    )
    preflight = qa_data["preflight"]

    findings: list[EvidenceFinding] = []
    for rf in findings_from_preflight(preflight, project.revision, project=project):
        tr_sec = (
            [_frame_to_sec(rf.time_range[0], fps), _frame_to_sec(rf.time_range[1], fps)]
            if rf.time_range and len(rf.time_range) == 2
            else None
        )
        findings.append(
            EvidenceFinding(
                revision=rf.revision,
                frame_range=rf.time_range,
                time_range_sec=tr_sec,
                target_id=rf.affected_layer,
                category="preflight",
                severity=rf.severity,
                evidence=rf.evidence,
                suggested_op=rf.suggested_correction,
                confidence=1.0,
                needs_human_review=not rf.deterministic_correction,
            )
        )

    region_diff: dict[str, Any] | None = None
    prev_ctx: tuple[Project, dict[str, Any], dict[str, Any], dict[str, Any], list[str]] | None = None
    prev_rendered_frames = 0
    if previous_revision is not None:
        if previous_revision < 1:
            raise err(
                "SCHEMA",
                f"previous_revision must be >= 1, got {previous_revision}",
                location={"previous_revision": previous_revision},
            )
        if previous_revision > project.revision:
            raise err(
                "NOT_FOUND",
                f"Previous revision {previous_revision} is not committed",
                location={"project_id": project_id, "previous_revision": previous_revision},
            )
        prev_ctx = _load_revision_context(settings, project_id, previous_revision, store)
        prev_project = prev_ctx[0]
        region_diff = compute_region_diff(prev_project, project)
        prev_folds = _applied_transition_folds(prev_project)
        prev_rendered_frames = _rendered_frame_count(prev_project, prev_folds)

    visual_samples: list[VisualFrameEvidence] = []
    if include_visual and chosen_frames:
        changed_ranges = list((region_diff or {}).get("changed_ranges") or [])
        for frame_idx in chosen_frames:
            try:
                pdata, _prev_rev, prev_warns, _prev_next = preview_action_core(
                    settings,
                    store,
                    action="frame",
                    project_id=project_id,
                    revision=project.revision,
                    frame=frame_idx,
                    quality="standard",
                    debug=True,
                )
                res: dict[str, Any] = {"ok": True, "data": pdata, "warnings": prev_warns}
            except DomainError as exc:
                res = {"ok": False, "error": dict(exc.payload)}
            except Exception as exc:  # noqa: BLE001
                res = {"ok": False, "error": {"code": "INTERNAL", "message": str(exc)}}
            ts_rational = str(Fraction(frame_idx * int(project.timebase.fps_den), max(int(project.timebase.fps_num), 1)))
            ts_sec = _frame_to_sec(frame_idx, fps)
            if not res.get("ok"):
                err_info = res.get("error") or {}
                visual_samples.append(
                    VisualFrameEvidence(
                        frame_index=frame_idx,
                        timestamp_sec=ts_sec,
                        timestamp_rational=ts_rational,
                        error=err_info,
                    )
                )
                findings.append(
                    EvidenceFinding(
                        revision=project.revision,
                        frame_range=[frame_idx, frame_idx + 1],
                        time_range_sec=[ts_sec, _frame_to_sec(frame_idx + 1, fps)],
                        target_id="preview",
                        category="visual",
                        severity="block",
                        evidence=f"Preview render failed at frame {frame_idx}: {err_info.get('message', 'preview error')}",
                        suggested_op="Inspect preflight findings or preview errors and fix before export.",
                        confidence=1.0,
                        needs_human_review=True,
                    )
                )
                continue

            pdata = res["data"]
            art_path = Path(str(pdata.get("path", "") or ""))
            authored = pdata.get("authored_frame")
            if authored is None and not folds:
                authored = frame_idx
            clip_ids, cap_ids, vcm_ids = _active_layers_at_frame(
                project, remapped_captions, frame_idx, authored, folds
            )

            mean_luma: float | None = None
            clip_count = 0
            shadow_pct: float | None = None
            highlight_pct: float | None = None
            total_px = 0
            sha = ""
            if art_path.is_file():
                sha = sha256_file(art_path)
                mean_luma, clip_count, shadow_pct, highlight_pct, total_px = _pixel_diagnostics(art_path)

            vis_warns = list(pdata.get("warnings") or res.get("warnings") or [])
            vis_lims = list(pdata.get("limitations") or [])

            frame_diff: VisualFrameDiff | None = None
            if prev_ctx is not None and art_path.is_file() and frame_idx < prev_rendered_frames:
                prev_proj, prev_assets, prev_meta, prev_seq, prev_hashes = prev_ctx
                prev_res = get_service(settings).frame(
                    prev_proj,
                    prev_assets,
                    prev_meta,
                    frame_idx,
                    quality="standard",
                    context=PreviewContext(),
                    trust_store=store,
                    sequences=prev_seq["projects"] if prev_seq else None,
                )
                prev_art = write_frame_artifact(settings, project_id, prev_res, prev_hashes)
                prev_uri = f"vidcraft://frames/{project_id}/timeline/{prev_art.name}"
                prev_sha = sha256_file(prev_art) if prev_art.is_file() else ""
                if prev_art.is_file():
                    frame_diff = _compute_frame_diff(
                        prev_art,
                        art_path,
                        before_uri=prev_uri,
                        after_uri=str(pdata.get("image_uri", "")),
                        before_sha=prev_sha,
                        after_sha=sha,
                    )
                    # Check if an untouched region unexpectedly changed pixels.
                    mapped_authored = (
                        authored
                        if authored is not None
                        else _rendered_to_authored_approx(frame_idx, folds)
                    )
                    in_changed_range = any(
                        int(rng[0]) <= mapped_authored < int(rng[1])
                        for rng in changed_ranges
                    )
                    if not in_changed_range and frame_diff.mae_rgb > 0.0:
                        findings.append(
                            EvidenceFinding(
                                revision=project.revision,
                                frame_range=[frame_idx, frame_idx + 1],
                                time_range_sec=[ts_sec, _frame_to_sec(frame_idx + 1, fps)],
                                target_id=",".join(clip_ids or vcm_ids) or "timeline",
                                category="diff",
                                severity="warn",
                                evidence=(
                                    f"Frame {frame_idx} lies outside region_diff changed_ranges yet "
                                    f"pixel diff is nonzero (mae_rgb={frame_diff.mae_rgb}, "
                                    f"changed_ratio={frame_diff.changed_ratio})."
                                ),
                                suggested_op="Inspect before/after artifacts for unintended visual spillover.",
                                confidence=0.95,
                                needs_human_review=True,
                            )
                        )

            if mean_luma is not None and total_px > 0:
                if mean_luma <= _SHADOW_CLIP_LUMA or mean_luma >= _HIGHLIGHT_CLIP_LUMA:
                    findings.append(
                        EvidenceFinding(
                            revision=project.revision,
                            frame_range=[frame_idx, frame_idx + 1],
                            time_range_sec=[ts_sec, _frame_to_sec(frame_idx + 1, fps)],
                            target_id=",".join(clip_ids or vcm_ids) or "frame",
                            category="visual",
                            severity="warn",
                            evidence=(
                                f"Frame {frame_idx} extreme mean_luma={mean_luma} "
                                f"(shadow_clip_pct={shadow_pct}%, highlight_clip_pct={highlight_pct}%)."
                            ),
                            suggested_op="Inspect frame artifact for black gap, opacity=0, or clipping.",
                            confidence=0.85,
                            needs_human_review=True,
                        )
                    )

            visual_samples.append(
                VisualFrameEvidence(
                    frame_index=frame_idx,
                    authored_frame=authored,
                    timestamp_sec=ts_sec,
                    timestamp_rational=ts_rational,
                    artifact_path=str(art_path) if art_path.is_file() else "",
                    image_uri=str(pdata.get("image_uri", "")),
                    sha256=sha,
                    width=int(pdata.get("width", 0)),
                    height=int(pdata.get("height", 0)),
                    render_backend=str(pdata.get("render_backend", "")),
                    cache_hit=bool(pdata.get("cache_hit", False)),
                    active_clip_ids=clip_ids,
                    active_caption_ids=cap_ids,
                    active_vcm_layer_ids=vcm_ids,
                    mean_luma=mean_luma,
                    clip_count=clip_count,
                    shadow_clip_pct=shadow_pct,
                    highlight_clip_pct=highlight_pct,
                    visual_warnings=vis_warns,
                    visual_limitations=vis_lims,
                    diff=frame_diff,
                )
            )

    audio_evidence: AudioEvidence | None = None
    if include_audio:
        live_meta = get_assets_manifest(settings, project_id)
        live_paths = {aid: _resolve_asset(settings, project_id, info) for aid, info in live_meta.items()}
        live_assets: dict[str, Any] = {aid: p for aid, p in live_paths.items() if p.is_file()}
        live_seq = seq_context(settings, project)
        if live_seq:
            live_assets.update(live_seq["assets"])
            live_meta = {**live_meta, **live_seq["meta"]}
        audio_evidence, audio_findings = _inspect_audio_slice(
            settings,
            project,
            live_assets,
            live_meta,
            live_seq,
            remapped_captions,
            slice_start_sec=slice_start_sec,
            slice_end_sec=slice_end_sec,
            bounded_note=bounded_note,
        )
        findings.extend(audio_findings)

    return ReviewEvidenceBundle(
        project_id=project_id,
        revision=project.revision,
        previous_revision=previous_revision,
        fps_num=int(project.timebase.fps_num),
        fps_den=int(project.timebase.fps_den),
        authored_duration_frames=authored_frames,
        rendered_duration_frames=rendered_frames,
        rendered_duration_sec=rendered_duration_sec,
        preflight=preflight,
        region_diff=region_diff,
        visual_samples=visual_samples,
        audio=audio_evidence,
        findings=findings,
    )

def run_project_creative_qa(
    settings: Settings,
    project_id: str,
    *,
    revision: int | None = None,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run deterministic advisory Creative QA for a project revision.

    Separate from Technical QA: findings never block export and have no
    technical side effects. Optional payload keys supply measured inputs:
    ``background_samples``, ``face_boxes``, ``element_boxes``, ``audio_metrics``.
    """
    from vidcraft.render.creative_qa import findings_as_evidence, run_creative_qa

    validate_project_id(project_id)
    try:
        project = load_project(settings, project_id)
    except FileNotFoundError:
        raise err("NOT_FOUND", "Project does not exist in this workspace",
                  location={"project_id": project_id}) from None
    require_revision(project_id, project.revision, revision)
    meta = get_assets_manifest(settings, project_id)
    body = dict(payload or {})
    report = run_creative_qa(
        project,
        meta=meta,
        background_samples=body.get("background_samples"),
        face_boxes=body.get("face_boxes"),
        element_boxes=body.get("element_boxes"),
        audio_metrics=body.get("audio_metrics"),
    )
    data = report.model_dump(mode="json")
    data["revision"] = project.revision
    data["evidence_findings"] = findings_as_evidence(report, revision=project.revision)
    return data

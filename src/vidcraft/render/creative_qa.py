"""Deterministic advisory Creative QA (Phase P09).

This module is intentionally separate from :mod:`vidcraft.render.qa`:

* ``qa.py`` owns technical gates and blocks/fails/warns an export.
* ``creative_qa.py`` reports measurements as **advisory** or **warn** findings.
  It never deletes media, never edits the timeline, and never emits a taste
  verdict.

Every finding carries an integer frame, timestamp, explicit measured evidence
and ``advisory_only=True``. Detectors are deterministic (no clock, randomness,
network or ML): text width/contrast/safe-zone geometry, supplied face and
element boxes, shot durations, transition density, and audio clipping/balance
metrics. Where a measurement is unavailable (e.g. no background sample for
contrast), the detector stays silent instead of inventing a number.

The module also provides :func:`findings_as_evidence` so Creative QA findings
can travel inside the existing ``inspect_evidence``/``ReviewEvidenceBundle``
diagnostic schema (mapped to ``category="creative"``, ``severity="warn"|"info"``)
without being mixed into technical preflight blocks.
"""
from __future__ import annotations

import json
import re
import unicodedata
from fractions import Fraction
from functools import lru_cache
from typing import Any, Literal

from PIL import ImageFont
from pydantic import BaseModel, Field

from vidcraft.domain.models import Clip, Project
from vidcraft.render.design_tokens import resolve_font

#: Documented detector thresholds (measurements, not aesthetic verdicts).
CAPTION_OVERFLOW_TOLERANCE_PX = 2
CAPTION_CONTRAST_MIN = 4.5
CAPTION_CONTRAST_WARN = 3.0
SAFE_ZONE_WARN_RATIO = 0.15
FACE_OBSTRUCTION_ADVISORY_RATIO = 0.25
FACE_OBSTRUCTION_WARN_RATIO = 0.50
SHOT_FAST_ADVISORY_SEC = 0.50
SHOT_FAST_WARN_SEC = 0.35
SHOT_LONG_ADVISORY_SEC = 12.0
TRANSITIONS_PER_MIN_WARN = 24.0
TRANSITIONS_PER_MIN_ADVISORY = 12.0
TRANSITION_COVERAGE_WARN = 0.50
TRANSITION_COVERAGE_ADVISORY = 0.30
AUDIO_CLIP_PEAK_WARN_DB = 0.0
AUDIO_CLIP_PEAK_ADVISORY_DB = -0.5
AUDIO_BALANCE_WARN_DB = 6.0
AUDIO_BALANCE_ADVISORY_DB = 3.0

CreativeCategory = Literal[
    "caption_overflow",
    "caption_readability",
    "caption_timing",
    "safe_zone",
    "face_obstruction",
    "shot_pacing",
    "transition_density",
    "audio_balance",
    "audio_clipping",
]


class CreativeFinding(BaseModel):
    """One deterministic Creative QA measurement (advisory, never a block)."""

    code: str
    category: CreativeCategory
    severity: Literal["advisory", "warn"]
    revision: int
    frame: int | None = None
    timestamp_sec: float | None = None
    frame_range: list[int] | None = None
    time_range_sec: list[float] | None = None
    target_id: str | None = None
    evidence: str
    measurements: dict[str, Any] = Field(default_factory=dict)
    suggested_op: str | None = None
    needs_human_review: bool = True
    advisory_only: bool = True


class CreativeQAReport(BaseModel):
    """Unified Creative QA output, separate from technical preflight."""

    project_id: str
    revision: int
    fps_num: int
    fps_den: int
    duration_frames: int
    findings: list[CreativeFinding] = Field(default_factory=list)
    summary: dict[str, Any] = Field(default_factory=dict)
    thresholds: dict[str, Any] = Field(default_factory=dict)
    technical_qa_separate: bool = True
    auto_edit_performed: bool = False
    notes: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Geometry / measurement helpers
# ---------------------------------------------------------------------------


def _fps(project: Project) -> Fraction:
    return Fraction(max(int(project.timebase.fps_num), 1),
                    max(int(project.timebase.fps_den), 1))


def frame_to_sec(frame: int, project: Project) -> float:
    return round(float(Fraction(int(frame)) / _fps(project)), 6)


def _frame_range_sec(project: Project, start: int, end: int) -> list[float]:
    return [frame_to_sec(start, project), frame_to_sec(end, project)]


@lru_cache(maxsize=1)
def _formats_safe() -> dict[str, dict[str, int]]:
    """Read safe margins from the single formats.yaml source (fallback empty)."""
    try:
        from vidcraft.render.design_tokens import formats_safe_margins

        out = formats_safe_margins()
        if out:
            return out
    except Exception:  # noqa: BLE001 — QA never blocks on resource read
        pass
    return {}


def safe_margins_for(project: Project) -> dict[str, int]:
    """Safe-area insets (px) for the project canvas.

    Uses ``resources/formats.yaml`` margins for known profiles; custom canvases
    get documented 5%/5%/5%/10% defaults (left/right/top/bottom).
    """
    known = _formats_safe().get(project.profile_id)
    if known:
        return dict(known)
    w, h = int(project.canvas.width), int(project.canvas.height)
    return {
        "left": max(1, round(w * 0.05)),
        "right": max(1, round(w * 0.05)),
        "top": max(1, round(h * 0.05)),
        "bottom": max(1, round(h * 0.10)),
    }


def safe_box_for(project: Project, margins: dict[str, int] | None = None
                 ) -> tuple[int, int, int, int]:
    m = margins or safe_margins_for(project)
    w, h = int(project.canvas.width), int(project.canvas.height)
    return (int(m.get("left", 0)), int(m.get("top", 0)),
            w - int(m.get("right", 0)), h - int(m.get("bottom", 0)))


def _font_for(size_px: int) -> Any:
    size_px = max(6, int(size_px))
    for face in ("DejaVu Sans", "Liberation Sans", "Arial", "Noto Sans"):
        found = resolve_font(face)
        if found is None:
            continue
        try:
            return ImageFont.truetype(str(found), size=size_px)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size_px)
    except TypeError:
        return ImageFont.load_default()


def _text_width(text: str, font_size: int) -> int:
    font = _font_for(font_size)
    try:
        bbox = font.getbbox(text) if hasattr(font, "getbbox") else None
        if bbox:
            return max(1, int(bbox[2] - bbox[0]))
    except Exception:  # noqa: BLE001
        pass
    return max(1, int(len(str(text)) * font_size * 0.6))


def _text_metrics(clip: Clip, canvas_w: int, canvas_h: int) -> dict[str, Any]:
    lines = str(clip.text or "").split("\n")
    style = (clip.style_id or "").lower()
    base_size = 52 if "lower" in style else 72
    # ASS text uses project-canvas PlayRes; clamp only for absurd tiny canvases.
    font_size = max(12, min(240, int(base_size)))
    widths = [_text_width(line or " ", font_size) for line in lines]
    line_h = int(round(font_size * 1.18))
    total_h = max(1, line_h * len(lines))
    max_w = max(widths) if widths else 0
    return {
        "font_size_px": font_size,
        "line_widths_px": widths,
        "max_line_width_px": max_w,
        "line_count": len(lines),
        "text_height_px": total_h,
        "canvas": [canvas_w, canvas_h],
    }


def _approx_text_bbox(clip: Clip, project: Project) -> list[int]:
    """Deterministic approximate text box used for safe-zone/face checks."""
    w, h = int(project.canvas.width), int(project.canvas.height)
    metrics = _text_metrics(clip, w, h)
    left, top, right, bottom = safe_box_for(project)
    max_w = int(metrics["max_line_width_px"])
    text_h = int(metrics["text_height_px"])
    style = (clip.style_id or "").lower()
    if "lower" in style:
        x0 = max(left, min(80, max(0, w - max_w)))
        y1 = min(h - 10, bottom)
        y0 = max(0, y1 - text_h - 10)
        x1 = min(w, x0 + max_w)
    else:
        cx, cy = w // 2, h // 2
        x0 = max(0, cx - max_w // 2)
        x1 = min(w, cx + (max_w - max_w // 2))
        y0 = max(0, cy - text_h // 2)
        y1 = min(h, cy + (text_h - text_h // 2))
    return [int(x0), int(y0), int(x1), int(y1)]


def _clamp_bbox(raw: Any) -> list[int] | None:
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return None
    try:
        x0, y0, x1, y1 = [int(round(float(v))) for v in raw]
    except (TypeError, ValueError):
        return None
    if x1 < x0:
        x0, x1 = x1, x0
    if y1 < y0:
        y0, y1 = y1, y0
    return [x0, y0, x1, y1]


def _bbox_intersection(a: list[int], b: list[int]) -> tuple[int, int]:
    ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
    ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0, 0
    return ix1 - ix0, iy1 - iy0


def safe_zone_outside(bbox: list[int], safe: tuple[int, int, int, int]
                      ) -> dict[str, Any]:
    """Measure how far a pixel bbox extends outside the safe rectangle."""
    sl, st, sr, sb = safe
    left_px = max(0, sl - bbox[0])
    top_px = max(0, st - bbox[1])
    right_px = max(0, bbox[2] - sr)
    bottom_px = max(0, bbox[3] - sb)
    area = max(1, (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]))
    clipped_area = 0
    if any((left_px, top_px, right_px, bottom_px)):
        ix = max(0, min(bbox[2], sr) - max(bbox[0], sl))
        iy = max(0, min(bbox[3], sb) - max(bbox[1], st))
        clipped_area = area - (ix * iy)
    return {
        "outside_px": {"left": left_px, "top": top_px,
                       "right": right_px, "bottom": bottom_px},
        "total_outside_px": int(left_px + top_px + right_px + bottom_px),
        "outside_ratio": round(float(clipped_area) / float(area), 6),
        "violates": bool(left_px or top_px or right_px or bottom_px),
    }


def contrast_ratio(fg_rgb: Any, bg_rgb: Any) -> float:
    """WCAG 2.x contrast ratio between two sRGB colors (1..21)."""
    def _lum(rgb: Any) -> float:
        vals = []
        for c in list(rgb)[:3]:
            s = max(0.0, min(1.0, float(c) / 255.0))
            vals.append(s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4)
        return 0.2126 * vals[0] + 0.7152 * vals[1] + 0.0722 * vals[2]

    l1, l2 = _lum(fg_rgb), _lum(bg_rgb)
    hi, lo = max(l1, l2), min(l1, l2)
    return round((hi + 0.05) / (lo + 0.05), 3)


def _text_style_size(clip: Clip) -> int:
    return 52 if "lower" in (clip.style_id or "").lower() else 72


# ---------------------------------------------------------------------------
# Detectors
# ---------------------------------------------------------------------------


def detect_caption_overflow(
    project: Project,
    *,
    margins: dict[str, int] | None = None,
) -> list[CreativeFinding]:
    """Check caption text line width/line count against canvas/safe width."""
    w, h = int(project.canvas.width), int(project.canvas.height)
    left, top, right, bottom = safe_box_for(project, margins)
    safe_w = max(1, right - left)
    safe_h = max(1, bottom - top)
    findings: list[CreativeFinding] = []
    for track in project.tracks:
        if track.type != "text" or track.muted:
            continue
        for clip in sorted(track.clips, key=lambda c: (c.start_frame, c.id)):
            if not clip.enabled or not (clip.text or "").strip():
                continue
            metrics = _text_metrics(clip, w, h)
            over_w = max(0, int(metrics["max_line_width_px"]) - safe_w)
            over_h = max(0, int(metrics["text_height_px"]) - safe_h)
            lines_over = sum(1 for lw in metrics["line_widths_px"]
                             if lw > safe_w + CAPTION_OVERFLOW_TOLERANCE_PX)
            if over_w > CAPTION_OVERFLOW_TOLERANCE_PX or over_h > 0 or lines_over:
                sev: Literal["advisory", "warn"] = (
                    "warn" if over_w > safe_w * 0.15 or over_h > safe_h * 0.15
                    else "advisory")
                findings.append(CreativeFinding(
                    code="CREATIVE_CAPTION_OVERFLOW",
                    category="caption_overflow",
                    severity=sev,
                    revision=int(project.revision),
                    frame=int(clip.start_frame),
                    timestamp_sec=frame_to_sec(clip.start_frame, project),
                    frame_range=[int(clip.start_frame),
                                 int(clip.start_frame + clip.duration_frames)],
                    time_range_sec=_frame_range_sec(
                        project, clip.start_frame,
                        clip.start_frame + clip.duration_frames),
                    target_id=f"{track.id}/{clip.id}",
                    evidence=(
                        f"Caption {clip.id} max line width {metrics['max_line_width_px']}px "
                        f"vs safe width {safe_w}px, text height {metrics['text_height_px']}px "
                        f"vs safe height {safe_h}px ({lines_over} overflowing line(s))."
                    ),
                    measurements={
                        **metrics,
                        "safe_width_px": safe_w,
                        "safe_height_px": safe_h,
                        "overflow_width_px": int(over_w),
                        "overflow_height_px": int(over_h),
                        "lines_over_width": int(lines_over),
                    },
                    suggested_op=(
                        "Shorten text or split the caption; adjust style_id/line breaks "
                        "so measured lines fit the safe area."
                    ),
                ))
    return findings


def _normalize_caption_text(text: str) -> str:
    body = unicodedata.normalize("NFC", str(text or ""))
    return re.sub(r"\s+", " ", body).strip()


def _caption_style_identity(clip: Clip) -> str:
    style = getattr(clip, "text_style", None) or {}
    return json.dumps({
        "style_id": clip.style_id or "",
        "font_family": getattr(clip, "font_family", "") or "",
        "text_style": style,
        "transform": getattr(clip, "transform", None) or {},
        "template_role": getattr(clip, "template_role", "") or "",
        "template_instance_id": getattr(clip, "template_instance_id", "") or "",
    }, sort_keys=True, ensure_ascii=False, default=str)


def detect_caption_timing(project: Project) -> list[CreativeFinding]:
    """Advisory caption timing diagnostics (never blocks or edits).

    * same-track overlaps between enabled, non-empty text clips;
    * duplicate simultaneous identical captions across tracks (same language
      and style identity; different-language tracks and independently styled
      title layers are treated as intentional);
    * captions extending past the enabled video/overlay content boundary.

    Sweep-line over start-sorted clips: O(n log n) plus reported overlaps.
    """
    findings: list[CreativeFinding] = []
    # Folded crossfade transitions shrink the rendered clock; remap caption
    # windows with the same algorithm as remap_captions so diagnostics match
    # what the renderer actually burns.
    from vidcraft.render.transitions import applied_crossfade_transitions

    folds = sorted(
        (boundary, d)
        for _l, _r, d, boundary in applied_crossfade_transitions(project)
    )

    def _remap_clip(clip: Clip) -> Clip:
        if not folds:
            return clip
        start = int(clip.start_frame)
        end = start + int(clip.duration_frames)
        shift = 0
        for boundary, overlap in folds:
            edge = boundary - shift
            if start >= edge:
                start -= overlap
                end -= overlap
            elif end > edge:
                start = min(start, edge - overlap)
                end = max(edge, end - overlap)
            shift += overlap
        return clip.model_copy(update={
            "start_frame": start,
            "duration_frames": max(0, end - start),
        })

    text_tracks = [t for t in project.tracks if t.type == "text" and not t.muted]
    clips_by_track: list[tuple[Any, list[Clip]]] = []
    for track in text_tracks:
        clips = sorted(
            (_remap_clip(c) for c in track.clips
             if c.enabled and c.duration_frames > 0
             and (c.text or "").strip()),
            key=lambda c: (c.start_frame, c.id),
        )
        if clips:
            clips_by_track.append((track, clips))

    # 1) Same-track overlaps (sweep line; active clips pruned by end frame).
    for track, clips in clips_by_track:
        active: list[tuple[int, Clip]] = []
        for clip in clips:
            start = int(clip.start_frame)
            end = start + int(clip.duration_frames)
            active = [(ae, ac) for ae, ac in active if ae > start]
            for prev_end, prev in active:
                ov_start = start
                ov_end = min(prev_end, end)
                if ov_end <= ov_start:
                    continue
                overlap = ov_end - ov_start
                findings.append(CreativeFinding(
                    code="CREATIVE_CAPTION_OVERLAP",
                    category="caption_timing",
                    severity="advisory",
                    revision=int(project.revision),
                    frame=ov_start,
                    timestamp_sec=frame_to_sec(ov_start, project),
                    frame_range=[ov_start, ov_end],
                    time_range_sec=_frame_range_sec(project, ov_start, ov_end),
                    target_id=f"{track.id}/{prev.id}+{clip.id}",
                    evidence=(
                        f"Captions {prev.id} and {clip.id} overlap on track "
                        f"{track.id} for {overlap} frame(s) [{ov_start}, {ov_end})."
                    ),
                    measurements={
                        "reason": "same_track_overlap",
                        "clip_ids": [prev.id, clip.id],
                        "track_ids": [track.id],
                        "frame_range": [ov_start, ov_end],
                        "overlap_frames": overlap,
                        "suggested_correction": (
                            "Trim, move, or split one caption, or clear it "
                            "with set_text"
                        ),
                    },
                    suggested_op=(
                        f"Trim/move {clip.id} or {prev.id} so their frame ranges "
                        "do not overlap, or clear one with set_text."
                    ),
                ))
            active.append((end, clip))

    # 2) Duplicate simultaneous identical captions across tracks. Different
    # languages and different style identities (independent title layers /
    # intentional positioning) are not duplicates.
    groups: dict[tuple[str, str, str], list[tuple[Any, Clip]]] = {}
    for track, clips in clips_by_track:
        for clip in clips:
            norm = _normalize_caption_text(clip.text)
            if not norm:
                continue
            key = (norm, str(clip.lang or ""), _caption_style_identity(clip))
            groups.setdefault(key, []).append((track, clip))
    for (_norm, _lang, _style), rows in groups.items():
        if len(rows) < 2:
            continue
        rows.sort(key=lambda pair: (pair[1].start_frame, pair[1].track_id, pair[1].id))
        active_rows: list[tuple[int, Any, Clip]] = []
        for track, clip in rows:
            start = int(clip.start_frame)
            end = start + int(clip.duration_frames)
            active_rows = [(ae, at, ac) for ae, at, ac in active_rows if ae > start]
            for prev_end, prev_track, prev in active_rows:
                if prev_track.id == track.id:
                    continue  # same-track pair already reported above
                ov_start = start
                ov_end = min(prev_end, end)
                if ov_end <= ov_start:
                    continue
                overlap = ov_end - ov_start
                findings.append(CreativeFinding(
                    code="CREATIVE_CAPTION_DUPLICATE",
                    category="caption_timing",
                    severity="advisory",
                    revision=int(project.revision),
                    frame=ov_start,
                    timestamp_sec=frame_to_sec(ov_start, project),
                    frame_range=[ov_start, ov_end],
                    time_range_sec=_frame_range_sec(project, ov_start, ov_end),
                    target_id=f"{prev_track.id}/{prev.id}+{track.id}/{clip.id}",
                    evidence=(
                        f"Identical caption text is active simultaneously on "
                        f"{prev_track.id}/{prev.id} and {track.id}/{clip.id} "
                        f"for {overlap} frame(s) [{ov_start}, {ov_end})."
                    ),
                    measurements={
                        "reason": "duplicate_simultaneous_caption",
                        "clip_ids": [prev.id, clip.id],
                        "track_ids": [prev_track.id, track.id],
                        "frame_range": [ov_start, ov_end],
                        "overlap_frames": overlap,
                        "lang": _lang,
                        "suggested_correction": (
                            "Keep one caption or change one layer's text/lang/"
                            "style if both were intentional"
                        ),
                    },
                    suggested_op=(
                        "Clear one duplicate with set_text, or give the two "
                        "layers different text/lang/style if intentional."
                    ),
                ))
            active_rows.append((end, track, clip))

    # 3) Captions beyond the enabled visual (first video track + overlays)
    # content boundary. Extra video tracks are ignored by both v1 and v2
    # renderers, so they must not extend the visible range.
    visual_start: int | None = None
    visual_end: int | None = None
    base_video = next((t for t in project.tracks if t.type == "video"), None)
    visual_tracks = ([base_video] if base_video is not None else []) + [
        t for t in project.tracks if t.type == "overlay"
    ]
    for track in visual_tracks:
        if track.muted:
            continue
        for clip in track.clips:
            if not clip.enabled or clip.duration_frames <= 0:
                continue
            rclip = _remap_clip(clip)
            start = int(rclip.start_frame)
            end = start + int(rclip.duration_frames)
            visual_start = start if visual_start is None else min(visual_start, start)
            visual_end = end if visual_end is None else max(visual_end, end)
    if visual_start is not None and visual_end is not None:
        for track, clips in clips_by_track:
            for clip in clips:
                start = int(clip.start_frame)
                end = start + int(clip.duration_frames)
                sides: list[tuple[int, int, str, int, str]] = []
                if start < visual_start and end > visual_start:
                    # Out-of-bounds before visual start.
                    sides.append((
                        start, min(end, visual_start),
                        "caption_before_visual_start",
                        visual_start - start,
                        f"Move {clip.id} to start at frame {visual_start} or "
                        "add visual content before it.",
                    ))
                elif end <= visual_start:
                    sides.append((
                        start, end, "caption_before_visual_start",
                        end - start,
                        f"Move {clip.id} to start at frame {visual_start} or "
                        "add visual content before it.",
                    ))
                if end > visual_end and start < visual_end:
                    sides.append((
                        max(start, visual_end), end,
                        "caption_beyond_visual_boundary",
                        end - visual_end,
                        f"Trim {clip.id} to end by frame {visual_end} or extend "
                        "the visual track.",
                    ))
                elif start >= visual_end:
                    sides.append((
                        start, end, "caption_beyond_visual_boundary",
                        end - start,
                        f"Trim {clip.id} to end by frame {visual_end} or extend "
                        "the visual track.",
                    ))
                for ov_start, ov_end, reason, excess, suggested in sides:
                    if ov_end <= ov_start:
                        continue
                    findings.append(CreativeFinding(
                        code="CREATIVE_CAPTION_BOUNDARY",
                        category="caption_timing",
                        severity="advisory",
                        revision=int(project.revision),
                        frame=ov_start,
                        timestamp_sec=frame_to_sec(ov_start, project),
                        frame_range=[ov_start, ov_end],
                        time_range_sec=_frame_range_sec(project, ov_start, ov_end),
                        target_id=f"{track.id}/{clip.id}",
                        evidence=(
                            f"Caption {clip.id} on {track.id} spans [{start}, {end}) "
                            f"outside enabled visual content [{visual_start}, "
                            f"{visual_end}) by {excess} frame(s)."
                        ),
                        measurements={
                            "reason": reason,
                            "clip_ids": [clip.id],
                            "track_ids": [track.id],
                            "frame_range": [ov_start, ov_end],
                            "clip_range": [start, end],
                            "visual_range": [visual_start, visual_end],
                            "excess_frames": excess,
                            "suggested_correction": suggested,
                        },
                        suggested_op=suggested,
                    ))
    return findings


def detect_caption_contrast(
    project: Project,
    *,
    background_samples: list[dict[str, Any]] | None = None,
    default_foreground: tuple[int, int, int] = (255, 255, 255),
) -> list[CreativeFinding]:
    """Measure caption/background WCAG contrast from supplied samples only."""
    samples = [s for s in (background_samples or []) if isinstance(s, dict)]
    if not samples:
        return []
    findings: list[CreativeFinding] = []
    for track in project.tracks:
        if track.type != "text" or track.muted:
            continue
        for clip in sorted(track.clips, key=lambda c: (c.start_frame, c.id)):
            if not clip.enabled or not (clip.text or "").strip():
                continue
            start, end = int(clip.start_frame), int(clip.start_frame + clip.duration_frames)
            matched: list[tuple[int, list[float]]] = []
            for sample in samples:
                if sample.get("clip_id") and str(sample["clip_id"]) != clip.id:
                    continue
                rgb = sample.get("rgb") or sample.get("background_rgb")
                if not isinstance(rgb, (list, tuple)) or len(rgb) < 3:
                    continue
                frame = sample.get("frame")
                if frame is not None:
                    try:
                        fr = int(frame)
                    except (TypeError, ValueError):
                        continue
                    if not (start <= fr < end):
                        continue
                    matched.append((fr, [float(rgb[0]), float(rgb[1]), float(rgb[2])]))
                elif sample.get("clip_id"):
                    matched.append((start, [float(rgb[0]), float(rgb[1]), float(rgb[2])]))
            if not matched:
                continue
            fg = default_foreground
            ratios = [(fr, contrast_ratio(fg, rgb), rgb) for fr, rgb in matched]
            worst = min(ratios, key=lambda item: item[1])
            if worst[1] >= CAPTION_CONTRAST_MIN:
                continue
            sev: Literal["advisory", "warn"] = "warn" if worst[1] < CAPTION_CONTRAST_WARN else "advisory"
            frame_ref = int(worst[0])
            findings.append(CreativeFinding(
                code="CREATIVE_CAPTION_CONTRAST",
                category="caption_readability",
                severity=sev,
                revision=int(project.revision),
                frame=frame_ref,
                timestamp_sec=frame_to_sec(frame_ref, project),
                frame_range=[start, end],
                time_range_sec=_frame_range_sec(project, start, end),
                target_id=f"{track.id}/{clip.id}",
                evidence=(
                    f"Caption {clip.id} contrast ratio {worst[1]}:1 below "
                    f"{CAPTION_CONTRAST_MIN}:1 threshold at frame {frame_ref}."
                ),
                measurements={
                    "contrast_ratio": worst[1],
                    "foreground_rgb": list(fg),
                    "background_rgb": [round(v, 1) for v in worst[2]],
                    "sample_count": len(ratios),
                    "threshold_advisory": CAPTION_CONTRAST_MIN,
                    "threshold_warn": CAPTION_CONTRAST_WARN,
                    "min_ratio": min(r for _, r, _ in ratios),
                },
                suggested_op=(
                    "Add a scrim/backdrop or move the caption over a darker/lighter "
                    "region; review the sampled background."
                ),
            ))
    return findings


def _derived_element_boxes(
    project: Project,
    *,
    meta: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    boxes: list[dict[str, Any]] = []
    info_meta = meta or {}
    for track in project.tracks:
        if track.muted or track.type not in ("text", "overlay"):
            continue
        for clip in sorted(track.clips, key=lambda c: (c.start_frame, c.id)):
            if not clip.enabled:
                continue
            if track.type == "text":
                if not (clip.text or "").strip():
                    continue
                boxes.append({
                    "target_id": f"{track.id}/{clip.id}",
                    "kind": "text",
                    "clip_id": clip.id,
                    "frame_range": [int(clip.start_frame),
                                    int(clip.start_frame + clip.duration_frames)],
                    "bbox": _approx_text_bbox(clip, project),
                    "derived": True,
                })
            else:
                if not clip.asset_id:
                    continue
                info = info_meta.get(clip.asset_id, {}) if isinstance(info_meta, dict) else {}
                width = int(info.get("width") or 0)
                height = int(info.get("height") or 0)
                if width <= 0 or height <= 0:
                    continue
                tr = clip.transform or {}
                scale = float(tr.get("scale", 1.0) or 1.0)
                x = float(tr.get("x", 0.0) or 0.0)
                y = float(tr.get("y", 0.0) or 0.0)
                bw, bh = max(1, round(width * scale)), max(1, round(height * scale))
                boxes.append({
                    "target_id": f"{track.id}/{clip.id}",
                    "kind": "overlay",
                    "clip_id": clip.id,
                    "frame_range": [int(clip.start_frame),
                                    int(clip.start_frame + clip.duration_frames)],
                    "bbox": [int(round(x)), int(round(y)),
                             int(round(x + bw)), int(round(y + bh))],
                    "derived": True,
                })
    return boxes


def _normalize_boxes(
    raw_boxes: Any,
    project: Project,
    *,
    default_kind: str = "element",
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(raw_boxes, (list, tuple)):
        return out
    w, h = int(project.canvas.width), int(project.canvas.height)
    for idx, item in enumerate(raw_boxes[:500]):
        if not isinstance(item, dict):
            continue
        bbox = _clamp_bbox(item.get("bbox"))
        if bbox is None:
            # Accept detector boxes ({x,y,w,h}) either normalized 0..1 or pixels.
            try:
                x, y, bw, bh = (float(item.get("x", 0)), float(item.get("y", 0)),
                                float(item.get("w", 0)), float(item.get("h", 0)))
            except (TypeError, ValueError):
                continue
            if bw <= 0 or bh <= 0:
                continue
            if max(x, y, bw, bh) <= 1.0001:
                x, y, bw, bh = x * w, y * h, bw * w, bh * h
            bbox = [int(round(x)), int(round(y)),
                    int(round(x + bw)), int(round(y + bh))]
        frame_range = item.get("frame_range")
        if not isinstance(frame_range, (list, tuple)) or len(frame_range) != 2:
            frame = item.get("frame")
            if frame is not None:
                try:
                    fr = int(frame)
                    frame_range = [fr, fr + 1]
                except (TypeError, ValueError):
                    frame_range = [0, int(project.duration_frames())]
            else:
                frame_range = [0, max(1, int(project.duration_frames()))]
        target = str(item.get("target_id") or item.get("id") or
                     item.get("clip_id") or f"{default_kind}_{idx}")
        out.append({
            "target_id": target,
            "kind": str(item.get("kind") or default_kind),
            "clip_id": str(item.get("clip_id") or ""),
            "frame_range": [int(frame_range[0]), int(frame_range[1])],
            "bbox": bbox,
            "confidence": item.get("confidence"),
        })
    return out


def detect_safe_zone(
    project: Project,
    *,
    element_boxes: list[dict[str, Any]] | None = None,
    meta: dict[str, Any] | None = None,
    margins: dict[str, int] | None = None,
) -> list[CreativeFinding]:
    """Flag text/overlay boxes outside the project's title-safe area."""
    safe = safe_box_for(project, margins)
    boxes = _derived_element_boxes(project, meta=meta)
    boxes.extend(_normalize_boxes(element_boxes, project, default_kind="element"))
    findings: list[CreativeFinding] = []
    seen_targets: set[tuple[str, tuple[int, ...]]] = set()
    for box in boxes:
        bbox = box["bbox"]
        outside = safe_zone_outside(bbox, safe)
        if not outside["violates"]:
            continue
        key = (str(box["target_id"]), tuple(bbox))
        if key in seen_targets:
            continue
        seen_targets.add(key)
        start, end = box["frame_range"]
        sev: Literal["advisory", "warn"] = (
            "warn" if outside["outside_ratio"] >= SAFE_ZONE_WARN_RATIO
            else "advisory")
        findings.append(CreativeFinding(
            code="CREATIVE_SAFE_ZONE",
            category="safe_zone",
            severity=sev,
            revision=int(project.revision),
            frame=int(start),
            timestamp_sec=frame_to_sec(start, project),
            frame_range=[int(start), int(end)],
            time_range_sec=_frame_range_sec(project, start, end),
            target_id=str(box["target_id"]),
            evidence=(
                f"Element {box['target_id']} bbox {bbox} extends outside safe box "
                f"{list(safe)} by {outside['total_outside_px']}px "
                f"(outside_ratio={outside['outside_ratio']})."
            ),
            measurements={
                "bbox": list(bbox),
                "safe_box": list(safe),
                "canvas": [int(project.canvas.width), int(project.canvas.height)],
                **outside,
            },
            suggested_op=(
                "Move or scale the element inside the safe box with set_transform/"
                "motion_add, or reduce text to fit."
            ),
        ))
    return findings


def detect_face_obstruction(
    project: Project,
    *,
    face_boxes: list[dict[str, Any]] | None = None,
    element_boxes: list[dict[str, Any]] | None = None,
    meta: dict[str, Any] | None = None,
) -> list[CreativeFinding]:
    """Intersect supplied face boxes with text/overlay boxes.

    Box geometry only; never runs face detection or sends media anywhere. If
    no face boxes are supplied the detector returns no findings.
    """
    faces = _normalize_boxes(face_boxes, project, default_kind="face")
    if not faces:
        return []
    elements = _derived_element_boxes(project, meta=meta)
    elements.extend(_normalize_boxes(element_boxes, project, default_kind="element"))
    findings: list[CreativeFinding] = []
    for face in faces:
        fbbox = face["bbox"]
        farea = max(1, (fbbox[2] - fbbox[0]) * (fbbox[3] - fbbox[1]))
        f_start, f_end = face["frame_range"]
        for elem in elements:
            e_start, e_end = elem["frame_range"]
            overlap_start, overlap_end = max(f_start, e_start), min(f_end, e_end)
            if overlap_end <= overlap_start:
                continue
            iw, ih = _bbox_intersection(fbbox, elem["bbox"])
            if iw <= 0 or ih <= 0:
                continue
            ratio = round(float(iw * ih) / float(farea), 6)
            if ratio < FACE_OBSTRUCTION_ADVISORY_RATIO:
                continue
            sev: Literal["advisory", "warn"] = (
                "warn" if ratio >= FACE_OBSTRUCTION_WARN_RATIO else "advisory")
            findings.append(CreativeFinding(
                code="CREATIVE_FACE_OBSTRUCTION",
                category="face_obstruction",
                severity=sev,
                revision=int(project.revision),
                frame=int(overlap_start),
                timestamp_sec=frame_to_sec(overlap_start, project),
                frame_range=[int(overlap_start), int(overlap_end)],
                time_range_sec=_frame_range_sec(project, overlap_start, overlap_end),
                target_id=str(elem["target_id"]),
                evidence=(
                    f"Element {elem['target_id']} overlaps face box {face['target_id']} "
                    f"by {iw}x{ih}px ({ratio * 100:.1f}% of face area) at frame "
                    f"{overlap_start}."
                ),
                measurements={
                    "overlap_ratio": ratio,
                    "intersection_px": [int(iw), int(ih), int(iw * ih)],
                    "face_bbox": list(fbbox),
                    "element_bbox": list(elem["bbox"]),
                    "face_target": face["target_id"],
                },
                suggested_op=(
                    "Move the text/overlay away from the face box or shorten/"
                    "disable it over this frame range."
                ),
            ))
    return findings


def detect_shot_pacing(
    project: Project,
    *,
    max_shot_sec: float = SHOT_LONG_ADVISORY_SEC,
) -> list[CreativeFinding]:
    """Report per-shot pacing measurements on the first video track."""
    vtrack = next((t for t in project.tracks if t.type == "video" and not t.muted), None)
    if vtrack is None:
        return []
    clips = sorted([c for c in vtrack.clips if c.enabled and c.duration_frames > 0],
                   key=lambda c: (c.start_frame, c.id))
    if not clips:
        return []
    fps = _fps(project)
    findings: list[CreativeFinding] = []
    durations_sec = [round(float(Fraction(c.duration_frames) / fps), 6) for c in clips]
    mean_sec = round(sum(durations_sec) / len(durations_sec), 6)
    for clip, dur_sec in zip(clips, durations_sec, strict=True):
        if dur_sec < SHOT_FAST_ADVISORY_SEC:
            sev: Literal["advisory", "warn"] = (
                "warn" if dur_sec < SHOT_FAST_WARN_SEC else "advisory")
            findings.append(CreativeFinding(
                code="CREATIVE_SHORT_SHOT",
                category="shot_pacing",
                severity=sev,
                revision=int(project.revision),
                frame=int(clip.start_frame),
                timestamp_sec=frame_to_sec(clip.start_frame, project),
                frame_range=[int(clip.start_frame),
                             int(clip.start_frame + clip.duration_frames)],
                time_range_sec=_frame_range_sec(
                    project, clip.start_frame,
                    clip.start_frame + clip.duration_frames),
                target_id=f"{vtrack.id}/{clip.id}",
                evidence=(
                    f"Shot {clip.id} lasts {clip.duration_frames} frames "
                    f"({dur_sec:.3f}s), below the {SHOT_FAST_ADVISORY_SEC:.2f}s pacing review threshold."
                ),
                measurements={
                    "duration_frames": int(clip.duration_frames),
                    "duration_sec": dur_sec,
                    "mean_shot_sec": mean_sec,
                    "shot_count": len(clips),
                    "threshold_advisory_sec": SHOT_FAST_ADVISORY_SEC,
                    "threshold_warn_sec": SHOT_FAST_WARN_SEC,
                },
                suggested_op="Review whether the shot is intentionally brief; extend or merge if not.",
            ))
        elif dur_sec > max_shot_sec:
            findings.append(CreativeFinding(
                code="CREATIVE_LONG_SHOT",
                category="shot_pacing",
                severity="advisory",
                revision=int(project.revision),
                frame=int(clip.start_frame),
                timestamp_sec=frame_to_sec(clip.start_frame, project),
                frame_range=[int(clip.start_frame),
                             int(clip.start_frame + clip.duration_frames)],
                time_range_sec=_frame_range_sec(
                    project, clip.start_frame,
                    clip.start_frame + clip.duration_frames),
                target_id=f"{vtrack.id}/{clip.id}",
                evidence=(
                    f"Shot {clip.id} lasts {clip.duration_frames} frames "
                    f"({dur_sec:.3f}s), above the {max_shot_sec:.1f}s pacing review threshold."
                ),
                measurements={
                    "duration_frames": int(clip.duration_frames),
                    "duration_sec": dur_sec,
                    "mean_shot_sec": mean_sec,
                    "shot_count": len(clips),
                    "threshold_long_sec": max_shot_sec,
                },
                suggested_op="Review whether a beat/angle change would help; not an automatic cut.",
            ))
    return findings


def detect_transition_density(project: Project) -> list[CreativeFinding]:
    """Measure transitions per minute and transition coverage over timeline."""
    duration_frames = max(1, int(project.duration_frames()))
    fps = _fps(project)
    duration_min = max(1e-6, float(Fraction(duration_frames) / fps) / 60.0)
    transitions = [t for t in project.transitions if int(t.duration_frames) > 0]
    if not transitions:
        return []
    total_transition_frames = sum(int(t.duration_frames) for t in transitions)
    per_min = round(len(transitions) / duration_min, 3)
    coverage = round(float(total_transition_frames) / float(duration_frames), 6)
    if per_min <= TRANSITIONS_PER_MIN_ADVISORY and coverage <= TRANSITION_COVERAGE_ADVISORY:
        return []
    sev: Literal["advisory", "warn"] = (
        "warn" if per_min > TRANSITIONS_PER_MIN_WARN or coverage > TRANSITION_COVERAGE_WARN
        else "advisory")
    first_frame = 0
    try:
        _track, left = project.find_clip(transitions[0].left_clip_id)
        first_frame = int(left.start_frame + left.duration_frames -
                          int(transitions[0].duration_frames))
    except KeyError:
        first_frame = 0
    first_frame = max(0, min(duration_frames - 1, first_frame))
    return [CreativeFinding(
        code="CREATIVE_TRANSITION_DENSITY",
        category="transition_density",
        severity=sev,
        revision=int(project.revision),
        frame=first_frame,
        timestamp_sec=frame_to_sec(first_frame, project),
        frame_range=[0, duration_frames],
        time_range_sec=_frame_range_sec(project, 0, duration_frames),
        target_id="transitions",
        evidence=(
            f"{len(transitions)} transitions over {duration_frames} frames "
            f"({per_min}/min, coverage={coverage:.3f}); thresholds "
            f"{TRANSITIONS_PER_MIN_ADVISORY}/min and coverage {TRANSITION_COVERAGE_ADVISORY}."
        ),
        measurements={
            "transition_count": len(transitions),
            "duration_frames": duration_frames,
            "transitions_per_minute": per_min,
            "transition_coverage_ratio": coverage,
            "total_transition_frames": int(total_transition_frames),
            "thresholds": {
                "per_minute_advisory": TRANSITIONS_PER_MIN_ADVISORY,
                "per_minute_warn": TRANSITIONS_PER_MIN_WARN,
                "coverage_advisory": TRANSITION_COVERAGE_ADVISORY,
                "coverage_warn": TRANSITION_COVERAGE_WARN,
            },
        },
        suggested_op="Review whether every transition serves the cut; replace some with hard cuts if not.",
    )]


def detect_audio_clipping(
    project: Project,
    *,
    audio_metrics: dict[str, Any] | None = None,
) -> list[CreativeFinding]:
    """Report measured clipping/peak issues from supplied audio metrics."""
    metrics = dict(audio_metrics or {})
    clipped = int(metrics.get("clipped_samples") or 0)
    peak = metrics.get("peak_dbfs")
    true_peak = metrics.get("true_peak_dbtp")
    peaks: list[tuple[str, float]] = []
    for name, val in (("peak_dbfs", peak), ("true_peak_dbtp", true_peak)):
        if val is not None:
            try:
                peaks.append((name, float(val)))
            except (TypeError, ValueError):
                continue
    if clipped <= 0 and not peaks:
        return []
    worst_name, worst_peak = max(peaks, key=lambda pair: pair[1]) if peaks else ("peak_dbfs", -99.0)
    triggered = clipped > 0 or worst_peak >= AUDIO_CLIP_PEAK_ADVISORY_DB
    if not triggered:
        return []
    sev: Literal["advisory", "warn"] = (
        "warn" if clipped > 0 or worst_peak >= AUDIO_CLIP_PEAK_WARN_DB else "advisory")
    frame = int(metrics.get("frame") or 0)
    frame = max(0, min(max(0, int(project.duration_frames()) - 1), frame))
    return [CreativeFinding(
        code="CREATIVE_AUDIO_CLIPPING",
        category="audio_clipping",
        severity=sev,
        revision=int(project.revision),
        frame=frame,
        timestamp_sec=frame_to_sec(frame, project),
        frame_range=[frame, frame + 1],
        time_range_sec=_frame_range_sec(project, frame, frame + 1),
        target_id=str(metrics.get("target_id") or "audio_mix"),
        evidence=(
            f"Audio clipping measurement: clipped_samples={clipped}, "
            f"{worst_name}={round(worst_peak, 2)} dBFS."
        ),
        measurements={
            "clipped_samples": clipped,
            **{k: metrics.get(k) for k in ("peak_dbfs", "true_peak_dbtp",
                                            "rms_dbfs", "integrated_lufs")
               if metrics.get(k) is not None},
            "threshold_advisory_dbfs": AUDIO_CLIP_PEAK_ADVISORY_DB,
            "threshold_warn_dbfs": AUDIO_CLIP_PEAK_WARN_DB,
            "measurement_source": metrics.get("measurement_source", "supplied_audio_metrics"),
        },
        suggested_op="Reduce clip gain or enable loudness limiting before export.",
    )]


def detect_audio_balance(
    project: Project,
    *,
    audio_metrics: dict[str, Any] | None = None,
) -> list[CreativeFinding]:
    """Compare music bed vs speech/voice level (metrics or gain estimate)."""
    metrics = dict(audio_metrics or {})
    voice = metrics.get("voice_rms_dbfs", metrics.get("speech_rms_dbfs"))
    music = metrics.get("music_rms_dbfs", metrics.get("music_dbfs"))
    source = str(metrics.get("measurement_source") or "supplied_audio_metrics")
    if voice is None or music is None:
        # Deterministic fallback: compare mean clip gain_db on audio tracks.
        audio_tracks = [t for t in project.tracks
                        if t.type == "audio" and not t.muted and
                        any(c.enabled for c in t.clips)]
        if len(audio_tracks) < 2:
            return []
        duck = project.audio_duck or {}
        voice_tid = str(duck.get("voice_track") or audio_tracks[0].id)
        music_tids = set(str(x) for x in (duck.get("music_tracks") or []))
        if not music_tids:
            music_tids = {t.id for t in audio_tracks if t.id != voice_tid}

        def _avg_gain(track_id: str) -> float | None:
            tr = next((t for t in audio_tracks if t.id == track_id), None)
            if tr is None:
                return None
            gains = [float(c.gain_db) for c in tr.clips if c.enabled]
            return sum(gains) / len(gains) if gains else None

        voice_g = _avg_gain(voice_tid)
        music_vals = [g for tid in sorted(music_tids) if (g := _avg_gain(tid)) is not None]
        if voice_g is None or not music_vals:
            return []
        voice = voice_g
        music = max(music_vals)
        source = "clip_gain_db_estimate"
    try:
        voice_f, music_f = float(voice), float(music)
    except (TypeError, ValueError):
        return []
    diff = round(music_f - voice_f, 3)
    if abs(diff) <= AUDIO_BALANCE_ADVISORY_DB:
        return []
    sev: Literal["advisory", "warn"] = "warn" if abs(diff) > AUDIO_BALANCE_WARN_DB else "advisory"
    direction = "louder than" if diff > 0 else "quieter than"
    frame = int(metrics.get("frame") or 0)
    return [CreativeFinding(
        code="CREATIVE_AUDIO_BALANCE",
        category="audio_balance",
        severity=sev,
        revision=int(project.revision),
        frame=max(0, frame),
        timestamp_sec=frame_to_sec(max(0, frame), project),
        frame_range=[max(0, frame), max(1, frame) + 1],
        time_range_sec=_frame_range_sec(project, max(0, frame), max(1, frame) + 1),
        target_id="audio_bus",
        evidence=(
            f"Music level ({music_f:.2f} dB) is {abs(diff):.2f} dB {direction} "
            f"speech/voice level ({voice_f:.2f} dB); source={source}."
        ),
        measurements={
            "voice_dbfs": round(voice_f, 3),
            "music_dbfs": round(music_f, 3),
            "difference_db": diff,
            "threshold_advisory_db": AUDIO_BALANCE_ADVISORY_DB,
            "threshold_warn_db": AUDIO_BALANCE_WARN_DB,
            "measurement_source": source,
        },
        suggested_op=(
            "Adjust music clip gain_db / set_ducking preset so speech stays "
            "clearly above the music bed."
        ),
    )]


# ---------------------------------------------------------------------------
# Orchestration + unified reporting
# ---------------------------------------------------------------------------


def run_creative_qa(
    project: Project,
    *,
    meta: dict[str, Any] | None = None,
    background_samples: list[dict[str, Any]] | None = None,
    face_boxes: list[dict[str, Any]] | None = None,
    element_boxes: list[dict[str, Any]] | None = None,
    audio_metrics: dict[str, Any] | None = None,
) -> CreativeQAReport:
    """Run every deterministic Creative QA detector and return one report."""
    findings: list[CreativeFinding] = []
    findings.extend(detect_caption_overflow(project))
    findings.extend(detect_caption_contrast(project, background_samples=background_samples))
    findings.extend(detect_caption_timing(project))
    findings.extend(detect_safe_zone(project, element_boxes=element_boxes, meta=meta))
    findings.extend(detect_face_obstruction(project, face_boxes=face_boxes,
                                            element_boxes=element_boxes, meta=meta))
    findings.extend(detect_shot_pacing(project))
    findings.extend(detect_transition_density(project))
    findings.extend(detect_audio_clipping(project, audio_metrics=audio_metrics))
    findings.extend(detect_audio_balance(project, audio_metrics=audio_metrics))
    by_sev: dict[str, int] = {"advisory": 0, "warn": 0}
    by_cat: dict[str, int] = {}
    for finding in findings:
        by_sev[finding.severity] = by_sev.get(finding.severity, 0) + 1
        by_cat[finding.category] = by_cat.get(finding.category, 0) + 1
    return CreativeQAReport(
        project_id=project.project_id,
        revision=int(project.revision),
        fps_num=int(project.timebase.fps_num),
        fps_den=int(project.timebase.fps_den),
        duration_frames=int(project.duration_frames()),
        findings=findings,
        summary={
            "total": len(findings),
            "by_severity": by_sev,
            "by_category": dict(sorted(by_cat.items())),
            "blocking": 0,
            "technical_qa_separate": True,
        },
        thresholds={
            "caption_overflow_tolerance_px": CAPTION_OVERFLOW_TOLERANCE_PX,
            "caption_contrast_min": CAPTION_CONTRAST_MIN,
            "caption_contrast_warn": CAPTION_CONTRAST_WARN,
            "safe_zone_warn_ratio": SAFE_ZONE_WARN_RATIO,
            "face_obstruction_advisory_ratio": FACE_OBSTRUCTION_ADVISORY_RATIO,
            "face_obstruction_warn_ratio": FACE_OBSTRUCTION_WARN_RATIO,
            "shot_fast_advisory_sec": SHOT_FAST_ADVISORY_SEC,
            "shot_fast_warn_sec": SHOT_FAST_WARN_SEC,
            "shot_long_advisory_sec": SHOT_LONG_ADVISORY_SEC,
            "transitions_per_min_advisory": TRANSITIONS_PER_MIN_ADVISORY,
            "transitions_per_min_warn": TRANSITIONS_PER_MIN_WARN,
            "transition_coverage_advisory": TRANSITION_COVERAGE_ADVISORY,
            "transition_coverage_warn": TRANSITION_COVERAGE_WARN,
            "audio_clip_peak_advisory_dbfs": AUDIO_CLIP_PEAK_ADVISORY_DB,
            "audio_clip_peak_warn_dbfs": AUDIO_CLIP_PEAK_WARN_DB,
            "audio_balance_advisory_db": AUDIO_BALANCE_ADVISORY_DB,
            "audio_balance_warn_db": AUDIO_BALANCE_WARN_DB,
        },
        notes=[
            "Advisory measurements only; never blocks export, deletes media, or judges taste.",
            "Technical preflight/QA remains in render.qa and is reported separately.",
        ],
    )


def findings_as_evidence(
    report: CreativeQAReport | dict[str, Any],
    *,
    revision: int | None = None,
) -> list[dict[str, Any]]:
    """Convert Creative QA findings into existing inspect_evidence schema dicts.

    Severity mapping keeps technical gates separate: creative ``warn`` ->
    evidence ``warn``, creative ``advisory`` -> evidence ``info``; category is
    ``creative`` and confidence is fixed by deterministic measurement.
    """
    data = report.model_dump(mode="json") if isinstance(report, CreativeQAReport) else dict(report)
    rev = int(revision if revision is not None else data.get("revision", 0))
    out: list[dict[str, Any]] = []
    for item in data.get("findings", []) or []:
        if not isinstance(item, dict):
            continue
        sev = "warn" if item.get("severity") == "warn" else "info"
        out.append({
            "revision": rev,
            "frame_range": item.get("frame_range"),
            "time_range_sec": item.get("time_range_sec"),
            "target_id": item.get("target_id"),
            "category": "creative",
            "severity": sev,
            "evidence": f"{item.get('code', 'CREATIVE')}: {item.get('evidence', '')}",
            "suggested_op": item.get("suggested_op"),
            "confidence": 0.9 if sev == "warn" else 0.8,
            "needs_human_review": True,
        })
    return out


__all__ = [
    "CreativeFinding",
    "CreativeQAReport",
    "contrast_ratio",
    "detect_audio_balance",
    "detect_audio_clipping",
    "detect_caption_contrast",
    "detect_caption_overflow",
    "detect_caption_timing",
    "detect_face_obstruction",
    "detect_safe_zone",
    "detect_shot_pacing",
    "detect_transition_density",
    "findings_as_evidence",
    "frame_to_sec",
    "run_creative_qa",
    "safe_box_for",
    "safe_margins_for",
    "safe_zone_outside",
]

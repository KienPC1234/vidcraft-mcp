"""Creative automation for Flagship Workflows B and C (Phase P08).

Offline-first, deterministic planning layer that connects the existing
building blocks (media_scan beat grids, local/production-library metadata,
``set_ducking``, SFX catalogs, and editable timeline text/overlay ops) into
plans the caller applies through the normal ``timeline_patch`` transaction.

Design constraints:

* **Advisory and offline.** Matching, beat snapping, ducking envelopes, SFX
  suggestions and motion-graphic compilation are pure Python (Pillow/NumPy
  only where needed). No network fetch happens here; external asset
  suggestions always carry ``requires_approval=True`` and acquisition refuses
  unless the caller explicitly approves an ALLOWED candidate.
* **Originals and timing are sacred.** Compiled ops never use append/ripple
  semantics for graphics/SFX: every insert/text uses an explicit integer frame
  so unrelated clips never move.
* **Editable output.** Motion presets compile into standard timeline ops
  (``add_text``/``insert_clip``/``motion_add``/``set_transform``) and a
  deterministic Pillow/FFmpeg offline renderer. The VCM/Chromium path is
  represented as optional metadata only; it is never required.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import tempfile
from fractions import Fraction
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont
from pydantic import BaseModel, ConfigDict, Field, field_validator

from vidcraft.domain.errors import err
from vidcraft.domain.models import Project
from vidcraft.render.design_tokens import Color, resolve_font
from vidcraft.settings import Settings, is_path_allowed

MAX_LIBRARY_ITEMS = 200
MAX_ENVELOPE_POINTS = 10_000
DEFAULT_DUCK_PRESET: dict[str, Any] = {
    "threshold_db": -20.0,
    "ratio": 8.0,
    "attack_ms": 20.0,
    "release_ms": 400.0,
    "duck_gain_db": -12.0,
    "hold_ms": 0.0,
}

#: Public preset names (all have an offline Pillow/FFmpeg fallback).
MOTION_PRESETS: tuple[str, ...] = (
    "animated_title",
    "lower_third",
    "callout",
    "progress_bar",
    "kinetic_typography",
    "logo_animation",
    "animated_chart",
    "intro_outro",
)
PRESET_ALIASES: dict[str, str] = {
    "title": "animated_title",
    "lower-third": "lower_third",
    "progress": "progress_bar",
    "kinetic": "kinetic_typography",
    "logo": "logo_animation",
    "chart": "animated_chart",
    "intro": "intro_outro",
    "outro": "intro_outro",
}

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)


# ---------------------------------------------------------------------------
# Small shared helpers
# ---------------------------------------------------------------------------


def _tokens(text: Any) -> set[str]:
    return {m.group(0).casefold() for m in _TOKEN_RE.finditer(str(text or ""))}


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, default=str)


def _short_hash(value: Any, length: int = 10) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()[:length]


def _to_frame(seconds: float, fps_num: int, fps_den: int) -> int:
    """Exact rational seconds -> integer frame (one rounding at the boundary)."""
    if not math.isfinite(float(seconds)):
        return 0
    exact = Fraction(str(seconds)) * Fraction(int(fps_num), int(fps_den))
    return int(math.floor(exact + Fraction(1, 2)))


def _parse_rgb(value: str | tuple[int, int, int]) -> tuple[int, int, int]:
    if isinstance(value, tuple):
        return int(value[0]), int(value[1]), int(value[2])
    try:
        color = Color(hex=str(value))
    except Exception:
        return (16, 24, 40)
    return color.rgb()


def _rgba(value: str, alpha: int = 255) -> tuple[int, int, int, int]:
    rgb = _parse_rgb(value)
    return (rgb[0], rgb[1], rgb[2], max(0, min(255, int(alpha))))


def _ease_out(t: float) -> float:
    c = max(0.0, min(1.0, float(t)))
    return 1.0 - (1.0 - c) ** 3


def _ease_in_out(t: float) -> float:
    c = max(0.0, min(1.0, float(t)))
    return 4 * c * c * c if c < 0.5 else 1 - ((-2 * c + 2) ** 3) / 2


def _clamp01(x: float) -> float:
    return max(0.0, min(1.0, float(x)))


def _local_font(size: int, *, bold: bool = False) -> Any:
    """Deterministic system font with a Pillow default fallback."""
    size = max(6, int(size))
    for face in ("DejaVu Sans", "Liberation Sans", "Arial", "Noto Sans"):
        found = resolve_font(face)
        if found is None:
            continue
        candidate = found
        if bold:
            stem, suffix = found.stem, found.suffix
            for variant in ("Bold", "Black", "SemiBold"):
                for name in (f"{stem.split('-')[0]}-{variant}{suffix}",
                             f"{stem}{variant}{suffix}"):
                    sib = found.with_name(name)
                    if sib.is_file():
                        candidate = sib
                        break
                if candidate != found:
                    break
        try:
            return ImageFont.truetype(str(candidate), size=size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # older Pillow
        return ImageFont.load_default()


def _text_size(draw: ImageDraw.ImageDraw, text: str, font: Any) -> tuple[int, int]:
    bbox = draw.textbbox((0, 0), text, font=font)
    return int(max(1, bbox[2] - bbox[0])), int(max(1, bbox[3] - bbox[1]))


# ---------------------------------------------------------------------------
# Offline-first B-roll matching and rights/approval gate
# ---------------------------------------------------------------------------


def local_footage_library(settings: Settings, project_id: str) -> list[dict[str, Any]]:
    """Build a metadata-only library from a project's ingested visual assets."""
    from vidcraft.app.assets import _resolve_asset, get_assets_manifest

    manifest = get_assets_manifest(settings, project_id)
    out: list[dict[str, Any]] = []
    for aid, info in sorted(manifest.items()):
        if not isinstance(info, dict) or info.get("kind") not in ("video", "image"):
            continue
        path = _resolve_asset(settings, project_id, info)
        title = str(info.get("title") or info.get("original_name") or path.stem)
        raw_tags = info.get("tags") or info.get("labels") or []
        if isinstance(raw_tags, str):
            tags = [t.strip() for t in raw_tags.split(",") if t.strip()]
        elif isinstance(raw_tags, (list, tuple)):
            tags = [str(t).strip() for t in raw_tags if str(t).strip()]
        else:
            tags = []
        tags.extend(t for t in _tokens(title) if t not in tags)
        out.append({
            "asset_id": aid,
            "title": title,
            "tags": tags,
            "kind": info.get("kind", "video"),
            "source": "local",
            "external": False,
            "license_status": info.get("license_status", "ALLOWED"),
            "duration_sec": float(info.get("duration") or 0.0),
            "width": int(info.get("width") or 0),
            "height": int(info.get("height") or 0),
            "path": str(path) if path.exists() else "",
        })
        if len(out) >= MAX_LIBRARY_ITEMS:
            break
    return out


def production_library_metadata(
    settings: Settings | None = None,
    *,
    media_type: str = "video",
    asset_role: str = "",
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Metadata-only Production Library candidates (never downloads)."""
    from vidcraft.providers import production_library
    from vidcraft.providers.contracts import SearchRequest

    req = SearchRequest(query="", media_type=media_type,
                        asset_role=(asset_role or ""),  # type: ignore[arg-type]
                        provider="production_library", limit=max(1, min(int(limit), 50)))
    result = production_library.search(settings, req, "")  # type: ignore[arg-type]
    out: list[dict[str, Any]] = []
    for cand in result.candidates:
        c = cand.model_dump()
        out.append({
            "provider": c.get("provider", "production_library"),
            "provider_asset_id": c.get("provider_asset_id", ""),
            "asset_id": "",
            "title": c.get("title", ""),
            "tags": list((c.get("source_metadata") or {}).get("tags") or []),
            "kind": c.get("media_type", media_type),
            "source": "production_library",
            "external": True,
            "license_status": c.get("license_status", "UNKNOWN"),
            "license_id": c.get("license_id", ""),
            "license_url": c.get("license_url", ""),
            "creator": c.get("creator", ""),
            "page_url": c.get("page_url", ""),
            "duration_sec": float(c.get("duration_sec") or 0.0),
            "width": int(c.get("width") or 0),
            "height": int(c.get("height") or 0),
            "download_options": list(c.get("download_options") or []),
            "acquisition_eligible": bool(c.get("acquisition_eligible")),
        })
    return out


def _entry_external(entry: dict[str, Any]) -> bool:
    if "external" in entry:
        return bool(entry.get("external"))
    if entry.get("provider") or entry.get("provider_asset_id"):
        return True
    source = str(entry.get("source") or "local").lower()
    return source not in ("local", "workspace", "project")


def match_broll(
    query: str,
    library: list[dict[str, Any]] | None = None,
    *,
    settings: Settings | None = None,
    project_id: str = "",
    tags: list[str] | None = None,
    orientation: str = "",
    limit: int = 5,
    approved_external_ids: set[str] | list[str] | None = None,
) -> dict[str, Any]:
    """Rank local footage first, then external metadata suggestions.

    External results are *suggestions only*: ``requires_approval`` is True and
    ``eligible_for_timeline`` stays False until the caller passes the opaque
    provider key in ``approved_external_ids``. Nothing is downloaded here.
    """
    items = list(library or [])
    if not items and project_id and settings is not None:
        items = local_footage_library(settings, project_id)
    approved = {str(x) for x in (approved_external_ids or [])}
    query_tokens = _tokens(query) | {t.casefold() for t in (tags or []) if str(t).strip()}
    wanted_orientation = orientation.strip().lower()

    scored: list[tuple[float, int, str, dict[str, Any]]] = []
    for raw in items[:MAX_LIBRARY_ITEMS]:
        if not isinstance(raw, dict):
            continue
        entry = dict(raw)
        title = str(entry.get("title") or entry.get("asset_id") or "")
        raw_tags = entry.get("tags") or []
        if isinstance(raw_tags, str):
            tag_text = raw_tags
        else:
            tag_text = " ".join(str(t) for t in raw_tags)
        hay_tokens = _tokens(title) | _tokens(tag_text) | _tokens(entry.get("description", ""))
        overlap = (len(query_tokens & hay_tokens) / len(query_tokens)) if query_tokens else 0.0
        tag_overlap = (len(query_tokens & _tokens(tag_text)) / len(query_tokens)) if query_tokens else 0.0
        substring = 1.0 if (query.strip() and query.strip().casefold() in
                            f"{title} {tag_text}".casefold()) else 0.0
        width = int(entry.get("width") or 0)
        height = int(entry.get("height") or 0)
        orientation_ok = 1.0
        if wanted_orientation and width > 0 and height > 0:
            got = "landscape" if width > height else "portrait" if height > width else "square"
            orientation_ok = 1.0 if got == wanted_orientation else 0.0
        external = _entry_external(entry)
        local_boost = 0.0 if external else 0.35
        score = round(2.5 * overlap + 1.5 * tag_overlap + 1.0 * substring
                      + 0.5 * orientation_ok + local_boost, 6)
        if query_tokens and overlap == 0.0 and substring == 0.0:
            continue
        if query_tokens:
            score = max(score, 0.000001)
        entry["source"] = str(entry.get("source") or ("local" if not external else "external"))
        entry["external"] = external
        key = f"{entry.get('provider', '')}:{entry.get('provider_asset_id', '')}" if external else ""
        entry["approval_key"] = key
        entry["requires_approval"] = bool(external and key not in approved)
        entry["eligible_for_timeline"] = bool(not external or key in approved)
        entry["signals"] = {
            "token_overlap": round(overlap, 6),
            "tag_overlap": round(tag_overlap, 6),
            "substring": round(substring, 6),
            "orientation_match": round(orientation_ok, 6),
            "source_boost": round(local_boost, 6),
            "score": score,
        }
        scored.append((score, 1 if external else 0, str(entry.get("asset_id") or key), entry))

    scored.sort(key=lambda row: (-row[0], row[1], row[2]))
    matches = [row[3] for row in scored[:max(1, min(int(limit), 50))]]
    return {
        "query": str(query or ""),
        "source": "local_first",
        "matches": matches,
        "local_count": sum(1 for m in matches if not m["external"]),
        "external_count": sum(1 for m in matches if m["external"]),
        "warnings": [
            "External candidates are metadata suggestions only; approve/acquire them explicitly before timeline use."
        ] if any(m["external"] for m in matches) else [],
    }


def acquire_external_asset(
    settings: Settings,
    project_id: str,
    candidate: dict[str, Any],
    *,
    approved: bool = False,
    intended_use: str = "personal_noncommercial",
    allow_review_required: bool = False,
    preferred_width: int = 0,
    max_bytes: int = 0,
    secrets: Any = None,
) -> dict[str, Any]:
    """Strict approval + license gate around provider acquisition.

    Denied/unapproved/unknown/review-required candidates raise ``POLICY``
    before any resolve/fetch call. Only a caller-approved ALLOWED candidate is
    handed to the existing provider service (which still enforces allow-listed
    HTTPS hosts, checksum, quota and manifest provenance).
    """
    if not approved:
        raise err(
            "POLICY",
            "External asset requires explicit approval before any download",
            location={"project_id": project_id},
            details={"reason": "approval_required",
                     "provider": candidate.get("provider", ""),
                     "provider_asset_id": candidate.get("provider_asset_id", "")},
            suggestions=[{"action": "review candidate metadata and retry with approved=true"}],
        )
    if not candidate.get("provider") or not candidate.get("provider_asset_id"):
        raise err("SCHEMA", "External candidate needs provider and provider_asset_id",
                  location={"candidate": "provider/provider_asset_id"})
    if candidate.get("acquisition_eligible") is False:
        raise err("POLICY", "Candidate is not acquisition_eligible",
                  location={"provider_asset_id": candidate.get("provider_asset_id", "")},
                  details={"reason": "not_acquisition_eligible"})

    from vidcraft.providers import service as asset_service
    from vidcraft.providers.contracts import (
        AcquireRequest,
        AssetCandidate,
        LicensePolicy,
        provider_policy_error,
    )

    try:
        cand = AssetCandidate.model_validate(candidate)
    except Exception:
        cand = AssetCandidate(
            provider=str(candidate.get("provider")),
            provider_asset_id=str(candidate.get("provider_asset_id")),
            title=str(candidate.get("title", "")),
            media_type=str(candidate.get("media_type") or candidate.get("kind") or "video"),  # type: ignore[arg-type]
            asset_role=str(candidate.get("asset_role") or ""),  # type: ignore[arg-type]
            creator=str(candidate.get("creator", "")),
            page_url=str(candidate.get("page_url", "")),
            width=int(candidate.get("width") or 0),
            height=int(candidate.get("height") or 0),
            duration_sec=float(candidate.get("duration_sec") or 0.0),
            license_id=str(candidate.get("license_id", "")),
            license_url=str(candidate.get("license_url", "")),
            license_status=str(candidate.get("license_status") or "UNKNOWN"),  # type: ignore[arg-type]
            acquisition_eligible=bool(candidate.get("acquisition_eligible", False)),
            download_options=list(candidate.get("download_options") or []),
            source_metadata=dict(candidate.get("source_metadata") or {}),
        )
    policy = LicensePolicy(allowed_statuses={"ALLOWED"},
                           allow_review_required=bool(allow_review_required))
    decision = asset_service.approve(cand, policy)
    if not decision.get("approved"):
        raise provider_policy_error(
            f"Acquisition refused: {decision.get('reason', 'license_not_approved')}",
            provider=cand.provider,
            details={"license_status": decision.get("license_status", "UNKNOWN"),
                     "reason": decision.get("reason", "license_not_approved")},
        )
    record = asset_service.acquire(
        settings,
        AcquireRequest(
            project_id=project_id,
            provider=cand.provider,
            provider_asset_id=cand.provider_asset_id,
            intended_use=intended_use,
            allow_review_required=bool(allow_review_required),
            preferred_width=int(preferred_width or 0),
            max_bytes=int(max_bytes or 0),
        ),
        secrets=secrets,
    )
    data = record.model_dump()
    return {"approved": True, "license_decision": decision, "record": data,
            "asset_id": data.get("asset_id")}


# ---------------------------------------------------------------------------
# Beat-synchronized cut / transition alignment
# ---------------------------------------------------------------------------


def _beat_seconds_list(beats: Any) -> list[float]:
    out: list[float] = []
    if isinstance(beats, dict):
        beats = beats.get("beats", beats.get("times", []))
    if not isinstance(beats, (list, tuple)):
        return out
    for item in beats:
        try:
            if isinstance(item, dict):
                raw = item.get("t", item.get("time_sec", item.get("sec")))
            else:
                raw = item
            if raw is None:
                continue
            val = float(raw)
            if math.isfinite(val) and val >= 0:
                out.append(val)
        except (TypeError, ValueError):
            continue
    return sorted(set(round(v, 6) for v in out))


def beat_frames(beats: Any, fps_num: int, fps_den: int) -> list[int]:
    """Convert a beat grid (seconds or ``media_scan`` findings) to integer frames."""
    if isinstance(beats, dict) and isinstance(beats.get("beat_frames"), list):
        return sorted({int(b) for b in beats["beat_frames"] if int(b) >= 0})
    secs = _beat_seconds_list(beats)
    return sorted({_to_frame(t, fps_num, fps_den) for t in secs})


def snap_frame_to_beat(
    frame: int,
    beats: Any,
    fps_num: int = 30,
    fps_den: int = 1,
    *,
    mode: str = "nearest",
    max_shift_frames: int | None = None,
) -> dict[str, Any]:
    """Snap one cut frame to the nearest/before/after integer beat frame."""
    original = int(frame)
    if mode not in ("nearest", "before", "after"):
        raise err("SCHEMA", f"mode must be nearest|before|after, got {mode!r}",
                  location={"mode": mode})
    candidates = beat_frames(beats, fps_num, fps_den)
    if not candidates:
        return {"frame": original, "snapped": False, "shift_frames": 0,
                "beat_frame": None, "reason": "no_beats"}
    if mode == "before":
        eligible = [b for b in candidates if b <= original]
        pick = eligible[-1] if eligible else None
    elif mode == "after":
        eligible = [b for b in candidates if b >= original]
        pick = eligible[0] if eligible else None
    else:
        pick = min(candidates, key=lambda b: (abs(b - original), b))
    if pick is None:
        return {"frame": original, "snapped": False, "shift_frames": 0,
                "beat_frame": None, "reason": f"no_beat_{mode}"}
    shift = int(pick) - original
    if max_shift_frames is not None and abs(shift) > int(max_shift_frames):
        return {"frame": original, "snapped": False, "shift_frames": 0,
                "beat_frame": None, "candidate_frame": int(pick),
                "reason": "max_shift_exceeded"}
    return {"frame": int(pick), "snapped": shift != 0, "shift_frames": shift,
            "beat_frame": int(pick), "reason": "snapped" if shift != 0 else "on_beat"}


def align_cuts_to_beats(
    cuts: list[int],
    beats: Any,
    fps_num: int = 30,
    fps_den: int = 1,
    *,
    mode: str = "nearest",
    max_shift_frames: int | None = None,
    min_gap_frames: int = 1,
) -> dict[str, Any]:
    """Snap an ordered cut list to integer beat frames without reordering.

    Cut 0 stays 0 when present; each later cut is snapped and clamped to at
    least ``previous + min_gap_frames`` so a dense beat grid can never collapse
    a shot to zero/negative length.
    """
    if min_gap_frames < 1:
        raise err("SCHEMA", "min_gap_frames must be >= 1",
                  location={"min_gap_frames": min_gap_frames})
    original = [int(c) for c in cuts]
    if any(c < 0 for c in original):
        raise err("SCHEMA", "cut frames must be >= 0", location={"cuts": cuts})
    grid = beat_frames(beats, fps_num, fps_den)
    snapped: list[int] = []
    shifts: list[int] = []
    details: list[dict[str, Any]] = []
    prev = -10**9
    for idx, cut in enumerate(original):
        result: dict[str, Any]
        if cut == 0:
            result = {"frame": 0, "snapped": False, "shift_frames": 0,
                      "beat_frame": 0 if 0 in grid else None, "reason": "origin_preserved"}
        else:
            result = snap_frame_to_beat(cut, {"beat_frames": grid}, fps_num, fps_den,
                                        mode=mode, max_shift_frames=max_shift_frames)
        proposed = int(result.get("frame", cut) or 0)
        if idx > 0 and proposed < prev + min_gap_frames:
            proposed = prev + min_gap_frames
            result = {**result, "frame": proposed,
                      "shift_frames": proposed - cut,
                      "snapped": proposed != cut,
                      "reason": "min_gap_clamp"}
        if idx == 0 and proposed < 0:
            proposed = 0
        snapped.append(proposed)
        shifts.append(proposed - cut)
        details.append({**result, "original_frame": cut, "applied_frame": proposed})
        prev = proposed
    return {
        "cuts": snapped,
        "original_cuts": original,
        "shifts": shifts,
        "details": details,
        "beat_frames": grid,
        "fps_num": int(fps_num),
        "fps_den": int(fps_den),
        "changed": snapped != original,
    }


def plan_beat_sync_shots(
    total_frames: int,
    beats: Any,
    fps_num: int = 30,
    fps_den: int = 1,
    *,
    max_shot_frames: int = 90,
    min_shot_frames: int = 12,
    max_shift_frames: int | None = 8,
) -> dict[str, Any]:
    """Build beat-aligned shot boundaries covering ``total_frames``.

    If no beats are available, deterministic uniform cuts are returned with a
    warning rather than inventing a tempo.
    """
    total = int(total_frames)
    if total <= 0:
        raise err("SCHEMA", "total_frames must be > 0", location={"total_frames": total_frames})
    grid = beat_frames(beats, fps_num, fps_den)
    min_shot = max(1, int(min_shot_frames))
    max_shot = max(min_shot, int(max_shot_frames))
    warning = ""
    if grid:
        candidates = [b for b in grid if min_shot <= b < total - min_shot]
        cuts = [0]
        last = 0
        for b in candidates:
            if b - last < min_shot:
                continue
            if b - last > max_shot:
                cuts.append(last + max_shot)
            cuts.append(b)
            last = b
            if total - last < min_shot:
                break
        if cuts[-1] != 0 and total - cuts[-1] < min_shot:
            cuts.pop()
        if cuts[-1] != 0 and cuts[-1] >= total:
            cuts.pop()
        aligned = align_cuts_to_beats(cuts, {"beat_frames": grid}, fps_num, fps_den,
                                      mode="nearest", max_shift_frames=max_shift_frames,
                                      min_gap_frames=min_shot)
        boundaries = [c for c in aligned["cuts"] if 0 <= c < total]
        if not boundaries or boundaries[0] != 0:
            boundaries.insert(0, 0)
        if boundaries[-1] != total:
            boundaries.append(total)
    else:
        warning = "no beats detected; returned uniform shot boundaries"
        count = max(1, math.ceil(total / max_shot))
        step = max(1, total // count)
        boundaries = list(range(0, total, step))
        if boundaries[-1] != total:
            boundaries.append(total)
    # Collapse accidental duplicates while preserving order.
    cleaned: list[int] = []
    for b in boundaries:
        if not cleaned or b > cleaned[-1]:
            cleaned.append(b)
    if cleaned[-1] != total:
        cleaned.append(total)
    shots = [
        {"index": i, "start_frame": cleaned[i],
         "duration_frames": cleaned[i + 1] - cleaned[i]}
        for i in range(len(cleaned) - 1)
    ]
    out: dict[str, Any] = {
        "total_frames": total,
        "boundaries": cleaned,
        "shots": shots,
        "beat_frames": grid,
        "bpm": (beats.get("bpm") if isinstance(beats, dict) else None),
    }
    if warning:
        out["warnings"] = [warning]
    return out


# ---------------------------------------------------------------------------
# Speech-aware music ducking
# ---------------------------------------------------------------------------


def ducking_op(
    voice_track: str = "A1",
    music_tracks: list[str] | None = None,
    *,
    threshold_db: float = DEFAULT_DUCK_PRESET["threshold_db"],
    ratio: float = DEFAULT_DUCK_PRESET["ratio"],
    attack_ms: float = DEFAULT_DUCK_PRESET["attack_ms"],
    release_ms: float = DEFAULT_DUCK_PRESET["release_ms"],
) -> dict[str, Any]:
    """Existing ``set_ducking`` op shape (empty music_tracks clears policy)."""
    if not str(voice_track or "").strip():
        raise err("SCHEMA", "voice_track is required", location={"voice_track": voice_track})
    tracks = [str(t).strip() for t in (music_tracks or []) if str(t).strip()]
    return {
        "op": "set_ducking",
        "voice_track": str(voice_track).strip(),
        "music_tracks": tracks,
        "threshold_db": float(threshold_db),
        "ratio": float(ratio),
        "attack_ms": float(attack_ms),
        "release_ms": float(release_ms),
    }


def speech_ranges_from_transcript(
    transcript: dict[str, Any],
    fps_num: int = 30,
    fps_den: int = 1,
) -> list[tuple[float, float]]:
    """Extract non-overlapping speech windows in seconds from transcript cues."""
    raw = transcript.get("cues") if isinstance(transcript, dict) else None
    if not isinstance(raw, list):
        raw = transcript.get("segments") if isinstance(transcript, dict) else []
    spans: list[tuple[float, float]] = []
    for cue in raw or []:
        if not isinstance(cue, dict):
            continue
        try:
            if "start_ms" in cue and "end_ms" in cue:
                s, e = float(cue["start_ms"]) / 1000.0, float(cue["end_ms"]) / 1000.0
            elif "start" in cue and "end" in cue:
                s, e = float(cue["start"]), float(cue["end"])
            else:
                continue
        except (TypeError, ValueError):
            continue
        if e > s:
            spans.append((max(0.0, s), e))
    spans.sort()
    merged: list[tuple[float, float]] = []
    for s, e in spans:
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def speech_ranges_from_audio(
    settings: Settings,
    path: Path | str,
    *,
    threshold_db: float = -35.0,
    min_silence_sec: float = 0.25,
) -> list[tuple[float, float]]:
    """Invert classical silence detection into speech/activity ranges."""
    from vidcraft.media import audio_dsp

    data, sr = audio_dsp.decode_mono(settings, Path(path), sr=48000)
    duration = len(data) / float(sr)
    silences = audio_dsp.silence_ranges(data, sr, threshold_db=threshold_db,
                                        min_sec=min_silence_sec)
    out: list[tuple[float, float]] = []
    cursor = 0.0
    for sil in silences:
        start = max(0.0, min(duration, float(sil["start"])))
        end = max(start, min(duration, float(sil["end"])))
        if start - cursor > 0.02:
            out.append((round(cursor, 3), round(start, 3)))
        cursor = max(cursor, end)
    if duration - cursor > 0.02:
        out.append((round(cursor, 3), round(duration, 3)))
    return out


def ducking_envelope(
    speech_ranges_sec: list[tuple[float, float]] | list[list[float]],
    *,
    total_frames: int,
    fps_num: int = 30,
    fps_den: int = 1,
    attack_ms: float = DEFAULT_DUCK_PRESET["attack_ms"],
    release_ms: float = DEFAULT_DUCK_PRESET["release_ms"],
    duck_gain_db: float = DEFAULT_DUCK_PRESET["duck_gain_db"],
    hold_ms: float = DEFAULT_DUCK_PRESET["hold_ms"],
) -> dict[str, Any]:
    """Deterministic per-frame music gain envelope derived from speech spans.

    Attack ramps gain down (0 -> ``duck_gain_db``); release ramps it back to
    0 dB. Values are rounded to 3 decimals; no clock/random inputs exist.
    """
    frames = int(total_frames)
    if frames <= 0:
        raise err("SCHEMA", "total_frames must be > 0", location={"total_frames": total_frames})
    fps = Fraction(int(fps_num), max(int(fps_den), 1))
    attack_frames = max(1, _to_frame(max(0.0, attack_ms) / 1000.0, fps_num, fps_den))
    release_frames = max(1, _to_frame(max(0.0, release_ms) / 1000.0, fps_num, fps_den))
    hold_frames = max(0, _to_frame(max(0.0, hold_ms) / 1000.0, fps_num, fps_den))
    frame_spans: list[tuple[int, int]] = []
    for span in speech_ranges_sec or []:
        try:
            s_sec, e_sec = float(span[0]), float(span[1])
        except (TypeError, ValueError, IndexError):
            continue
        if e_sec <= s_sec:
            continue
        sf = max(0, min(frames - 1, _to_frame(s_sec, fps_num, fps_den)))
        ef = max(sf + 1, min(frames, _to_frame(e_sec, fps_num, fps_den)))
        frame_spans.append((sf, ef))
    frame_spans.sort()
    merged: list[tuple[int, int]] = []
    for sf, ef in frame_spans:
        if merged and sf <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], ef))
        else:
            merged.append((sf, ef))

    # Build target activity mask (with optional hold tail) then attack/release.
    raw_active = [False] * frames
    for sf, ef in merged:
        for f in range(sf, min(frames, ef + hold_frames)):
            raw_active[f] = True
    target = float(duck_gain_db) if duck_gain_db <= 0 else -abs(float(duck_gain_db))
    values: list[float] = [0.0] * frames
    current = 0.0
    for f in range(frames):
        if raw_active[f]:
            step = target / float(attack_frames) if attack_frames else target
            current = max(target, current + step)
        else:
            step = -target / float(release_frames) if release_frames else -target
            current = min(0.0, current + step)
        values[f] = round(current, 3)

    step = max(1, math.ceil(frames / MAX_ENVELOPE_POINTS))
    envelope = [{"frame": f, "gain_db": values[f]} for f in range(0, frames, step)]
    if envelope[-1]["frame"] != frames - 1:
        envelope.append({"frame": frames - 1, "gain_db": values[-1]})
    return {
        "total_frames": frames,
        "fps_num": int(fps_num),
        "fps_den": int(fps_den),
        "attack_frames": attack_frames,
        "release_frames": release_frames,
        "hold_frames": hold_frames,
        "duck_gain_db": round(target, 3),
        "speech_ranges_frames": [[s, e] for s, e in merged],
        "speech_ranges_sec": [[round(float(s), 3), round(float(e), 3)]
                              for s, e in (speech_ranges_sec or [])],
        "envelope": envelope,
        "step_frames": step,
        "fps": round(float(fps), 6),
    }


def gain_at_frame(envelope: dict[str, Any], frame: int) -> float:
    """Look up a deterministic envelope value (nearest preceding sample)."""
    points = envelope.get("envelope") or []
    if not points:
        return 0.0
    step = int(envelope.get("step_frames") or 1)
    idx = max(0, min(len(points) - 1, int(frame) // max(1, step)))
    # If frames are exact samples, use frame field.
    if any(isinstance(p, dict) and int(p.get("frame", -1)) == int(frame) for p in points):
        for p in points:
            if int(p.get("frame", -1)) == int(frame):
                return float(p.get("gain_db", 0.0))
    return float(points[idx].get("gain_db", 0.0))


def compile_ducking_plan(
    *,
    voice_track: str = "A1",
    music_tracks: list[str] | None = None,
    speech_ranges_sec: list[tuple[float, float]] | list[list[float]] | None = None,
    total_frames: int = 0,
    fps_num: int = 30,
    fps_den: int = 1,
    threshold_db: float = DEFAULT_DUCK_PRESET["threshold_db"],
    ratio: float = DEFAULT_DUCK_PRESET["ratio"],
    attack_ms: float = DEFAULT_DUCK_PRESET["attack_ms"],
    release_ms: float = DEFAULT_DUCK_PRESET["release_ms"],
    duck_gain_db: float = DEFAULT_DUCK_PRESET["duck_gain_db"],
) -> dict[str, Any]:
    """Emit the existing ``set_ducking`` op plus an advisory gain envelope."""
    op = ducking_op(voice_track, music_tracks, threshold_db=threshold_db,
                    ratio=ratio, attack_ms=attack_ms, release_ms=release_ms)
    out: dict[str, Any] = {
        "preset": "speech_music_duck",
        "op": op,
        "ops": [op],
        "threshold_db": float(threshold_db),
        "ratio": float(ratio),
        "attack_ms": float(attack_ms),
        "release_ms": float(release_ms),
        "duck_gain_db": float(duck_gain_db),
        "engine": "set_ducking",
    }
    if total_frames > 0:
        out["envelope"] = ducking_envelope(
            speech_ranges_sec or [], total_frames=total_frames,
            fps_num=fps_num, fps_den=fps_den, attack_ms=attack_ms,
            release_ms=release_ms, duck_gain_db=duck_gain_db,
        )
    return out


# ---------------------------------------------------------------------------
# SFX suggestion and placement
# ---------------------------------------------------------------------------

_SFX_EVENT_HINTS: dict[str, tuple[str, ...]] = {
    "transition": ("whoosh", "swoosh", "transition", "swish"),
    "cut": ("click", "pop", "tick", "cut"),
    "impact": ("impact", "hit", "boom", "thud", "punch"),
    "pop": ("pop", "click", "blip"),
    "click": ("click", "tick", "ui"),
    "notification": ("ding", "chime", "bell", "notify"),
    "whoosh": ("whoosh", "swoosh", "swish"),
    "success": ("chime", "ding", "success", "bright"),
}


def _normalize_sfx_events(events: Any) -> list[dict[str, Any]]:
    if isinstance(events, str):
        events = [{"label": events}]
    if isinstance(events, dict):
        events = [events]
    if not isinstance(events, (list, tuple)):
        return []
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(events[:64]):
        if isinstance(item, str):
            out.append({"index": idx, "label": item, "frame": 0})
        elif isinstance(item, dict):
            label = str(item.get("label") or item.get("type") or item.get("query") or "cut")
            frame = int(item.get("frame", item.get("at_frame", 0)) or 0)
            out.append({"index": idx, "label": label, "frame": max(0, frame),
                        "query": str(item.get("query") or ""),
                        "duration_frames": item.get("duration_frames")})
    return out


def suggest_sfx(
    events: Any,
    library: list[dict[str, Any]] | None = None,
    *,
    settings: Settings | None = None,
    project_id: str = "",
    limit: int = 6,
    approved_external_ids: set[str] | list[str] | None = None,
) -> dict[str, Any]:
    """Suggest local/production-library sound effects for cue events.

    Local ingested audio assets are ranked first. Production Library entries
    (e.g. the pinned CC0 clicker) stay suggestions with
    ``requires_approval=True`` until explicitly approved.
    """
    items = list(library or [])
    if not items:
        if settings is not None and project_id:
            from vidcraft.app.assets import get_assets_manifest

            manifest = get_assets_manifest(settings, project_id)
            for aid, info in sorted(manifest.items()):
                if not isinstance(info, dict) or info.get("kind") != "audio":
                    continue
                title = str(info.get("title") or info.get("original_name") or aid)
                raw_tags = info.get("tags") or info.get("labels") or []
                tags = ([str(t) for t in raw_tags] if isinstance(raw_tags, (list, tuple))
                        else [t.strip() for t in str(raw_tags).split(",") if t.strip()])
                items.append({
                    "asset_id": aid, "title": title, "tags": tags + list(_tokens(title)),
                    "kind": "audio", "source": "local", "external": False,
                    "duration_sec": float(info.get("duration") or 0.0),
                })
        items.extend(production_library_metadata(
            settings, media_type="audio", asset_role="sound_effect", limit=50))
    approved = {str(x) for x in (approved_external_ids or [])}
    normalized = _normalize_sfx_events(events)
    suggestions_by_event: list[dict[str, Any]] = []
    for event in normalized:
        label = event["label"].casefold()
        hints = set(_SFX_EVENT_HINTS.get(label, (label,)))
        hints |= _tokens(event.get("query") or label)
        scored: list[tuple[float, int, str, dict[str, Any]]] = []
        for raw in items[:MAX_LIBRARY_ITEMS]:
            if not isinstance(raw, dict):
                continue
            entry = dict(raw)
            if str(entry.get("kind") or "audio") not in ("audio", "sound_effect"):
                continue
            title = str(entry.get("title") or entry.get("asset_id") or "")
            raw_tags = entry.get("tags") or []
            tag_text = " ".join(str(t) for t in raw_tags) if isinstance(raw_tags, (list, tuple)) else str(raw_tags)
            hay = _tokens(title) | _tokens(tag_text)
            overlap = len(hints & hay) / max(1, len(hints))
            substring = 1.0 if any(h in f"{title} {tag_text}".casefold() for h in hints if h) else 0.0
            external = _entry_external(entry)
            score = round(3.0 * overlap + 1.0 * substring + (0.4 if not external else 0.0), 6)
            if score <= 0.05:
                continue
            key = f"{entry.get('provider', '')}:{entry.get('provider_asset_id', '')}" if external else ""
            entry["external"] = external
            entry["source"] = str(entry.get("source") or ("local" if not external else "external"))
            entry["approval_key"] = key
            entry["requires_approval"] = bool(external and key not in approved)
            entry["eligible_for_placement"] = bool(not external or key in approved)
            entry["signals"] = {"overlap": round(overlap, 6), "substring": round(substring, 6),
                                "score": score}
            scored.append((score, 1 if external else 0, str(entry.get("asset_id") or key), entry))
        scored.sort(key=lambda row: (-row[0], row[1], row[2]))
        picks = [row[3] for row in scored[:max(1, min(int(limit), 20))]]
        suggestions_by_event.append({**event, "suggestions": picks})
    return {
        "events": suggestions_by_event,
        "event_count": len(suggestions_by_event),
        "local_candidates": sum(1 for item in items if not _entry_external(item)),
        "warnings": [
            "External SFX suggestions require explicit approval/acquisition; nothing was downloaded."
        ],
    }


def plan_sfx_placement(
    events: Any,
    library: list[dict[str, Any]] | None = None,
    *,
    settings: Settings | None = None,
    project_id: str = "",
    track_id: str = "A2",
    existing_track_ids: list[str] | set[str] | None = None,
    duration_frames: int = 12,
    fps_num: int = 30,
    fps_den: int = 1,
    beats: Any = None,
    asset_overrides: dict[str, Any] | None = None,
    approved_external_ids: set[str] | list[str] | None = None,
) -> dict[str, Any]:
    """Compile SFX cue placement ops on an explicit track/frame.

    Every ``insert_clip`` uses explicit ``at_frame`` so no other clip moves.
    External or unapproved assets raise POLICY when selected via overrides and
    are never silently downloaded; top suggestions without approved local
    assets are reported in ``blocked`` instead of placed.
    """
    suggestions = suggest_sfx(events, library, settings=settings,
                              project_id=project_id, approved_external_ids=approved_external_ids)
    normalized = _normalize_sfx_events(events)
    overrides = asset_overrides or {}
    ops: list[dict[str, Any]] = []
    placed: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    track_ids = {str(t) for t in (existing_track_ids or [])}
    need_add_track = track_id not in track_ids
    snap_info: list[dict[str, Any]] = []

    for idx, event in enumerate(normalized):
        override = overrides.get(str(idx), overrides.get(str(event["label"])))
        chosen: dict[str, Any] | None = None
        if isinstance(override, dict):
            if _entry_external(override):
                key = f"{override.get('provider', '')}:{override.get('provider_asset_id', '')}"
                approved = {str(x) for x in (approved_external_ids or [])}
                if key not in approved:
                    raise err(
                        "POLICY",
                        "SFX placement blocked: external asset requires approval/acquire before use",
                        location={"event_index": idx, "track_id": track_id},
                        details={"reason": "approval_required", "approval_key": key},
                        suggestions=[{"action": "acquire_external_asset", "params": {"approved": True}}],
                    )
                raise err(
                    "POLICY",
                    "SFX placement requires an acquired local asset_id; external suggestions are never auto-used",
                    location={"event_index": idx, "track_id": track_id},
                    details={"reason": "external_not_ingested", "approval_key": key},
                )
            chosen = override
        elif isinstance(override, str):
            chosen = {"asset_id": override}
        else:
            event_bucket = suggestions["events"][idx]["suggestions"]
            local = next((s for s in event_bucket if s.get("asset_id") and not s["external"]), None)
            chosen = local
        if chosen is None or not chosen.get("asset_id"):
            blocked.append({"event_index": idx, "label": event["label"],
                            "frame": event["frame"], "reason": "no_approved_local_sfx"})
            continue
        at_frame = int(event["frame"])
        if beats is not None:
            snap = snap_frame_to_beat(at_frame, beats, fps_num, fps_den,
                                      mode="nearest", max_shift_frames=6)
            at_frame = int(snap["frame"])
            snap_info.append({"event_index": idx, **snap})
        dur = int(event.get("duration_frames") or chosen.get("duration_frames")
                  or duration_frames)
        dur = max(1, min(dur, 600))
        clip_id = f"sfx_{_short_hash([track_id, at_frame, chosen['asset_id'], idx], 8)}"
        if need_add_track:
            ops.append({"op": "add_track", "track_id": track_id, "type": "audio"})
            need_add_track = False
        ops.append({
            "op": "insert_clip", "track_id": track_id, "clip_id": clip_id,
            "asset_id": str(chosen["asset_id"]), "at_frame": at_frame,
            "duration_frames": dur, "src_in": 0,
        })
        placed.append({"event_index": idx, "label": event["label"],
                       "clip_id": clip_id, "asset_id": str(chosen["asset_id"]),
                       "at_frame": at_frame, "duration_frames": dur,
                       "snapped_to_beat": any(s["event_index"] == idx and s.get("snapped")
                                              for s in snap_info)})
    return {
        "ops": ops,
        "placed": placed,
        "blocked": blocked,
        "snap": snap_info,
        "track_id": track_id,
        "suggestions": suggestions,
        "timing_preserved": True,
    }


# ---------------------------------------------------------------------------
# Editable motion-graphics presets (offline-first)
# ---------------------------------------------------------------------------


class MotionPresetSpec(BaseModel):
    """Typed editable motion-graphics preset input."""

    model_config = ConfigDict(extra="forbid")

    preset: str
    start_frame: int = Field(default=0, ge=0)
    duration_frames: int = Field(default=60, ge=1, le=7200)
    title: str = Field(default="", max_length=280)
    subtitle: str = Field(default="", max_length=280)
    label: str = Field(default="", max_length=280)
    text: str = Field(default="", max_length=280)
    lang: str = Field(default="en", min_length=2, max_length=35)
    accent: str = "#4DA3FF"
    background: str = "#101828"
    progress: float = Field(default=0.5, ge=0.0, le=1.0)
    values: list[float] = Field(default_factory=list, max_length=24)
    logo_asset_id: str = Field(default="", max_length=128)
    logo_path: str = Field(default="", max_length=1024)
    track_id: str = Field(default="T1", min_length=1, max_length=64)
    overlay_track_id: str = Field(default="O1", min_length=1, max_length=64)
    x: float | None = None
    y: float | None = None
    clip_id_prefix: str = Field(default="", max_length=48)

    @field_validator("values")
    @classmethod
    def _finite_values(cls, values: list[float]) -> list[float]:
        if any(not math.isfinite(float(v)) for v in values):
            raise ValueError("chart values must be finite numbers")
        return [float(v) for v in values]

    @field_validator("accent", "background")
    @classmethod
    def _color_shape(cls, value: str) -> str:
        try:
            Color(hex=value)
        except Exception as exc:
            raise ValueError("color must be #RRGGBB or #RRGGBBAA") from exc
        return value


def _resolve_preset_name(preset: str) -> str:
    raw = str(preset or "").strip().lower().replace(" ", "_")
    name = PRESET_ALIASES.get(raw, raw)
    if name not in MOTION_PRESETS:
        raise err("SCHEMA", f"Unknown motion preset {preset!r}",
                  location={"preset": preset},
                  suggestions=[{"preset": name} for name in MOTION_PRESETS])
    return name


def _preset_spec_from(preset: str, params: dict[str, Any] | None,
                      overrides: dict[str, Any] | None = None) -> MotionPresetSpec:
    merged = {"preset": _resolve_preset_name(preset)}
    merged.update({k: v for k, v in (params or {}).items() if v is not None})
    merged.update({k: v for k, v in (overrides or {}).items() if v is not None})
    merged["preset"] = _resolve_preset_name(str(merged.get("preset") or preset))
    try:
        spec = MotionPresetSpec.model_validate(merged)
    except Exception as exc:
        raise err("SCHEMA", f"Invalid motion preset params: {str(exc)[:400]}",
                  location={"preset": preset}) from None
    if spec.preset != "logo_animation" and not (
            spec.title or spec.subtitle or spec.label or spec.text):
        raise err("SCHEMA", f"preset {spec.preset!r} needs non-empty title/text/label",
                  location={"preset": spec.preset})
    if spec.preset == "animated_chart" and len(spec.values) < 2:
        raise err("SCHEMA", "animated_chart needs at least two values",
                  location={"preset": spec.preset})
    return spec


def _chart_text(values: list[float]) -> str:
    blocks = "▁▂▃▄▅▆▇█"
    if not values:
        return "▁"
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1.0
    chars = []
    for v in values:
        idx = int(round((v - lo) / span * (len(blocks) - 1)))
        chars.append(blocks[max(0, min(len(blocks) - 1, idx))])
    return " ".join(chars)


def _progress_text(progress: float) -> str:
    p = _clamp01(progress)
    filled = int(round(p * 10))
    return f"{'█' * filled}{'░' * (10 - filled)} {int(round(p * 100))}%"


def _kinetic_words(text: str, duration_frames: int, fps_num: int, fps_den: int) -> list[dict[str, Any]]:
    text = str(text or "").strip()
    if not text:
        return []
    fps = Fraction(int(fps_num), max(int(fps_den), 1))
    total_ms = int(round(float(Fraction(duration_frames) / fps) * 1000)) if fps > 0 else 1000
    total_ms = max(1, total_ms)
    n = max(1, len(text))
    step = total_ms / float(n)
    return [
        {"text": ch, "start_ms": int(round(i * step)),
         "end_ms": max(int(round(i * step)) + 1, int(round((i + 1) * step)))}
        for i, ch in enumerate(text)
    ]


def compile_motion_preset(
    preset: str,
    params: dict[str, Any] | None = None,
    *,
    project: Project | None = None,
    canvas_width: int | None = None,
    canvas_height: int | None = None,
    fps_num: int | None = None,
    fps_den: int | None = None,
    existing_track_ids: list[str] | set[str] | None = None,
    prefer_vcm: bool = False,
) -> dict[str, Any]:
    """Compile one preset into editable standard timeline ops.

    Output is deterministic: deterministic clip ids, explicit ``at_frame`` /
    ``start_frame`` values, no append/ripple operations. Existing unrelated
    clips are never referenced by shift operations.
    """
    spec = _preset_spec_from(preset, params)
    width = int(canvas_width or (project.canvas.width if project else 1080))
    height = int(canvas_height or (project.canvas.height if project else 1920))
    fnum = int(fps_num or (project.timebase.fps_num if project else 30))
    fden = int(fps_den or (project.timebase.fps_den if project else 1))
    tracks = {str(t) for t in (existing_track_ids or [])}
    if project is not None and existing_track_ids is None:
        tracks = {t.id for t in project.tracks}

    digest = _short_hash({
        "preset": spec.preset, "params": spec.model_dump(mode="json"),
        "canvas": [width, height],
    }, 8)
    prefix = (spec.clip_id_prefix.strip() or f"preset_{spec.preset}_{digest}")
    text_clip_id = f"{prefix}_text"
    overlay_clip_id = f"{prefix}_overlay"
    start = int(spec.start_frame)
    dur = int(spec.duration_frames)
    fade_in = max(1, min(dur // 4, _to_frame(0.25, fnum, fden) or 1))
    fade_out = max(1, min(dur // 4, _to_frame(0.25, fnum, fden) or 1))
    if fade_in + fade_out >= dur:
        fade_in = max(1, dur // 4)
        fade_out = max(1, dur // 4)
    ops: list[dict[str, Any]] = []
    components: list[dict[str, Any]] = []
    text = spec.title or spec.text or spec.label
    style_id = "caption.lower_third" if spec.preset in (
        "lower_third", "callout", "progress_bar", "logo_animation") else "caption.punchy_vi"
    if spec.preset == "animated_chart":
        text = f"{text}\n{_chart_text(spec.values)}" if text else _chart_text(spec.values)
    elif spec.preset == "progress_bar":
        text = f"{text}\n{_progress_text(spec.progress)}" if text else _progress_text(spec.progress)
    elif spec.preset == "intro_outro":
        subtitle = spec.subtitle or spec.label
        text = f"{text}\n{subtitle}" if subtitle else text
    elif spec.preset == "lower_third":
        subtitle = spec.subtitle or spec.label
        text = f"{text}\n{subtitle}" if subtitle else text
    elif spec.preset == "callout":
        subtitle = spec.subtitle
        text = f"{text}\n{subtitle}" if subtitle else text
    elif spec.preset == "kinetic_typography":
        text = spec.title or spec.text or spec.label

    needs_overlay = spec.preset == "logo_animation" and bool(spec.logo_asset_id)
    if needs_overlay and spec.overlay_track_id not in tracks:
        ops.append({"op": "add_track", "track_id": spec.overlay_track_id, "type": "overlay"})
        tracks.add(spec.overlay_track_id)

    if needs_overlay:
        ops.append({
            "op": "insert_clip", "track_id": spec.overlay_track_id,
            "clip_id": overlay_clip_id, "asset_id": spec.logo_asset_id,
            "at_frame": start, "duration_frames": dur, "src_in": 0,
        })
        anchor_x = spec.x if spec.x is not None else round(width * 0.08, 2)
        anchor_y = spec.y if spec.y is not None else round(height * 0.08, 2)
        ops.append({
            "op": "set_transform", "clip_id": overlay_clip_id,
            "transform": {"mode": "fit", "x": anchor_x, "y": anchor_y,
                          "scale": 1.0},
        })
        ops.append({
            "op": "motion_add", "clip_id": overlay_clip_id, "property": "opacity",
            "mode": "replace",
            "keyframes": [
                {"frame": 0, "value": 0.0, "interp": "linear"},
                {"frame": fade_in, "value": 1.0, "interp": "linear"},
                {"frame": max(fade_in, dur - fade_out), "value": 1.0, "interp": "linear"},
                {"frame": dur, "value": 0.0, "interp": "linear"},
            ],
        })
        ops.append({
            "op": "motion_add", "clip_id": overlay_clip_id, "property": "scale",
            "mode": "replace",
            "keyframes": [
                {"frame": 0, "value": 0.85, "interp": "smooth"},
                {"frame": fade_in, "value": 1.0, "interp": "linear"},
            ],
        })
        components.append({
            "component_id": overlay_clip_id, "role": "logo", "kind": "overlay",
            "clip_id": overlay_clip_id, "track_id": spec.overlay_track_id,
            "editable_fields": ["asset_id", "start_frame", "duration_frames", "transform", "motion"],
        })

    text_clip_id = overlay_clip_id if (spec.preset == "logo_animation" and not needs_overlay) else text_clip_id
    if text.strip():
        add_text: dict[str, Any] = {
            "op": "add_text", "track_id": spec.track_id, "clip_id": text_clip_id,
            "text": text, "start_frame": start, "duration_frames": dur,
            "style_id": style_id, "lang": spec.lang,
        }
        ops.append(add_text)
        if spec.preset == "kinetic_typography":
            words = _kinetic_words(text, dur, fnum, fden)
            if words:
                ops.append({"op": "caption_words", "clip_id": text_clip_id,
                            "words": words, "mode": "replace"})
        opacity_keys = [
            {"frame": 0, "value": 0.0, "interp": "linear"},
            {"frame": fade_in, "value": 1.0, "interp": "linear"},
        ]
        if dur - fade_out > fade_in:
            opacity_keys.append({"frame": dur - fade_out, "value": 1.0, "interp": "linear"})
        opacity_keys.append({"frame": dur, "value": 0.0, "interp": "linear"})
        ops.append({"op": "motion_add", "clip_id": text_clip_id,
                    "property": "opacity", "mode": "replace", "keyframes": opacity_keys})
        if spec.preset in ("animated_title", "intro_outro", "callout", "lower_third"):
            ops.append({
                "op": "motion_add", "clip_id": text_clip_id, "property": "scale",
                "mode": "replace",
                "keyframes": [
                    {"frame": 0, "value": 0.92, "interp": "smooth"},
                    {"frame": fade_in, "value": 1.0, "interp": "linear"},
                ],
            })
        components.append({
            "component_id": text_clip_id, "role": "text", "kind": "text",
            "clip_id": text_clip_id, "track_id": spec.track_id,
            "editable_fields": ["text", "start_frame", "duration_frames", "style_id", "motion"],
        })

    if not ops:
        raise err("SCHEMA", "preset produced no editable components",
                  location={"preset": spec.preset})
    compilation = {
        "preset": spec.preset,
        "preset_id": f"{spec.preset}_{digest}",
        "clip_id_prefix": prefix,
        "spec": spec.model_dump(mode="json"),
        "ops": ops,
        "components": components,
        "timeline_patch": {
            "ops": ops,
            "note": "Apply via timeline_patch dry_run first; all placements use explicit frame anchors.",
        },
        "canvas": {"width": width, "height": height},
        "timebase": {"fps_num": fnum, "fps_den": fden},
        "offline_fallback": {
            "engine": "pillow+ffmpeg",
            "requires_chromium": False,
            "render_fields": ["text", "title", "subtitle", "label", "accent",
                              "background", "progress", "values", "logo_path"],
        },
        "vcm_enhancement": {
            "optional": True,
            "requested": bool(prefer_vcm),
            "module_id": f"org.vidcraft.preset.{spec.preset}",
            "note": "Offline Pillow/FFmpeg output is authoritative; VCM is optional.",
        },
        "editable": True,
        "timing_policy": "explicit_frames_no_auto_shift",
    }
    return compilation


# ---- Pillow offline preset frame renderer ---------------------------------


def _draw_wrapped(draw: ImageDraw.ImageDraw, text: str, xy: tuple[int, int],
                  font: Any, fill: tuple[int, int, int, int], max_width: int,
                  line_gap: int = 8) -> int:
    words = str(text).split()
    lines: list[str] = []
    cur = ""
    for word in words:
        trial = f"{cur} {word}".strip()
        tw, _ = _text_size(draw, trial, font)
        if tw <= max_width or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    x, y = xy
    for line in lines:
        draw.text((x, y), line, font=font, fill=fill)
        _, th = _text_size(draw, line, font)
        y += th + line_gap
    return y


def render_preset_frame(
    preset: str,
    frame: int = 0,
    *,
    width: int = 640,
    height: int = 360,
    duration_frames: int = 60,
    fps_num: int = 30,
    fps_den: int = 1,
    params: dict[str, Any] | None = None,
    **kwargs: Any,
) -> Image.Image:
    """Render one preset frame with deterministic Pillow only (no Chromium).

    Pure function of the integer frame and params; same inputs produce
    byte-identical PNG output.
    """
    spec = _preset_spec_from(preset, params, kwargs)
    width = max(16, int(width))
    height = max(16, int(height))
    dur = max(1, int(duration_frames or spec.duration_frames))
    local = max(0, min(dur, int(frame)))
    prog = _clamp01(local / float(max(1, dur - 1))) if dur > 1 else 1.0
    bg = _rgba(spec.background)
    accent = _rgba(spec.accent)
    white = (248, 250, 252, 255)
    muted = (203, 213, 225, 255)
    img = Image.new("RGBA", (width, height), bg)
    draw = ImageDraw.Draw(img)
    title_font = _local_font(max(18, int(height * 0.11)), bold=True)
    body_font = _local_font(max(12, int(height * 0.05)), bold=False)
    small_font = _local_font(max(11, int(height * 0.04)), bold=True)
    margin = max(12, int(min(width, height) * 0.07))

    if spec.preset == "animated_title":
        eased = _ease_out(prog * 1.8)
        alpha = int(255 * _clamp01(prog * 2.2))
        title = spec.title or spec.text or spec.label
        tw, th = _text_size(draw, title, title_font)
        y = int(height * 0.40 + (1 - eased) * height * 0.08)
        # alpha-composite text layer for clean fade
        layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer)
        ld.text(((width - tw) // 2, y), title, font=title_font,
                fill=(white[0], white[1], white[2], alpha))
        bar_w = int(max(24, width * 0.30) * eased)
        ld.rectangle([(width - bar_w) // 2, y + th + 12,
                      (width + bar_w) // 2, y + th + 12 + max(4, height // 90)],
                     fill=(accent[0], accent[1], accent[2], alpha))
        if spec.subtitle:
            stw, _ = _text_size(draw, spec.subtitle, body_font)
            ld.text(((width - stw) // 2, y + th + 28), spec.subtitle, font=body_font,
                    fill=(muted[0], muted[1], muted[2], alpha))
        return Image.alpha_composite(img, layer)

    if spec.preset == "lower_third":
        eased = _ease_out(_clamp01(prog * 2.0))
        panel_w = int(width * 0.62)
        panel_h = int(height * 0.24)
        x = int(-panel_w + (panel_w + margin) * eased)
        if local > dur - max(1, dur // 6):
            x -= int((local - (dur - max(1, dur // 6))) / max(1, dur // 6) * (panel_w + margin))
        y = height - margin - panel_h
        draw.rounded_rectangle([x, y, x + panel_w, y + panel_h], radius=10,
                               fill=(15, 23, 42, 224))
        draw.rectangle([x, y, x + max(6, width // 120), y + panel_h], fill=accent)
        title = spec.title or spec.text or spec.label
        draw.text((x + 24, y + 12), title, font=title_font, fill=white)
        if spec.subtitle:
            draw.text((x + 24, y + panel_h - int(height * 0.08)),
                      spec.subtitle, font=body_font, fill=muted)
        return img

    if spec.preset == "callout":
        eased = _ease_out(_clamp01(prog * 2.5))
        card_w = int(width * 0.46)
        card_h = int(height * 0.24)
        cx = int(spec.x if spec.x is not None else width * 0.62)
        cy = int(spec.y if spec.y is not None else height * 0.34)
        cx = max(margin, min(width - card_w - margin, cx))
        cy = max(margin, min(height - card_h - margin, cy))
        layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer)
        a = int(255 * eased)
        ld.rounded_rectangle([cx, cy, cx + card_w, cy + card_h], radius=14,
                             fill=(15, 23, 42, int(a * 0.9)),
                             outline=(accent[0], accent[1], accent[2], a), width=3)
        label = spec.label or spec.title or spec.text
        ld.text((cx + 18, cy + 14), label, font=body_font,
                fill=(white[0], white[1], white[2], a))
        if spec.subtitle:
            ld.text((cx + 18, cy + card_h // 2), spec.subtitle, font=body_font,
                    fill=(muted[0], muted[1], muted[2], a))
        # pointer triangle
        px = cx - 18
        py = cy + card_h // 2
        ld.polygon([(px, py), (cx, py - 12), (cx, py + 12)],
                   fill=(accent[0], accent[1], accent[2], a))
        return Image.alpha_composite(img, layer)

    if spec.preset == "progress_bar":
        label = spec.title or spec.text or spec.label
        draw.text((margin, margin), label, font=title_font, fill=white)
        bar_y = int(height * 0.52)
        bar_h = max(18, height // 10)
        bar_x0, bar_x1 = margin, width - margin
        draw.rounded_rectangle([bar_x0, bar_y, bar_x1, bar_y + bar_h],
                               radius=bar_h // 2, fill=(30, 41, 59, 255))
        fill_w = int((bar_x1 - bar_x0) * _clamp01(spec.progress) * _ease_out(prog * 1.6))
        if fill_w > 2:
            draw.rounded_rectangle([bar_x0, bar_y, bar_x0 + fill_w, bar_y + bar_h],
                                   radius=bar_h // 2, fill=accent)
        pct = f"{int(round(_clamp01(spec.progress) * _ease_out(prog * 1.6) * 100))}%"
        pw, _ = _text_size(draw, pct, body_font)
        draw.text((width - margin - pw, bar_y + bar_h + 12), pct, font=body_font, fill=muted)
        if spec.subtitle:
            draw.text((margin, bar_y + bar_h + 12), spec.subtitle, font=body_font, fill=muted)
        return img

    if spec.preset == "kinetic_typography":
        from vidcraft.render.motion_graphics import KineticTitleSpec, kinetic_char_state

        title = spec.title or spec.text or spec.label
        kspec = KineticTitleSpec(text=title, preset="slide_up", duration_frames=dur,
                                 lang=spec.lang)
        states = kinetic_char_state(kspec, min(local, dur))
        widths: list[float] = []
        for ch in title:
            cw, _ = _text_size(draw, ch, title_font)
            widths.append(cw * 0.92 if ch != " " else max(8, width // 60))
        total_w = sum(widths)
        pen_x: float = (width - total_w) / 2.0
        baseline: float = height * 0.45
        for st, char_w in zip(states, widths, strict=True):
            if st.opacity > 0.01:
                fill = (white[0], white[1], white[2], int(255 * st.opacity))
                glyph_layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
                ld = ImageDraw.Draw(glyph_layer)
                ld.text((pen_x, baseline + st.y_px - _text_size(draw, st.char, title_font)[1] / 2),
                        st.char, font=title_font, fill=fill)
                img = Image.alpha_composite(img, glyph_layer)
                draw = ImageDraw.Draw(img)
            pen_x += char_w
        bar_w = int(width * 0.22 * _ease_out(prog * 1.4))
        draw.rectangle([(width - bar_w) // 2, int(height * 0.64),
                        (width + bar_w) // 2, int(height * 0.64) + 5], fill=accent)
        return img

    if spec.preset == "logo_animation":
        eased = _ease_out(_clamp01(prog * 2.0))
        badge = int(min(width, height) * 0.34)
        cx, cy = width // 2, int(height * 0.42)
        layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer)
        a = int(255 * _clamp01(prog * 2.2))
        scale = 0.6 + 0.4 * eased
        size = max(8, int(badge * scale))
        if spec.logo_path and Path(spec.logo_path).is_file():
            try:
                with Image.open(spec.logo_path) as logo:
                    logo_rgba = logo.convert("RGBA")
                    logo_rgba.thumbnail((size, size), Image.Resampling.LANCZOS)
                    if a < 255:
                        alpha_band = logo_rgba.getchannel("A").point(
                            lambda p, aa=a: p * aa // 255)
                        logo_rgba.putalpha(alpha_band)
                    layer.alpha_composite(logo_rgba,
                                          (cx - logo_rgba.width // 2, cy - logo_rgba.height // 2))
            except OSError:
                pass
        else:
            ld.rounded_rectangle([cx - size // 2, cy - size // 2,
                                  cx + size // 2, cy + size // 2],
                                 radius=size // 5,
                                 fill=(accent[0], accent[1], accent[2], a))
            initials = (spec.label or spec.title or "V")[:2].upper()
            iw, ih = _text_size(draw, initials, title_font)
            ld.text((cx - iw // 2, cy - ih // 2), initials, font=title_font,
                    fill=(white[0], white[1], white[2], a))
        title = spec.title or spec.label
        if title:
            tw, _ = _text_size(draw, title, body_font)
            ld.text(((width - tw) // 2, cy + size // 2 + 18), title, font=body_font,
                    fill=(white[0], white[1], white[2], a))
        return Image.alpha_composite(img, layer)

    if spec.preset == "animated_chart":
        eased = _ease_out(prog * 1.6)
        title = spec.title or spec.text or spec.label
        if title:
            draw.text((margin, margin), title, font=body_font, fill=white)
        values = spec.values or [0.0, 1.0]
        max_v = max(abs(v) for v in values) or 1.0
        chart_x0, chart_x1 = margin, width - margin
        chart_y0, chart_y1 = int(height * 0.26), height - margin
        draw.line([(chart_x0, chart_y1), (chart_x1, chart_y1)], fill=(71, 85, 105, 255), width=2)
        n = len(values)
        slot = (chart_x1 - chart_x0) / max(1, n)
        bar_w = max(4, int(slot * 0.56))
        for i, val in enumerate(values):
            h = int((chart_y1 - chart_y0) * (abs(val) / max_v) * eased)
            bx = int(chart_x0 + i * slot + (slot - bar_w) / 2)
            top = chart_y1 - h
            color = accent if i % 2 == 0 else _rgba("#38BDF8")
            draw.rounded_rectangle([bx, top, bx + bar_w, chart_y1], radius=4, fill=color)
            label = f"{val:g}"
            lw, _ = _text_size(draw, label, small_font)
            draw.text((bx + (bar_w - lw) // 2, chart_y1 + 6), label,
                      font=small_font, fill=muted)
        return img

    # intro_outro: full-frame slate with fade in/out
    fade_alpha = 1.0
    if dur > 1:
        t_in = _clamp01(local / max(1.0, dur * 0.18))
        t_out = _clamp01((dur - 1 - local) / max(1.0, dur * 0.18))
        fade_alpha = _ease_out(min(t_in, t_out))
    slate_layer = Image.new("RGBA", img.size, (bg[0], bg[1], bg[2], 0))
    ld = ImageDraw.Draw(slate_layer)
    a = int(255 * fade_alpha)
    title = spec.title or spec.text or spec.label
    lines = title.split("\n")
    tw, th = _text_size(draw, lines[0], title_font)
    y = height // 2 - th
    ld.text(((width - tw) // 2, y), lines[0], font=title_font,
            fill=(white[0], white[1], white[2], a))
    bar_w = int(width * 0.26)
    ld.rectangle([(width - bar_w) // 2, y + th + 14,
                  (width + bar_w) // 2, y + th + 14 + 6], fill=accent[:3] + (a,))
    if spec.subtitle or spec.label:
        sub = spec.subtitle or spec.label
        sw, _ = _text_size(draw, sub, body_font)
        ld.text(((width - sw) // 2, y + th + 36), sub, font=body_font,
                fill=(muted[0], muted[1], muted[2], a))
    return Image.alpha_composite(img, slate_layer)


def render_preset_offline(
    settings: Settings,
    preset: str,
    out_path: Path | str,
    *,
    width: int = 640,
    height: int = 360,
    fps_num: int = 30,
    fps_den: int = 1,
    duration_frames: int = 60,
    frame_count: int | None = None,
    params: dict[str, Any] | None = None,
    prefer_vcm: bool = False,
    on_proc: Any = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Render a preset to MP4 through Pillow frames + FFmpeg (no Chromium).

    Frames are composed deterministically with Pillow and encoded through the
    pinned FFmpeg backend template (``encode_opaque_png_sequence``); temporary
    frame directories are always removed, and publication uses an atomic
    sibling rename so cancellation/failure leaves no partial output.
    """
    from vidcraft.render import ffmpeg_backend

    out = Path(out_path).expanduser()
    if not is_path_allowed(settings, out):
        raise err("POLICY", "Preset output path is outside approved roots",
                  location={"out_path": str(out_path)})
    out = out.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    spec = _preset_spec_from(preset, params, kwargs)
    count = int(frame_count if frame_count is not None else (duration_frames or spec.duration_frames))
    count = max(1, min(count, 1800))
    spec = spec.model_copy(update={"duration_frames": count, "start_frame": 0})
    width = max(16, int(width))
    height = max(16, int(height))
    if width > 4096 or height > 4096:
        raise err("SCHEMA", "preset canvas exceeds 4096 max dimension",
                  location={"width": width, "height": height})

    with tempfile.TemporaryDirectory(prefix="vidcraft-preset-render-") as tmp:
        frames_dir = Path(tmp)
        for idx in range(count):
            img = render_preset_frame(
                spec.preset, idx, width=width, height=height,
                duration_frames=count, fps_num=fps_num, fps_den=fps_den,
                params=spec.model_dump(mode="json"),
            )
            img.convert("RGB").save(frames_dir / f"f_{idx:05d}.png", format="PNG",
                                    compress_level=4)
        try:
            with ffmpeg_backend._atomic_path(out) as staged:
                ffmpeg_backend.encode_opaque_png_sequence(
                    settings, frames_dir, "f_%05d.png", int(fps_num), int(fps_den), staged,
                )
        except Exception as exc:
            if on_proc is not None:
                try:
                    on_proc(None)
                except Exception:  # noqa: BLE001
                    pass
            raise err("MEDIA", f"preset offline encode failed: {str(exc)[-200:]}",
                      location={"preset": spec.preset}) from None
    return {
        "preset": spec.preset,
        "path": str(out),
        "bytes": int(out.stat().st_size) if out.is_file() else 0,
        "width": width,
        "height": height,
        "fps_num": int(fps_num),
        "fps_den": int(fps_den),
        "frame_count": count,
        "duration_sec": round(count * int(fps_den) / max(1, int(fps_num)), 4),
        "render_backend": "pillow+ffmpeg",
        "renderer_telemetry": {
            "renderer": "offline-pillow-ffmpeg",
            "requires_chromium": False,
            "fallback_reason": "offline_fallback_always_available",
            "vcm_requested": bool(prefer_vcm),
            "vcm_used": False,
        },
        "editable_ops": compile_motion_preset(
            spec.preset, spec.model_dump(mode="json"), canvas_width=width,
            canvas_height=height, fps_num=fps_num, fps_den=fps_den,
            prefer_vcm=prefer_vcm,
        )["ops"],
    }


# ---------------------------------------------------------------------------
# MCP-facing dispatch (app layer, no mcp imports)
# ---------------------------------------------------------------------------


def creative_auto_action(
    settings: Settings,
    project_id: str,
    payload: dict[str, Any] | None,
    *,
    base_revision: int | None = None,
) -> dict[str, Any]:
    """Dispatch a creative_auto request from director/CLI without mutating disk."""
    body = dict(payload or {})
    action = str(body.get("action") or "match_broll").strip().lower()
    project: Project | None = None
    if project_id:
        from vidcraft.storage.store import load_project

        try:
            project = load_project(settings, project_id)
        except FileNotFoundError:
            raise err("NOT_FOUND", "Project does not exist in this workspace",
                      location={"project_id": project_id}) from None
        if base_revision is not None and int(base_revision) != project.revision:
            raise err("CONFLICT",
                      f"base_revision {base_revision} does not match revision {project.revision}",
                      location={"project_id": project_id,
                                "base_revision": base_revision,
                                "current_revision": project.revision})
    fps_num = int(body.get("fps_num") or (project.timebase.fps_num if project else 30))
    fps_den = int(body.get("fps_den") or (project.timebase.fps_den if project else 1))
    total_frames = int(body.get("total_frames") or (project.duration_frames() if project else 0))

    if action in ("match_broll", "broll"):
        matches = match_broll(
            str(body.get("query") or ""),
            body.get("library"),
            settings=settings,
            project_id=project_id,
            tags=list(body.get("tags") or []),
            orientation=str(body.get("orientation") or ""),
            limit=int(body.get("limit") or 5),
            approved_external_ids=body.get("approved_external_ids"),
        )
        matches["next_actions"] = ["review matches; acquire approved externals explicitly",
                                   "timeline_patch dry_run=true"]
        return matches

    if action in ("beat_align", "beat_sync"):
        cuts = body.get("cuts")
        beats = body.get("beats")
        if beats is None and project_id and body.get("asset_id"):
            from vidcraft.app.service import asset_paths
            from vidcraft.render import scan

            paths = asset_paths(settings, project_id)
            path = paths.get(str(body["asset_id"]))
            if path is None:
                raise err("NOT_FOUND", "Asset is not in project",
                          location={"asset_id": body.get("asset_id")})
            beats = scan.scan_media(settings, Path(path), ["beats"])["findings"]["beats"]
        if cuts is None and body.get("total_frames"):
            plan = plan_beat_sync_shots(int(body["total_frames"]), beats, fps_num, fps_den,
                                        max_shot_frames=int(body.get("max_shot_frames") or 90),
                                        min_shot_frames=int(body.get("min_shot_frames") or 12))
            plan["beat_alignment"] = True
            return plan
        if not isinstance(cuts, list):
            raise err("SCHEMA", "beat_align needs cuts[] or total_frames",
                      location={"cuts": cuts})
        aligned = align_cuts_to_beats(
            [int(c) for c in cuts], beats, fps_num, fps_den,
            mode=str(body.get("mode") or "nearest"),
            max_shift_frames=body.get("max_shift_frames"),
            min_gap_frames=int(body.get("min_gap_frames") or 1),
        )
        return aligned

    if action in ("ducking", "ducking_plan", "duck"):
        ranges = body.get("speech_ranges_sec")
        if ranges is None and project_id and body.get("asset_id"):
            from vidcraft.app.service import asset_paths

            paths = asset_paths(settings, project_id)
            path = paths.get(str(body["asset_id"]))
            if path is None:
                raise err("NOT_FOUND", "Audio asset is not in project",
                          location={"asset_id": body.get("asset_id")})
            ranges = speech_ranges_from_audio(settings, path)
        return compile_ducking_plan(
            voice_track=str(body.get("voice_track") or "A1"),
            music_tracks=list(body.get("music_tracks") or []),
            speech_ranges_sec=ranges or [],
            total_frames=total_frames,
            fps_num=fps_num, fps_den=fps_den,
            threshold_db=float(body.get("threshold_db", DEFAULT_DUCK_PRESET["threshold_db"])),
            ratio=float(body.get("ratio", DEFAULT_DUCK_PRESET["ratio"])),
            attack_ms=float(body.get("attack_ms", DEFAULT_DUCK_PRESET["attack_ms"])),
            release_ms=float(body.get("release_ms", DEFAULT_DUCK_PRESET["release_ms"])),
            duck_gain_db=float(body.get("duck_gain_db", DEFAULT_DUCK_PRESET["duck_gain_db"])),
        )

    if action in ("suggest_sfx", "sfx"):
        return suggest_sfx(
            body.get("events") or body.get("cues") or [],
            body.get("library"), settings=settings, project_id=project_id,
            limit=int(body.get("limit") or 6),
            approved_external_ids=body.get("approved_external_ids"),
        )

    if action in ("place_sfx", "sfx_place"):
        existing = body.get("existing_track_ids")
        if existing is None and project is not None:
            existing = [t.id for t in project.tracks]
        return plan_sfx_placement(
            body.get("events") or body.get("cues") or [],
            body.get("library"), settings=settings, project_id=project_id,
            track_id=str(body.get("track_id") or "A2"),
            existing_track_ids=existing,
            duration_frames=int(body.get("duration_frames") or 12),
            fps_num=fps_num, fps_den=fps_den,
            beats=body.get("beats"),
            asset_overrides=body.get("asset_overrides"),
            approved_external_ids=body.get("approved_external_ids"),
        )

    if action in ("motion_preset", "preset", "compile_preset"):
        preset = str(body.get("preset") or "")
        if not preset:
            raise err("SCHEMA", "motion_preset needs preset name",
                      location={"preset": ""},
                      suggestions=[{"preset": name} for name in MOTION_PRESETS])
        params = dict(body.get("params") or {})
        for key in ("start_frame", "duration_frames", "title", "subtitle", "label",
                    "text", "lang", "accent", "background", "progress", "values",
                    "logo_asset_id", "logo_path", "track_id", "overlay_track_id",
                    "x", "y", "clip_id_prefix"):
            if key in body and key not in params:
                params[key] = body[key]
        return compile_motion_preset(
            preset, params, project=project,
            canvas_width=body.get("width"), canvas_height=body.get("height"),
            fps_num=fps_num, fps_den=fps_den, prefer_vcm=bool(body.get("prefer_vcm")),
        )

    if action in ("render_preset", "render_motion"):
        preset = str(body.get("preset") or "")
        out_path = str(body.get("out_path") or "")
        if not preset or not out_path:
            raise err("SCHEMA", "render_preset needs preset and out_path",
                      location={"preset": preset, "out_path": out_path})
        params = dict(body.get("params") or {})
        for key in ("title", "subtitle", "label", "text", "lang", "accent",
                    "background", "progress", "values", "logo_path"):
            if key in body and key not in params:
                params[key] = body[key]
        return render_preset_offline(
            settings, preset, out_path,
            width=int(body.get("width") or 640),
            height=int(body.get("height") or 360),
            fps_num=fps_num, fps_den=fps_den,
            duration_frames=int(body.get("duration_frames") or 60),
            frame_count=body.get("frame_count"),
            params=params,
            prefer_vcm=bool(body.get("prefer_vcm")),
        )

    raise err("SCHEMA", f"Unknown creative_auto action {action!r}",
              location={"action": action},
              suggestions=[{"action": a} for a in (
                  "match_broll", "beat_align", "ducking", "suggest_sfx",
                  "place_sfx", "motion_preset", "render_preset")])


__all__ = [
    "DEFAULT_DUCK_PRESET",
    "MOTION_PRESETS",
    "MotionPresetSpec",
    "acquire_external_asset",
    "align_cuts_to_beats",
    "beat_frames",
    "compile_ducking_plan",
    "compile_motion_preset",
    "creative_auto_action",
    "ducking_envelope",
    "ducking_op",
    "gain_at_frame",
    "local_footage_library",
    "match_broll",
    "plan_beat_sync_shots",
    "plan_sfx_placement",
    "production_library_metadata",
    "render_preset_frame",
    "render_preset_offline",
    "snap_frame_to_beat",
    "speech_ranges_from_audio",
    "speech_ranges_from_transcript",
    "suggest_sfx",
]

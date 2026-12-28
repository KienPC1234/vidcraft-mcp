"""Deterministic, explainable candidate filtering, ranking and deduplication.

The scoring formula is the pre-Phase-4 contract (token overlap, orientation,
resolution, duration, media type and license component) extended with
human-readable reasons/warnings and an optional diversity adjustment for
multi-provider results.  Missing metadata never receives a positive signal.
"""
from __future__ import annotations

import re
import urllib.parse
from typing import Any

from vidcraft.providers.contracts import (
    AssetCandidate,
    SearchRequest,
    provider_schema_error,
    restricted_cc_license,
)

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)

#: Filter keys understood either by the generic post-filter layer or by one
#: of the provider adapters.  Unknown keys are reported as unsupported.
SUPPORTED_FILTER_KEYS = frozenset({
    "commercial_use",
    "verified_rights_only",
    "include_review_required",
    "license_statuses",
    "min_frame_rate",
    "max_frame_rate",
    "audio_required",
    "aspect_ratio",
    "orientation",
    "min_width",
    "min_height",
    "min_duration_sec",
    "max_duration_sec",
    "tags",
    "use_variants",
    "expand_intent",
    # provider-specific YouTube / local controls
    "channel_id",
    "youtube_channel_id",
    "region",
    "youtube_region",
    "language",
    "youtube_language",
    "definition",
    "youtube_definition",
    "embeddable_only",
    "youtube_embeddable_only",
    "license",
    "youtube_license",
    "published_after",
    "youtube_published_after",
    "published_before",
    "youtube_published_before",
    "safe_search",
    "youtube_safe_search",
    "order",
    "page_token",
    "nasa_center",
    "center",
    "year_start",
    "year_end",
    "location",
    "photographer",
    "secondary_creator",
    # local library controls
    "scope",
    "semantic",
    "verify_files",
    "provider_timeout_sec",
    "max_workers",
})


def tokens(text: Any) -> set[str]:
    return {m.group(0).casefold() for m in _TOKEN_RE.finditer(str(text or ""))}


def candidate_tokens(candidate: AssetCandidate) -> set[str]:
    tags = candidate.source_metadata.get("tags")
    if isinstance(tags, (list, tuple)):
        tag_text = " ".join(str(t) for t in tags)
    else:
        tag_text = str(tags or "")
    return tokens(candidate.title) | tokens(tag_text)


def orientation_of(width: int, height: int) -> str:
    if width <= 0 or height <= 0:
        return ""
    if width > height:
        return "landscape"
    if height > width:
        return "portrait"
    return "square"


def orientation_request(value: str) -> str:
    return {
        "landscape": "landscape",
        "horizontal": "landscape",
        "portrait": "portrait",
        "vertical": "portrait",
        "square": "square",
    }.get(str(value or "").strip().lower(), "")


def license_component(status: str) -> float:
    return {
        "ALLOWED": 1.0,
        "REVIEW_REQUIRED": 0.5,
        "DENIED": 0.0,
        "UNKNOWN": 0.0,
    }.get(status, 0.0)


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _float(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _frame_rate(candidate: AssetCandidate) -> float:
    meta = candidate.source_metadata
    for key in ("frame_rate", "fps"):
        value = meta.get(key)
        if value not in (None, "", 0):
            rate = _float(value)
            if rate > 0:
                return rate
    num = _int(meta.get("fps_num"))
    den = _int(meta.get("fps_den"))
    if num > 0 and den > 0:
        return num / den
    return 0.0


def _aspect(value: Any) -> float:
    text = str(value or "").strip().replace("x", ":").replace("/", ":")
    if ":" not in text:
        return 0.0
    left, _, right = text.partition(":")
    a, b = _float(left), _float(right)
    if a <= 0 or b <= 0:
        return 0.0
    return a / b


def _candidate_tags(candidate: AssetCandidate) -> list[str]:
    raw = candidate.source_metadata.get("tags")
    if isinstance(raw, (list, tuple)):
        return [str(t).casefold() for t in raw if str(t).strip()]
    return [t.casefold() for t in str(raw or "").split(",") if t.strip()]


def _filter_bool(filters: dict[str, Any], key: str) -> bool | None:
    if key not in filters or filters.get(key) is None:
        return None
    value = filters.get(key)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "1", "yes", "on"):
            return True
        if lowered in ("false", "0", "no", "off"):
            return False
    if isinstance(value, int) and not isinstance(value, bool):
        return bool(value)
    raise provider_schema_error(
        f"Discovery filter {key!r} must be a boolean",
        details={"filter": key},
    )


def filter_candidates(
    request: SearchRequest,
    candidates: list[AssetCandidate],
    *,
    provider: str = "",
) -> tuple[list[AssetCandidate], list[str], dict[str, Any], list[str]]:
    """Apply generic post-filters and return a transparent report.

    Returns ``(kept, candidate_warnings, report, unsupported_filters)``.
    Providers may apply native filters before this layer; unknown metadata is
    reported honestly and never treated as a match for a hard constraint.
    """
    filters = request.filters if isinstance(request.filters, dict) else {}
    unsupported = sorted(
        str(key) for key in filters
        if str(key) not in SUPPORTED_FILTER_KEYS
    )
    unknown_keys = [str(k) for k in filters if str(k) not in SUPPORTED_FILTER_KEYS]
    report: dict[str, Any] = {
        "provider": provider,
        "input": len(candidates),
        "kept": 0,
        "filters_applied": [],
        "dropped": {},
        "unknown_metadata": {},
    }
    if unknown_keys:
        report["ignored_filters"] = unknown_keys

    orientations = orientation_request(str(filters.get("orientation", "")))
    aspect = _aspect(filters.get("aspect_ratio"))
    min_w = max(_int(request.min_width), _int(filters.get("min_width")))
    min_h = max(_int(request.min_height), _int(filters.get("min_height")))
    min_d = max(_float(request.min_duration_sec), _float(filters.get("min_duration_sec")))
    max_d_vals = [v for v in (_float(request.max_duration_sec),
                              _float(filters.get("max_duration_sec"))) if v > 0]
    max_d = min(max_d_vals) if max_d_vals else 0.0
    min_fps = _float(filters.get("min_frame_rate"))
    max_fps = _float(filters.get("max_frame_rate"))
    audio_required = _filter_bool(filters, "audio_required") is True
    rights_only = (
        _filter_bool(filters, "commercial_use") is True
        or _filter_bool(filters, "verified_rights_only") is True
    )
    include_review = _filter_bool(filters, "include_review_required")
    raw_license_statuses = filters.get("license_statuses")
    license_statuses: set[str] | None = None
    if "license_statuses" in filters and raw_license_statuses is not None:
        if not isinstance(raw_license_statuses, (list, tuple, set)) or not all(
            isinstance(s, str) for s in raw_license_statuses
        ):
            raise provider_schema_error(
                "Discovery filter 'license_statuses' must be a list of strings",
                details={"filter": "license_statuses"},
            )
        license_statuses = set(raw_license_statuses)
    wanted_tags = filters.get("tags")
    if isinstance(wanted_tags, (list, tuple)):
        wanted_tags = {str(t).casefold() for t in wanted_tags if str(t).strip()}
    elif isinstance(wanted_tags, str) and wanted_tags.strip():
        wanted_tags = {t.strip().casefold() for t in wanted_tags.split(",") if t.strip()}
    else:
        wanted_tags = None

    applied = report["filters_applied"]
    if rights_only:
        applied.append("commercial_use")
    if min_w > 0:
        applied.append("min_width")
    if min_h > 0:
        applied.append("min_height")
    if orientations:
        applied.append("orientation")
    if aspect > 0:
        applied.append("aspect_ratio")
    if min_d > 0:
        applied.append("min_duration_sec")
    if max_d > 0:
        applied.append("max_duration_sec")
    if min_fps > 0:
        applied.append("min_frame_rate")
    if max_fps > 0:
        applied.append("max_frame_rate")
    if audio_required:
        applied.append("audio_required")
    if wanted_tags:
        applied.append("tags")
    if include_review is False:
        applied.append("include_review_required")
    if license_statuses is not None:
        applied.append("license_statuses")

    dropped: dict[str, int] = {}
    unknown: dict[str, int] = {}
    warnings: list[str] = []

    def drop(reason: str) -> None:
        dropped[reason] = dropped.get(reason, 0) + 1

    def missing(reason: str) -> None:
        unknown[reason] = unknown.get(reason, 0) + 1

    kept: list[AssetCandidate] = []
    for original in candidates:
        if original.reference_only:
            # Reference-only results are separated by the service; never let
            # a commercial/rights filter imply they are licensed media.
            drop("reference_only")
            continue
        if rights_only and (
            original.license_status != "ALLOWED"
            or restricted_cc_license(f"{original.license_id} {original.license_url}")
        ):
            drop("rights")
            continue
        if license_statuses is not None and original.license_status not in license_statuses:
            drop("license_status")
            continue
        if include_review is False and original.license_status == "REVIEW_REQUIRED":
            drop("review_required")
            continue
        if min_w > 0:
            if original.width <= 0:
                missing("width")
                drop("unknown_width")
                continue
            if original.width < min_w:
                drop("min_width")
                continue
        if min_h > 0:
            if original.height <= 0:
                missing("height")
                drop("unknown_height")
                continue
            if original.height < min_h:
                drop("min_height")
                continue
        constrained_duration = min_d > 0 or max_d > 0
        if constrained_duration:
            if original.duration_sec <= 0:
                missing("duration")
                drop("unknown_duration")
                continue
            if min_d > 0 and original.duration_sec < min_d:
                drop("min_duration")
                continue
            if max_d > 0 and original.duration_sec > max_d:
                drop("max_duration")
                continue
        if orientations or aspect > 0:
            if original.width <= 0 or original.height <= 0:
                missing("orientation")
                cand_warn = "orientation/aspect metadata unknown; filter not verified"
            else:
                cand_warn = ""
                cand_orient = orientation_of(original.width, original.height)
                if orientations and cand_orient != orientations:
                    drop("orientation")
                    continue
                if aspect > 0 and abs((original.width / original.height) - aspect) > 0.03:
                    drop("aspect_ratio")
                    continue
        else:
            cand_warn = ""
        if min_fps > 0 or max_fps > 0:
            rate = _frame_rate(original)
            if rate <= 0:
                missing("frame_rate")
                drop("unknown_frame_rate")
                continue
            if min_fps > 0 and rate < min_fps:
                drop("min_frame_rate")
                continue
            if max_fps > 0 and rate > max_fps:
                drop("max_frame_rate")
                continue
        audio_warn = ""
        if audio_required:
            has_audio = original.source_metadata.get("has_audio")
            if has_audio is None:
                missing("has_audio")
                audio_warn = "audio presence unknown; audio_required not verified"
            elif has_audio is False:
                drop("audio_required")
                continue
        if wanted_tags:
            tags = _candidate_tags(original)
            if not tags:
                missing("tags")
                tag_warn = "tags unknown; tag filter not verified"
            elif not (wanted_tags & set(tags)):
                drop("tags")
                continue
            else:
                tag_warn = ""
        else:
            tag_warn = ""
        updates: dict[str, Any] = {}
        extra_warn = [w for w in (cand_warn, audio_warn, tag_warn) if w]
        if extra_warn:
            updates["warnings"] = list(original.warnings) + extra_warn
        kept.append(original.model_copy(update=updates) if updates else original)

    report["kept"] = len(kept)
    report["dropped"] = dropped
    report["unknown_metadata"] = unknown
    if any("unknown" in key for key in dropped):
        warnings.append(
            f"{provider}: excluded candidates with unknown metadata required by a filter."
            if provider else "Excluded candidates with unknown metadata required by a filter."
        )
    if unknown:
        warnings.append(
            f"{provider}: some requested filters could not be verified from provider metadata."
            if provider else "Some requested filters could not be verified from provider metadata."
        )
    if unsupported:
        warnings.append(
            f"Ignored unsupported filter(s): {', '.join(unsupported)}"
        )
    return kept, warnings, report, unsupported


def rank_candidates(
    request: SearchRequest,
    candidates: list[AssetCandidate],
    *,
    diversify: bool = False,
) -> tuple[list[AssetCandidate], list[str]]:
    """Deterministically rank candidates and explain the decision."""
    query_tokens = tokens(request.query)
    wanted_orientation = orientation_request(request.orientation)
    scored: list[tuple[float, AssetCandidate]] = []
    dropped_duration = 0
    dropped_width = 0
    dropped_height = 0

    for candidate in candidates:
        if request.min_width > 0:
            if candidate.width <= 0:
                dropped_width += 1
                continue
            if candidate.width < request.min_width:
                continue
        if request.min_height > 0:
            if candidate.height <= 0:
                dropped_height += 1
                continue
            if candidate.height < request.min_height:
                continue

        constrained_duration = request.min_duration_sec > 0 or request.max_duration_sec > 0
        if constrained_duration:
            if candidate.duration_sec <= 0:
                dropped_duration += 1
                continue
            if (
                request.min_duration_sec > 0
                and candidate.duration_sec < request.min_duration_sec
            ):
                continue
            if (
                request.max_duration_sec > 0
                and candidate.duration_sec > request.max_duration_sec
            ):
                continue

        if query_tokens:
            overlap = len(query_tokens & candidate_tokens(candidate)) / len(query_tokens)
        else:
            overlap = 0.0

        if wanted_orientation:
            orientation_match = (
                1.0
                if orientation_of(candidate.width, candidate.height) == wanted_orientation
                else 0.0
            )
        else:
            orientation_match = 1.0

        if request.min_width > 0 or request.min_height > 0:
            if candidate.width <= 0 or candidate.height <= 0:
                resolution_score = 0.0
            else:
                ratios: list[float] = []
                if request.min_width > 0:
                    ratios.append(candidate.width / request.min_width)
                if request.min_height > 0:
                    ratios.append(candidate.height / request.min_height)
                resolution_score = min(1.0, min(ratios)) if ratios else 1.0
        else:
            resolution_score = 0.0

        duration_score = 1.0 if constrained_duration else 0.5
        media_score = (
            1.0
            if candidate.media_type == str(request.media_type or "").strip().lower()
            else 0.0
        )
        license_score = license_component(str(candidate.license_status))
        local_score = 1.0 if candidate.provider == "local_library" else 0.0

        score = (
            3.0 * overlap
            + 1.0 * orientation_match
            + 1.0 * resolution_score
            + 1.0 * duration_score
            + 1.0 * media_score
            + 0.5 * license_score
            + (0.35 * local_score if diversify else 0.0)
        )
        signals = {
            "token_overlap": round(overlap, 6),
            "orientation_match": round(orientation_match, 6),
            "resolution": round(resolution_score, 6),
            "duration": round(duration_score, 6),
            "media_type": round(media_score, 6),
            "license": round(license_score, 6),
            "local_preference": round(local_score, 6),
            "score": round(score, 6),
        }
        reasons: list[str] = []
        if overlap > 0:
            reasons.append(f"matches {int(round(overlap * 100))}% of query terms")
        if wanted_orientation and orientation_match == 1.0:
            reasons.append(f"{wanted_orientation} orientation")
        if resolution_score > 0:
            reasons.append("resolution meets requested minimum")
        if constrained_duration:
            reasons.append("duration within requested range")
        if media_score == 1.0:
            reasons.append(f"matches requested media type ({candidate.media_type})")
        if candidate.license_status == "ALLOWED":
            reasons.append("license status ALLOWED (still subject to acquisition policy)")
        if diversify and local_score == 1.0:
            reasons.append("existing local project asset preferred")
        cand_warnings: list[str] = []
        if wanted_orientation and (candidate.width <= 0 or candidate.height <= 0):
            cand_warnings.append("orientation metadata unknown")
        if constrained_duration and candidate.duration_sec <= 0:
            cand_warnings.append("duration metadata unknown")
        if request.intent.get("camera") and not candidate.source_metadata.get("camera_motion"):
            cand_warnings.append("camera motion not verified")
        cand_updates: dict[str, Any] = {"ranking_signals": signals, "reasons": reasons}
        if cand_warnings:
            cand_updates["warnings"] = list(candidate.warnings) + cand_warnings
        scored.append((score, candidate.model_copy(update=cand_updates)))

    if diversify:
        scored.sort(
            key=lambda item: (
                -item[0],
                item[1].provider,
                item[1].provider_asset_id,
            )
        )
        adjusted: list[tuple[float, AssetCandidate]] = []
        seen_pairs: dict[tuple[str, str], int] = {}
        for raw_score, candidate in scored:
            key = (candidate.provider, candidate.creator.casefold())
            repeat = seen_pairs.get(key, 0) if candidate.creator else 0
            seen_pairs[key] = repeat + 1 if candidate.creator else 0
            penalty = 0.05 * min(repeat, 2)
            score = raw_score * (1.0 - penalty)
            signals = dict(candidate.ranking_signals)
            signals["diversity_penalty"] = round(penalty, 6)
            signals["score"] = round(score, 6)
            div_updates: dict[str, Any] = {"ranking_signals": signals}
            if penalty > 0:
                div_updates["reasons"] = list(candidate.reasons) + [
                    "diversity adjustment for repeated provider/creator"
                ]
            adjusted.append((score, candidate.model_copy(update=div_updates)))
        adjusted.sort(
            key=lambda item: (
                -item[0],
                item[1].provider,
                item[1].provider_asset_id,
            )
        )
        scored = adjusted
    else:
        scored.sort(key=lambda item: (-item[0], item[1].provider_asset_id))

    ranked: list[AssetCandidate] = []
    seen: set[tuple[str, str]] = set()
    for _score, candidate in scored:
        key = (candidate.provider, candidate.provider_asset_id)
        if key in seen:
            continue
        seen.add(key)
        ranked.append(candidate)
        if len(ranked) >= request.limit:
            break

    rank_warnings: list[str] = []
    if dropped_duration:
        rank_warnings.append(
            f"Excluded {dropped_duration} candidate(s) with unknown duration "
            "because a duration range was requested."
        )
    if dropped_width or dropped_height:
        rank_warnings.append(
            f"Excluded {dropped_width + dropped_height} candidate(s) with unknown "
            "dimensions because minimum width/height was requested."
        )
    return ranked, rank_warnings


def _url_identity(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return ""
    if not parsed.hostname or parsed.scheme not in ("http", "https"):
        return ""
    host = parsed.hostname.lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    path = (parsed.path or "/").rstrip("/") or "/"
    identity = f"{host}{path}"
    pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    kept = sorted(
        (str(k).lower(), str(v)) for k, v in pairs
        if not (str(k).lower() == "utm" or str(k).lower().startswith("utm_"))
        and str(k).lower() not in ("fbclid", "gclid", "ref", "ref_src")
    )
    if kept:
        identity += "?" + urllib.parse.urlencode(kept)
    return identity


def _pinned_hash(candidate: AssetCandidate) -> str:
    meta = candidate.source_metadata or {}
    for key in ("sha256", "content_sha256"):
        value = str(meta.get(key) or "").strip().lower()
        if len(value) == 64 and all(c in "0123456789abcdef" for c in value):
            return value
    for option in candidate.download_options:
        if not isinstance(option, dict):
            continue
        value = str(option.get("sha256") or "").strip().lower()
        if len(value) == 64 and all(c in "0123456789abcdef" for c in value):
            return value
    return ""


def dedupe_candidates(
    candidates: list[AssetCandidate],
    *,
    prefer_local: bool = False,
) -> tuple[list[AssetCandidate], int]:
    """Deterministic duplicate suppression using stable provider identities.

    Uses provider+asset id, canonical source page URL and verified SHA-256
    pins only.  No file is downloaded and visually similar assets with
    different provenance are never merged.  With ``prefer_local`` an existing
    local project asset replaces an external duplicate while keeping the same
    ranking slot.
    """
    kept: list[AssetCandidate] = []
    index_by_key: dict[tuple[str, Any], int] = {}
    suppressed = 0
    for candidate in candidates:
        keys: list[tuple[str, Any]] = [
            ("id", (candidate.provider, candidate.provider_asset_id)),
        ]
        url_key = _url_identity(candidate.page_url)
        if url_key:
            keys.append(("url", url_key))
        hash_key = _pinned_hash(candidate)
        if hash_key:
            keys.append(("hash", hash_key))
        existing_idx = next(
            (index_by_key[key] for key in keys if key in index_by_key), None
        )
        if existing_idx is None:
            idx = len(kept)
            kept.append(candidate)
            for key in keys:
                index_by_key.setdefault(key, idx)
            continue
        existing = kept[existing_idx]
        if (
            prefer_local
            and candidate.provider == "local_library"
            and existing.provider != "local_library"
        ):
            kept[existing_idx] = candidate
            for key in keys:
                index_by_key.setdefault(key, existing_idx)
        suppressed += 1
    return kept, suppressed


__all__ = [
    "SUPPORTED_FILTER_KEYS",
    "candidate_tokens",
    "dedupe_candidates",
    "filter_candidates",
    "license_component",
    "orientation_of",
    "orientation_request",
    "rank_candidates",
    "tokens",
]

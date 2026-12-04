"""Strict render preflight (Wave 9H).

Legacy ``qa.preflight`` reports several honest-but-dangerous outcomes as
warnings: an effect that renders as a no-op, a transition that becomes a hard
cut, a mask that is ignored, a flattened nested caption/transition, an
approximate ramp, or a font that silently substitutes. A cautious autonomous
agent should be able to turn those into recoverable blocks *without* changing
the default behavior of existing projects.

This module is a policy layer over the existing QA report. It never re-derives
render decisions and never mutates the project. Every block names the original
warning and is recoverable: fix the timeline, or explicitly allow that named
fallback.
"""
from __future__ import annotations

from typing import Iterable

from pydantic import BaseModel, Field

#: Warning codes that are silent feature loss in a strict production export.
STRICT_BLOCK_CODES: dict[str, str] = {
    "EFFECT_NOT_RENDERED": "an effect would render as a no-op",
    "GPU_EFFECT_NO_FALLBACK_YET": "a GPU effect has no fallback on this host",
    "TRANSITION_NOT_RENDERED_AS_NAMED": "a transition would become a hard cut",
    "TRANSITION_HANDLE_SHORT_AS_CUT": "insufficient handles would become a hard cut",
    "TRANSITION_GAP_AS_CUT": "a gap-adjacent transition would become a hard cut",
    "LUT_ASSET_UNKNOWN": "a LUT asset handle is unknown",
    "LUT_ASSET_KIND": "a LUT handle points at a non-LUT asset",
    "LUT_ASSET_OFFLINE": "a LUT asset file is offline",
    "LUT_INVALID": "a LUT file is invalid or unsupported",
    "FONT_UNVERIFIED": "caption fonts could not be verified on this host",
    "MASK_POLYGON_VIDEO_IGNORED": "a polygon mask would be ignored on video",
    "MASK_TRACK_POLYGON_VIDEO_SKIPPED": "a tracked polygon mask would be skipped",
    "MASK_TRACK_SIZE_ANIMATED_STATIC": "an animated mask size would render static",
    "MOTION_FIT_PAN_IGNORED": "motion pan would be ignored",
    "MOTION_VIDEO_2D_ONLY": "motion would only apply to stills",
    "ADJUST_TRANSFORM_IGNORED": "an adjustment transform would be ignored",
    "SEQUENCES_TEXT_FLATTENED": "nested text would be flattened to a cut",
    "SEQUENCES_TRANSITIONS_FLATTENED": "nested transitions would be flattened",
    "RAMP_APPROX": "a speed ramp would render as approximate interval means",
    "RAMP_IMAGE_IGNORED": "a speed ramp on a still would be ignored",
    "FONT_CLIP_UNRESOLVED": "a requested caption font cannot be resolved",
    "FONT_MISSING": "libass would silently substitute a missing font",
}

#: License states that are never evidence of permission.
_LICENSE_BAD = frozenset({"DENIED"})
_LICENSE_REVIEW = frozenset({"REVIEW_REQUIRED", "UNKNOWN", ""})


class StrictPreflightPolicy(BaseModel):
    """Explicit strict-mode policy; every escape hatch is named."""

    allow_fallbacks: list[str] = Field(
        default_factory=list,
        description="Warning codes the user explicitly accepts as fallbacks")
    commercial: bool | None = Field(
        default=None,
        description="Override commercial-intent detection for license gating")


def _warn_code(warning: str) -> str:
    return warning.split(":", 1)[0].strip()


def _referenced_asset_ids(project) -> set[str]:
    ids: set[str] = set()
    for track in project.tracks:
        for clip in track.clips:
            if clip.asset_id:
                ids.add(clip.asset_id)
            if clip.vcm is not None:
                ids.update(aid for aid in (clip.vcm.bindings or {}).values()
                           if aid)
    return ids


def _license_verdict(project, meta: dict, policy: StrictPreflightPolicy,
                     blocks: list[str], warns: list[str],
                     seq: dict | None = None) -> None:
    projects = [project]
    all_meta = dict(meta)
    if seq:
        projects.extend((seq.get("projects") or {}).values())
        all_meta.update(seq.get("meta") or {})
    asset_ids: set[str] = set()
    for proj in projects:
        asset_ids.update(_referenced_asset_ids(proj))

    commercial = policy.commercial
    if commercial is None:
        def _is_commercial_policy(pid: str) -> bool:
            text = str(pid or "").lower()
            return ("commercial" in text
                    and "noncommercial" not in text
                    and "non_commercial" not in text
                    and not text.startswith("personal"))
        commercial = any(_is_commercial_policy(getattr(p, "policy_id", ""))
                         for p in projects)
        if not commercial:
            # An asset acquired for a commercial intended use is evidence of
            # commercial intent even when the project default says otherwise.
            for aid in asset_ids:
                prov = (all_meta.get(aid, {}) or {}).get("provenance", {}) or {}
                if "commercial" in str(prov.get("intended_use", "")).lower():
                    commercial = True
                    break

    for aid in sorted(asset_ids):
        info = all_meta.get(aid, {}) or {}
        provenance = info.get("provenance", {}) or {}
        status = str(provenance.get("license_status")
                     or info.get("license_status") or "UNKNOWN").upper()
        if status in _LICENSE_BAD:
            blocks.append(f"LICENSE_DENIED: {aid} is marked {status}")
        elif commercial and status in _LICENSE_REVIEW:
            blocks.append(
                f"LICENSE_NOT_APPROVED: {aid} is {status or 'UNKNOWN'} but the "
                "project is commercial; acquire/approve a licensed asset first")
        elif status in _LICENSE_REVIEW:
            warns.append(f"LICENSE_UNVERIFIED: {aid} is {status or 'UNKNOWN'}")


def evaluate(project, assets: dict, meta: dict, settings, *,
             seq: dict | None = None, trust_store=None,
             policy: StrictPreflightPolicy | None = None) -> dict:
    """Run the normal preflight, then promote named silent-loss warnings.

    Returns ``{ok, blocks, warns, codes, base}``. ``base`` is the unchanged
    legacy QA report so callers can surface both views.
    """
    from vidcraft.render import qa as _qa

    policy = policy or StrictPreflightPolicy()
    base = _qa.preflight(project, assets, meta, settings, seq=seq,
                         trust_store=trust_store)
    allowed = {str(code) for code in policy.allow_fallbacks}
    blocks = list(base.get("blocks", []))
    warns: list[str] = []
    codes: list[str] = []
    for warning in base.get("warns", []):
        code = _warn_code(warning)
        if code in STRICT_BLOCK_CODES and code not in allowed:
            blocks.append(f"{warning} [{STRICT_BLOCK_CODES[code]}]")
            codes.append(code)
        else:
            warns.append(warning)
    _license_verdict(project, meta, policy, blocks, warns, seq=seq)
    return {
        "ok": not blocks,
        "blocks": blocks,
        "warns": warns,
        "codes": codes,
        "allowed_fallbacks": sorted(allowed),
        "base": base,
    }


def format_message(report: dict) -> str:
    """One canonical English message for the MCP error envelope."""
    if report.get("ok"):
        return "strict preflight passed"
    codes = ", ".join(report.get("codes", [])) or "existing QA blocks"
    return (f"strict preflight blocked export: {codes}; "
            + "; ".join(report.get("blocks", [])))[:900]


def allowed_codes(report: dict) -> Iterable[str]:
    return report.get("codes", [])

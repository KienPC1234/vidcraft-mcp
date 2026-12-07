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

from vidcraft.render.provenance import ExportProvenance, export_provenance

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

class StrictPreflightPolicy(BaseModel):
    """Explicit strict-mode policy; every escape hatch is named."""

    allow_fallbacks: list[str] = Field(
        default_factory=list,
        description="Warning codes the user explicitly accepts as fallbacks")
    commercial: bool | None = Field(
        default=None,
        description="Declare commercial use in addition to project and asset intent")


def _warn_code(warning: str) -> str:
    return warning.split(":", 1)[0].strip()


def _license_verdict(provenance: ExportProvenance, blocks: list[str],
                     warns: list[str]) -> None:
    for asset in provenance.assets:
        status = asset.license_status
        if status == "DENIED":
            blocks.append(f"LICENSE_DENIED: {asset.asset_id} is marked {status}")
        elif status in {"REVIEW_REQUIRED", "UNKNOWN"}:
            if provenance.commercial:
                blocks.append(
                    f"LICENSE_NOT_APPROVED: {asset.asset_id} is {status} but the "
                    "project is commercial; acquire/approve a licensed asset first")
            else:
                warns.append(f"LICENSE_UNVERIFIED: {asset.asset_id} is {status}")


def evaluate(project, assets: dict, meta: dict, settings, *,
             seq: dict | None = None, trust_store=None,
             policy: StrictPreflightPolicy | None = None, strict: bool = True,
             provenance: ExportProvenance | None = None) -> dict:
    """Run export preflight and optionally promote named silent-loss warnings.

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
        if strict and code in STRICT_BLOCK_CODES and code not in allowed:
            blocks.append(f"{warning} [{STRICT_BLOCK_CODES[code]}]")
            codes.append(code)
        else:
            warns.append(warning)
    if provenance is None:
        provenance = export_provenance(
            project, meta, seq=seq, commercial=policy.commercial,
            caption_fonts=tuple(getattr(settings, "caption_fonts", ()) or ()))
    _license_verdict(provenance, blocks, warns)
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

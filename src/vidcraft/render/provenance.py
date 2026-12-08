"""Asset rights and credit records for a render snapshot."""
from __future__ import annotations

import re
from pathlib import Path
from typing import cast

from pydantic import BaseModel

from vidcraft.domain.models import Project
from vidcraft.providers.contracts import LicenseStatus, restricted_cc_license
from vidcraft.storage.store import _atomic_write_text, write_json


class AssetCredit(BaseModel):
    asset_id: str
    sha256: str = ""
    provider: str = ""
    provider_asset_id: str = ""
    page_url: str = ""
    creator: str = ""
    license_id: str = ""
    license_url: str = ""
    license_status: LicenseStatus = "UNKNOWN"
    attribution_required: bool = False
    attribution_text: str = ""
    intended_use: str = ""


class ExportProvenance(BaseModel):
    project_id: str
    revision: int
    commercial: bool
    assets: list[AssetCredit]

    def publish(self, artifact: Path) -> dict[str, str]:
        provenance = artifact.with_name(artifact.name + ".asset_provenance.json")
        credits = artifact.with_name(artifact.name + ".credits.txt")
        write_json(provenance, self.model_dump(mode="json"))
        lines = [
            " | ".join(filter(None, (asset.creator, asset.page_url, asset.license_id,
                                     asset.license_url, asset.attribution_text)))
            for asset in self.assets if asset.attribution_required
        ]
        _atomic_write_text(credits, "".join(f"{line}\n" for line in dict.fromkeys(filter(None, lines))))
        return {"asset_provenance": str(provenance), "credits": str(credits)}


def _is_commercial(intent: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]+", "_", intent.casefold()).strip("_")
    tokens = set(normalized.split("_"))
    return ("commercial" in tokens and "noncommercial" not in tokens
            and "non_commercial" not in normalized and "personal" not in tokens)


def export_provenance(
    project: Project, meta: dict, *, seq: dict | None = None,
    commercial: bool | None = None, caption_fonts: tuple[str, ...] = (),
) -> ExportProvenance:
    children = (seq or {}).get("projects", {})
    all_meta = {**meta, **(seq or {}).get("meta", {})}
    pending = [project]
    visited: set[str] = set()
    asset_ids: set[str] = set()
    font_families: set[str] = set()
    commercial_use = commercial is True
    while pending:
        current = pending.pop()
        if current.project_id in visited:
            continue
        visited.add(current.project_id)
        commercial_use |= _is_commercial(current.policy_id)
        for track in current.tracks:
            if track.muted and track.type in ("audio", "overlay", "adjustment"):
                continue
            for clip in track.clips:
                if not clip.enabled:
                    continue
                if clip.sequence_id in children:
                    pending.append(children[clip.sequence_id])
                if clip.asset_id:
                    asset_ids.add(clip.asset_id)
                if clip.vcm:
                    asset_ids.update(aid for aid in clip.vcm.bindings.values() if aid)
                if track.type == "text" and clip.text.strip():
                    font_families.update(name.casefold() for name in caption_fonts)
                    if clip.font_family:
                        font_families.add(clip.font_family.strip().casefold())
                for effect in clip.effects:
                    if effect.id == "look.lut":
                        path = str(effect.params.get("path", ""))
                        if path.startswith("asset:"):
                            asset_ids.add(path.removeprefix("asset:").strip())
    asset_ids.update(
        aid for aid, info in all_meta.items()
        if info.get("kind") == "font"
        and str(info.get("font_family", "")).strip().casefold() in font_families
    )

    records = []
    for aid in sorted(asset_ids - {""}):
        info = all_meta.get(aid, {})
        source = info.get("provenance") or {}
        status = str(source.get("license_status") or info.get("license_status") or "").strip().upper()
        if restricted_cc_license(f"{source.get('license_id', '')} {source.get('license_url', '')}"):
            status = "DENIED"
        record = AssetCredit(
            asset_id=aid,
            sha256=str(info.get("sha256") or source.get("sha256") or ""),
            **{name: str(source.get(name) or "") for name in (
                "provider", "provider_asset_id", "page_url", "creator",
                "license_id", "license_url", "attribution_text", "intended_use")},
            license_status=cast(LicenseStatus, status)
            if status in {"ALLOWED", "DENIED", "REVIEW_REQUIRED"} else "UNKNOWN",
            attribution_required=source.get("attribution_required") is True,
        )
        commercial_use |= _is_commercial(record.intended_use)
        records.append(record)
    return ExportProvenance(project_id=project.project_id, revision=project.revision,
                            commercial=commercial_use, assets=records)

"""Assemble review evidence for an agent-proposed, dry-run timeline patch."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Literal

from pydantic import BaseModel

from vidcraft.app.assets import expand_import_srt, get_assets_manifest
from vidcraft.domain.errors import err
from vidcraft.settings import Settings
from vidcraft.storage.idempotency import has_entry

_PENDING_ID_OPS = frozenset({"insert_clip", "add_text", "add_vcm_clip"})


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
    evidence: str
    suggested_correction: str
    deterministic_correction: bool = False
    requires_review: bool = True


def revision_plan(patch: dict, dry_run: dict, preflight: dict) -> dict:
    revision = patch["base_revision"]
    findings: list[RevisionFinding] = []
    groups: tuple[tuple[Literal["block", "warn"], list[str]], ...] = (
        ("block", preflight["blocks"]), ("warn", preflight["warns"]),
    )
    for severity, evidence in groups:
        for message in evidence:
            prefix, _, _ = message.partition(":")
            code = prefix if re.fullmatch(r"[A-Z][A-Z_0-9]+", prefix) else "PREFLIGHT_FINDING"
            findings.append(RevisionFinding(
                code=code, severity=severity, revision=revision, evidence=message,
                suggested_correction="Review the cited issue, then verify it after applying the chosen edits.",
            ))
    return {
        "base_revision": revision,
        "would_be_revision": dry_run["would_be_revision"],
        "impact": dry_run["impact"],
        "assessment_scope": "base_revision",
        "impact_is_provisional": True,
        "technical_findings": [finding.model_dump(mode="json") for finding in findings],
        "creative_review": "pending",
        "proposed_patch": {**patch, "dry_run": False},
    }

"""P05 Studio approval state persisted per project/revision."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from vidcraft.domain.errors import err
from vidcraft.settings import Settings
from vidcraft.storage.locks import project_lock
from vidcraft.storage.project_id import validate_project_id
from vidcraft.storage.store import dot_dir, load_project, write_json

StudioDecision = Literal["approved", "changes_requested"]


def studio_state_path(settings: Settings, project_id: str) -> Path:
    return dot_dir(settings, project_id) / "studio_state.json"


def _read_state(settings: Settings, project_id: str) -> dict[str, Any]:
    path = studio_state_path(settings, project_id)
    if not path.is_file():
        return {"schema_version": 1, "approvals": {}}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — corrupted UI state must not brick projects
        return {"schema_version": 1, "approvals": {}}
    if not isinstance(raw, dict):
        return {"schema_version": 1, "approvals": {}}
    approvals = raw.get("approvals")
    if not isinstance(approvals, dict):
        approvals = {}
    return {"schema_version": 1, "approvals": approvals}


def get_approval(
    settings: Settings,
    project_id: str,
    revision: int | None = None,
) -> dict[str, Any] | None:
    validate_project_id(project_id)
    current = load_project(settings, project_id)
    rev = int(current.revision if revision is None else revision)
    state = _read_state(settings, project_id)
    entry = state["approvals"].get(str(rev))
    return dict(entry) if isinstance(entry, dict) else None


def set_approval(
    settings: Settings,
    project_id: str,
    revision: int,
    *,
    decision: StudioDecision,
    reviewer: str,
    notes: str = "",
) -> dict[str, Any]:
    validate_project_id(project_id)
    if decision not in ("approved", "changes_requested"):
        raise err("SCHEMA", "decision must be approved|changes_requested",
                  location={"decision": decision})
    clean_reviewer = (reviewer or "Studio Reviewer").strip()[:128] or "Studio Reviewer"
    clean_notes = (notes or "").strip()[:4000]
    with project_lock(settings, project_id):
        try:
            project = load_project(settings, project_id)
        except FileNotFoundError:
            raise err("NOT_FOUND", f"Project {project_id} not found",
                      location={"project_id": project_id}) from None
        from vidcraft.storage.store import list_revisions

        rev = int(revision)
        if rev != project.revision and rev not in set(list_revisions(settings, project_id)):
            raise err("NOT_FOUND", f"Revision {rev} not found",
                      location={"project_id": project_id, "revision": rev})
        state = _read_state(settings, project_id)
        entry = {
            "revision": rev,
            "decision": decision,
            "approved": decision == "approved",
            "reviewer": clean_reviewer,
            "notes": clean_notes,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        state["approvals"][str(rev)] = entry
        write_json(studio_state_path(settings, project_id), state)
    return entry


def approval_required(settings: Settings, project_id: str, revision: int) -> dict[str, Any] | None:
    approval = get_approval(settings, project_id, revision)
    if approval and approval.get("decision") == "approved":
        return approval
    return None


__all__ = [
    "StudioDecision",
    "approval_required",
    "get_approval",
    "set_approval",
    "studio_state_path",
]

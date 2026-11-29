"""Minimal job store (M1): sync jobs complete immediately. API stable for async later.

Master §11: job.submit returns handle; job.get/job.cancel poll.
M1 runs render inline, so jobs are recorded as completed with artifacts.
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from vidcraft.settings import Settings


def _jobs_path(s: Settings, project_id: str) -> Path:
    return s.project_dir(project_id) / "meta" / "jobs.json"


def _load(s: Settings, project_id: str) -> dict[str, Any]:
    p = _jobs_path(s, project_id)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _save(s: Settings, project_id: str, jobs: dict[str, Any]) -> None:
    from vidcraft.storage.store import write_json

    write_json(_jobs_path(s, project_id), jobs)


def submit_completed(s: Settings, project_id: str, job_type: str, artifacts: dict,
                     revision: int = 0) -> dict:
    jobs = _load(s, project_id)
    jid = f"job_{uuid.uuid4().hex[:8]}"
    rec = {"job_id": jid, "type": job_type, "project_id": project_id,
           "revision": revision, "status": "completed",
           "progress": {"done": 1, "total": 1}, "artifacts": artifacts, "warnings": []}
    jobs[jid] = rec
    _save(s, project_id, jobs)
    return rec


def get_job(s: Settings, project_id: str, job_id: str) -> dict:
    jobs = _load(s, project_id)
    if job_id not in jobs:
        from vidcraft.domain.errors import err as _err

        raise _err("NOT_FOUND", f"Job {job_id} not found", location={"job_id": job_id})
    return jobs[job_id]


def cancel_job(s: Settings, project_id: str, job_id: str) -> dict:
    jobs = _load(s, project_id)
    rec = jobs.get(job_id)
    if rec is None:
        from vidcraft.domain.errors import err as _err

        raise _err("NOT_FOUND", f"Job {job_id} not found", location={"job_id": job_id})
    if rec.get("status") == "completed":
        return {"job_id": job_id, "status": "completed", "cancelled": False,
                "note": "sync M1 jobs finish inline; nothing to cancel"}
    rec["status"] = "cancelled"
    _save(s, project_id, jobs)
    return {"job_id": job_id, "status": "cancelled", "cancelled": True}

"""Durable timeline-patch idempotency journal (P0-02).

``(project_id, request_id) -> {ops_hash, base_revision, result}`` persisted
under ``.vidcraft/idempotency/<request_id>.json`` with atomic writes.

Contract:
* identical ``request_id`` + identical ops hash -> replay the stored result,
  no new revision is created;
* identical ``request_id`` + different ops hash -> IDEMPOTENCY_CONFLICT;
* ``dry_run`` results are never recorded as commits.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from vidcraft.settings import Settings


def _safe_request_id(request_id: str) -> str:
    # Filesystem-safe encoding: fixed-length hash keeps lookup O(1) and
    # avoids separator/escape issues in caller-supplied ids.
    return hashlib.sha256(request_id.encode("utf-8")).hexdigest()[:48]


def canonical_ops_hash(ops: list[Any]) -> str:
    def _norm(op: Any) -> Any:
        if hasattr(op, "model_dump"):
            return op.model_dump(mode="json")
        if isinstance(op, dict):
            return {k: _norm(v) for k, v in sorted(op.items())}
        if isinstance(op, list):
            return [_norm(v) for v in op]
        return op

    payload = json.dumps(_norm(ops), sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _journal_dir(s: Settings, project_id: str) -> Path:
    from vidcraft.storage.store import dot_dir

    d = dot_dir(s, project_id) / "idempotency"
    d.mkdir(parents=True, exist_ok=True)
    return d


def lookup(s: Settings, project_id: str, request_id: str) -> dict[str, Any] | None:
    if not request_id:
        return None
    p = _journal_dir(s, project_id) / f"{_safe_request_id(request_id)}.json"
    if not p.exists():
        return None
    try:
        rec = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — corrupt journal entry: treat as miss
        return None
    if rec.get("request_id") != request_id:
        return None
    return rec


def record(
    s: Settings,
    project_id: str,
    request_id: str,
    ops_hash: str,
    base_revision: int,
    result: dict[str, Any],
) -> None:
    """Persist a committed result. Failures here must not fail the commit."""
    if not request_id:
        return
    try:
        from vidcraft.storage.store import write_json

        p = _journal_dir(s, project_id) / f"{_safe_request_id(request_id)}.json"
        write_json(p, {
            "request_id": request_id,
            "ops_hash": ops_hash,
            "base_revision": base_revision,
            "result": result,
        })
    except Exception:  # noqa: BLE001
        pass

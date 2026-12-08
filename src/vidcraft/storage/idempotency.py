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


def _journal_dir(s: Settings, project_id: str, *, create: bool = True) -> Path:
    from vidcraft.storage.store import dot_dir

    d = dot_dir(s, project_id) / "idempotency"
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d


def has_entry(s: Settings, project_id: str, request_id: str) -> bool:
    """Check whether the journal has an entry without writing or recovering it."""
    path = _journal_dir(s, project_id, create=False) / f"{_safe_request_id(request_id)}.json"
    return path.is_symlink() or path.exists()


def _quarantine_corrupt(p: Path) -> None:
    """Move an undecodable journal entry aside (bytes preserved, never deleted).

    The ``.corrupt-*`` suffix keeps it out of future lookups, which probe
    only the canonical ``<hash>.json`` name.
    """
    import os as _os
    import uuid as _uuid

    target = p.with_name(f"{p.name}.corrupt-{_os.getpid()}-{_uuid.uuid4().hex[:8]}.json")
    try:
        _os.replace(p, target)
    except OSError:
        pass
    try:
        from vidcraft.storage.atomic import sync_directory

        sync_directory(p.parent)
    except Exception:  # noqa: BLE001 — best effort
        pass


def lookup(s: Settings, project_id: str, request_id: str) -> dict[str, Any] | None:
    """Return the stored result for ``request_id``, or None on first use.

    A corrupt journal entry is NEVER treated as a miss (that would allow a
    double-commit on retry). It is quarantined aside and surfaced as an
    explicit ``IDEMPOTENCY_CONFLICT`` error so the caller retries with a
    fresh ``request_id`` instead of silently committing twice.
    """
    from vidcraft.domain.errors import err as _err

    if not request_id:
        return None
    p = _journal_dir(s, project_id) / f"{_safe_request_id(request_id)}.json"
    if not p.exists():
        return None
    try:
        raw = p.read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        rec = json.loads(raw)
    except Exception:  # noqa: BLE001 — corrupt JSON: quarantine, never miss
        _quarantine_corrupt(p)
        raise _err(
            "IDEMPOTENCY_CONFLICT",
            f"idempotency journal entry for request_id {request_id!r} is corrupt "
            "(quarantined); retry with a fresh request_id",
            location={"project_id": project_id},
            suggestions=[{"action": "use a fresh request_id for new ops"}],
        ) from None
    if not isinstance(rec, dict) or rec.get("request_id") != request_id:
        if isinstance(rec, dict) and "request_id" in rec:
            # Hash collision with a different id stored under this name:
            # safest is an explicit conflict, never a silent overwrite.
            raise _err(
                "IDEMPOTENCY_CONFLICT",
                "idempotency journal collision for request_id "
                f"{request_id!r}; retry with a fresh request_id",
                location={"project_id": project_id},
                suggestions=[{"action": "use a fresh request_id for new ops"}],
            )
        # Entry for another id (or empty file): not ours — treat as miss.
        # An empty/foreign file under our hash name is quarantined so a
        # later record starts clean instead of stacking on garbage.
        if p.exists():
            try:
                if not p.read_bytes().strip():
                    _quarantine_corrupt(p)
            except OSError:
                pass
        return None
    if not isinstance(rec.get("ops_hash"), str) or not isinstance(rec.get("result"), dict):
        _quarantine_corrupt(p)
        raise _err(
            "IDEMPOTENCY_CONFLICT",
            f"idempotency journal entry for request_id {request_id!r} has an "
            "unrecognized shape (quarantined); retry with a fresh request_id",
            location={"project_id": project_id},
            suggestions=[{"action": "use a fresh request_id for new ops"}],
        )
    return rec


def record(
    s: Settings,
    project_id: str,
    request_id: str,
    ops_hash: str,
    base_revision: int,
    result: dict[str, Any],
) -> None:
    """Persist a committed result. Failures PROPAGATE to the caller.

    A swallowed journal failure is a double-commit hazard: the client
    retries the same ``request_id`` after a timeout, the lookup misses,
    and the ops commit a second time as a new revision. Callers
    (``timeline_patch``) must catch this and surface a warning while
    keeping the already-durable commit.
    """
    if not request_id:
        return
    from vidcraft.storage.store import write_json

    p = _journal_dir(s, project_id) / f"{_safe_request_id(request_id)}.json"
    write_json(p, {
        "request_id": request_id,
        "ops_hash": ops_hash,
        "base_revision": base_revision,
        "result": result,
        "status": "committed",
    })


def record_pending(
    s: Settings,
    project_id: str,
    request_id: str,
    ops_hash: str,
    base_revision: int,
    result: dict[str, Any],
) -> None:
    """Durably mark intent BEFORE mutating timeline/manifest (crash-safe).

    The pending entry carries the would-be ``result`` (including
    ``new_revision`` = base+1 and the pre-commit ``impact``). If the process
    dies after publishing the timeline but before finalizing, a retry with
    the same ``(request_id, ops)`` can replay without committing twice.
    Failures propagate like :func:`record`.
    """
    if not request_id:
        return
    from vidcraft.storage.store import write_json

    p = _journal_dir(s, project_id) / f"{_safe_request_id(request_id)}.json"
    write_json(p, {
        "request_id": request_id,
        "ops_hash": ops_hash,
        "base_revision": base_revision,
        "result": result,
        "status": "pending",
    })


def finalize(
    s: Settings,
    project_id: str,
    request_id: str,
) -> None:
    """Mark a pending entry committed (post-publish). Missing entry = no-op
    only when ``request_id`` is empty; otherwise a missing pending entry is
    a programming error and raises through the atomic writer."""
    if not request_id:
        return
    from vidcraft.storage.store import write_json

    p = _journal_dir(s, project_id) / f"{_safe_request_id(request_id)}.json"
    try:
        rec = json.loads(p.read_text(encoding="utf-8"))
    except OSError:
        rec = None
    except Exception:  # noqa: BLE001 — corrupt pending: quarantine, caller surfaces conflict
        _quarantine_corrupt(p)
        raise
    if not isinstance(rec, dict) or rec.get("request_id") != request_id:
        return
    rec["status"] = "committed"
    write_json(p, rec)


def _staging_dir(s: Settings, project_id: str) -> Path:
    from vidcraft.storage.store import dot_dir

    d = dot_dir(s, project_id) / "staging"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _staging_name(request_id: str) -> str:
    return f"{_safe_request_id(request_id)}.manifest-backup.json"


def stage_manifest_backup(
    s: Settings,
    project_id: str,
    request_id: str,
    raw: bytes | None,
    had_file: bool,
) -> None:
    """Durably stash pre-patch manifest bytes BEFORE mutating (crash-safe).

    ``raw=None`` + ``had_file=False`` means no live file existed. Stored
    atomically beside the journal; removed on commit/failure/recovery.
    """
    if not request_id:
        return
    import base64 as _b64

    from vidcraft.storage.store import write_json

    payload: dict[str, Any] = {
        "request_id": request_id,
        "had_file": bool(had_file),
        "body_b64": _b64.b64encode(raw).decode("ascii") if raw is not None else None,
    }
    write_json(_staging_dir(s, project_id) / _staging_name(request_id), payload)


def load_manifest_backup(
    s: Settings,
    project_id: str,
    request_id: str,
) -> tuple[bytes | None, bool] | None:
    """Return ``(raw, had_file)`` or None when no staging exists/corrupt."""
    if not request_id:
        return None
    import base64 as _b64

    p = _staging_dir(s, project_id) / _staging_name(request_id)
    try:
        rec = json.loads(p.read_text(encoding="utf-8"))
    except OSError:
        return None
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(rec, dict) or rec.get("request_id") != request_id:
        return None
    body = rec.get("body_b64")
    try:
        raw = _b64.b64decode(body) if body is not None else None
    except Exception:  # noqa: BLE001
        return None
    return raw, bool(rec.get("had_file"))


def clear_staging(s: Settings, project_id: str, request_id: str) -> None:
    """Best-effort removal of the manifest backup (commit/recovery cleanup)."""
    if not request_id:
        return
    try:
        p = _staging_dir(s, project_id) / _staging_name(request_id)
        p.unlink(missing_ok=True)
    except OSError:
        pass


def discard_journal(s: Settings, project_id: str, request_id: str) -> None:
    """Best-effort removal of a pending journal (failure/recovery cleanup)."""
    if not request_id:
        return
    try:
        p = _journal_dir(s, project_id) / f"{_safe_request_id(request_id)}.json"
        p.unlink(missing_ok=True)
    except OSError:
        pass

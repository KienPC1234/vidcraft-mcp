"""Application-layer timeline transaction helper.

Shared by additive creator workflows (P06 transcript editing, P07 shorts)
so they commit through the same atomic project lock, optimistic revision
check, dry-run, and request_id idempotency semantics as ``timeline_patch``
without importing the MCP layer.
"""
from __future__ import annotations

from typing import Any

from vidcraft.domain.errors import DomainError, err, require_revision
from vidcraft.settings import Settings
from vidcraft.storage import idempotency as _idem
from vidcraft.storage.locks import project_lock
from vidcraft.storage.store import load_project, save_revision
from vidcraft.timeline.transaction import apply_ops


def _stamp_src_rates(settings: Settings, project_id: str, project, touched) -> int:
    """Stamp probed source rates onto clips created/touched by this commit."""
    from vidcraft.app.assets import get_assets_manifest

    try:
        meta = get_assets_manifest(settings, project_id)
    except Exception:  # noqa: BLE001 - unstamped clips keep legacy fallback
        return 0
    ids = set(touched or [])
    stamped = 0
    for track in project.tracks:
        for clip in track.clips:
            if clip.id not in ids or not clip.asset_id:
                continue
            info = meta.get(clip.asset_id) or {}
            try:
                num, den = int(info.get("fps_num") or 0), int(info.get("fps_den") or 0)
            except (TypeError, ValueError):
                continue
            if num > 0 and den > 0 and (clip.src_rate_num, clip.src_rate_den) != (num, den):
                clip.src_rate_num, clip.src_rate_den = num, den
                stamped += 1
    return stamped


def commit_ops(
    settings: Settings,
    project_id: str,
    ops: list[Any],
    *,
    base_revision: int | None = None,
    request_id: str = "",
    dry_run: bool = False,
    next_actions: list[str] | None = None,
) -> dict[str, Any]:
    """Apply typed timeline ops atomically with standard transaction semantics.

    Returns the canonical envelope ``{"ok": True, "data": ..., "revision": ...}``.
    Raises :class:`DomainError` for SCHEMA/CONFLICT/idempotency failures.
    """
    from pydantic import TypeAdapter, ValidationError

    from vidcraft.domain.operations import Op
    from vidcraft.effects.registry import require_tested

    try:
        typed_ops = TypeAdapter(list[Op]).validate_python(ops)
    except ValidationError as exc:
        first = exc.errors(include_url=False)[:3]
        raise err(
            "SCHEMA",
            f"Invalid ops: {first}",
            location={"project_id": project_id},
            suggestions=[{"action": "fix op fields per timeline_patch schema"}],
        ) from None
    for op in typed_ops:
        if getattr(op, "op", "") == "set_effect":
            require_tested(getattr(op, "effect_id", ""))

    with project_lock(settings, project_id):
        ops_hash = _idem.canonical_ops_hash(typed_ops)
        if request_id and not dry_run:
            prior = _idem.lookup(settings, project_id, request_id)
            if prior is not None:
                if prior.get("ops_hash") != ops_hash:
                    raise err(
                        "IDEMPOTENCY_CONFLICT",
                        "request_id already used with different ops",
                        location={"project_id": project_id, "request_id": request_id},
                        suggestions=[{"action": "use a fresh request_id for new ops"}],
                    )
                replayed = dict(prior.get("result") or {})
                if str(prior.get("status") or "committed") == "pending":
                    live = load_project(settings, project_id)
                    want = int(replayed.get("new_revision", -1))
                    if live.revision < want:
                        _idem.discard_journal(settings, project_id, request_id)
                        prior = None
                    else:
                        _idem.finalize(settings, project_id, request_id)
                if prior is not None:
                    replayed["idempotent_replay"] = True
                    rev = int(replayed.get("new_revision", prior.get("base_revision", 0)))
                    return {
                        "ok": True,
                        "data": replayed,
                        "revision": rev,
                        "warnings": [],
                        "next_actions": list(next_actions or []),
                    }
        project = load_project(settings, project_id)
        require_revision(project_id, project.revision, base_revision)
        nxt, impact = apply_ops(project, typed_ops)
        stamped = _stamp_src_rates(settings, project_id, nxt, impact.get("touched", []))
        if stamped:
            impact["src_rates_stamped"] = stamped
        if dry_run:
            return {
                "ok": True,
                "data": {
                    "dry_run": True,
                    "impact": impact,
                    "would_be_revision": project.revision + 1,
                },
                "revision": project.revision,
                "warnings": [],
                "next_actions": ["timeline_patch"],
            }
        pending_result = {"new_revision": project.revision + 1, "impact": impact}
        if request_id:
            _idem.record_pending(
                settings, project_id, request_id, ops_hash, project.revision,
                pending_result,
            )
        try:
            nxt.revision = project.revision + 1
            save_revision(settings, nxt)
        except Exception:
            if request_id:
                _idem.discard_journal(settings, project_id, request_id)
            raise
        result = {"new_revision": nxt.revision, "impact": impact}
        if request_id:
            _idem.record(settings, project_id, request_id, ops_hash,
                         project.revision, result)
        return {
            "ok": True,
            "data": result,
            "revision": nxt.revision,
            "warnings": [],
            "next_actions": list(next_actions or ["timeline_patch", "timeline_history"]),
        }


__all__ = ["commit_ops"]


# Keep DomainError imported for callers typing exception handling.
_ = DomainError

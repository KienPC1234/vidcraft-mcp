"""Application-layer timeline transaction engine.

Shared by the MCP ``timeline_patch`` tool and additive creator workflows
(transcript editing, podcast shorts) so both commit through the same atomic
project lock, optimistic revision check, dry-run validation, request_id
idempotency journal, sequence/trust/model checks and asset-manifest
transaction semantics. The MCP layer owns only request parsing and the error
envelope; no MCP imports live here.
"""
from __future__ import annotations

import copy
import json
from typing import Any

from vidcraft.domain.errors import DomainError, err, require_revision
from vidcraft.settings import Settings
from vidcraft.storage import idempotency as _idem
from vidcraft.storage.locks import project_lock
from vidcraft.storage.project_id import validate_project_id
from vidcraft.storage import store as _store

_DEFAULT_NEXT_ACTIONS = ["timeline_patch", "timeline_history"]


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


def _load_project_for_patch(settings: Settings, project_id: str, base_revision: int | None):
    try:
        project = _store.load_project(settings, project_id)
    except FileNotFoundError:
        raise err(
            "NOT_FOUND", "Project does not exist in this workspace",
            location={"project_id": project_id},
            suggestions=[{"action": "project_list"}],
        ) from None
    require_revision(project_id, project.revision, base_revision)
    return project


def _restore_staged_manifest(settings: Settings, project_id: str, request_id: str) -> None:
    """Best-effort rollback of a pre-publish manifest mutation (crash recovery)."""
    try:
        from vidcraft.app.service import save_assets_manifest as _save_manifest
        from vidcraft.storage.store import dot_dir as _dot

        staged = _idem.load_manifest_backup(settings, project_id, request_id)
        if staged is not None:
            raw, had = staged
            live_assets = _dot(settings, project_id) / "assets.json"
            if had and raw is not None:
                _save_manifest(settings, project_id, json.loads(raw.decode("utf-8")))
            elif not had:
                try:
                    live_assets.unlink()
                except OSError:
                    pass
    except Exception:  # noqa: BLE001 - best effort recovery
        pass


def _legacy_typed_ops_hash(ops: list[Any]) -> str | None:
    """Hash pre-Phase-2 ``commit_ops`` journals used (validated typed ops).

    Old records hashed ``TypeAdapter(list[Op]).validate_python(ops)`` which
    includes model defaults, while the shared engine hashes raw input ops.
    Accept the legacy digest on replay so existing request_ids keep working.
    """
    try:
        from pydantic import TypeAdapter

        from vidcraft.domain.operations import Op

        typed = TypeAdapter(list[Op]).validate_python(ops)
        # Compatibility with journals written before SetTransition gained the
        # optional ``params`` field: old typed dumps omitted default params.
        legacy_ops = []
        for op in typed:
            dumped = op.model_dump(mode="json")
            if dumped.get("op") == "set_transition" and not dumped.get("params"):
                dumped.pop("params", None)
            legacy_ops.append(dumped)
        return _idem.canonical_ops_hash(legacy_ops)
    except Exception:  # noqa: BLE001 - unvalidatable input has no legacy record
        return None


def _idempotent_replay(
    settings: Settings,
    project_id: str,
    request_id: str,
    ops_hash: str,
    next_actions: list[str],
    *,
    legacy_hashes: tuple[str, ...] = (),
) -> dict[str, Any] | None:
    """Return a replay envelope when ``request_id`` was already committed."""
    prior = _idem.lookup(settings, project_id, request_id)
    if prior is None:
        return None
    accepted = {ops_hash, *legacy_hashes}
    if prior.get("ops_hash") not in accepted:
        raise err(
            "IDEMPOTENCY_CONFLICT",
            "request_id already used with different ops",
            location={"project_id": project_id, "request_id": request_id},
            suggestions=[{"action": "use a fresh request_id for new ops"}],
        )
    status = str(prior.get("status") or "committed")
    if status == "pending":
        # Crash between intent-publish and finalize: same id+ops. If the live
        # timeline already reached the intended revision, the commit happened
        # — finalize now and replay without a second commit. Else the crash
        # hit before any publish — restore the durable manifest backup (if
        # any), discard the stale pending entry and fall through to commit.
        try:
            live = _store.load_project(settings, project_id)
            live_rev = int(live.revision)
        except Exception:  # noqa: BLE001
            live_rev = -1
        want = int((prior.get("result") or {}).get("new_revision", -1))
        if want >= 0 and live_rev >= want:
            try:
                _idem.finalize(settings, project_id, request_id)
            except Exception:  # noqa: BLE001 — replay stands
                pass
            _idem.clear_staging(settings, project_id, request_id)
            replayed = dict(prior.get("result") or {})
            replayed["idempotent_replay"] = True
            rev = int(replayed.get("new_revision", prior.get("base_revision", 0)))
            return _envelope(replayed, rev, next_actions=next_actions)
        _restore_staged_manifest(settings, project_id, request_id)
        _idem.clear_staging(settings, project_id, request_id)
        _idem.discard_journal(settings, project_id, request_id)
        return None
    replayed = dict(prior.get("result") or {})
    replayed["idempotent_replay"] = True
    rev = int(replayed.get("new_revision", prior.get("base_revision", 0)))
    return _envelope(replayed, rev, next_actions=next_actions)


def _envelope(data: dict, revision: int, *, warnings: list | None = None,
              next_actions: list[str] | None = None) -> dict[str, Any]:
    return {
        "ok": True,
        "data": data,
        "revision": int(revision),
        "warnings": list(warnings or []),
        "next_actions": list(next_actions or []),
    }


def execute_timeline_transaction(
    settings: Settings,
    project_id: str,
    ops: list[Any],
    *,
    base_revision: int | None = None,
    request_id: str = "",
    dry_run: bool = False,
    next_actions: list[str] | None = None,
    trust_store: Any = None,
    expand_srt: bool = True,
    max_ops: int | None = None,
    require_base_revision: bool = False,
    review_on_commit: bool = False,
) -> dict[str, Any]:
    """Validate and atomically commit typed timeline ops.

    Shared by every caller. Raises :class:`DomainError` on schema, conflict,
    policy or transaction failures; callers that need an MCP envelope catch it.
    """
    from pydantic import TypeAdapter, ValidationError

    from vidcraft.app.assets import apply_asset_edits, expand_import_srt
    from vidcraft.domain.operations import Op
    from vidcraft.effects.registry import require_tested
    from vidcraft.timeline.transaction import apply_ops

    actions = list(next_actions if next_actions is not None else _DEFAULT_NEXT_ACTIONS)
    dry_actions = ["timeline_patch"]
    validate_project_id(project_id)
    if require_base_revision and base_revision is None:
        raise err(
            "SCHEMA", "base_revision is required for timeline edits",
            location={"project_id": project_id},
            suggestions=[{"action": "pass the revision returned by timeline_get"}],
        )
    store = trust_store
    if store is None:
        from vidcraft.codevideo.trust import TrustStore

        store = TrustStore()

    with project_lock(settings, project_id):
        ops_hash = ""
        if request_id and not dry_run:
            ops_hash = _idem.canonical_ops_hash(ops)
            legacy_hashes: list[str] = []
            legacy = _legacy_typed_ops_hash(ops)
            if legacy is not None and legacy != ops_hash:
                legacy_hashes.append(legacy)
            replay = _idempotent_replay(
                settings, project_id, request_id, ops_hash, actions,
                legacy_hashes=tuple(legacy_hashes),
            )
            if replay is not None:
                return replay

        project = _load_project_for_patch(settings, project_id, base_revision)
        raw_ops: list[Any] = []
        srt_cues = 0
        for op in ops:
            if expand_srt and isinstance(op, dict) and op.get("op") == "import_srt":
                expanded, _skipped = expand_import_srt(settings, project_id, op)
                raw_ops.extend(expanded)
                srt_cues += len(expanded)
            else:
                raw_ops.append(op)
        if max_ops is not None and len(raw_ops) > int(max_ops):
            raise err(
                "SCHEMA",
                f"Patch too large ({len(raw_ops)} ops > {int(max_ops)}); "
                "split into smaller patches",
                suggestions=[{"action": f"send at most {int(max_ops)} ops per timeline_patch"}],
            )
        try:
            typed_ops: list[Op] = TypeAdapter(list[Op]).validate_python(raw_ops)
        except ValidationError as ve:
            raise err(
                "SCHEMA",
                f"Invalid ops: {ve.errors(include_url=False, include_input=False)[:3]}",
                location={"project_id": project_id},
                suggestions=[{"action": "fix op fields per timeline_patch schema"}],
            ) from None
        for op in typed_ops:
            if op.op == "set_effect":
                require_tested(op.effect_id)
        for op in typed_ops:
            if op.op in ("add_vcm_clip", "set_vcm_module"):
                module_hash = getattr(op, "module_hash", "")
                if not store.is_trusted(module_hash):
                    raise err(
                        "VCM_UNTRUSTED",
                        "module hash is not trusted; request trust and approve it in the CLI",
                        location={"module_hash": module_hash},
                        suggestions=[
                            {"action": "codevideo trust_request"},
                            {"action": "run: vidcraft codevideo trust <hash>"},
                        ],
                    )

        nxt, impact = apply_ops(project, typed_ops)
        from vidcraft.render.model_slots import validate_edited_model_clips

        validate_edited_model_clips(settings, nxt, store, impact["touched"])
        stamped = _stamp_src_rates(settings, project_id, nxt, impact.get("touched", []))
        if stamped:
            impact["src_rates_stamped"] = stamped
        if srt_cues:
            impact["srt_cues_imported"] = srt_cues
        from vidcraft.app import sequences as _seq
        from vidcraft.domain.sequences import collect_refs as _collect_refs

        _seq.check_project(settings, nxt)
        impact["sequence_refs"] = sorted(_collect_refs(nxt))
        if dry_run:
            apply_asset_edits(settings, project_id, impact["asset_edits"], dry_run=True)
            return _envelope(
                {"dry_run": True, "impact": impact,
                 "would_be_revision": project.revision + 1},
                project.revision, next_actions=dry_actions,
            )

        # A2: a commit may touch TWO durable files (live assets.json via
        # apply_asset_edits, then timeline snapshots via save_revision). A
        # crash between them leaves the manifest ahead of the timeline, and
        # revert would restore the wrong era. Snapshot pre-patch state first;
        # if save_revision fails, roll the manifest back so timeline + manifest
        # stay jointly at the pre-patch revision (all-or-nothing).
        from vidcraft.app.service import get_assets_manifest, save_assets_manifest
        from vidcraft.storage.store import dot_dir as _dot_dir

        live_assets = _dot_dir(settings, project_id) / "assets.json"
        manifest_backup = copy.deepcopy(get_assets_manifest(settings, project_id))
        manifest_had_file = live_assets.exists()
        live_timeline = _dot_dir(settings, project_id) / "timeline.json"
        try:
            timeline_backup: bytes | None = live_timeline.read_bytes()
        except OSError:
            timeline_backup = None
        manifest_raw: bytes | None = None
        if manifest_had_file:
            try:
                manifest_raw = live_assets.read_bytes()
            except OSError:
                manifest_raw = None
        pending_result = {"new_revision": project.revision + 1, "impact": impact}
        if request_id and not dry_run:
            try:
                _idem.record_pending(
                    settings, project_id, request_id,
                    ops_hash or _idem.canonical_ops_hash(ops),
                    base_revision if base_revision is not None else project.revision,
                    pending_result,
                )
                _idem.stage_manifest_backup(
                    settings, project_id, request_id,
                    manifest_raw, manifest_had_file,
                )
            except Exception as exc:
                raise err(
                    "INTERNAL",
                    f"idempotency intent not recorded ({exc}); "
                    "retry with a fresh request_id",
                    suggestions=[{"action": "retry with a fresh request_id"}],
                ) from exc
        try:
            manifest_touched = apply_asset_edits(
                settings, project_id, impact.get("asset_edits", []))
            nxt.revision = project.revision + 1
            _store.save_revision(settings, nxt)
        except Exception:
            # Roll back manifest + timeline BEFORE clearing the pending journal
            # and staged backup: a crash mid-rollback must leave the recovery
            # record intact for the next attempt.
            try:
                if manifest_had_file or manifest_backup:
                    save_assets_manifest(settings, project_id, manifest_backup)
                else:
                    try:
                        live_assets.unlink()
                    except OSError:
                        pass
            except Exception:  # noqa: BLE001 — rollback best effort
                pass
            try:
                _store.load_project(settings, project_id)
            except Exception:  # noqa: BLE001
                if timeline_backup is not None:
                    try:
                        from vidcraft.storage.store import _atomic_write_text as _awt

                        _awt(live_timeline, timeline_backup.decode("utf-8"))
                    except Exception:  # noqa: BLE001
                        try:
                            live_timeline.write_bytes(timeline_backup)
                        except OSError:
                            pass
            if request_id and not dry_run:
                _idem.clear_staging(settings, project_id, request_id)
                _idem.discard_journal(settings, project_id, request_id)
            raise
        if manifest_touched:
            impact["asset_stacks_updated"] = manifest_touched
        result = {"new_revision": nxt.revision, "impact": impact}
        journal_warning = ""
        if request_id:
            try:
                _idem.record(
                    settings, project_id, request_id,
                    ops_hash or _idem.canonical_ops_hash(ops),
                    base_revision if base_revision is not None else project.revision,
                    result,
                )
                _idem.clear_staging(settings, project_id, request_id)
            except Exception as exc:  # noqa: BLE001 — commit is durable; surface, don't fail it
                journal_warning = (
                    "idempotency journal not recorded "
                    f"({exc}); retrying this request_id may commit again "
                    "— use a fresh request_id")[:300]
                import sys as _sys

                print(f"warn: {journal_warning}", file=_sys.stderr)
        final_actions = _review_actions() if review_on_commit else actions
        if journal_warning:
            return _envelope(result, nxt.revision, warnings=[journal_warning],
                             next_actions=final_actions)
        return _envelope(result, nxt.revision, next_actions=final_actions)


def _review_actions() -> list[str]:
    return ["render_storyboard", "render_preview", "qa_inspect"]


def commit_ops(
    settings: Settings,
    project_id: str,
    ops: list[Any],
    *,
    base_revision: int | None = None,
    request_id: str = "",
    dry_run: bool = False,
    next_actions: list[str] | None = None,
    trust_store: Any = None,
) -> dict[str, Any]:
    """Apply typed timeline ops atomically with standard transaction semantics.

    Returns the canonical envelope ``{"ok": True, "data": ..., "revision": ...}``.
    Raises :class:`DomainError` for SCHEMA/CONFLICT/idempotency failures.
    """
    return execute_timeline_transaction(
        settings, project_id, ops, base_revision=base_revision,
        request_id=request_id, dry_run=dry_run, next_actions=next_actions,
        trust_store=trust_store,
    )


__all__ = ["commit_ops", "execute_timeline_transaction"]

# Keep DomainError imported for callers typing exception handling.
_ = DomainError

"""Timeline/patch/history/job/op-catalog tools."""
from __future__ import annotations

from pydantic import TypeAdapter, ValidationError

from .common import fail, ok


def timeline_get_impl(settings, project_id: str, summary: bool = True) -> dict:
    from vidcraft.storage.store import load_project

    try:
        p = load_project(settings, project_id)
        if summary:
            tracks = []
            for t in p.tracks:
                spans = []
                for c in t.clips[:200]:
                    span = {"id": c.id, "start": c.start_frame,
                            "dur": c.duration_frames, "enabled": c.enabled}
                    if c.vcm is not None:
                        span["vcm"] = {
                            "module_id": c.vcm.module_id,
                            "module_hash": c.vcm.module_hash,
                            "entrypoint": c.vcm.entrypoint,
                        }
                    spans.append(span)
                tracks.append({"id": t.id, "type": t.type, "clips": len(t.clips),
                               "clip_list": spans, "truncated": len(t.clips) > 200})
            return ok({"project_id": p.project_id, "revision": p.revision,
                        "duration_frames": p.duration_frames(),
                        "tracks": tracks,
                        "transitions": [{"id": tr.id, "left": tr.left_clip_id,
                                         "right": tr.right_clip_id,
                                         "dur": tr.duration_frames}
                                        for tr in p.transitions[:100]],
                        "markers": (p.markers or [])[:50],
                        "multicam_groups": len(p.multicam_groups or [])}, p.revision)
        return ok(p.model_dump(), p.revision)
    except Exception as e:  # noqa: BLE001
        return fail(e)


def _stamp_src_rates(settings, project_id, nxt, touched) -> int:
    """Stamp asset probe rates onto touched clips (P1-01 source timebase).

    The transaction stays pure by design, so rate enrichment happens here
    at the commit boundary: only clips touched by this patch are stamped,
    and only when the asset manifest carries a probed rate. Untouched
    legacy clips keep their stored values (no snapshot churn on upgrade).
    VFR sources stamp their container average — the best single rate;
    exact per-frame mapping uses explicit PTS tables in timemap.
    Returns the number of clips stamped.
    """
    from vidcraft.app.service import get_assets_manifest

    try:
        meta = get_assets_manifest(settings, project_id)
    except Exception:  # noqa: BLE001 — unstamped clips keep legacy fallback
        return 0
    ids = set(touched or [])
    stamped = 0
    for t in nxt.tracks:
        for c in t.clips:
            if c.id not in ids or not c.asset_id:
                continue
            info = meta.get(c.asset_id) or {}
            try:
                num, den = int(info.get("fps_num") or 0), int(info.get("fps_den") or 0)
            except (TypeError, ValueError):
                continue
            if num > 0 and den > 0 and (c.src_rate_num, c.src_rate_den) != (num, den):
                c.src_rate_num, c.src_rate_den = num, den
                stamped += 1
    return stamped


def timeline_patch_impl(settings, trust_store, inp) -> dict:
    from vidcraft.app.service import apply_asset_edits, expand_import_srt
    from vidcraft.domain.errors import err
    from vidcraft.domain.operations import Op
    from vidcraft.effects.registry import require_tested
    from vidcraft.storage import idempotency as _idem
    from vidcraft.storage.locks import project_lock
    from vidcraft.storage.project_id import validate_project_id
    from vidcraft.storage.store import load_project, save_revision
    from vidcraft.timeline.transaction import apply_ops

    try:
        validate_project_id(inp.project_id)
        with project_lock(settings, inp.project_id):
            ops_hash = ""
            if inp.request_id and not inp.dry_run:
                ops_hash = _idem.canonical_ops_hash(inp.ops)
                prior = _idem.lookup(settings, inp.project_id, inp.request_id)
                if prior is not None:
                    if prior.get("ops_hash") == ops_hash:
                        replayed = dict(prior.get("result") or {})
                        replayed["idempotent_replay"] = True
                        rev = int(replayed.get("new_revision", prior.get("base_revision", 0)))
                        return ok(replayed, rev,
                                   next_actions=["render_storyboard", "render_preview"])
                    return {"ok": False, "error": {"code": "IDEMPOTENCY_CONFLICT",
                            "message": "request_id already used with different ops",
                            "recoverable": True,
                            "suggestions": [{"action": "use a fresh request_id for new ops"}]}}

            p = load_project(settings, inp.project_id)
            if inp.base_revision != p.revision:
                return {"ok": False, "error": {"code": "CONFLICT", "message": "Stale base_revision",
                        "details": {"current_revision": p.revision, "base_revision": inp.base_revision},
                        "recoverable": True,
                        "suggestions": [{"action": "timeline_get then retry with fresh base_revision"}]}}
            raw_ops: list[dict] = []
            srt_cues = 0
            for op in inp.ops:
                if isinstance(op, dict) and op.get("op") == "import_srt":
                    expanded, skipped = expand_import_srt(settings, inp.project_id, op)
                    raw_ops.extend(expanded)
                    srt_cues += len(expanded)
                else:
                    raw_ops.append(op)
            if len(raw_ops) > 200:
                return {"ok": False, "error": {"code": "SCHEMA",
                        "message": f"Patch too large ({len(raw_ops)} ops > 200); split into smaller patches",
                        "recoverable": True,
                        "suggestions": [{"action": "send at most 200 ops per timeline_patch"}]}}
            try:
                ops: list[Op] = TypeAdapter(list[Op]).validate_python(raw_ops)
            except ValidationError as ve:
                return {"ok": False, "error": {"code": "SCHEMA",
                        "message": f"Invalid ops: {ve.errors(include_url=False)[:3]}",
                        "recoverable": True,
                        "suggestions": [{"action": "fix op fields per timeline_patch schema"}]}}
            for op in ops:
                if op.op == "set_effect":
                    require_tested(op.effect_id)
            for op in ops:
                if op.op in ("add_vcm_clip", "set_vcm_module"):
                    module_hash = getattr(op, "module_hash", "")
                    if not trust_store.is_trusted(module_hash):
                        return fail(err(
                            "VCM_UNTRUSTED",
                            "module hash is not trusted; request trust and approve it in the CLI",
                            location={"module_hash": module_hash},
                            suggestions=[
                                {"action": "codevideo trust_request"},
                                {"action": "run: vidcraft codevideo trust <hash>"},
                            ],
                        ))
            nxt, impact = apply_ops(p, ops)
            stamped = _stamp_src_rates(settings, inp.project_id, nxt,
                                       impact.get("touched", []))
            if stamped:
                impact["src_rates_stamped"] = stamped
            if srt_cues:
                impact["srt_cues_imported"] = srt_cues
            from vidcraft.app import sequences as _seq
            from vidcraft.domain.sequences import collect_refs as _collect_refs

            _seq.check_project(settings, nxt)
            impact["sequence_refs"] = sorted(_collect_refs(nxt))
            if inp.dry_run:
                return ok({"dry_run": True, "impact": impact, "would_be_revision": p.revision + 1}, p.revision,
                           next_actions=["timeline_patch(commit)", "render_storyboard"])
            manifest_touched: list[str] = []
            # A2: the commit touches TWO durable files (live assets.json via
            # apply_asset_edits, then timeline snapshots via save_revision).
            # A crash between them leaves the manifest ahead of the
            # timeline, and revert would then restore the wrong era.
            # Snapshot pre-patch state first; if save_revision fails, roll
            # the manifest back so timeline + manifest stay jointly at the
            # pre-patch revision (all-or-nothing across both files).
            import copy as _copy

            from vidcraft.app.service import get_assets_manifest, save_assets_manifest
            from vidcraft.storage.store import dot_dir as _dot_dir

            live_assets = _dot_dir(settings, inp.project_id) / "assets.json"
            manifest_backup = _copy.deepcopy(
                get_assets_manifest(settings, inp.project_id))
            manifest_had_file = live_assets.exists()
            live_timeline = _dot_dir(settings, inp.project_id) / "timeline.json"
            try:
                timeline_backup = live_timeline.read_bytes()
            except OSError:
                timeline_backup = None
            try:
                manifest_touched = apply_asset_edits(
                    settings, inp.project_id, impact.get("asset_edits", []))
                nxt.revision = p.revision + 1
                save_revision(settings, nxt)
            except Exception:
                try:
                    if manifest_had_file or manifest_backup:
                        save_assets_manifest(settings, inp.project_id,
                                             manifest_backup)
                    else:
                        try:
                            live_assets.unlink()
                        except OSError:
                            pass
                except Exception:  # noqa: BLE001 — rollback best effort
                    pass
                # A successfully published timeline is left alone; a torn
                # live file (undecodable) is restored to pre-patch bytes.
                try:
                    load_project(settings, inp.project_id)
                except Exception:  # noqa: BLE001
                    if timeline_backup is not None:
                        try:
                            from vidcraft.storage.store import (
                                _atomic_write_text as _awt,
                            )

                            _awt(live_timeline,
                                 timeline_backup.decode("utf-8"))
                        except Exception:  # noqa: BLE001
                            try:
                                live_timeline.write_bytes(timeline_backup)
                            except OSError:
                                pass
                raise
            if manifest_touched:
                impact["asset_stacks_updated"] = manifest_touched
            result = {"new_revision": nxt.revision, "impact": impact}
            journal_warning = ""
            if inp.request_id:
                try:
                    _idem.record(settings, inp.project_id, inp.request_id,
                                 ops_hash or _idem.canonical_ops_hash(inp.ops),
                                 inp.base_revision, result)
                except Exception as exc:  # noqa: BLE001 — commit is durable; surface, don't fail it
                    journal_warning = (
                        "idempotency journal not recorded "
                        f"({exc}); retrying this request_id may commit again "
                        "— use a fresh request_id")[:300]
                    import sys as _sys

                    print(f"warn: {journal_warning}", file=_sys.stderr)
            if journal_warning:
                return ok(result, nxt.revision, warnings=[journal_warning],
                          next_actions=["render_storyboard", "render_preview"])
            return ok(result, nxt.revision,
                      next_actions=["render_storyboard", "render_preview"])
    except Exception as e:  # noqa: BLE001
        return fail(e)


def timeline_history_impl(settings, inp) -> dict:
    from vidcraft.storage.store import branch_project, list_revisions, load_project, revert_project

    # NOTE (A4): branch/revert hold the cross-process project_lock inside
    # store.branch_project / store.revert_project for the whole
    # read-modify-commit, so concurrent patches cannot interleave a new
    # revision mid-revert (lost update / duplicate revision ids). Do NOT
    # add another project_lock here — nested flock acquisition from the
    # same process would self-deadlock on timeout.
    try:
        if inp.action == "list":
            revs = list_revisions(settings, inp.project_id)
            cur = load_project(settings, inp.project_id).revision
            return ok({"revisions": revs, "current": cur}, cur)
        if inp.action == "branch":
            if not inp.name:
                return {"ok": False, "error": {"code": "SCHEMA", "message": "branch needs a name"}}
            out = branch_project(settings, inp.project_id, inp.name)
            cur = load_project(settings, inp.project_id).revision
            return ok({"branch": inp.name, "snapshot": str(out)}, cur)
        if inp.action == "revert":
            if not inp.revision:
                return {"ok": False, "error": {"code": "SCHEMA", "message": "revert needs a revision"}}
            p, report = revert_project(settings, inp.project_id, inp.revision)
            return ok({"reverted_to": p.revision,
                        "new_revision": report.get("new_revision", p.revision),
                        "restored_from": report.get("restored_from", inp.revision),
                        "previous_revision": report.get("previous_revision"),
                        "duration_frames": p.duration_frames(),
                        "manifest_restored": report["manifest_restored"],
                        "note": report["note"]}, p.revision)
        return {"ok": False, "error": {"code": "SCHEMA", "message": f"unknown action {inp.action}"}}
    except Exception as e:  # noqa: BLE001
        return fail(e)


def job_get_impl(settings, project_id: str, job_id: str) -> dict:
    from vidcraft.storage.jobs import get_job

    try:
        return ok({"job": get_job(settings, project_id, job_id)})
    except Exception as e:  # noqa: BLE001
        return fail(e)


def job_cancel_impl(settings, project_id: str, job_id: str) -> dict:
    from vidcraft.storage.jobs import cancel_job

    try:
        return ok(cancel_job(settings, project_id, job_id))
    except Exception as e:  # noqa: BLE001
        return fail(e)


def effect_catalog_impl(family: str | None = None) -> dict:
    from vidcraft.effects.registry import catalog_list

    try:
        defs = catalog_list(family=family, tested_only=True)
        return ok({"effects": [{"id": d.id, "label": d.label, "family": d.family,
                                 "params": d.params} for d in defs]})
    except Exception as e:  # noqa: BLE001
        return fail(e)


def effect_inspect_impl(effect_id: str) -> dict:
    from vidcraft.effects.registry import inspect_effect

    try:
        return ok(inspect_effect(effect_id).model_dump())
    except Exception as e:  # noqa: BLE001
        return fail(e)


def op_catalog_impl() -> dict:
    try:
        from vidcraft.domain import op_catalog as _oc

        return ok({"ops": _oc.catalog(), "count": len(_oc.op_names())})
    except Exception as e:  # noqa: BLE001
        return fail(e)


def op_inspect_impl(op: str) -> dict:
    try:
        from vidcraft.domain import op_catalog as _oc

        return ok(_oc.inspect_op(op))
    except Exception as e:  # noqa: BLE001
        return fail(e)

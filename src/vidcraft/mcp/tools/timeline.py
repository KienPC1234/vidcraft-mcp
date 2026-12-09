"""Timeline/patch/history/job/op-catalog tools."""
from __future__ import annotations

from pydantic import TypeAdapter, ValidationError

from .common import fail, fail_code, load_edit_revision, ok

_REVIEW_ACTIONS = ["render_storyboard", "render_preview", "qa_inspect"]


def timeline_get_impl(settings, project_id: str, summary: bool = True, *,
                      track_id: str = "", clip_offset: int = 0, clip_limit: int = 200,
                      revision: int | None = None, clip_id: str = "") -> dict:
    try:
        p = load_edit_revision(settings, project_id, revision)
        if clip_id:
            if not summary or clip_offset or clip_limit != 200:
                return fail_code("SCHEMA", "clip_id selects one clip without pagination")
            try:
                track, clip = p.find_clip(clip_id)
            except KeyError:
                return fail_code("NOT_FOUND", "Clip does not exist", location={"clip_id": clip_id})
            if track_id and track_id != track.id:
                return fail_code("NOT_FOUND", "Clip does not belong to this track",
                                 location={"clip_id": clip_id, "track_id": track_id},
                                 details={"actual_track_id": track.id})
            return ok({"clip": clip.model_dump(), "timebase": p.timebase.model_dump(),
                       "track": {"id": track.id, "type": track.type,
                                 "locked": track.locked, "muted": track.muted}}, p.revision)
        if not summary and (track_id or clip_offset or clip_limit != 200):
            return fail_code("SCHEMA", "Track selection and clip pagination require summary=true")
        if summary:
            selected = p.tracks if not track_id else [t for t in p.tracks if t.id == track_id]
            if not selected and track_id:
                return fail_code("NOT_FOUND", "Track does not exist",
                                 location={"track_id": track_id},
                                 details={"track_ids": [t.id for t in p.tracks]})
            tracks = []
            for t in selected:
                spans = []
                for c in t.clips[clip_offset:clip_offset + clip_limit]:
                    span = {"id": c.id, "start": c.start_frame,
                            "dur": c.duration_frames, "enabled": c.enabled}
                    if c.asset_id:
                        span["asset_id"] = c.asset_id
                    if c.sequence_id:
                        span["sequence_id"] = c.sequence_id
                    if c.asset_id or c.sequence_id:
                        span.update(src_in=c.src_in, src_out=c.src_out,
                                    src_rate_num=c.src_rate_num, src_rate_den=c.src_rate_den)
                    if c.vcm is not None:
                        span["vcm"] = {
                            "module_id": c.vcm.module_id,
                            "module_hash": c.vcm.module_hash,
                            "entrypoint": c.vcm.entrypoint,
                        }
                    spans.append(span)
                next_offset = clip_offset + len(spans)
                has_more = next_offset < len(t.clips)
                tracks.append({"id": t.id, "type": t.type, "clips": len(t.clips),
                               "locked": t.locked, "muted": t.muted,
                               "clip_list": spans, "truncated": has_more,
                               "next_clip_offset": next_offset if has_more else None})
            return ok({"project_id": p.project_id, "revision": p.revision,
                        "duration_frames": p.duration_frames(),
                        "canvas": p.canvas.model_dump(), "profile": p.profile_id,
                        "timebase": p.timebase.model_dump(),
                        "tracks": tracks,
                        "transitions": [{"id": tr.id, "left": tr.left_clip_id,
                                         "right": tr.right_clip_id,
                                         "dur": tr.duration_frames}
                                        for tr in p.transitions[:100]],
                        "transition_count": len(p.transitions),
                        "markers": (p.markers or [])[:50],
                        "marker_count": len(p.markers),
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
                        status = str(prior.get("status") or "committed")
                        if status == "pending":
                            # Crash between intent-publish and finalize:
                            # same id+ops. If the live timeline already
                            # reached the intended revision, the commit
                            # happened — finalize now and replay without a
                            # second commit. Else the crash hit before any
                            # publish — restore the durable manifest backup
                            # (if any), discard the stale pending entry,
                            # and fall through to a fresh commit.
                            try:
                                live = load_project(settings, inp.project_id)
                                live_rev = int(live.revision)
                            except Exception:  # noqa: BLE001
                                live_rev = -1
                            want = int((prior.get("result") or {})
                                       .get("new_revision", -1))
                            if want >= 0 and live_rev >= want:
                                try:
                                    _idem.finalize(settings, inp.project_id,
                                                   inp.request_id)
                                except Exception:  # noqa: BLE001 — replay stands
                                    pass
                                _idem.clear_staging(settings, inp.project_id,
                                                    inp.request_id)
                                replayed = dict(prior.get("result") or {})
                                replayed["idempotent_replay"] = True
                                rev = int(replayed.get(
                                    "new_revision",
                                    prior.get("base_revision", 0)))
                                return ok(replayed, rev,
                                          next_actions=_REVIEW_ACTIONS)
                            # Pre-publish crash: roll the live manifest back
                            # to the durable pre-patch bytes, then retry.
                            try:
                                from vidcraft.app.service import (
                                    save_assets_manifest as _save_manifest,
                                )
                                from vidcraft.storage.store import (
                                    dot_dir as _dot,
                                )

                                staged = _idem.load_manifest_backup(
                                    settings, inp.project_id, inp.request_id)
                                if staged is not None:
                                    raw, had = staged
                                    live_assets = (
                                        _dot(settings, inp.project_id)
                                        / "assets.json"
                                    )
                                    if had and raw is not None:
                                        import json as _json

                                        _save_manifest(
                                            settings, inp.project_id,
                                            _json.loads(raw.decode("utf-8")))
                                    elif not had:
                                        try:
                                            live_assets.unlink()
                                        except OSError:
                                            pass
                            except Exception:  # noqa: BLE001 — best effort
                                pass
                            _idem.clear_staging(settings, inp.project_id,
                                                inp.request_id)
                            _idem.discard_journal(settings, inp.project_id,
                                                  inp.request_id)
                        else:
                            replayed = dict(prior.get("result") or {})
                            replayed["idempotent_replay"] = True
                            rev = int(replayed.get("new_revision", prior.get("base_revision", 0)))
                            return ok(replayed, rev,
                                      next_actions=_REVIEW_ACTIONS)
                    else:
                        return fail_code("IDEMPOTENCY_CONFLICT",
                            "request_id already used with different ops",
                            suggestions=[{"action": "use a fresh request_id for new ops"}])

            p = load_edit_revision(settings, inp.project_id, inp.base_revision)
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
                return fail_code("SCHEMA",
                    f"Patch too large ({len(raw_ops)} ops > 200); split into smaller patches",
                    suggestions=[{"action": "send at most 200 ops per timeline_patch"}])
            try:
                ops: list[Op] = TypeAdapter(list[Op]).validate_python(raw_ops)
            except ValidationError as ve:
                return fail_code("SCHEMA",
                    f"Invalid ops: {ve.errors(include_url=False)[:3]}",
                    suggestions=[{"action": "fix op fields per timeline_patch schema"}])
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
            from vidcraft.render.model_slots import validate_edited_model_clips

            validate_edited_model_clips(settings, nxt, trust_store, impact["touched"])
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
                apply_asset_edits(settings, inp.project_id, impact["asset_edits"], dry_run=True)
                return ok({"dry_run": True, "impact": impact, "would_be_revision": p.revision + 1}, p.revision,
                           next_actions=["timeline_patch"])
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
                manifest_raw: bytes | None = None
                if manifest_had_file:
                    try:
                        manifest_raw = live_assets.read_bytes()
                    except OSError:
                        manifest_raw = None
            except Exception:  # noqa: BLE001
                manifest_raw = None
            # Crash-safe intent: durably record the would-be result AND the
            # pre-patch manifest BEFORE mutating either file. A kill between
            # the live publish and the journal finalize replays instead of
            # double-committing; a kill between the manifest edit and the
            # timeline publish restores the manifest from staging on retry.
            pending_result = {"new_revision": p.revision + 1, "impact": impact}
            if inp.request_id and not inp.dry_run:
                try:
                    _idem.record_pending(
                        settings, inp.project_id, inp.request_id,
                        ops_hash or _idem.canonical_ops_hash(inp.ops),
                        inp.base_revision, pending_result)
                    _idem.stage_manifest_backup(
                        settings, inp.project_id, inp.request_id,
                        manifest_raw, manifest_had_file)
                except Exception as exc:
                    return fail_code("INTERNAL",
                        f"idempotency intent not recorded ({exc}); "
                        "retry with a fresh request_id",
                        suggestions=[{"action": "retry with a fresh request_id"}])
            try:
                manifest_touched = apply_asset_edits(
                    settings, inp.project_id, impact.get("asset_edits", []))
                nxt.revision = p.revision + 1
                save_revision(settings, nxt)
            except Exception:
                if inp.request_id and not inp.dry_run:
                    _idem.clear_staging(settings, inp.project_id, inp.request_id)
                    _idem.discard_journal(settings, inp.project_id, inp.request_id)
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
                    _idem.clear_staging(settings, inp.project_id, inp.request_id)
                except Exception as exc:  # noqa: BLE001 — commit is durable; surface, don't fail it
                    journal_warning = (
                        "idempotency journal not recorded "
                        f"({exc}); retrying this request_id may commit again "
                        "— use a fresh request_id")[:300]
                    import sys as _sys

                    print(f"warn: {journal_warning}", file=_sys.stderr)
            if journal_warning:
                return ok(result, nxt.revision, warnings=[journal_warning],
                          next_actions=_REVIEW_ACTIONS)
            return ok(result, nxt.revision, next_actions=_REVIEW_ACTIONS)
    except Exception as e:  # noqa: BLE001
        return fail(e)


def timeline_history_impl(settings, inp) -> dict:
    import json

    from vidcraft.storage.store import branch_project, list_revisions, revert_project

    # NOTE (A4): branch/revert hold the cross-process project_lock inside
    # store.branch_project / store.revert_project for the whole
    # read-modify-commit, so concurrent patches cannot interleave a new
    # revision mid-revert (lost update / duplicate revision ids). Do NOT
    # add another project_lock here — nested flock acquisition from the
    # same process would self-deadlock on timeout.
    try:
        if inp.action == "list":
            cur = load_edit_revision(settings, inp.project_id).revision
            revs = [rev for rev in list_revisions(settings, inp.project_id) if rev <= cur]
            return ok({"revisions": revs, "current": cur}, cur)
        if inp.action == "branch":
            if not inp.name:
                return fail_code("SCHEMA", "branch needs a name",
                    suggestions=[{"action": "pass a branch name"}])
            out = branch_project(settings, inp.project_id, inp.name, inp.base_revision)
            revision = json.loads(out.read_text(encoding="utf-8"))["revision"]
            return ok({"branch": inp.name, "snapshot": str(out), "branch_revision": revision},
                      revision)
        if inp.action == "revert":
            if not inp.revision:
                return fail_code("SCHEMA", "revert needs a revision",
                    suggestions=[{"action": "pass a revision number"}])
            p, report = revert_project(settings, inp.project_id, inp.revision, inp.base_revision)
            return ok({"reverted_to": report["restored_from"],
                        "new_revision": report.get("new_revision", p.revision),
                        "restored_from": report.get("restored_from", inp.revision),
                        "previous_revision": report.get("previous_revision"),
                        "duration_frames": p.duration_frames(),
                        "manifest_restored": report["manifest_restored"],
                        "note": report["note"]}, p.revision,
                      next_actions=_REVIEW_ACTIONS)
        return fail_code("SCHEMA", f"unknown action {inp.action}",
            suggestions=[{"action": "use action list|branch|revert"}])
    except Exception as e:  # noqa: BLE001
        return fail(e)


def _job_next_actions(job: dict) -> list[str]:
    status = str(job.get("status") or "")
    job_type = str(job.get("type") or "")
    if status == "completed":
        if job_type == "render.preview":
            return ["render_storyboard", "qa_inspect"]
        if job_type.startswith("render."):
            return ["qa_inspect"]
        if job_type == "speech.synthesize":
            return ["asset_ingest"]
        return []
    if status in ("failed", "interrupted", "cancelled"):
        if job.get("recoverable"):
            return [f"retry:{job_type}" if job_type else "retry", "job_get"]
        return []
    return ["job_get"]


async def _report_progress_async(ctx, done: float, total: float, stage: str) -> None:
    try:
        await ctx.report_progress(progress=done, total=total, message=stage)
    except Exception:  # noqa: BLE001 — client may lack progress token or disconnect
        pass


def _make_progress_callback(ctx):
    if ctx is None:
        return None
    import asyncio
    import inspect

    import anyio

    def _on_progress(snapshot: dict) -> None:
        prog = snapshot.get("progress") or {}
        done = float(prog.get("done", 0))
        total = float(prog.get("total", 1))
        stage = str(prog.get("stage", ""))
        try:
            anyio.from_thread.run(_report_progress_async, ctx, done, total, stage)
        except RuntimeError:
            try:
                res = ctx.report_progress(progress=done, total=total, message=stage)
                if inspect.iscoroutine(res):
                    try:
                        loop = asyncio.get_running_loop()
                        loop.create_task(res)
                    except RuntimeError:
                        asyncio.run(res)
            except Exception:  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001
            pass

    return _on_progress


def job_get_impl(settings, project_id: str, job_id: str,
                 wait_ms: int = 0, ctx=None) -> dict:
    from vidcraft.storage.jobs import get_job, wait_job

    try:
        if int(wait_ms) <= 0:
            job = get_job(settings, project_id, job_id)
        else:
            job = wait_job(
                settings, project_id, job_id,
                wait_ms=int(wait_ms),
                on_progress=_make_progress_callback(ctx),
            )
        return ok({"job": job}, next_actions=_job_next_actions(job))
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

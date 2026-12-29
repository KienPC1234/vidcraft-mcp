"""Timeline/patch/history/job/op-catalog tools."""
from __future__ import annotations

from .common import fail, fail_code, load_edit_revision, ok

_REVIEW_ACTIONS = ["render_storyboard", "render_preview", "qa_inspect"]


def _text_preview_cut(text: str, limit: int = 120) -> int:
    """Largest cut <= limit that does not split a grapheme-like cluster."""
    import unicodedata

    if len(text) <= limit:
        return len(text)
    cut = limit
    def _is_extend(ch: str) -> bool:
        return (unicodedata.combining(ch) != 0
                or unicodedata.category(ch) in ("Mn", "Me", "Cf")
                or ch in ("\u200d", "\ufe0f", "\ufe0e")
                or 0x1F3FB <= ord(ch) <= 0x1F3FF
                or 0xE0020 <= ord(ch) <= 0xE007F)
    # Do not start the next chunk with an extending mark, and never cut right
    # after a ZWJ (which would orphan it).
    while cut > 0 and (_is_extend(text[cut])
                       or text[cut - 1] == "\u200d"):
        cut -= 1
    return cut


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
                    if t.type == "text":
                        # Bounded inline preview lets agents audit/revise
                        # captions from one summary call without fetching each
                        # clip individually; clip_id still returns the full clip.
                        # Truncate on a text-cluster boundary so combining marks
                        # / ZWJ emoji sequences are never split mid-grapheme.
                        text = str(c.text or "")
                        cut = _text_preview_cut(text, 120)
                        span["text"] = text[:cut]
                        if cut < len(text):
                            span["text_truncated"] = True
                        if c.style_id:
                            span["style_id"] = c.style_id
                        span["lang"] = c.lang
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
                        "transitions": [
                            {"id": tr.id, "left": tr.left_clip_id,
                             "right": tr.right_clip_id,
                             "dur": tr.duration_frames,
                             **({"params": tr.params} if tr.params else {})}
                            for tr in p.transitions[:100]],
                        "transition_count": len(p.transitions),
                        "markers": (p.markers or [])[:50],
                        "marker_count": len(p.markers),
                        "multicam_groups": len(p.multicam_groups or [])}, p.revision)
        return ok(p.model_dump(), p.revision)
    except Exception as e:  # noqa: BLE001
        return fail(e)


def timeline_patch_impl(settings, trust_store, inp) -> dict:
    from vidcraft.app.transactions import execute_timeline_transaction

    try:
        result = execute_timeline_transaction(
            settings, inp.project_id, list(inp.ops),
            base_revision=inp.base_revision, request_id=inp.request_id,
            dry_run=inp.dry_run, next_actions=_REVIEW_ACTIONS,
            trust_store=trust_store, expand_srt=True, max_ops=200,
            require_base_revision=True, review_on_commit=True,
        )
        return ok(result["data"], result["revision"],
                  warnings=result.get("warnings"),
                  next_actions=result.get("next_actions"))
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

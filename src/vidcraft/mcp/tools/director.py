"""Director workflow MCP tool (thin delegation)."""
from __future__ import annotations

import copy
import json
from pathlib import Path

from .common import fail, load_edit_revision, ok, seq_context


def _project_post_edit_preflight(
    settings,
    store,
    project_id: str,
    base_revision: int,
    ops: list[dict],
    *,
    strict: bool,
    commercial: bool | None,
    allow_fallbacks: list[str],
):
    from pydantic import TypeAdapter

    from vidcraft.app.assets import _resolve_asset, get_assets_manifest
    from vidcraft.domain.operations import Op
    from vidcraft.mcp.tools.timeline import _stamp_src_rates
    from vidcraft.render.preflight_strict import StrictPreflightPolicy, evaluate
    from vidcraft.timeline.transaction import apply_ops

    base_project = load_edit_revision(settings, project_id, base_revision)
    validated_ops = TypeAdapter(list[Op]).validate_python(ops)
    projected_project, projected_impact = apply_ops(base_project, validated_ops)
    _stamp_src_rates(
        settings,
        project_id,
        projected_project,
        projected_impact.get("touched", []),
    )
    projected_project.revision = base_project.revision + 1
    meta = copy.deepcopy(get_assets_manifest(settings, project_id))
    asset_edits = projected_impact.get("asset_edits") or []
    if asset_edits:
        from vidcraft.domain.image_edits import normalize_stack, validate_image_ops

        for ae in asset_edits:
            aid = ae["asset_id"]
            info = meta.get(aid)
            if info is None or info.get("kind") != "image":
                continue
            stack = validate_image_ops(ae["stack"])
            if ae.get("mode", "append") == "replace":
                info["edit_stack"] = stack
            else:
                info["edit_stack"] = normalize_stack(
                    (info.get("edit_stack", []) or []) + stack
                )
            info["edit_stack_version"] = int(info.get("edit_stack_version", 0)) + 1
    paths = {aid: _resolve_asset(settings, project_id, info) for aid, info in meta.items()}
    assets = {aid: str(path) for aid, path in paths.items() if path.is_file()}
    seq = seq_context(settings, projected_project)
    post_preflight = evaluate(
        projected_project,
        assets,
        meta,
        settings,
        seq=seq or None,
        trust_store=store,
        strict=strict,
        policy=StrictPreflightPolicy(
            allow_fallbacks=allow_fallbacks,
            commercial=commercial,
        ),
    )
    return base_project, projected_project, post_preflight


def _run_post_edit_qa(settings, store, inp) -> tuple[dict, int, list[str]]:
    from vidcraft.app.director_revision import (
        RevisionFinding,
        compute_region_diff,
        findings_from_post_export,
        findings_from_preflight,
        load_creative_reviews,
    )
    from vidcraft.domain.errors import DomainError, err
    from vidcraft.domain.models import Project
    from vidcraft.mcp.contracts import PreviewIn, QAInspectIn
    from vidcraft.mcp.tools.preview import preview_impl
    from vidcraft.mcp.tools.render import qa_inspect_impl
    from vidcraft.storage.project_id import validate_project_id
    from vidcraft.storage.store import _snapshot_source, sha256_file

    if not inp.project_id:
        raise err("SCHEMA", "post_edit_qa needs project_id", location={"project_id": ""})
    validate_project_id(inp.project_id)
    project = load_edit_revision(settings, inp.project_id, inp.revision)
    qa = qa_inspect_impl(
        settings,
        store,
        QAInspectIn(
            project_id=inp.project_id,
            revision=project.revision,
            artifact=inp.artifact,
            strict=bool(inp.strict),
            commercial=inp.commercial,
            allow_fallbacks=list(inp.allow_fallbacks or []),
        ),
    )
    if not qa["ok"]:
        raise DomainError(qa["error"])

    preflight = qa["data"]["preflight"]
    post_export = qa["data"].get("post_export")
    findings = findings_from_preflight(preflight, project.revision, project=project)
    if post_export is not None:
        findings.extend(findings_from_post_export(post_export, project.revision, project=project))

    region_diff = None
    if inp.previous_revision is not None:
        if inp.previous_revision > project.revision:
            raise err(
                "NOT_FOUND",
                f"Previous revision {inp.previous_revision} is not committed",
                location={"project_id": inp.project_id, "previous_revision": inp.previous_revision},
            )
        snap = _snapshot_source(settings, inp.project_id, inp.previous_revision)
        if snap is None:
            raise err(
                "NOT_FOUND",
                f"Revision {inp.previous_revision} not found",
                location={"project_id": inp.project_id, "previous_revision": inp.previous_revision},
            )
        prev_project = Project.model_validate(json.loads(snap.read_text(encoding="utf-8")))
        region_diff = compute_region_diff(prev_project, project)

    preview_samples: list[dict] = []
    sample_failed = False
    if inp.sample_frames:
        dur = project.duration_frames()
        for frame in inp.sample_frames:
            if frame < 0 or frame >= dur:
                raise err(
                    "SCHEMA",
                    f"sample_frame {frame} out of range [0, {dur})",
                    location={"frame": frame, "duration_frames": dur},
                )
        for frame in inp.sample_frames:
            res = preview_impl(
                settings,
                store,
                PreviewIn(
                    project_id=inp.project_id,
                    revision=project.revision,
                    frame=frame,
                    quality="standard",
                    debug=True,
                ),
            )
            if not res.get("ok"):
                sample_failed = True
                err_info = res.get("error") or {}
                preview_samples.append({
                    "frame": frame,
                    "path": "",
                    "image_uri": "",
                    "sha256": "",
                    "render_backend": "",
                    "cache_hit": False,
                    "stale": False,
                    "limitations": [],
                    "error": err_info,
                })
                findings.append(
                    RevisionFinding(
                        code="PREVIEW_SAMPLE_FAILED",
                        severity="block",
                        revision=project.revision,
                        time_range=[frame, frame + 1],
                        affected_layer="preview",
                        evidence=(
                            f"PREVIEW_SAMPLE_FAILED: frame {frame} failed "
                            f"({err_info.get('message', 'preview error')})"
                        ),
                        suggested_correction=(
                            "Inspect the cited sample frame and fix upstream preflight or render errors."
                        ),
                        revalidation_required=True,
                        deterministic_correction=False,
                        requires_review=True,
                    )
                )
                continue

            pdata = res["data"]
            raw_path = str(pdata.get("path", "") or "")
            art_path = Path(raw_path) if raw_path else None
            file_ok = art_path is not None and art_path.is_file()
            stale = (
                bool(pdata.get("stale", False))
                or pdata.get("revision") != project.revision
                or res.get("revision") != project.revision
            )
            sha256 = sha256_file(art_path) if file_ok and art_path is not None else ""
            preview_samples.append({
                "frame": frame,
                "path": str(art_path) if art_path is not None else "",
                "image_uri": str(pdata.get("image_uri", "")),
                "sha256": sha256,
                "render_backend": str(pdata.get("render_backend", "")),
                "cache_hit": bool(pdata.get("cache_hit", False)),
                "stale": stale,
                "limitations": list(pdata.get("limitations", [])),
            })
            if stale or not file_ok:
                sample_failed = True
                code = "PREVIEW_CACHE_STALE" if stale else "PREVIEW_SAMPLE_FAILED"
                findings.append(
                    RevisionFinding(
                        code=code,
                        severity="block",
                        revision=project.revision,
                        time_range=[frame, frame + 1],
                        affected_layer="preview",
                        evidence=(
                            f"{code}: frame {frame} returned revision {pdata.get('revision')} "
                            f"(expected {project.revision}, stale={stale}, file_ok={file_ok})"
                        ),
                        suggested_correction=(
                            "Re-render preview frames for the current revision; cached output was stale or missing."
                        ),
                        revalidation_required=True,
                        deterministic_correction=False,
                        requires_review=True,
                    )
                )

    creative_reviews = load_creative_reviews(settings, inp.project_id, revision=project.revision)
    post_export_blocks = list((post_export or {}).get("blocks", []))
    ready_for_export = bool(preflight.get("ok")) and not post_export_blocks and not sample_failed
    review_token = qa["data"].get("review_token") if ready_for_export else None

    data = {
        "revision": project.revision,
        "previous_revision": inp.previous_revision,
        "technical_findings": [finding.model_dump(mode="json") for finding in findings],
        "preflight": preflight,
        "region_diff": region_diff,
        "preview_samples": preview_samples,
        "post_export": post_export,
        "review_token": review_token,
        "ready_for_export": ready_for_export,
        "creative_reviews": creative_reviews,
    }
    return (
        data,
        project.revision,
        ["render_export" if ready_for_export else "director(action='revision_plan')"],
    )


def director_impl(settings, inp, *, trust_store=None) -> dict:
    from vidcraft.director_assets import acquire_assets, plan_assets
    from vidcraft.domain.errors import DomainError, err

    try:
        action = str(inp.action)
        if action in ("revision_plan", "narration_plan"):
            from vidcraft.app.director_revision import prepare_proposal, revision_plan
            from vidcraft.codevideo.trust import TrustStore
            from vidcraft.mcp.contracts import PatchIn, QAInspectIn
            from vidcraft.mcp.tools.render import qa_inspect_impl
            from vidcraft.mcp.tools.timeline import timeline_patch_impl

            if not inp.project_id or inp.base_revision is None or not inp.request_id.strip():
                raise err("SCHEMA", f"{action} needs project_id, base_revision and request_id")
            if action == "narration_plan":
                if inp.narration is None or inp.ops:
                    raise err("SCHEMA", "narration_plan needs a narration slot alone")
                from vidcraft.app.narration import plan_narration

                narration, proposed_ops = plan_narration(settings, inp.project_id, inp.base_revision, inp.narration)
            else:
                if not inp.ops:
                    raise err("SCHEMA", "revision_plan needs ops")
                narration, proposed_ops = None, inp.ops
            store = trust_store if trust_store is not None else TrustStore()
            strict = bool(getattr(inp, "strict", True))
            commercial = getattr(inp, "commercial", None)
            allow_fallbacks = list(getattr(inp, "allow_fallbacks", []) or [])
            qa = qa_inspect_impl(
                settings,
                store,
                QAInspectIn(
                    project_id=inp.project_id,
                    revision=inp.base_revision,
                    strict=strict,
                    commercial=commercial,
                    allow_fallbacks=allow_fallbacks,
                ),
            )
            if not qa["ok"]:
                raise DomainError(qa["error"])
            ops = prepare_proposal(settings, inp.project_id, inp.base_revision, inp.request_id, proposed_ops)
            patch = PatchIn(
                project_id=inp.project_id,
                base_revision=inp.base_revision,
                request_id=inp.request_id,
                ops=ops,
                dry_run=True,
            )
            dry_run = timeline_patch_impl(settings, store, patch)
            if not dry_run["ok"]:
                raise DomainError(dry_run["error"])
            base_project, projected_project, post_preflight = _project_post_edit_preflight(
                settings,
                store,
                inp.project_id,
                inp.base_revision,
                ops,
                strict=strict,
                commercial=commercial,
                allow_fallbacks=allow_fallbacks,
            )
            data = revision_plan(
                patch.model_dump(mode="json"),
                dry_run["data"],
                qa["data"]["preflight"],
                base_project=base_project,
                post_edit_preflight=post_preflight,
                post_edit_project=projected_project,
            )
            if narration is not None:
                data["narration"] = narration.model_dump(mode="json")
            return ok(data, inp.base_revision, next_actions=["timeline_patch", "preview", "qa_inspect"])
        if action == "post_edit_qa":
            from vidcraft.codevideo.trust import TrustStore

            store = trust_store if trust_store is not None else TrustStore()
            data, rev, actions = _run_post_edit_qa(settings, store, inp)
            return ok(data, rev, next_actions=actions)
        if action == "inspect_evidence":
            from vidcraft.app.review_evidence import collect_review_evidence
            from vidcraft.codevideo.trust import TrustStore

            if not inp.project_id:
                raise err("SCHEMA", "inspect_evidence needs project_id", location={"project_id": ""})
            store = trust_store if trust_store is not None else TrustStore()
            bundle = collect_review_evidence(
                settings,
                store,
                project_id=inp.project_id,
                revision=inp.revision,
                previous_revision=inp.previous_revision,
                sample_frames=list(inp.sample_frames) if inp.sample_frames else None,
                time_range_sec=tuple(inp.time_range_sec) if inp.time_range_sec is not None else None,
                include_visual=bool(inp.include_visual),
                include_audio=bool(inp.include_audio),
                strict=bool(inp.strict),
                commercial=inp.commercial,
                allow_fallbacks=list(inp.allow_fallbacks or []),
            )
            has_blocks = any(f.severity == "block" for f in bundle.findings)
            next_actions = (
                ["director(action='revision_plan')", "timeline_patch"]
                if has_blocks
                else ["director(action='post_edit_qa')", "director(action='attach_creative_review')"]
            )
            return ok(
                bundle.model_dump(mode="json"),
                bundle.revision,
                warnings=[f.evidence for f in bundle.findings if f.severity == "warn"],
                next_actions=next_actions,
            )
        if action == "attach_creative_review":
            from vidcraft.app.director_revision import attach_creative_review

            if not inp.project_id or inp.creative_review is None:
                raise err(
                    "SCHEMA",
                    "attach_creative_review needs project_id and creative_review",
                    location={"project_id": inp.project_id},
                )
            data = attach_creative_review(
                settings,
                inp.project_id,
                inp.creative_review,
                revision=inp.revision,
            )
            return ok(
                data,
                data["revision"],
                next_actions=["director(action='post_edit_qa')", "render_export"],
            )
        if action == "transcript_edit":
            from vidcraft.app import transcript_edit as _te
            from vidcraft.media import transcripts as _tr

            if not inp.project_id:
                raise err("SCHEMA", "transcript_edit needs project_id",
                          location={"project_id": ""})
            brief = dict(inp.brief or {})
            mode = str(brief.get("mode") or "delete")
            asset_id = str(brief.get("asset_id") or "")
            if mode == "delete":
                edit_result = _te.delete_by_transcript(
                    settings, inp.project_id,
                    asset_id=asset_id,
                    cue_indices=brief.get("cue_indices"),
                    ranges_ms=brief.get("ranges_ms"),
                    cleanup=str(brief.get("cleanup") or "none"),
                    min_confidence=float(brief.get("min_confidence", 0.75)),
                    include_review=bool(brief.get("include_review", False)),
                    dry_run=bool(brief.get("dry_run", False)),
                    base_revision=brief.get("base_revision", inp.base_revision),
                    request_id=str(brief.get("request_id") or inp.request_id),
                    track_id=str(brief.get("track_id") or "V1"),
                    sync_tracks=brief.get("sync_tracks"),
                    retime_captions=bool(brief.get("retime_captions", True)),
                )
                return {"ok": bool(edit_result.get("ok")), **edit_result}
            if mode == "trim":
                if brief.get("start_ms") is None or brief.get("end_ms") is None:
                    raise err("SCHEMA", "transcript_edit trim needs start_ms and end_ms")
                edit_result = _te.trim_sentence(
                    settings, inp.project_id,
                    float(brief["start_ms"]), float(brief["end_ms"]),
                    asset_id=asset_id,
                    dry_run=bool(brief.get("dry_run", False)),
                    base_revision=brief.get("base_revision", inp.base_revision),
                    request_id=str(brief.get("request_id") or inp.request_id),
                )
                return {"ok": bool(edit_result.get("ok")), **edit_result}
            if mode == "detect":
                if not asset_id:
                    raise err("SCHEMA", "transcript_edit detect needs asset_id")
                view = _tr.load_editable_transcript(settings, inp.project_id, asset_id)
                return ok(_te.detect_cleanup_candidates(
                    list(view.get("cues") or []),
                    lang=str(brief.get("lang") or ""),
                    min_confidence=float(brief.get("min_confidence", 0.75)),
                ), view.get("view_revision", 0))
            if mode == "translate_captions":
                edit_result = _te.translate_captions(
                    settings, inp.project_id,
                    list(brief.get("translated_cues") or brief.get("cues") or []),
                    source_track_id=str(brief.get("source_track_id") or "T1"),
                    target_track_id=str(brief.get("target_track_id") or "T2"),
                    lang=str(brief.get("lang") or "en"),
                    style_id=str(brief.get("style_id") or ""),
                    mode=str(brief.get("replace_mode") or "replace"),
                    dry_run=bool(brief.get("dry_run", False)),
                    base_revision=brief.get("base_revision", inp.base_revision),
                    request_id=str(brief.get("request_id") or inp.request_id),
                )
                return {"ok": bool(edit_result.get("ok")), **edit_result}
            if mode == "attach_translation":
                if not asset_id:
                    raise err("SCHEMA", "transcript_edit attach_translation needs asset_id")
                edit_result = _te.attach_translated_transcript(
                    settings, inp.project_id, asset_id,
                    list(brief.get("translated_cues") or brief.get("cues") or []),
                    str(brief.get("lang") or "en"),
                    label=str(brief.get("label") or ""),
                )
                return {"ok": bool(edit_result.get("ok")), **edit_result}
            if mode == "enhance_silence":
                clip_id = str(brief.get("clip_id") or "")
                if not clip_id:
                    raise err("SCHEMA", "transcript_edit enhance_silence needs clip_id")
                edit_result = _te.enhanced_silence_cleanup(
                    settings, inp.project_id, clip_id,
                    threshold_db=float(brief.get("threshold_db", -35.0)),
                    min_silence_sec=float(brief.get("min_silence_sec", 0.4)),
                    padding_ms=float(brief.get("padding_ms", 80.0)),
                    min_silence_ms=float(brief.get("min_silence_ms", 250.0)),
                    energy_threshold_db=float(brief.get("energy_threshold_db", -42.0)),
                    protect_breaths=bool(brief.get("protect_breaths", True)),
                    linked_clip_ids=brief.get("linked_clip_ids"),
                    dry_run=bool(brief.get("dry_run", False)),
                    base_revision=brief.get("base_revision", inp.base_revision),
                    request_id=str(brief.get("request_id") or inp.request_id),
                )
                return {"ok": bool(edit_result.get("ok")), **edit_result}
            raise err("SCHEMA", f"Unknown transcript_edit mode {mode!r}",
                      suggestions=[{"mode": m} for m in (
                          "delete", "trim", "detect", "translate_captions",
                          "attach_translation", "enhance_silence")])
        if action == "podcast_shorts":
            from vidcraft.app.podcast_shorts import run_podcast_shorts

            if not inp.project_id:
                raise err("SCHEMA", "podcast_shorts needs project_id",
                          location={"project_id": ""})
            shorts_result = run_podcast_shorts(
                settings, inp.project_id, dict(inp.brief or {}),
                trust_store=trust_store,
            )
            # run_podcast_shorts already returns a canonical envelope; keep a
            # literal envelope at this boundary so every *_impl has one shape.
            return {"ok": bool(shorts_result.get("ok")), **shorts_result}
        if action == "creative_auto":
            from vidcraft.app.creative_auto import creative_auto_action

            data = creative_auto_action(
                settings,
                inp.project_id,
                dict(inp.brief or {}),
                base_revision=inp.base_revision,
            )
            return ok(
                data,
                load_edit_revision(settings, inp.project_id).revision if inp.project_id else 0,
                warnings=list(data.get("warnings", [])),
                next_actions=["timeline_patch(dry_run=true)", "preview", "qa_inspect"],
            )
        if action == "creative_qa":
            from vidcraft.app.review_evidence import run_project_creative_qa

            if not inp.project_id:
                raise err("SCHEMA", "creative_qa needs project_id",
                          location={"project_id": ""})
            data = run_project_creative_qa(
                settings,
                inp.project_id,
                revision=inp.revision,
                payload=dict(inp.brief or {}),
            )
            return ok(
                data,
                int(data.get("revision", 0)),
                warnings=[f["evidence"] for f in data.get("findings", [])
                          if f.get("severity") == "warn"],
                next_actions=["director(action='post_edit_qa')", "render_export"],
            )
        if action == "plan_assets":
            data = plan_assets(
                settings, dict(inp.brief or {}), provider=inp.provider,
                media_type=inp.media_type, limit=inp.limit,
                intended_use=inp.intended_use,
                license_policy=dict(inp.license_policy or {}))
            return ok(data, warnings=list(data.get("warnings", [])),
                      next_actions=list(data.get("next_actions", [])))
        if action == "acquire_assets":
            data = acquire_assets(
                settings, inp.project_id, dict(inp.brief or {}),
                list(inp.selections or []),
                intended_use=inp.intended_use,
                allow_review_required=bool(inp.allow_review_required),
                preferred_width=int(inp.preferred_width),
                max_bytes=int(inp.max_bytes))
            return ok(data, warnings=list(data.get("warnings", [])),
                      next_actions=list(data.get("next_actions", [])))
        return fail(err("SCHEMA", f"unknown director action {action!r}",
                        location={"action": action}))
    except Exception as exc:  # noqa: BLE001 — typed envelope at the boundary
        return fail(exc)

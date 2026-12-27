"""Render/compile/storyboard/export tools."""
from __future__ import annotations

import hashlib
from pathlib import Path

from vidcraft.app.execution import (
    compute_review_token as _review_token,
    inspect_project_qa,
    render_inputs as _render_inputs,
)
from .common import (
    BACKEND_BY_KIND,
    delivery_request,
    fail,
    fail_code,
    find_existing_preview,
    ok,
    queue_audio_export,
    queue_render,
    seq_context,
)


def render_compile_impl(settings, inp) -> dict:
    from vidcraft.domain.errors import err
    from vidcraft.render.cache_store import CacheStore
    from vidcraft.render.lowering import lower_project
    from vidcraft.render.planner import cache_report as segment_cache_report
    from vidcraft.storage.store import load_project
    from vidcraft.app.service import get_assets_manifest  # noqa: E402

    try:
        if not inp.dry_run:
            return fail(err(
                "UNSUPPORTED",
                "render_compile is dry-run only; use render_preview/render_export to submit",
                suggestions=[{"action": "render_preview"}, {"action": "render_export"}],
            ))
        p = load_project(settings, inp.project_id)
        meta = get_assets_manifest(settings, inp.project_id)
        plan, diagnostics = lower_project(
            p, asset_meta=meta,
            range_start=inp.range_start, range_end=inp.range_end,
        )
        plan_id = hashlib.sha256(
            plan.model_dump_json().encode("utf-8")).hexdigest()[:16]
        resolved_end = p.duration_frames() if inp.range_end is None else inp.range_end
        backends = sorted({BACKEND_BY_KIND.get(n.kind, "") for n in plan.nodes} - {""})
        executable = not any(d.get("severity") == "block" for d in diagnostics)
        warnings = [d["message"] for d in diagnostics if d["severity"] == "warn"]
        segment_cache = segment_cache_report(
            plan, CacheStore(settings.shared_cache_dir / "render"))
        blocking_codes = [str(d.get("code", "")) for d in diagnostics
                          if d.get("severity") == "block"]
        renderer_telemetry = {
            "plan_renderer": "v2-ir",
            "export_renderer": "v1-ffmpeg-reference",
            "preview_renderer_policy": "v2-when-supported-v1-fallback",
            "v2_plan_executable": executable,
            "fallback_reason": ", ".join(blocking_codes) if blocking_codes else "",
            "blocking_codes": blocking_codes,
            "v1_reference_retained": True,
            "backends": backends,
            "nodes": len(plan.nodes),
        }
        return ok({
            "plan_id": plan_id,
            "timeline_revision": p.revision,
            "range_frames": [inp.range_start, resolved_end],
            "plan_frames": [0, resolved_end - inp.range_start],
            "profile": inp.profile,
            "node_count": len(plan.nodes),
            "outputs": plan.outputs,
            "backends": backends,
            "executable": executable,
            "diagnostics": diagnostics,
            "cache": {
                "reusable_nodes": segment_cache["reusable_nodes"],
                "invalidated_nodes": segment_cache["invalidated_nodes"],
                "segments": segment_cache["segments"],
                "cached_segments": segment_cache["cached_segments"],
                "missing_segments": segment_cache["missing_segments"],
            },
            "estimated_peak_memory_mb": None,
            "renderer_telemetry": renderer_telemetry,
        }, p.revision, warnings=warnings,
            next_actions=["timeline_patch", "render_preview"])
    except Exception as e:  # noqa: BLE001
        return fail(e)


def render_storyboard_impl(settings, trust_store, project_id: str, n: int = 6,
                           revision: int | None = None) -> dict:
    from vidcraft.render import ffmpeg_backend, qa

    try:
        p, assets, meta = _render_inputs(settings, project_id, revision)
        seq = seq_context(settings, p)
        pre = qa.preflight(p, {k: str(v) for k, v in assets.items()}, meta, settings,
                           seq=seq or None, trust_store=trust_store)
        if not pre["ok"]:
            return fail_code("PREFLIGHT", "; ".join(pre["blocks"]),
                location={"project_id": project_id},
                suggestions=[{"action": "fix the preflight blocks, then retry"}])
        preview = find_existing_preview(settings, project_id, p, meta, seq)
        if preview is None:
            queued = queue_render(settings, trust_store, project_id, p, assets, meta,
                                   settings.project_dir(project_id) / "renders" / f"preview_r{p.revision}.mp4",
                                   crf=30, preset="veryfast", kind="preview",
                                   sequence_context=seq)
            if queued.get("ok") and queued.get("data", {}).get("status") == "completed":
                cached_preview = queued["data"].get("artifacts", {}).get("preview")
                if cached_preview:
                    preview = Path(cached_preview)
            if preview is None:
                queued["note"] = ("no verifiable preview for this revision yet; storyboard queued "
                                  "behind it — poll job_get, then call render_storyboard again")
                return queued
        sheet = settings.project_dir(project_id) / "renders" / f"storyboard_r{p.revision}.jpg"
        ffmpeg_backend.storyboard(settings, preview, sheet, n=min(max(n, 1), 12))
        return ok({"sheet": str(sheet), "video": str(preview)}, p.revision,
                   warnings=pre["warns"], next_actions=["render_preview", "qa_inspect"])
    except Exception as e:  # noqa: BLE001
        return fail(e)


def render_preview_impl(settings, trust_store, project_id: str, *,
                        revision: int | None = None, **delivery_kwargs) -> dict:
    from vidcraft.render import qa

    from vidcraft.mcp.contracts import DeliveryIn

    try:
        p, assets, meta = _render_inputs(settings, project_id, revision)
        seq = seq_context(settings, p)
        pre = qa.preflight(p, {k: str(v) for k, v in assets.items()}, meta, settings,
                           seq=seq or None, trust_store=trust_store)
        if not pre["ok"]:
            return fail_code("PREFLIGHT", "; ".join(pre["blocks"]),
                location={"project_id": project_id},
                suggestions=[{"action": "fix the preflight blocks, then retry"}])
        out = settings.project_dir(project_id) / "renders" / f"preview_r{p.revision}.mp4"
        rec = queue_render(settings, trust_store, project_id, p, assets, meta, out,
                            crf=30, preset="veryfast", kind="preview",
                            delivery=delivery_request(DeliveryIn(**delivery_kwargs)),
                            sequence_context=seq)
        if rec.get("ok"):
            rec.setdefault("data", {}).setdefault("warnings", pre["warns"])
        return rec
    except Exception as e:  # noqa: BLE001
        return fail(e)


def render_export_impl(settings, trust_store, project_id: str, audio_only: bool = False,
                       subtitles: bool = False, strict: bool = False,
                       allow_fallbacks: list[str] | None = None,
                       commercial: bool | None = None, *, revision: int | None = None,
                       review_token: str | None = None,
                       **delivery_kwargs) -> dict:
    from vidcraft.render.preflight_strict import StrictPreflightPolicy, evaluate, format_message
    from vidcraft.render.provenance import export_provenance

    from vidcraft.mcp.contracts import DeliveryIn

    try:
        p, assets, meta = _render_inputs(settings, project_id, revision)
        seq = seq_context(settings, p)
        if review_token is not None and review_token != _review_token(
                p, assets, meta, seq, strict=strict, commercial=commercial,
                allow_fallbacks=allow_fallbacks):
            return fail_code(
                "CONFLICT", "Render inputs or review options changed since QA",
                location={"project_id": project_id},
                details={"current_revision": p.revision,
                         "sequence_revisions": {pid: child.revision
                                                for pid, child in seq.get("projects", {}).items()}},
                suggestions=[{"action": "qa_inspect", "params": {
                    "project_id": project_id, "revision": p.revision, "strict": strict,
                    "commercial": commercial, "allow_fallbacks": allow_fallbacks or []}}])
        provenance = export_provenance(
            p, meta, seq=seq, commercial=commercial,
            caption_fonts=tuple(settings.caption_fonts))
        pre = evaluate(
            p, {k: str(v) for k, v in assets.items()}, meta, settings,
            seq=seq or None, trust_store=trust_store, strict=strict,
            policy=StrictPreflightPolicy(allow_fallbacks=allow_fallbacks or [],
                                         commercial=commercial),
            provenance=provenance)
        if not pre["ok"]:
            params = {"strict": strict, "commercial": commercial}
            return fail_code(
                "PREFLIGHT", format_message(pre) if strict else "; ".join(pre["blocks"]),
                location={"project_id": project_id},
                details={"strict" if strict else "preflight": pre},
                suggestions=[{"action": "qa_inspect", "params": params}])
        exports = settings.project_dir(project_id) / "exports"
        if audio_only:
            rec = queue_audio_export(settings, project_id, p,
                                      {**assets, **seq.get("assets", {})}, seq, exports,
                                      delivery_kwargs.get("audio_bitrate", "192k"),
                                      delivery_kwargs.get("channels", 0), subtitles,
                                      provenance=provenance, asset_meta={**meta, **seq.get("meta", {})})
            if rec.get("ok"):
                rec.setdefault("data", {}).setdefault("warnings", pre["warns"])
            return rec
        out = exports / f"export_r{p.revision}.mp4"
        rec = queue_render(settings, trust_store, project_id, p, assets, meta, out,
                            crf=18, preset="medium", kind="export",
                            provenance=provenance, sequence_context=seq, subtitles=subtitles,
                            delivery=delivery_request(DeliveryIn(
                                **{k: v for k, v in delivery_kwargs.items()
                                   if k in DeliveryIn.model_fields})))
        if rec.get("ok"):
            rec.setdefault("data", {}).setdefault("warnings", pre["warns"])
        return rec
    except Exception as e:  # noqa: BLE001
        return fail(e)


def qa_inspect_impl(settings, trust_store, inp) -> dict:
    try:
        out, rev = inspect_project_qa(
            settings,
            trust_store,
            project_id=inp.project_id,
            artifact=getattr(inp, "artifact", "") or "",
            profile=getattr(inp, "profile", "final") or "final",
            revision=getattr(inp, "revision", None),
            scopes=bool(getattr(inp, "scopes", False)),
            strict=bool(getattr(inp, "strict", False)),
            allow_fallbacks=list(getattr(inp, "allow_fallbacks", []) or []),
            commercial=getattr(inp, "commercial", None),
        )
        return ok(out, rev)
    except Exception as e:  # noqa: BLE001
        return fail(e)

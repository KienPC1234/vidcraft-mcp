"""Render/compile/storyboard/export tools."""
from __future__ import annotations

import hashlib
from fractions import Fraction

from .common import (
    BACKEND_BY_KIND,
    artifact_scopes,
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
        }, p.revision, warnings=warnings,
            next_actions=["timeline_patch", "render_preview"])
    except Exception as e:  # noqa: BLE001
        return fail(e)


def render_storyboard_impl(settings, trust_store, project_id: str, n: int = 6) -> dict:
    from vidcraft.app.service import asset_paths, get_assets_manifest
    from vidcraft.render import ffmpeg_backend, qa
    from vidcraft.storage.store import load_project

    try:
        p = load_project(settings, project_id)
        assets = asset_paths(settings, project_id)
        meta = get_assets_manifest(settings, project_id)
        seq = seq_context(settings, p)
        pre = qa.preflight(p, {k: str(v) for k, v in assets.items()}, meta, settings,
                           seq=seq or None, trust_store=trust_store)
        if not pre["ok"]:
            return fail_code("PREFLIGHT", "; ".join(pre["blocks"]),
                location={"project_id": project_id},
                suggestions=[{"action": "fix the preflight blocks, then retry"}])
        preview = find_existing_preview(settings, project_id, p, meta)
        if preview is None:
            queued = queue_render(settings, trust_store, project_id, p, assets, meta,
                                   settings.project_dir(project_id) / "renders" / f"preview_r{p.revision}.mp4",
                                   crf=30, preset="veryfast", kind="preview")
            queued["note"] = ("no verifiable preview for this revision yet; storyboard queued "
                              "behind it — poll job_get, then call render_storyboard again")
            return queued
        sheet = settings.project_dir(project_id) / "renders" / f"storyboard_r{p.revision}.jpg"
        ffmpeg_backend.storyboard(settings, preview, sheet, n=min(max(n, 1), 12))
        return ok({"sheet": str(sheet), "video": str(preview)}, p.revision,
                   warnings=pre["warns"], next_actions=["render_preview", "render_export"])
    except Exception as e:  # noqa: BLE001
        return fail(e)


def render_preview_impl(settings, trust_store, project_id: str, **delivery_kwargs) -> dict:
    from vidcraft.app.service import asset_paths, get_assets_manifest
    from vidcraft.render import qa
    from vidcraft.storage.store import load_project

    from vidcraft.mcp.contracts import DeliveryIn

    try:
        p = load_project(settings, project_id)
        assets = asset_paths(settings, project_id)
        meta = get_assets_manifest(settings, project_id)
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
                            delivery=delivery_request(DeliveryIn(**delivery_kwargs)))
        if rec.get("ok"):
            rec.setdefault("data", {}).setdefault("warnings", pre["warns"])
        return rec
    except Exception as e:  # noqa: BLE001
        return fail(e)


def render_export_impl(settings, trust_store, project_id: str, audio_only: bool = False,
                       subtitles: bool = False, strict: bool = False,
                       allow_fallbacks: list[str] | None = None,
                       commercial: bool | None = None,
                       **delivery_kwargs) -> dict:
    from vidcraft.app.service import asset_paths, get_assets_manifest
    from vidcraft.render import qa
    from vidcraft.render import subtitles as subtitle_export
    from vidcraft.storage.store import load_project

    from vidcraft.mcp.contracts import DeliveryIn

    try:
        p = load_project(settings, project_id)
        assets = asset_paths(settings, project_id)
        meta = get_assets_manifest(settings, project_id)
        seq = seq_context(settings, p)
        strict_report = None
        if strict:
            from vidcraft.render.preflight_strict import (
                StrictPreflightPolicy,
                evaluate as strict_evaluate,
                format_message,
            )

            strict_report = strict_evaluate(
                p, {k: str(v) for k, v in assets.items()}, meta, settings,
                seq=seq or None, trust_store=trust_store,
                policy=StrictPreflightPolicy(
                    allow_fallbacks=list(allow_fallbacks or []),
                    commercial=commercial))
            pre = strict_report["base"]
            if not strict_report["ok"]:
                return fail_code(
                    "PREFLIGHT", format_message(strict_report),
                    location={"project_id": project_id},
                    details={"strict": strict_report},
                    suggestions=[{"action": "qa_inspect",
                                  "params": {"strict": True}},
                                 {"hint": "fix the named timeline feature, or "
                                            "pass allow_fallbacks=[code] after review"}])
        else:
            pre = qa.preflight(p, {k: str(v) for k, v in assets.items()}, meta,
                               settings, seq=seq or None,
                               trust_store=trust_store)
        if not pre["ok"]:
            return fail_code("PREFLIGHT", "; ".join(pre["blocks"]),
                location={"project_id": project_id},
                suggestions=[{"action": "fix the preflight blocks, then retry"}])
        exports = settings.project_dir(project_id) / "exports"
        srt_path = None
        if subtitles:
            rate = Fraction(p.timebase.fps_num, max(p.timebase.fps_den, 1))
            srt_path = subtitle_export.write_srt(
                p, rate, exports / f"export_r{p.revision}.srt")
        if audio_only:
            rec = queue_audio_export(settings, project_id, p, assets, seq, exports,
                                      delivery_kwargs.get("audio_bitrate", "192k"),
                                      delivery_kwargs.get("channels", 0), srt_path)
            if rec.get("ok"):
                rec.setdefault("data", {}).setdefault("warnings", pre["warns"])
            return rec
        out = exports / f"export_r{p.revision}.mp4"
        rec = queue_render(settings, trust_store, project_id, p, assets, meta, out,
                            crf=18, preset="medium", kind="export",
                            delivery=delivery_request(DeliveryIn(
                                **{k: v for k, v in delivery_kwargs.items()
                                   if k in DeliveryIn.model_fields})))
        if rec.get("ok"):
            rec.setdefault("data", {}).setdefault("warnings", pre["warns"])
            if srt_path is not None:
                rec["data"]["subtitles"] = str(srt_path)
        return rec
    except Exception as e:  # noqa: BLE001
        return fail(e)


def qa_inspect_impl(settings, trust_store, inp) -> dict:
    from pathlib import Path as _Path

    from vidcraft.app.service import asset_paths, get_assets_manifest
    from vidcraft.storage.store import load_project

    try:
        from vidcraft.render import qa as _qa

        p = load_project(settings, inp.project_id)
        assets = asset_paths(settings, inp.project_id)
        meta = get_assets_manifest(settings, inp.project_id)
        seq = seq_context(settings, p)
        if getattr(inp, "strict", False):
            from vidcraft.render.preflight_strict import (
                StrictPreflightPolicy,
                evaluate as strict_evaluate,
            )

            pre = strict_evaluate(
                p, {k: str(v) for k, v in assets.items()}, meta, settings,
                seq=seq or None, trust_store=trust_store,
                policy=StrictPreflightPolicy(
                    allow_fallbacks=list(getattr(inp, "allow_fallbacks", []) or []),
                    commercial=getattr(inp, "commercial", None)))
            out: dict = {"preflight": pre, "strict": True,
                         "legacy_preflight": pre["base"]}
        else:
            pre = _qa.preflight(p, {k: str(v) for k, v in assets.items()}, meta,
                                settings, seq=seq or None,
                                trust_store=trust_store)
            out = {"preflight": pre}
        if inp.artifact:
            art = _Path(inp.artifact).expanduser()
            if not art.exists():
                return fail_code("NOT_FOUND", f"Artifact not found: {inp.artifact}",
                    location={"artifact": inp.artifact},
                    suggestions=[{"action": "render an export first, then inspect it"}])
            post = _qa.post_export(settings, art, inp.profile)
            out["post_export"] = post
            if inp.scopes:
                out["scopes"] = artifact_scopes(art)
            return ok(out, p.revision)
        return ok(out, p.revision)
    except Exception as e:  # noqa: BLE001
        return fail(e)

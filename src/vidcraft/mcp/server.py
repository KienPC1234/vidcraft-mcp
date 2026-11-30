"""MCP facade: typed P0 tools only. No raw ffmpeg/shell/URL tools (master §18)."""
from __future__ import annotations

from pathlib import Path

from fastmcp import FastMCP
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from vidcraft.app.service import (
    asset_paths,
    cleanup_project,
    create_project,
    export_edited_images,
    get_assets_manifest,
    ingest_local,
    list_projects,
    open_project,
    package_project,
    project_health,
    relink_project,
    retarget_project,
)
from vidcraft.domain.errors import DomainError
from vidcraft.domain.operations import Op
from vidcraft.effects.registry import catalog_list, inspect_effect, require_tested
from vidcraft.render import ffmpeg_backend, qa
from vidcraft.settings import SETTINGS
from vidcraft.storage.jobs import cancel_job, get_job, submit_completed
from vidcraft.storage.store import branch_project, list_revisions, load_project, revert_project, save_revision
from vidcraft.timeline.transaction import apply_ops

mcp = FastMCP("vidcraft")


def _ok(data: dict, revision: int = 0, warnings: list | None = None, next_actions: list | None = None) -> dict:
    return {"ok": True, "data": data, "revision": revision,
            "warnings": warnings or [], "next_actions": next_actions or []}


def _fail(e: Exception) -> dict:
    if isinstance(e, DomainError):
        return e.envelope()
    return {"ok": False, "error": {"code": "INTERNAL", "message": str(e)[:800]}}


# ---------- project ----------

class ProjectCreateIn(BaseModel):
    name: str = "Untitled"
    profile: str = "short_vertical"
    media_mode: str = "copy"  # copy = portable self-contained | link = keep footage in place


@mcp.tool()
def project_create(inp: ProjectCreateIn) -> dict:
    """Create a project in the workspace (portable folder + manifest + registry)."""
    try:
        p = create_project(SETTINGS, inp.name, inp.profile, media_mode=inp.media_mode)
        return _ok({"project_id": p.project_id, "profile": p.profile_id,
                    "canvas": p.canvas.model_dump(), "revision": 1}, 1,
                   next_actions=["asset_ingest", "timeline_patch"])
    except Exception as e:  # noqa: BLE001
        return _fail(e)


@mcp.tool()
def project_list() -> dict:
    """List workspace projects from the registry (rescan if empty)."""
    try:
        return _ok({"projects": list_projects(SETTINGS)})
    except Exception as e:  # noqa: BLE001
        return _fail(e)


@mcp.tool()
def project_open(project_id: str) -> dict:
    """Open a project and restore state; reports missing footage (then relink)."""
    try:
        return _ok(open_project(SETTINGS, project_id))
    except Exception as e:  # noqa: BLE001
        return _fail(e)


class MaintainIn(BaseModel):
    project_id: str
    action: str = "relink"  # relink | package | cleanup | health | retarget | export_images
    dest: str = ""  # package destination zip / export_images out dir / retarget profile
    search_roots: list[str] = []  # extra relink search folders
    asset_ids: list[str] = []  # export_images selection (empty = all images)
    format: str = "JPEG"  # export_images format
    quality: int = 85  # export_images quality


@mcp.tool()
def project_maintain(inp: MaintainIn) -> dict:
    """Rare project ops merged in one tool: relink, package, cleanup, health,
    retarget (same-fps profile switch), export_images (standalone photo export)."""
    try:
        if inp.action == "relink":
            return _ok(relink_project(SETTINGS, inp.project_id, inp.search_roots or None))
        if inp.action == "package":
            return _ok(package_project(SETTINGS, inp.project_id, inp.dest))
        if inp.action == "cleanup":
            return _ok(cleanup_project(SETTINGS, inp.project_id))
        if inp.action == "health":
            return _ok(project_health(SETTINGS, inp.project_id))
        if inp.action == "retarget":
            return _ok(retarget_project(SETTINGS, inp.project_id, inp.dest))
        if inp.action == "export_images":
            aids = inp.asset_ids or [aid for aid, info in
                                     get_assets_manifest(SETTINGS, inp.project_id).items()
                                     if info.get("kind") == "image"]
            return _ok(export_edited_images(SETTINGS, inp.project_id, aids,
                                            inp.format, inp.quality, inp.dest))
        return {"ok": False, "error": {"code": "SCHEMA",
                "message": "unknown action (relink|package|cleanup|health|retarget|export_images)"}}
    except Exception as e:  # noqa: BLE001
        return _fail(e)


class AssetIngestIn(BaseModel):
    project_id: str
    path: str = Field(description="Local file path inside approved folder")
    mode: str = Field(default="project",
                       description="copy (portable), link (reference), or project (use manifest default)")


@mcp.tool()
def asset_ingest(inp: AssetIngestIn) -> dict:
    """Ingest a local image/video/audio file (copy into source/ or link by reference)."""
    try:
        meta = ingest_local(SETTINGS, inp.project_id, Path(inp.path).expanduser(), mode=inp.mode)
        return _ok({"asset": meta}, load_project(SETTINGS, inp.project_id).revision,
                   next_actions=["timeline_patch"])
    except Exception as e:  # noqa: BLE001
        return _fail(e)


@mcp.tool()
def asset_inspect(project_id: str) -> dict:
    """List ingested assets + probe metadata."""
    try:
        m = get_assets_manifest(SETTINGS, project_id)
        return _ok({"assets": list(m.values())}, load_project(SETTINGS, project_id).revision)
    except Exception as e:  # noqa: BLE001
        return _fail(e)


# ---------- timeline ----------

@mcp.tool()
def timeline_get(project_id: str, summary: bool = True) -> dict:
    """Read timeline. summary=true keeps tokens small (default)."""
    try:
        p = load_project(SETTINGS, project_id)
        if summary:
            return _ok({"project_id": p.project_id, "revision": p.revision,
                        "duration_frames": p.duration_frames(),
                        "tracks": [{"id": t.id, "type": t.type, "clips": len(t.clips)} for t in p.tracks],
                        "transitions": len(p.transitions)}, p.revision)
        return _ok(p.model_dump(), p.revision)
    except Exception as e:  # noqa: BLE001
        return _fail(e)


class PatchIn(BaseModel):
    project_id: str
    base_revision: int
    ops: list[dict]
    request_id: str = ""
    dry_run: bool = False


@mcp.tool()
def timeline_patch(inp: PatchIn) -> dict:
    """Atomic patch: all ops or none. Schema-validated, conflicts detected.

    import_srt ops are expanded server-side to add_text first; image_adjust
    stacks persist to the asset manifest only on commit (never on dry-run).
    """
    try:
        from vidcraft.app.service import apply_asset_edits, expand_import_srt

        p = load_project(SETTINGS, inp.project_id)
        if inp.base_revision != p.revision:
            return {"ok": False, "error": {"code": "CONFLICT", "message": "Stale base_revision",
                    "details": {"current_revision": p.revision, "base_revision": inp.base_revision},
                    "recoverable": True,
                    "suggestions": [{"action": "timeline_get then retry with fresh base_revision"}]}}
        # server-side macro expansion before validation
        raw_ops: list[dict] = []
        srt_cues = 0
        for op in inp.ops:
            if isinstance(op, dict) and op.get("op") == "import_srt":
                expanded, skipped = expand_import_srt(SETTINGS, inp.project_id, op)
                raw_ops.extend(expanded)
                srt_cues += len(expanded)
            else:
                raw_ops.append(op)
        # schema gate: unknown ops / bad params rejected with field errors
        try:
            ops: list[Op] = TypeAdapter(list[Op]).validate_python(raw_ops)
        except ValidationError as ve:
            return {"ok": False, "error": {"code": "SCHEMA",
                    "message": f"Invalid ops: {ve.errors(include_url=False)[:3]}",
                    "recoverable": True,
                    "suggestions": [{"action": "fix op fields per timeline_patch schema"}]}}
        # effect honesty gate: experimental effects blocked with clear error
        for op in ops:
            if op.op == "set_effect":
                require_tested(op.effect_id)
        nxt, impact = apply_ops(p, ops)
        if srt_cues:
            impact["srt_cues_imported"] = srt_cues
        if inp.dry_run:
            return _ok({"dry_run": True, "impact": impact, "would_be_revision": p.revision + 1}, p.revision,
                       next_actions=["timeline_patch(commit)", "render_storyboard"])
        manifest_touched = apply_asset_edits(SETTINGS, inp.project_id, impact.get("asset_edits", []))
        nxt.revision = p.revision + 1
        save_revision(SETTINGS, nxt)
        if manifest_touched:
            impact["asset_stacks_updated"] = manifest_touched
        return _ok({"new_revision": nxt.revision, "impact": impact}, nxt.revision,
                   next_actions=["render_storyboard", "render_preview"])
    except Exception as e:  # noqa: BLE001
        return _fail(e)


@mcp.tool()
def effect_catalog(family: str | None = None) -> dict:
    """List tested effects (capability-filtered). Experimental hidden by default."""
    try:
        defs = catalog_list(family=family, tested_only=True)
        return _ok({"effects": [{"id": d.id, "label": d.label, "family": d.family,
                                 "params": d.params} for d in defs]})
    except Exception as e:  # noqa: BLE001
        return _fail(e)


@mcp.tool()
def effect_inspect(effect_id: str) -> dict:
    try:
        return _ok(inspect_effect(effect_id).model_dump())
    except Exception as e:  # noqa: BLE001
        return _fail(e)


class HistoryIn(BaseModel):
    project_id: str
    action: str = "list"  # list | branch | revert
    name: str = ""
    revision: int = 0


@mcp.tool()
def timeline_history(inp: HistoryIn) -> dict:
    """List revisions, snapshot a branch, or revert to a prior revision (assets untouched)."""
    try:
        if inp.action == "list":
            revs = list_revisions(SETTINGS, inp.project_id)
            cur = load_project(SETTINGS, inp.project_id).revision
            return _ok({"revisions": revs, "current": cur}, cur)
        if inp.action == "branch":
            if not inp.name:
                return {"ok": False, "error": {"code": "SCHEMA", "message": "branch needs a name"}}
            out = branch_project(SETTINGS, inp.project_id, inp.name)
            cur = load_project(SETTINGS, inp.project_id).revision
            return _ok({"branch": inp.name, "snapshot": str(out)}, cur)
        if inp.action == "revert":
            if not inp.revision:
                return {"ok": False, "error": {"code": "SCHEMA", "message": "revert needs a revision"}}
            p = revert_project(SETTINGS, inp.project_id, inp.revision)
            return _ok({"reverted_to": p.revision, "duration_frames": p.duration_frames()}, p.revision)
        return {"ok": False, "error": {"code": "SCHEMA", "message": f"unknown action {inp.action}"}}
    except Exception as e:  # noqa: BLE001
        return _fail(e)


@mcp.tool()
def job_get(project_id: str, job_id: str) -> dict:
    """Poll a job handle (M1 jobs complete inline)."""
    try:
        return _ok({"job": get_job(SETTINGS, project_id, job_id)})
    except Exception as e:  # noqa: BLE001
        return _fail(e)


@mcp.tool()
def job_cancel(project_id: str, job_id: str) -> dict:
    """Cancel a job (M1 sync jobs: no-op with clear note)."""
    try:
        return _ok(cancel_job(SETTINGS, project_id, job_id))
    except Exception as e:  # noqa: BLE001
        return _fail(e)


# ---------- settings & secrets (v3.4): status only, never secrets ----------

@mcp.tool()
def settings_open(tab: str = "providers") -> dict:
    """Open the VIDCraft Settings GUI (separate process) at a tab. Agent cannot pass commands."""
    try:
        from vidcraft.gui.settings_app import TABS, HeadlessError, launch

        if tab not in TABS:
            return {"ok": False, "error": {"code": "SCHEMA",
                    "message": f"tab must be one of {list(TABS)}"}}
        try:
            pid = launch(tab)
        except HeadlessError as e:
            return {"ok": False, "error": {"code": "HEADLESS_NO_DISPLAY",
                    "message": str(e), "recoverable": True,
                    "suggestions": [{"action": "use CLI: vidcraft settings-status"}]}}
        return _ok({"launched": True, "pid": pid, "tab": tab},
                   next_actions=["settings_status"])
    except Exception as e:  # noqa: BLE001
        return _fail(e)


@mcp.tool()
def settings_status() -> dict:
    """Which providers/models are configured. Booleans only — keys never leave the credential store."""
    try:
        from vidcraft.config import manager
        from vidcraft.config.secrets import SecretsStore

        cfg = manager.load()
        store = SecretsStore()
        return _ok({"providers": store.status_all(),
                    "secrets_backend": store.backend,
                    "whisper_model": cfg.ai.whisper_model,
                    "workspace_override": manager.effective_workspace(cfg),
                    "config_version": cfg.version})
    except Exception as e:  # noqa: BLE001
        return _fail(e)


class ProviderTestIn(BaseModel):
    provider: str = Field(description="pexels | pixabay | openai | groq")


@mcp.tool()
def settings_provider_test(inp: ProviderTestIn) -> dict:
    """Test if a stored key works (connectivity check). Returns status codes only, never the key."""
    try:
        from vidcraft.config import provider_test
        from vidcraft.config.schema import PROVIDER_IDS
        from vidcraft.config.secrets import SecretsStore

        if inp.provider not in PROVIDER_IDS:
            return {"ok": False, "error": {"code": "SCHEMA",
                    "message": f"unknown provider {inp.provider}"}}
        store = SecretsStore()
        key = store.get(inp.provider)  # server-side only, never echoed back
        if not key:
            return _ok({"provider": inp.provider, "ok": False, "code": "NOT_CONFIGURED",
                        "next": "open VIDCraft Settings (settings_open) and save a key"})
        res = provider_test.test_provider(inp.provider, key)
        del key
        return _ok({"provider": inp.provider, **res})
    except Exception as e:  # noqa: BLE001
        return _fail(e)


@mcp.tool()
def settings_capabilities() -> dict:
    """Hardware, ffmpeg encoders, models available — for agent planning (e.g. pick CPU vs GPU)."""
    try:
        from vidcraft.config import diagnostics
        from vidcraft.config.secrets import SecretsStore

        info = diagnostics.collect(SETTINGS, bench=False)
        store = SecretsStore()
        info["providers_configured"] = [k for k, v in store.status_all().items() if v["configured"]]
        return _ok(info)
    except Exception as e:  # noqa: BLE001
        return _fail(e)


# ---------- render ----------

@mcp.tool()
def render_storyboard(project_id: str, n: int = 6) -> dict:
    """Render contact sheet from current timeline (needs a preview/export first or auto quick-export)."""
    try:
        p = load_project(SETTINGS, project_id)
        assets = asset_paths(SETTINGS, project_id)
        meta = get_assets_manifest(SETTINGS, project_id)
        pre = qa.preflight(p, {k: str(v) for k, v in assets.items()}, meta, SETTINGS)
        if not pre["ok"]:
            return {"ok": False, "error": {"code": "PREFLIGHT", "message": "; ".join(pre["blocks"])}}
        preview = SETTINGS.project_dir(project_id) / "renders" / f"preview_r{p.revision}.mp4"
        if not preview.exists():
            ffmpeg_backend.render_project(SETTINGS, p, assets, preview,
                                          crf=30, preset="veryfast", asset_meta=meta)
        sheet = SETTINGS.project_dir(project_id) / "renders" / f"storyboard_r{p.revision}.jpg"
        ffmpeg_backend.storyboard(SETTINGS, preview, sheet, n=min(max(n, 1), 12))
        return _ok({"sheet": str(sheet), "video": str(preview)}, p.revision,
                   warnings=pre["warns"], next_actions=["render_preview", "render_export"])
    except Exception as e:  # noqa: BLE001
        return _fail(e)


@mcp.tool()
def render_preview(project_id: str) -> dict:
    try:
        p = load_project(SETTINGS, project_id)
        assets = asset_paths(SETTINGS, project_id)
        meta = get_assets_manifest(SETTINGS, project_id)
        out = SETTINGS.project_dir(project_id) / "renders" / f"preview_r{p.revision}.mp4"
        ffmpeg_backend.render_project(SETTINGS, p, assets, out,
                                      crf=30, preset="veryfast", asset_meta=meta)
        warns = qa.preflight(p, {k: str(v) for k, v in assets.items()}, meta, SETTINGS)["warns"]
        job = submit_completed(SETTINGS, project_id, "render.preview",
                               {"preview": str(out)}, p.revision)
        return _ok({"preview": str(out), "job_id": job["job_id"]}, p.revision,
                   warnings=warns, next_actions=["render_storyboard", "render_export"])
    except Exception as e:  # noqa: BLE001
        return _fail(e)


@mcp.tool()
def render_export(project_id: str) -> dict:
    try:
        p = load_project(SETTINGS, project_id)
        assets = asset_paths(SETTINGS, project_id)
        meta = get_assets_manifest(SETTINGS, project_id)
        pre = qa.preflight(p, {k: str(v) for k, v in assets.items()}, meta, SETTINGS)
        if not pre["ok"]:
            return {"ok": False, "error": {"code": "PREFLIGHT", "message": "; ".join(pre["blocks"])}}
        out = SETTINGS.project_dir(project_id) / "exports" / f"export_r{p.revision}.mp4"
        ffmpeg_backend.render_project(SETTINGS, p, assets, out,
                                      crf=18, preset="medium", asset_meta=meta)
        job = submit_completed(SETTINGS, project_id, "render.export",
                               {"export": str(out), "revision": p.revision}, p.revision)
        return _ok({"export": str(out), "revision": p.revision, "job_id": job["job_id"]},
                   p.revision, warnings=pre["warns"])
    except Exception as e:  # noqa: BLE001
        return _fail(e)


class MediaScanIn(BaseModel):
    project_id: str = Field(description="Project containing the asset")
    asset_id: str = Field(description="Ingested asset id to analyze")
    kinds: list[str] = Field(default=["silence"],
                             description="Subset of silence|black|freeze (classical DSP, no ML)")


@mcp.tool()
def media_scan(inp: MediaScanIn) -> dict:
    """Signal-based media findings (silence/black/freeze ranges) as edit
    suggestions. Nothing is cut automatically; agent dry-runs, user approves."""
    try:
        from vidcraft.render import scan as _scan

        allowed = {"silence", "black", "freeze"}
        kinds = [k for k in inp.kinds if k in allowed]
        if not kinds:
            return {"ok": False, "error": {"code": "SCHEMA",
                    "message": "kinds must be a non-empty subset of silence|black|freeze"}}
        paths = asset_paths(SETTINGS, inp.project_id)
        src = paths.get(inp.asset_id)
        if src is None or not Path(src).exists():
            return {"ok": False, "error": {"code": "NOT_FOUND",
                    "message": f"Asset {inp.asset_id} missing (relink first)"}}
        return _ok(_scan.scan_media(SETTINGS, src, kinds))
    except Exception as e:  # noqa: BLE001
        return _fail(e)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()

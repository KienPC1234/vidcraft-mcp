"""Shared application-layer preview, QA preflight, and review token helpers.

Extracted so application workflows (review evidence, Simple MCP, Full MCP)
reuse the exact same execution, validation, and artifact paths without `app/`
ever importing from `mcp/` (TD-01).
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vidcraft.app.sequences import build_render_context
from vidcraft.domain.errors import err
from vidcraft.domain.models import Project
from vidcraft.render.provenance import export_provenance
from vidcraft.settings import Settings, is_path_allowed
from vidcraft.storage.locks import project_lock
from vidcraft.storage.project_id import validate_project_id
from vidcraft.storage.store import load_project, write_json

MAX_INLINE_BYTES = 8 * 1024 * 1024
_DELIVERY_FRAME_CLOCK = 1


def timeline_assets_sha(project: Project, meta: dict[str, Any]) -> tuple[str, str]:
    """Content hashes identifying a timeline+manifest state."""
    try:
        timeline_sha = hashlib.sha256(
            project.model_dump_json().encode("utf-8")
        ).hexdigest()
    except Exception:  # noqa: BLE001
        timeline_sha = f"rev:{project.revision}"
    try:
        assets_sha = hashlib.sha256(
            json.dumps(
                meta, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, default=str,
            ).encode("utf-8")
        ).hexdigest()
    except Exception:  # noqa: BLE001
        assets_sha = "unknown"
    return timeline_sha, assets_sha


def seq_context(settings: Settings, project: Project) -> dict[str, Any]:
    """Nested-sequence render context (projects + merged assets/meta)."""
    ctx = build_render_context(settings, project)
    if not ctx["projects"]:
        return {}
    return ctx


def load_edit_revision(
    settings: Settings,
    project_id: str,
    revision: int | None = None,
) -> Project:
    """Load a project and enforce optional expected revision."""
    from vidcraft.domain.errors import require_revision

    try:
        project = load_project(settings, project_id)
    except FileNotFoundError:
        raise err(
            "NOT_FOUND",
            "Project does not exist in this workspace",
            location={"project_id": project_id},
            suggestions=[{"action": "project_list"}],
        ) from None
    require_revision(project_id, project.revision, revision)
    return project


def render_inputs(
    settings: Settings,
    project_id: str,
    revision: int | None,
) -> tuple[Project, dict[str, Path], dict[str, Any]]:
    """Atomically load revision-pinned project, existing file paths, and manifest."""
    from vidcraft.app.assets import _resolve_asset, get_assets_manifest

    with project_lock(settings, project_id):
        project = load_edit_revision(settings, project_id, revision)
        meta = get_assets_manifest(settings, project_id)
    paths = {aid: _resolve_asset(settings, project_id, info) for aid, info in meta.items()}
    return project, {aid: path for aid, path in paths.items() if path.is_file()}, meta


def compute_review_token(
    project: Project,
    assets: dict[str, Path],
    meta: dict[str, Any],
    seq: dict[str, Any],
    *,
    strict: bool,
    commercial: bool | None,
    allow_fallbacks: list[str] | None,
) -> str:
    """Compute a stable SHA-256 review token pinning QA inputs and timeline state."""
    state = {
        "project": timeline_assets_sha(project, meta),
        "sequences": {
            pid: timeline_assets_sha(child, {})[0]
            for pid, child in seq.get("projects", {}).items()
        },
        "sequence_manifest": seq.get("meta", {}),
        "available_assets": sorted(assets),
        "available_sequence_assets": sorted(
            aid for aid, path in seq.get("assets", {}).items() if Path(path).is_file()
        ),
        "strict": strict,
        "commercial": commercial,
        "allow_fallbacks": sorted(set(allow_fallbacks or [])),
    }
    payload = json.dumps(state, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def artifact_scopes(art: Path, samples: int = 3) -> list[dict[str, Any]]:
    """Measure luminance/chrominance scopes on evenly spaced frames (no verdicts)."""
    from vidcraft.render import frames as _frames
    from vidcraft.render import scopes as _scopes

    dur = float(_frames.duration_sec(art) or 0.0)
    times = [0.0] if dur <= 0 else [round(dur * i / samples, 3) for i in range(samples)]
    out: list[dict[str, Any]] = []
    for t in times:
        grabbed = _frames.grab_frames(art, [t])
        if not grabbed:
            continue
        out.append({"t": t, **_scopes.scopes_bundle(grabbed[0])})
    return out


@dataclass(frozen=True)
class ExportPlan:
    """Single-snapshot export preflight shared by QA, Full MCP, and Simple MCP."""

    project: Project
    assets: dict[str, Path]
    meta: dict[str, Any]
    seq: dict[str, Any]
    provenance: Any
    pre: dict[str, Any]
    review_token: str
    strict: bool

    @property
    def revision(self) -> int:
        return self.project.revision


def plan_export(
    settings: Settings,
    trust_store: Any,
    *,
    project_id: str,
    revision: int | None = None,
    strict: bool = False,
    allow_fallbacks: list[str] | None = None,
    commercial: bool | None = None,
) -> ExportPlan:
    """Load inputs once and compute provenance, strict preflight, and review token."""
    from vidcraft.render.preflight_strict import StrictPreflightPolicy, evaluate

    validate_project_id(project_id)
    project, assets, meta = render_inputs(settings, project_id, revision)
    seq = seq_context(settings, project)
    policy = StrictPreflightPolicy(
        allow_fallbacks=list(allow_fallbacks or []),
        commercial=commercial,
    )
    provenance = export_provenance(
        project,
        meta,
        seq=seq,
        commercial=commercial,
        caption_fonts=tuple(settings.caption_fonts),
    )
    pre = evaluate(
        project,
        {k: str(v) for k, v in assets.items()},
        meta,
        settings,
        seq=seq or None,
        trust_store=trust_store,
        strict=strict,
        policy=policy,
        provenance=provenance,
    )
    token = compute_review_token(
        project,
        assets,
        meta,
        seq,
        strict=strict,
        commercial=policy.commercial,
        allow_fallbacks=policy.allow_fallbacks,
    )
    return ExportPlan(
        project=project,
        assets=assets,
        meta=meta,
        seq=seq,
        provenance=provenance,
        pre=pre,
        review_token=token,
        strict=strict,
    )


def verify_export_artifact(
    settings: Settings,
    *,
    project_id: str,
    artifact: str,
    profile: str = "final",
    revision: int | None = None,
    include_scopes: bool = False,
) -> dict[str, Any]:
    """Verify an existing export artifact without rerunning static preflight."""
    from vidcraft.render import qa as _qa

    if revision is not None:
        validate_project_id(project_id)
        load_edit_revision(settings, project_id, revision)
    art = Path(artifact).expanduser()
    if not is_path_allowed(settings, art) and not art.resolve().is_relative_to(
        settings.project_dir(project_id).resolve()
    ):
        raise err("POLICY", "Artifact is outside approved roots")
    if not art.is_file():
        raise err(
            "NOT_FOUND",
            f"Artifact not found: {artifact}",
            location={"artifact": artifact},
            suggestions=[{"action": "render an export first, then inspect it"}],
        )
    out: dict[str, Any] = {"post_export": _qa.post_export(settings, art, profile)}
    if include_scopes:
        out["scopes"] = artifact_scopes(art)
    return out


def inspect_project_qa(
    settings: Settings,
    trust_store: Any,
    *,
    project_id: str,
    artifact: str = "",
    profile: str = "final",
    revision: int | None = None,
    scopes: bool = False,
    strict: bool = False,
    allow_fallbacks: list[str] | None = None,
    commercial: bool | None = None,
) -> tuple[dict[str, Any], int]:
    """Run static preflight (plus optional post-export checks and scopes) in app layer."""
    plan = plan_export(
        settings,
        trust_store,
        project_id=project_id,
        revision=revision,
        strict=strict,
        allow_fallbacks=allow_fallbacks,
        commercial=commercial,
    )
    pre = plan.pre
    if strict:
        out: dict[str, Any] = {
            "preflight": pre,
            "strict": True,
            "legacy_preflight": pre["base"],
        }
    else:
        out = {
            "preflight": {
                **pre["base"],
                "ok": pre["ok"],
                "blocks": pre["blocks"],
                "warns": pre["warns"],
            }
        }
    if pre["ok"]:
        out["review_token"] = plan.review_token
    if artifact:
        out.update(
            verify_export_artifact(
                settings,
                project_id=project_id,
                artifact=artifact,
                profile=profile,
                include_scopes=scopes,
            )
        )
    return out, plan.revision


def write_frame_artifact(
    settings: Settings,
    project_id: str,
    result: Any,
    module_hashes: list[str],
) -> Path:
    """Persist a rendered preview PNG and verification sidecar under preview_frames."""
    project = settings.project_dir(project_id).resolve()
    root = project / "renders" / "preview_frames"
    if project != settings.data_dir.resolve() / project_id or root.resolve() != root:
        raise err("POLICY", "Timeline frame output directory escapes the workspace")
    root.mkdir(parents=True, exist_ok=True)
    final = root / (
        f"frame_r{result.revision}_f{result.frame_index}_"
        f"{result.quality}_{result.cache_key[:12]}.png"
    )
    tmp = final.with_name(f".{final.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_bytes(result.png_bytes)
        os.replace(tmp, final)
        write_json(
            final.with_suffix(".json"),
            {
                "sha256": hashlib.sha256(result.png_bytes).hexdigest(),
                "vcm_hashes": module_hashes,
            },
        )
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
    try:
        pngs = sorted(
            root.glob("frame_*.png"),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
        for old in pngs[256:]:
            try:
                old.unlink(missing_ok=True)
                old.with_suffix(".json").unlink(missing_ok=True)
            except OSError:
                pass
    except OSError:
        pass
    return final


def preview_action_core(
    settings: Settings,
    trust_store: Any,
    *,
    action: str = "frame",
    project_id: str = "",
    revision: int = 0,
    frame: int = 0,
    quality: str = "standard",
    session_id: str = "",
    inline: bool = False,
    debug: bool = False,
    allow_v1_fallback: bool = True,
    require_fast: bool = False,
    request_id: str = "",
    timeout_ms: int = 120_000,
) -> tuple[dict[str, Any], int, list[str], list[str]]:
    """Core interactive preview execution reused by Full MCP, Simple MCP, and review evidence."""
    from vidcraft.app.assets import asset_paths, get_assets_manifest
    from vidcraft.codevideo.trust import TrustStore
    from vidcraft.preview.contracts import PreviewContext
    from vidcraft.preview.service import get_service

    if action in ("stats", "cache") and not project_id:
        service = get_service(settings)
        if action == "stats":
            return service.stats(), 0, [], []
        return service.cache.stats().model_dump(mode="json"), 0, [], []
    if not project_id:
        raise err("SCHEMA", "project_id is required", location={"project_id": ""})

    service = get_service(settings)
    if action == "session_open":
        state = service.sessions.open(project_id, revision=revision, quality=quality)
        return state.model_dump(mode="json"), revision, [], []
    if action == "session_close":
        closed = service.sessions.close(session_id)
        if not closed:
            raise err(
                "NOT_FOUND",
                f"preview session {session_id} not found",
                location={"session_id": session_id},
            )
        return {"session_id": session_id, "closed": True}, 0, [], []
    if action == "stats":
        return (
            {
                **service.stats(),
                "cache": service.cache.stats(project_id or None).model_dump(mode="json"),
            },
            0,
            [],
            [],
        )
    if action == "cache":
        return service.cache.stats(project_id or None).model_dump(mode="json"), 0, [], []
    if action != "frame":
        raise err("SCHEMA", f"unknown preview action {action!r}", location={"action": action})

    p = load_project(settings, project_id)
    if revision and int(revision) != int(p.revision):
        raise err(
            "CONFLICT",
            f"preview requested revision {revision} but the project is at revision {p.revision}",
            location={"requested_revision": int(revision), "current_revision": int(p.revision)},
            suggestions=[{"action": "project_open", "hint": "reload the project before requesting frames"}],
        )
    assets = asset_paths(settings, project_id)
    meta = get_assets_manifest(settings, project_id)
    seq = seq_context(settings, p)
    if seq:
        merged_assets = dict(assets)
        merged_assets.update(seq["assets"])
        merged_meta = dict(meta)
        merged_meta.update(seq["meta"])
        assets, meta = merged_assets, merged_meta

    store = trust_store if trust_store is not None else TrustStore()
    dependencies = [p, *(seq["projects"].values() if seq else [])]
    module_hashes = sorted({
        store.require_trusted(clip.vcm.module_hash, package_id=clip.vcm.module_id)
        for dependency in dependencies
        for track in dependency.tracks
        if not track.muted
        for clip in track.clips
        if clip.enabled and clip.vcm is not None
    })
    ctx = PreviewContext(
        request_id=request_id,
        session_id=session_id,
        allow_v1_fallback=bool(allow_v1_fallback),
        require_fast=bool(require_fast),
        timeout_ms=int(timeout_ms),
    )
    result = service.frame(
        p,
        assets,
        meta,
        int(frame),
        quality=quality,
        context=ctx,
        trust_store=store,
        sequences=seq["projects"] if seq else None,
    )
    for module_hash in module_hashes:
        store.require_trusted(module_hash)
    artifact = write_frame_artifact(settings, project_id, result, module_hashes)
    data = result.model_dump(mode="json")
    data["renderer_telemetry"] = dict(result.telemetry)
    data["path"] = str(artifact)
    data["image_uri"] = f"vidcraft://frames/{project_id}/timeline/{artifact.name}"
    if debug:
        authored = (
            frame
            if result.authored_frame is None and not p.transitions
            else result.authored_frame
        )
        data["debug"] = {
            "authored_frame": authored,
            "active_clips": [
                {
                    "track_id": track.id,
                    "track_type": track.type,
                    "clip_id": clip.id,
                    "asset_id": clip.asset_id,
                    "sequence_id": clip.sequence_id,
                    "module_id": clip.vcm.module_id if clip.vcm else "",
                    "bindings": clip.vcm.bindings if clip.vcm else {},
                }
                for track in p.tracks
                if not track.muted
                for clip in track.clips
                if authored is not None
                and clip.enabled
                and clip.start_frame <= authored < clip.start_frame + clip.duration_frames
            ][:80],
        }
    data["frame_count_hint"] = (
        "frame_index is the rendered/output clock "
        "(transitions fold the authored timeline)"
    )
    if inline:
        png = result.png_bytes
        if png and len(png) <= MAX_INLINE_BYTES:
            data["image_base64"] = base64.b64encode(png).decode("ascii")
            data["image_mime"] = "image/png"
        else:
            data["inline_skipped"] = "image exceeds the bounded inline limit; use path"
    warnings = list(result.warnings)
    if result.stale:
        warnings.append(
            f"STALE_FRAME: project moved from revision {result.revision} "
            f"to {result.current_revision} while rendering"
        )
    return data, p.revision, warnings, ["preview", "render_export"]


__all__ = [
    "MAX_INLINE_BYTES",
    "ExportPlan",
    "artifact_scopes",
    "compute_review_token",
    "inspect_project_qa",
    "load_edit_revision",
    "plan_export",
    "preview_action_core",
    "render_inputs",
    "seq_context",
    "timeline_assets_sha",
    "verify_export_artifact",
    "write_frame_artifact",
]

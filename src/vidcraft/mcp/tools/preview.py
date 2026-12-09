"""Interactive project-frame preview MCP tool (thin delegation)."""
from __future__ import annotations

import base64
import hashlib
import os
import uuid
from pathlib import Path

from .common import fail, ok, seq_context

#: Inline base64 is opt-in and bounded; the artifact path is the default.
MAX_INLINE_BYTES = 8 * 1024 * 1024


def _write_frame_artifact(settings, project_id: str, result, module_hashes: list[str]) -> Path:
    from vidcraft.domain.errors import err
    from vidcraft.storage.store import write_json

    project = settings.project_dir(project_id).resolve()
    root = project / "renders" / "preview_frames"
    if project != settings.data_dir.resolve() / project_id or root.resolve() != root:
        raise err("POLICY", "Timeline frame output directory escapes the workspace")
    root.mkdir(parents=True, exist_ok=True)
    final = root / (f"frame_r{result.revision}_f{result.frame_index}_"
                    f"{result.quality}_{result.cache_key[:12]}.png")
    tmp = final.with_name(
        f".{final.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_bytes(result.png_bytes)
        os.replace(tmp, final)
        write_json(final.with_suffix(".json"), {
            "sha256": hashlib.sha256(result.png_bytes).hexdigest(),
            "vcm_hashes": module_hashes,
        })
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
    # The verified disk cache is the bounded store; these user-facing
    # artifacts are a convenience view. Keep the newest 256 per project.
    try:
        pngs = sorted(root.glob("frame_*.png"),
                      key=lambda p: p.stat().st_mtime, reverse=True)
        for old in pngs[256:]:
            try:
                old.unlink(missing_ok=True)
                old.with_suffix(".json").unlink(missing_ok=True)
            except OSError:
                pass
    except OSError:
        pass
    return final


def preview_impl(settings, trust_store, inp) -> dict:
    from vidcraft.domain.errors import err
    from vidcraft.preview.contracts import PreviewContext
    from vidcraft.preview.service import get_service
    from vidcraft.storage.store import load_project

    try:
        action = str(inp.action)
        if action in ("stats", "cache") and not inp.project_id:
            service = get_service(settings)
            if action == "stats":
                return ok(service.stats())
            return ok(service.cache.stats().model_dump(mode="json"))
        if not inp.project_id:
            return fail(err("SCHEMA", "project_id is required",
                            location={"project_id": ""}))
        service = get_service(settings)
        if action == "session_open":
            state = service.sessions.open(
                inp.project_id, revision=inp.revision, quality=inp.quality)
            return ok(state.model_dump(mode="json"), inp.revision)
        if action == "session_close":
            closed = service.sessions.close(inp.session_id)
            if not closed:
                return fail(err("NOT_FOUND",
                                f"preview session {inp.session_id} not found",
                                location={"session_id": inp.session_id}))
            return ok({"session_id": inp.session_id, "closed": True})
        if action == "stats":
            return ok({**service.stats(),
                       "cache": service.cache.stats(
                           inp.project_id or None).model_dump(mode="json")})
        if action == "cache":
            return ok(service.cache.stats(
                inp.project_id or None).model_dump(mode="json"))
        if action != "frame":
            return fail(err("SCHEMA", f"unknown preview action {action!r}",
                            location={"action": action}))

        p = load_project(settings, inp.project_id)
        if inp.revision and int(inp.revision) != int(p.revision):
            return fail(err(
                "CONFLICT",
                f"preview requested revision {inp.revision} but the project "
                f"is at revision {p.revision}",
                location={"requested_revision": int(inp.revision),
                          "current_revision": int(p.revision)},
                suggestions=[{"action": "project_open",
                              "hint": "reload the project before requesting frames"}]))
        from vidcraft.app.assets import asset_paths, get_assets_manifest

        assets = asset_paths(settings, inp.project_id)
        meta = get_assets_manifest(settings, inp.project_id)
        seq = seq_context(settings, p)
        if seq:
            merged_assets = dict(assets)
            merged_assets.update(seq["assets"])
            merged_meta = dict(meta)
            merged_meta.update(seq["meta"])
            assets, meta = merged_assets, merged_meta
        from vidcraft.codevideo.trust import TrustStore

        store = trust_store if trust_store is not None else TrustStore()
        dependencies = [p, *(seq["projects"].values() if seq else [])]
        module_hashes = sorted({
            store.require_trusted(clip.vcm.module_hash,
                                  package_id=clip.vcm.module_id)
            for dependency in dependencies for track in dependency.tracks
            if not track.muted for clip in track.clips
            if clip.enabled and clip.vcm is not None
        })
        ctx = PreviewContext(
            request_id=inp.request_id,
            session_id=inp.session_id,
            allow_v1_fallback=bool(inp.allow_v1_fallback),
            require_fast=bool(inp.require_fast),
            timeout_ms=int(inp.timeout_ms))
        result = service.frame(
            p, assets, meta, int(inp.frame), quality=inp.quality,
            context=ctx, trust_store=store,
            sequences=seq["projects"] if seq else None)
        for module_hash in module_hashes:
            store.require_trusted(module_hash)
        artifact = _write_frame_artifact(settings, inp.project_id, result, module_hashes)
        data = result.model_dump(mode="json")
        data["path"] = str(artifact)
        data["image_uri"] = f"vidcraft://frames/{inp.project_id}/timeline/{artifact.name}"
        if inp.debug:
            authored = (inp.frame if result.authored_frame is None and not p.transitions
                        else result.authored_frame)
            data["debug"] = {
                "authored_frame": authored,
                "active_clips": [
                    {"track_id": track.id, "track_type": track.type, "clip_id": clip.id,
                     "asset_id": clip.asset_id, "sequence_id": clip.sequence_id,
                     "module_id": clip.vcm.module_id if clip.vcm else "",
                     "bindings": clip.vcm.bindings if clip.vcm else {}}
                    for track in p.tracks if not track.muted for clip in track.clips
                    if authored is not None and clip.enabled
                    and clip.start_frame <= authored < clip.start_frame + clip.duration_frames
                ][:80],
            }
        data["frame_count_hint"] = ("frame_index is the rendered/output clock "
                                    "(transitions fold the authored timeline)")
        if inp.inline:
            png = result.png_bytes
            if png and len(png) <= MAX_INLINE_BYTES:
                data["image_base64"] = base64.b64encode(png).decode("ascii")
                data["image_mime"] = "image/png"
            else:
                data["inline_skipped"] = (
                    "image exceeds the bounded inline limit; use path")
        warnings = list(result.warnings)
        if result.stale:
            warnings.append(
                f"STALE_FRAME: project moved from revision {result.revision} "
                f"to {result.current_revision} while rendering")
        return ok(data, p.revision, warnings=warnings,
                  next_actions=["preview", "render_export"])
    except Exception as exc:  # noqa: BLE001 — typed envelope at the boundary
        return fail(exc)

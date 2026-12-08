"""Verify bound GLB bytes and load them once per trusted browser session."""
from __future__ import annotations

from base64 import b64encode
from hashlib import sha256
from pathlib import Path

from vidcraft.codevideo.model_scene import MODEL_SCENE_ID
from vidcraft.domain.errors import err
from vidcraft.domain.models import Project, VcmRef
from vidcraft.media.glb import MAX_MODEL_BYTES, inspect_glb, read_glb
from vidcraft.render.browser_executor import BrowserExecutor
from vidcraft.settings import Settings, is_path_allowed


def uses_model_slots(ref: VcmRef, meta: dict) -> bool:
    return ref.module_id == MODEL_SCENE_ID or any(
        meta.get(aid, {}).get("kind") == "model_3d" for aid in ref.bindings.values())


def validate_edited_model_clips(settings: Settings, project: Project, trust_store, touched: list[str]) -> None:
    ids = set(touched)
    clips = [(track, clip) for track in project.tracks for clip in track.clips
             if clip.id in ids and clip.enabled and clip.vcm is not None]
    if not clips:
        return
    from vidcraft.app.assets import _resolve_asset, get_assets_manifest
    from vidcraft.render.codevideo_render import preflight_model_bindings

    pid = project.project_id
    meta = get_assets_manifest(settings, pid)
    for track, clip in clips:
        ref = clip.vcm
        assert ref is not None
        if not uses_model_slots(ref, meta):
            continue
        if ref.module_id == MODEL_SCENE_ID and track.type != "overlay":
            raise err("SCHEMA", "Product Orbit must be placed on an overlay track",
                      location={"clip_id": clip.id, "track_id": track.id},
                      suggestions=[{"action": "add_track", "type": "overlay"}])
        assets = {aid: _resolve_asset(settings, pid, meta[aid])
                  for aid in ref.bindings.values() if aid in meta}
        preflight_model_bindings(settings, project, clip, trust_store, assets, meta,
                                 require_browser=False)


def load_model_slot(settings: Settings, path: Path | None, info: dict, asset_id: str) -> tuple[bytes, str]:
    if (path is None or not path.is_file() or not is_path_allowed(settings, path)
            or info.get("kind") != "model_3d"):
        raise err("MEDIA", "Model binding needs an available project GLB asset",
                  location={"asset_id": asset_id}, suggestions=[{"action": "asset_inspect"}])
    try:
        payload = read_glb(path)
    except OSError:
        raise err("MEDIA", "Could not read bound GLB", location={"asset_id": asset_id}) from None
    if len(payload) > MAX_MODEL_BYTES:
        raise err("MEDIA", "Bound GLB exceeds 16 MiB", location={"asset_id": asset_id})
    digest = sha256(payload).hexdigest()
    if not info.get("sha256") or info["sha256"] != digest:
        raise err("MEDIA", "Bound GLB no longer matches the ingested hash",
                  location={"asset_id": asset_id},
                  suggestions=[{"action": "relink the original file or ingest the new file"}])
    inspect_glb(payload)
    return payload, digest


def inject_models(browser: BrowserExecutor, models: dict[str, bytes]) -> None:
    if not models:
        return
    if len(models) > 2 or sum(map(len, models.values())) > 2 * MAX_MODEL_BYTES:
        raise err("MEDIA", "A module can bind at most two GLBs within the session byte budget")
    browser.evaluate(
        "(models) => { window.__VCM_MODELS__ = Object.freeze(models); }",
        {name: b64encode(data).decode("ascii") for name, data in models.items()},
    )

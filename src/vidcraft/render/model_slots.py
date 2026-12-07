"""Verify bound GLB bytes and load them once per trusted browser session."""
from __future__ import annotations

from base64 import b64encode
from hashlib import sha256
from pathlib import Path

from vidcraft.domain.errors import err
from vidcraft.media.glb import MAX_MODEL_BYTES, inspect_glb, read_glb
from vidcraft.render.browser_executor import BrowserExecutor
from vidcraft.settings import Settings, is_path_allowed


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

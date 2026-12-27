"""Brand-kit persistence aligned with design_tokens.BrandKit (P04).

Stored additively in the portable project manifest (``brand_kit``) and in the
timeline project model. Legacy manifests with a string ``brand_kit`` still
load: a non-JSON string becomes ``BrandKit(name=...)`` without losing data.
"""
from __future__ import annotations

import json
from typing import Any

from vidcraft.domain.errors import err
from vidcraft.render.design_tokens import BrandKit, BrandOverlay, Color
from vidcraft.settings import Settings
from vidcraft.storage.project_id import validate_project_id
from vidcraft.storage.store import load_project, read_manifest


def _coerce_brand_dict(raw: dict[str, Any]) -> dict[str, Any]:
    """Allow friendly ``colors: {accent: "#RRGGBB"}`` shorthand."""
    data = dict(raw)
    colors = data.get("colors")
    if isinstance(colors, dict):
        fixed: dict[str, Any] = {}
        for key, val in colors.items():
            if isinstance(val, str):
                fixed[str(key)] = Color(hex=val)
            else:
                fixed[str(key)] = val
        data["colors"] = fixed
    return data


def normalize_brand_kit(value: BrandKit | dict[str, Any] | str | None) -> BrandKit | None:
    """Validate/normalize any accepted brand-kit representation."""
    if value is None or value == "":
        return None
    if isinstance(value, BrandKit):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.startswith("{"):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    parsed = _coerce_brand_dict(parsed)
                return BrandKit.model_validate(parsed)
            except Exception as exc:  # noqa: BLE001
                raise err("SCHEMA", f"Invalid legacy brand_kit JSON: {exc}",
                          location={"brand_kit": "legacy_string"}) from None
        return BrandKit(name=text[:80])
    if isinstance(value, dict):
        try:
            return BrandKit.model_validate(_coerce_brand_dict(value))
        except Exception as exc:  # noqa: BLE001
            raise err(
                "SCHEMA", f"Invalid brand_kit: {exc}",
                location={"brand_kit": "invalid"},
                suggestions=[{
                    "shape": {
                        "name": "Brand name",
                        "colors": {"accent": "#FFB020"},
                        "fonts": ["DejaVu Sans", "Noto Sans"],
                        "logo": {"asset_id": "img_...", "position": "top_right",
                                 "width_ratio": 0.12},
                        "watermark": {"asset_id": "img_...", "position": "bottom_right"},
                    }
                }],
            ) from None
    raise err("SCHEMA", "brand_kit must be an object, JSON string, or BrandKit",
              location={"brand_kit": type(value).__name__})


def brand_kit_from_manifest(manifest: dict[str, Any]) -> BrandKit | None:
    raw = manifest.get("brand_kit")
    if raw is None or raw == "":
        return None
    if isinstance(raw, dict):
        try:
            return BrandKit.model_validate(_coerce_brand_dict(raw))
        except Exception:  # noqa: BLE001 — never brick project open on drifted data
            return None
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return None
        if stripped.startswith("{"):
            try:
                return BrandKit.model_validate(json.loads(stripped))
            except Exception:  # noqa: BLE001
                return None
        return BrandKit(name=stripped[:80])
    return None


def load_brand_kit(
    settings: Settings,
    project_id: str,
    *,
    manifest: dict[str, Any] | None = None,
    project: Any | None = None,
) -> BrandKit | None:
    """Read the project brand kit from timeline metadata or manifest."""
    validate_project_id(project_id)
    if project is not None and isinstance(getattr(project, "brand_kit", None), dict):
        if project.brand_kit:
            try:
                return BrandKit.model_validate(project.brand_kit)
            except Exception:  # noqa: BLE001
                pass
    data = manifest if manifest is not None else read_manifest(settings, project_id)
    return brand_kit_from_manifest(data)


def set_brand_kit(
    settings: Settings,
    project_id: str,
    brand_kit: BrandKit | dict[str, Any] | str,
    *,
    base_revision: int | None = None,
    request_id: str = "",
    dry_run: bool = False,
    trust_store: Any | None = None,  # accepted for tool symmetry; unused
) -> dict[str, Any]:
    """Persist a validated brand kit atomically under the project lock.

    ``app/`` never imports the MCP layer (TD-01); this uses the same
    transaction facade the tools delegate to, then mirrors metadata into the
    portable manifest through ``save_revision``.
    """
    from vidcraft.domain.errors import require_revision
    from vidcraft.storage.locks import project_lock
    from vidcraft.storage.store import save_revision
    from vidcraft.timeline.transaction import apply_ops

    validate_project_id(project_id)
    kit = normalize_brand_kit(brand_kit)
    if kit is None:
        raise err("SCHEMA", "brand_kit is required",
                  location={"brand_kit": ""})
    with project_lock(settings, project_id):
        try:
            project = load_project(settings, project_id)
        except FileNotFoundError:
            raise err("NOT_FOUND", f"Project {project_id} not found",
                      location={"project_id": project_id}) from None
        expected = project.revision if base_revision is None else int(base_revision)
        require_revision(project_id, project.revision, expected)
        ops = [{"op": "set_template_meta",
                "brand_kit": kit.model_dump(mode="json")}]
        nxt, _impact = apply_ops(project, ops)
        if dry_run:
            new_rev = project.revision
        else:
            nxt.revision = project.revision + 1
            save_revision(settings, nxt)
            new_rev = nxt.revision
    manifest = read_manifest(settings, project_id)
    return {
        "ok": True,
        "project_id": project_id,
        "revision": new_rev,
        "dry_run": bool(dry_run),
        "brand_kit": kit.model_dump(mode="json"),
        "manifest": {
            "brand_kit": manifest.get("brand_kit"),
            "template_id": manifest.get("template_id", ""),
            "template_version": manifest.get("template_version", ""),
        },
        "warnings": [],
    }


def brand_kit_summary(kit: BrandKit | None) -> dict[str, Any] | None:
    if kit is None:
        return None
    return kit.model_dump(mode="json")


__all__ = [
    "BrandKit",
    "BrandOverlay",
    "brand_kit_from_manifest",
    "brand_kit_summary",
    "load_brand_kit",
    "normalize_brand_kit",
    "set_brand_kit",
]

"""Template application service (P04): compile -> atomic timeline patch."""
from __future__ import annotations

import uuid
from typing import Any, cast

from vidcraft.app.brand_kit import load_brand_kit, normalize_brand_kit
from vidcraft.domain.errors import DomainError, ErrorDetail, err
from vidcraft.settings import Settings
from vidcraft.storage.project_id import validate_project_id
from vidcraft.storage.store import load_project, read_manifest
from vidcraft.templates.compiler import (
    check_compatibility,
    compile_template_for_project,
)
from vidcraft.templates.preview import render_template_preview
from vidcraft.templates.registry import builtin_registry
from vidcraft.templates.schema import TemplateSpec


def template_metadata(spec: TemplateSpec) -> dict[str, Any]:
    """JSON-safe metadata for one template (for listings/UI/agents)."""
    return {
        "id": spec.id,
        "name": spec.name,
        "version": spec.version,
        "schema_version": spec.schema_version,
        "description": spec.description,
        "category": spec.category,
        "tags": list(spec.tags),
        "supported_aspects": list(spec.supported_aspects),
        "required_capabilities": list(spec.required_capabilities),
        "params": {
            name: param.model_dump(mode="json")
            for name, param in spec.params.items()
        },
        "fallback": spec.fallback.model_dump(mode="json"),
        "palette": spec.palette.hex_map(),
        "caption": spec.caption.model_dump(mode="json"),
        "title": spec.title.model_dump(mode="json"),
        "motion": spec.motion.model_dump(mode="json"),
        "audio": spec.audio.model_dump(mode="json"),
        "watermark": spec.watermark,
        "example_inputs": dict(spec.example_inputs),
    }


def list_templates() -> dict[str, Any]:
    reg = builtin_registry()
    specs = reg.list()
    return {
        "count": len(specs),
        "templates": [template_metadata(spec) for spec in specs],
        "caption_presets": [
            "caption.punchy_vi", "caption.clean", "caption.karaoke",
            "caption.cinematic", "caption.news", "caption.corporate",
            "caption.product", "caption.lower_third",
        ],
    }


def template_details(
    template_id: str,
    *,
    aspect: str | None = None,
    overrides: dict[str, Any] | None = None,
    capabilities: list[str] | None = None,
    brand_kit: Any | None = None,
) -> dict[str, Any]:
    spec = builtin_registry().get(template_id)
    compat = check_compatibility(spec, aspect=aspect, capabilities=capabilities)
    effective_spec = builtin_registry().get(compat.effective_template_id)
    from vidcraft.templates.compiler import resolve_overrides

    effective_params = resolve_overrides(effective_spec, overrides)
    data = template_metadata(effective_spec)
    data.update({
        "requested_id": template_id,
        "compatibility": compat.model_dump(mode="json"),
        "effective_params": effective_params,
        "requested_aspect": aspect or "",
    })
    if brand_kit is not None:
        kit = normalize_brand_kit(brand_kit)
        data["brand_kit"] = kit.model_dump(mode="json") if kit else None
    return data


def preview_template(
    template_id: str,
    *,
    aspect: str = "9:16",
    overrides: dict[str, Any] | None = None,
    brand_kit: Any | None = None,
    captions: list[Any] | None = None,
    long_edge: int = 480,
) -> tuple[bytes, dict[str, Any]]:
    """Render deterministic preview PNG + metadata descriptor."""
    spec = builtin_registry().get(template_id)
    kit = normalize_brand_kit(brand_kit)
    from vidcraft.render.design_tokens import canvas_spec_for_aspect
    from vidcraft.templates.compiler import compile_template
    from vidcraft.templates.schema import CompileContext

    canvas = canvas_spec_for_aspect(aspect)
    compilation = compile_template(
        spec,
        CompileContext(
            canvas_width=canvas.width, canvas_height=canvas.height,
            duration_frames=90, aspect=aspect,
            overrides=dict(overrides or {}),
            brand_kit=kit,
            captions=list(captions or spec.example_inputs.get("captions") or []),
        ),
    )
    png = render_template_preview(
        spec, aspect=aspect, overrides=overrides, brand_kit=kit,
        captions=captions, long_edge=long_edge, compilation=compilation,
    )
    meta = {
        "template_id": compilation.template_id,
        "template_name": compilation.template_name,
        "template_version": compilation.template_version,
        "aspect": compilation.aspect,
        "effective_params": compilation.effective_params,
        "components": compilation.components,
        "warnings": compilation.warnings,
        "preview": compilation.preview,
        "compatibility": compilation.compatibility.model_dump(mode="json"),
        "png_bytes": len(png),
    }
    return png, meta


def apply_template(
    settings: Settings,
    trust_store: Any,
    project_id: str,
    template_id: str,
    *,
    base_revision: int | None = None,
    overrides: dict[str, Any] | None = None,
    aspect: str | None = None,
    instance_id: str = "default",
    brand_kit: Any | None = None,
    captions: list[Any] | None = None,
    logo_asset_id: str = "",
    watermark_asset_id: str = "",
    capabilities: list[str] | None = None,
    request_id: str = "",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Compile and atomically apply a template, replacing its own old layers."""
    from vidcraft.app.assets import get_assets_manifest
    from vidcraft.mcp.contracts import PatchIn
    from vidcraft.mcp.tools.timeline import timeline_patch_impl

    validate_project_id(project_id)
    try:
        project = load_project(settings, project_id)
    except FileNotFoundError:
        raise err("NOT_FOUND", f"Project {project_id} not found",
                  location={"project_id": project_id}) from None
    expected = project.revision if base_revision is None else int(base_revision)
    if expected != project.revision:
        from vidcraft.domain.errors import require_revision

        require_revision(project_id, project.revision, expected)
    spec = builtin_registry().get(template_id)
    kit = (
        normalize_brand_kit(brand_kit)
        if brand_kit is not None
        else load_brand_kit(settings, project_id, project=project)
    )
    available = sorted(get_assets_manifest(settings, project_id).keys())
    compilation = compile_template_for_project(
        project, spec,
        instance_id=instance_id, overrides=overrides, aspect=aspect,
        brand_kit=kit, captions=captions, capabilities=capabilities,
        available_assets=available,
        logo_asset_id=logo_asset_id, watermark_asset_id=watermark_asset_id,
    )
    if len(compilation.ops) > 200:
        raise err(
            "POLICY",
            f"Template apply needs {len(compilation.ops)} ops (>200 cap); "
            "remove old template layers or split the patch",
            location={"project_id": project_id},
        )
    req_id = request_id or (
        "" if dry_run else f"tpl-{compilation.template_id}-{uuid.uuid4().hex[:10]}"
    )
    res = timeline_patch_impl(
        settings, trust_store, PatchIn(
            project_id=project_id, base_revision=expected,
            ops=compilation.ops, request_id=req_id, dry_run=dry_run,
        ),
    )
    if not res.get("ok"):
        raise DomainError(cast(ErrorDetail, res.get("error") or {
            "code": "ERROR", "message": "template apply failed",
        }))
    new_rev = int(res.get("revision", project.revision))
    manifest = read_manifest(settings, project_id)
    data = res.get("data") or {}
    out = {
        "ok": True,
        "project_id": project_id,
        "revision": new_rev,
        "dry_run": bool(dry_run),
        "template_id": compilation.template_id,
        "template_name": compilation.template_name,
        "template_version": compilation.template_version,
        "template_schema_version": compilation.schema_version,
        "instance_id": compilation.instance_id,
        "aspect": compilation.aspect,
        "requested_template_id": spec.id,
        "effective_params": compilation.effective_params,
        "compatibility": compilation.compatibility.model_dump(mode="json"),
        "components": compilation.components,
        "preview": compilation.preview,
        "manifest": {
            "template_id": manifest.get("template_id", compilation.template_id),
            "template_version": manifest.get("template_version", compilation.template_version),
            "template_instance_id": manifest.get("template_instance_id", compilation.instance_id),
            "template_aspect": manifest.get("template_aspect", compilation.aspect),
            "template_params": manifest.get("template_params", compilation.effective_params),
            "brand_kit": manifest.get("brand_kit"),
        },
        "op_count": len(compilation.ops),
        "warnings": list(dict.fromkeys([
            *compilation.warnings, *list(res.get("warnings") or []),
        ])),
        "impact": data.get("impact") if dry_run else None,
        "idempotent_replay": bool(data.get("idempotent_replay", False)),
        "ops": compilation.ops if dry_run else None,
    }
    if res.get("next_actions"):
        out["next_actions"] = res["next_actions"]
    return out


__all__ = [
    "apply_template",
    "list_templates",
    "preview_template",
    "template_details",
    "template_metadata",
]

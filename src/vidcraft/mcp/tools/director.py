"""Director asset workflow MCP tool (thin delegation)."""
from __future__ import annotations

from .common import fail, ok


def director_impl(settings, inp) -> dict:
    from vidcraft.director_assets import acquire_assets, plan_assets
    from vidcraft.domain.errors import err

    try:
        action = str(inp.action)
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

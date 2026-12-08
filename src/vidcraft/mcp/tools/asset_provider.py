"""MCP tool for licensed asset discovery and acquisition."""
from __future__ import annotations

from .common import fail, ok


def asset_provider_impl(settings, inp) -> dict:
    """Dispatch typed actions to the provider service.

    The handler passes no URL and no secret. Provider keys are read inside
    ``providers.service`` from the OS credential store; every result/error is
    sanitized by the service before crossing MCP.
    """
    from vidcraft.domain.errors import err
    from vidcraft.providers import service as _svc
    from vidcraft.providers.contracts import (
        AcquireRequest,
        LicensePolicy,
        SearchRequest,
    )

    try:
        action = str(inp.action)
        if action == "catalog":
            return ok({"providers": [item.model_dump() for item in _svc.catalog()]})
        if action == "search":
            request = SearchRequest(
                query=str(inp.query or "").strip(),
                media_type=str(inp.media_type),
                asset_role=inp.asset_role,
                provider=str(inp.provider or ""),
                orientation=str(inp.orientation or ""),
                min_width=int(inp.min_width),
                min_height=int(inp.min_height),
                min_duration_sec=float(inp.min_duration_sec),
                max_duration_sec=float(inp.max_duration_sec),
                limit=int(inp.limit),
                page=int(inp.page),
                intended_use=str(inp.intended_use or "personal_noncommercial"),
                license_policy=dict(inp.license_policy or {}),
            )
            if not request.query and not request.asset_role and request.media_type != "font":
                return fail(err("SCHEMA", "query is required for search",
                                location={"query": ""}))
            data = _svc.search(settings, request)
            return ok(data, warnings=list(data.get("warnings", [])),
                      next_actions=["asset_provider(resolve)",
                                    "asset_provider(approve)",
                                    "asset_provider(acquire)"])
        if action == "resolve":
            if not inp.provider or not inp.provider_asset_id:
                return fail(err("SCHEMA",
                                "provider and provider_asset_id are required",
                                location={"provider": inp.provider,
                                          "provider_asset_id": inp.provider_asset_id}))
            data = _svc.resolve(settings, inp.provider, inp.provider_asset_id)
            return ok(data, next_actions=["asset_provider(approve)"])
        if action == "approve":
            candidate = dict(inp.candidate or {})
            if not candidate:
                if not inp.provider or not inp.provider_asset_id:
                    return fail(err(
                        "SCHEMA",
                        "approve needs a candidate dict (from search/resolve) "
                        "or provider + provider_asset_id",
                        location={}))
                candidate = _svc.resolve(settings, inp.provider,
                                         inp.provider_asset_id)
            decision = _svc.approve(
                candidate,
                LicensePolicy(allowed_statuses=set(inp.allow_statuses or ["ALLOWED"]),
                              allow_review_required=bool(inp.allow_review_required)))
            return ok({"decision": decision, "candidate": candidate},
                      next_actions=["asset_provider(acquire)"] if decision.get(
                          "approved") else ["choose another candidate"])
        if action == "acquire":
            if not inp.project_id:
                return fail(err("SCHEMA", "project_id is required for acquire",
                                location={"project_id": ""}))
            if not inp.provider or not inp.provider_asset_id:
                return fail(err("SCHEMA",
                                "provider and provider_asset_id are required",
                                location={"provider": inp.provider,
                                          "provider_asset_id": inp.provider_asset_id}))
            if not str(inp.intended_use or "").strip():
                return fail(err("SCHEMA", "intended_use is required for acquire",
                                location={"intended_use": ""}))
            record = _svc.acquire(settings, AcquireRequest(
                project_id=inp.project_id,
                provider=inp.provider,
                provider_asset_id=str(inp.provider_asset_id),
                intended_use=str(inp.intended_use),
                allow_review_required=bool(inp.allow_review_required),
                preferred_width=int(inp.preferred_width),
                max_bytes=int(inp.max_bytes)))
            data = record.model_dump()
            return ok(data, next_actions=["timeline_patch", "render_storyboard", "render_preview"],
                      warnings=["Provider license status is recorded; it is "
                                "not a statement of ownership."])
        if action == "status":
            if not inp.project_id:
                return fail(err("SCHEMA", "project_id is required for status",
                                location={"project_id": ""}))
            return ok(_svc.status(settings, inp.project_id))
        return fail(err("SCHEMA", f"unknown asset_provider action {action!r}",
                        location={"action": action}))
    except Exception as exc:  # noqa: BLE001 — typed envelope at the boundary
        return fail(exc)

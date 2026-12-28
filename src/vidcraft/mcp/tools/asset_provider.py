"""MCP tool for licensed asset discovery and acquisition."""
from __future__ import annotations

from .common import fail, ok


def _capability_map(_svc) -> dict[str, dict]:
    return {item.provider: item.model_dump() for item in _svc.catalog()}


def _attribution_of(candidate: dict) -> dict:
    return {
        "provider": candidate.get("provider", ""),
        "provider_asset_id": candidate.get("provider_asset_id", ""),
        "title": candidate.get("title", ""),
        "creator": candidate.get("creator", ""),
        "page_url": candidate.get("page_url", ""),
        "license_id": candidate.get("license_id", ""),
        "license_url": candidate.get("license_url", ""),
        "license_status": candidate.get("license_status", "UNKNOWN"),
        "attribution_required": bool(candidate.get("attribution_required", False)),
        "attribution_text": candidate.get("attribution_text", ""),
        "reference_only": bool(candidate.get("reference_only", False)),
    }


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
    from vidcraft.providers.ranking import SUPPORTED_FILTER_KEYS

    try:
        action = str(inp.action)
        if action == "catalog":
            return ok({"providers": [item.model_dump() for item in _svc.catalog()]})
        if action == "capabilities":
            return ok({
                "providers": [item.model_dump() for item in _svc.catalog()],
                "actions": ["catalog", "capabilities", "search", "resolve",
                            "inspect", "approve", "acquire", "attribution", "status"],
                "filters": sorted(SUPPORTED_FILTER_KEYS),
                "multi_provider": {
                    "field": "providers",
                    "max_providers": 8,
                    "partial_failures": "reported in diagnostics; eligible results still returned",
                    "reference_only": "separate reference_candidates; never cross-ranked or acquirable",
                },
                "notes": [
                    "License status is review metadata, not ownership or permission.",
                    "local_library requires project_id; workspace scope is explicit via filters.scope.",
                    "YouTube is reference-only: no media download, thumbnail fetch, clipping or reuse.",
                ],
            })
        if action == "search":
            raw_variants = [str(v) for v in (inp.query_variants or [])]
            if len(raw_variants) > 3:
                return fail(err("SCHEMA", "at most 3 query_variants are allowed",
                                location={"query_variants": len(raw_variants)}))
            if any(len(v) > 512 for v in raw_variants):
                return fail(err("SCHEMA", "each query variant must be at most 512 characters",
                                location={"query_variants": "too long"}))
            request = SearchRequest(
                query=str(inp.query or "").strip(),
                media_type=str(inp.media_type),
                asset_role=inp.asset_role,
                provider=str(inp.provider or ""),
                providers=[str(p).strip() for p in (inp.providers or []) if str(p).strip()],
                project_id=str(inp.project_id or ""),
                orientation=str(inp.orientation or ""),
                min_width=int(inp.min_width),
                min_height=int(inp.min_height),
                min_duration_sec=float(inp.min_duration_sec),
                max_duration_sec=float(inp.max_duration_sec),
                limit=int(inp.limit),
                page=int(inp.page),
                intended_use=str(inp.intended_use or "personal_noncommercial"),
                license_policy=dict(inp.license_policy or {}),
                filters=dict(inp.filters or {}),
                query_variants=raw_variants[:3],
                intent={str(k): str(v) for k, v in (inp.intent or {}).items()},
            )
            if request.provider and request.providers:
                return fail(err(
                    "SCHEMA",
                    "Use either provider (single source) or providers (multi-source), not both",
                    location={"provider": inp.provider, "providers": list(inp.providers or [])},
                ))
            if len(request.query) > 512:
                return fail(err("SCHEMA", "query must be at most 512 characters",
                                location={"query": "too long"}))
            browse = {"local_library", "nasa"}
            selected_for_browse = (
                {request.provider.strip().lower()} if request.provider.strip()
                else {p.strip().lower() for p in request.providers}
            )
            can_browse = bool(selected_for_browse) and selected_for_browse <= browse
            if (not request.query and not request.query_variants and not request.intent
                    and not request.asset_role and request.media_type != "font"
                    and not can_browse):
                return fail(err("SCHEMA", "query is required for search",
                                location={"query": ""}))
            if request.providers:
                data = _svc.multi_search(settings, request)
                has_reference = bool(data.get("reference_candidates"))
                has_regular = bool(data.get("candidates"))
                next_actions = []
                if has_regular:
                    next_actions = ["asset_provider(inspect)", "asset_provider(approve)",
                                    "asset_provider(acquire)"]
                if has_reference:
                    next_actions.append("asset_provider(inspect)")
                return ok(data, warnings=list(data.get("warnings", [])),
                          next_actions=next_actions)
            data = _svc.search(settings, request)
            if data.get("reference_only"):
                return ok(data, warnings=list(data.get("warnings", [])),
                          next_actions=["asset_provider(inspect)"])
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
            actions = [] if data.get("reference_only") else ["asset_provider(approve)"]
            return ok(data, next_actions=actions)
        if action == "inspect":
            caps_map = _capability_map(_svc)
            if inp.provider and inp.provider_asset_id:
                candidate = _svc.resolve(settings, inp.provider, inp.provider_asset_id)
                provider = str(candidate.get("provider") or inp.provider)
            elif inp.candidate:
                candidate = dict(inp.candidate)
                provider = str(candidate.get("provider") or inp.provider or "")
                if provider in caps_map and candidate.get("provider_asset_id"):
                    candidate = _svc.resolve(
                        settings, provider, str(candidate["provider_asset_id"]))
                    provider = str(candidate.get("provider") or provider)
            else:
                return fail(err(
                    "SCHEMA",
                    "inspect needs a candidate dict or provider + provider_asset_id",
                    location={"provider": inp.provider,
                              "provider_asset_id": inp.provider_asset_id}))
            capabilities = caps_map.get(provider, {})
            reference_only = bool(candidate.get("reference_only")) or bool(
                capabilities.get("capabilities", {}).get("reference_only"))
            provider_acquirable = bool(
                capabilities.get("capabilities", {}).get("acquire"))
            eligible = (
                provider_acquirable
                and bool(candidate.get("acquisition_eligible"))
                and not reference_only
            )
            data = {
                "candidate": candidate,
                "capabilities": capabilities,
                "acquisition": {
                    "eligible": eligible,
                    "reference_only": reference_only,
                    "download_option_count": len(candidate.get("download_options") or []),
                    "reason": (
                        "reference-only; no acquisition permitted" if reference_only
                        else "" if eligible else "provider did not mark the asset acquisition_eligible"
                    ),
                },
                "attribution": _attribution_of(candidate),
            }
            next_actions = []
            if eligible:
                next_actions = ["asset_provider(approve)", "asset_provider(acquire)"]
            return ok(data, next_actions=next_actions)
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
        if action == "attribution":
            if inp.project_id:
                status = _svc.status(settings, inp.project_id)
                items = [_attribution_of(record) for record in status.get("records", [])]
                return ok({
                    "project_id": inp.project_id,
                    "items": items,
                    "count": len(items),
                    "note": "Credits include provider, creator, source page and license metadata. "
                            "Verify terms before commercial publication.",
                })
            if inp.provider and inp.provider_asset_id:
                candidate = _svc.resolve(settings, inp.provider, inp.provider_asset_id)
                return ok({"attribution": _attribution_of(candidate)})
            return fail(err("SCHEMA",
                            "attribution needs project_id or provider + provider_asset_id",
                            location={"project_id": inp.project_id}))
        if action == "status":
            if not inp.project_id:
                return fail(err("SCHEMA", "project_id is required for status",
                                location={"project_id": ""}))
            return ok(_svc.status(settings, inp.project_id))
        return fail(err("SCHEMA", f"unknown asset_provider action {action!r}",
                        location={"action": action}))
    except Exception as exc:  # noqa: BLE001 — typed envelope at the boundary
        return fail(exc)

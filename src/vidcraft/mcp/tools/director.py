"""Director asset workflow MCP tool (thin delegation)."""
from __future__ import annotations

from .common import fail, ok


def director_impl(settings, inp, *, trust_store=None) -> dict:
    from vidcraft.director_assets import acquire_assets, plan_assets
    from vidcraft.domain.errors import DomainError, err

    try:
        action = str(inp.action)
        if action in ("revision_plan", "narration_plan"):
            from vidcraft.app.director_revision import prepare_proposal, revision_plan
            from vidcraft.codevideo.trust import TrustStore
            from vidcraft.mcp.contracts import PatchIn, QAInspectIn
            from vidcraft.mcp.tools.render import qa_inspect_impl
            from vidcraft.mcp.tools.timeline import timeline_patch_impl

            if not inp.project_id or inp.base_revision is None or not inp.request_id.strip():
                raise err("SCHEMA", f"{action} needs project_id, base_revision and request_id")
            if action == "narration_plan":
                if inp.narration is None or inp.ops:
                    raise err("SCHEMA", "narration_plan needs a narration slot alone")
                from vidcraft.app.narration import plan_narration

                narration, proposed_ops = plan_narration(settings, inp.project_id, inp.base_revision, inp.narration)
            else:
                if not inp.ops:
                    raise err("SCHEMA", "revision_plan needs ops")
                narration, proposed_ops = None, inp.ops
            store = trust_store if trust_store is not None else TrustStore()
            qa = qa_inspect_impl(settings, store, QAInspectIn(
                project_id=inp.project_id, revision=inp.base_revision, strict=True,
            ))
            if not qa["ok"]:
                raise DomainError(qa["error"])
            ops = prepare_proposal(settings, inp.project_id, inp.base_revision, inp.request_id, proposed_ops)
            patch = PatchIn(project_id=inp.project_id, base_revision=inp.base_revision,
                            request_id=inp.request_id, ops=ops, dry_run=True)
            dry_run = timeline_patch_impl(settings, store, patch)
            if not dry_run["ok"]:
                raise DomainError(dry_run["error"])
            data = revision_plan(patch.model_dump(mode="json"), dry_run["data"], qa["data"]["preflight"])
            if narration is not None:
                data["narration"] = narration.model_dump(mode="json")
            return ok(data, inp.base_revision, next_actions=["timeline_patch", "preview", "qa_inspect"])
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

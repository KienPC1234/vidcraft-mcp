"""Thin advisory edit_plan tool: validate/compile a Brief without touching the timeline.

Delegation target for the ``edit_plan`` MCP tool (registered in
``mcp/server.py``). Pure advisory wrapper over
``domain/edit_plan.py:validate_brief`` / ``compile_brief``: no I/O, no
network, no LLM, and — by construction — no timeline-file access (this
module never imports storage, project models, or patch internals). The agent
applies the returned plan+EDL through the existing ``timeline_patch`` tool
(``dry_run`` first, ``base_revision`` lock, ``request_id`` idempotency).
"""
from __future__ import annotations

from .common import fail, fail_code, ok


def edit_plan_impl(inp) -> dict:
    """Validate (dry-run) or compile (plan+EDL JSON) an EditBrief.

    ``action="validate"`` returns a summary (ids, op counts, lang tags) or a
    typed error envelope; ``action="compile"`` returns the full plan + EDL
    (layout ops, transition pairs, BCP-47 sidecar) the agent feeds to
    ``timeline_patch``. Either way nothing is written — the timeline stays
    untouched until the agent patches it.
    """
    try:
        from vidcraft.domain import edit_plan as _ep
        from vidcraft.domain.errors import DomainError

        action = getattr(inp, "action", "validate")
        if action not in ("validate", "compile"):
            return fail_code(
                "SCHEMA",
                f"unknown action {action!r} (want validate|compile)",
                suggestions=[{"action": "use action validate (dry-run) or compile (plan+EDL)"}],
            )
        asset_ids = set(getattr(inp, "asset_ids", None) or []) or None
        track_ids = set(getattr(inp, "track_ids", None) or []) or None
        asset_frames = dict(getattr(inp, "asset_frames", None) or {}) or None
        brief = getattr(inp, "brief", None) or {}
        if action == "validate":
            res = _ep.validate_brief(brief, asset_ids=asset_ids,
                                     asset_frames=asset_frames,
                                     track_ids=track_ids)
            if not res.get("ok"):
                return fail(DomainError(res["error"]))
            layout_ops = res["edl"]["layout_ops"]
            return ok({
                "action": "validate",
                "plan_id": res["plan"]["plan_id"],
                "edl_id": res["edl"]["edl_id"],
                "total_frames": res["plan"]["total_frames"],
                "op_count": len(layout_ops),
                "op_kinds": sorted({o.get("op", "") for o in layout_ops}),
                "transition_pairs": res["edl"]["transition_pairs"],
                "lang_tags": res["lang_tags"],
            })
        plan, edl = _ep.compile_brief(brief, asset_ids=asset_ids,
                                      asset_frames=asset_frames,
                                      track_ids=track_ids)
        return ok({
            "action": "compile",
            "plan": plan.model_dump(),
            "edl": {"edl_id": edl.edl_id, "plan_id": edl.plan_id,
                    "layout_ops": edl.layout_ops(),
                    "transition_pairs": [list(p) for p in edl.transition_pairs],
                    "transition_effect_id": edl.transition_effect_id,
                    "transition_frames": edl.transition_frames},
            "lang_tags": edl.lang_tags(),
        })
    except Exception as e:  # noqa: BLE001 — contract: envelope, not traceback
        return fail(e)

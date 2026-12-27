"""Interactive project-frame preview MCP tool (thin delegation)."""
from __future__ import annotations

from vidcraft.app.execution import (
    MAX_INLINE_BYTES,
    preview_action_core,
    write_frame_artifact as _write_frame_artifact,
)

from .common import fail, ok

__all__ = ["MAX_INLINE_BYTES", "_write_frame_artifact", "preview_impl"]


def preview_impl(settings, trust_store, inp) -> dict:
    try:
        data, rev, warnings, next_actions = preview_action_core(
            settings,
            trust_store,
            action=str(inp.action),
            project_id=str(inp.project_id),
            revision=int(inp.revision),
            frame=int(inp.frame),
            quality=str(inp.quality),
            session_id=str(inp.session_id),
            inline=bool(inp.inline),
            debug=bool(inp.debug),
            allow_v1_fallback=bool(inp.allow_v1_fallback),
            require_fast=bool(inp.require_fast),
            request_id=str(inp.request_id),
            timeout_ms=int(inp.timeout_ms),
        )
        return ok(data, rev, warnings=warnings, next_actions=next_actions)
    except Exception as exc:  # noqa: BLE001 — typed envelope at the boundary
        return fail(exc)

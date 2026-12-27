"""MCP tool exposure mode selection (Full vs Simple)."""
from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Literal

from vidcraft.domain.errors import err

McpMode = Literal["full", "simple"]
VALID_MCP_MODES: tuple[McpMode, ...] = ("full", "simple")
DEFAULT_MCP_MODE: McpMode = "full"

SIMPLE_TOOL_NAMES: tuple[str, ...] = (
    "video_project",
    "video_media",
    "video_edit",
    "video_analyze",
    "video_caption",
    "video_preview",
    "video_export",
    "video_history",
    "video_status",
    "video_cancel",
)


def resolve_mcp_mode(
    mode: str | None = None,
    env: Mapping[str, str] | None = None,
) -> McpMode:
    """Resolve and strictly validate MCP exposure mode ('full' or 'simple').

    Explicit ``mode`` overrides ``VIDCRAFT_MCP_MODE`` in ``env`` (defaulting to
    ``os.environ``). Unset/empty resolves to ``'full'`` for backward
    compatibility; any invalid non-empty value raises a structured ``SCHEMA``
    DomainError rather than silently falling back.
    """
    source_env = os.environ if env is None else env
    raw = mode if mode is not None and str(mode).strip() != "" else source_env.get("VIDCRAFT_MCP_MODE", "")
    normalized = str(raw or "").strip().lower()
    if not normalized:
        return DEFAULT_MCP_MODE
    if normalized == "full":
        return "full"
    if normalized == "simple":
        return "simple"
    raise err(
        "SCHEMA",
        f"Invalid MCP mode {raw!r}; expected 'full' or 'simple'",
        location={"mode": raw, "env_var": "VIDCRAFT_MCP_MODE"},
        details={"valid_modes": list(VALID_MCP_MODES), "requested": raw},
        suggestions=[
            {"action": "use VIDCRAFT_MCP_MODE=simple for compact creator tools"},
            {"action": "use VIDCRAFT_MCP_MODE=full for all 42 engine tools"},
        ],
    )


__all__ = [
    "DEFAULT_MCP_MODE",
    "McpMode",
    "SIMPLE_TOOL_NAMES",
    "VALID_MCP_MODES",
    "resolve_mcp_mode",
]

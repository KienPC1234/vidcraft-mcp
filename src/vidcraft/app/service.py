"""Backward-compatible facade. Logic lives in projects / assets / maintain.

New code should import from vidcraft.app.projects, vidcraft.app.assets,
or vidcraft.app.maintain directly. This module re-exports the public
surface so existing callers (MCP server, CLI, tests) keep working.
"""
from vidcraft.app.assets import (
    _resolve_asset,
    asset_paths,
    get_assets_manifest,
    ingest_local,
    save_assets_manifest,
)
from vidcraft.app.maintain import (
    cleanup_project,
    package_project,
    relink_project,
)
from vidcraft.app.projects import (
    create_project,
    list_projects,
    open_project,
    slugify,
)

__all__ = [
    "_resolve_asset",
    "asset_paths",
    "cleanup_project",
    "create_project",
    "get_assets_manifest",
    "ingest_local",
    "list_projects",
    "open_project",
    "package_project",
    "relink_project",
    "save_assets_manifest",
    "slugify",
]

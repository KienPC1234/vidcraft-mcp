"""Backward-compatible facade: logic lives in projects / assets / maintain.

New code should import from vidcraft.app.projects, vidcraft.app.assets,
or vidcraft.app.maintain directly. This module re-exports the public
surface so existing callers (MCP server, CLI, tests) keep working.
"""
from vidcraft.app.assets import (
    _resolve_asset,
    apply_asset_edits,
    asset_paths,
    collage_grids,
    expand_import_srt,
    export_edited_images,
    get_assets_manifest,
    ingest_local,
    save_assets_manifest,
)
from vidcraft.app.maintain import (
    cleanup_project,
    package_project,
    project_health,
    relink_project,
    retarget_project,
)
from vidcraft.app.projects import (
    create_project,
    list_projects,
    open_project,
    slugify,
)

__all__ = [
    "_resolve_asset",
    "apply_asset_edits",
    "asset_paths",
    "cleanup_project",
    "collage_grids",
    "create_project",
    "expand_import_srt",
    "export_edited_images",
    "get_assets_manifest",
    "ingest_local",
    "list_projects",
    "open_project",
    "package_project",
    "project_health",
    "relink_project",
    "retarget_project",
    "save_assets_manifest",
    "slugify",
]

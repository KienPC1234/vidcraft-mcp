"""Nested-sequence I/O: closure loading + render context (Batch B).

Pure graph checks live in domain/sequences; this module touches the store.
Mounts are references, never copies — the nested project file is read, never
duplicated, and the cache keys off content (asset bytes + frame mapping), so
identical content renders identically whatever the revision number.
"""
from __future__ import annotations

from typing import Any

from vidcraft.domain.errors import err as _err
from vidcraft.domain.sequences import collect_refs, validate_closure
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project


def _grow(s: Settings, projects: dict) -> dict:
    """BFS over mount edges until every ref resolves. Raises NOT_FOUND."""
    frontier = sorted({r for p in projects.values() for r in collect_refs(p)}
                      - set(projects))
    while frontier:
        pid = frontier.pop(0)
        if pid in projects:
            continue
        try:
            proj = load_project(s, pid)
        except FileNotFoundError:
            raise _err("NOT_FOUND", f"Sequence project {pid} not found "
                                    "(unmount it or restore the project)",
                        location={"project_id": pid})
        projects[pid] = proj
        for ref in sorted(collect_refs(proj)):
            if ref not in projects and ref not in frontier:
                frontier.append(ref)
    return projects


def load_closure(s: Settings, root_id: str) -> dict:
    """Load root + every transitively mounted project. Missing -> DomainError."""
    try:
        root = load_project(s, root_id)
    except FileNotFoundError:
        raise _err("NOT_FOUND", f"Project {root_id} not found",
                    location={"project_id": root_id})
    return _grow(s, {root_id: root})


def check_project(s: Settings, project) -> dict:
    """Strict gate for timeline_patch (commit AND dry-run): every ref
    resolves, no cycles, depth within budget. BFS starts from the patched
    in-memory project, so mounts added by this very patch are checked too."""
    projects = _grow(s, {project.project_id: project})
    validate_closure(project.project_id, projects)
    return projects


def build_render_context(s: Settings, project) -> dict:
    """Render-time context: nested projects + merged asset paths/manifests.

    Returns {"projects", "assets", "meta"}. Empty mounts -> empty dicts, no I/O
    beyond the root manifest reads. Raises DomainError on missing/cycle/depth.
    """
    from vidcraft.app.assets import _resolve_asset, get_assets_manifest

    refs = collect_refs(project)
    empty: dict[str, dict[Any, Any]] = {"projects": {}, "assets": {}, "meta": {}}
    if not refs:
        return empty
    projects = check_project(s, project)
    assets: dict = {}
    meta: dict = {}
    for pid in sorted(projects):
        if pid == project.project_id:
            continue
        manifest = get_assets_manifest(s, pid)
        for aid, info in manifest.items():
            if aid in assets:
                continue  # first project wins; ids are uuid8, collision ~impossible
            try:
                assets[aid] = _resolve_asset(s, pid, info)
            except Exception:  # noqa: BLE001 — offline file surfaces at render
                continue
            meta[aid] = info
    return {"projects": {k: v for k, v in projects.items() if k != project.project_id},
            "assets": assets, "meta": meta}

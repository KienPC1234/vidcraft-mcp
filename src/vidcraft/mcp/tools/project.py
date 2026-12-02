"""Project + asset tools (delegated implementations)."""
from __future__ import annotations

from pathlib import Path

from .common import fail, fail_code, ok


def project_create_impl(settings, inp) -> dict:
    from vidcraft.app.service import create_project

    try:
        p = create_project(settings, inp.name, inp.profile, media_mode=inp.media_mode)
        return ok({"project_id": p.project_id, "profile": p.profile_id,
                   "canvas": p.canvas.model_dump(), "revision": 1}, 1,
                  next_actions=["asset_ingest", "timeline_patch"])
    except Exception as e:  # noqa: BLE001
        return fail(e)


def project_list_impl(settings) -> dict:
    from vidcraft.app.service import list_projects

    try:
        return ok({"projects": list_projects(settings)})
    except Exception as e:  # noqa: BLE001
        return fail(e)


def project_open_impl(settings, project_id: str) -> dict:
    from vidcraft.app.service import open_project

    try:
        return ok(open_project(settings, project_id))
    except Exception as e:  # noqa: BLE001
        return fail(e)


def project_maintain_impl(settings, inp) -> dict:
    from vidcraft.app.service import (
        cleanup_project,
        collage_grids,
        export_edited_images,
        get_assets_manifest,
        package_project,
        project_health,
        relink_project,
        retarget_project,
    )

    try:
        if inp.action == "relink":
            return ok(relink_project(settings, inp.project_id, inp.search_roots or None))
        if inp.action == "package":
            return ok(package_project(settings, inp.project_id, inp.dest))
        if inp.action == "cleanup":
            return ok(cleanup_project(settings, inp.project_id))
        if inp.action == "health":
            return ok(project_health(settings, inp.project_id))
        if inp.action == "retarget":
            return ok(retarget_project(settings, inp.project_id, inp.dest))
        if inp.action == "export_images":
            aids = inp.asset_ids or [aid for aid, info in
                                     get_assets_manifest(settings, inp.project_id).items()
                                     if info.get("kind") == "image"]
            return ok(export_edited_images(settings, inp.project_id, aids,
                                            inp.format, inp.quality, inp.dest))
        if inp.action == "collage":
            aids = inp.asset_ids or [aid for aid, info in
                                     get_assets_manifest(settings, inp.project_id).items()
                                     if info.get("kind") == "image"]
            return ok(collage_grids(settings, inp.project_id, aids,
                                     inp.cols, inp.gutter, out_name=inp.dest or ""))
        if inp.action == "transcript_attach":
            from vidcraft.media import transcripts as _tr

            if not inp.asset_ids:
                return fail_code("SCHEMA", "transcript_attach needs asset_ids=[one asset]",
                    suggestions=[{"action": "pass asset_ids with one audio/video asset"}])
            return ok(_tr.attach_transcript(settings, inp.project_id,
                                             inp.asset_ids[0], text=inp.text,
                                             path=inp.dest, lang=inp.lang))
        if inp.action == "font_attach":
            from vidcraft.app import assets as _assets

            if not inp.asset_ids or not inp.family.strip():
                return fail_code("SCHEMA",
                    "font_attach needs asset_ids=[font assets] and family='Name'",
                    suggestions=[{"action": "ingest a .ttf/.otf, then pass its asset id and family"}])
            return ok(_assets.register_font_family(settings, inp.project_id,
                                                     inp.asset_ids, inp.family))
        return fail_code("SCHEMA",
            "unknown action (relink|package|cleanup|health|retarget|export_images|collage|transcript_attach|font_attach)",
            suggestions=[{"action": "pass a valid project_maintain action"}])
    except Exception as e:  # noqa: BLE001
        return fail(e)


def asset_ingest_impl(settings, inp) -> dict:
    from vidcraft.app.service import ingest_local
    from vidcraft.storage.store import load_project

    try:
        meta = ingest_local(settings, inp.project_id, Path(inp.path).expanduser(), mode=inp.mode)
        return ok({"asset": meta}, load_project(settings, inp.project_id).revision,
                   next_actions=["timeline_patch"])
    except Exception as e:  # noqa: BLE001
        return fail(e)


def asset_inspect_impl(settings, project_id: str, kind: str = "") -> dict:
    from vidcraft.app.service import get_assets_manifest
    from vidcraft.storage.store import load_project

    try:
        m = get_assets_manifest(settings, project_id)
        if kind:
            kinds = {k.strip().lower() for k in kind.split(",") if k.strip()}
            m = {aid: info for aid, info in m.items()
                 if str(info.get("kind", "")).lower() in kinds}
        return ok({"assets": list(m.values())}, load_project(settings, project_id).revision)
    except Exception as e:  # noqa: BLE001
        return fail(e)

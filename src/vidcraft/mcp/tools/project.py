"""Project + asset tools (delegated implementations)."""
from __future__ import annotations

from pathlib import Path

from .common import fail, fail_code, load_edit_revision, ok


def project_create_impl(settings, inp) -> dict:
    from vidcraft.app.service import create_project

    try:
        p = create_project(settings, inp.name, inp.profile, media_mode=inp.media_mode)
        return ok({"project_id": p.project_id, "profile": p.profile_id,
                   "canvas": p.canvas.model_dump(), "timebase": p.timebase.model_dump(),
                   "revision": p.revision}, p.revision,
                  next_actions=["asset_ingest", "timeline_get"])
    except Exception as e:  # noqa: BLE001
        return fail(e)


def project_list_impl(settings) -> dict:
    from vidcraft.app.projects import list_profiles, list_projects

    try:
        return ok({"projects": list_projects(settings), "profiles": list_profiles()})
    except Exception as e:  # noqa: BLE001
        return fail(e)


def project_open_impl(settings, project_id: str) -> dict:
    from vidcraft.app.service import open_project

    try:
        info = open_project(settings, project_id)
        return ok(info, info["revision"], next_actions=["timeline_get", "project_maintain"]
                  if info["missing"] else ["timeline_get"])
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
        if inp.dry_run and inp.action != "retarget":
            return fail_code("SCHEMA", "dry_run applies only to retarget")
        if inp.base_revision is not None and inp.action not in ("retarget", "package"):
            return fail_code("SCHEMA", "base_revision applies to retarget and package")
        if inp.action == "relink":
            return ok(relink_project(settings, inp.project_id, inp.search_roots or None))
        if inp.action == "package":
            report = package_project(settings, inp.project_id, inp.dest, base_revision=inp.base_revision)
            return ok(report, report["revision"])
        if inp.action == "cleanup":
            return ok(cleanup_project(settings, inp.project_id))
        if inp.action == "health":
            report = project_health(settings, inp.project_id)
            return ok(report, report["revision"])
        if inp.action == "retarget":
            if inp.profile and inp.dest and inp.profile != inp.dest:
                return fail_code("SCHEMA", "retarget profile and dest disagree")
            report = retarget_project(settings, inp.project_id, inp.profile or inp.dest,
                                      base_revision=inp.base_revision, dry_run=inp.dry_run)
            actions = ["project_maintain"] if inp.dry_run else ["render_storyboard", "render_preview"]
            return ok(report, report["revision"], next_actions=actions if report["changed"] else [])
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

            if len(inp.asset_ids) != 1:
                return fail_code("SCHEMA", "transcript_attach needs asset_ids=[one asset]",
                    suggestions=[{"action": "pass asset_ids with one audio/video asset"}])
            if inp.transcript_cues is not None and inp.dest:
                return fail_code("SCHEMA", "Pass either transcript_cues or a transcript file")
            cues = [cue.model_dump(exclude_none=True) for cue in inp.transcript_cues] if inp.transcript_cues else None
            return ok(_tr.attach_transcript(settings, inp.project_id,
                                             inp.asset_ids[0], text=inp.text,
                                             path=inp.dest, lang=inp.lang, cues=cues))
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
    from vidcraft.app.assets import ingest_local
    from vidcraft.storage.store import load_project

    try:
        meta = ingest_local(
            settings,
            inp.project_id,
            Path(inp.path).expanduser(),
            mode=inp.mode,
            strict_probe=True,
        )
        next_acts = ["project_maintain"] if meta.get("kind") == "font" else ["timeline_patch"]
        return ok({"asset": meta}, load_project(settings, inp.project_id).revision,
                   next_actions=next_acts)
    except Exception as e:  # noqa: BLE001
        return fail(e)


def asset_inspect_impl(settings, project_id: str, kind: str = "", *,
                       asset_ids: list[str] | None = None,
                       offset: int = 0, limit: int | None = None) -> dict:
    from vidcraft.app.service import get_assets_manifest

    try:
        p = load_edit_revision(settings, project_id)
        m = get_assets_manifest(settings, project_id)
        if kind:
            kinds = {k.strip().lower() for k in kind.split(",") if k.strip()}
            m = {aid: info for aid, info in m.items()
                 if str(info.get("kind", "")).lower() in kinds}
        missing = []
        if asset_ids is not None:
            missing = [aid for aid in asset_ids if aid not in m]
            selected = [m[aid] for aid in dict.fromkeys(asset_ids) if aid in m]
        else:
            selected = list(m.values())
        end = len(selected) if limit is None else offset + limit
        return ok({"assets": selected[offset:end], "total": len(selected),
                   "next_offset": end if end < len(selected) else None,
                   "missing_asset_ids": missing}, p.revision)
    except Exception as e:  # noqa: BLE001
        return fail(e)

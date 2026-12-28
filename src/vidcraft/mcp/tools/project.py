"""Project + asset tools (delegated implementations)."""
from __future__ import annotations

from pathlib import Path

from .common import fail, fail_code, load_edit_revision, ok


def project_create_impl(settings, inp) -> dict:
    from vidcraft.app.service import create_project

    try:
        brand = getattr(inp, "brand_kit", None)
        p = create_project(settings, inp.name, inp.profile, media_mode=inp.media_mode,
                           brand_kit=brand) if brand else create_project(
            settings, inp.name, inp.profile, media_mode=inp.media_mode)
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
    from vidcraft.app.interop import (
        asset_compatibility,
        external_source_status,
        link_external_source,
        replace_asset,
        revert_asset,
    )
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
    from vidcraft.storage.store import load_project

    try:
        template_actions = {
            "template_list", "template_inspect", "template_preview",
            "template_apply", "brand_kit_get", "brand_kit_set",
        }
        if inp.action in template_actions:
            data, rev, warnings, next_actions = _project_template_payload(settings, inp)
            return ok(data, rev, warnings=warnings, next_actions=next_actions)
        if inp.dry_run and inp.action not in ("retarget", "replace_asset", "revert_asset"):
            return fail_code("SCHEMA", "dry_run applies to retarget, replace_asset and revert_asset")
        if inp.base_revision is not None and inp.action not in (
                "retarget", "package", "replace_asset", "revert_asset"):
            return fail_code("SCHEMA",
                "base_revision applies to retarget, package, replace_asset and revert_asset")
        if inp.action == "relink":
            return ok(relink_project(settings, inp.project_id, inp.search_roots or None))
        if inp.action == "package":
            report = package_project(settings, inp.project_id, inp.dest,
                                     base_revision=inp.base_revision,
                                     include_sources=inp.include_sources)
            return ok(report, report["revision"])
        if inp.action == "link_source":
            if not inp.project_id or not inp.asset_id:
                return fail_code("SCHEMA", "link_source needs project_id and asset_id")
            if not inp.source_reference or not inp.application:
                return fail_code("SCHEMA", "link_source needs source_reference and application")
            report = link_external_source(
                settings, inp.project_id, inp.asset_id,
                source_reference=inp.source_reference,
                application=inp.application,
                source_kind=inp.source_kind or "external_project",
                source_revision=inp.source_revision,
                fingerprint=inp.fingerprint)
            return ok(report, load_project(settings, inp.project_id).revision)
        if inp.action == "source_status":
            if not inp.project_id:
                return fail_code("SCHEMA", "source_status needs project_id")
            report = external_source_status(
                settings, inp.project_id,
                asset_ids=inp.asset_ids or None,
                verify_hash=inp.verify_hash)
            return ok(report, report["revision"])
        if inp.action == "replace_asset":
            if not inp.project_id or not inp.asset_id or not inp.replacement_path:
                return fail_code("SCHEMA",
                    "replace_asset needs project_id, asset_id and replacement_path")
            report = replace_asset(
                settings, inp.project_id, inp.asset_id, inp.replacement_path,
                dry_run=inp.dry_run, base_revision=inp.base_revision,
                allow_review_required=inp.allow_review_required)
            return ok(report, report["revision"])
        if inp.action == "revert_asset":
            if not inp.project_id or not inp.asset_id:
                return fail_code("SCHEMA", "revert_asset needs project_id and asset_id")
            report = revert_asset(
                settings, inp.project_id, inp.asset_id,
                asset_revision=inp.asset_revision, dry_run=inp.dry_run,
                base_revision=inp.base_revision,
                allow_review_required=inp.allow_review_required)
            return ok(report, report["revision"])
        if inp.action == "compatibility":
            if not inp.project_id:
                return fail_code("SCHEMA", "compatibility needs project_id")
            if not inp.asset_id and not inp.replacement_path:
                return fail_code("SCHEMA",
                    "compatibility needs asset_id or replacement_path")
            report = asset_compatibility(
                settings, inp.project_id, asset_id=inp.asset_id,
                replacement_path=inp.replacement_path, verify_hash=inp.verify_hash)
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
            "unknown action (relink|package|cleanup|health|retarget|export_images|collage|transcript_attach|font_attach|template_list|template_inspect|template_preview|template_apply|brand_kit_get|brand_kit_set|link_source|source_status|replace_asset|revert_asset|compatibility)",
            suggestions=[{"action": "pass a valid project_maintain action"}])
    except Exception as e:  # noqa: BLE001
        return fail(e)


def _project_template_payload(settings, inp) -> tuple[dict, int, list[str] | None, list[str] | None]:
    """P04 template + brand-kit payloads; project_maintain_impl wraps the envelope."""
    import base64

    from vidcraft.app.brand_kit import load_brand_kit, set_brand_kit
    from vidcraft.domain.errors import err
    from vidcraft.templates.service import (
        apply_template,
        list_templates,
        preview_template,
        template_details,
    )

    if inp.action == "template_list":
        data = list_templates()
        rev = 0
        if inp.project_id:
            from vidcraft.storage.store import load_project

            rev = load_project(settings, inp.project_id).revision
        return data, rev, None, ["project_maintain"]
    if inp.action == "template_inspect":
        if not inp.template_id:
            raise err("SCHEMA", "template_inspect requires template_id",
                      suggestions=[{"action": "project_maintain",
                                    "params": {"action": "template_list"}}])
        data = template_details(
            inp.template_id, aspect=inp.aspect or None,
            overrides=inp.template_params or {},
        )
        return data, 0, None, None
    if inp.action == "template_preview":
        if not inp.template_id:
            raise err("SCHEMA", "template_preview requires template_id")
        kit = inp.brand_kit
        if kit is None and inp.project_id:
            kit_obj = load_brand_kit(settings, inp.project_id)
            kit = kit_obj.model_dump(mode="json") if kit_obj else None
        captions = inp.captions or None
        png, meta = preview_template(
            inp.template_id, aspect=inp.aspect or "9:16",
            overrides=inp.template_params or {}, brand_kit=kit,
            captions=captions,
        )
        meta["png_base64"] = base64.b64encode(png).decode("ascii")
        return meta, 0, None, None
    if inp.action == "template_apply":
        if not inp.project_id or not inp.template_id:
            raise err("SCHEMA", "template_apply requires project_id and template_id")
        res = apply_template(
            settings, None, inp.project_id, inp.template_id,
            base_revision=inp.base_revision,
            overrides=inp.template_params or {},
            aspect=inp.aspect or None,
            instance_id=inp.instance_id or "default",
            brand_kit=inp.brand_kit,
            captions=inp.captions,
            dry_run=inp.dry_run,
        )
        return res, int(res.get("revision", 0)), list(res.get("warnings") or []), [
            "render_preview", "render_storyboard",
        ]
    if inp.action == "brand_kit_get":
        if not inp.project_id:
            raise err("SCHEMA", "brand_kit_get requires project_id")
        from vidcraft.storage.store import load_project

        p = load_project(settings, inp.project_id)
        kit = load_brand_kit(settings, inp.project_id, project=p)
        return {
            "brand_kit": kit.model_dump(mode="json") if kit else None,
            "revision": p.revision,
        }, p.revision, None, None
    if inp.action == "brand_kit_set":
        if not inp.project_id or inp.brand_kit is None:
            raise err("SCHEMA", "brand_kit_set requires project_id and brand_kit")
        res = set_brand_kit(
            settings, inp.project_id, inp.brand_kit,
            base_revision=inp.base_revision, dry_run=inp.dry_run,
        )
        return res, int(res.get("revision", 0)), None, None
    raise err("SCHEMA", f"Unsupported template action {inp.action!r}")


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
            sequence_fps=inp.fps,
            sequence_start_frame=inp.start_frame,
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

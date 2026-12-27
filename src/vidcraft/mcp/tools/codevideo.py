"""Code-video tools."""
from __future__ import annotations

from .common import fail, ok


def codevideo_impl(settings, trust_store, inp) -> dict:
    from vidcraft.app.codevideo import (
        describe_codevideo,
        inspect_codevideo,
        list_codevideo_modules,
        preview_codevideo,
    )
    from vidcraft.domain.errors import err

    try:
        if inp.action == "scaffold":
            from vidcraft.codevideo.primitives import scaffold_vcm_module

            data = scaffold_vcm_module(
                settings,
                path=inp.path,
                module_id=inp.module_id,
                title=inp.title or "Untitled Composition",
                width=int(inp.width),
                height=int(inp.height),
                fps_num=int(inp.fps_num),
                fps_den=int(inp.fps_den),
                duration_frames=int(inp.duration_frames or 120),
                project_id=inp.project_id,
                force=bool(inp.force),
                include_primitives=bool(inp.include_primitives),
            )
            return ok(data, 0, next_actions=["codevideo(action='build')"])
        if inp.action == "model_scene":
            from vidcraft.codevideo.model_scene import create_model_scene

            if not inp.project_id:
                raise err("SCHEMA", "model_scene needs project_id",
                          suggestions=[{"action": "project_list"}])
            scene = create_model_scene(settings, inp.project_id, inp.duration_frames,
                                       asset_id=inp.asset_id, props=inp.props, at_frame=inp.at_frame)
            return ok(scene, scene["revision"], next_actions=["codevideo"])
        if inp.action == "trust_request":
            module_hash = inp.hash.strip()
            package_id = inp.package_id.strip()
            if not module_hash:
                raise err("SCHEMA", "codevideo trust_request needs a hash",
                          suggestions=[{"action": "codevideo validate"}])
            if not package_id:
                raise err("SCHEMA", "codevideo trust_request needs a package_id",
                          suggestions=[{"action": "pass the module/package id"}])
            trust = trust_store.request(package_id, module_hash)
            return ok({"trust": trust}, 0,
                       next_actions=["run: vidcraft codevideo trust <hash>"])
        if inp.action == "trust_status":
            return ok(trust_store.status(), 0)
        if inp.action == "preview":
            path = inp.path.strip()
            if not path:
                raise err("SCHEMA", "codevideo preview needs a .vcm or module directory",
                          suggestions=[{"action": "pass_vcm_or_module_dir"}])
            data = preview_codevideo(settings, path, frame=inp.frame,
                                     project_id=inp.project_id,
                                     trust_store=trust_store,
                                     entrypoint=inp.entrypoint, bindings=inp.bindings,
                                     props=inp.props, require_os_isolation=inp.require_os_isolation)
            if inp.project_id:
                from pathlib import Path
                from urllib.parse import quote

                artifact = Path(data["path"])
                root = settings.project_dir(inp.project_id) / "renders" / "codevideo"
                if artifact.parent.resolve() == root.resolve():
                    data["image_uri"] = (
                        f"vidcraft://frames/{inp.project_id}/codevideo/{quote(artifact.name)}")
            return ok(data, 0)
        if inp.action == "library":
            project_id = inp.project_id.strip()
            if not project_id:
                raise err("SCHEMA", "codevideo library needs project_id",
                          suggestions=[{"action": "project_list"}])
            return ok(list_codevideo_modules(settings, project_id), 0)
        if inp.action == "build":
            path = inp.path.strip()
            if not path:
                raise err("SCHEMA", "codevideo build needs a module source directory",
                          suggestions=[{"action": "pass_module_dir"}])
            from vidcraft.codevideo.build import build_module

            data = build_module(settings, path,
                                out_path=inp.out_path or None,
                                project_id=inp.project_id,
                                force=inp.force,
                                retain_source=inp.retain_source)
            return ok(data, 0)
        if inp.action == "validate":
            path = inp.path.strip()
            if not path:
                raise err("SCHEMA", "codevideo validate needs a path",
                          suggestions=[{"action": "pass_vcm_or_module_dir"}])
            data = inspect_codevideo(settings, path)
            return ok(data, 0, warnings=data.get("warnings"))
        if inp.action == "describe":
            path = inp.path.strip()
            if not path:
                raise err("SCHEMA", "codevideo describe needs a path",
                          suggestions=[{"action": "pass_vcm_or_module_dir"}])
            data = describe_codevideo(settings, path)
            return ok(data, 0, warnings=data.get("warnings"))
        raise err("SCHEMA", f"unknown codevideo action {inp.action}")
    except Exception as e:  # noqa: BLE001
        return fail(e)

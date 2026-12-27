"""Code-video tools."""
from __future__ import annotations

from .common import fail, ok


def _publish_remotion_still(settings, project_id: str, module_hash: str, data: dict) -> dict:
    """Copy a trusted Remotion still into the project and add its frame URI."""
    import shutil as _shutil
    import uuid as _uuid
    from pathlib import Path
    from urllib.parse import quote

    artifact = Path(data["path"])
    root = settings.project_dir(project_id) / "renders" / "remotion"
    root.mkdir(parents=True, exist_ok=True)
    target = root / (
        f"remotion_{module_hash.split(':')[-1][:16]}_"
        f"f{int(data.get('frame', 0)):06d}_{data['key'][:12]}.png"
    )
    tmp = target.with_name(f".{target.name}.{_uuid.uuid4().hex[:8]}.tmp")
    try:
        _shutil.copyfile(artifact, tmp)
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)
    import hashlib as _hashlib
    import json as _json

    digest = _hashlib.sha256(target.read_bytes()).hexdigest()
    package_hex = module_hash.split(":")[-1].lower()
    sidecar = target.with_suffix(".json")
    tmp_meta = sidecar.with_name(f".{sidecar.name}.{_uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp_meta.write_text(
            _json.dumps({
                "sha256": digest,
                "module_hash": f"sha256:{package_hex}",
                "frame": int(data.get("frame", 0)),
                "key": str(data.get("key", "")),
            }, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        tmp_meta.replace(sidecar)
    finally:
        tmp_meta.unlink(missing_ok=True)
    return {
        **data,
        "sha256": digest,
        "path": str(target),
        "image_uri": f"vidcraft://frames/{project_id}/remotion/{quote(target.name)}",
    }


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
        if inp.action == "remotion_status":
            from vidcraft.remotion.probe import probe_remotion

            return ok(probe_remotion(), 0)
        if inp.action == "remotion_build":
            from vidcraft.remotion.service import build_remotion_module

            path = inp.path.strip()
            if not path:
                raise err("SCHEMA", "remotion_build needs a source directory path")
            if not inp.project_id:
                raise err("SCHEMA", "remotion_build needs project_id")
            data = build_remotion_module(
                settings, path, inp.project_id, module_id=inp.module_id,
            )
            return ok(data, 0, next_actions=[
                "codevideo(action='trust_request', package_id=..., hash=...)",
                "run: vidcraft codevideo trust <sha256>",
                "timeline_patch(op='add_vcm_clip', backend='remotion', ...)",
            ])
        if inp.action in ("remotion_preview", "remotion_player", "remotion_render"):
            from pathlib import Path

            from vidcraft.remotion.service import (
                build_remotion_player,
                render_remotion_media,
                render_remotion_still,
            )

            if not inp.project_id:
                raise err("SCHEMA", f"codevideo {inp.action} needs project_id")
            module_hash = (inp.module_hash or inp.hash).strip()
            module_id = inp.module_id.strip()
            if not module_id:
                raise err("SCHEMA", f"codevideo {inp.action} needs module_id")
            if not module_hash:
                raise err("SCHEMA", f"codevideo {inp.action} needs module_hash (sha256 returned by remotion_build)")
            if inp.action == "remotion_preview":
                data = render_remotion_still(
                    settings, inp.project_id, module_id, module_hash,
                    props=inp.props or None, frame=inp.frame,
                    entrypoint=inp.entrypoint or "scene", trust_store=trust_store,
                    require_os_isolation=bool(inp.require_os_isolation),
                )
                return ok(_publish_remotion_still(settings, inp.project_id, module_hash, data), 0)
            if inp.action == "remotion_player":
                data = build_remotion_player(
                    settings, inp.project_id, module_id, module_hash,
                    props=inp.props or None, trust_store=trust_store,
                    out_path=inp.out_path,
                    require_os_isolation=bool(inp.require_os_isolation),
                )
                return ok(data, 0)
            if inp.action == "remotion_render":
                if not inp.out_path.strip():
                    raise err("SCHEMA", "remotion_render needs out_path inside approved roots")
                data = render_remotion_media(
                    settings, inp.project_id, module_id, module_hash,
                    props=inp.props or None, out_path=inp.out_path,
                    trust_store=trust_store,
                    require_os_isolation=bool(inp.require_os_isolation),
                )
                return ok(data, 0)
            raise err("SCHEMA", f"unknown codevideo action {inp.action}")
        if inp.action == "preview":
            path = inp.path.strip()
            if not path:
                raise err("SCHEMA", "codevideo preview needs a .vcm or module directory",
                          suggestions=[{"action": "pass_vcm_or_module_dir"}])
            # A trusted Remotion package uses the optional Node worker instead
            # of the browser-HTML VCM runtime.
            runtime_type = ""
            try:
                from vidcraft.app.codevideo import inspect_codevideo as _inspect

                _summary = _inspect(settings, path)
                runtime_type = str((_summary.get("manifest") or {}).get("runtime", {}).get("type", ""))
            except Exception:  # noqa: BLE001 - the regular preview path reports errors
                runtime_type = ""
            if runtime_type == "remotion":
                from pathlib import Path

                from vidcraft.remotion.service import render_remotion_still

                if not inp.project_id:
                    raise err("SCHEMA", "Remotion package preview needs project_id")
                raw_path = Path(path).expanduser()
                module_id = inp.module_id.strip() or str((_summary.get("manifest") or {}).get("id", ""))
                if raw_path.suffix.lower() != ".vcm":
                    raise err("SCHEMA", "Remotion preview needs the built .vcm package or remotion_preview with module_id/module_hash")
                inspected_sha = str(_summary.get("sha256", ""))
                module_hash = (inp.module_hash or inp.hash).strip() or inspected_sha
                data = render_remotion_still(
                    settings, inp.project_id, module_id, module_hash,
                    props=inp.props or None, frame=inp.frame,
                    entrypoint=inp.entrypoint or "scene", trust_store=trust_store,
                    require_os_isolation=bool(inp.require_os_isolation),
                    package_path=raw_path,
                )
                return ok(_publish_remotion_still(settings, inp.project_id, module_hash, data), 0)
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

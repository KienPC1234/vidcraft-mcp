"""`.vcm` service layer: inspect, describe, list, and single-frame preview.

Inspection is validation only.  Packages are never built from untrusted input,
registered or trusted here.  Directory sources are built into a throwaway
deterministic archive so the same ZIP/path/limit/manifest checks apply, then the
temporary file is removed.

The one exception is :func:`preview_codevideo`: it renders a single frame from a
**trusted** package (hash approved in the trust store) with the managed-Chromium
executor.  The package is extracted into a temporary directory, the browser is
closed in ``finally``, and only the final PNG path is returned.  This is not a
timeline render or an export.

Listing cache
-------------
Building every source module into a throwaway archive on each
:func:`list_codevideo_modules` call is wasteful when nothing changed, so the
validated source summary is cached by the module's
:func:`vidcraft.codevideo.build.source_tree_hash`::

    <workspace>/cache/vcm-inspect/<key[:2]>/<key[2:]>/meta.json
    <workspace>/cache/vcm-inspect/<key[:2]>/<key[2:]>/summary.json

``key`` is the 64-hex source-tree hash, so any changed, added or removed file
misses and is inspected again.  ``summary.json`` holds only the JSON-safe
summary for :func:`_summary`/`_error_summary` — relative names and hashes, never
a host path.  The cache is deletable and rebuildable: a miss, a corrupt entry
or a failed write simply falls back to the normal inspect path, and a source
whose tree cannot be hashed (e.g. it contains a symlink) is never cached.
Package ``.vcm`` entries are still inspected on every call; the ZIP hash check
is already cheap and stays authoritative.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

from vidcraft.codevideo.build import requires_toolchain, source_tree_hash
from vidcraft.codevideo.manifest import dump_manifest
from vidcraft.codevideo.package import (
    build_package,
    copy_verified_package,
    extract_package,
    inspect_package,
)
from vidcraft.codevideo.runtime import probe_build
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.errors import DomainError, err
from vidcraft.render.cache_store import CacheStore
from vidcraft.settings import Settings, is_path_allowed

#: Workspace cache root for validated source-module summaries.
_INSPECT_CACHE_DIR = "vcm-inspect"
#: Payload file inside each key directory (``meta.json`` is the store's own).
_SUMMARY_FILE = "summary.json"

#: Playwright's sync API allows one active driver per thread. Preview calls are
#: short (one frame) but must not race each other inside the MCP server.
_PREVIEW_LOCK = threading.Lock()


def _policy_outside() -> DomainError:
    return err(
        "POLICY",
        "path is outside approved roots",
        details={"reason": "outside_approved_roots"},
        suggestions=[{"action": "use_path_inside_workspace"}],
    )


def _schema_needs_vcm() -> DomainError:
    return err(
        "SCHEMA",
        "codevideo validate needs a .vcm file or a module source directory",
        details={"reason": "unsupported_path_kind"},
        suggestions=[{"action": "pass_vcm_or_module_dir"}],
    )


def _inspect_source_dir(path: Path) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="vidcraft-vcm-") as temp_dir:
        out = Path(temp_dir) / f"{path.name or 'module'}.vcm"
        build_package(path, out)
        return inspect_package(out)


def inspect_codevideo(s: Settings, path: str | Path) -> dict:
    """Validate a `.vcm` file or module source directory without side effects.

    Returns a JSON-safe summary with relative names only; host-absolute paths
    never cross this boundary.
    """
    raw = Path(path).expanduser()
    if not is_path_allowed(s, raw):
        raise _policy_outside()
    p = raw.resolve()

    if p.is_dir():
        kind = "source"
        info = _inspect_source_dir(p)
    elif p.suffix.lower() == ".vcm":
        kind = "package"
        info = inspect_package(p)
    else:
        raise _schema_needs_vcm()

    return {
        "kind": kind,
        "name": p.name,
        "sha256": info["sha256"],
        "file_count": len(info["files"]),
        "total_bytes": info["total_bytes"],
        "source_retained": kind == "package" and info["source_retained"],
        "manifest": dump_manifest(info["manifest"]),
        "warnings": list(info["warnings"]),
    }


def _port_summary(port: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": port.get("name", ""),
        "type": port.get("type", ""),
        "required": bool(port.get("required", False)),
    }


def _build_needs_extra(reasons: list[str], probe: dict[str, Any]) -> DomainError:
    """Path-free NEEDS_EXTRA for directory previews that need a JS toolchain."""
    missing = [
        name
        for name, value in (("node", probe.get("node")), ("esbuild", probe.get("esbuild")))
        if not value
    ]
    summary = {
        "configured": bool(probe.get("configured")),
        "missing": missing,
        "reason": str(probe.get("reason", "")),
    }
    return err(
        "NEEDS_EXTRA",
        "code-video source needs a JS build toolchain: " + "; ".join(reasons),
        location={"source_file": "manifest.json"},
        details={"reasons": reasons, "probe": summary},
        suggestions=[
            {
                "action": "ship_plain_html_js_css",
                "reason": "copy-build only handles packages with no TS/JSX, bundler config or build script",
            },
            {
                "action": "install_node_and_esbuild",
                "reason": "a pinned Node LTS + esbuild host binary is required; VIDCraft never installs or downloads them",
            },
        ],
    )


def _untrusted_package(sha256: str, package_name: str) -> DomainError:
    return err(
        "VCM_UNTRUSTED",
        f"package {package_name!r} (sha256 {sha256}) is not trusted; "
        "request trust and approve it in the CLI before previewing",
        location={"sha256": sha256},
        details={"sha256": sha256, "package": package_name},
        suggestions=[
            {"action": "codevideo trust_request", "sha256": sha256},
            {"action": "run: vidcraft codevideo trust <hash>"},
        ],
    )


def _preview_frame_error(frame: object, duration_frames: int) -> DomainError | None:
    if isinstance(frame, bool) or not isinstance(frame, int):
        return err(
            "SCHEMA",
            "preview frame must be a non-negative integer",
            location={"frame": str(frame)},
            details={"frame": repr(frame)},
            suggestions=[{"action": "pass_non_negative_frame"}],
        )
    if frame < 0:
        return err(
            "SCHEMA",
            "preview frame must be a non-negative integer",
            location={"frame": frame},
            details={"frame": frame},
            suggestions=[{"action": "pass_non_negative_frame"}],
        )
    if duration_frames > 0 and frame >= duration_frames:
        return err(
            "SCHEMA",
            f"preview frame {frame} is outside the composition's "
            f"{duration_frames} frames",
            location={"frame": frame},
            details={"frame": frame, "duration_frames": duration_frames},
            suggestions=[
                {"action": "pass_frame_in_range",
                 "min": 0, "max": duration_frames - 1},
            ],
        )
    return None


def _preview_output(
    s: Settings, filename: str, project_id: str,
) -> Path:
    project = project_id.strip()
    if project:
        try:
            data_root = s.data_dir.resolve()
            project_root = s.project_dir(project).resolve()
        except (OSError, ValueError):
            project_root = None
        if (
            project_root is not None
            and project_root != data_root
            and project_root == data_root / project
            and project_root.is_dir()
        ):
            root = project_root / "renders" / "codevideo"
        else:
            root = s.shared_cache_dir.resolve() / "codevideo-preview"
    else:
        root = s.shared_cache_dir.resolve() / "codevideo-preview"
    if root.resolve() != root or not root.is_relative_to(s.data_dir.resolve()):
        raise err("POLICY", "Code Video preview output directory escapes the workspace")
    return root / filename


def _render_package_preview(
    s: Settings,
    package_path: Path,
    *,
    package_name: str,
    frame: int,
    project_id: str,
    trust_store: TrustStore | None,
    width: int | None,
    height: int | None,
    entrypoint_id: str = "",
    bindings: dict[str, str] | None = None,
    props: dict | None = None,
    require_os_isolation: bool = False,
) -> dict:
    from vidcraft.render.browser_executor import (
        BrowserExecutor,
        Rational,
        resolve_browser_sandbox,
    )

    info = inspect_package(package_path)
    manifest = info["manifest"]
    sha256 = info["sha256"]

    store = trust_store if trust_store is not None else TrustStore()
    if not store.is_trusted(sha256):
        raise _untrusted_package(sha256, package_name)

    duration_frames = int(manifest.canvas.duration_frames)
    frame_error = _preview_frame_error(frame, duration_frames)
    if frame_error is not None:
        raise frame_error

    entrypoints = list(manifest.entrypoints)
    requested = (entrypoint_id or "").strip()
    if requested:
        entrypoint = next((ep for ep in entrypoints if ep.id == requested), None)
        if entrypoint is None:
            raise err(
                "VCM_ENTRYPOINT_MISSING",
                f"entrypoint {requested!r} does not exist in package "
                f"{package_name!r}",
                location={"entrypoint": requested},
                details={"entrypoint": requested,
                         "available": [ep.id for ep in entrypoints]},
                suggestions=[{"action": "codevideo describe"}],
            )
    else:
        entrypoint = next(
            (ep for ep in entrypoints
             if getattr(ep.role, "value", ep.role) == "scene"),
            entrypoints[0],
        )
    out_width = manifest.canvas.width if width is None else width
    out_height = manifest.canvas.height if height is None else height
    fps = Rational(num=manifest.canvas.fps.num, den=manifest.canvas.fps.den)
    from vidcraft.codevideo.model_scene import validate_orbit_props
    from vidcraft.render.model_slots import inject_models, load_model_slot
    from vidcraft.render.videoslot import bind_slots

    validate_orbit_props(entrypoint, props or {}, duration_frames)
    slots = [slot for slot in manifest.media_bindings if slot.type == "model_slot"]
    models: dict[str, bytes] = {}
    if slots or bindings:
        from vidcraft.app.assets import _resolve_asset, get_assets_manifest
        from vidcraft.storage.store import load_project

        if not project_id:
            raise err("SCHEMA", "Preview with model bindings needs project_id")
        try:
            load_project(s, project_id)
        except FileNotFoundError:
            raise err("NOT_FOUND", "Project does not exist", location={"project_id": project_id}) from None
        assets = get_assets_manifest(s, project_id)
        for slot in bind_slots(slots, bindings or {},
                               {aid: info.get("kind", "") for aid, info in assets.items()}):
            info = assets.get(slot.asset_id) or {}
            source = _resolve_asset(s, project_id, info) if info else None
            models[slot.name], _digest = load_model_slot(s, source, info, slot.asset_id)

    sandbox_profile, isolation_report = resolve_browser_sandbox(
        s,
        require_os_isolation=require_os_isolation,
    )

    with tempfile.TemporaryDirectory(prefix="vidcraft-vcm-preview-") as temp_dir:
        staging = Path(temp_dir)
        verified = staging / "verified.vcm"
        copy_verified_package(package_path, verified, sha256)
        composition_dir = staging / "composition"
        extract_package(verified, composition_dir, include_authoring=False)
        with _PREVIEW_LOCK:
            executor = BrowserExecutor(
                composition_dir,
                entrypoint.entry,
                width=out_width,
                height=out_height,
                fps=fps,
                seed=0,
                sandbox=sandbox_profile,
            )
            try:
                executor.start()
                inject_models(executor, models)
                result = executor.render(frame, props=props) if props else executor.render(frame)
            finally:
                executor.close()

        png = result.png
        if png is None:
            raise err(
                "BROWSER_RENDER_FAILED",
                f"frame {frame} did not produce a PNG capture",
                location={"frame": frame},
            )
        if not store.is_trusted(sha256):
            raise _untrusted_package(sha256, package_name)
        digest = hashlib.sha256(png).hexdigest()
        strict_tag = require_os_isolation or s.browser_isolation == "ISOLATION_REQUIRED"
        capture = "linux-bwrap" if strict_tag else "approved"
        filename = f"{sha256}_{frame}_{digest}_{capture}.png"
        output = _preview_output(s, filename, project_id)
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".vcm-frame-", dir=output.parent) as temp:
            staged_png = Path(temp) / "frame.png"
            staged_png.write_bytes(png)
            os.replace(staged_png, output)

    out = {
        "frame": frame,
        "width": result.width,
        "height": result.height,
        "path": str(output),
        "sha256": digest,
        "isolation": capture,
        "package_id": manifest.id,
        "entrypoint": entrypoint.id,
        "cached": False,
    }
    if strict_tag:
        out["isolation_report"] = isolation_report
    return out


def preview_codevideo(
    s: Settings,
    path: str | Path,
    *,
    frame: int = 0,
    project_id: str = "",
    trust_store: TrustStore | None = None,
    width: int | None = None,
    height: int | None = None,
    entrypoint: str = "",
    bindings: dict[str, str] | None = None,
    props: dict | None = None,
    require_os_isolation: bool = False,
) -> dict:
    """Render one deterministic preview frame from a trusted `.vcm` package.

    ``entrypoint`` selects a manifest entrypoint by id; empty means the first
    ``scene`` entrypoint, else the first declared one.  The selected
    entrypoint's own ``entry`` file is loaded.

    A directory source is copy-built into a throwaway `.vcm` first; sources that
    need a JS toolchain return ``NEEDS_EXTRA`` with a path-free probe summary.
    The built/extracted archives live in temporary directories and never appear
    in the response.  ``path`` in the result is the final PNG artifact (absolute,
    like other render outputs); no other host path is returned.

    The hash must already be approved in the trust store.  ``pending`` is not
    enough and this function never self-approves.  If the Playwright package or
    its managed Chromium is absent, ``BrowserExecutor.start()`` raises
    ``NEEDS_EXTRA``; a missing OS sandbox is reported as a separate hardening
    warning, never silently treated as present.
    """
    raw = Path(path).expanduser()
    if not is_path_allowed(s, raw):
        raise _policy_outside()
    p = raw.resolve()

    if p.is_dir():
        if require_os_isolation:
            raise err("SCHEMA", "OS-isolated preview requires an approved .vcm package")
        reasons = requires_toolchain(p)
        if reasons:
            raise _build_needs_extra(reasons, probe_build())
        package_name = p.name or "module"
        with tempfile.TemporaryDirectory(prefix="vidcraft-vcm-preview-") as temp_dir:
            package = Path(temp_dir) / f"{package_name}.vcm"
            build_package(p, package)
            return _render_package_preview(
                s,
                package,
                package_name=package_name,
                frame=frame,
                project_id=project_id,
                trust_store=trust_store,
                width=width,
                height=height,
                entrypoint_id=entrypoint,
                bindings=bindings,
                props=props,
            )

    if p.suffix.lower() == ".vcm":
        return _render_package_preview(
            s,
            p,
            package_name=p.stem or "package",
            frame=frame,
            project_id=project_id,
            trust_store=trust_store,
            width=width,
            height=height,
            entrypoint_id=entrypoint,
            bindings=bindings,
            props=props,
            require_os_isolation=require_os_isolation,
        )

    raise _schema_needs_vcm()


def describe_codevideo(s: Settings, path: str | Path) -> dict:
    """Inspect a package/source and add an entrypoint + capability summary."""
    result = inspect_codevideo(s, path)
    manifest = result["manifest"]
    entrypoints = [
        {
            "id": entrypoint.get("id", ""),
            "role": entrypoint.get("role", ""),
            "inputs": [_port_summary(port) for port in entrypoint.get("input_ports", [])],
            "outputs": [_port_summary(port) for port in entrypoint.get("output_ports", [])],
        }
        for entrypoint in manifest.get("entrypoints", [])
    ]
    result.update(
        {
            "entrypoints": entrypoints,
            "capabilities": list(manifest.get("capabilities", [])),
            "media_bindings": list(manifest.get("media_bindings", [])),
            "runtime": manifest.get("runtime", {}),
            "license": manifest.get("license", ""),
            "canvas": manifest.get("canvas", {}),
        }
    )
    return result


def _summary(info: dict[str, Any], *, kind: str, name: str) -> dict[str, Any]:
    manifest = info["manifest"]
    roles = sorted({
        entrypoint.get("role", "")
        for entrypoint in manifest.get("entrypoints", [])
        if entrypoint.get("role")
    })
    return {
        "name": name,
        "kind": kind,
        "id": manifest.get("id", ""),
        "version": manifest.get("version", ""),
        "format_version": manifest.get("format_version", ""),
        "roles": roles,
        "sha256": info["sha256"],
        "ok": True,
        **({"source_retained": bool(info.get("source_retained"))} if kind == "package" else {}),
    }


def _error_summary(exc: DomainError, *, kind: str, name: str) -> dict[str, Any]:
    return {
        "name": name,
        "kind": kind,
        "ok": False,
        "error": {"code": exc.payload.get("code", "ERROR"),
                  "message": exc.payload.get("message", "")},
    }


def _inspect_cache(s: Settings) -> CacheStore:
    return CacheStore(s.shared_cache_dir / _INSPECT_CACHE_DIR)


def _source_hash(path: Path) -> str | None:
    """Return the tree hash used as the cache key, or ``None`` if unhashable.

    A symlinked source (or any read error) makes ``source_tree_hash`` raise; the
    caller then keeps the uncached :func:`inspect_codevideo` behavior instead of
    turning a listing into an error.
    """
    try:
        tree_hash, _ = source_tree_hash(path)
    except Exception:  # noqa: BLE001 — caching must never gate listing
        return None
    return tree_hash


def _valid_cached_summary(summary: Any, *, entry: Path) -> dict[str, Any] | None:
    """Accept only the exact summaries :func:`_summary`/``_error_summary`` write.

    The returned dict is rebuilt from validated fields, so a tampered cache
    file can neither add response keys nor leak a host path.
    """
    if not isinstance(summary, dict):
        return None
    if summary.get("name") != entry.name or summary.get("kind") != "source":
        return None
    if summary.get("ok") is True:
        sha = summary.get("sha256")
        if not isinstance(sha, str) or len(sha) != 64 \
                or any(char not in "0123456789abcdef" for char in sha):
            return None
        for field in ("id", "version", "format_version"):
            if not isinstance(summary.get(field), str):
                return None
        roles = summary.get("roles")
        if not isinstance(roles, list) or not all(isinstance(role, str) for role in roles):
            return None
        return {
            "name": entry.name,
            "kind": "source",
            "id": summary["id"],
            "version": summary["version"],
            "format_version": summary["format_version"],
            "roles": list(roles),
            "sha256": sha,
            "ok": True,
        }
    if summary.get("ok") is False:
        error = summary.get("error")
        if isinstance(error, dict) and isinstance(error.get("code"), str) \
                and isinstance(error.get("message"), str):
            return {
                "name": entry.name,
                "kind": "source",
                "ok": False,
                "error": {"code": error["code"], "message": error["message"]},
            }
    return None


def _cached_source_summary(
    s: Settings, entry: Path, source_hash: str,
) -> dict[str, Any] | None:
    """Return the cached summary for this source tree, or ``None`` on a miss."""
    directory = _inspect_cache(s).get(source_hash)
    if directory is None:
        return None
    summary_path = directory / _SUMMARY_FILE
    try:
        if summary_path.is_symlink():
            return None
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return None
    return _valid_cached_summary(summary, entry=entry)


def _store_source_summary(
    s: Settings, source_hash: str, summary: dict[str, Any],
) -> None:
    """Publish ``summary`` under ``source_hash``; cache failures are ignored."""
    try:
        payload = json.dumps(summary, sort_keys=True, ensure_ascii=False, allow_nan=False)
        _inspect_cache(s).put(
            source_hash,
            {_SUMMARY_FILE: (payload + "\n").encode("utf-8")},
        )
    except Exception:  # noqa: BLE001 — a full/read-only cache must not fail listing
        return


def list_codevideo_modules(s: Settings, project_id: str) -> dict:
    """List one level of `<project>/.vidcraft/modules` without trusting anything.

    Source directories and `.vcm` packages both go through the same
    :func:`inspect_codevideo` path, so a source module is only reported as
    ``ok`` after it has been built into a throwaway deterministic archive and
    passed the ZIP/path/limit/manifest checks.  Its ``sha256`` is therefore the
    built archive hash — the exact hash ``codevideo validate`` returns for the
    same directory — never ``None``.  A broken module is reported inline and
    never hides its neighbours.

    A source module whose ``source_tree_hash`` matches a cached summary is
    reported from ``<workspace>/cache/vcm-inspect`` without rebuilding; see the
    module docstring.  Package entries are inspected every time.
    """
    root = s.project_dir(project_id)
    if not root.exists():
        raise err(
            "NOT_FOUND",
            f"Project {project_id} not found",
            location={"project_id": project_id},
            suggestions=[{"action": "project_list"}],
        )

    modules_dir = root / ".vidcraft" / "modules"
    modules: list[dict[str, Any]] = []
    if modules_dir.is_dir():
        for entry in sorted(modules_dir.iterdir(), key=lambda item: item.name):
            if entry.name.startswith("."):
                continue
            if not is_path_allowed(s, entry):
                continue
            cache_key: str | None = None
            if entry.is_dir():
                manifest_path = entry / "manifest.json"
                if not manifest_path.is_file():
                    continue
                kind = "source"
                cache_key = _source_hash(entry)
                if cache_key is not None:
                    cached = _cached_source_summary(s, entry, cache_key)
                    if cached is not None:
                        modules.append(cached)
                        continue
            elif entry.is_file() and entry.suffix.lower() == ".vcm":
                kind = "package"
            else:
                continue
            try:
                info = inspect_codevideo(s, entry)
            except DomainError as exc:
                summary = _error_summary(exc, kind=kind, name=entry.name)
                if cache_key is not None:
                    _store_source_summary(s, cache_key, summary)
                modules.append(summary)
                continue
            except Exception as exc:  # noqa: BLE001 — never hide other modules
                modules.append({
                    "name": entry.name, "kind": kind, "ok": False,
                    "error": {"code": "INTERNAL", "message": str(exc)[:200]},
                })
                continue
            summary = _summary(info, kind=kind, name=entry.name)
            if cache_key is not None:
                _store_source_summary(s, cache_key, summary)
            modules.append(summary)

    modules.sort(key=lambda module: module["name"])
    return {"modules": modules, "warnings": []}

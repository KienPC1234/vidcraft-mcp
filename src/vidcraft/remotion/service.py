"""Service layer for the optional Remotion adapter.

Remotion compositions are packaged as deterministic ``.vcm`` files with
``runtime.type = "remotion"`` and retained editable source. Registration,
trust approval, project persistence, timeline attachment and cache
invalidation all reuse the existing VCM, TrustStore, workspace and timeline
contracts; no second timeline or project format is introduced.
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from vidcraft.codevideo.authoring import freeze_source, restore_source, store_source
from vidcraft.codevideo.build import LOCK_NAME, locate_module, source_tree_hash
from vidcraft.codevideo.package import (
    build_package,
    copy_verified_package,
    extract_package,
    inspect_package,
    read_package_lock,
)
from vidcraft.codevideo.trust import TrustStore, hash_hex
from vidcraft.domain.errors import DomainError, err
from vidcraft.domain.models import Project
from vidcraft.render.cache_keys import hash_key
from vidcraft.platforms import replace_file
from vidcraft.remotion.contracts import (
    REMOTION_CONFIG_NAME,
    REMOTION_MAX_FILES,
    REMOTION_MAX_TOTAL_BYTES,
    REMOTION_RUNTIME_TYPE,
    RemotionSourceConfig,
    load_source_config,
    validate_props,
    validate_source_tree,
)
from vidcraft.remotion.probe import (
    REMOTION_LICENSE_NOTICE,
    probe_remotion,
    require_remotion,
)
from vidcraft.remotion.worker import (
    effective_sandbox_mode,
    run_worker,
    run_worker_still_persistent,
)
from vidcraft.settings import Settings, is_path_allowed
from vidcraft.storage.atomic import copy_file
from vidcraft.storage.locks import file_lock, project_lock
from vidcraft.storage.store import load_project

WORKER_VERSION = "remotion-worker/2"
RENDERER_VERSION = "remotion-adapter/1"
_REMOTION_LOCK_COMPILER = "vidcraft-remotion-package"


def _file_sha256(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _remotion_cache(s: Settings) -> Path:
    return s.shared_cache_dir / "remotion"


def _bundle_cache(s: Settings) -> Path:
    return _remotion_cache(s) / "bundles"


def _work_cache(s: Settings) -> Path:
    path = _remotion_cache(s) / "work"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _require_project(s: Settings, project_id: str) -> None:
    if not project_id.strip():
        raise err("SCHEMA", "Remotion operations need project_id")
    try:
        load_project(s, project_id)
    except FileNotFoundError:
        raise err(
            "NOT_FOUND", f"Project {project_id} not found",
            location={"project_id": project_id},
            suggestions=[{"action": "project_list"}],
        ) from None


def _safe_slug(value: str) -> str:
    clean = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in value.strip())
    return clean.strip("._-")[:64] or "composition"


def _manifest_document(config: RemotionSourceConfig, module_id: str) -> dict[str, Any]:
    return {
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": module_id,
        "version": "1.0.0",
        "runtime": {
            "type": REMOTION_RUNTIME_TYPE,
            "entry": REMOTION_CONFIG_NAME,
            "seek_api": "remotion-frame",
            "deterministic": True,
            "offline": True,
            "composition": config.composition,
        },
        "canvas": {
            "width": config.width,
            "height": config.height,
            "fps": {"num": config.fps.num, "den": config.fps.den},
            "duration_frames": config.duration_frames,
            "alpha_mode": "straight",
            "color_space": "srgb",
            "background": "transparent" if config.alpha else "#000000",
        },
        "entrypoints": [{
            "id": "scene",
            "role": "overlay" if config.alpha else "scene",
            "entry": REMOTION_CONFIG_NAME,
            "input_ports": [],
            "output_ports": [{"name": "frame", "type": "video_frame"}],
        }],
        "media_bindings": [],
        "capabilities": [
            "remotion",
            "editable-props",
            *(["alpha-overlay"] if config.alpha else ["opaque-scene"]),
        ],
        "license": config.license,
    }


def build_remotion_module(
    s: Settings,
    source_dir: str | Path,
    project_id: str,
    *,
    module_id: str = "",
) -> dict[str, Any]:
    """Validate, snapshot and package a Remotion source directory into a ``.vcm``.

    Returns hashes and validated metadata only. The package is *not* trusted
    automatically; a human must approve its exact SHA-256 with the existing
    ``vidcraft codevideo trust <hash>`` command before any source executes.
    """
    raw = Path(source_dir).expanduser()
    if not is_path_allowed(s, raw):
        raise err(
            "POLICY", "Remotion source path is outside approved roots",
            location={"source": raw.name},
            suggestions=[{"action": "use_path_inside_allowed_roots"}],
        )
    source = raw.resolve()
    _require_project(s, project_id)
    files = validate_source_tree(source)
    config = load_source_config(source)
    declared = {rel for rel, _ in files}
    for required in (REMOTION_CONFIG_NAME, config.entry, config.component_entry):
        if required not in declared:
            raise err(
                "VCM_SCHEMA_INVALID",
                f"composition.json references missing source file {required!r}",
                location={"source_file": REMOTION_CONFIG_NAME, "path": required},
                suggestions=[{"action": "add_source_file", "path": required}],
            )
    resolved_module_id = (module_id or f"org.vidcraft.remotion.{_safe_slug(config.composition)}").strip()
    if not resolved_module_id:
        raise err("SCHEMA", "module_id must be non-empty")

    workspace = s.data_dir.resolve()
    modules = s.project_dir(project_id) / ".vidcraft" / "modules"
    if (not is_path_allowed(s, modules)
            or modules.resolve() != workspace / project_id / ".vidcraft" / "modules"):
        raise err("POLICY", "Remotion module destination escapes the project workspace")
    staging_parent = workspace if is_path_allowed(s, workspace) else modules.parent
    staging_parent.mkdir(parents=True, exist_ok=True)
    built: dict[str, Any] | None = None
    output_bytes: Path | None = None
    with tempfile.TemporaryDirectory(prefix=".vidcraft-remotion-", dir=staging_parent) as temp_name:
        work = Path(temp_name)
        snapshot = work / "source"
        snapshot.mkdir(parents=True, exist_ok=True)
        generated_manifest = json.dumps(
            _manifest_document(config, resolved_module_id),
            sort_keys=True, indent=2, ensure_ascii=False,
        ) + "\n"
        (snapshot / "manifest.json").write_text(generated_manifest, encoding="utf-8")
        (snapshot / REMOTION_CONFIG_NAME).write_bytes((source / REMOTION_CONFIG_NAME).read_bytes())
        freeze_source(
            ((rel, path) for rel, path in files if rel != REMOTION_CONFIG_NAME),
            source,
            snapshot,
        )
        stage = work / "stage"
        stage.mkdir(parents=True, exist_ok=True)
        stored = store_source(snapshot, stage)
        (stage / "manifest.json").write_text(generated_manifest, encoding="utf-8")
        copy_file(snapshot / REMOTION_CONFIG_NAME, stage / REMOTION_CONFIG_NAME)
        tree_hash, per_file = source_tree_hash(snapshot)
        lock = {
            "format_version": "1.1.0-draft",
            "source_tree_hash": tree_hash,
            "files": {**per_file, **stored},
            "compiler": {"name": "vidcraft-remotion-package", "version": "1", "bundler": None},
            "runtime": _manifest_document(config, resolved_module_id)["runtime"],
            "manifest_sha256": __import__("hashlib").sha256(generated_manifest.encode("utf-8")).hexdigest(),
        }
        (stage / LOCK_NAME).write_text(
            json.dumps(lock, sort_keys=True, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        output = work / "module.vcm"
        build_package(stage, output)
        info = inspect_package(output)
        sha = str(info["sha256"])
        target = modules / f"{sha}.vcm"
        modules.mkdir(parents=True, exist_ok=True)
        with project_lock(s, project_id):
            if target.exists():
                if target.is_symlink() or not target.is_file() or inspect_package(target)["sha256"] != sha:
                    raise err("CONFLICT", "Existing immutable Remotion module does not match its hash")
            else:
                copy_file(output, target)
        output_bytes = target
        built = {
            "module_id": resolved_module_id,
            "composition": config.composition,
            "entrypoint": "scene",
            "alpha": config.alpha,
            "width": config.width,
            "height": config.height,
            "fps": {"num": config.fps.num, "den": config.fps.den},
            "duration_frames": config.duration_frames,
            "default_props": config.default_props,
            "props_schema": config.props_schema,
            "sha256": sha,
            "module_hash": f"sha256:{sha}",
            "package_name": target.name,
            "path_kind": "project_module",
            "source_retained": bool(info.get("source_retained")),
            "trusted": bool(TrustStore().is_trusted(sha)),
            "backend": "remotion",
            "experimental": True,
            "license_notice": REMOTION_LICENSE_NOTICE,
        }
    assert output_bytes is not None and built is not None
    return built


# ------------------------------------------------------------------ package resolution


def _verified_remotion_package(
    s: Settings, project: Project, module_id: str, module_hash: str,
    trust_store: TrustStore,
    package_path: str | Path | None = None,
) -> tuple[Path, str, dict[str, Any], Any]:
    """Locate a project Remotion module and require exact-hash trust.

    ``package_path`` previews an explicit trusted ``.vcm`` (for example one
    imported from another project) with the same exact-hash requirements as
    a module already registered in this project's module directory.
    """
    expected = hash_hex(module_hash)
    if not expected:
        raise err("VCM_MODULE_MISSING", "Remotion module hash is missing")
    if package_path is not None:
        candidate = Path(package_path).expanduser()
        if not is_path_allowed(s, candidate):
            raise err("POLICY", "Remotion package path is outside approved roots")
        candidate = candidate.resolve()
        if not candidate.is_file() or candidate.suffix.lower() != ".vcm":
            raise err("VCM_MODULE_MISSING", "Remotion package path must be an existing .vcm file")
        try:
            info = inspect_package(candidate)
        except Exception as exc:  # noqa: BLE001
            raise err("VCM_SCHEMA_INVALID", f"Remotion package is unreadable: {exc}") from exc
        if hash_hex(info.get("sha256", "")) != expected:
            raise err("VCM_HASH_MISMATCH", "Remotion package hash does not match module_hash")
        package_manifest = info.get("manifest")
        if (package_manifest is None
                or str(getattr(package_manifest, "id", "")) != module_id):
            raise err(
                "VCM_MODULE_MISSING",
                "Remotion package id does not match module_id",
                location={"module_id": module_id},
            )
        package, temp = candidate, None
    else:
        package, info, temp = locate_module(s, project, module_id, expected)
    try:
        package_sha = hash_hex(info.get("sha256", ""))
        manifest = info["manifest"]
        runtime_type = str(getattr(manifest.runtime, "type", ""))
        if runtime_type != REMOTION_RUNTIME_TYPE:
            raise err(
                "SCHEMA",
                f"module {module_id!r} is not a Remotion composition",
                location={"module_id": module_id, "runtime": runtime_type},
            )
        trust_store.require_trusted(package_sha, package_id=module_id)
        return package, package_sha, info, temp
    except BaseException:
        if temp is not None:
            temp.cleanup()
        raise


def _restore_verified_source(
    s: Settings, verified: Path, package_sha: str, work: Path,
) -> Path:
    """Restore editable source from an already hash-verified package copy."""
    extract_dir = work / "package"
    extract_package(verified, extract_dir, include_authoring=False)
    # Authoring source is restored from the verified immutable copy, never
    # from the mutable original path.
    source = restore_source(s, verified, work / "source")
    if not (source / REMOTION_CONFIG_NAME).is_file():
        # The retained snapshot should always contain composition.json; if a
        # hand-built package omitted it, fall back to the regular package copy.
        shutil.copyfile(extract_dir / REMOTION_CONFIG_NAME, source / REMOTION_CONFIG_NAME)
    return source


def _materialize_source(
    s: Settings, package: Path, package_sha: str, work: Path,
) -> Path:
    """Verify the package hash, restore editable source and return its path."""
    verified = work / "package.vcm"
    copy_verified_package(package, verified, package_sha)
    return _restore_verified_source(s, verified, package_sha, work)


def _package_source_tree_hash(verified_package: Path) -> str | None:
    """Return the locked source tree hash from a verified package copy.

    The lock is read from the copy whose SHA-256 was just verified against the
    approved package hash (never from the mutable original path). Packages
    without a valid Remotion lock (for example hand-built packages) simply
    have no shared-cache identity.
    """
    lock = read_package_lock(verified_package, compiler_name=_REMOTION_LOCK_COMPILER)
    if lock is None:
        return None
    tree_hash = lock.get("source_tree_hash")
    return tree_hash if isinstance(tree_hash, str) and tree_hash else None


def _source_identity(kind: str, source: Path) -> str:
    """Stable identity for persistent-worker reuse (path + directory generation)."""
    try:
        info = source.stat()
        return (f"{kind}:{source.resolve()}:{getattr(info, 'st_ino', 0)}:"
                f"{info.st_mtime_ns}")
    except OSError:
        return f"{kind}:{source.resolve()}"


def _verify_remotion_source_tree(source: Path, expected_hash: str) -> bool:
    """Bounded, symlink-free verification of a cached or staged source tree."""
    try:
        root_stat = source.lstat()
    except OSError:
        return False
    if not stat.S_ISDIR(root_stat.st_mode):
        return False
    total_bytes = 0
    file_count = 0

    def _raise_walk_error(exc: OSError) -> None:
        raise exc

    try:
        for current, dir_names, file_names in os.walk(
            source, followlinks=False, onerror=_raise_walk_error
        ):
            for name in dir_names:
                full = Path(current) / name
                info = full.lstat()
                if not stat.S_ISDIR(info.st_mode):
                    return False
                if full.is_symlink():
                    return False
            for name in file_names:
                full = Path(current) / name
                info = full.lstat()
                if not stat.S_ISREG(info.st_mode):
                    return False
                file_count += 1
                if file_count > REMOTION_MAX_FILES:
                    return False
                total_bytes += info.st_size
                if total_bytes > REMOTION_MAX_TOTAL_BYTES:
                    return False
        actual, _per_file = source_tree_hash(source, exclude=())
    except (OSError, DomainError, ValueError):
        return False
    return actual == expected_hash


def _publish_cached_source(source: Path, target: Path, package_sha: str) -> None:
    """Swap a fully verified staging tree into the shared cache under its lock."""
    backup: Path | None = None
    if target.exists() or target.is_symlink():
        if target.is_symlink() or not target.is_dir():
            target.unlink(missing_ok=True)
        else:
            backup = target.with_name(f".old-{package_sha}-{uuid.uuid4().hex[:8]}")
            replace_file(target, backup)
    try:
        replace_file(source, target)
    except BaseException:
        if backup is not None and not (target.exists() or target.is_symlink()):
            try:
                replace_file(backup, target)
            except OSError:
                pass
        raise
    if backup is not None:
        shutil.rmtree(backup, ignore_errors=True)
    for stale in target.parent.glob(f".old-{package_sha}-*"):
        shutil.rmtree(stale, ignore_errors=True)


def _cached_source(
    s: Settings, package: Path, package_sha: str, work: Path,
) -> tuple[Path, str, str]:
    """Content-addressed immutable source tree restored from a verified ``.vcm``.

    The package archive is copy-verified (SHA-256) once per call and the lock
    is read from that verified copy. Cache reuse is allowed only when the
    lock's ``source_tree_hash`` matches the entire cached tree. Tampered or
    corrupt cached trees are rebuilt from the verified copy into staging and
    swapped in atomically. Packages without a valid lock fall back to private
    materialization in the caller's work directory so they render normally
    without ever reusing the shared cache.

    Returns ``(source, tree_hash, session_identity)``; the identity changes
    when a private call directory or a repaired shared-cache directory changes,
    so persistent workers never reuse a stale source binding.
    """
    verified = Path(tempfile.mkdtemp(prefix="verified-", dir=work)) / "package.vcm"
    copy_verified_package(package, verified, package_sha)
    expected_hash = _package_source_tree_hash(verified)
    if expected_hash is None:
        source = _restore_verified_source(s, verified, package_sha, work)
        try:
            actual, _per_file = source_tree_hash(source, exclude=())
        except (OSError, DomainError, ValueError):
            actual = ""
        return source, actual, _source_identity("private", source)
    root = _remotion_cache(s) / "sources"
    target = root / package_sha
    if _verify_remotion_source_tree(target, expected_hash):
        return target, expected_hash, _source_identity("cached", target)
    root.mkdir(parents=True, exist_ok=True)
    with file_lock(root / f".lock-{package_sha}"):
        if _verify_remotion_source_tree(target, expected_hash):
            return target, expected_hash, _source_identity("cached", target)
        staging = Path(tempfile.mkdtemp(prefix=".src-", dir=root))
        try:
            source = _restore_verified_source(s, verified, package_sha, staging)
            if not _verify_remotion_source_tree(source, expected_hash):
                raise err(
                    "POLICY",
                    "Restored Remotion source does not match the package lock",
                    location={"package_sha256": package_sha},
                    details={"reason": "remotion_source_lock_mismatch"},
                    suggestions=[
                        {"action": "rebuild_remotion_module"},
                        {"action": "revalidate_package"},
                    ],
                )
            _publish_cached_source(source, target, package_sha)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
    return target, expected_hash, _source_identity("cached", target)


def _load_config_from_source(source: Path) -> RemotionSourceConfig:
    return load_source_config(source)


def _effective_props(config: RemotionSourceConfig, props: dict[str, Any] | None) -> dict[str, Any]:
    if props is not None and not isinstance(props, dict):
        raise err("SCHEMA", "Remotion props must be an object")
    merged = dict(config.default_props)
    if props:
        merged.update(props)
    validate_props(config.props_schema, merged)
    return merged


# ------------------------------------------------------------------ still preview


def render_remotion_still(
    s: Settings,
    project_id: str,
    module_id: str,
    module_hash: str,
    *,
    props: dict[str, Any] | None = None,
    frame: int = 0,
    entrypoint: str = "scene",
    trust_store: TrustStore | None = None,
    cancel: Callable[[], bool] | None = None,
    timeout_sec: int | None = None,
    require_os_isolation: bool = False,
    package_path: str | Path | None = None,
) -> dict[str, Any]:
    """Render one exact composition frame to a cached PNG (trust-gated)."""
    started = time.perf_counter()
    _require_project(s, project_id)
    project = load_project(s, project_id)
    store = trust_store if trust_store is not None else TrustStore()
    package, package_sha, info, located_temp = _verified_remotion_package(
        s, project, module_id, module_hash, store, package_path=package_path,
    )
    try:
        if entrypoint and entrypoint not in {ep.id for ep in info["manifest"].entrypoints}:
            raise err("VCM_ENTRYPOINT_MISSING", f"entrypoint {entrypoint!r} not found")
        if isinstance(frame, bool) or not isinstance(frame, int) or frame < 0:
            raise err("SCHEMA", "Remotion preview frame must be a non-negative integer")
        probe = require_remotion()
        worker_sandbox = effective_sandbox_mode(s, require_os_isolation=require_os_isolation)
        with tempfile.TemporaryDirectory(prefix="still-", dir=_work_cache(s)) as temp_name:
            work = Path(temp_name)
            source, _source_tree_hash, source_identity = _cached_source(
                s, package, package_sha, work)
            config = _load_config_from_source(source)
            if frame >= config.duration_frames:
                raise err(
                    "SCHEMA",
                    f"preview frame {frame} is outside the composition's {config.duration_frames} frames",
                    location={"frame": frame},
                )
            effective = _effective_props(config, props)
            cache_key = hash_key("remotion_still", [
                package_sha, WORKER_VERSION, RENDERER_VERSION,
                probe.get("remotion_version", ""), probe.get("browser_version", ""),
                probe.get("runtime_fingerprint", ""), worker_sandbox,
                config.composition, config.width, config.height,
                f"{config.fps.num}/{config.fps.den}", frame, effective,
            ])
            cache_dir = _remotion_cache(s) / "stills" / cache_key[:2] / cache_key[2:]
            cached = cache_dir / "frame.png"
            meta_path = cache_dir / "meta.json"
            if (cached.is_file() and not cached.is_symlink() and meta_path.is_file()
                    and not meta_path.is_symlink()):
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    if not isinstance(meta, dict):
                        raise ValueError("cache metadata must be an object")
                    adapter_meta = meta.get("adapter")
                    cached_sandbox = (
                        str(adapter_meta.get("sandbox", ""))
                        if isinstance(adapter_meta, dict) else ""
                    )
                    expected_sha = str(meta.get("png_sha256", ""))
                    if (meta.get("key") == cache_key and meta.get("frame") == frame
                            and meta.get("bytes") == cached.stat().st_size
                            and expected_sha
                            and _file_sha256(cached) == expected_sha
                            and (worker_sandbox != "required" or cached_sandbox == "bwrap")):
                        return {
                            **meta,
                            "path": str(cached),
                            "cache_hit": True,
                            "render_ms": round((time.perf_counter() - started) * 1000, 2),
                        }
                except (OSError, ValueError, TypeError, AttributeError):
                    pass
            work_out = work / "frame.png"
            request = {
                "action": "still",
                "source_dir": str(source),
                "work_dir": str(work),
                "bundle_root": str(_bundle_cache(s)),
                "source_hash": package_sha,
                "entry": config.entry,
                "composition": config.composition,
                "props": effective,
                "browser_executable": probe["browser_path"],
                "expected_width": config.width,
                "expected_height": config.height,
                "expected_fps_num": config.fps.num,
                "expected_fps_den": config.fps.den,
                "expected_duration_frames": config.duration_frames,
                "frame": frame,
                "output": str(work_out),
            }
            response = run_worker_still_persistent(
                request,
                session_key=(
                    f"{project_id}:{package_sha}:{config.composition}:{source_identity}"
                ),
                timeout_sec=timeout_sec, cancel=cancel, sandbox=worker_sandbox,
                runtime=probe,
            )
            work_output = Path(str(response.pop("work_output", str(work_out))))
            request_work_dir = response.pop("work_dir", None)
            try:
                if not work_output.is_file() or work_output.stat().st_size <= 0:
                    raise err("REMOTION_RENDER_FAILED", "Remotion still worker produced no PNG")
                cache_dir.mkdir(parents=True, exist_ok=True)
                staging = cache_dir / f".frame.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
                try:
                    shutil.copyfile(work_output, staging)
                    os.replace(staging, cached)
                finally:
                    staging.unlink(missing_ok=True)
            finally:
                if request_work_dir:
                    shutil.rmtree(request_work_dir, ignore_errors=True)
            meta = {
                "key": cache_key,
                "backend": "remotion",
                "composition": config.composition,
                "module_id": module_id,
                "module_hash": module_hash,
                "frame": frame,
                "width": config.width,
                "height": config.height,
                "fps": {"num": config.fps.num, "den": config.fps.den},
                "props": effective,
                "bundle_reused": bool(response.get("bundle_reused")),
                "worker_elapsed_ms": response.get("elapsed_ms"),
                "runtime_fingerprint": probe.get("runtime_fingerprint", ""),
                "sandbox_mode": worker_sandbox,
                "adapter": response.get("_adapter", {}),
                "bytes": cached.stat().st_size,
                "png_sha256": _file_sha256(cached),
            }
            meta_tmp = cache_dir / f".meta.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
            meta_tmp.write_text(json.dumps(meta, sort_keys=True, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            os.replace(meta_tmp, meta_path)
            return {
                **meta,
                "path": str(cached),
                "cache_hit": False,
                "render_ms": round((time.perf_counter() - started) * 1000, 2),
            }
    finally:
        if located_temp is not None:
            located_temp.cleanup()


# ------------------------------------------------------------------ standalone media export


def render_remotion_media(
    s: Settings,
    project_id: str,
    module_id: str,
    module_hash: str,
    *,
    props: dict[str, Any] | None = None,
    out_path: str | Path = "",
    entrypoint: str = "scene",
    trust_store: TrustStore | None = None,
    cancel: Callable[[], bool] | None = None,
    timeout_sec: int | None = None,
    crf: int = 18,
    require_os_isolation: bool = False,
) -> dict[str, Any]:
    """Render a complete Remotion composition to an H.264 MP4."""
    started = time.perf_counter()
    _require_project(s, project_id)
    project = load_project(s, project_id)
    store = trust_store if trust_store is not None else TrustStore()
    package, package_sha, info, located_temp = _verified_remotion_package(
        s, project, module_id, module_hash, store,
    )
    try:
        probe = require_remotion()
        worker_sandbox = effective_sandbox_mode(s, require_os_isolation=require_os_isolation)
        with tempfile.TemporaryDirectory(prefix="media-", dir=_work_cache(s)) as temp_name:
            work = Path(temp_name)
            source = _materialize_source(s, package, package_sha, work)
            config = _load_config_from_source(source)
            effective = _effective_props(config, props)
            work_out = work / "composition.mp4"
            request = {
                "action": "media",
                "source_dir": str(source),
                "work_dir": str(work),
                "bundle_root": str(_bundle_cache(s)),
                "source_hash": package_sha,
                "entry": config.entry,
                "composition": config.composition,
                "props": effective,
                "browser_executable": probe["browser_path"],
                "expected_width": config.width,
                "expected_height": config.height,
                "expected_fps_num": config.fps.num,
                "expected_fps_den": config.fps.den,
                "expected_duration_frames": config.duration_frames,
                "output": str(work_out),
                "crf": crf,
                "concurrency": 8,
            }
            response = run_worker(
                request, timeout_sec=timeout_sec, cancel=cancel, sandbox=worker_sandbox,
                runtime=probe,
            )
            if not work_out.is_file() or work_out.stat().st_size <= 0:
                raise err("REMOTION_RENDER_FAILED", "Remotion media worker produced no MP4")
            target = _resolve_export_path(s, project_id, out_path, f"{_safe_slug(module_id)}_{package_sha[:8]}.mp4")
            target.parent.mkdir(parents=True, exist_ok=True)
            staging = target.with_name(f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
            try:
                shutil.copyfile(work_out, staging)
                os.replace(staging, target)
            finally:
                staging.unlink(missing_ok=True)
            return {
                "backend": "remotion",
                "module_id": module_id,
                "module_hash": module_hash,
                "composition": config.composition,
                "path": str(target),
                "frames": config.duration_frames,
                "fps": {"num": config.fps.num, "den": config.fps.den},
                "width": config.width,
                "height": config.height,
                "bytes": target.stat().st_size,
                "bundle_reused": bool(response.get("bundle_reused")),
                "adapter": response.get("_adapter", {}),
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
            }
    finally:
        if located_temp is not None:
            located_temp.cleanup()


def _resolve_export_path(s: Settings, project_id: str, out_path: str | Path, default_name: str) -> Path:
    project_root = s.project_dir(project_id).resolve()
    if str(out_path).strip():
        raw = Path(out_path).expanduser()
        if not raw.is_absolute():
            raw = project_root / raw
        if not is_path_allowed(s, raw):
            raise err("POLICY", "Remotion output path is outside approved roots")
        resolved_parent = raw.parent.resolve()
        target = resolved_parent / raw.name
        if not is_path_allowed(s, target):
            raise err("POLICY", "Remotion output path escapes approved roots")
        return target
    return project_root / "renders" / "remotion" / default_name


# ------------------------------------------------------------------ Player prototype


def build_remotion_player(
    s: Settings,
    project_id: str,
    module_id: str,
    module_hash: str,
    *,
    props: dict[str, Any] | None = None,
    trust_store: TrustStore | None = None,
    out_path: str | Path = "",
    cancel: Callable[[], bool] | None = None,
    require_os_isolation: bool = False,
) -> dict[str, Any]:
    """Build a self-contained local Remotion Player HTML preview (no export).

    The Player executes the approved composition in the operator's browser so
    property edits become visible immediately. The HTML is written under the
    project's ``renders/remotion`` directory by default.
    """
    started = time.perf_counter()
    _require_project(s, project_id)
    project = load_project(s, project_id)
    store = trust_store if trust_store is not None else TrustStore()
    package, package_sha, info, located_temp = _verified_remotion_package(
        s, project, module_id, module_hash, store,
    )
    try:
        probe = require_remotion()
        worker_sandbox = effective_sandbox_mode(s, require_os_isolation=require_os_isolation)
        with tempfile.TemporaryDirectory(prefix="player-", dir=_work_cache(s)) as temp_name:
            work = Path(temp_name)
            source = _materialize_source(s, package, package_sha, work)
            config = _load_config_from_source(source)
            effective = _effective_props(config, props)
            work_out = work / "player.html"
            request = {
                "action": "preview",
                "source_dir": str(source),
                "work_dir": str(work),
                "bundle_root": str(_bundle_cache(s)),
                "component_entry": config.component_entry,
                "component": config.component,
                "composition": config.composition,
                "props": effective,
                "props_schema": config.props_schema,
                "width": config.width,
                "height": config.height,
                "fps": config.fps.as_float(),
                "duration_frames": config.duration_frames,
                "output": str(work_out),
            }
            response = run_worker(request, cancel=cancel, sandbox=worker_sandbox, runtime=probe)
            if not work_out.is_file() or work_out.stat().st_size <= 0:
                raise err("REMOTION_RENDER_FAILED", "Remotion Player builder produced no HTML")
            target = _resolve_export_path(
                s, project_id, out_path,
                f"player_{_safe_slug(module_id)}_{package_sha[:8]}_{hash_key('remotion_player_props', [effective])[:8]}.html",
            )
            target.parent.mkdir(parents=True, exist_ok=True)
            staging = target.with_name(f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
            try:
                shutil.copyfile(work_out, staging)
                os.replace(staging, target)
            finally:
                staging.unlink(missing_ok=True)
            return {
                "backend": "remotion",
                "kind": "player",
                "module_id": module_id,
                "module_hash": module_hash,
                "composition": config.composition,
                "path": str(target),
                "bytes": target.stat().st_size,
                "editable_props": sorted(config.default_props),
                "experimental": True,
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
                "worker": response,
            }
    finally:
        if located_temp is not None:
            located_temp.cleanup()


__all__ = [
    "RENDERER_VERSION",
    "WORKER_VERSION",
    "build_remotion_module",
    "build_remotion_player",
    "probe_remotion",
    "render_remotion_media",
    "render_remotion_still",
]

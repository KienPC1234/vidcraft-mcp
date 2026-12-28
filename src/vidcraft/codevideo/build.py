"""Honest `.vcm` build path for plain HTML/JS/CSS packages (plan v3.6 §2, §30, §43).

This module compiles **nothing** by itself.  A package that is already plain
HTML/JS/CSS (no TypeScript/JSX, no Tailwind/Vite/PostCSS config, no
``package.json`` build script) is copied into a deterministic ``.vcm`` and gets
a regenerated ``bundle.lock.json`` recording what went in:
* ``source_tree_hash`` — :func:`source_tree_hash` over the packaged tree,
* ``files`` — per-file SHA-256 keyed by relative POSIX path,
* ``compiler`` — ``vidcraft-copy-build`` with ``bundler: None``: no bundler ran,
* ``runtime`` — the validated manifest runtime block,
* ``manifest_sha256`` — SHA-256 of the authored ``manifest.json`` bytes.

A package with ``.ts``/``.tsx``/``.jsx`` sources takes the **controlled
worker** path (:mod:`vidcraft.codevideo.worker`) when the pinned offline
toolchain (Node LTS + esbuild, optional Tailwind CLI) is present: one
fixed-argv ``esbuild`` invocation per entry (no ``npm run``, no lifecycle
hooks, no shell, no network), outputs to ``dist/*.js`` (``dist/*.css`` for
Tailwind), and a lockfile that pins the tool versions.  Anything else that
needs a JS toolchain (bundler configs, ``package.json`` build scripts) still
returns ``NEEDS_EXTRA``, as does a missing toolchain: nothing is written in
that case, and this slice never installs or downloads anything.

* ``source_tree_hash`` — :func:`source_tree_hash` over the packaged tree,
* ``files`` — per-file SHA-256 keyed by relative POSIX path,
* ``compiler`` — ``vidcraft-copy-build`` with ``bundler: None``: no bundler ran,
* ``runtime`` — the validated manifest runtime block,
* ``manifest_sha256`` — SHA-256 of the authored ``manifest.json`` bytes.

A package that *does* need a JS toolchain returns ``NEEDS_EXTRA`` with the
detected reasons and :func:`vidcraft.codevideo.runtime.probe_build`'s report.
Nothing is written in that case, and this slice never invokes ``npm``,
``npx``, ``esbuild``, a shell or the network.  When a real bundler lands it must
be an allow-listed subprocess with a pinned argv (§30, §43).

Paths
-----
``source_tree_hash`` walks sorted relative POSIX paths, rejects symlinks and
non-regular files, and skips cache directories (``.git``, ``node_modules``,
``__pycache__``, ``.pytest_cache``).  ``dist`` is *kept*: a prebuilt bundle is a
legitimate package input, while caches are not.  Dotfiles are not excluded here
— the package writer rejects them, so the build reports that honestly instead
of silently dropping files.  For controlled worker builds the staged tree that
is hashed and packaged contains the compiled ``dist/`` outputs instead of the
``.ts``/``.tsx``/``.jsx`` sources (which the ``.vcm`` extension allow-list
rejects); the lockfile records both the input hashes and the pinned tool
versions.

The returned build summary and the lock file contain relative names and hashes
only: no absolute host path, no timestamp, no environment value, no secret.
The resulting archive is **untrusted** until a separate trust flow runs; this
module adds no signature or trust level.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import os
import shutil
import tempfile
import threading
from collections import OrderedDict
from collections.abc import Iterable
from pathlib import Path, PurePosixPath
from typing import Any

from vidcraft.domain.errors import DomainError, err
from vidcraft.domain.models import Project
from vidcraft.render.cache_keys import hash_key
from vidcraft.settings import Settings, is_path_allowed
from vidcraft.storage.atomic import copy_file
from vidcraft.storage.locks import project_lock

from .authoring import SCRIPT_EXTENSIONS, freeze_source, store_source
from .manifest import dump_manifest, load_manifest
from .package import build_package, inspect_package
from .runtime import probe_build
from .trust import hash_hex

#: Directory names skipped by every build scan.  ``dist`` is intentionally not
#: listed: a prebuilt bundle may live there and is copied like any other file.
DEFAULT_EXCLUDED_DIRS: tuple[str, ...] = (
    ".git",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
)

#: Regenerated on every build, never copied from the source tree.
LOCK_NAME = "bundle.lock.json"
_LOCK_FORMAT_VERSION = "1.1.0-draft"
_COMPILER = {"name": "vidcraft-copy-build", "version": "1", "bundler": None}
_CONTROLLED_COMPILER = {
    "name": "vidcraft-controlled-build",
    "version": "1",
    "bundler": "esbuild",
}

#: Source extensions the controlled worker compiles (never packaged as-is:
#: the ``.vcm`` extension allow-list rejects them, so they are replaced by
#: the compiled ``dist/`` outputs in the staged tree).
_WORKER_SOURCE_EXTENSIONS = SCRIPT_EXTENSIONS

_CONFIG_PREFIXES: tuple[str, ...] = ("tailwind.config.", "vite.config.", "postcss.config.")
_SCRIPT_EXTENSIONS: tuple[str, ...] = (".ts", ".tsx", ".jsx")

_CHUNK = 1024 * 1024


def _policy(message: str, *, entry: str | None = None, **details: Any) -> DomainError:
    payload: dict[str, Any] = {"reason": "codevideo_build_rejected", **details}
    location: dict[str, Any] = {}
    if entry is not None:
        payload["entry"] = entry
        location["entry"] = entry
    return err(
        "POLICY",
        message,
        location=location,
        details=payload,
        suggestions=[{"action": "fix_source_tree"}],
    )


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _iter_source_files(
    source_dir: Path,
    exclude: Iterable[str],
) -> list[tuple[str, Path]]:
    """Return ``(relative_posix, absolute)`` for regular files, sorted.

    Symlinks (file or directory) and special files are rejected with
    ``POLICY``; the walker never follows a link.
    """
    excluded = frozenset(exclude)
    root = Path(source_dir)
    files: list[tuple[str, Path]] = []

    for current, dir_names, file_names in os.walk(root):
        kept: list[str] = []
        for dir_name in sorted(dir_names):
            if dir_name in excluded:
                continue
            full_dir = Path(current) / dir_name
            rel_dir = full_dir.relative_to(root).as_posix()
            if full_dir.is_symlink():
                raise _policy(
                    "symlinks are not allowed in code-video build sources",
                    entry=rel_dir,
                )
            if not full_dir.is_dir():
                raise _policy(
                    "only regular directories can be traversed in code-video build sources",
                    entry=rel_dir,
                )
            kept.append(dir_name)
        dir_names[:] = kept

        for name in sorted(file_names):
            full_path = Path(current) / name
            rel_posix = full_path.relative_to(root).as_posix()
            if full_path.is_symlink():
                raise _policy(
                    "symlinks are not allowed in code-video build sources",
                    entry=rel_posix,
                )
            if not full_path.is_file():
                raise _policy(
                    "only regular files can be packaged from code-video build sources",
                    entry=rel_posix,
                )
            files.append((rel_posix, full_path))

    files.sort(key=lambda item: item[0])
    return files


def source_tree_hash(
    source_dir: Path,
    *,
    exclude: Iterable[str] = DEFAULT_EXCLUDED_DIRS,
) -> tuple[str, dict[str, str]]:
    """Hash every regular file under ``source_dir`` deterministically.

    Returns ``(tree_hash, {relative_posix: sha256})`` where ``tree_hash`` is
    :func:`vidcraft.render.cache_keys.hash_key` over ``("vcm_source_tree",
    [[rel, sha256], ...])`` with the pairs sorted by relative path.  Cache
    directory names in ``exclude`` are skipped.
    """
    files = _iter_source_files(Path(source_dir), exclude)
    hashes = {rel: _sha256_file(path) for rel, path in files}
    pairs = [[rel, hashes[rel]] for rel, _ in files]
    return hash_key("vcm_source_tree", pairs), hashes


def requires_toolchain(source_dir: Path) -> list[str]:
    """Return human-readable reasons a JS toolchain is needed (empty = plain).

    Detects ``.ts``/``.tsx``/``.jsx`` sources, Tailwind/Vite/PostCSS config
    files, and a ``package.json`` whose ``scripts.build`` or ``scripts.dev`` is
    a non-empty string.  JSON is parsed, never executed.  An unreadable or
    invalid ``package.json`` is also reported: without parsing it we cannot
    honestly claim the package needs no toolchain.
    """
    reasons: list[str] = []
    for rel, path in _iter_source_files(Path(source_dir), DEFAULT_EXCLUDED_DIRS):
        name = PurePosixPath(rel).name
        suffix = PurePosixPath(rel).suffix.lower()
        if suffix in _SCRIPT_EXTENSIONS:
            reasons.append(f"TypeScript/JSX source {rel} needs a JS build toolchain ({suffix})")
            continue
        if name.startswith(_CONFIG_PREFIXES):
            reasons.append(f"bundler/CSS config {rel} needs a JS build toolchain")
            continue
        if name != "package.json":
            continue

        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as exc:
            reasons.append(f"package.json {rel} cannot be read: {exc.__class__.__name__}")
            continue
        except json.JSONDecodeError:
            reasons.append(f"package.json {rel} is not valid JSON; cannot rule out a JS build")
            continue

        scripts = data.get("scripts") if isinstance(data, dict) else None
        if not isinstance(scripts, dict):
            continue
        for script in ("build", "dev"):
            value = scripts.get(script)
            if isinstance(value, str) and value.strip():
                reasons.append(
                    f"package.json {rel} declares scripts.{script}; a JS build step is required"
                )
    return reasons


def _needs_extra(reasons: list[str], probe: dict[str, Any]) -> DomainError:
    # Path-free summary: probe_build() reports host executable paths so preflight
    # can show them, but an error envelope must not leak absolute host paths.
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


def _expand(raw: str | Path) -> Path:
    return Path(raw).expanduser()


def _require_project(s: Settings, project_id: str) -> None:
    """Fail with ``NOT_FOUND`` unless the project dir and a marker exist.

    The build must never create a project-shaped folder for a typo; the marker
    check matches ``project_list``/``timeline`` expectations.
    """
    root = s.project_dir(project_id)
    meta = root / ".vidcraft"
    if not root.is_dir() or not (
        (meta / "project.json").is_file() or (meta / "timeline.json").is_file()
    ):
        raise err(
            "NOT_FOUND",
            f"Project {project_id} not found",
            location={"project_id": project_id},
            suggestions=[{"action": "project_list"}],
        )


def _resolve_output(
    s: Settings,
    source_dir: Path,
    *,
    out_path: str | Path | None,
    project_id: str,
    force: bool,
) -> tuple[Path, str]:
    """Return ``(output_path, path_kind)`` or raise ``POLICY``."""
    if out_path is not None and str(out_path).strip():
        candidate = _expand(out_path)
        kind = "explicit"
    elif project_id:
        candidate = s.project_dir(project_id) / ".vidcraft" / "modules" / f"{source_dir.name}.vcm"
        kind = "project_module"
    else:
        candidate = source_dir.parent / f"{source_dir.name}.vcm"
        kind = "sibling"

    if not is_path_allowed(s, candidate):
        raise _policy(
            "build output path is outside approved roots",
            reason="outside_approved_roots",
        )

    output = candidate.resolve()
    if output == source_dir or source_dir in output.parents:
        raise _policy(
            "build output must not be placed inside its own source tree",
            entry=source_dir.name,
        )
    if output.exists() and output.is_dir():
        raise _policy(
            "build output path is an existing directory",
            entry=output.name,
            reason="output_is_directory",
        )
    if output.exists() and not force:
        raise _policy(
            "build output already exists; pass force=true to replace it",
            entry=output.name,
            reason="output_exists",
        )
    return output, kind


def _stage(
    source_dir: Path,
    staged: Path,
    *,
    skip_suffixes: tuple[str, ...] = (),
) -> dict[str, str]:
    """Copy regular files into ``staged``; return ``{rel: sha256}`` of the copy."""
    skipped = frozenset(suffix.lower() for suffix in skip_suffixes)
    copied: dict[str, str] = {}
    for rel, path in _iter_source_files(source_dir, DEFAULT_EXCLUDED_DIRS):
        if rel == LOCK_NAME:
            continue
        if PurePosixPath(rel).suffix.lower() in skipped:
            continue
        target = staged.joinpath(*PurePosixPath(rel).parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        copied[rel] = _sha256_file(target)
    return copied


def _write_lock(
    staged: Path,
    *,
    tree_hash: str,
    files: dict[str, str],
    runtime: dict[str, Any],
    manifest_sha256: str,
    compiler: dict[str, Any] | None = None,
    toolchain: dict[str, str] | None = None,
    compiled: dict[str, str] | None = None,
) -> dict[str, Any]:
    lock: dict[str, Any] = {
        "format_version": _LOCK_FORMAT_VERSION,
        "source_tree_hash": tree_hash,
        "files": dict(sorted(files.items())),
        "compiler": dict(compiler) if compiler is not None else dict(_COMPILER),
        "runtime": runtime,
        "manifest_sha256": manifest_sha256,
    }
    if toolchain is not None:
        lock["toolchain"] = dict(sorted(toolchain.items()))
    if compiled is not None:
        lock["compiled"] = dict(sorted(compiled.items()))
    text = json.dumps(lock, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    (staged / LOCK_NAME).write_text(text, encoding="utf-8")
    return lock


def _controlled_eligible(reasons: list[str]) -> bool:
    """True when every toolchain reason is a compilable script entry.

    The controlled worker compiles ``.ts``/``.tsx``/``.jsx`` (and plain
    ``.css`` via Tailwind) with fixed-argv tools. Bundler/CSS configs and
    ``package.json`` build scripts imply arbitrary runners the worker will
    never execute, so those stay ``NEEDS_EXTRA`` even with a toolchain.
    """
    if not reasons:
        return False
    for reason in reasons:
        lowered = reason.lower()
        if "package.json" in lowered or "config" in lowered:
            return False
    return True


def _stage_controlled(
    source_dir: Path,
    staged: Path,
    reasons: list[str],
    *,
    draft: bool = False,
) -> dict[str, Any]:
    """Stage a controlled worker build; return files plus ``__worker__`` record.

    Plain files are copied (``.ts``/``.tsx``/``.jsx`` sources excluded: the
    ``.vcm`` allow-list rejects them, so only the compiled ``dist/`` outputs
    ship). Lifecycle scripts are refused before any child process starts.

    ``reasons`` are the :func:`requires_toolchain` findings for this source
    tree, reused verbatim when the toolchain turns out to be missing so the
    ``NEEDS_EXTRA`` envelope keeps pointing at the real cause (``src/app.ts``)
    instead of a bare tool name.  The esbuild binary is resolved through
    :func:`vidcraft.codevideo.runtime.probe_build` — the same probe the
    :func:`build_module` gate reports — so a mocked or absent toolchain
    behaves identically in both places.
    """
    from vidcraft.codevideo.worker import compiler as _compiler

    _compiler.refuse_lifecycle_scripts(source_dir)
    if draft and _compiler.plan_sources(source_dir)["styles"]:
        raise err(
            "UNSUPPORTED", "Draft TSX builds require pre-authored CSS under dist/",
            location={"stage": "build"}, details={"reason": "draft_tailwind_unavailable"},
            suggestions=[{"action": "use_plain_css_under_dist"}],
        )
    if draft and any(path.name.casefold() == "tsconfig.json"
                     for _, path in _iter_source_files(source_dir, DEFAULT_EXCLUDED_DIRS)):
        raise err(
            "UNSUPPORTED", "Draft TSX builds use a fixed compiler configuration",
            location={"stage": "build"}, details={"reason": "draft_tsconfig_unavailable"},
            suggestions=[{"action": "remove_tsconfig_from_draft"}],
        )
    files = _stage(source_dir, staged, skip_suffixes=_WORKER_SOURCE_EXTENSIONS)
    probe = probe_build()
    esbuild_bin = probe.get("esbuild")
    has_styles = bool(_compiler.plan_sources(source_dir)["styles"])
    tailwind_bin = shutil.which("tailwindcss") if (not draft and has_styles) else None
    if not esbuild_bin:
        raise _needs_extra(list(reasons), probe)
    worker = _compiler.compile_tree(
        source_dir,
        staged,
        esbuild_bin=esbuild_bin,
        tailwind_bin=tailwind_bin if not draft else None,
        ignore_tsconfig=draft,
    )
    for rel in worker["compiled"]:
        files[rel] = _sha256_file(staged.joinpath(*PurePosixPath(rel).parts))
    files["__worker__"] = worker  # type: ignore[assignment]
    return files


def build_module(
    s: Settings,
    source_dir: str | Path,
    *,
    out_path: str | Path | None = None,
    project_id: str = "",
    force: bool = False,
    retain_source: bool = False,
) -> dict:
    """Build a module into a deterministic ``.vcm``.

    Plain HTML/JS/CSS packages take the copy path.  Packages with
    ``.ts``/``.tsx``/``.jsx`` sources take the controlled worker path when the
    pinned offline toolchain is present (fixed-argv esbuild/Tailwind, no
    scripts, no shell, no network).  Anything else needing a JS toolchain
    (bundler configs, ``package.json`` build scripts) raises ``NEEDS_EXTRA``
    and writes nothing, as does a missing toolchain.

    Raises ``NEEDS_EXTRA`` (writing nothing) when a JS toolchain is required
    but unavailable, ``POLICY`` for an unapproved output path, lifecycle
    scripts, or an existing output without ``force``, ``NOT_FOUND`` when
    ``project_id`` names no existing project, and ``VCM_SCHEMA_INVALID`` for
    a bad or missing manifest.
    """
    raw = _expand(source_dir)
    if not is_path_allowed(s, raw):
        raise _policy(
            "build source path is outside approved roots",
            reason="outside_approved_roots",
        )
    source = raw.resolve()
    if not source.is_dir():
        raise err(
            "SCHEMA",
            "code-video build needs a module source directory",
            location={"source_file": "manifest.json"},
            details={"reason": "unsupported_path_kind"},
            suggestions=[{"action": "pass_module_dir"}],
        )

    project = project_id.strip()
    if project:
        _require_project(s, project)
    if retain_source:
        if not project or force or out_path is not None:
            raise err("SCHEMA", "retain_source requires project_id and uses immutable project module paths")
        return _build_retained(s, source, project)
    return _build_source(s, source, out_path=out_path, project=project, force=force)


def _build_retained(s: Settings, source: Path, project: str) -> dict:
    workspace = s.data_dir.resolve()
    modules = s.project_dir(project) / ".vidcraft" / "modules"
    if (not is_path_allowed(s, modules) or modules.resolve() != workspace / project / ".vidcraft" / "modules"
            or workspace.is_relative_to(source) or modules.resolve().is_relative_to(source)):
        raise err("POLICY", "Editable VCM sources or module destination overlap an invalid workspace path")

    staging = workspace if is_path_allowed(s, workspace) else modules.parent / "cache"
    if not is_path_allowed(s, staging) or not staging.resolve().is_relative_to(workspace):
        raise err("POLICY", "Editable VCM staging path resolves outside the workspace")
    staging.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".vidcraft-authoring-", dir=staging) as tmp:
        work = Path(tmp)
        snapshot = work / "source"
        files = ((rel, path) for rel, path in _iter_source_files(source, DEFAULT_EXCLUDED_DIRS)
                 if rel != LOCK_NAME)
        try:
            freeze_source(files, source, snapshot)
        except OSError as exc:
            raise err("POLICY", "Could not snapshot editable VCM sources",
                      details={"reason": type(exc).__name__}) from None
        output = work / "module.vcm"
        result = _build_source(s, snapshot, out_path=output, project=project,
                               force=False, retain_source=True)
        target = modules / f"{result['sha256']}.vcm"
        with project_lock(s, project):
            if (target.is_symlink() or target.resolve() != workspace / project / ".vidcraft" / "modules" / target.name
                    or target.exists() and (not target.is_file() or _sha256_file(target) != result["sha256"])):
                raise err("CONFLICT", "The immutable VCM destination already has different content")
            if not target.exists():
                copy_file(output, target)
        return {**result, "name": target.name, "path_kind": "project_module",
                "source_retained": True}


def _build_source(s: Settings, source: Path, *, out_path: str | Path | None,
                  project: str, force: bool, retain_source: bool = False,
                  draft: bool = False) -> dict:
    manifest_path = source / "manifest.json"
    manifest = load_manifest(manifest_path)
    try:
        manifest_bytes = manifest_path.read_bytes()
    except OSError as exc:
        raise _policy(
            "cannot read manifest.json from the build source",
            entry="manifest.json",
            reason=exc.__class__.__name__,
        ) from None

    reasons = requires_toolchain(source)
    controlled = _controlled_eligible(reasons) if reasons else False
    if reasons and not controlled:
        raise _needs_extra(reasons, probe_build())
    if reasons and controlled:
        # Pinned offline toolchain required; a missing one is NEEDS_EXTRA and
        # writes nothing. The probe is read-only (``--version`` only).
        from vidcraft.codevideo.worker import compiler as _compiler
        from vidcraft.codevideo.worker import toolchain as _toolchain

        has_styles = bool(_compiler.plan_sources(source)["styles"])
        try:
            sig = inspect.signature(_toolchain.probe_toolchain)
            if "require_tailwind" in sig.parameters:
                _toolchain.probe_toolchain(require_tailwind=has_styles)
            else:
                _toolchain.probe_toolchain()
        except DomainError:
            raise _needs_extra(reasons, probe_build()) from None

    output, path_kind = _resolve_output(
        s,
        source,
        out_path=out_path,
        project_id=project,
        force=force,
    )
    output.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="vidcraft-vcm-build-") as temp_dir:
        staged = Path(temp_dir)
        worker = None
        if controlled:
            files = _stage_controlled(source, staged, reasons, draft=draft)
            worker = files.pop("__worker__")
            assert isinstance(worker, dict)
        else:
            files = _stage(source, staged)
        if retain_source:
            files.update(store_source(source, staged))
        tree_hash, hashes = source_tree_hash(staged)
        if hashes != files:
            raise _policy("staged source tree changed while building", reason="staging_mismatch")
        lock = _write_lock(
            staged, tree_hash=tree_hash, files=files, runtime=manifest.runtime.model_dump(mode="json"),
            manifest_sha256=_sha256_bytes(manifest_bytes),
            compiler=_CONTROLLED_COMPILER if worker is not None else None,
            toolchain=worker["tools"] if worker is not None else None,
            compiled=worker["compiled"] if worker is not None else None,
        )
        build_package(staged, output)
        info = inspect_package(output)

    return {
        "build_id": tree_hash[:16],
        "sha256": info["sha256"],
        "name": output.name,
        "source_tree_hash": tree_hash,
        "file_count": len(info["files"]),
        "manifest": dump_manifest(info["manifest"]),
        "lock": lock,
        "path_kind": path_kind,
    }

# ---------------------------------------------------------------- module lookup

# Bounded process-local cache of validated package inspections. Identity
# includes file size + mtime_ns so any package replacement misses; trust is
# still re-checked by callers on every frame and is never cached here.
_PACKAGE_MATCH_CACHE: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()
_PACKAGE_MATCH_CACHE_MAX = 64
_PACKAGE_MATCH_LOCK = threading.Lock()


def _module_missing(module_id: str, module_hash: str) -> DomainError:
    return err(
        "VCM_MODULE_MISSING",
        f"no .vcm package under .vidcraft/modules matches {module_id!r} "
        f"({module_hash}); build/import the module and pin its hash",
        location={"module_id": module_id, "module_hash": module_hash},
        details={"module_id": module_id, "module_hash": module_hash},
        suggestions=[
            {"action": "codevideo build", "module_id": module_id},
            {"action": "codevideo list"},
        ],
    )


def _package_matches(package: Path, module_id: str, module_hash: str) -> dict | None:
    """Inspect a package and return its info only on an exact id+hash match."""
    cache_key: tuple[Any, ...] | None = None
    try:
        st = package.stat()
        cache_key = (
            str(package.resolve()), st.st_size, st.st_mtime_ns, st.st_ctime_ns,
            int(getattr(st, "st_dev", 0)), int(getattr(st, "st_ino", 0)),
            module_id, module_hash,
        )
        with _PACKAGE_MATCH_LOCK:
            cached = _PACKAGE_MATCH_CACHE.get(cache_key)
            if cached is not None:
                _PACKAGE_MATCH_CACHE.move_to_end(cache_key)
                return cached
    except OSError:
        cache_key = None
    try:
        info = inspect_package(package)
    except Exception:  # noqa: BLE001 - a broken neighbour never hides a good one
        return None
    manifest = info.get("manifest")
    if manifest is None or manifest.id != module_id:
        return None
    if hash_hex(info.get("sha256", "")) != module_hash:
        return None
    if cache_key is not None:
        with _PACKAGE_MATCH_LOCK:
            _PACKAGE_MATCH_CACHE[cache_key] = info
            _PACKAGE_MATCH_CACHE.move_to_end(cache_key)
            while len(_PACKAGE_MATCH_CACHE) > _PACKAGE_MATCH_CACHE_MAX:
                _PACKAGE_MATCH_CACHE.popitem(last=False)
    return info


def locate_module(s: Settings, project: Project, module_id: str,
                  module_hash: str) -> tuple[Path, dict, tempfile.TemporaryDirectory | None]:
    """Find the matching package under ``<project>/.vidcraft/modules``.

    Packages are inspected as-is.  A plain source directory (no TS/JSX, no
    bundler config/build script) is copy-built into a throwaway ``.vcm`` and
    inspected with the same rules.  The returned temporary directory, when not
    ``None``, stays alive until the caller has extracted the built package.
    """
    modules = s.project_dir(project.project_id) / ".vidcraft" / "modules"
    if not modules.is_dir():
        raise _module_missing(module_id, module_hash)

    entries = []
    for entry in sorted(modules.iterdir(), key=lambda item: item.name):
        if entry.name.startswith(".") or entry.is_symlink():
            continue
        if not is_path_allowed(s, entry):
            continue
        entries.append(entry)

    for entry in entries:
        if entry.is_file() and entry.suffix.lower() == ".vcm":
            info = _package_matches(entry, module_id, module_hash)
            if info is not None:
                return entry, info, None

    for entry in entries:
        if not entry.is_dir() or not (entry / "manifest.json").is_file():
            continue
        try:
            if requires_toolchain(entry):
                continue
        except Exception:  # noqa: BLE001 - an unreadable source is just a miss
            continue
        temp = tempfile.TemporaryDirectory(prefix="vidcraft-vcm-render-")
        built = Path(temp.name) / f"{entry.name or 'module'}.vcm"
        try:
            build_package(entry, built)
        except Exception:  # noqa: BLE001 - broken source, keep scanning
            temp.cleanup()
            continue
        info = _package_matches(built, module_id, module_hash)
        if info is not None:
            return built, info, temp
        temp.cleanup()

    raise _module_missing(module_id, module_hash)


def has_local_vcm_module(s: Settings, project: Project,
                         module_id: str, module_hash: str) -> bool:
    """Return True when a matching ``.vcm`` package or source dir is present."""
    temp: tempfile.TemporaryDirectory | None = None
    try:
        _, _, temp = locate_module(s, project, module_id, module_hash)
        return True
    except DomainError:
        return False
    finally:
        if temp is not None:
            temp.cleanup()

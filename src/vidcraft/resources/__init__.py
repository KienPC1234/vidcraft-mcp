"""Packaged default resources (formats + effects).

These YAML files are bundled inside the wheel so an installed copy works
from any CWD. User override packs live in the config directory and are
layered on top by callers — this package only exposes the built-in defaults.
"""

from __future__ import annotations

import hashlib
import tempfile
import time
from importlib import resources
from pathlib import Path


def _cache_dir() -> Path:
    """Persistent per-version directory for zip-backed resource copies.

    ``importlib.resources.as_file`` extracts zip-backed resources into a
    temporary directory that is deleted when its context manager exits, so a
    path materialised that way dangles as soon as this function returns. The
    cache directory below is never deleted on return: entries are keyed by
    content hash, so extraction is deterministic across calls and processes.
    """
    import os

    try:
        from vidcraft import __version__ as _version
    except Exception:  # noqa: BLE001
        _version = "unknown"
    safe = "".join(
        char if (char.isalnum() or char in ("-", ".", "_")) else "_"
        for char in str(_version)
    ).strip("._-") or "unknown"
    cache = Path(tempfile.gettempdir()) / f"vidcraft-resources-{safe}"
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(cache, 0o700)  # private: model/resource cache is per-user
    except OSError:
        pass
    return cache


def _extract_to_cache(ref: object, name: str) -> Path | None:
    """Materialise a zip-backed traversable into the persistent cache.

    Writes through the shared atomic publisher so a concurrent
    reader never observes a partial model/resource (the old direct
    ``write_bytes`` could publish half a file), and creates nested
    directories so ``models/<pack>/<file>`` resources extract correctly from
    zip wheels.
    """
    from vidcraft.storage.atomic import write_bytes

    read_bytes = getattr(ref, "read_bytes", None)
    if not callable(read_bytes):
        return None
    try:
        data = read_bytes()
    except (OSError, ValueError):
        return None
    if not isinstance(data, bytes) or not data:
        return None
    digest = hashlib.sha256(data).hexdigest()[:16]
    target = _cache_dir() / f"{digest}-{name}"
    # Concurrent extractors (threads/processes) may race to publish the same
    # content-addressed target. On Windows a reader opening the target while
    # another thread replaces it can transiently fail with a sharing error;
    # retry and accept the final file once its bytes match.
    for attempt in range(20):
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            # Never write through a pre-existing symlink planted in the cache
            # path (the directory name is derived from a public content hash).
            if target.parent.is_symlink() or target.is_symlink():
                return None
            if target.is_file() and target.read_bytes() == data:
                return target
            write_bytes(target, data, durable=False)
            if target.is_file() and target.read_bytes() == data:
                return target
        except OSError:
            if attempt == 19:
                return None
            time.sleep(min(0.005 * (attempt + 1), 0.1))
    return None


def packaged_yaml(name: str) -> Path | None:
    """Return the packaged ``resources/<name>`` path when available."""
    return _packaged(name)


def packaged_model(relative: str) -> Path | None:
    """Return a packaged model/resource at ``models/<relative>`` when present.

    Only safe relative paths (no absolute parts, no ``..``) are accepted.
    The same extraction rules as :func:`packaged_yaml` apply, so a wheel
    install works from any CWD.
    """
    if not isinstance(relative, str) or not relative:
        return None
    parts = [p for p in relative.replace("\\", "/").split("/") if p]
    if not parts or any(p in (".", "..") or ":" in p for p in parts):
        return None
    return _packaged("/".join(("models", *parts)))


def _packaged(name: str) -> Path | None:
    """Resolve ``resources/<name>`` (see :func:`packaged_yaml`).

    Unpacked installs return the real filesystem path directly. Zip-backed
    imports (installed wheels/zipapps) extract the resource bytes into a
    persistent per-version cache directory so the returned path stays valid
    after return. Returns ``None`` when the resource does not exist.
    """
    if (
        not isinstance(name, str)
        or not name
        or name in (".", "..")
    ):
        return None
    parts = [p for p in name.replace("\\", "/").split("/") if p]
    if not parts or any(p in (".", "..") or ":" in p for p in parts):
        return None
    try:
        ref = resources.files(__package__).joinpath(*parts)
    except (TypeError, ValueError):
        ref = None
    if ref is not None:
        try:
            found = ref.is_file()
        except (OSError, ValueError):
            found = False
        if found:
            if isinstance(ref, Path):
                # Unpacked install (pip wheel, editable checkout): a real
                # filesystem path, still valid after this function returns.
                return ref
            fspath = getattr(ref, "__fspath__", None)
            try:
                candidate = Path(fspath()) if callable(fspath) else None
            except TypeError:
                candidate = None
            if candidate is not None and candidate.is_file():
                return candidate
            # Zip-backed import: never hand out a path materialised inside a
            # closing ``as_file`` context (its temp dir is deleted on exit).
            cached = _extract_to_cache(ref, name)
            if cached is not None:
                return cached
    # Canonical resources live only under ``vidcraft/resources`` (also packaged
    # in the wheel). The old presets/ mirror was removed to eliminate drift.
    return None


def load_yaml_resource(name: str, *, many: bool = False):
    """Canonical YAML resource loader (``src/vidcraft/resources/`` is the only copy).

    Installed wheels and editable checkouts read the same packaged bytes, so
    there is no second mirror to drift out of sync.
    """
    import yaml

    path = packaged_yaml(name)
    if path is None or not path.is_file():
        return [] if many else {}
    text = path.read_text(encoding="utf-8")
    if many:
        return [doc for doc in yaml.safe_load_all(text) if doc]
    docs = list(yaml.safe_load_all(text))
    return docs[0] if docs else {}

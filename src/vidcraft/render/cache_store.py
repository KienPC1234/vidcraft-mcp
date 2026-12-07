"""Content-addressed segment cache store (master plan v3.6 §28, §41).

Layout
------
``CacheStore(root)`` owns a directory laid out as::

    <root>/<key[:2]>/<key[2:]>/meta.json
    <root>/<key[:2]>/<key[2:]>/<relative file>...

``key`` is the 64-character lowercase SHA-256 hex digest produced by
:mod:`vidcraft.render.cache_keys`.  The two-level fanout keeps any single
directory small; the key itself is the content address, so a cache hit is
decided by the key, not by a timestamp or a host path.

Guarantees
----------
* **Lazy root.**  ``__init__`` stores the path only.  Reads never create it;
  the first successful :meth:`CacheStore.put` does.
* **No traversal.**  Keys must match ``[0-9a-f]{64}`` and file names are
  validated as relative POSIX paths before the store touches the filesystem.
  No leading ``/``, no backslash, no ``..``/``.`` component, no drive prefix,
  no empty component and no reserved ``meta.json``.
* **Atomic publish.**  A payload is written into a temporary directory on the
  same filesystem and then renamed with :func:`os.replace`.  An existing key
  directory is moved aside and replaced only after the new tree is complete,
  so readers see either the old or the new entry.  A failed put leaves neither
  a partial key directory nor a temporary directory behind.
* **Idempotent overwrite.**  The directory name *is* the content address.  A
  repeated ``put`` with the same key is an idempotent overwrite: it publishes
  the same bytes under the same address.  Different content must use a
  different key; the store does not merge files from two payloads.
* **No host state in metadata.**  ``meta.json`` contains ``key``, per-file
  sizes and checksums, ``total_bytes`` and caller metadata.  Absolute paths, timestamp
  inputs and secret-looking fields are rejected; no host path is stored or
  returned by :meth:`CacheStore.stats` / :meth:`CacheStore.gc`.
* **GC is conservative.**  Only whole key directories are removed, oldest
  directory mtime first, never a key listed in ``keep``.  Directory names that
  are not a valid fanout/key pair are skipped, and symlinks are never followed
  out of ``root``.

This module is storage only: it does not render, schedule jobs, or decide
which segments are worth keeping.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from vidcraft.domain.errors import DomainError, err
from vidcraft.storage.locks import file_lock

_KEY_RE = re.compile(r"^[0-9a-f]{64}$")
_FANOUT_RE = re.compile(r"^[0-9a-f]{2}$")
_REST_RE = re.compile(r"^[0-9a-f]{62}$")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")

META_NAME = "meta.json"

#: Metadata field names that would put credentials into a cache artifact.
_SECRET_FIELDS = frozenset({
    "access_key",
    "access_token",
    "api_key",
    "apikey",
    "authorization",
    "credential",
    "credentials",
    "password",
    "passwd",
    "private_key",
    "refresh_token",
    "secret",
    "secrets",
    "session_key",
    "token",
})


def _schema(message: str, location: dict[str, Any] | None = None,
            hint: str = "") -> Exception:
    suggestions = [{"hint": hint}] if hint else []
    return err("SCHEMA", message, location=location or {},
               suggestions=suggestions)


def _validate_key(key: str) -> str:
    if not isinstance(key, str) or _KEY_RE.fullmatch(key) is None:
        shown = key[:80] if isinstance(key, str) else type(key).__name__
        raise _schema(
            "cache key must be exactly 64 lowercase hex characters",
            {"key": shown},
            "use the sha256 hexdigest returned by cache_keys (never a path or id)",
        )
    return key


def _validate_file_name(name: str) -> str:
    if not isinstance(name, str) or name == "":
        raise _schema("cache file name must be a non-empty relative path",
                      {"file": name if isinstance(name, str) else type(name).__name__},
                      "use a relative POSIX path such as 'frames/0001.png'")
    if "\\" in name:
        raise _schema("cache file name must not contain a backslash",
                      {"file": name},
                      "use '/' separators on every platform")
    if "\x00" in name:
        raise _schema("cache file name must not contain NUL",
                      {"file": name[:80]}, "use a normal relative path")
    if name.startswith("/") or PurePosixPath(name).is_absolute():
        raise _schema("cache file name must be relative",
                      {"file": name}, "drop the leading '/'")
    if _DRIVE_RE.match(name) or PureWindowsPath(name).drive:
        raise _schema("cache file name must not have a drive prefix",
                      {"file": name}, "use a relative path without 'C:'")
    parts = name.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise _schema("cache file name has an empty, '.' or '..' component",
                      {"file": name},
                      "use normalized relative paths without traversal")
    if PurePosixPath(name).parts != tuple(parts):
        raise _schema("cache file name is not a normalized POSIX path",
                      {"file": name}, "use a relative POSIX path")
    if parts[-1].casefold() == META_NAME:
        raise _schema(f"'{META_NAME}' is reserved for cache metadata",
                      {"file": name},
                      "rename the payload file; the store writes meta.json")
    return name


def _validate_files(files: Mapping[str, bytes]) -> dict[str, bytes]:
    if not isinstance(files, Mapping):
        raise _schema("cache files must be a mapping of relative path -> bytes",
                      {"type": type(files).__name__},
                      "pass {'frames/0001.png': b'...'} style data")
    validated: dict[str, bytes] = {}
    for name, data in files.items():
        _validate_file_name(name)
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise _schema("cache file content must be bytes",
                          {"file": name, "type": type(data).__name__},
                          "serialize the artifact to bytes before caching")
        validated[name] = bytes(data)
    return validated


def _looks_absolute_path(value: str) -> bool:
    if not value:
        return False
    if value.startswith("\\\\"):
        return True
    if _DRIVE_RE.match(value):
        return True
    try:
        return PurePosixPath(value).is_absolute() or PureWindowsPath(value).is_absolute()
    except (OSError, ValueError):
        return False


def _check_meta_value(value: Any, path: str) -> None:
    if isinstance(value, Mapping):
        for key, child in value.items():
            if not isinstance(key, str):
                raise _schema("cache metadata keys must be strings",
                              {"meta": path}, "use string keys")
            normalized = key.strip().lower().replace("-", "_")
            if normalized in _SECRET_FIELDS:
                raise _schema("cache metadata must not contain secrets",
                              {"meta": f"{path}.{key}"},
                              "keys never belong in a rebuildable artifact")
            _check_meta_value(child, f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            _check_meta_value(child, f"{path}[{index}]")
    elif isinstance(value, str):
        if _looks_absolute_path(value):
            raise _schema("cache metadata must not contain absolute paths",
                          {"meta": path},
                          "store portable ids or relative names, never host paths")
    elif value is None or isinstance(value, (bool, int, float)):
        return
    else:
        raise _schema("cache metadata must be JSON-serializable",
                      {"meta": path, "type": type(value).__name__},
                      "use null, bool, number, string, list or object")


def _validate_meta(meta: Mapping[str, Any] | None) -> dict[str, Any]:
    if meta is None:
        return {}
    if not isinstance(meta, Mapping):
        raise _schema("cache metadata must be a mapping",
                      {"type": type(meta).__name__}, "pass a JSON object or None")
    _check_meta_value(meta, "meta")
    try:
        json.dumps(dict(meta), sort_keys=True, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise _schema("cache metadata is not valid JSON",
                      {"meta": "meta"}, "remove NaN/Infinity or custom objects") from exc
    return dict(meta)


def _is_real_dir(path: Path) -> bool:
    try:
        return path.is_dir() and not path.is_symlink()
    except OSError:
        return False


def _dir_size(path: Path) -> int:
    """Size of regular files below ``path``; symlinks are never followed."""
    total = 0
    for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
        dirnames[:] = [
            name for name in dirnames
            if not Path(dirpath, name).is_symlink()
        ]
        for name in filenames:
            try:
                info = Path(dirpath, name).lstat()
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
    return total


class CacheStore:
    """A filesystem-backed, content-addressed cache root.

    ``root`` is typically ``Settings().shared_cache_dir / "render"``.  The
    directory is created on the first successful :meth:`put`; read methods on
    a missing root report a miss or zeroes rather than creating anything.
    """

    def __init__(self, root: str | Path):
        if not isinstance(root, (str, Path)) or str(root).strip() == "":
            raise _schema("cache root must be a non-empty path",
                          {"type": type(root).__name__},
                          "pass Settings().shared_cache_dir / 'render'")
        self.root = Path(root)

    # ---------------------------------------------------------------- keys
    def key_path(self, key: str) -> Path:
        """Return ``root/<key[:2]>/<key[2:]>``; no I/O, no directory created."""
        validated = _validate_key(key)
        return self.root / validated[:2] / validated[2:]

    # -------------------------------------------------------------- writes
    def _ensure_root(self) -> Path:
        try:
            self.root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise _schema("cache root could not be created",
                          {"root_type": type(self.root).__name__},
                          "point CacheStore at a writable directory") from exc
        if not self.root.is_dir():
            raise _schema("cache root exists but is not a directory",
                          {}, "use a directory path for the cache root")
        return self.root

    def put(self, key: str, files: Mapping[str, bytes],
            meta: Mapping[str, Any] | None = None) -> Path:
        """Atomically publish ``files`` under ``key`` and return the directory.

        All file names and the key are validated before the filesystem is
        touched, so a rejected payload leaves no partial key directory.  The
        destination name is derived from the key, so publishing it again is an
        idempotent overwrite of the same content address (see the module
        docstring).  A complete temporary tree replaces any previous tree at
        that address.
        """
        validated_key = _validate_key(key)
        payload = _validate_files(files)
        caller_meta = _validate_meta(meta)
        root = self._ensure_root()
        destination = self.key_path(validated_key)

        temp_dir = Path(tempfile.mkdtemp(
            prefix=f".tmp-{validated_key[:8]}-", dir=root,
        ))
        try:
            sizes: dict[str, int] = {}
            for name, data in payload.items():
                target = temp_dir.joinpath(*PurePosixPath(name).parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                sizes[name] = len(data)

            document: dict[str, Any] = dict(caller_meta)
            document.update({
                "key": validated_key,
                "files": sizes,
                "sha256": {name: hashlib.sha256(data).hexdigest() for name, data in payload.items()},
                "total_bytes": sum(sizes.values()),
            })
            meta_path = temp_dir / META_NAME
            with meta_path.open("w", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(
                    document,
                    sort_keys=True,
                    indent=2,
                    ensure_ascii=False,
                    allow_nan=False,
                ))
                handle.write("\n")

            with file_lock(root / ".publish.lock"):
                destination.parent.mkdir(parents=True, exist_ok=True)
                if destination.parent.resolve() != root.resolve() / validated_key[:2]:
                    raise OSError("cache fanout resolves outside its expected path")
                self._publish(temp_dir, destination)
            return destination
        except OSError as exc:
            raise _schema("cache write failed",
                          {"key": validated_key},
                          "check free space and cache-root permissions") from exc
        finally:
            if temp_dir.exists() or temp_dir.is_symlink():
                shutil.rmtree(temp_dir, ignore_errors=True)

    def _publish(self, temp_dir: Path, destination: Path) -> None:
        """Move a complete temp tree into place, preserving the old tree on failure."""
        if destination.resolve() != destination.parent.resolve() / destination.name:
            raise OSError("cache target resolves outside its expected path")
        if destination.is_symlink() or (destination.exists()
                                        and not destination.is_dir()):
            destination.unlink()
            os.replace(temp_dir, destination)
            return
        if not destination.exists():
            os.replace(temp_dir, destination)
            return

        # The destination name is the content address, so this is the same key.
        # Rename the old tree aside first; if the second rename fails, restore.
        backup = Path(tempfile.mkdtemp(prefix=".old-", dir=self.root))
        backup.rmdir()
        os.replace(destination, backup)
        try:
            os.replace(temp_dir, destination)
        except OSError:
            try:
                os.replace(backup, destination)
            except OSError:
                pass
            raise
        shutil.rmtree(backup, ignore_errors=True)

    # --------------------------------------------------------------- reads
    def _read_meta(self, directory: Path) -> dict[str, Any] | None:
        meta_path = directory / META_NAME
        try:
            if meta_path.is_symlink():
                return None
            raw = meta_path.read_text(encoding="utf-8")
            document = json.loads(raw)
        except (OSError, ValueError, UnicodeError):
            return None
        return document if isinstance(document, dict) else None

    def get(self, key: str) -> Path | None:
        """Return a complete, validated entry or treat it as a cache miss."""
        validated = _validate_key(key)
        directory = self.key_path(validated)
        try:
            expected = self.root.resolve() / validated[:2] / validated[2:]
            if not _is_real_dir(directory) or directory.resolve() != expected:
                return None
            document = self._read_meta(directory)
            if document is None or document.get("key") != validated:
                return None
            sizes, digests = document.get("files"), document.get("sha256")
            if not isinstance(sizes, dict) or (
                digests is not None and (not isinstance(digests, dict) or digests.keys() != sizes.keys())
            ):
                return None
            for name, size in sizes.items():
                relative = PurePosixPath(_validate_file_name(name))
                path = directory.joinpath(*relative.parts)
                if path.resolve() != expected.joinpath(*relative.parts):
                    return None
                info = path.lstat()
                if type(size) is not int or not stat.S_ISREG(info.st_mode) or info.st_size != size:
                    return None
                if digests is not None:
                    with path.open("rb") as handle:
                        if hashlib.file_digest(handle, "sha256").hexdigest() != digests[name]:
                            return None
            if sum(sizes.values()) != document.get("total_bytes"):
                return None
        except (OSError, RuntimeError, ValueError, DomainError):
            return None
        return directory

    def has(self, key: str) -> bool:
        return self.get(key) is not None

    def _scan(self) -> list[tuple[str, Path, int, float]]:
        """List ``(key, path, on-disk bytes, mtime)`` for well-named key dirs."""
        root = self.root
        if not root.exists() or not root.is_dir():
            return []
        try:
            fanout = list(os.scandir(root))
        except OSError:
            return []
        found: list[tuple[str, Path, int, float]] = []
        for fan in fanout:
            try:
                if fan.is_symlink() or not fan.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if _FANOUT_RE.fullmatch(fan.name) is None:
                continue
            try:
                children = list(os.scandir(fan.path))
            except OSError:
                continue
            for child in children:
                try:
                    if child.is_symlink() or not child.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                if _REST_RE.fullmatch(child.name) is None:
                    continue
                path = Path(child.path)
                try:
                    mtime = path.stat().st_mtime
                except OSError:
                    continue
                found.append((fan.name + child.name, path, _dir_size(path), mtime))
        return found

    def _meta_size(self, key: str, directory: Path, fallback: int) -> int:
        document = self._read_meta(directory)
        if document is None or document.get("key") != key:
            return fallback
        value = document.get("total_bytes")
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return fallback
        return value

    def stats(self) -> dict[str, int]:
        """Return entry/byte counts only; never a host path."""
        entries = 0
        total = 0
        for key, path, actual, _ in self._scan():
            document = self._read_meta(path)
            if document is None or document.get("key") != key:
                continue
            entries += 1
            total += self._meta_size(key, path, actual)
        return {"entries": entries, "total_bytes": total}

    # ------------------------------------------------------------------ gc
    def gc(self, max_bytes: int, *, keep: Iterable[str] = ()) -> dict[str, Any]:
        """Delete least-recently-used key directories until within ``max_bytes``.

        ``max_bytes`` counts stored payload bytes, as reported by each entry's
        ``total_bytes`` (or the actual size for a directory that lacks valid
        metadata).  Keys in ``keep`` are never removed even when over budget.
        Directory names that are not a valid key layout are left untouched.
        """
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 0:
            raise _schema("max_bytes must be a non-negative integer",
                          {"max_bytes": max_bytes},
                          "pass the cache budget in bytes")
        keep_keys = {_validate_key(key) for key in keep}

        records: list[tuple[str, Path, int, float]] = []
        for key, path, actual, mtime in self._scan():
            records.append((key, path, self._meta_size(key, path, actual), mtime))

        total = sum(size for _, _, size, _ in records)
        removed: set[str] = set()
        freed = 0
        for key, path, size, _ in sorted(records, key=lambda row: (row[3], row[0])):
            if total <= max_bytes:
                break
            if key in keep_keys or key in removed:
                continue
            if path.is_symlink() or not path.is_dir():
                continue
            try:
                shutil.rmtree(path)
            except OSError:
                continue
            removed.add(key)
            total -= size
            freed += size

        kept = sorted(key for key, _, _, _ in records if key not in removed)
        return {
            "freed_bytes": freed,
            "removed": sorted(removed),
            "kept": kept,
            "total_bytes": total,
        }

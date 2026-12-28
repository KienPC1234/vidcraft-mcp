"""Strict `.vcm` ZIP reader/writer (plan v3.6 §2.1, §2.5, §30).

A ``.vcm`` is a ZIP containing ``manifest.json`` at the root plus resource
files.  Reading is the trusted boundary for a format that later becomes
executable JavaScript, so everything is checked *before* extraction:

* entry count / total uncompressed / single-file / compression-ratio limits,
* path length and canonical relative POSIX names (no absolute paths, ``..``,
  backslashes, drive prefixes or UNC names),
* control characters (including NUL), Windows-unsafe components (trailing
  spaces/periods, leading/trailing whitespace, reserved device names such as
  ``CON``/``NUL``/``COM1``) and case-insensitive path collisions,
* symlink / hardlink / device entries, encrypted entries and nested archives,
* an extension allow-list; dotfiles and dot-directories are rejected, and
  extensionless files (including ``LICENSE``) are rejected — ship
  ``licenses/THIRD_PARTY_NOTICES.txt`` instead,
* ``manifest.json`` at the archive root, validated by
  :func:`vidcraft.codevideo.manifest.parse_manifest`.

Error-code policy
-----------------
Package-level structural/security/limit failures raise ``POLICY``.  Manifest
*content* failures propagate ``VCM_SCHEMA_INVALID`` from the manifest parser.
For limit failures ``details["entry"]`` names the offending entry and
``details["limit"]`` is ``{"name": ..., "value": ...}``.

``build_package`` writes a deterministic ZIP (sorted paths, fixed
``2020-01-01T00:00:00`` timestamps, ``ZIP_DEFLATED``).  ``node_modules`` and
``.git`` directories are excluded everywhere; build output directories such as
``dist/`` are included.  ``inspect_package`` reports relative POSIX paths only
and never a host-absolute path.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import unicodedata
import zipfile
import zlib
from pathlib import Path, PurePosixPath
from typing import Any

from vidcraft.domain.errors import DomainError, err

from .manifest import CompositionManifest, parse_manifest

MAX_ENTRIES = 4096
MAX_TOTAL_UNCOMPRESSED = 512 * 1024 * 1024
MAX_FILE = 128 * 1024 * 1024
MAX_RATIO = 200
MAX_MANIFEST = 1024 * 1024
MAX_PATH = 180
AUTHORING_PREFIX = "vidcraft-authoring-v1"
AUTHORING_MARKER = f"{AUTHORING_PREFIX}/format.json"
AUTHORING_MANIFEST = f"{AUTHORING_PREFIX}/manifest.json.txt"
AUTHORING_FORMAT = b'{"format":"vidcraft.editable-source","version":1}\n'

ALLOWED_EXTENSIONS = frozenset(
    {
        ".html",
        ".htm",
        ".js",
        ".mjs",
        ".cjs",
        ".css",
        ".json",
        ".svg",
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".gif",
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
        ".gltf",
        ".glb",
        ".bin",
        ".wav",
        ".mp3",
        ".ogg",
        ".md",
        ".txt",
        ".csv",
        ".yaml",
        ".yml",
    }
)

_NESTED_ARCHIVE_EXTENSIONS = frozenset({".zip", ".vcm"})
_DRIVE_PREFIX = re.compile(r"^[A-Za-z]:")
_EXCLUDED_DIRS = frozenset({"node_modules", ".git"})
_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{index}" for index in range(1, 10)}
    | {f"LPT{index}" for index in range(1, 10)}
)
_CHUNK = 1024 * 1024

_DEFAULT_LIMITS: dict[str, int] = {
    "max_entries": MAX_ENTRIES,
    "max_total_uncompressed": MAX_TOTAL_UNCOMPRESSED,
    "max_file": MAX_FILE,
    "max_ratio": MAX_RATIO,
    "max_manifest": MAX_MANIFEST,
    "max_path": MAX_PATH,
}


def _normalize_limits(limits: dict[str, int] | None) -> dict[str, int]:
    values = dict(_DEFAULT_LIMITS)
    if not limits:
        return values
    for raw_key, raw_value in limits.items():
        key = str(raw_key).lower()
        if key not in values:
            raise err(
                "POLICY",
                f"unknown .vcm package limit {raw_key!r}",
                details={"limit_name": str(raw_key), "supported": sorted(values)},
                suggestions=[{"action": "use_supported_limit", "keys": sorted(values)}],
            )
        if isinstance(raw_value, bool) or not isinstance(raw_value, int) or raw_value < 0:
            raise err(
                "POLICY",
                f"package limit {key!r} must be a non-negative integer",
                details={"limit_name": key, "value": repr(raw_value)},
                suggestions=[{"action": "use_non_negative_limit", "key": key}],
            )
        values[key] = raw_value
    return values


def _policy(
    message: str,
    *,
    source_file: str,
    entry: str | None = None,
    limit_name: str | None = None,
    limit_value: int | None = None,
    **details: Any,
) -> DomainError:
    payload: dict[str, Any] = {"source_file": source_file}
    if entry is not None:
        payload["entry"] = entry
    if limit_name is not None:
        payload["limit"] = {"name": limit_name, "value": limit_value}
    payload.update(details)
    location: dict[str, Any] = {"source_file": source_file}
    if entry is not None:
        location["entry"] = entry
    return err(
        "POLICY",
        message,
        location=location,
        details=payload,
        suggestions=[{"action": "repack_vcm", "reason": message}],
    )


def _validate_entry_name(
    name: str,
    *,
    max_path: int,
    is_dir: bool,
    source_file: str,
) -> None:
    raw = name[:-1] if is_dir and name.endswith("/") else name
    if not raw:
        raise _policy(
            "empty .vcm entry name",
            source_file=source_file,
            entry=name,
        )
    if any(ord(char) < 32 or ord(char) == 0x7F for char in name):
        raise _policy(
            "entry path must not contain control characters",
            source_file=source_file,
            entry=name,
        )
    if len(name) > max_path:
        raise _policy(
            f"entry path exceeds {max_path} characters",
            source_file=source_file,
            entry=name,
            limit_name="max_path",
            limit_value=max_path,
        )
    if "\\" in name:
        raise _policy(
            "entry path must use POSIX '/' separators, not backslashes",
            source_file=source_file,
            entry=name,
        )
    if _DRIVE_PREFIX.match(name) or ":" in name:
        raise _policy(
            "entry path must not contain a drive prefix or ':'",
            source_file=source_file,
            entry=name,
        )
    if name.startswith("/"):
        raise _policy(
            "entry path must be relative, not absolute or UNC",
            source_file=source_file,
            entry=name,
        )
    parts = raw.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise _policy(
            "entry path must not contain empty, '.' or '..' components",
            source_file=source_file,
            entry=name,
        )
    if any(part.startswith(".") for part in parts):
        raise _policy(
            "dotfiles and dot-directories are not allowed in .vcm packages",
            source_file=source_file,
            entry=name,
        )
    for part in parts:
        if part != part.strip():
            raise _policy(
                "entry path components must not have leading/trailing whitespace",
                source_file=source_file,
                entry=name,
            )
        if part.endswith("."):
            raise _policy(
                "entry path components must not end with a period",
                source_file=source_file,
                entry=name,
            )
        if part.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
            raise _policy(
                "entry path uses a Windows reserved device name",
                source_file=source_file,
                entry=name,
            )


def _validate_extension(name: str, *, source_file: str) -> None:
    suffix = PurePosixPath(name).suffix.lower()
    if suffix in _NESTED_ARCHIVE_EXTENSIONS:
        raise _policy(
            "nested archives are not allowed in .vcm packages",
            source_file=source_file,
            entry=name,
        )
    if not suffix or suffix not in ALLOWED_EXTENSIONS:
        raise _policy(
            "file type is not on the .vcm allow-list",
            source_file=source_file,
            entry=name,
            allowed=sorted(ALLOWED_EXTENSIONS),
        )


def _canonical_entry(raw: str) -> str:
    """Canonical form for duplicate/collision tracking (not for reporting).

    Backslashes become ``/`` (Windows separators must not smuggle a second
    name for the same path), then NFC + casefold so ``A.js``/``a.js`` and
    canonically-equivalent Unicode names collide portably. Reporting still
    uses the raw ``info.filename`` so error envelopes are stable.
    """
    return unicodedata.normalize("NFC", raw.replace("\\", "/").casefold())


def _entry_mode(info: zipfile.ZipInfo) -> int:
    return (info.external_attr >> 16) & 0xFFFF


def _inspect_zip(
    archive: zipfile.ZipFile,
    limits: dict[str, int],
    source_file: str,
) -> tuple[CompositionManifest, list[str], int]:
    seen: set[str] = set()
    seen_folded: set[str] = set()
    files: list[str] = []
    total_bytes = 0
    entry_count = 0
    manifest_info: zipfile.ZipInfo | None = None
    nested_manifest = False

    for info in archive.infolist():
        name = info.filename
        # Exact-byte duplicates are always rejected with the raw name.
        if name in seen:
            raise _policy(
                "duplicate entry name in .vcm archive",
                source_file=source_file,
                entry=name,
            )
        seen.add(name)
        # Canonical collision: backslash-normalized, NFC, casefolded. Catches
        # A.js/a.js and Unicode equivalents portably; reports the raw name.
        folded = _canonical_entry(name)
        if folded in seen_folded:
            raise _policy(
                "entry names collide case-insensitively",
                source_file=source_file,
                entry=name,
            )
        seen_folded.add(folded)
        entry_count += 1
        if entry_count > limits["max_entries"]:
            raise _policy(
                f"archive exceeds {limits['max_entries']} entries",
                source_file=source_file,
                entry=name,
                limit_name="max_entries",
                limit_value=limits["max_entries"],
            )

        is_dir = info.is_dir() or name.endswith("/")
        mode = _entry_mode(info)
        file_type = stat.S_IFMT(mode)
        if file_type:
            if stat.S_ISLNK(mode):
                raise _policy(
                    "symlinks are not allowed in .vcm packages",
                    source_file=source_file,
                    entry=name,
                )
            if stat.S_ISDIR(mode):
                is_dir = True
            elif not stat.S_ISREG(mode):
                raise _policy(
                    "only regular files and directories are allowed in .vcm packages",
                    source_file=source_file,
                    entry=name,
                )

        _validate_entry_name(
            name,
            max_path=limits["max_path"],
            is_dir=is_dir,
            source_file=source_file,
        )
        if bool(info.flag_bits & 0x1):
            raise _policy(
                "encrypted .vcm entries are not allowed",
                source_file=source_file,
                entry=name,
            )
        if is_dir:
            if name == "manifest.json/":
                nested_manifest = True
            continue

        _validate_extension(name, source_file=source_file)

        size = info.file_size
        compressed = info.compress_size
        if size > limits["max_file"]:
            raise _policy(
                f"entry exceeds the {limits['max_file']} byte single-file limit",
                source_file=source_file,
                entry=name,
                limit_name="max_file",
                limit_value=limits["max_file"],
            )
        total_bytes += size
        if total_bytes > limits["max_total_uncompressed"]:
            raise _policy(
                "archive exceeds the total uncompressed size limit",
                source_file=source_file,
                entry=name,
                limit_name="max_total_uncompressed",
                limit_value=limits["max_total_uncompressed"],
            )
        if size:
            ratio = float("inf") if compressed == 0 else size / compressed
            if ratio > limits["max_ratio"]:
                raise _policy(
                    f"entry compression ratio exceeds {limits['max_ratio']}:1",
                    source_file=source_file,
                    entry=name,
                    limit_name="max_ratio",
                    limit_value=limits["max_ratio"],
                    ratio=ratio,
                )
        if name == "manifest.json":
            manifest_info = info
        elif PurePosixPath(name).name == "manifest.json":
            nested_manifest = True
        files.append(name)

    if manifest_info is None:
        if nested_manifest:
            message = "manifest.json must be at the .vcm archive root, not a subdirectory"
        else:
            message = "manifest.json is missing from the .vcm archive root"
        raise _policy(message, source_file=source_file)

    if manifest_info.file_size > limits["max_manifest"]:
        raise _policy(
            "manifest.json exceeds the manifest size limit",
            source_file=source_file,
            entry="manifest.json",
            limit_name="max_manifest",
            limit_value=limits["max_manifest"],
        )
    try:
        manifest_bytes = archive.read(manifest_info)
    except (zipfile.BadZipFile, RuntimeError, OSError, zlib.error) as exc:
        raise _policy(
            "manifest.json could not be read from the archive",
            source_file=source_file,
            entry="manifest.json",
            reason=str(exc),
        ) from None

    manifest = parse_manifest(manifest_bytes, source_file="manifest.json")
    available = set(files)
    if _has_authoring_source(archive):
        if archive.getinfo(AUTHORING_MANIFEST).file_size > limits["max_manifest"]:
            raise _policy("editable manifest exceeds the manifest size limit", source_file=source_file,
                          entry=AUTHORING_MANIFEST, limit_name="max_manifest", limit_value=limits["max_manifest"])
        for name in files:
            if _canonical_entry(name).startswith(f"{AUTHORING_PREFIX}/"):
                if not name.startswith(f"{AUTHORING_PREFIX}/") or (
                    _canonical_entry(name) == AUTHORING_MANIFEST and name != AUTHORING_MANIFEST
                ):
                    raise _policy("editable source namespace must use its canonical spelling",
                                  source_file=source_file, entry=name)
                available.remove(name)
    referenced = [manifest.runtime.entry]
    referenced.extend(entrypoint.entry for entrypoint in manifest.entrypoints)
    if manifest.design_tokens is not None:
        referenced.append(manifest.design_tokens)
    missing: list[str] = []
    for path in referenced:
        if path not in available and path not in missing:
            missing.append(path)
    if missing:
        raise err(
            "VCM_SCHEMA_INVALID",
            f"manifest.json references missing package file(s): {', '.join(missing)}",
            location={"source_file": "manifest.json"},
            details={"missing": missing},
            suggestions=[
                {"action": "add_package_file", "paths": missing},
                {"action": "fix_manifest", "path": "manifest.json"},
            ],
        )
    return manifest, sorted(files), total_bytes


def _has_authoring_source(archive: zipfile.ZipFile) -> bool:
    try:
        marker = archive.getinfo(AUTHORING_MARKER)
        archive.getinfo(AUTHORING_MANIFEST)
    except KeyError:
        return False
    if marker.file_size != len(AUTHORING_FORMAT):
        return False
    try:
        return archive.read(marker) == AUTHORING_FORMAT
    except (zipfile.BadZipFile, RuntimeError, OSError, zlib.error):
        raise err("POLICY", "Editable source format marker could not be read") from None


def _open_archive(path: Path) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise _policy(
            "not a readable .vcm ZIP archive",
            source_file=path.name,
            reason=str(exc),
        ) from None


def _sha256_file(path: Path, chunk_size: int = _CHUNK) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def copy_verified_package(package: Path, target: Path, expected_sha: str) -> None:
    """Snapshot previously inspected bytes for extraction, with a size bound."""
    digest = hashlib.sha256()
    total = 0
    try:
        with package.open("rb") as source, target.open("xb") as output:
            for chunk in iter(lambda: source.read(_CHUNK), b""):
                total += len(chunk)
                if total > MAX_TOTAL_UNCOMPRESSED + 8 * 1024 * 1024:
                    raise err("POLICY", "VCM archive exceeds the verified-copy size limit")
                digest.update(chunk)
                output.write(chunk)
    except OSError:
        raise err("VCM_MODULE_MISSING", "VCM package could not be snapshotted for extraction",
                  location={"sha256": expected_sha}) from None
    actual = digest.hexdigest()
    if actual != expected_sha:
        target.unlink(missing_ok=True)
        raise err(
            "VCM_UNTRUSTED", "VCM package checksum changed after inspection",
            location={"expected_sha256": expected_sha, "actual_sha256": actual},
            details={"expected_sha256": expected_sha, "actual_sha256": actual,
                     "reason": "package_changed_after_inspection"},
            suggestions=[{"action": "codevideo", "params": {"action": "validate"}}],
        )


def inspect_package(path: str | Path, *, limits: dict[str, int] | None = None) -> dict[str, Any]:
    """Validate a ``.vcm`` archive and return a summary without extracting it."""
    package_path = Path(path)
    limit_values = _normalize_limits(limits)
    with _open_archive(package_path) as archive:
        manifest, files, total_bytes = _inspect_zip(archive, limit_values, package_path.name)
        source_retained = _has_authoring_source(archive)

    try:
        digest = _sha256_file(package_path)
    except OSError as exc:
        raise _policy(
            "cannot hash the .vcm archive",
            source_file=package_path.name,
            reason=str(exc),
        ) from None

    return {
        "manifest": manifest,
        "files": files,
        "total_bytes": total_bytes,
        "source_retained": source_retained,
        "sha256": digest,
        "warnings": [],
    }


def _empty_directory(path: Path) -> bool:
    try:
        next(path.iterdir())
    except StopIteration:
        return True
    return False


def extract_package(
    path: str | Path,
    dest: str | Path,
    *,
    limits: dict[str, int] | None = None,
    include_authoring: bool = True,
) -> Path:
    """Validate then atomically extract a ``.vcm`` into a new directory."""
    package_path = Path(path)
    dest_path = Path(dest)
    limit_values = _normalize_limits(limits)
    source_file = package_path.name

    with _open_archive(package_path) as archive:
        _inspect_zip(archive, limit_values, source_file)
        omit_authoring = not include_authoring and _has_authoring_source(archive)

        if dest_path.is_symlink() or (dest_path.exists() and not dest_path.is_dir()):
            raise _policy(
                "destination exists and is not a directory",
                source_file=source_file,
                destination=dest_path.name,
            )
        if dest_path.exists():
            if not _empty_directory(dest_path):
                raise _policy(
                    "destination directory is not empty; refusing to overwrite",
                    source_file=source_file,
                    destination=dest_path.name,
                )
            try:
                dest_path.rmdir()
            except OSError as exc:
                raise _policy(
                    "cannot prepare the extraction destination",
                    source_file=source_file,
                    destination=dest_path.name,
                    reason=str(exc),
                ) from None

        try:
            dest_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise _policy(
                "cannot create the extraction parent directory",
                source_file=source_file,
                reason=str(exc),
            ) from None

        temp_root = Path(tempfile.mkdtemp(prefix=".vcm-extract-", dir=dest_path.parent))
        try:
            resolved_root = temp_root.resolve()
            for info in archive.infolist():
                if info.is_dir() or info.filename.endswith("/"):
                    continue
                if omit_authoring and info.filename.startswith(f"{AUTHORING_PREFIX}/"):
                    continue
                # Normalize Windows separators before path ops: a backslash
                # must never become a live filename component on extraction.
                parts = PurePosixPath(info.filename.replace("\\", "/")).parts
                target = resolved_root.joinpath(*parts)
                resolved_target = target.resolve()
                if resolved_target == resolved_root or not resolved_target.is_relative_to(resolved_root):
                    raise _policy(
                        "entry path escapes the extraction directory",
                        source_file=source_file,
                        entry=info.filename,
                    )
                target.parent.mkdir(parents=True, exist_ok=True)
                written = 0
                try:
                    with archive.open(info) as src, open(target, "wb") as dst:
                        while True:
                            chunk = src.read(_CHUNK)
                            if not chunk:
                                break
                            written += len(chunk)
                            if written > limit_values["max_file"]:
                                raise _policy(
                                    "entry exceeds the single-file limit while extracting",
                                    source_file=source_file,
                                    entry=info.filename,
                                    limit_name="max_file",
                                    limit_value=limit_values["max_file"],
                                )
                            dst.write(chunk)
                except (zipfile.BadZipFile, RuntimeError, OSError, zlib.error) as exc:
                    raise _policy(
                        "entry could not be extracted",
                        source_file=source_file,
                        entry=info.filename,
                        reason=str(exc),
                    ) from None
            os.replace(resolved_root, dest_path)
        except BaseException:
            shutil.rmtree(temp_root, ignore_errors=True)
            raise

    return dest_path


def build_package(
    source_dir: str | Path,
    out_path: str | Path,
    *,
    limits: dict[str, int] | None = None,
) -> Path:
    """Validate ``source_dir`` and write a deterministic ``.vcm`` archive."""
    source = Path(source_dir)
    output = Path(out_path)
    limit_values = _normalize_limits(limits)
    source_file = output.name

    if not source.is_dir():
        raise _policy(
            "package source must be a directory",
            source_file=source_file,
            source=source.name,
        )

    manifest_path = source / "manifest.json"
    if not manifest_path.is_file():
        raise err(
            "VCM_SCHEMA_INVALID",
            "manifest.json is required at the package root",
            location={"source_file": "manifest.json"},
            details={"source_file": "manifest.json", "source": source.name},
            suggestions=[{"action": "add_manifest", "path": "manifest.json"}],
        )
    try:
        manifest_bytes = manifest_path.read_bytes()
    except OSError as exc:
        raise _policy(
            "cannot read manifest.json from the package source",
            source_file=source_file,
            entry="manifest.json",
            reason=str(exc),
        ) from None
    parse_manifest(manifest_bytes, source_file="manifest.json")

    files: list[tuple[str, Path]] = []
    seen_folded: set[str] = set()
    total_bytes = 0
    for root, dir_names, file_names in os.walk(source):
        kept_dirs: list[str] = []
        for dir_name in sorted(dir_names):
            if dir_name in _EXCLUDED_DIRS:
                continue
            full_dir = Path(root) / dir_name
            rel_dir = full_dir.relative_to(source).as_posix()
            if full_dir.is_symlink():
                raise _policy(
                    "symlinked directories are not allowed in .vcm package sources",
                    source_file=source_file,
                    entry=rel_dir,
                )
            if not full_dir.is_dir():
                raise _policy(
                    "only regular directories can be traversed in .vcm package sources",
                    source_file=source_file,
                    entry=rel_dir,
                )
            kept_dirs.append(dir_name)
        dir_names[:] = kept_dirs

        for name in sorted(file_names):
            full_path = Path(root) / name
            rel_posix = full_path.relative_to(source).as_posix()
            _validate_entry_name(
                rel_posix,
                max_path=limit_values["max_path"],
                is_dir=False,
                source_file=source_file,
            )
            folded = _canonical_entry(rel_posix)
            if folded in seen_folded:
                raise _policy(
                    "package paths collide case-insensitively",
                    source_file=source_file,
                    entry=rel_posix,
                )
            seen_folded.add(folded)
            _validate_extension(rel_posix, source_file=source_file)
            if full_path.is_symlink():
                raise _policy(
                    "symlinks are not allowed in .vcm package sources",
                    source_file=source_file,
                    entry=rel_posix,
                )
            if not full_path.is_file():
                raise _policy(
                    "only regular files can be packaged",
                    source_file=source_file,
                    entry=rel_posix,
                )
            if len(files) + 1 > limit_values["max_entries"]:
                raise _policy(
                    f"package exceeds {limit_values['max_entries']} entries",
                    source_file=source_file,
                    entry=rel_posix,
                    limit_name="max_entries",
                    limit_value=limit_values["max_entries"],
                )
            size = full_path.stat().st_size
            if size > limit_values["max_file"]:
                raise _policy(
                    "file exceeds the single-file limit",
                    source_file=source_file,
                    entry=rel_posix,
                    limit_name="max_file",
                    limit_value=limit_values["max_file"],
                )
            total_bytes += size
            if total_bytes > limit_values["max_total_uncompressed"]:
                raise _policy(
                    "package exceeds the total uncompressed size limit",
                    source_file=source_file,
                    entry=rel_posix,
                    limit_name="max_total_uncompressed",
                    limit_value=limit_values["max_total_uncompressed"],
                )
            files.append((rel_posix, full_path))

    if not any(rel == "manifest.json" for rel, _ in files):
        raise err(
            "VCM_SCHEMA_INVALID",
            "manifest.json is required at the package root",
            location={"source_file": "manifest.json"},
            details={"source_file": "manifest.json", "source": source.name},
            suggestions=[{"action": "add_manifest", "path": "manifest.json"}],
        )

    try:
        output.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise _policy(
            "cannot create the output directory",
            source_file=source_file,
            reason=str(exc),
        ) from None

    fd, temp_name = tempfile.mkstemp(prefix=".vcm-build-", suffix=".tmp", dir=output.parent)
    os.close(fd)
    temp_path = Path(temp_name)
    try:
        with zipfile.ZipFile(temp_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for rel_posix, full_path in sorted(files, key=lambda item: item[0]):
                info = zipfile.ZipInfo(filename=rel_posix, date_time=(2020, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.create_system = 0
                info.external_attr = 0
                with full_path.open("rb") as src, archive.open(info, "w") as dst:
                    shutil.copyfileobj(src, dst, length=_CHUNK)
        # Re-open the written archive so ratio/size checks apply to real bytes.
        inspect_package(temp_path, limits=limit_values)
        os.replace(temp_path, output)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise

    return output


#: Build compilers the lockfile validator accepts (see ``codevideo/build.py``).
_KNOWN_COMPILERS: tuple[dict[str, Any], ...] = (
    {"name": "vidcraft-copy-build", "version": "1", "bundler": None},
    {"name": "vidcraft-controlled-build", "version": "1", "bundler": "esbuild"},
    # Optional Remotion packages retain source and bundle in the isolated
    # Node worker; packaging itself runs no JavaScript.
    {"name": "vidcraft-remotion-package", "version": "1", "bundler": None},
)

_LOCK_REQUIRED_KEYS: tuple[str, ...] = (
    "format_version",
    "source_tree_hash",
    "files",
    "compiler",
    "runtime",
    "manifest_sha256",
)

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


def _lock_policy(message: str, **details: Any) -> DomainError:
    return err(
        "POLICY",
        message,
        location={"source_file": "bundle.lock.json"},
        details={"source_file": "bundle.lock.json", **details},
        suggestions=[{"action": "rebuild_module"}],
    )


def _lock_has_absolute_path(value: Any) -> bool:
    """True when any string value looks like an absolute host path."""
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("/") or _DRIVE_PREFIX.match(stripped):
            return True
        return False
    if isinstance(value, dict):
        return any(_lock_has_absolute_path(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_lock_has_absolute_path(item) for item in value)
    return False


def validate_lock(lock: Any) -> dict[str, Any]:
    """Validate a ``bundle.lock.json`` mapping without trusting it.

    Checks the required keys, the ``1.1.0-draft`` format version, 64-hex
    tree/manifest/file hashes, a known compiler record (copy or controlled
    build), and that no value carries an absolute host path (lockfiles must
    stay portable and secret-free). Returns the lock unchanged on success;
    raises ``POLICY`` otherwise. Never echoes the offending value, only the
    key/entry name.
    """
    if not isinstance(lock, dict):
        raise _lock_policy("bundle lock must be a JSON object",
                           reason="lock_not_an_object")
    missing = [key for key in _LOCK_REQUIRED_KEYS if key not in lock]
    if missing:
        raise _lock_policy("bundle lock is missing required keys: "
                           + ", ".join(missing),
                           reason="lock_missing_keys", missing=missing)
    if lock.get("format_version") != "1.1.0-draft":
        raise _lock_policy("bundle lock format_version must be 1.1.0-draft",
                           reason="lock_bad_format_version")
    for key in ("source_tree_hash", "manifest_sha256"):
        value = lock.get(key)
        if not isinstance(value, str) or not _HEX64_RE.fullmatch(value):
            raise _lock_policy(f"bundle lock {key} must be a 64-hex SHA-256",
                               reason="lock_bad_hash", key=key)
    files = lock.get("files")
    if not isinstance(files, dict):
        raise _lock_policy("bundle lock files must be a path-to-hash mapping",
                           reason="lock_bad_files")
    for rel, digest in files.items():
        if not isinstance(rel, str) or not rel or rel.startswith("/"):
            raise _lock_policy("bundle lock has a non-relative file entry",
                               reason="lock_bad_file_entry", entry=str(rel)[:80])
        if not isinstance(digest, str) or not _HEX64_RE.fullmatch(digest):
            raise _lock_policy("bundle lock has a non-SHA-256 file hash",
                               reason="lock_bad_file_hash", entry=str(rel)[:80])
    compiler = lock.get("compiler")
    if not isinstance(compiler, dict) or not any(
        all(compiler.get(k) == known.get(k) for k in ("name", "version", "bundler"))
        for known in _KNOWN_COMPILERS
    ):
        raise _lock_policy("bundle lock compiler is not a known VIDCraft build",
                           reason="lock_unknown_compiler")
    if _lock_has_absolute_path(lock):
        raise _lock_policy("bundle lock must not contain absolute host paths",
                           reason="lock_absolute_path")
    if lock["compiler"].get("name") == "vidcraft-controlled-build":
        toolchain = lock.get("toolchain")
        compiled = lock.get("compiled")
        if not isinstance(toolchain, dict) or not toolchain:
            raise _lock_policy("controlled-build lock must pin toolchain versions",
                               reason="lock_missing_toolchain")
        if not isinstance(compiled, dict) or not compiled:
            raise _lock_policy("controlled-build lock must list compiled outputs",
                               reason="lock_missing_compiled")
    return lock

#: Lockfile entry written by :mod:`vidcraft.codevideo.build` and read here.
LOCK_NAME = "bundle.lock.json"
BUNDLE_LOCK_NAME = LOCK_NAME
MAX_LOCK_BYTES = 1024 * 1024


def read_package_lock(
    path: str | Path,
    *,
    compiler_name: str | None = None,
    max_bytes: int = MAX_LOCK_BYTES,
) -> dict[str, Any] | None:
    """Read and validate ``bundle.lock.json`` from a ``.vcm`` without extracting.

    The lock is read directly from the archive with a hard size bound, parsed
    as JSON and validated by :func:`validate_lock`. Missing, oversized,
    malformed or invalid locks return ``None`` so callers can fall back to safe
    private behavior instead of failing normal rendering. When ``compiler_name``
    is supplied the lock must also name that exact compiler.
    """
    package_path = Path(path)
    try:
        archive = zipfile.ZipFile(package_path)
    except (zipfile.BadZipFile, OSError, ValueError):
        return None
    try:
        try:
            info = archive.getinfo(LOCK_NAME)
        except KeyError:
            return None
        if info.is_dir() or info.file_size <= 0 or info.file_size > max_bytes:
            return None
        try:
            with archive.open(info) as handle:
                data = handle.read(max_bytes + 1)
        except (zipfile.BadZipFile, RuntimeError, OSError, zlib.error, ValueError,
                NotImplementedError, EOFError, zipfile.LargeZipFile):
            return None
        if len(data) > max_bytes:
            return None
        try:
            lock = json.loads(data.decode("utf-8"))
        except (UnicodeError, ValueError):
            return None
        try:
            validated = validate_lock(lock)
        except DomainError:
            return None
        if compiler_name is not None:
            compiler = validated.get("compiler")
            if not isinstance(compiler, dict) or compiler.get("name") != compiler_name:
                return None
        return validated
    finally:
        archive.close()

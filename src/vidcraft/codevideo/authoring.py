"""Keep editable source in a VCM without staging it for Chromium."""
from __future__ import annotations

import os
import shutil
import stat
import tempfile
from collections.abc import Iterable
from pathlib import Path, PurePosixPath

from vidcraft.codevideo.manifest import load_manifest
from vidcraft.codevideo.package import (
    ALLOWED_EXTENSIONS,
    AUTHORING_FORMAT,
    AUTHORING_MANIFEST,
    AUTHORING_MARKER,
    AUTHORING_PREFIX,
    MAX_ENTRIES,
    MAX_FILE,
    MAX_MANIFEST,
    MAX_PATH,
    MAX_TOTAL_UNCOMPRESSED,
    _canonical_entry,
    _validate_entry_name,
    extract_package,
)
from vidcraft.domain.errors import err
from vidcraft.settings import Settings, is_path_allowed
from vidcraft.storage.store import sha256_file

SCRIPT_EXTENSIONS = (".ts", ".tsx", ".jsx")


def _check_name(name: str) -> None:
    _validate_entry_name(name, max_path=MAX_PATH, is_dir=False, source_file="authoring")
    suffix = PurePosixPath(name).suffix.lower()
    root = _canonical_entry(name).split("/")[0]
    if (suffix not in ALLOWED_EXTENSIONS and suffix not in SCRIPT_EXTENSIONS) or root in {
        AUTHORING_PREFIX, "bundle.lock.json",
    }:
        raise err("POLICY", "Unsupported file in editable VCM source", location={"entry": name})


def _encode_path(name: str) -> str:
    return "/".join(f"{part}.txt" for part in name.split("/"))


def freeze_source(files: Iterable[tuple[str, Path]], root: Path, snapshot: Path) -> None:
    """Copy a bounded, portable source snapshot before compiling."""
    seen: set[str] = set()
    total = 0
    for name, path in files:
        _check_name(name)
        _validate_entry_name(f"{AUTHORING_PREFIX}/{_encode_path(name)}", max_path=MAX_PATH,
                             is_dir=False, source_file="authoring")
        portable = _canonical_entry(name)
        if portable in seen or len(seen) >= MAX_ENTRIES:
            raise err("POLICY", "Duplicate or excessive editable VCM sources", location={"entry": name})
        seen.add(portable)
        if path.resolve(strict=True) != path or not path.is_relative_to(root):
            raise err("POLICY", "Editable VCM source resolved outside its original path",
                      location={"entry": name})
        max_file = MAX_MANIFEST if name == "manifest.json" else MAX_FILE
        original = path.stat(follow_symlinks=False)
        if not stat.S_ISREG(original.st_mode):
            raise err("POLICY", "Editable VCM source must be a regular file", location={"entry": name})
        target = snapshot / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with path.open("rb") as src, target.open("xb") as out:
            opened = os.fstat(src.fileno())
            if not os.path.samestat(original, opened) or path.resolve(strict=True) != path:
                raise err("CONFLICT", "Editable VCM source changed before snapshot", location={"entry": name})
            size = 0
            while data := src.read(1024 * 1024):
                size += len(data)
                total += len(data)
                if size > max_file or total > MAX_TOTAL_UNCOMPRESSED:
                    raise err("POLICY", "Editable VCM source exceeds the size limit",
                              location={"entry": name})
                out.write(data)
            latest = os.fstat(src.fileno())
            if (opened.st_size, opened.st_mtime_ns) != (latest.st_size, latest.st_mtime_ns):
                raise err("CONFLICT", "Editable VCM source changed during snapshot", location={"entry": name})


def store_source(snapshot: Path, stage: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for file in sorted(snapshot.rglob("*")):
        if file.is_file():
            relative = file.relative_to(snapshot).as_posix()
            target = stage / AUTHORING_PREFIX / _encode_path(relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file, target)
            hashes[target.relative_to(stage).as_posix()] = sha256_file(target)
    marker = stage / AUTHORING_MARKER
    marker.write_bytes(AUTHORING_FORMAT)
    hashes[AUTHORING_MARKER] = sha256_file(marker)
    return hashes


def restore_source(s: Settings, package: Path, dest: Path) -> Path:
    """Restore source data into a new directory without approving or executing it."""
    package = package.expanduser().resolve()
    dest = dest.expanduser()
    if not is_path_allowed(s, package) or not is_path_allowed(s, dest):
        raise err("POLICY", "Authoring source path is outside approved roots")
    if dest.exists() or dest.is_symlink():
        raise err("CONFLICT", "Choose a new directory for editable VCM source")
    dest = dest.resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".vcm-source-", dir=dest.parent) as temp:
        base = Path(temp)
        extracted = extract_package(package, base / "package")
        marker = extracted / AUTHORING_MARKER
        if (not (extracted / AUTHORING_MANIFEST).is_file() or not marker.is_file()
                or marker.stat().st_size != len(AUTHORING_FORMAT) or marker.read_bytes() != AUTHORING_FORMAT):
            raise err("NOT_FOUND", "The package does not contain editable VCM source")
        source = extracted / AUTHORING_PREFIX
        draft = base / "draft"
        for file in sorted(source.rglob("*")):
            if file.is_dir() or file == marker:
                continue
            relative = file.relative_to(source).as_posix()
            parts = relative.split("/")
            if not all(part.endswith(".txt") for part in parts):
                raise err("POLICY", "Invalid editable VCM source entry")
            name = "/".join(part.removesuffix(".txt") for part in parts)
            _check_name(name)
            output = draft / name
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file, output)
        load_manifest(draft / "manifest.json")
        if dest.exists() or dest.is_symlink():
            raise err("CONFLICT", "Choose a new directory for editable VCM source")
        os.replace(draft, dest)
    return dest

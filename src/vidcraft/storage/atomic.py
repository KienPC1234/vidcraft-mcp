"""Shared atomic publication for local files."""
from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

from vidcraft.platforms import replace_file


def sync_directory(directory: Path) -> None:
    """Best-effort durability on filesystems that support directory fsync."""
    try:
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def _publish(path: Path, write: Callable[[Path], object], *, durable: bool = True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        write(staging)
        if durable:
            with staging.open("r+b") as handle:
                try:
                    os.fsync(handle.fileno())
                except OSError:
                    pass
        if durable:
            replace_file(staging, path)
        else:
            os.replace(staging, path)
    except BaseException:
        try:
            staging.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    if durable:
        sync_directory(path.parent)
    return path


def write_text(path: Path, text: str) -> Path:
    return _publish(path, lambda staging: staging.write_text(text, encoding="utf-8"))


def write_bytes(path: Path, data: bytes, *, durable: bool = True) -> Path:
    return _publish(path, lambda staging: staging.write_bytes(data), durable=durable)


def copy_file(source: Path, target: Path) -> Path:
    return _publish(target, lambda staging: shutil.copyfile(source, staging))

"""Cross-process file locks for short local storage transactions."""
from __future__ import annotations

import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from vidcraft.platforms import posix, windows
from vidcraft.settings import Settings


@contextmanager
def file_lock(path: Path, *, timeout_s: float = 15.0) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout_s
    if os.name in ("posix", "nt"):
        backend = windows if os.name == "nt" else posix
        with path.open("a+b") as handle:
            while not backend.try_lock(handle):
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"timed out acquiring lock {path.name}")
                time.sleep(0.02)
            try:
                yield
            finally:
                backend.unlock(handle)
        return

    sentinel = path.with_suffix(".d")
    while True:
        try:
            sentinel.mkdir()
            break
        except FileExistsError:
            if time.monotonic() >= deadline:
                raise TimeoutError(f"timed out acquiring lock {path.name}") from None
            time.sleep(0.02)
    try:
        yield
    finally:
        try:
            sentinel.rmdir()
        except OSError:
            pass


@contextmanager
def project_lock(s: Settings, project_id: str, timeout_s: float = 15.0) -> Iterator[None]:
    """Serialize edits, recovery, and history transactions per project."""
    from vidcraft.storage.project_id import validate_project_id

    validate_project_id(project_id)
    with file_lock(s.data_dir / f".lock-{project_id}.lock", timeout_s=timeout_s):
        yield

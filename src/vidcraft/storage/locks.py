"""Cross-process per-project file lock (P0-02).

Timeline commits need a lock that works across processes, not just threads.
POSIX uses ``fcntl.flock``; Windows uses ``msvcrt.locking``; anywhere else
falls back to an atomic ``mkdir`` spin lock. Keep critical sections small:
load -> validate -> commit -> journal, then release.
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from vidcraft.settings import Settings


def _lock_path(s: Settings, project_id: str) -> Path:
    # NOTE: do not call Settings.project_dir here — it validates the id,
    # and the lock helper must stay usable for reporting invalid ids.
    return s.data_dir / f".lock-{project_id}.lock"


@contextmanager
def project_lock(s: Settings, project_id: str, timeout_s: float = 15.0) -> Iterator[None]:
    """Cross-process exclusive lock for one project id."""
    from vidcraft.storage.project_id import validate_project_id

    validate_project_id(project_id)
    path = _lock_path(s, project_id)
    path.parent.mkdir(parents=True, exist_ok=True)

    # Fast path: POSIX flock on a lock file.
    try:
        import fcntl  # type: ignore[import-not-found]

        fh = path.open("a+b")
        deadline = time.monotonic() + timeout_s
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    fh.close()
                    raise TimeoutError(f"project {project_id} is locked") from None
                time.sleep(0.02)
        try:
            yield
        finally:
            try:
                fcntl.flock(fh, fcntl.LOCK_UN)
            finally:
                fh.close()
        return
    except ImportError:
        pass

    # Windows path.
    try:
        import msvcrt  # type: ignore[import-not-found]

        # Typeshed has no msvcrt stubs on this platform; bind once to Any so
        # attribute access below type-checks. Runtime behavior is unchanged.
        _win: Any = msvcrt

        fh = path.open("a+b")
        deadline = time.monotonic() + timeout_s
        while True:
            try:
                fh.seek(0)
                _win.locking(fh.fileno(), _win.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    fh.close()
                    raise TimeoutError(f"project {project_id} is locked") from None
                time.sleep(0.02)
        try:
            yield
        finally:
            try:
                fh.seek(0)
                _win.locking(fh.fileno(), _win.LK_UNLCK, 1)
            finally:
                fh.close()
        return
    except ImportError:
        pass

    # Portable fallback: atomic mkdir spin lock.
    sentinel = path.with_suffix(".d")
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            sentinel.mkdir(parents=True, exist_ok=False)
            break
        except FileExistsError:
            if time.monotonic() >= deadline:
                raise TimeoutError(f"project {project_id} is locked") from None
            time.sleep(0.02)
    try:
        yield
    finally:
        try:
            sentinel.rmdir()
        except OSError:
            pass

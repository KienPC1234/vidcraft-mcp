"""Shared XDG desktop conventions used on Linux and compatible systems."""
from __future__ import annotations

import contextlib
import os
import signal
import subprocess
from pathlib import Path
from typing import Any, BinaryIO


def _xdg_home(name: str, fallback: Path) -> Path:
    value = os.environ.get(name)
    return Path(value) if value and Path(value).is_absolute() else fallback


def config_home() -> Path:
    return _xdg_home("XDG_CONFIG_HOME", Path.home() / ".config")


def cache_home() -> Path:
    return _xdg_home("XDG_CACHE_HOME", Path.home() / ".cache")


def font_dirs() -> tuple[Path, ...]:
    data_home = _xdg_home("XDG_DATA_HOME", Path.home() / ".local" / "share")
    return (
        Path("/usr/share/fonts"), Path("/usr/local/share/fonts"),
        Path.home() / ".fonts", data_home / "fonts",
    )


def has_desktop_display() -> bool:
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def try_lock(handle: BinaryIO) -> bool:
    import fcntl

    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def unlock(handle: BinaryIO) -> None:
    import fcntl

    fcntl.flock(handle, fcntl.LOCK_UN)


def kill_process_tree(proc: subprocess.Popen[Any]) -> None:
    """Kill a POSIX child process group/tree, falling back to ``proc.kill()``."""
    if proc.poll() is not None:
        return
    try:
        own_pgid = os.getpgrp()
    except (AttributeError, OSError):
        own_pgid = -1
    try:
        child_pgid: int | None = os.getpgid(proc.pid)
    except (AttributeError, OSError):
        child_pgid = None
    if child_pgid is not None and child_pgid == own_pgid:
        with contextlib.suppress(ProcessLookupError, OSError):
            proc.kill()
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except (AttributeError, OSError):
        with contextlib.suppress(ProcessLookupError, OSError):
            proc.kill()

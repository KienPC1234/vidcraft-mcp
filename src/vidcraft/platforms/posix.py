"""Shared XDG desktop conventions used on Linux and compatible systems."""
import os
from pathlib import Path
from typing import BinaryIO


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

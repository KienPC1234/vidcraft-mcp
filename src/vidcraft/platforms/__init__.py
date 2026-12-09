"""Host integration shared by the editor, Code Video, and CLI."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, TypedDict

from vidcraft.platforms import linux, macos, posix, windows


def _directories() -> ModuleType:
    if sys.platform == "win32":
        return windows
    if sys.platform == "darwin":
        return macos
    return posix


def user_config_dir() -> Path:
    app_name = "VIDCraft" if sys.platform in ("win32", "darwin") else "vidcraft"
    return _directories().config_home() / app_name


def user_cache_home() -> Path:
    return _directories().cache_home()


def system_font_dirs() -> tuple[Path, ...]:
    return _directories().font_dirs()


def has_desktop_display() -> bool:
    return sys.platform in ("win32", "darwin") or posix.has_desktop_display()


class _ProcessOptions(TypedDict, total=False):
    creationflags: int
    start_new_session: bool


def detached_process_options() -> _ProcessOptions:
    if sys.platform == "win32":
        return {"creationflags": windows.detached_process_flags()}
    return {"start_new_session": True}


def replace_file(source: Path, target: Path) -> None:
    if sys.platform == "win32":
        windows.replace_with_retry(source, target)
    else:
        os.replace(source, target)


def process_rss_mb(pid: int) -> float | None:
    if sys.platform.startswith("linux"):
        return linux.process_rss_mb(pid)
    if sys.platform == "win32":
        return windows.process_rss_mb(pid)
    return None


def kill_process_tree(proc: subprocess.Popen[Any]) -> None:
    """Terminate a child process and its descendants across platforms."""
    if sys.platform == "win32":
        windows.kill_process_tree(proc)
    else:
        posix.kill_process_tree(proc)

"""Windows-specific path conventions and filesystem behavior."""
from __future__ import annotations

import errno
import os
import platform
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, BinaryIO


def config_home() -> Path:
    return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")


def cache_home() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")


def font_dirs() -> tuple[Path, ...]:
    user = cache_home() / "Microsoft" / "Windows" / "Fonts"
    root = os.environ.get("SystemRoot") or os.environ.get("WINDIR")
    return (Path(root) / "Fonts", user) if root else (user,)


def detached_process_flags() -> int:
    return getattr(subprocess, "DETACHED_PROCESS", 0)


def resolve_npm_tool(binary: Path, modules: Path) -> list[str]:
    """Resolve an npm CLI shim to its installed executable or Node entry point."""
    name = binary.stem.lower()
    if name == "tailwindcss":
        node = shutil.which("node.exe")
        cli = modules / "@tailwindcss" / "cli" / "dist" / "index.mjs"
        if node and cli.is_file():
            return [node, str(cli)]
    if name == "esbuild":
        arch = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64",
                "x86": "ia32", "i386": "ia32"}.get(platform.machine().lower())
        if arch:
            for root in (modules, modules / "esbuild" / "node_modules"):
                exe = root / "@esbuild" / f"win32-{arch}" / "esbuild.exe"
                if exe.is_file():
                    return [str(exe)]
    raise FileNotFoundError(f"Could not resolve the installed {name} npm tool")


def replace_with_retry(source: Path, target: Path) -> None:
    """Handle transient Windows sharing violations from readers and scanners."""
    for attempt in range(400):
        try:
            os.replace(source, target)
            return
        except OSError as exc:
            if attempt == 399 or (
                exc.errno != errno.EACCES and getattr(exc, "winerror", None) not in (5, 32, 33)
            ):
                raise
            time.sleep(min(0.005 * (attempt + 1), 0.2))


def try_lock(handle: BinaryIO) -> bool:
    import msvcrt  # type: ignore[import-not-found]

    native: Any = msvcrt
    handle.seek(0)
    try:
        native.locking(handle.fileno(), native.LK_NBLCK, 1)
    except OSError as exc:
        if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            raise
        return False
    return True


def unlock(handle: BinaryIO) -> None:
    import msvcrt  # type: ignore[import-not-found]

    native: Any = msvcrt
    handle.seek(0)
    native.locking(handle.fileno(), native.LK_UNLCK, 1)

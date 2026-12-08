"""Outer Linux namespace for one managed Chromium process tree."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path, PurePosixPath

from vidcraft.domain.errors import err

NAMESPACE_COMPOSITION = PurePosixPath('/vcm')


def make_launcher(directory: Path, executable: Path, composition: Path, *,
                  cpu_sec: int, max_processes: int, max_file_mb: int, wall_seconds: int) -> Path:
    """Create the executable shim Playwright launches with its DevTools pipe.

    Only the staged composition, browser distribution, loader, libraries and
    system fonts are mounted. The browser profile and home are private tmpfs.
    The trusted Playwright process remains outside the namespace.
    """
    if not sys.platform.startswith('linux') or os.geteuid() == 0:
        raise err('SANDBOX_UNAVAILABLE', 'The Chromium namespace requires a non-root Linux process')
    bwrap = shutil.which('bwrap')
    prlimit = shutil.which('prlimit')
    if not bwrap or not prlimit:
        raise err('SANDBOX_UNAVAILABLE', 'The Chromium namespace requires bubblewrap and prlimit')
    browser = executable.resolve(strict=True)
    isolated_browser = Path('/browser') / browser.name
    command = [
        str(Path(prlimit).resolve(strict=True)), f'--cpu={cpu_sec}:{cpu_sec}',
        f'--nproc={max_processes}:{max_processes}',
        f'--fsize={max_file_mb << 20}:{max_file_mb << 20}',
        '--', str(Path(bwrap).resolve(strict=True)),
        '--die-with-parent', '--new-session', '--unshare-all', '--unshare-user',
        '--disable-userns', '--cap-drop', 'ALL', '--clearenv',
        '--setenv', 'HOME', '/tmp', '--setenv', 'TMPDIR', '/tmp',
        '--setenv', 'LANG', 'C.UTF-8', '--setenv', 'TZ', 'UTC',
        '--size', str(max_file_mb << 20), '--tmpfs', '/tmp', '--proc', '/proc', '--dev', '/dev',
        '--ro-bind', str(browser.parent), '/browser',
        '--ro-bind', str(composition), str(NAMESPACE_COMPOSITION),
        '--chdir', str(NAMESPACE_COMPOSITION),
    ]
    for mount in ('/lib', '/lib64', '/usr/lib', '/usr/lib64', '/etc/ld.so.cache',
                  '/etc/fonts', '/usr/share/fontconfig', '/usr/share/fonts', '/var/cache/fontconfig'):
        if Path(mount).exists():
            command.extend(('--ro-bind', mount, mount))
    command.extend(('--', str(isolated_browser)))
    # Playwright allocates a disposable host profile for cleanup. Chromium uses
    # a private profile of its own, with nothing copied back to the host.
    # Preserve inherited descriptors, including Playwright's DevTools pipe.
    interpreter = Path(sys.executable).resolve(strict=True)
    if any(char.isspace() for char in str(interpreter)):
        raise err("SANDBOX_UNAVAILABLE", "The Chromium namespace needs a Python path without whitespace")
    launcher = directory / 'chromium-launcher'
    launcher.write_text(
        f'#!{interpreter} -I\n'
        'import os, subprocess, sys\n'
        f'argv = {command!r}\n'
        'argv += ["--user-data-dir=/tmp/profile" if arg.startswith("--user-data-dir=")\n'
        '         else arg for arg in sys.argv[1:]]\n'
        'process = subprocess.Popen(argv, pass_fds=(3, 4))\n'
        'os.close(3)\n'
        'os.close(4)\n'
        'try:\n'
        f'    status = process.wait(timeout={wall_seconds})\n'
        'except subprocess.TimeoutExpired:\n'
        '    process.kill()\n'
        '    process.wait()\n'
        '    status = 124\n'
        'raise SystemExit(status)\n', encoding='utf-8', newline='\n',
    )
    launcher.chmod(0o700)
    return launcher

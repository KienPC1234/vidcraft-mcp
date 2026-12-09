"""Outer Linux namespace for one managed Chromium process tree."""
from __future__ import annotations

import functools
import os
import shutil
import subprocess
import sys
from pathlib import Path, PurePosixPath

from vidcraft.domain.errors import err

NAMESPACE_COMPOSITION = PurePosixPath('/vcm')


@functools.lru_cache(maxsize=4)
def _probe_systemd_scope(systemd_run: str) -> bool:
    try:
        proc = subprocess.run(
            [systemd_run, "--user", "--scope", "--quiet", "/bin/true"],
            capture_output=True,
            timeout=5,
            shell=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def cgroup_scope_available() -> bool:
    """Return True when systemd user cgroup v2 scopes can enforce budgets."""
    if not sys.platform.startswith("linux"):
        return False
    if os.environ.get("VIDCRAFT_DISABLE_CGROUP", "").strip().lower() in ("1", "true", "yes", "on"):
        return False
    systemd_run = shutil.which("systemd-run")
    if not systemd_run:
        return False
    return _probe_systemd_scope(systemd_run)


def make_launcher(
    directory: Path,
    executable: Path,
    composition: Path,
    *,
    cpu_sec: int,
    max_processes: int,
    max_file_mb: int,
    wall_seconds: int,
    memory_mb: int = 2048,
    cpu_quota_pct: int = 200,
    use_cgroup: bool = True,
) -> Path:
    """Create the executable shim Playwright launches with its DevTools pipe.

    Only the staged composition, browser distribution, loader, libraries and
    system fonts are mounted. The browser profile and home are private tmpfs.
    The trusted Playwright process remains outside the namespace.
    """
    if not sys.platform.startswith('linux') or getattr(os, 'geteuid', lambda: 0)() == 0:
        raise err('SANDBOX_UNAVAILABLE', 'The Chromium namespace requires a non-root Linux process')
    bwrap = shutil.which('bwrap')
    prlimit = shutil.which('prlimit')
    if not bwrap or not prlimit:
        raise err('SANDBOX_UNAVAILABLE', 'The Chromium namespace requires bubblewrap and prlimit')
    browser = executable.resolve(strict=True)
    isolated_browser = Path('/browser') / browser.name
    command: list[str] = []
    if use_cgroup and cgroup_scope_available():
        systemd_run = shutil.which('systemd-run')
        if systemd_run:
            command.extend([
                str(Path(systemd_run).resolve(strict=True)),
                '--user',
                '--scope',
                '--quiet',
                '-p', f'MemoryMax={int(memory_mb)}M',
                '-p', f'TasksMax={int(max_processes)}',
                '-p', f'CPUQuota={int(cpu_quota_pct)}%',
                '--',
            ])
    command.extend([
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
    ])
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
        'import contextlib, os, signal, subprocess, sys\n'
        f'argv = {command!r}\n'
        'argv += ["--user-data-dir=/tmp/profile" if arg.startswith("--user-data-dir=")\n'
        '         else arg for arg in sys.argv[1:]]\n'
        'try:\n'
        '    _candidates = sorted(\n'
        '        int(name) for name in os.listdir("/proc/self/fd")\n'
        '        if name.isdigit() and int(name) >= 3\n'
        '    )\n'
        'except OSError:\n'
        '    _candidates = list(range(3, 64))\n'
        'inherited_fds = []\n'
        'for _fd in _candidates:\n'
        '    try:\n'
        '        os.fstat(_fd)\n'
        '        inherited_fds.append(_fd)\n'
        '    except OSError:\n'
        '        pass\n'
        'process = None\n'
        'def _terminate(signum, _frame):\n'
        '    if process is not None:\n'
        '        with contextlib.suppress(ProcessLookupError, OSError):\n'
        '            os.killpg(process.pid, signal.SIGKILL)\n'
        '        with contextlib.suppress(Exception):\n'
        '            process.wait(timeout=5)\n'
        '    raise SystemExit(128 + signum)\n'
        'signal.signal(signal.SIGTERM, _terminate)\n'
        'signal.signal(signal.SIGINT, _terminate)\n'
        'process = subprocess.Popen(argv, pass_fds=tuple(inherited_fds), start_new_session=True)\n'
        'for _fd in inherited_fds:\n'
        '    with contextlib.suppress(OSError):\n'
        '        os.close(_fd)\n'
        'try:\n'
        f'    status = process.wait(timeout={int(wall_seconds)})\n'
        'except subprocess.TimeoutExpired:\n'
        '    with contextlib.suppress(ProcessLookupError, OSError):\n'
        '        os.killpg(process.pid, signal.SIGKILL)\n'
        '    process.wait()\n'
        '    status = 124\n'
        'raise SystemExit(status)\n',
        encoding='utf-8',
        newline='\n',
    )
    launcher.chmod(0o700)
    return launcher

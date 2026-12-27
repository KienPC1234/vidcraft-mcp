"""Outer Linux namespace for one managed Chromium process tree."""
from __future__ import annotations

import functools
import os
import shutil
import subprocess
import sys
from pathlib import Path, PurePosixPath
from typing import Any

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


@functools.lru_cache(maxsize=4)
def _probe_userns(bwrap: str) -> bool:
    true_bin = "/bin/true" if Path("/bin/true").exists() else (shutil.which("true") or "/bin/true")
    try:
        proc = subprocess.run(
            [bwrap, "--unshare-user", "--ro-bind", "/", "/", true_bin],
            capture_output=True,
            timeout=5,
            shell=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def userns_available() -> bool:
    """Return True when unprivileged Linux user namespaces work via ``bwrap``."""
    if not sys.platform.startswith("linux"):
        return False
    if os.environ.get("VIDCRAFT_TEST_DISABLE_USERNS", "").strip().lower() in ("1", "true", "yes", "on"):
        return False
    bwrap = shutil.which("bwrap")
    if not bwrap:
        return False
    return _probe_userns(bwrap)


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


@functools.lru_cache(maxsize=4)
def _probe_delegated_cgroup(cg_dir_str: str) -> bool:
    cg_dir = Path(cg_dir_str)
    if (
        not cg_dir.is_dir()
        or not (cg_dir / "cgroup.controllers").is_file()
        or not (cg_dir / "cgroup.procs").is_file()
    ):
        return False
    if not os.access(cg_dir, os.W_OK | os.X_OK) or not os.access(cg_dir / "cgroup.procs", os.W_OK):
        return False
    try:
        controllers = (cg_dir / "cgroup.controllers").read_text(encoding="ascii", errors="ignore").split()
    except OSError:
        return False
    if "memory" not in controllers:
        return False
    probe = cg_dir / f".vidcraft-cg-probe-{os.getpid()}"
    try:
        probe.mkdir()
    except OSError:
        return False
    try:
        subtree_file = cg_dir / "cgroup.subtree_control"
        try:
            current_subtree = subtree_file.read_text(encoding="ascii", errors="ignore").split()
        except OSError:
            current_subtree = []
        if "memory" not in current_subtree:
            try:
                subtree_file.write_text("+memory +pids +cpu\n", encoding="ascii")
            except OSError:
                return False
        for ctrl_file, sample_val in (
            ("memory.max", "134217728\n"),
            ("pids.max", "64\n"),
            ("cpu.max", "100000 100000\n"),
        ):
            target = probe / ctrl_file
            if not target.is_file():
                return False
            try:
                target.write_text(sample_val, encoding="ascii")
            except OSError:
                return False
        return True
    finally:
        try:
            probe.rmdir()
        except OSError:
            pass


def delegated_cgroup_dir(
    *,
    proc_cgroup: Path | None = None,
    cgroup_root: Path | None = None,
) -> Path | None:
    """Return a writable cgroup v2 subtree for the current process when delegated."""
    if not sys.platform.startswith("linux"):
        return None
    if os.environ.get("VIDCRAFT_DISABLE_CGROUP", "").strip().lower() in ("1", "true", "yes", "on"):
        return None
    proc_file = proc_cgroup if proc_cgroup is not None else Path("/proc/self/cgroup")
    root_dir = cgroup_root if cgroup_root is not None else Path("/sys/fs/cgroup")
    try:
        raw = proc_file.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    rel_path: str | None = None
    for line in raw.splitlines():
        if line.startswith("0::"):
            rel_path = line[3:].strip()
            break
    if rel_path is None or "\x00" in rel_path:
        return None
    rel_parts = [part for part in PurePosixPath(rel_path).parts if part not in ("", "/")]
    if any(part in (".", "..") for part in rel_parts):
        return None
    if root_dir.is_symlink():
        return None
    cur = root_dir
    for part in rel_parts:
        cur = cur / part
        if cur.is_symlink():
            return None
    try:
        resolved_root = root_dir.resolve(strict=True)
        resolved_cg = cur.resolve(strict=True)
    except OSError:
        return None
    if not resolved_cg.is_relative_to(resolved_root):
        return None
    return resolved_cg if _probe_delegated_cgroup(str(resolved_cg)) else None


def cgroup_available() -> bool:
    """Return True when either systemd user scope or delegated cgroup v2 is usable."""
    return cgroup_scope_available() or delegated_cgroup_dir() is not None


def _clamp_rlimit(limit_name: str, desired: int) -> int:
    value = max(1, int(desired))
    if not sys.platform.startswith("linux"):
        return value
    import resource

    res_id = getattr(resource, limit_name, None)
    if res_id is None:
        return value
    try:
        _soft, hard = resource.getrlimit(res_id)
    except (OSError, ValueError):
        return value
    if hard != resource.RLIM_INFINITY and hard > 0:
        return max(1, min(value, int(hard)))
    return value


def driver_containment_status(
    platform: str | None = None,
    *,
    has_prlimit: bool | None = None,
) -> dict[str, Any]:
    """Report Playwright Node driver containment posture honestly."""
    target = (sys.platform if platform is None else platform).lower()
    is_linux = target.startswith("linux")
    if has_prlimit is None:
        prlimit_ok = bool(shutil.which("prlimit")) if target == sys.platform.lower() else False
    else:
        prlimit_ok = bool(has_prlimit)
    return {
        "env_scrubbed": True,
        "prlimit_bounded": bool(is_linux and prlimit_ok),
        "process_group_cleanup": bool(is_linux),
        "os_namespace_sandboxed": False,
    }


def make_driver_launcher(
    directory: Path,
    node_executable: Path,
    *,
    cpu_sec: int = 300,
    max_processes: int = 4096,
    max_file_mb: int = 512,
    max_open_files: int = 4096,
    pid_file: Path | None = None,
) -> Path:
    """Create a Linux exec shim that places the Playwright Node driver in its own
    session/process group and applies bounded ``prlimit`` caps (without ``bwrap``
    ``--disable-userns``, so Chromium's nested outer namespace can still start).
    """
    if not sys.platform.startswith("linux"):
        raise err("SANDBOX_UNAVAILABLE", "Playwright driver prlimit containment is Linux-only")
    node = node_executable.resolve(strict=True)
    interpreter = Path(sys.executable).resolve(strict=True)
    if any(char.isspace() for char in str(interpreter)):
        raise err("SANDBOX_UNAVAILABLE", "The Playwright driver launcher needs a Python path without whitespace")

    cpu_cap = _clamp_rlimit("RLIMIT_CPU", cpu_sec)
    nproc_cap = _clamp_rlimit("RLIMIT_NPROC", max_processes)
    fsize_cap = _clamp_rlimit("RLIMIT_FSIZE", int(max_file_mb) << 20)
    nofile_cap = _clamp_rlimit("RLIMIT_NOFILE", max_open_files)

    prlimit = shutil.which("prlimit")
    if prlimit:
        argv_prefix = [
            str(Path(prlimit).resolve(strict=True)),
            f"--cpu={cpu_cap}:{cpu_cap}",
            f"--nproc={nproc_cap}:{nproc_cap}",
            f"--fsize={fsize_cap}:{fsize_cap}",
            f"--nofile={nofile_cap}:{nofile_cap}",
            "--",
            str(node),
        ]
    else:
        argv_prefix = [str(node)]

    launcher = directory / "playwright-driver-launcher"
    pid_target = str(pid_file) if pid_file is not None else None
    launcher.write_text(
        f"#!{interpreter} -I\n"
        "import contextlib, os, sys\n"
        "from pathlib import Path\n"
        "with contextlib.suppress(OSError):\n"
        "    os.setsid()\n"
        f"pid_target = {pid_target!r}\n"
        "if pid_target:\n"
        "    with contextlib.suppress(OSError):\n"
        "        Path(pid_target).write_text(f'{os.getpid()}\\n', encoding='utf-8')\n"
        f"argv = {argv_prefix!r} + sys.argv[1:]\n"
        "os.execv(argv[0], argv)\n",
        encoding="utf-8",
        newline="\n",
    )
    launcher.chmod(0o700)
    return launcher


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
    if not userns_available():
        raise err('SANDBOX_UNAVAILABLE', 'The Chromium namespace requires unprivileged user namespaces')
    browser = executable.resolve(strict=True)
    isolated_browser = Path('/browser') / browser.name
    command: list[str] = []
    use_systemd = bool(use_cgroup and cgroup_scope_available())
    delegated_cg = delegated_cgroup_dir() if (use_cgroup and not use_systemd) else None
    if use_systemd:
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
    delegated_cg_str = str(delegated_cg) if delegated_cg is not None else None
    launcher = directory / 'chromium-launcher'
    launcher.write_text(
        f'#!{interpreter} -I\n'
        'import contextlib, os, signal, subprocess, sys, time\n'
        'from pathlib import Path\n'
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
        'def _tree_rss_kb(root_pid):\n'
        '    children = {}\n'
        '    try:\n'
        '        entries = os.listdir("/proc")\n'
        '    except OSError:\n'
        '        return 0\n'
        '    for entry in entries:\n'
        '        if not entry.isdigit():\n'
        '            continue\n'
        '        try:\n'
        '            with open(f"/proc/{entry}/stat", encoding="ascii", errors="ignore") as f:\n'
        '                stat = f.read()\n'
        '            rp = stat.rfind(")")\n'
        '            ppid = int(stat[rp + 2:].split()[1])\n'
        '            children.setdefault(ppid, []).append(int(entry))\n'
        '        except (OSError, ValueError, IndexError):\n'
        '            continue\n'
        '    tree = []\n'
        '    stack = [root_pid]\n'
        '    seen = set()\n'
        '    while stack:\n'
        '        pid = stack.pop()\n'
        '        if pid in seen:\n'
        '            continue\n'
        '        seen.add(pid)\n'
        '        tree.append(pid)\n'
        '        stack.extend(children.get(pid, ()))\n'
        '    total_kb = 0\n'
        '    page_kb = max(1, os.sysconf("SC_PAGESIZE") // 1024)\n'
        '    for pid in tree:\n'
        '        rss_kb = None\n'
        '        try:\n'
        '            with open(f"/proc/{pid}/status", encoding="ascii", errors="ignore") as f:\n'
        '                for line in f:\n'
        '                    if line.startswith("VmRSS:"):\n'
        '                        rss_kb = int(line.split()[1])\n'
        '                        break\n'
        '        except (OSError, ValueError, IndexError):\n'
        '            pass\n'
        '        if rss_kb is None:\n'
        '            try:\n'
        '                with open(f"/proc/{pid}/statm", encoding="ascii", errors="ignore") as f:\n'
        '                    parts = f.read().split()\n'
        '                if len(parts) >= 2:\n'
        '                    rss_kb = int(parts[1]) * page_kb\n'
        '            except (OSError, ValueError, IndexError):\n'
        '                pass\n'
        '        if rss_kb is not None:\n'
        '            total_kb += rss_kb\n'
        '    return total_kb\n'
        'def _wait_with_rss_watchdog(proc, *, timeout, memory_mb):\n'
        '    deadline = time.monotonic() + float(timeout)\n'
        '    limit_kb = int(memory_mb) * 1024\n'
        '    while True:\n'
        '        rc = proc.poll()\n'
        '        if rc is not None:\n'
        '            return rc\n'
        '        if _tree_rss_kb(proc.pid) > limit_kb:\n'
        '            with contextlib.suppress(ProcessLookupError, OSError):\n'
        '                os.killpg(proc.pid, signal.SIGKILL)\n'
        '            with contextlib.suppress(Exception):\n'
        '                proc.wait(timeout=5)\n'
        '            return 137\n'
        '        remaining = deadline - time.monotonic()\n'
        '        if remaining <= 0:\n'
        '            rc = proc.poll()\n'
        '            if rc is not None:\n'
        '                return rc\n'
        '            with contextlib.suppress(ProcessLookupError, OSError):\n'
        '                os.killpg(proc.pid, signal.SIGKILL)\n'
        '            with contextlib.suppress(Exception):\n'
        '                proc.wait(timeout=5)\n'
        '            return 124\n'
        '        try:\n'
        '            return proc.wait(timeout=min(0.15, remaining))\n'
        '        except subprocess.TimeoutExpired:\n'
        '            pass\n'
        'process = None\n'
        'def _terminate(signum, _frame):\n'
        '    if process is not None and process.poll() is None:\n'
        '        with contextlib.suppress(ProcessLookupError, OSError):\n'
        '            os.killpg(process.pid, signal.SIGKILL)\n'
        '        with contextlib.suppress(Exception):\n'
        '            process.wait(timeout=5)\n'
        '    raise SystemExit(128 + signum)\n'
        'signal.signal(signal.SIGTERM, _terminate)\n'
        'signal.signal(signal.SIGINT, _terminate)\n'
        'if hasattr(signal, "SIGHUP"):\n'
        '    signal.signal(signal.SIGHUP, _terminate)\n'
        f'launcher_dir = Path({str(directory)!r})\n'
        'with contextlib.suppress(OSError):\n'
        '    (launcher_dir / "launcher.pid").write_text(f"{os.getpid()}\\n", encoding="ascii")\n'
        f'delegated_root = {delegated_cg_str!r}\n'
        'cg_child = None\n'
        'if delegated_root:\n'
        '    with contextlib.suppress(OSError):\n'
        '        root_path = Path(delegated_root)\n'
        '        with contextlib.suppress(OSError):\n'
        '            (root_path / "cgroup.subtree_control").write_text("+memory +pids +cpu\\n", encoding="ascii")\n'
        '        candidate = root_path / f"vidcraft-{os.getpid()}"\n'
        '        candidate.mkdir(exist_ok=True)\n'
        f'        with contextlib.suppress(OSError): (candidate / "memory.max").write_text("{int(memory_mb) * 1024 * 1024}\\n", encoding="ascii")\n'
        f'        with contextlib.suppress(OSError): (candidate / "pids.max").write_text("{int(max_processes)}\\n", encoding="ascii")\n'
        f'        with contextlib.suppress(OSError): (candidate / "cpu.max").write_text("{int(cpu_quota_pct) * 1000} 100000\\n", encoding="ascii")\n'
        '        cg_child = candidate\n'
        'try:\n'
        '    process = subprocess.Popen(argv, pass_fds=tuple(inherited_fds), start_new_session=True)\n'
        '    with contextlib.suppress(OSError):\n'
        '        (launcher_dir / "browser.pgid").write_text(f"{process.pid}\\n", encoding="ascii")\n'
        '    if cg_child is not None:\n'
        '        with contextlib.suppress(OSError):\n'
        '            (cg_child / "cgroup.procs").write_text(f"{process.pid}\\n", encoding="ascii")\n'
        '    for _fd in inherited_fds:\n'
        '        with contextlib.suppress(OSError):\n'
        '            os.close(_fd)\n'
        f'    status = _wait_with_rss_watchdog(process, timeout={int(wall_seconds)}, memory_mb={int(memory_mb)})\n'
        'finally:\n'
        '    if process is not None and process.poll() is None:\n'
        '        with contextlib.suppress(ProcessLookupError, OSError):\n'
        '            os.killpg(process.pid, signal.SIGKILL)\n'
        '        with contextlib.suppress(Exception):\n'
        '            process.wait(timeout=5)\n'
        '    if cg_child is not None:\n'
        '        with contextlib.suppress(OSError):\n'
        '            cg_child.rmdir()\n'
        'raise SystemExit(status)\n',
        encoding='utf-8',
        newline='\n',
    )
    launcher.chmod(0o700)
    return launcher

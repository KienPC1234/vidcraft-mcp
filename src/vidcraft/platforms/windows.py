"""Windows-specific path conventions, process control, and filesystem behavior."""
from __future__ import annotations

import ctypes
import errno
import getpass
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any, BinaryIO

JOB_OBJECT_LIMIT_JOB_TIME = 0x00000004
JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JobObjectExtendedLimitInformation = 9

PROCESS_TERMINATE = 0x0001
PROCESS_VM_READ = 0x0010
PROCESS_SET_QUOTA = 0x0100
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class IO_COUNTERS(ctypes.Structure):
    """Win32 IO_COUNTERS structure."""

    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    """Win32 JOBOBJECT_BASIC_LIMIT_INFORMATION structure."""

    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    """Win32 JOBOBJECT_EXTENDED_LIMIT_INFORMATION structure."""

    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    """Win32 PROCESS_MEMORY_COUNTERS structure."""

    _fields_ = [
        ("cb", ctypes.c_uint32),
        ("PageFaultCount", ctypes.c_uint32),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def _load_kernel32() -> Any:
    windll = getattr(ctypes, "windll", None)
    if sys.platform != "win32" or windll is None:
        raise OSError("Win32 kernel32 API is only available on Windows")
    kernel32 = windll.kernel32
    _configure_kernel32(kernel32)
    return kernel32


def _configure_psapi(psapi: Any) -> Any:
    fn = getattr(psapi, "GetProcessMemoryInfo", None)
    if fn is not None and type(fn).__module__.startswith("ctypes"):
        fn.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
            wintypes.DWORD,
        ]
        fn.restype = wintypes.BOOL
    return psapi


def _load_psapi() -> Any:
    windll = getattr(ctypes, "windll", None)
    if sys.platform != "win32" or windll is None:
        raise OSError("Win32 psapi API is only available on Windows")
    return _configure_psapi(windll.psapi)


def _configure_kernel32(kernel32: Any) -> Any:
    specs: tuple[tuple[str, list[Any], Any], ...] = (
        ("CreateJobObjectW", [wintypes.LPVOID, wintypes.LPCWSTR], wintypes.HANDLE),
        (
            "SetInformationJobObject",
            [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD],
            wintypes.BOOL,
        ),
        ("AssignProcessToJobObject", [wintypes.HANDLE, wintypes.HANDLE], wintypes.BOOL),
        ("TerminateJobObject", [wintypes.HANDLE, wintypes.UINT], wintypes.BOOL),
        ("OpenProcess", [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
        ("CloseHandle", [wintypes.HANDLE], wintypes.BOOL),
        ("GetLastError", [], wintypes.DWORD),
        (
            "K32GetProcessMemoryInfo",
            [wintypes.HANDLE, ctypes.POINTER(PROCESS_MEMORY_COUNTERS), wintypes.DWORD],
            wintypes.BOOL,
        ),
    )
    for name, argtypes, restype in specs:
        fn = getattr(kernel32, name, None)
        if fn is not None and type(fn).__module__.startswith("ctypes"):
            fn.argtypes = argtypes
            fn.restype = restype
    return kernel32


def _win32_error(kernel32: Any, message: str) -> OSError:
    get_last_error = getattr(kernel32, "GetLastError", None)
    code = int(get_last_error()) if callable(get_last_error) else 0
    return OSError(f"{message} (winerror={code})")


class WindowsJobObject:
    """Win32 Job Object for process-tree containment and memory/process/CPU limits."""

    def __init__(
        self,
        *,
        memory_mb: int | None = None,
        max_processes: int | None = None,
        cpu_sec: int | float | None = None,
        kill_on_close: bool = True,
        kernel32: Any | None = None,
    ) -> None:
        if memory_mb is not None and (isinstance(memory_mb, bool) or memory_mb <= 0):
            raise ValueError("memory_mb must be a positive integer")
        if max_processes is not None and (isinstance(max_processes, bool) or max_processes <= 0):
            raise ValueError("max_processes must be a positive integer")
        if cpu_sec is not None and (
            isinstance(cpu_sec, bool)
            or not isinstance(cpu_sec, (int, float))
            or not math.isfinite(cpu_sec)
            or cpu_sec <= 0
        ):
            raise ValueError("cpu_sec must be a positive finite number")
        self._kernel32 = _configure_kernel32(kernel32) if kernel32 is not None else _load_kernel32()
        handle = self._kernel32.CreateJobObjectW(None, None)
        if not handle:
            raise _win32_error(self._kernel32, "CreateJobObjectW failed")
        self._handle: int | None = int(handle)
        try:
            info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            flags = 0
            if kill_on_close:
                flags |= JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if memory_mb is not None:
                flags |= JOB_OBJECT_LIMIT_JOB_MEMORY
                info.JobMemoryLimit = int(memory_mb) * 1024 * 1024
            if max_processes is not None:
                flags |= JOB_OBJECT_LIMIT_ACTIVE_PROCESS
                info.BasicLimitInformation.ActiveProcessLimit = int(max_processes)
            if cpu_sec is not None:
                flags |= JOB_OBJECT_LIMIT_JOB_TIME
                info.BasicLimitInformation.PerJobUserTimeLimit = max(1, int(round(float(cpu_sec) * 10_000_000)))
            info.BasicLimitInformation.LimitFlags = flags
            if flags:
                ok = self._kernel32.SetInformationJobObject(
                    self._handle,
                    JobObjectExtendedLimitInformation,
                    ctypes.byref(info),
                    ctypes.sizeof(info),
                )
                if not ok:
                    raise _win32_error(self._kernel32, "SetInformationJobObject failed")
        except BaseException:
            self.close()
            raise

    @property
    def handle(self) -> int | None:
        return self._handle

    def assign(self, proc: subprocess.Popen[Any] | int) -> None:
        """Assign a ``Popen`` process or numeric PID to this Job Object."""
        if self._handle is None:
            raise RuntimeError("WindowsJobObject is closed")
        if isinstance(proc, bool):
            raise TypeError("proc must be a subprocess.Popen instance or integer PID")
        if isinstance(proc, int):
            self.assign_pid(proc)
            return
        raw_handle = getattr(proc, "_handle", None)
        if raw_handle:
            ok = self._kernel32.AssignProcessToJobObject(self._handle, int(raw_handle))
            if not ok:
                raise _win32_error(self._kernel32, "AssignProcessToJobObject failed")
            return
        self.assign_pid(int(proc.pid))

    def assign_pid(self, pid: int) -> None:
        """Open a process by PID and assign it to this Job Object."""
        if self._handle is None:
            raise RuntimeError("WindowsJobObject is closed")
        if pid <= 0:
            raise ValueError("pid must be a positive integer")
        proc_handle = self._kernel32.OpenProcess(
            PROCESS_SET_QUOTA | PROCESS_TERMINATE,
            False,
            int(pid),
        )
        if not proc_handle:
            raise _win32_error(self._kernel32, f"OpenProcess({pid}) failed")
        try:
            ok = self._kernel32.AssignProcessToJobObject(self._handle, int(proc_handle))
            if not ok:
                raise _win32_error(self._kernel32, "AssignProcessToJobObject failed")
        finally:
            self._kernel32.CloseHandle(int(proc_handle))

    def terminate(self, exit_code: int = 1) -> None:
        """Terminate all processes currently assigned to this Job Object."""
        if self._handle is None:
            raise RuntimeError("WindowsJobObject is closed")
        ok = self._kernel32.TerminateJobObject(self._handle, int(exit_code))
        if not ok:
            raise _win32_error(self._kernel32, "TerminateJobObject failed")

    def close(self) -> None:
        """Close the Job Object handle (idempotent)."""
        if self._handle is not None:
            handle = self._handle
            self._handle = None
            self._kernel32.CloseHandle(handle)

    def __enter__(self) -> WindowsJobObject:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


def process_rss_mb(
    pid: int,
    *,
    kernel32: Any | None = None,
    psapi: Any | None = None,
) -> float | None:
    """Measure process working-set RSS in MiB via Win32 ``GetProcessMemoryInfo``."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None
    if kernel32 is None:
        try:
            kernel32 = _load_kernel32()
        except OSError:
            return None
    else:
        _configure_kernel32(kernel32)
    proc_handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not proc_handle:
        proc_handle = kernel32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
    if not proc_handle:
        return None
    try:
        counters = PROCESS_MEMORY_COUNTERS(cb=ctypes.sizeof(PROCESS_MEMORY_COUNTERS))
        # Prefer the supplied kernel32's K32 export (also what unit fakes
        # provide); fall back to psapi only when K32 is unavailable.
        get_mem = getattr(kernel32, "K32GetProcessMemoryInfo", None)
        if not callable(get_mem):
            get_mem = (
                getattr(_configure_psapi(psapi), "GetProcessMemoryInfo", None)
                if psapi is not None else None
            )
        if not callable(get_mem) and sys.platform == "win32":
            try:
                get_mem = getattr(_load_psapi(), "GetProcessMemoryInfo", None)
            except OSError:
                get_mem = None
        if not callable(get_mem):
            return None
        ok = get_mem(int(proc_handle), ctypes.byref(counters), ctypes.sizeof(counters))
        if not ok:
            return None
        return float(counters.WorkingSetSize) / (1024.0 * 1024.0)
    finally:
        kernel32.CloseHandle(int(proc_handle))


def windows_isolation_probe(
    *,
    advapi32: Any | None = None,
    userenv: Any | None = None,
) -> dict[str, Any]:
    """Probe Windows containment APIs without claiming unshipped AppContainer sandboxing."""
    windll = getattr(ctypes, "windll", None)
    if advapi32 is None and sys.platform == "win32" and windll is not None:
        try:
            advapi32 = windll.advapi32
        except OSError:
            advapi32 = None
    if userenv is None and sys.platform == "win32" and windll is not None:
        try:
            userenv = windll.userenv
        except OSError:
            userenv = None

    restricted_token_api = getattr(advapi32, "CreateRestrictedToken", None) is not None if advapi32 is not None else False
    appcontainer_api = getattr(userenv, "CreateAppContainerProfile", None) is not None if userenv is not None else False
    return {
        "platform": "win32" if (sys.platform == "win32" or advapi32 is not None or userenv is not None) else sys.platform,
        "job_object_containment": True,
        "restricted_token_api": bool(restricted_token_api),
        "appcontainer_api": bool(appcontainer_api),
        "appcontainer_browser_sandbox": False,
        "reason": (
            "WindowsJobObject handles child process-tree termination, memory, active-process, "
            "and CPU time limits; AppContainer browser launching is not implemented"
        ),
    }


_WIN_PRINCIPAL_RE = re.compile(
    r"^(?:"
    r"S-1-\d+(?:-\d+)*"
    r"|(?:[A-Za-z0-9._][A-Za-z0-9._ -]{0,63}\\)[A-Za-z0-9._$][A-Za-z0-9._$ -]{0,103}"
    r"|[A-Za-z0-9._][A-Za-z0-9._$-]{0,63}@[A-Za-z0-9][A-Za-z0-9.-]{0,127}"
    r"|[A-Za-z0-9._$][A-Za-z0-9._$ -]{0,103}"
    r")\Z"
)


def _resolve_system32_exe(exe_name: str) -> str | None:
    """Resolve a Windows system executable from System32 before falling back to PATH."""
    for root_var in ("SystemRoot", "WINDIR"):
        root = os.environ.get(root_var, "").strip()
        if root:
            candidate = Path(root) / "System32" / exe_name
            if candidate.is_file():
                return str(candidate)
    stem = exe_name[:-4] if exe_name.lower().endswith(".exe") else exe_name
    return shutil.which(exe_name) or shutil.which(stem)


def restrict_temp_dir_acl(
    path: Path | str,
    *,
    user: str | None = None,
    icacls_bin: str | None = None,
) -> bool:
    """Restrict a Windows temporary directory ACL to the current user and SYSTEM."""
    target = Path(path).resolve()
    if not target.is_dir():
        raise FileNotFoundError(f"directory does not exist: {target}")
    if sys.platform != "win32":
        return False
    icacls = icacls_bin or _resolve_system32_exe("icacls.exe")
    if not icacls:
        return False
    principal = (user if user is not None else (os.environ.get("USERNAME") or getpass.getuser())).strip()
    if not principal or not _WIN_PRINCIPAL_RE.match(principal):
        raise ValueError("invalid Windows principal name")
    try:
        proc = subprocess.run(
            [
                icacls,
                str(target),
                "/inheritance:r",
                "/grant:r",
                f"{principal}:(OI)(CI)F",
                "SYSTEM:(OI)(CI)F",
            ],
            capture_output=True,
            text=True,
            timeout=10,
            shell=False,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def kill_process_tree(proc: subprocess.Popen[Any]) -> None:
    """Terminate a Windows process and all descendants via fixed-argv ``taskkill``."""
    if proc.poll() is not None:
        return
    taskkill = _resolve_system32_exe("taskkill.exe") or "taskkill"
    try:
        subprocess.run(
            [taskkill, "/PID", str(int(proc.pid)), "/T", "/F"],
            capture_output=True,
            timeout=10,
            shell=False,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass
    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass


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

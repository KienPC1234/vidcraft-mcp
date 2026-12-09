"""W12-02: Windows Job Object, process RSS, taskkill tree, npm shims, and fail-closed checks."""
from __future__ import annotations

import ctypes
import errno
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path
from types import SimpleNamespace

import pytest

from vidcraft import platforms
from vidcraft.codevideo import runtime
from vidcraft.domain.errors import DomainError
from vidcraft.platforms import windows
from vidcraft.render.browser_executor import isolation_capabilities, resolve_browser_sandbox


class _FakeKernel32:
    JOB_HANDLE = 0x0000012380001001
    PROC_HANDLE = 0x00007FF880002002

    def __init__(self, *, fail_on: str | None = None, rss_bytes: int = 64 * 1024 * 1024) -> None:
        self.fail_on = fail_on
        self.rss_bytes = rss_bytes
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self.last_limit_info: windows.JOBOBJECT_EXTENDED_LIMIT_INFORMATION | None = None
        self.last_error = 5

    def CreateJobObjectW(self, sec_attrs: object, name: object) -> int:
        self.calls.append(("CreateJobObjectW", (sec_attrs, name)))
        return 0 if self.fail_on == "CreateJobObjectW" else self.JOB_HANDLE

    def SetInformationJobObject(
        self, handle: int, info_class: int, info_ptr: object, info_len: int,
    ) -> int:
        self.calls.append(("SetInformationJobObject", (handle, info_class, info_len)))
        if self.fail_on == "SetInformationJobObject":
            return 0
        raw_ptr = ctypes.cast(info_ptr, ctypes.POINTER(windows.JOBOBJECT_EXTENDED_LIMIT_INFORMATION))  # type: ignore[arg-type]
        copied = windows.JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        ctypes.memmove(ctypes.byref(copied), raw_ptr, ctypes.sizeof(copied))
        self.last_limit_info = copied
        return 1

    def OpenProcess(self, access: int, inherit: bool, pid: int) -> int:
        self.calls.append(("OpenProcess", (access, inherit, pid)))
        return 0 if self.fail_on == "OpenProcess" else self.PROC_HANDLE

    def AssignProcessToJobObject(self, job: int, proc_handle: int) -> int:
        self.calls.append(("AssignProcessToJobObject", (job, proc_handle)))
        return 0 if self.fail_on == "AssignProcessToJobObject" else 1

    def TerminateJobObject(self, job: int, exit_code: int) -> int:
        self.calls.append(("TerminateJobObject", (job, exit_code)))
        return 0 if self.fail_on == "TerminateJobObject" else 1

    def CloseHandle(self, handle: int) -> int:
        self.calls.append(("CloseHandle", (handle,)))
        return 1

    def GetLastError(self) -> int:
        return self.last_error

    def K32GetProcessMemoryInfo(self, proc_handle: int, counters_ptr: object, size: int) -> int:
        self.calls.append(("K32GetProcessMemoryInfo", (proc_handle, size)))
        if self.fail_on == "GetProcessMemoryInfo":
            return 0
        ptr = ctypes.cast(counters_ptr, ctypes.POINTER(windows.PROCESS_MEMORY_COUNTERS))  # type: ignore[arg-type]
        ptr.contents.WorkingSetSize = self.rss_bytes
        return 1


def test_windows_job_object_lifecycle_and_limits() -> None:
    k32 = _FakeKernel32()
    high_proc_handle = 0x00007FF880003003
    with windows.WindowsJobObject(
        memory_mb=512,
        max_processes=16,
        kill_on_close=True,
        kernel32=k32,
    ) as job:
        assert job.handle == _FakeKernel32.JOB_HANDLE
        info = k32.last_limit_info
        assert info is not None
        expected_flags = (
            windows.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            | windows.JOB_OBJECT_LIMIT_JOB_MEMORY
            | windows.JOB_OBJECT_LIMIT_ACTIVE_PROCESS
        )
        assert info.BasicLimitInformation.LimitFlags == expected_flags
        assert info.JobMemoryLimit == 512 * 1024 * 1024
        assert info.BasicLimitInformation.ActiveProcessLimit == 16

        fake_proc_with_handle = SimpleNamespace(pid=42, _handle=high_proc_handle)
        job.assign(fake_proc_with_handle)  # type: ignore[arg-type]
        assert ("AssignProcessToJobObject", (_FakeKernel32.JOB_HANDLE, high_proc_handle)) in k32.calls

        job.assign(777)
        assert ("OpenProcess", (windows.PROCESS_SET_QUOTA | windows.PROCESS_TERMINATE, False, 777)) in k32.calls
        assert ("AssignProcessToJobObject", (_FakeKernel32.JOB_HANDLE, _FakeKernel32.PROC_HANDLE)) in k32.calls
        assert ("CloseHandle", (_FakeKernel32.PROC_HANDLE,)) in k32.calls

        job.terminate(exit_code=9)
        assert ("TerminateJobObject", (_FakeKernel32.JOB_HANDLE, 9)) in k32.calls

    assert job.handle is None
    assert ("CloseHandle", (_FakeKernel32.JOB_HANDLE,)) in k32.calls
    # Idempotent close
    job.close()
    assert k32.calls.count(("CloseHandle", (_FakeKernel32.JOB_HANDLE,))) == 1


def test_win32_ctypes_argtypes_and_restype_configured() -> None:
    cfunc = ctypes.CFUNCTYPE(ctypes.c_int)
    dummy_k32 = SimpleNamespace(
        CreateJobObjectW=cfunc(lambda: 0),
        SetInformationJobObject=cfunc(lambda: 0),
        AssignProcessToJobObject=cfunc(lambda: 0),
        TerminateJobObject=cfunc(lambda: 0),
        OpenProcess=cfunc(lambda: 0),
        CloseHandle=cfunc(lambda: 0),
        GetLastError=cfunc(lambda: 0),
        K32GetProcessMemoryInfo=cfunc(lambda: 0),
    )
    dummy_psapi = SimpleNamespace(GetProcessMemoryInfo=cfunc(lambda: 0))

    windows._configure_kernel32(dummy_k32)
    windows._configure_psapi(dummy_psapi)

    assert dummy_k32.CreateJobObjectW.restype is wintypes.HANDLE
    assert dummy_k32.CreateJobObjectW.argtypes == [wintypes.LPVOID, wintypes.LPCWSTR]
    assert dummy_k32.SetInformationJobObject.restype is wintypes.BOOL
    assert dummy_k32.SetInformationJobObject.argtypes == [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    assert dummy_k32.AssignProcessToJobObject.restype is wintypes.BOOL
    assert dummy_k32.AssignProcessToJobObject.argtypes == [wintypes.HANDLE, wintypes.HANDLE]
    assert dummy_k32.TerminateJobObject.restype is wintypes.BOOL
    assert dummy_k32.TerminateJobObject.argtypes == [wintypes.HANDLE, wintypes.UINT]
    assert dummy_k32.OpenProcess.restype is wintypes.HANDLE
    assert dummy_k32.OpenProcess.argtypes == [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    assert dummy_k32.CloseHandle.restype is wintypes.BOOL
    assert dummy_k32.CloseHandle.argtypes == [wintypes.HANDLE]
    assert dummy_k32.K32GetProcessMemoryInfo.restype is wintypes.BOOL
    assert dummy_psapi.GetProcessMemoryInfo.restype is wintypes.BOOL
    assert dummy_k32.K32GetProcessMemoryInfo.argtypes[0] is wintypes.HANDLE
    assert dummy_psapi.GetProcessMemoryInfo.argtypes[0] is wintypes.HANDLE
    assert dummy_k32.K32GetProcessMemoryInfo.argtypes[2] is wintypes.DWORD
    assert dummy_psapi.GetProcessMemoryInfo.argtypes[2] is wintypes.DWORD


def test_windows_job_object_failures_and_non_windows_guard() -> None:
    if sys.platform != "win32":
        with pytest.raises(OSError):
            windows.WindowsJobObject()

    with pytest.raises(ValueError):
        windows.WindowsJobObject(memory_mb=0, kernel32=_FakeKernel32())
    with pytest.raises(ValueError):
        windows.WindowsJobObject(max_processes=0, kernel32=_FakeKernel32())

    with pytest.raises(OSError):
        windows.WindowsJobObject(kernel32=_FakeKernel32(fail_on="CreateJobObjectW"))

    k32_set_fail = _FakeKernel32(fail_on="SetInformationJobObject")
    with pytest.raises(OSError):
        windows.WindowsJobObject(memory_mb=128, kernel32=k32_set_fail)
    assert ("CloseHandle", (_FakeKernel32.JOB_HANDLE,)) in k32_set_fail.calls

    job = windows.WindowsJobObject(kernel32=_FakeKernel32(fail_on="AssignProcessToJobObject"))
    with pytest.raises(OSError):
        job.assign(100)
    job.close()

    with pytest.raises(RuntimeError):
        job.assign(100)


def test_windows_process_rss_mb_and_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    k32 = _FakeKernel32(rss_bytes=96 * 1024 * 1024)
    assert windows.process_rss_mb(1234, kernel32=k32) == pytest.approx(96.0)
    assert windows.process_rss_mb(0, kernel32=k32) is None
    assert windows.process_rss_mb(-1, kernel32=k32) is None
    assert windows.process_rss_mb(1234, kernel32=_FakeKernel32(fail_on="OpenProcess")) is None
    assert windows.process_rss_mb(1234, kernel32=_FakeKernel32(fail_on="GetProcessMemoryInfo")) is None

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(windows, "process_rss_mb", lambda pid: 42.5 if pid == 99 else None)
    assert platforms.process_rss_mb(99) == 42.5


def test_windows_kill_process_tree_and_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[tuple[list[str], dict[str, object]]] = []

    def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        ran.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(windows.shutil, "which", lambda _name: "C:\\Windows\\System32\\taskkill.exe")
    monkeypatch.setattr(windows.subprocess, "run", fake_run)

    killed = {"called": False}
    proc = SimpleNamespace(
        pid=4321,
        poll=lambda: None,
        kill=lambda: killed.__setitem__("called", True),
    )

    monkeypatch.setattr(sys, "platform", "win32")
    platforms.kill_process_tree(proc)  # type: ignore[arg-type]
    assert len(ran) == 1
    assert ran[0][0] == ["C:\\Windows\\System32\\taskkill.exe", "/PID", "4321", "/T", "/F"]
    assert ran[0][1]["shell"] is False
    assert killed["called"] is True  # fallback kill invoked because fake poll() stays None


def test_resolve_npm_tool_and_replace_with_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    modules = tmp_path / "node_modules"
    tw_cli = modules / "@tailwindcss" / "cli" / "dist" / "index.mjs"
    tw_cli.parent.mkdir(parents=True)
    tw_cli.write_text("export {};\n", encoding="utf-8")

    monkeypatch.setattr(windows.shutil, "which", lambda name: "node.exe" if name == "node.exe" else None)
    assert windows.resolve_npm_tool(tmp_path / "tailwindcss.cmd", modules) == ["node.exe", str(tw_cli)]

    esbuild_exe = modules / "esbuild" / "node_modules" / "@esbuild" / "win32-x64" / "esbuild.exe"
    esbuild_exe.parent.mkdir(parents=True)
    esbuild_exe.write_bytes(b"exe")
    monkeypatch.setattr(windows.platform, "machine", lambda: "AMD64")
    assert windows.resolve_npm_tool(tmp_path / "esbuild.cmd", modules) == [str(esbuild_exe)]

    with pytest.raises(FileNotFoundError):
        windows.resolve_npm_tool(tmp_path / "unknown.cmd", modules)

    # replace_with_retry retries EACCES / sharing violations and succeeds
    src = tmp_path / "src.tmp"
    dst = tmp_path / "dst.bin"
    src.write_bytes(b"payload")
    attempts = {"n": 0}
    real_replace = windows.os.replace

    def flaky_replace(a: Path, b: Path) -> None:
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise OSError(errno.EACCES, "sharing violation")
        real_replace(a, b)

    monkeypatch.setattr(windows.os, "replace", flaky_replace)
    monkeypatch.setattr(windows.time, "sleep", lambda _s: None)
    windows.replace_with_retry(src, dst)
    assert attempts["n"] == 3
    assert dst.read_bytes() == b"payload"


def test_windows_capabilities_and_fail_closed_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    assert runtime.SANDBOX_CANDIDATES["win32"] == ()
    probe = runtime.probe_render(platform="win32")
    assert probe["sandbox"] is None
    assert "appcontainer" in probe["reason"].lower()

    caps = isolation_capabilities("win32")
    assert caps["platform"] == "win32"
    assert caps["process_containment"]["enforced"] is False
    assert caps["process_containment"]["appcontainer"] is False
    assert caps["process_containment"]["job_object"] is True
    assert caps["network_isolation"]["enforced"] is False
    assert caps["filesystem_isolation"]["enforced"] is False
    assert caps["driver_isolation"] == "host_process_scrubbed_env"

    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(DomainError) as caught:
        resolve_browser_sandbox(policy="ISOLATION_REQUIRED")
    assert caught.value.payload["code"] == "SANDBOX_UNAVAILABLE"

    profile, report = resolve_browser_sandbox(policy="ISOLATION_BEST_EFFORT")
    assert profile is None
    assert report["enforced"] is False
    assert report["limitation"]

"""W13-01: Cross-platform Windows Job Object CPU limits, ACLs, probes, and fail-closed checks."""
from __future__ import annotations

import ctypes
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from vidcraft.domain.errors import DomainError
from vidcraft.platforms import windows
from vidcraft.render.browser_executor import isolation_capabilities, resolve_browser_sandbox
from vidcraft.settings import Settings


class _FakeKernel32:
    JOB_HANDLE = 0x0000012380001001

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self.last_limit_info: windows.JOBOBJECT_EXTENDED_LIMIT_INFORMATION | None = None

    def CreateJobObjectW(self, sec_attrs: object, name: object) -> int:
        self.calls.append(("CreateJobObjectW", (sec_attrs, name)))
        return self.JOB_HANDLE

    def SetInformationJobObject(
        self, handle: int, info_class: int, info_ptr: object, info_len: int,
    ) -> int:
        self.calls.append(("SetInformationJobObject", (handle, info_class, info_len)))
        raw_ptr = ctypes.cast(info_ptr, ctypes.POINTER(windows.JOBOBJECT_EXTENDED_LIMIT_INFORMATION))  # type: ignore[arg-type]
        copied = windows.JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        ctypes.memmove(ctypes.byref(copied), raw_ptr, ctypes.sizeof(copied))
        self.last_limit_info = copied
        return 1

    def CloseHandle(self, handle: int) -> int:
        self.calls.append(("CloseHandle", (handle,)))
        return 1

    def GetLastError(self) -> int:
        return 0


def test_windows_job_object_cpu_limit_and_validation() -> None:
    k32 = _FakeKernel32()
    with windows.WindowsJobObject(
        memory_mb=256,
        max_processes=8,
        cpu_sec=5,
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
            | windows.JOB_OBJECT_LIMIT_JOB_TIME
        )
        assert info.BasicLimitInformation.LimitFlags == expected_flags
        assert info.JobMemoryLimit == 256 * 1024 * 1024
        assert info.BasicLimitInformation.ActiveProcessLimit == 8
        assert info.BasicLimitInformation.PerJobUserTimeLimit == 50_000_000

    k32_frac = _FakeKernel32()
    with windows.WindowsJobObject(cpu_sec=0.5, kill_on_close=False, kernel32=k32_frac):
        info_frac = k32_frac.last_limit_info
        assert info_frac is not None
        assert info_frac.BasicLimitInformation.LimitFlags == windows.JOB_OBJECT_LIMIT_JOB_TIME
        assert info_frac.BasicLimitInformation.PerJobUserTimeLimit == 5_000_000

    for bad_cpu in (0, -2, True, float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError):
            windows.WindowsJobObject(cpu_sec=bad_cpu, kernel32=_FakeKernel32())


def test_windows_isolation_probe_with_mocked_apis() -> None:
    full = windows.windows_isolation_probe(
        advapi32=SimpleNamespace(CreateRestrictedToken=object()),
        userenv=SimpleNamespace(CreateAppContainerProfile=object()),
    )
    assert full["platform"] == "win32"
    assert full["job_object_containment"] is True
    assert full["restricted_token_api"] is True
    assert full["appcontainer_api"] is True
    assert full["appcontainer_browser_sandbox"] is False

    minimal = windows.windows_isolation_probe(
        advapi32=SimpleNamespace(),
        userenv=SimpleNamespace(),
    )
    assert minimal["job_object_containment"] is True
    assert minimal["restricted_token_api"] is False
    assert minimal["appcontainer_api"] is False
    assert minimal["appcontainer_browser_sandbox"] is False


def test_restrict_temp_dir_acl_mocked_win32(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing = tmp_path / "missing"
    with pytest.raises(FileNotFoundError):
        windows.restrict_temp_dir_acl(missing)

    target = tmp_path / "sbx_tmp"
    target.mkdir()

    if sys.platform != "win32":
        assert windows.restrict_temp_dir_acl(target) is False

    ran: list[tuple[list[str], dict[str, object]]] = []

    def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        ran.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(windows.shutil, "which", lambda name: "C:\\Windows\\System32\\icacls.exe" if name == "icacls" else None)
    monkeypatch.setattr(windows.subprocess, "run", fake_run)

    assert windows.restrict_temp_dir_acl(target, user="alice") is True
    assert len(ran) == 1
    assert ran[0][0] == [
        "C:\\Windows\\System32\\icacls.exe",
        str(target.resolve()),
        "/inheritance:r",
        "/grant:r",
        "alice:(OI)(CI)F",
        "SYSTEM:(OI)(CI)F",
    ]
    assert ran[0][1]["shell"] is False

    for valid_principal in ("alice", "CORP\\alice.smith", "NT AUTHORITY\\SYSTEM", "alice@example.com", "S-1-5-18"):
        assert windows.restrict_temp_dir_acl(target, user=valid_principal) is True

    for bad_principal in ("", "-alice", "*S-1-5-18", "alice:F", "bad\nuser", "alice\x00", "alice\"x"):
        with pytest.raises(ValueError):
            windows.restrict_temp_dir_acl(target, user=bad_principal)

    # SystemRoot\System32 takes precedence over PATH to prevent CWD hijacking
    win_root = tmp_path / "WinRoot"
    sys32 = win_root / "System32"
    sys32.mkdir(parents=True)
    sys32_icacls = sys32 / "icacls.exe"
    sys32_icacls.write_bytes(b"exe")
    sys32_taskkill = sys32 / "taskkill.exe"
    sys32_taskkill.write_bytes(b"exe")
    monkeypatch.setenv("SystemRoot", str(win_root))
    monkeypatch.setattr(windows.shutil, "which", lambda _name: "C:\\Hijack\\evil.exe")
    ran.clear()
    assert windows.restrict_temp_dir_acl(target, user="alice") is True
    assert ran[0][0][0] == str(sys32_icacls)

    ran.clear()
    fake_proc = SimpleNamespace(pid=4242, poll=lambda: None, kill=lambda: None)
    windows.kill_process_tree(fake_proc)  # type: ignore[arg-type]
    assert ran[0][0][0] == str(sys32_taskkill)

    monkeypatch.delenv("SystemRoot", raising=False)
    monkeypatch.setattr(windows.shutil, "which", lambda name: "C:\\Windows\\System32\\icacls.exe" if name in ("icacls", "icacls.exe") else None)
    monkeypatch.setattr(
        windows.subprocess,
        "run",
        lambda argv, **kwargs: subprocess.CompletedProcess(argv, 5),
    )
    assert windows.restrict_temp_dir_acl(target, user="alice") is False


def test_win32_capabilities_and_trust_tiers_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    caps = isolation_capabilities("win32")
    assert caps["platform"] == "win32"
    assert caps["process_containment"]["enforced"] is False
    assert caps["process_containment"]["appcontainer"] is False
    assert caps["network_isolation"]["enforced"] is False
    assert caps["filesystem_isolation"]["enforced"] is False
    assert caps["driver_containment"] == {
        "env_scrubbed": True,
        "prlimit_bounded": False,
        "process_group_cleanup": False,
        "os_namespace_sandboxed": False,
    }
    assert caps["windows_probe"]["target_platform"] == "win32"
    assert caps["windows_probe"]["host_platform"] == sys.platform.lower()
    assert caps["windows_probe"]["appcontainer_browser_sandbox"] is False
    assert caps["windows_probe"]["job_object_containment"] is True
    assert "outside managed chromium" in caps["driver_isolation_detail"].lower()
    assert "bwrap" not in caps["driver_isolation_detail"].lower()

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("VIDCRAFT_BROWSER_ISOLATION", raising=False)
    monkeypatch.delenv("VIDCRAFT_UNTRUSTED_ISOLATION", raising=False)

    with pytest.raises(DomainError) as req_err:
        resolve_browser_sandbox(policy="ISOLATION_REQUIRED")
    assert req_err.value.payload["code"] == "SANDBOX_UNAVAILABLE"

    for tier in ("draft", "external"):
        with pytest.raises(DomainError) as tier_err:
            resolve_browser_sandbox(Settings(), trust_tier=tier)  # type: ignore[arg-type]
        assert tier_err.value.payload["code"] == "SANDBOX_UNAVAILABLE"

    profile, report = resolve_browser_sandbox(Settings(), trust_tier="approved")
    assert profile is None
    assert report["policy"] == "ISOLATION_BEST_EFFORT"
    assert report["trust_tier"] == "approved"
    assert report["enforced"] is False

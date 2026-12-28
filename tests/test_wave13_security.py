"""W13-01: Production Linux security closeout, driver containment, RSS watchdog, and trust tiers."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from types import SimpleNamespace

import pytest

from vidcraft.codevideo import runtime
from vidcraft.domain.errors import DomainError
from vidcraft.platforms.chromium_linux import (
    _probe_delegated_cgroup,
    delegated_cgroup_dir,
    make_launcher,
    userns_available,
)
from vidcraft.render.browser_executor import (
    BrowserExecutor,
    Rational,
    SandboxProfile,
    enforce_browser_sandbox,
    isolation_capabilities,
    resolve_browser_sandbox,
)
from vidcraft.settings import Settings


def _linux_bwrap_ready() -> bool:
    if not sys.platform.startswith("linux") or getattr(os, "geteuid", lambda: 0)() == 0:
        return False
    if not runtime.probe_render().get("configured"):
        return False
    if shutil.which("bwrap") is None or shutil.which("prlimit") is None:
        return False
    return userns_available()


requires_linux_isolation = pytest.mark.skipif(
    not _linux_bwrap_ready(),
    reason="Real Linux non-root bwrap+prlimit+userns+managed Chromium isolation unavailable",
)


def _descendant_pids(root_pid: int) -> list[int]:
    children: dict[int, list[int]] = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text(encoding="ascii", errors="ignore")
            rp = stat.rfind(")")
            ppid = int(stat[rp + 2 :].split()[1])
            children.setdefault(ppid, []).append(int(entry.name))
        except (OSError, ValueError, IndexError):
            continue
    out: list[int] = []
    stack = list(children.get(root_pid, []))
    while stack:
        pid = stack.pop()
        out.append(pid)
        stack.extend(children.get(pid, []))
    return out


def _descendant_chrome_pids(*, include_chromium: bool = False) -> list[int]:
    prefixes = ("chrome", "chromium") if include_chromium else ("chrome",)
    pids: list[int] = []
    for pid in _descendant_pids(os.getpid()):
        comm_path = Path("/proc") / str(pid) / "comm"
        try:
            comm = comm_path.read_text(encoding="ascii", errors="ignore").strip()
        except OSError:
            continue
        if comm.startswith(prefixes):
            pids.append(pid)
    return pids


def _descendant_driver_pids() -> list[int]:
    pids: list[int] = []
    for pid in _descendant_pids(os.getpid()):
        cmdline_path = Path("/proc") / str(pid) / "cmdline"
        try:
            cmdline = cmdline_path.read_bytes()
        except OSError:
            continue
        if b"playwright/driver" in cmdline:
            pids.append(pid)
    return pids


def _wait_until_no_descendants(
    *,
    include_chromium: bool = False,
    include_driver: bool = False,
    timeout: float = 5.0,
) -> list[int]:
    """Bound the kernel teardown grace period after process-group SIGKILL."""
    deadline = time.monotonic() + timeout
    while True:
        leftover = _descendant_chrome_pids(include_chromium=include_chromium)
        if include_driver:
            leftover += _descendant_driver_pids()
        if not leftover or time.monotonic() >= deadline:
            return leftover
        time.sleep(0.05)


def _proc_environ(pid: int) -> dict[str, str]:
    raw = (Path("/proc") / str(pid) / "environ").read_bytes()
    env: dict[str, str] = {}
    for item in raw.split(b"\x00"):
        if b"=" in item:
            k, v = item.split(b"=", 1)
            env[k.decode("utf-8", errors="replace")] = v.decode("utf-8", errors="replace")
    return env


def _parse_limits(pid: int) -> dict[str, tuple[str, str]]:
    text = (Path("/proc") / str(pid) / "limits").read_text(encoding="ascii", errors="ignore")
    parsed: dict[str, tuple[str, str]] = {}
    for line in text.splitlines()[1:]:
        parts = [seg.strip() for seg in line.split("  ") if seg.strip()]
        if len(parts) >= 3:
            parsed[parts[0]] = (parts[1], parts[2])
    return parsed


def test_settings_untrusted_isolation_and_trust_tier_resolution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("VIDCRAFT_BROWSER_ISOLATION", raising=False)
    monkeypatch.delenv("VIDCRAFT_UNTRUSTED_ISOLATION", raising=False)
    settings = Settings()
    assert settings.browser_isolation == "ISOLATION_BEST_EFFORT"
    assert settings.untrusted_isolation == "ISOLATION_REQUIRED"

    monkeypatch.setenv("VIDCRAFT_UNTRUSTED_ISOLATION", "ISOLATION_BEST_EFFORT")
    assert Settings().untrusted_isolation == "ISOLATION_BEST_EFFORT"

    monkeypatch.setenv("VIDCRAFT_UNTRUSTED_ISOLATION", "INVALID")
    with pytest.raises(DomainError) as invalid_err:
        Settings()
    assert invalid_err.value.payload["code"] == "POLICY"
    monkeypatch.delenv("VIDCRAFT_UNTRUSTED_ISOLATION", raising=False)

    with pytest.raises(DomainError) as tier_err:
        resolve_browser_sandbox(settings, trust_tier="unknown")  # type: ignore[arg-type]
    assert tier_err.value.payload["code"] == "POLICY"

    # When isolation is unavailable, draft/external tiers fail closed by default
    monkeypatch.setattr("vidcraft.render.browser_executor.which", lambda _name: None)
    for tier in ("draft", "external"):
        with pytest.raises(DomainError) as caught:
            resolve_browser_sandbox(settings, trust_tier=tier)  # type: ignore[arg-type]
        assert caught.value.payload["code"] == "SANDBOX_UNAVAILABLE"

    # Approved tier falls back under ISOLATION_BEST_EFFORT when bwrap is missing
    profile, report = resolve_browser_sandbox(settings, trust_tier="approved")
    assert profile is None
    assert report["enforced"] is False
    assert report["policy"] == "ISOLATION_BEST_EFFORT"
    assert report["trust_tier"] == "approved"

    # Explicit dev opt-out via VIDCRAFT_BROWSER_ISOLATION=TRUSTED_LOCAL_ONLY applies unless require_os_isolation=True
    monkeypatch.setenv("VIDCRAFT_BROWSER_ISOLATION", "TRUSTED_LOCAL_ONLY")
    dev_profile, dev_report = resolve_browser_sandbox(Settings(), trust_tier="draft")
    assert dev_profile is None
    assert dev_report["policy"] == "TRUSTED_LOCAL_ONLY"
    assert dev_report["trust_tier"] == "draft"
    assert dev_report["enforced"] is False

    with pytest.raises(DomainError) as req_err:
        resolve_browser_sandbox(Settings(), require_os_isolation=True, trust_tier="draft")
    assert req_err.value.payload["code"] == "SANDBOX_UNAVAILABLE"

    # Explicit non-required policy cannot weaken settings.browser_isolation == ISOLATION_REQUIRED
    monkeypatch.delenv("VIDCRAFT_BROWSER_ISOLATION", raising=False)
    strict_settings = Settings(browser_isolation="ISOLATION_REQUIRED")
    with pytest.raises(DomainError) as weaken_err:
        resolve_browser_sandbox(strict_settings, policy="ISOLATION_BEST_EFFORT")
    assert weaken_err.value.payload["code"] == "SANDBOX_UNAVAILABLE"

    # Invalid VIDCRAFT_BROWSER_ISOLATION is rejected even when policy= is passed
    monkeypatch.setenv("VIDCRAFT_BROWSER_ISOLATION", "BOGUS_MODE")
    with pytest.raises(DomainError) as bad_env_err:
        resolve_browser_sandbox(Settings(), policy="ISOLATION_BEST_EFFORT")
    assert bad_env_err.value.payload["code"] == "POLICY"
    with pytest.raises(DomainError) as bad_env_enforce:
        enforce_browser_sandbox(SandboxProfile(helper="none", policy="TRUSTED_LOCAL_ONLY"), Settings())
    assert bad_env_enforce.value.payload["code"] == "POLICY"
    monkeypatch.delenv("VIDCRAFT_BROWSER_ISOLATION", raising=False)

    # enforce_browser_sandbox(..., trust_tier="external") refuses helper="none" and fails closed
    with pytest.raises(DomainError) as ext_none_err:
        enforce_browser_sandbox(
            SandboxProfile(helper="none", policy="TRUSTED_LOCAL_ONLY"),
            Settings(),
            trust_tier="external",
        )
    assert ext_none_err.value.payload["code"] == "SANDBOX_UNAVAILABLE"
    with pytest.raises(DomainError) as ext_bwrap_err:
        enforce_browser_sandbox(
            SandboxProfile(helper="bwrap", policy="ISOLATION_REQUIRED"),
            Settings(),
            trust_tier="external",
        )
    assert ext_bwrap_err.value.payload["code"] == "SANDBOX_UNAVAILABLE"

    # Fallback alignment: explicit helper="bwrap" + TRUSTED_LOCAL_ONLY on missing-bwrap host returns sandbox=None
    aligned_sbx, aligned_rep = enforce_browser_sandbox(
        SandboxProfile(helper="bwrap", policy="TRUSTED_LOCAL_ONLY"),
        Settings(),
        trust_tier="approved",
    )
    assert aligned_sbx is None
    assert aligned_rep["enforced"] is False
    assert aligned_rep["helper"] == "none"


def test_userns_missing_bwrap_and_root_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    if not sys.platform.startswith("linux"):
        pytest.skip("Linux only")

    # 1. Disabled user namespaces fail closed with clear SANDBOX_UNAVAILABLE
    monkeypatch.setenv("VIDCRAFT_TEST_DISABLE_USERNS", "1")
    assert userns_available() is False
    with pytest.raises(DomainError) as userns_err:
        resolve_browser_sandbox(policy="ISOLATION_REQUIRED")
    assert userns_err.value.payload["code"] == "SANDBOX_UNAVAILABLE"
    assert "user namespace" in userns_err.value.payload["message"].lower()

    caps_no_userns = isolation_capabilities("linux")
    assert caps_no_userns["process_containment"]["enforced"] is False
    assert caps_no_userns["process_containment"]["userns_available"] is False

    fake_bin = tmp_path / "chrome"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    fake_bin.chmod(0o755)
    comp = tmp_path / "comp"
    comp.mkdir()
    if shutil.which("bwrap") and shutil.which("prlimit") and os.geteuid() != 0:
        with pytest.raises(DomainError) as launcher_err:
            make_launcher(
                tmp_path,
                fake_bin,
                comp,
                cpu_sec=30,
                max_processes=256,
                max_file_mb=64,
                wall_seconds=10,
            )
        assert launcher_err.value.payload["code"] == "SANDBOX_UNAVAILABLE"

    monkeypatch.delenv("VIDCRAFT_TEST_DISABLE_USERNS", raising=False)

    # 2. Missing bwrap fails closed
    monkeypatch.setattr("vidcraft.render.browser_executor.which", lambda _name: None)
    with pytest.raises(DomainError) as bwrap_err:
        resolve_browser_sandbox(policy="ISOLATION_REQUIRED")
    assert bwrap_err.value.payload["code"] == "SANDBOX_UNAVAILABLE"

    # 3. Simulated root fails closed
    monkeypatch.undo()
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    with pytest.raises(DomainError) as root_err:
        resolve_browser_sandbox(policy="ISOLATION_REQUIRED")
    assert root_err.value.payload["code"] == "SANDBOX_UNAVAILABLE"


def test_delegated_cgroup_v2_probe_respects_disable_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _probe_delegated_cgroup.cache_clear()
    monkeypatch.setenv("VIDCRAFT_DISABLE_CGROUP", "1")
    assert delegated_cgroup_dir() is None
    monkeypatch.delenv("VIDCRAFT_DISABLE_CGROUP", raising=False)
    res = delegated_cgroup_dir()
    assert res is None or res.is_dir()

    if not sys.platform.startswith("linux"):
        return

    cg_root = tmp_path / "cgroup"
    cg_root.mkdir()

    # 1. Reject traversal ("..") in /proc/self/cgroup
    proc_trav = tmp_path / "proc_trav"
    proc_trav.write_text("0::/../../escape\n", encoding="utf-8")
    assert delegated_cgroup_dir(proc_cgroup=proc_trav, cgroup_root=cg_root) is None

    # 2. Reject symlink components
    real_target = tmp_path / "outside"
    real_target.mkdir()
    sym_cg = cg_root / "sym_slice"
    sym_cg.symlink_to(real_target)
    proc_sym = tmp_path / "proc_sym"
    proc_sym.write_text("0::/sym_slice\n", encoding="utf-8")
    assert delegated_cgroup_dir(proc_cgroup=proc_sym, cgroup_root=cg_root) is None

    # 3. Missing memory.max in child cgroup (EBUSY / ENOENT simulation) returns None
    busy_cg = cg_root / "busy"
    busy_cg.mkdir()
    (busy_cg / "cgroup.controllers").write_text("cpu memory pids\n", encoding="ascii")
    (busy_cg / "cgroup.procs").write_text("", encoding="ascii")
    (busy_cg / "cgroup.subtree_control").write_text("memory pids cpu\n", encoding="ascii")
    proc_busy = tmp_path / "proc_busy"
    proc_busy.write_text("0::/busy\n", encoding="utf-8")
    _probe_delegated_cgroup.cache_clear()
    assert delegated_cgroup_dir(proc_cgroup=proc_busy, cgroup_root=cg_root) is None

    # 4. When child cgroup gets writable memory.max/pids.max/cpu.max, probe succeeds
    orig_mkdir = Path.mkdir

    def fake_mkdir(self: Path, *args: object, **kwargs: object) -> None:
        orig_mkdir(self, *args, **kwargs)  # type: ignore[arg-type]
        if self.name.startswith(".vidcraft-cg-probe-"):
            (self / "memory.max").write_text("max\n", encoding="ascii")
            (self / "pids.max").write_text("max\n", encoding="ascii")
            (self / "cpu.max").write_text("max 100000\n", encoding="ascii")

    monkeypatch.setattr(Path, "mkdir", fake_mkdir)
    _probe_delegated_cgroup.cache_clear()
    ok_dir = delegated_cgroup_dir(proc_cgroup=proc_busy, cgroup_root=cg_root)
    assert ok_dir == busy_cg.resolve()
    _probe_delegated_cgroup.cache_clear()


def test_driver_cleanup_on_base_exception_and_already_reaped_proc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    comp = tmp_path / "comp"
    comp.mkdir()
    (comp / "index.html").write_text(
        "<!doctype html><body><script>window.VidCraft={seek:()=>{}};</script></body>",
        encoding="utf-8",
    )

    executor = BrowserExecutor(
        comp,
        "index.html",
        width=32,
        height=32,
        fps=Rational(num=30, den=1),
    )
    shutdown_calls = {"count": 0}
    orig_shutdown = executor._shutdown

    def spy_shutdown() -> None:
        shutdown_calls["count"] += 1
        orig_shutdown()

    monkeypatch.setattr(executor, "_shutdown", spy_shutdown)
    monkeypatch.setattr(
        "playwright.sync_api.sync_playwright",
        lambda: SimpleNamespace(start=lambda: (_ for _ in ()).throw(KeyboardInterrupt())),
    )
    with pytest.raises(KeyboardInterrupt):
        executor.start()
    assert shutdown_calls["count"] == 1

    # Already-reaped _driver_proc must NOT be signaled via os.kill / os.killpg
    kill_calls: list[tuple[str, int]] = []
    monkeypatch.setattr(os, "kill", lambda pid, _sig: kill_calls.append(("kill", pid)))
    if hasattr(os, "killpg"):
        monkeypatch.setattr(os, "killpg", lambda pgid, _sig: kill_calls.append(("killpg", pgid)))
    executor._driver_proc = SimpleNamespace(returncode=0)
    executor._driver_pid = 999999
    executor._driver_pgid = 999999
    executor._kill_driver_process_group()
    assert kill_calls == []


@requires_linux_isolation
def test_driver_containment_and_real_chromium_under_bwrap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from playwright._impl import _driver as pw_driver
    from playwright._impl import transport as pw_transport

    orig_driver_compute = pw_driver.compute_driver_executable
    orig_transport_compute = pw_transport.compute_driver_executable

    comp = tmp_path / "comp"
    comp.mkdir()
    (comp / "index.html").write_text(
        """<!doctype html><html><body style="margin:0;background:transparent">
        <div style="width:48px;height:48px;background:#12aa34"></div>
        <script>window.VidCraft = { seek: () => {} };</script>
        </body></html>""",
        encoding="utf-8",
    )

    monkeypatch.setenv("OPENAI_API_KEY", "sk-w13-secret-key")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws-w13-secret")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")

    caps = isolation_capabilities()
    assert caps["driver_containment"] == {
        "env_scrubbed": True,
        "prlimit_bounded": True,
        "process_group_cleanup": True,
        "os_namespace_sandboxed": False,
    }

    profile, report = resolve_browser_sandbox(policy="ISOLATION_REQUIRED", wall_seconds=60)
    assert profile is not None
    assert report["enforced"] is True
    assert report["trust_tier"] == "approved"

    executor = BrowserExecutor(
        comp,
        "index.html",
        width=64,
        height=64,
        fps=Rational(num=30, den=1),
        sandbox=profile,
    )
    executor.start()
    try:
        # Playwright hooks must be restored immediately after start()
        assert pw_driver.compute_driver_executable is orig_driver_compute
        assert pw_transport.compute_driver_executable is orig_transport_compute

        frame = executor.render(0)
        assert len(frame.rgba) == 64 * 64 * 4

        assert executor._driver_pid is not None
        assert executor._driver_pgid is not None
        assert executor._driver_pgid != os.getpgrp()

        driver_env = _proc_environ(executor._driver_pid)
        assert "OPENAI_API_KEY" not in driver_env
        assert "AWS_SECRET_ACCESS_KEY" not in driver_env
        assert "HTTP_PROXY" not in driver_env
        assert "HTTPS_PROXY" not in driver_env

        driver_limits = _parse_limits(executor._driver_pid)
        assert driver_limits["Max cpu time"][1] != "unlimited"
        assert driver_limits["Max processes"][1] != "unlimited"
        assert driver_limits["Max file size"][1] != "unlimited"
        assert driver_limits["Max open files"][1] != "unlimited"

        descendants = _descendant_pids(os.getpid())
        chrome_pids = [
            pid
            for pid in descendants
            if (Path("/proc") / str(pid) / "comm").exists()
            and (Path("/proc") / str(pid) / "comm").read_text(encoding="ascii", errors="ignore").strip().startswith("chrome")
        ]
        assert chrome_pids, "expected live Chromium processes inside bwrap"
        for cpid in chrome_pids:
            climits = _parse_limits(cpid)
            assert climits["Max address space"] == ("unlimited", "unlimited")
            assert climits["Max cpu time"][1] != "unlimited"

        driver_pid = executor._driver_pid
        # Simulate driver.stop() failure to verify process-group teardown kills driver cleanly
        assert executor._driver is not None
        monkeypatch.setattr(executor._driver, "stop", lambda: (_ for _ in ()).throw(RuntimeError("stop failed")))
    finally:
        executor.close()

    # Wait briefly for kernel process teardown
    deadline = time.monotonic() + 3.0
    while Path(f"/proc/{driver_pid}").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not Path(f"/proc/{driver_pid}").exists()
    assert not _wait_until_no_descendants()


@requires_linux_isolation
def test_non_systemd_fallback_and_active_rss_watchdog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VIDCRAFT_DISABLE_CGROUP", "1")
    profile, report = resolve_browser_sandbox(Settings(), trust_tier="draft", wall_seconds=60)
    assert profile is not None
    assert report["enforced"] is True
    assert report["cgroup"] is False
    assert report["limits"] == "prlimit+rss_watchdog"
    assert report["trust_tier"] == "draft"
    assert report["capabilities"]["resource_budgeting"]["mode"] == "prlimit+rss_watchdog"

    comp = tmp_path / "comp"
    comp.mkdir()
    (comp / "index.html").write_text(
        "<!doctype html><html><body style='margin:0;background:transparent'>"
        "<div style='width:32px;height:32px;background:#ff2200'></div>"
        "<script>window.VidCraft={seek:()=>{}};</script></body></html>",
        encoding="utf-8",
    )
    with BrowserExecutor(
        comp,
        "index.html",
        width=48,
        height=48,
        fps=Rational(num=30, den=1),
        sandbox=profile,
    ) as executor:
        res = executor.render(0)
        assert len(res.rgba) == 48 * 48 * 4

    # Direct RSS watchdog test: allocate 128 MiB inside a 32 MiB limit launcher
    from playwright._impl._driver import compute_driver_executable

    sys_python = Path("/usr/bin/python3")
    if sys_python.exists():
        target_bin = sys_python
        args = [
            "-c",
            "import time; b = bytearray(128 * 1024 * 1024); b[::4096] = b'x' * (len(b) // 4096); time.sleep(15)",
        ]
    else:
        node_bin, _cli_js = compute_driver_executable()
        target_bin = Path(node_bin)
        args = ["-e", "const b = Buffer.alloc(128 * 1024 * 1024, 1); setTimeout(() => {}, 15000);"]

    launcher = make_launcher(
        tmp_path,
        target_bin,
        comp,
        cpu_sec=30,
        max_processes=profile.max_processes,
        max_file_mb=64,
        wall_seconds=15,
        memory_mb=32,
        use_cgroup=False,
    )
    started = time.monotonic()
    proc = subprocess.run(
        [str(launcher), *args],
        capture_output=True,
        timeout=10,
        shell=False,
    )
    elapsed = time.monotonic() - started
    assert proc.returncode == 137
    assert elapsed < 5.0
    assert not [
        pid
        for pid in _descendant_pids(os.getpid())
        if (Path("/proc") / str(pid) / "cmdline").exists()
        and b"128 * 1024 * 1024" in (Path("/proc") / str(pid) / "cmdline").read_bytes()
    ]


@requires_linux_isolation
def test_hostile_negative_controls_and_timeout_cleanup(tmp_path: Path) -> None:
    sentinel = tmp_path / "outside_secret.txt"
    sentinel.write_text("DO_NOT_READ", encoding="utf-8")

    comp = tmp_path / "hostile"
    comp.mkdir()
    (comp / "index.html").write_text(
        f"""<!doctype html><html><body><script>
        window.__probe = {{}};
        window.VidCraft = {{
            seek: async () => {{
                for (const [k, u] of [
                    ["etc_passwd", "file:///etc/passwd"],
                    ["sentinel", {sentinel.as_uri()!r}],
                    ["https", "https://example.com/"]
                ]) {{
                    try {{
                        const r = await fetch(u);
                        window.__probe[k] = "open:" + r.status;
                    }} catch (e) {{
                        window.__probe[k] = "blocked";
                    }}
                }}
                try {{
                    const ws = new WebSocket("wss://example.com/");
                    await new Promise((resolve) => {{
                        ws.onerror = () => {{ window.__probe.ws = "blocked"; resolve(); }};
                        ws.onclose = () => {{ window.__probe.ws = "blocked"; resolve(); }};
                        setTimeout(() => {{ window.__probe.ws = "timeout"; resolve(); }}, 1000);
                    }});
                }} catch (e) {{
                    window.__probe.ws = "blocked";
                }}
            }}
        }};
        </script></body></html>""",
        encoding="utf-8",
    )

    profile, _ = resolve_browser_sandbox(policy="ISOLATION_REQUIRED", wall_seconds=30)
    with BrowserExecutor(
        comp,
        "index.html",
        width=48,
        height=48,
        fps=Rational(num=30, den=1),
        sandbox=profile,
    ) as executor:
        executor.render(0)
        probe = executor.evaluate("window.__probe")
        assert probe["etc_passwd"] == "blocked"
        assert probe["sentinel"] == "blocked"
        assert probe["https"] == "blocked"
        assert probe["ws"] == "blocked"

    # Infinite JS loop killed on timeout with zero orphan Chromium/driver processes
    hang_comp = tmp_path / "hang"
    hang_comp.mkdir()
    (hang_comp / "hang.html").write_text(
        "<!doctype html><body><script>window.VidCraft={seek:()=>{while(true){}}};</script></body>",
        encoding="utf-8",
    )
    short_profile, _ = resolve_browser_sandbox(policy="ISOLATION_REQUIRED", wall_seconds=2)
    with BrowserExecutor(
        hang_comp,
        "hang.html",
        width=48,
        height=48,
        fps=Rational(num=30, den=1),
        timeout_ms=2000,
        sandbox=short_profile,
    ) as hang_exec:
        with pytest.raises(DomainError) as err_caught:
            hang_exec.render(0)
        assert err_caught.value.payload["code"] == "BROWSER_RENDER_FAILED"

    assert not _wait_until_no_descendants(include_chromium=True, include_driver=True)

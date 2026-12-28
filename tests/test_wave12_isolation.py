"""W12-01: Production Linux Chromium isolation, policy resolution, budgets, and cleanup."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from vidcraft import platforms
from vidcraft.app.codevideo import preview_codevideo
from vidcraft.codevideo import runtime
from vidcraft.codevideo.composition import Composition, Layer, Scene
from vidcraft.codevideo.package import build_package, inspect_package
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.errors import DomainError
from vidcraft.platforms.chromium_linux import cgroup_scope_available, make_launcher
from vidcraft.render.browser_executor import (
    BrowserExecutor,
    Rational,
    SandboxProfile,
    isolation_capabilities,
    resolve_browser_sandbox,
)
from vidcraft.render.browser_thumbnail import (
    BrowserThumbnailSource,
    BrowserThumbnailSpec,
    render_browser_thumbnail,
)
from vidcraft.render.scene_runtime import (
    CompositionSession,
    SceneRenderContext,
    composition_cache_key,
    render_composition_frame,
)
from vidcraft.render.vcm_frame_fx import (
    FrameEffectSpec,
    FrameInput,
    clear_frame_fx_cache,
    render_frame_effect,
)
from vidcraft.settings import Settings


@pytest.fixture(autouse=True)
def _drain_preview_pool():
    """Ensure warm pooled preview Chromium sessions from prior tests do not skew /proc checks."""
    from vidcraft.render.codevideo_render import close_preview_browser_pool

    close_preview_browser_pool()
    yield
    close_preview_browser_pool()


def _linux_bwrap_ready() -> bool:
    if not sys.platform.startswith("linux") or getattr(os, "geteuid", lambda: 0)() == 0:
        return False
    if not runtime.probe_render().get("configured"):
        return False
    bwrap = shutil.which("bwrap")
    prlimit = shutil.which("prlimit")
    if not bwrap or not prlimit:
        return False
    try:
        probe = subprocess.run(
            [
                bwrap,
                "--unshare-all",
                "--unshare-user",
                "--disable-userns",
                "--ro-bind",
                "/",
                "/",
                "--",
                sys.executable,
                "-I",
                "-c",
                "pass",
            ],
            capture_output=True,
            timeout=10,
            shell=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return probe.returncode == 0


requires_linux_isolation = pytest.mark.skipif(
    not _linux_bwrap_ready(),
    reason="Real Linux non-root bwrap+prlimit+managed Chromium isolation unavailable",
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


def _proc_environ(pid: int) -> dict[str, str]:
    raw = (Path("/proc") / str(pid) / "environ").read_bytes()
    env: dict[str, str] = {}
    for item in raw.split(b"\x00"):
        if b"=" in item:
            k, v = item.split(b"=", 1)
            env[k.decode("utf-8", errors="replace")] = v.decode("utf-8", errors="replace")
    return env


def _write_vcm_source(root: Path, html: str, module_id: str = "org.vidcraft.tests.w12") -> Path:
    (root / "src").mkdir(parents=True, exist_ok=True)
    manifest = {
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": module_id,
        "version": "0.1.0",
        "runtime": {"type": "browser-html", "entry": "src/index.html"},
        "canvas": {
            "width": 160,
            "height": 90,
            "fps": {"num": 30, "den": 1},
            "duration_frames": 10,
        },
        "entrypoints": [
            {
                "id": "scene",
                "role": "scene",
                "entry": "src/index.html",
                "output_ports": [{"name": "rgba", "type": "video_frame"}],
            }
        ],
        "media_bindings": [],
        "dependencies": [],
        "assets": [],
        "capabilities": ["rgba-output"],
        "license": "Apache-2.0",
    }
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (root / "src" / "index.html").write_text(html, encoding="utf-8")
    return root


# --- policy & capabilities -------------------------------------------------


def test_settings_browser_isolation_env_and_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VIDCRAFT_BROWSER_ISOLATION", raising=False)
    assert Settings().browser_isolation == "ISOLATION_BEST_EFFORT"

    for valid in ("ISOLATION_REQUIRED", "ISOLATION_BEST_EFFORT", "TRUSTED_LOCAL_ONLY"):
        monkeypatch.setenv("VIDCRAFT_BROWSER_ISOLATION", valid)
        assert Settings().browser_isolation == valid

    monkeypatch.setenv("VIDCRAFT_BROWSER_ISOLATION", "INVALID_MODE")
    with pytest.raises(DomainError) as caught:
        Settings()
    assert caught.value.payload["code"] == "POLICY"


def test_resolve_browser_sandbox_trusted_local_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VIDCRAFT_BROWSER_ISOLATION", "TRUSTED_LOCAL_ONLY")
    profile, report = resolve_browser_sandbox(Settings())
    assert profile is None
    assert report["policy"] == "TRUSTED_LOCAL_ONLY"
    assert report["enforced"] is False

    # require_os_isolation=True overrides TRUSTED_LOCAL_ONLY
    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(DomainError) as caught:
        resolve_browser_sandbox(Settings(), require_os_isolation=True)
    assert caught.value.payload["code"] == "SANDBOX_UNAVAILABLE"


def test_resolve_browser_sandbox_fail_closed_and_best_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Missing bwrap under ISOLATION_REQUIRED fails closed
    monkeypatch.setattr("vidcraft.render.browser_executor.which", lambda _name: None)
    with pytest.raises(DomainError) as caught:
        resolve_browser_sandbox(policy="ISOLATION_REQUIRED")
    assert caught.value.payload["code"] == "SANDBOX_UNAVAILABLE"

    # Missing bwrap under ISOLATION_BEST_EFFORT returns None + explicit limitation
    profile, report = resolve_browser_sandbox(policy="ISOLATION_BEST_EFFORT")
    assert profile is None
    assert report["enforced"] is False
    assert report["policy"] == "ISOLATION_BEST_EFFORT"
    assert report["limitation"]

    # Root user under ISOLATION_REQUIRED fails closed
    if sys.platform.startswith("linux"):
        monkeypatch.setattr(os, "geteuid", lambda: 0)
        with pytest.raises(DomainError) as root_err:
            resolve_browser_sandbox(policy="ISOLATION_REQUIRED")
        assert root_err.value.payload["code"] == "SANDBOX_UNAVAILABLE"


def test_isolation_capabilities_separates_layers() -> None:
    caps = isolation_capabilities()
    assert set(caps) >= {
        "browser_functionality",
        "process_containment",
        "network_isolation",
        "filesystem_isolation",
        "resource_budgeting",
        "driver_isolation",
    }
    assert caps["driver_isolation"] == "host_process_scrubbed_env"
    assert "outside" in caps["driver_isolation_detail"].lower()
    # bwrap is Linux-specific; verify the Linux contract explicitly regardless
    # of the host running the suite.
    linux_caps = isolation_capabilities("linux")
    assert "bwrap" in linux_caps["driver_isolation_detail"].lower()
    if sys.platform.startswith("linux"):
        assert "bwrap" in caps["driver_isolation_detail"].lower()
    else:
        assert "managed chromium" in caps["driver_isolation_detail"].lower()


def test_cgroup_scope_and_make_launcher_argv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    if not sys.platform.startswith("linux") or getattr(os, "geteuid", lambda: 0)() == 0:
        pytest.skip("Linux non-root required")
    if shutil.which("bwrap") is None or shutil.which("prlimit") is None:
        pytest.skip("bwrap and prlimit required")

    fake_browser = tmp_path / "chrome"
    fake_browser.write_text("#!/bin/sh\n", encoding="utf-8")
    fake_browser.chmod(0o755)
    comp = tmp_path / "comp"
    comp.mkdir()

    monkeypatch.setenv("VIDCRAFT_DISABLE_CGROUP", "1")
    assert cgroup_scope_available() is False
    launcher_no_cg = make_launcher(
        tmp_path,
        fake_browser,
        comp,
        cpu_sec=30,
        max_processes=256,
        max_file_mb=64,
        wall_seconds=12,
        memory_mb=768,
        cpu_quota_pct=150,
    )
    text_no_cg = launcher_no_cg.read_text(encoding="utf-8")
    assert "systemd-run" not in text_no_cg
    assert "timeout=12" in text_no_cg
    assert "os.killpg(process.pid, signal.SIGKILL)" in text_no_cg

    monkeypatch.delenv("VIDCRAFT_DISABLE_CGROUP", raising=False)
    if cgroup_scope_available():
        launcher_cg = make_launcher(
            tmp_path,
            fake_browser,
            comp,
            cpu_sec=30,
            max_processes=256,
            max_file_mb=64,
            wall_seconds=15,
            memory_mb=768,
            cpu_quota_pct=150,
        )
        text_cg = launcher_cg.read_text(encoding="utf-8")
        assert "systemd-run" in text_cg
        assert "MemoryMax=768M" in text_cg
        assert "TasksMax=256" in text_cg
        assert "CPUQuota=150%" in text_cg


# --- real isolated Chromium verification -----------------------------------


@requires_linux_isolation
def test_real_chromium_namespaces_capabilities_limits_and_driver_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    comp = tmp_path / "comp"
    comp.mkdir()
    (comp / "index.html").write_text(
        """<!doctype html><html><body style="margin:0;background:transparent">
        <div id="ok" style="width:40px;height:40px;background:#00ff00"></div>
        <script>window.VidCraft = { seek: () => {} };</script>
        </body></html>""",
        encoding="utf-8",
    )
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-secret-do-not-leak")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws-secret-value")

    profile, report = resolve_browser_sandbox(policy="ISOLATION_REQUIRED", wall_seconds=60)
    assert profile is not None
    assert report["enforced"] is True

    host_ns = {ns: os.readlink(f"/proc/self/ns/{ns}") for ns in ("mnt", "net", "pid", "user")}

    with BrowserExecutor(
        comp,
        "index.html",
        width=64,
        height=64,
        fps=Rational(num=30, den=1),
        sandbox=profile,
    ) as executor:
        result = executor.render(0)
        assert len(result.rgba) == 64 * 64 * 4

        descendants = _descendant_pids(os.getpid())
        chrome_pids = [
            pid
            for pid in descendants
            if (Path("/proc") / str(pid) / "comm").exists()
            and (Path("/proc") / str(pid) / "comm").read_text(encoding="ascii", errors="ignore").strip().startswith("chrome")
        ]
        assert chrome_pids, "expected live Chromium processes inside isolation"

        for cpid in chrome_pids:
            for ns, host_val in host_ns.items():
                assert os.readlink(f"/proc/{cpid}/ns/{ns}") != host_val, f"{ns} namespace not isolated"
            status_text = (Path("/proc") / str(cpid) / "status").read_text(encoding="ascii", errors="ignore")
            cap_eff = [line for line in status_text.splitlines() if line.startswith("CapEff:")]
            assert cap_eff == ["CapEff:\t0000000000000000"]

            net_lines = (Path("/proc") / str(cpid) / "net" / "dev").read_text(encoding="ascii", errors="ignore").splitlines()[2:]
            interfaces = [line.split(":", 1)[0].strip() for line in net_lines if ":" in line]
            assert interfaces == ["lo"]

            limits_text = (Path("/proc") / str(cpid) / "limits").read_text(encoding="ascii", errors="ignore")
            assert "Max cpu time" in limits_text
            assert "Max processes" in limits_text

            if report["cgroup"]:
                cgroup_text = (Path("/proc") / str(cpid) / "cgroup").read_text(encoding="utf-8", errors="ignore")
                assert ".scope" in cgroup_text

            cenv = _proc_environ(cpid)
            assert "OPENAI_API_KEY" not in cenv
            assert "HTTP_PROXY" not in cenv
            assert "HTTPS_PROXY" not in cenv
            assert "AWS_SECRET_ACCESS_KEY" not in cenv

        # Playwright Node driver stays outside bwrap, but must have scrubbed env
        node_pids = [
            pid
            for pid in descendants
            if (Path("/proc") / str(pid) / "cmdline").exists()
            and b"playwright/driver" in (Path("/proc") / str(pid) / "cmdline").read_bytes()
        ]
        assert node_pids, "expected Playwright Node driver process"
        for npid in node_pids:
            nenv = _proc_environ(npid)
            assert "OPENAI_API_KEY" not in nenv
            assert "HTTP_PROXY" not in nenv
            assert "HTTPS_PROXY" not in nenv
            assert "AWS_SECRET_ACCESS_KEY" not in nenv
            assert "PATH" in nenv
            assert "HOME" in nenv


@requires_linux_isolation
def test_hostile_composition_filesystem_and_network_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    outside_sentinel = tmp_path / "outside_sentinel.txt"
    outside_sentinel.write_text("TOP_SECRET_SENTINEL", encoding="utf-8")
    sibling_dir = tmp_path / "sibling_project"
    sibling_dir.mkdir()
    sibling_file = sibling_dir / "secret.json"
    sibling_file.write_text('{"secret": true}', encoding="utf-8")

    comp = tmp_path / "hostile"
    comp.mkdir()
    (comp / "index.html").write_text(
        f"""<!doctype html><html><body><script>
        window.__probe = {{}};
        async function runProbes() {{
            const probes = [
                ["etc_passwd", "file:///etc/passwd"],
                ["sentinel", {outside_sentinel.as_uri()!r}],
                ["sibling", {sibling_file.as_uri()!r}],
                ["https", "https://example.com/"],
            ];
            for (const [name, url] of probes) {{
                try {{
                    const res = await fetch(url);
                    window.__probe[name] = "open:" + res.status;
                }} catch (e) {{
                    window.__probe[name] = "blocked";
                }}
            }}
            try {{
                const xhr = new XMLHttpRequest();
                xhr.open("GET", "https://example.com/", false);
                xhr.send();
                window.__probe.xhr = "open:" + xhr.status;
            }} catch (e) {{
                window.__probe.xhr = "blocked";
            }}
            try {{
                const ws = new WebSocket("wss://example.com/");
                window.__probe.ws = "created";
                ws.close();
            }} catch (e) {{
                window.__probe.ws = "blocked";
            }}
        }}
        window.VidCraft = {{
            seek: async () => {{ await runProbes(); }}
        }};
        </script></body></html>""",
        encoding="utf-8",
    )
    monkeypatch.setenv("OPENAI_API_KEY", "sk-hostile-key")
    profile, _ = resolve_browser_sandbox(policy="ISOLATION_REQUIRED")
    with BrowserExecutor(
        comp,
        "index.html",
        width=64,
        height=64,
        fps=Rational(num=30, den=1),
        sandbox=profile,
    ) as executor:
        executor.render(0)
        results = executor.evaluate("window.__probe")
        assert results["etc_passwd"] == "blocked"
        assert results["sentinel"] == "blocked"
        assert results["sibling"] == "blocked"
        assert results["https"] == "blocked"
        assert results["xhr"] == "blocked"
        # WebSocket route immediately closes or blocks; no network path exists in netns
        assert results["ws"] in ("blocked", "created")


@requires_linux_isolation
def test_trust_revocation_cancellation_and_timeout_cleanup(tmp_path: Path) -> None:
    # 1. Trust revocation blocks reuse under ISOLATION_REQUIRED
    ws = tmp_path / "ws"
    ws.mkdir()
    settings = Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))
    source = _write_vcm_source(
        tmp_path / "mod",
        "<!doctype html><html><body style='margin:0;background:transparent'>"
        "<script>window.VidCraft={seek:()=>{}};</script></body></html>",
    )
    package = build_package(source, tmp_path / "mod.vcm")
    sha256 = inspect_package(package)["sha256"]
    store = TrustStore(tmp_path / "trust.json")
    store.approve(sha256, package_id="org.vidcraft.tests.w12")

    ok_res = preview_codevideo(settings, package, trust_store=store, require_os_isolation=True)
    assert ok_res["isolation"] == "linux-bwrap"
    assert ok_res["isolation_report"]["enforced"] is True

    store.revoke(sha256)
    with pytest.raises(DomainError) as revoked_err:
        preview_codevideo(settings, package, trust_store=store, require_os_isolation=True)
    assert revoked_err.value.payload["code"] == "VCM_UNTRUSTED"

    # 2. Cancellation tears down and raises CANCELLED with zero orphaned chrome
    comp = tmp_path / "cancel_comp"
    comp.mkdir()
    (comp / "index.html").write_text(
        "<!doctype html><body><script>window.VidCraft={seek:()=>{}};</script></body>",
        encoding="utf-8",
    )
    cancelled = False
    profile, _ = resolve_browser_sandbox(policy="ISOLATION_REQUIRED", wall_seconds=10)
    executor = BrowserExecutor(
        comp,
        "index.html",
        width=64,
        height=64,
        fps=Rational(num=30, den=1),
        sandbox=profile,
        cancel=lambda: cancelled,
    )
    executor.start()
    cancelled = True
    with pytest.raises(DomainError) as cancel_err:
        executor.render(0)
    assert cancel_err.value.payload["code"] == "CANCELLED"
    assert not [
        pid
        for pid in _descendant_pids(os.getpid())
        if (Path("/proc") / str(pid) / "comm").exists()
        and (Path("/proc") / str(pid) / "comm").read_text(encoding="ascii", errors="ignore").strip().startswith("chrome")
    ]

    # 3. Hung composition hits wall_seconds timeout and leaves zero orphaned chrome descendants
    hang_comp = tmp_path / "hang_comp"
    hang_comp.mkdir()
    (hang_comp / "hang.html").write_text(
        "<!doctype html><body><script>window.VidCraft={seek:()=>{while(true){}}};</script></body>",
        encoding="utf-8",
    )
    short_profile, _ = resolve_browser_sandbox(policy="ISOLATION_REQUIRED", wall_seconds=2)
    with BrowserExecutor(
        hang_comp,
        "hang.html",
        width=64,
        height=64,
        fps=Rational(num=30, den=1),
        timeout_ms=2000,
        sandbox=short_profile,
    ) as hang_exec:
        with pytest.raises(DomainError) as timeout_err:
            hang_exec.render(0)
        assert timeout_err.value.payload["code"] == "BROWSER_RENDER_FAILED"

    assert not [
        pid
        for pid in _descendant_pids(os.getpid())
        if (Path("/proc") / str(pid) / "comm").exists()
        and (Path("/proc") / str(pid) / "comm").read_text(encoding="ascii", errors="ignore").strip().startswith("chrome")
    ]


def test_failed_isolation_fails_closed_with_zero_output_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("VIDCRAFT_BROWSER_ISOLATION", "ISOLATION_REQUIRED")
    settings = Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))

    source = _write_vcm_source(
        tmp_path / "mod",
        "<!doctype html><body><script>window.VidCraft={seek:()=>{}};</script></body>",
    )
    package = build_package(source, tmp_path / "mod.vcm")
    sha = inspect_package(package)["sha256"]
    store = TrustStore(tmp_path / "trust.json")
    store.approve(sha, package_id="org.vidcraft.tests.w12")

    # Simulate missing bwrap and win32
    monkeypatch.setattr("vidcraft.render.browser_executor.which", lambda _name: None)
    with pytest.raises(DomainError) as err_preview:
        preview_codevideo(settings, package, trust_store=store)
    assert err_preview.value.payload["code"] == "SANDBOX_UNAVAILABLE"
    assert list(ws.rglob("*.png")) == []

    monkeypatch.setattr(sys, "platform", "win32")
    thumb_spec = BrowserThumbnailSpec(
        source=BrowserThumbnailSource(
            kind="html",
            document="<!doctype html><html><head></head><body>Hi</body></html>",
        ),
        width=64,
        height=64,
    )
    with pytest.raises(DomainError) as err_thumb:
        render_browser_thumbnail(thumb_spec, settings=settings)
    assert err_thumb.value.payload["code"] == "SANDBOX_UNAVAILABLE"

    frame = FrameInput(rgba=b"\xff\x00\x00\xff" * (8 * 8), width=8, height=8)
    with pytest.raises(DomainError) as err_fx:
        render_frame_effect(
            FrameEffectSpec(
                frame=frame,
                author_js="window.VidCraftFx={render:()=>{}};",
                cpu_fallback="fx.glow",
            ),
            settings=settings,
        )
    assert err_fx.value.payload["code"] == "SANDBOX_UNAVAILABLE"


@requires_linux_isolation
def test_agent_a_entrypoints_run_under_resolve_browser_sandbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VIDCRAFT_BROWSER_ISOLATION", "ISOLATION_REQUIRED")
    settings = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))
    profile, _ = resolve_browser_sandbox(settings)
    assert profile is not None

    # 1. browser_thumbnail
    thumb = render_browser_thumbnail(
        BrowserThumbnailSpec(
            source=BrowserThumbnailSource(
                kind="html",
                document=(
                    "<!doctype html><html><head></head>"
                    "<body style='margin:0;background:#112233'></body></html>"
                ),
            ),
            width=64,
            height=64,
        ),
        settings=settings,
    )
    assert thumb.width == 64 and thumb.height == 64 and len(thumb.image) > 0

    # 2. vcm_frame_fx
    frame = FrameInput(rgba=b"\x00\xff\x00\xff" * (16 * 16), width=16, height=16)
    fx = render_frame_effect(
        FrameEffectSpec(
            frame=frame,
            author_js=(
                "window.VidCraftFx={render:function(){"
                "var c=document.getElementById('vc-fx').getContext('2d');"
                "c.fillStyle='#ff0000';c.fillRect(0,0,16,16);}};"
            ),
        ),
        settings=settings,
    )
    assert fx.width == 16 and fx.height == 16 and fx.rgba[:4] == b"\xff\x00\x00\xff"

    # 3. scene_runtime
    comp = Composition(
        id="w12_scene",
        width=64,
        height=64,
        scenes=[
            Scene(
                id="s1",
                duration_frames=4,
                background="#0000ff",
                layers=[
                    Layer(
                        id="l1",
                        kind="component",
                        ref="TitleCard",
                        start_frame=0,
                        duration_frames=4,
                        params={"headline": "W12"},
                    )
                ],
            )
        ],
    )
    scene_res = render_composition_frame(
        comp,
        0,
        SceneRenderContext(sandbox=profile),
    )
    assert scene_res.scene_id == "s1"
    assert len(scene_res.frame.rgba) == 64 * 64 * 4


@requires_linux_isolation
def test_frame_fx_cache_separates_isolated_vs_unisolated_and_rejects_none_helper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_frame_fx_cache()
    frame = FrameInput(rgba=b"\x00\x00\xff\xff" * (16 * 16), width=16, height=16)
    spec = FrameEffectSpec(
        frame=frame,
        author_js=(
            "window.VidCraftFx={render:function(){"
            "var c=document.getElementById('vc-fx').getContext('2d');"
            "c.fillStyle='#00ff00';c.fillRect(0,0,16,16);}};"
        ),
    )

    monkeypatch.delenv("VIDCRAFT_BROWSER_ISOLATION", raising=False)
    trusted_settings = Settings(
        data_dir=tmp_path / "ws",
        allowed_roots=(tmp_path.resolve(),),
        browser_isolation="TRUSTED_LOCAL_ONLY",
    )
    required_settings = Settings(
        data_dir=tmp_path / "ws",
        allowed_roots=(tmp_path.resolve(),),
        browser_isolation="ISOLATION_REQUIRED",
    )

    unisolated = render_frame_effect(spec, settings=trusted_settings)
    assert unisolated.cache_hit is False

    # Same spec under ISOLATION_REQUIRED must NOT reuse the unisolated cache entry
    isolated = render_frame_effect(spec, settings=required_settings)
    assert isolated.cache_hit is False
    assert isolated.rgba[:4] == b"\x00\xff\x00\xff"

    # Second isolated render hits the isolated cache entry
    isolated_hit = render_frame_effect(spec, settings=required_settings)
    assert isolated_hit.cache_hit is True

    # Explicit SandboxProfile(helper="none") must be refused when ISOLATION_REQUIRED is active
    none_profile = SandboxProfile(helper="none", policy="TRUSTED_LOCAL_ONLY")
    with pytest.raises(DomainError) as fx_err:
        render_frame_effect(spec, sandbox=none_profile, settings=required_settings)
    assert fx_err.value.payload["code"] == "SANDBOX_UNAVAILABLE"

    thumb_spec = BrowserThumbnailSpec(
        source=BrowserThumbnailSource(
            kind="html",
            document="<!doctype html><html><head></head><body>Hi</body></html>",
        ),
        width=64,
        height=64,
    )
    with pytest.raises(DomainError) as thumb_err:
        render_browser_thumbnail(thumb_spec, sandbox=none_profile, settings=required_settings)
    assert thumb_err.value.payload["code"] == "SANDBOX_UNAVAILABLE"


@requires_linux_isolation
def test_scene_runtime_settings_enforcement_and_cache_isolation_separation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("VIDCRAFT_BROWSER_ISOLATION", raising=False)
    comp = Composition(
        id="w12_scene_cache",
        width=64,
        height=64,
        scenes=[
            Scene(
                id="s1",
                duration_frames=2,
                background="#112233",
                layers=[
                    Layer(
                        id="l1",
                        kind="component",
                        ref="TitleCard",
                        start_frame=0,
                        duration_frames=2,
                        params={"headline": "Cache"},
                    )
                ],
            )
        ],
    )
    cache_dir = tmp_path / "scene_cache"
    trusted_settings = Settings(
        data_dir=tmp_path / "ws",
        allowed_roots=(tmp_path.resolve(),),
        browser_isolation="TRUSTED_LOCAL_ONLY",
    )
    required_settings = Settings(
        data_dir=tmp_path / "ws",
        allowed_roots=(tmp_path.resolve(),),
        browser_isolation="ISOLATION_REQUIRED",
    )

    trusted_ctx = SceneRenderContext(cache_dir=cache_dir, settings=trusted_settings)
    required_ctx = SceneRenderContext(cache_dir=cache_dir, settings=required_settings)
    assert composition_cache_key(comp, trusted_ctx) != composition_cache_key(comp, required_ctx)

    # Render unisolated cache entry
    unisolated = render_composition_frame(comp, 0, trusted_ctx)
    assert len(unisolated.frame.rgba) == 64 * 64 * 4

    # Render isolated: must NOT hit unisolated disk cache and must run isolated
    with CompositionSession(comp, required_ctx) as iso_session:
        iso_frame = iso_session.render_frame(0)
        assert iso_session._executor is not None
        assert iso_frame.frame.png is not None
        sidecar = cache_dir / iso_session.cache_key / "isolation.json"
        assert sidecar.is_file()
        assert json.loads(sidecar.read_text(encoding="utf-8"))["enforced"] is True

    # Tampered/unisolated sidecar on the isolated cache key must invalidate the cache hit
    sidecar.write_text('{"enforced": false, "mode": "trusted_local_only"}', encoding="utf-8")
    with CompositionSession(comp, required_ctx) as iso_recheck:
        iso_recheck.render_frame(0)
        assert iso_recheck._executor is not None

    # Explicit SandboxProfile(helper="none") refused under settings=ISOLATION_REQUIRED (even without env var)
    none_profile = SandboxProfile(helper="none", policy="TRUSTED_LOCAL_ONLY")
    with pytest.raises(DomainError) as scene_err:
        CompositionSession(comp, required_ctx, sandbox=none_profile)
    assert scene_err.value.payload["code"] == "SANDBOX_UNAVAILABLE"

    # Missing bwrap with in-process Settings(browser_isolation="ISOLATION_REQUIRED") fails closed
    monkeypatch.setattr("vidcraft.render.browser_executor.which", lambda _name: None)
    with pytest.raises(DomainError) as no_bwrap_err:
        CompositionSession(comp, SceneRenderContext(settings=required_settings))
    assert no_bwrap_err.value.payload["code"] == "SANDBOX_UNAVAILABLE"


def test_posix_kill_process_tree_terminates_descendants() -> None:
    if sys.platform == "win32":
        pytest.skip("POSIX only")
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import subprocess, sys, time; "
                "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
                "print(c.pid, flush=True); "
                "time.sleep(30)"
            ),
        ],
        stdout=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    assert proc.stdout is not None
    child_pid = int(proc.stdout.readline().strip())
    platforms.kill_process_tree(proc)
    proc.wait(timeout=5)
    assert not Path(f"/proc/{child_pid}").exists()

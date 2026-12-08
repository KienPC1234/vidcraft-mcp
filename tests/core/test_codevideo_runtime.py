"""Read-only code-video runtime probes: no execution, no install, no guessing."""
from __future__ import annotations

import json
import subprocess

import pytest

from vidcraft.codevideo import runtime


def _patch_which(monkeypatch, mapping: dict[str, str]) -> None:
    """Replace the module-level ``shutil.which`` reference with a lookup table."""
    monkeypatch.setattr(runtime, "which", lambda name: mapping.get(name))


def _patch_playwright(monkeypatch, present: bool) -> None:
    """Replace the module-level ``importlib.util.find_spec`` reference."""
    monkeypatch.setattr(
        runtime,
        "find_spec",
        lambda name: object() if present else None,
    )


def _patch_platform(monkeypatch, platform: str) -> None:
    monkeypatch.setattr(runtime.sys, "platform", platform)


def _patch_managed(monkeypatch, path: str | None) -> None:
    """Replace the managed-Chromium lookup; no Playwright driver starts."""
    monkeypatch.setattr(runtime, "_managed_chromium_path", lambda: path)


def _iter_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _iter_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _iter_strings(item)


# --- build -----------------------------------------------------------------


def test_probe_build_configured_when_node_and_esbuild_exist(monkeypatch):
    _patch_which(
        monkeypatch,
        {"node": "/opt/host/node", "esbuild": "/opt/host/esbuild"},
    )

    result = runtime.probe_build()

    assert result["configured"] is True
    assert result["node"] == "/opt/host/node"
    assert result["esbuild"] == "/opt/host/esbuild"
    assert "node" in result["reason"]
    assert "esbuild" in result["reason"]


@pytest.mark.parametrize(
    ("present", "missing"),
    [
        ((), ("node", "esbuild")),
        (("node",), ("esbuild",)),
        (("esbuild",), ("node",)),
    ],
)
def test_probe_build_requires_both_binaries(monkeypatch, present, missing):
    _patch_which(
        monkeypatch,
        {name: f"/opt/host/{name}" for name in present},
    )

    result = runtime.probe_build()

    assert result["configured"] is False
    for name in missing:
        assert name in result["reason"]


# --- render ----------------------------------------------------------------


def test_probe_render_configured_with_managed_chromium_and_sandbox(monkeypatch):
    _patch_playwright(monkeypatch, True)
    _patch_managed(monkeypatch, "/pw/chromium")
    _patch_which(monkeypatch, {"bwrap": "/opt/host/bwrap"})

    result = runtime.probe_render(platform="linux")

    assert result["configured"] is True
    assert result["playwright"] is True
    assert result["chromium"] == "/pw/chromium"
    assert result["sandbox"] == "/opt/host/bwrap"


def test_probe_render_not_configured_without_playwright(monkeypatch):
    _patch_playwright(monkeypatch, False)
    _patch_managed(monkeypatch, "/pw/chromium")
    _patch_which(monkeypatch, {"bwrap": "/opt/host/bwrap"})

    result = runtime.probe_render(platform="linux")

    assert result["configured"] is False
    assert result["playwright"] is False
    assert result["chromium"] is None
    assert "playwright" in result["reason"]


def test_probe_render_not_configured_without_managed_chromium(monkeypatch):
    _patch_playwright(monkeypatch, True)
    _patch_managed(monkeypatch, None)
    _patch_which(monkeypatch, {"bwrap": "/opt/host/bwrap"})

    result = runtime.probe_render(platform="linux")

    assert result["configured"] is False
    assert result["chromium"] is None
    assert "managed chromium" in result["reason"].lower()


def test_probe_render_without_os_sandbox_reports_hardening(monkeypatch):
    _patch_playwright(monkeypatch, True)
    _patch_managed(monkeypatch, "/pw/chromium")
    _patch_which(monkeypatch, {})

    result = runtime.probe_render(platform="linux")

    assert result["configured"] is True  # managed Chromium + trust gate
    assert result["sandbox"] is None
    assert "sandbox" in result["reason"]
    assert "approved" in result["reason"]


def test_probe_render_host_chromium_is_ignored(monkeypatch):
    _patch_playwright(monkeypatch, True)
    _patch_managed(monkeypatch, None)
    _patch_which(
        monkeypatch,
        {"chromium": "/opt/host/chromium", "bwrap": "/opt/host/bwrap"},
    )

    result = runtime.probe_render(platform="linux")

    assert result["configured"] is False
    assert result["chromium"] is None


@pytest.mark.parametrize(
    ("platform", "sandbox_tools", "expected"),
    [
        ("linux", ("bwrap", "nsjail"), "/opt/host/bwrap"),
        ("linux", ("nsjail",), "/opt/host/nsjail"),
        ("linux", (), None),
        ("darwin", ("sandbox-exec",), "/opt/host/sandbox-exec"),
        ("darwin", ("bwrap",), None),
        ("win32", ("bwrap", "sandbox-exec"), None),
        ("freebsd14", ("sandbox-exec", "bwrap"), None),
    ],
)
def test_sandbox_mapping_is_deterministic(
    monkeypatch, platform, sandbox_tools, expected
):
    mapping = {name: f"/opt/host/{name}" for name in sandbox_tools}
    _patch_which(monkeypatch, mapping)
    _patch_playwright(monkeypatch, True)
    _patch_managed(monkeypatch, "/pw/chromium")

    result = runtime.probe_render(platform=platform)

    assert result["sandbox"] == expected
    assert result["configured"] is True


def test_probe_render_defaults_to_sys_platform(monkeypatch):
    _patch_playwright(monkeypatch, True)
    _patch_managed(monkeypatch, "/pw/chromium")
    _patch_which(monkeypatch, {"sandbox-exec": "/opt/host/sandbox-exec"})
    _patch_platform(monkeypatch, "darwin")

    result = runtime.probe_render()

    assert result["sandbox"] == "/opt/host/sandbox-exec"
    assert result["configured"] is True


def test_probe_render_windows_has_no_os_sandbox_helper(monkeypatch):
    _patch_playwright(monkeypatch, True)
    _patch_managed(monkeypatch, "/pw/chromium")
    _patch_which(monkeypatch, {"sandbox-exec": "/opt/host/sandbox-exec"})

    result = runtime.probe_render(platform="win32")

    assert result["configured"] is True
    assert result["sandbox"] is None
    assert "Windows" in result["reason"]


def test_probe_render_treats_broken_playwright_as_missing(monkeypatch):
    def _broken(name):
        raise ImportError("partial playwright install")

    _patch_managed(monkeypatch, "/pw/chromium")
    _patch_which(monkeypatch, {"bwrap": "/opt/host/bwrap"})
    monkeypatch.setattr(runtime, "find_spec", _broken)

    result = runtime.probe_render(platform="linux")

    assert result["playwright"] is False
    assert result["configured"] is False


# --- validate, aggregate, summary -----------------------------------------


def test_probe_validate_needs_no_runtime():
    assert runtime.probe_validate() == {
        "configured": True,
        "reason": "read-only package validation needs no runtime",
    }


def test_probe_codevideo_reports_all_stages(monkeypatch):
    _patch_playwright(monkeypatch, True)
    _patch_managed(monkeypatch, "/pw/chromium")
    _patch_which(
        monkeypatch,
        {
            "node": "/opt/host/node",
            "esbuild": "/opt/host/esbuild",
            "bwrap": "/opt/host/bwrap",
        },
    )
    _patch_platform(monkeypatch, "linux")

    report = runtime.probe_codevideo()

    assert set(report) == {"validate", "build", "render"}
    assert set(report["validate"]) == {"configured", "reason"}
    assert set(report["build"]) == {"configured", "node", "esbuild", "reason"}
    assert set(report["render"]) == {
        "configured",
        "playwright",
        "chromium",
        "sandbox",
        "reason",
    }
    assert all(stage["configured"] is True for stage in report.values())


def test_summary_booleans_and_reasons_align_with_probes(monkeypatch):
    _patch_playwright(monkeypatch, True)
    _patch_managed(monkeypatch, "/pw/chromium")
    _patch_which(
        monkeypatch,
        {
            "node": "/opt/host/node",
            "esbuild": "/opt/host/esbuild",
            "bwrap": "/opt/host/bwrap",
        },
    )
    _patch_platform(monkeypatch, "linux")

    report = runtime.probe_codevideo()
    result = runtime.summary()

    assert result["validate"] is True
    assert result["build"] is True
    assert result["render"] is True
    for stage in ("validate", "build", "render"):
        assert result["reasons"][stage] == report[stage]["reason"]


def test_summary_reports_missing_pieces_without_raising(monkeypatch):
    _patch_playwright(monkeypatch, False)
    _patch_which(monkeypatch, {})
    _patch_platform(monkeypatch, "linux")

    result = runtime.summary()

    assert result["validate"] is True
    assert result["build"] is False
    assert result["render"] is False
    assert "node" in result["reasons"]["build"]
    assert "playwright" in result["reasons"]["render"]


# --- safety guarantees -----------------------------------------------------


def test_probes_never_spawn_processes(monkeypatch):
    def _boom(*args, **kwargs):
        raise AssertionError("runtime probes must not execute processes")

    _patch_playwright(monkeypatch, True)
    _patch_managed(monkeypatch, "/pw/chromium")
    _patch_which(
        monkeypatch,
        {
            "node": "/opt/host/node",
            "esbuild": "/opt/host/esbuild",
            "bwrap": "/opt/host/bwrap",
        },
    )
    _patch_platform(monkeypatch, "linux")
    monkeypatch.setattr(subprocess, "run", _boom)
    monkeypatch.setattr(subprocess, "Popen", _boom)

    assert runtime.probe_build()["configured"] is True
    assert runtime.probe_render(platform="linux")["configured"] is True
    assert runtime.probe_validate()["configured"] is True
    assert runtime.probe_codevideo()["render"]["configured"] is True
    assert runtime.summary()["render"] is True


def test_only_which_results_are_paths(monkeypatch, tmp_path):
    host = {
        "node": "/opt/host/node",
        "esbuild": "/opt/host/esbuild",
        "bwrap": "/opt/host/bwrap",
    }
    _patch_playwright(monkeypatch, True)
    _patch_managed(monkeypatch, "/pw/chromium")
    _patch_which(monkeypatch, host)
    _patch_platform(monkeypatch, "linux")

    report = runtime.probe_codevideo()

    returned_paths = {s for s in _iter_strings(report) if s.startswith("/")}
    assert returned_paths <= set(host.values()) | {"/pw/chromium"}
    assert str(tmp_path) not in json.dumps(report)
    for stage in report.values():
        assert str(tmp_path) not in stage["reason"]


@pytest.mark.parametrize(("system", "machine", "relative"), [
    ("linux", "aarch64", "chromium-1234/chrome-linux-arm64/chrome"),
    ("darwin", "arm64", "chromium-1234/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"),
    ("win32", "AMD64", "chromium_headless_shell-1235/chrome-headless-shell-win64/chrome-headless-shell.exe"),
])
def test_managed_browser_uses_host_layout_and_own_revision(monkeypatch, tmp_path, system, machine, relative):
    monkeypatch.setattr(runtime.sys, "platform", system)
    monkeypatch.setattr(runtime.host_platform, "machine", lambda: machine)
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", "browsers")
    monkeypatch.setenv("INIT_CWD", str(tmp_path))
    package = tmp_path / "playwright"
    registry = package / "driver" / "package" / "browsers.json"
    registry.parent.mkdir(parents=True)
    registry.write_text(json.dumps({"browsers": [
        {"name": "chromium", "revision": "1234"},
        {"name": "chromium-headless-shell", "revision": "1235"},
    ]}), encoding="utf-8")
    executable = tmp_path / "browsers" / relative
    executable.parent.mkdir(parents=True)
    executable.touch()
    executable.chmod(0o700)
    monkeypatch.setattr(runtime, "_playwright_package_dir", lambda: package)
    assert runtime._managed_chromium_path() == str(executable)
    executable.unlink()
    assert runtime._managed_chromium_path() is None

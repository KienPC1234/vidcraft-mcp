"""Read-only capability probes for the code-video pipeline (plan v3.6 §10, §30, §42, §43).

The probes answer one question honestly: *can this machine do the job right
now?*  They never install, download, execute or configure anything.  A missing
tool is reported as ``configured: False`` with a reason, never as a fake
success and never by shelling out to ``npx`` or a package manager.

Detection is read-only:

* build needs ``node`` **and** ``esbuild`` host binaries (no npm lifecycle
  scripts, no implicit downloads),
* render needs the ``playwright`` Python package and its **version-pinned
  managed Chromium** (``playwright install chromium``).  The host
  ``chromium``/``chrome`` on PATH is intentionally not used, because its version
  and flags are outside VIDCraft's control.  An OS sandbox helper is reported
  separately, and only user-approved package
  hashes may render. OS-level wrapping (bubblewrap/nsjail) is still a hardening
  step, not a substitute for the trust gate,
* validation is pure Python package inspection and needs no runtime.

Executable paths returned by the probes are local host paths so preflight can
show them; probes never return project or workspace paths, and no path is
interpolated into a reason string.

Sandbox mapping (deterministic, selected from ``sys.platform``):

===========  ==========================================  ==================
platform     candidates (first match wins)               when missing
===========  ==========================================  ==================
linux        ``bwrap``, ``nsjail``                         no sandbox
darwin       ``sandbox-exec``                             no sandbox
win32        none — no Windows helper is shipped yet      no sandbox
other        none — no mapping for this platform          no sandbox
===========  ==========================================  ==================
"""
from __future__ import annotations

import json
import os
import platform as host_platform
import shutil
import sys
from importlib.util import find_spec
from pathlib import Path

from vidcraft.platforms import user_cache_home

#: OS sandbox helpers per platform.  ``win32`` stays empty: Job Objects handle
#: child containment/limits, while AppContainer browser isolation is not shipped.
SANDBOX_CANDIDATES: dict[str, tuple[str, ...]] = {
    "linux": ("bwrap", "nsjail"),
    "darwin": ("sandbox-exec",),
    "win32": (),
}

_VALIDATE_REASON = "read-only package validation needs no runtime"


def which(name: str) -> str | None:
    """Patchable ``shutil.which`` indirection (tests fake the toolchain).

    Delegates at call time so patching either ``shutil.which`` or
    ``vidcraft.codevideo.runtime.which`` takes effect.
    """
    return shutil.which(name)


def _first_on_path(names: tuple[str, ...]) -> str | None:
    """Return the first executable found by ``shutil.which`` (read-only)."""
    for name in names:
        found = which(name)
        if found:
            return found
    return None


def _sandbox_names(system: str) -> tuple[str, ...]:
    """Map a ``sys.platform`` value to sandbox helper names (pure, no probing)."""
    key = (system or "").lower()
    if key.startswith("linux"):
        return SANDBOX_CANDIDATES["linux"]
    if key.startswith("darwin"):
        return SANDBOX_CANDIDATES["darwin"]
    if key.startswith("win"):
        return SANDBOX_CANDIDATES["win32"]
    return ()


def _sandbox_hint(system: str) -> str:
    """Human-readable explanation of what a missing sandbox means here."""
    key = (system or "").lower()
    if key.startswith("linux"):
        return "bubblewrap/nsjail not found on PATH"
    if key.startswith("darwin"):
        return "sandbox-exec not found on PATH"
    if key.startswith("win"):
        return "no Windows OS browser sandbox is shipped (AppContainer not implemented)"
    return "no sandbox mapping for this platform"


def _playwright_available() -> bool:
    """Check for the Python package without importing or installing it."""
    try:
        return find_spec("playwright") is not None
    except (ImportError, ValueError):
        # A broken/partial installation must read as "not available".
        return False


def _playwright_package_dir() -> Path | None:
    try:
        spec = find_spec("playwright")
        if spec is None or not spec.submodule_search_locations:
            return None
        return Path(list(spec.submodule_search_locations)[0])
    except (ImportError, ValueError):
        return None


def _browser_cache_root(package_dir: Path) -> Path:
    """Locate Playwright's browser registry without launching its driver."""
    override = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "").strip()
    if override == "0":
        return package_dir / "driver" / "package" / ".local-browsers"
    if override:
        return (Path(os.environ.get("INIT_CWD") or Path.cwd()) / override).resolve()
    return user_cache_home() / "ms-playwright"


def _chromium_layouts() -> tuple[tuple[str, tuple[Path, ...]], ...]:
    """Managed filenames for the current host and older Playwright bundles."""
    arm = host_platform.machine().lower() in ("arm64", "aarch64")
    if sys.platform == "win32":
        full = (Path("chrome-win64/chrome.exe"), Path("chrome-win/chrome.exe"))
        headless = Path("chrome-headless-shell-win64/chrome-headless-shell.exe")
    elif sys.platform == "darwin":
        arch = "arm64" if arm else "x64"
        full = (
            Path(f"chrome-mac-{arch}/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"),
            Path("chrome-mac/Chromium.app/Contents/MacOS/Chromium"),
        )
        headless = Path(f"chrome-headless-shell-mac-{arch}/chrome-headless-shell")
    elif sys.platform.startswith("linux"):
        arch = "-arm64" if arm else "64"
        full = (Path(f"chrome-linux{arch}/chrome"), Path("chrome-linux/chrome"))
        headless = Path(f"chrome-headless-shell-linux{arch}/chrome-headless-shell")
    else:
        return ()
    return (("chromium", full), ("chromium-headless-shell", (headless,)))


def _managed_chromium_path() -> str | None:
    """Return the pinned, locally installed executable for this host."""
    package_dir = _playwright_package_dir()
    if package_dir is None:
        return None
    try:
        registry = package_dir / "driver" / "package" / "browsers.json"
        data = json.loads(registry.read_text(encoding="utf-8"))
        revisions = {item["name"]: str(item["revision"]) for item in data["browsers"]}
        root = _browser_cache_root(package_dir)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        return None
    for browser, paths in _chromium_layouts():
        revision = revisions.get(browser, "")
        if not revision.isascii() or not revision.isdecimal():
            continue
        directory = root / f"{browser.replace('-', '_')}-{revision}"
        for path in paths:
            candidate = directory / path
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
    return None


def probe_build() -> dict:
    """Report whether Node + esbuild are present for offline builds."""
    node = which("node")
    esbuild = which("esbuild")
    missing = [
        name
        for name, path in (("node", node), ("esbuild", esbuild))
        if not path
    ]
    configured = not missing
    if configured:
        reason = "node and esbuild host binaries are on PATH"
    else:
        reason = (
            "missing "
            + " and ".join(missing)
            + ": code-video builds need Node LTS and an esbuild host binary; "
            "VIDCraft never installs or downloads them"
        )
    return {
        "configured": configured,
        "node": node,
        "esbuild": esbuild,
        "reason": reason,
    }


def probe_render(platform: str | None = None) -> dict:
    """Report whether HTML/browser rendering is safe to offer.

    ``platform`` defaults to ``sys.platform``; pass a value (or patch
    ``runtime.sys.platform``) to test the sandbox mapping deterministically.
    A missing Playwright package or managed Chromium keeps ``configured``
    False. OS-level wrapping is reported separately. Only approved package
    hashes may render.
    """
    system = sys.platform if platform is None else platform
    playwright = _playwright_available()
    chromium = _managed_chromium_path() if playwright else None
    sandbox = _first_on_path(_sandbox_names(system))
    configured = bool(playwright and chromium)

    if configured:
        reason = (
            "Playwright and its version-pinned managed Chromium are available; "
            "the host browser is not used. Only user-approved package hashes may "
            "render"
        )
        if sandbox:
            reason += f"; OS sandbox helper found at {Path(sandbox).name}"
        else:
            reason += (
                "; no OS sandbox helper found ("
                + _sandbox_hint(system)
                + "); OS-level wrapping remains a hardening step"
            )
    else:
        parts: list[str] = []
        if not playwright:
            parts.append("playwright Python package is not installed")
        elif not chromium:
            parts.append(
                "Playwright's managed Chromium is not installed; run `playwright install chromium` "
                "(the host browser is intentionally not used)"
            )
        reason = "; ".join(parts)

    return {
        "configured": configured,
        "playwright": playwright,
        "chromium": chromium,
        "sandbox": sandbox,
        "reason": reason,
    }


def probe_validate() -> dict:
    """Validation is read-only package inspection, so it is always available."""
    return {"configured": True, "reason": _VALIDATE_REASON}


def probe_codevideo() -> dict:
    """Run all three probes and keep their reports keyed by pipeline stage."""
    return {
        "validate": probe_validate(),
        "build": probe_build(),
        "render": probe_render(),
    }


def summary() -> dict:
    """Compact form for ``settings_capabilities`` / preflight embedding."""
    report = probe_codevideo()
    return {
        "validate": report["validate"]["configured"],
        "build": report["build"]["configured"],
        "render": report["render"]["configured"],
        "reasons": {
            "validate": report["validate"]["reason"],
            "build": report["build"]["reason"],
            "render": report["render"]["reason"],
        },
    }

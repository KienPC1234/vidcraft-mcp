"""Read-only capability probe for the optional Remotion runtime.

Nothing here installs packages, downloads a browser or runs project code.
The adapter is experimental: ``configured`` only means the operator-installed
Node runtime, pinned Remotion packages and a local browser executable exist.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from vidcraft.codevideo.worker.toolchain import NODE_MIN_MAJOR
from vidcraft.domain.errors import err

REMOTION_MIN_NODE_MAJOR = NODE_MIN_MAJOR
REMOTION_PINNED_VERSION_FILE = "package.json"
REMOTION_LICENSE_NOTICE = (
    "Remotion is source-available under the Remotion License, not OSI open source. "
    "Free use is limited to individuals and organizations with up to 3 people; "
    "larger or automated commercial deployments need a Remotion Company License. "
    "VidCraft does not install Remotion, redistribute its packages, or provide a license key."
)


def remotion_root() -> Path:
    """Return the operator-installed Remotion integration/runtime directory.

    ``VIDCRAFT_REMOTION_RUNTIME`` (or ``VIDCRAFT_REMOTION_ROOT``) overrides the
    default developer checkout at ``<repo>/integrations/remotion``. The wheel
    never ships ``node_modules`` or Remotion source.
    """
    for key in ("VIDCRAFT_REMOTION_RUNTIME", "VIDCRAFT_REMOTION_ROOT"):
        raw = os.environ.get(key, "").strip()
        if raw:
            return Path(raw).expanduser().resolve()
    return (Path(__file__).resolve().parents[3] / "integrations" / "remotion").resolve()


def _version_tuple(text: str) -> tuple[int, ...]:
    parts: list[int] = []
    for chunk in str(text).strip().lstrip("v").split("."):
        digits = "".join(ch for ch in chunk if ch.isdigit())
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts)


def resolve_node() -> str | None:
    override = os.environ.get("VIDCRAFT_NODE", "").strip()
    if override:
        return override
    return shutil.which("node")


def _browser_candidates() -> list[str]:
    candidates: list[str] = []
    override = os.environ.get("VIDCRAFT_REMOTION_BROWSER", "").strip()
    if override:
        candidates.append(override)
    try:
        from vidcraft.codevideo.runtime import _managed_chromium_path

        managed = _managed_chromium_path()
        if managed:
            candidates.append(managed)
    except Exception:  # noqa: BLE001 - probe stays read-only and total
        pass
    for name in ("chrome-headless-shell", "google-chrome", "chromium", "chromium-browser", "chrome"):
        found = shutil.which(name)
        if found:
            candidates.append(found)
    seen: set[str] = set()
    unique: list[str] = []
    for candidate in candidates:
        key = os.path.normcase(os.path.abspath(candidate))
        if key not in seen:
            seen.add(key)
            unique.append(candidate)
    return unique


def _usable_executable(path: str) -> bool:
    try:
        p = Path(path)
        return p.is_file() and os.access(p, os.X_OK)
    except OSError:
        return False


def resolve_browser() -> str | None:
    for candidate in _browser_candidates():
        if _usable_executable(candidate):
            return str(Path(candidate).resolve())
    return None


def _read_remotion_version(root: Path) -> str:
    try:
        payload = json.loads((root / REMOTION_PINNED_VERSION_FILE).read_text(encoding="utf-8"))
        deps = payload.get("dependencies") if isinstance(payload, dict) else {}
        if isinstance(deps, dict):
            return str(deps.get("remotion", "")).strip()
    except (OSError, ValueError, UnicodeError):
        pass
    return ""


def _runtime_files_ok(root: Path) -> tuple[bool, bool]:
    worker = root / "worker.mjs"
    packages = root / "node_modules" / "@remotion" / "renderer"
    return worker.is_file(), packages.is_dir()


def _node_version(node_bin: str) -> str:
    try:
        proc = subprocess.run(
            [node_bin, "--version"], capture_output=True, text=True,
            timeout=10, shell=False, check=False,
        )
        return (proc.stdout or proc.stderr or "").strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _browser_version(browser_bin: str | None) -> str:
    if not browser_bin:
        return ""
    try:
        proc = subprocess.run(
            [browser_bin, "--version"], capture_output=True, text=True,
            timeout=10, shell=False, check=False,
        )
        text = (proc.stdout or proc.stderr or "").strip().splitlines()[0]
        return text[:120]
    except (OSError, subprocess.SubprocessError, IndexError):
        return ""


def _sandbox_report() -> dict[str, Any]:
    bwrap = shutil.which("bwrap")
    prlimit = shutil.which("prlimit")
    return {
        "helper": "bwrap" if bwrap else "none",
        "available": bool(bwrap),
        "resource_limits": bool(prlimit),
    }


def probe_remotion(*, include_paths: bool = False) -> dict[str, Any]:
    """Report optional Remotion readiness without executing project code.

    Public reports contain helper names/versions only, never host paths.
    """
    root = remotion_root()
    node_bin = resolve_node()
    browser = resolve_browser()
    worker_ok, node_modules_ok = _runtime_files_ok(root)
    remotion_version = _read_remotion_version(root)
    node_raw = _node_version(node_bin) if node_bin else ""
    node_ok = bool(node_bin and _usable_executable(node_bin)
                   and (_version_tuple(node_raw)[:1] or (0,))[0] >= REMOTION_MIN_NODE_MAJOR)
    missing: list[str] = []
    if not node_ok:
        missing.append("node")
    if not worker_ok:
        missing.append("worker")
    if not node_modules_ok:
        missing.append("remotion-packages")
    if not browser:
        missing.append("browser")
    configured = not missing
    if configured:
        reason = (
            "Node, pinned Remotion packages, worker and a local browser are available; "
            "the adapter is experimental and only runs exact-hash approved packages"
        )
    else:
        reason = "missing optional Remotion prerequisite(s): " + ", ".join(missing)
    report: dict[str, Any] = {
        "backend": "remotion",
        "experimental": True,
        "configured": configured,
        "missing": missing,
        "node": node_ok,
        "node_version": node_raw.lstrip("v"),
        "worker": worker_ok,
        "node_modules": node_modules_ok,
        "remotion_version": remotion_version,
        "browser": bool(browser),
        "browser_version": _browser_version(browser),
        "sandbox": _sandbox_report(),
        "license_notice": REMOTION_LICENSE_NOTICE,
        "reason": reason,
        "install_hint": (
            "operator-only: npm ci --prefix integrations/remotion; "
            "set VIDCRAFT_REMOTION_BROWSER to a local Chrome/Chromium executable"
        ),
    }
    if include_paths:
        report["runtime_root"] = str(root)
        report["node_path"] = node_bin or ""
        report["browser_path"] = browser or ""
    return report


def require_remotion() -> dict[str, Any]:
    """Return probe paths or raise typed NEEDS_EXTRA with actionable hint."""
    report = probe_remotion(include_paths=True)
    if report["configured"]:
        return report
    raise err(
        "NEEDS_EXTRA",
        "Remotion backend is not configured: " + "; ".join(report["missing"]),
        location={"backend": "remotion"},
        details={
            "missing": report["missing"],
            "reason": report["reason"],
            "license_notice": REMOTION_LICENSE_NOTICE,
        },
        suggestions=[{
            "action": "operator_install_remotion_runtime",
            "hint": report["install_hint"],
        }],
    )


__all__ = [
    "REMOTION_LICENSE_NOTICE",
    "probe_remotion",
    "remotion_root",
    "require_remotion",
    "resolve_browser",
    "resolve_node",
]

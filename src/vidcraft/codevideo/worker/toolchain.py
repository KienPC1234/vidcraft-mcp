"""Pinned JS toolchain descriptors for the controlled VCM build worker.

The worker never installs, downloads, or updates anything. It only reports
which pinned host binaries are present (via ``shutil.which``, read-only) and
records their versions in the build lockfile so a bundle hash pins the exact
toolchain that produced it. A missing binary is ``NEEDS_EXTRA``, never a
silent fallback to another bundler.

Pinned toolchain (master plan v3.6 §30, §43):

* Node.js LTS ``>=20`` (``node --version``), used only for version probing —
  package scripts are never executed.
* esbuild ``>=0.21`` host binary (``esbuild --version``), the only JS/TS
  bundler the worker may invoke, with a fixed allow-listed argv.
* Tailwind CSS v4 CLI (``tailwindcss --version``), the only CSS compiler the
  worker may invoke, with a fixed allow-listed argv. Tailwind is optional:
  packages without ``*.css`` inputs skip it without failing the build.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from typing import Any

from vidcraft.domain.errors import DomainError, err

#: Minimum versions the worker accepts. Bumped deliberately with a lockfile
#: format bump, never implicitly.
NODE_MIN_MAJOR = 20
ESBUILD_MIN = (0, 21, 0)

#: Exact subcommands the worker may run. Anything else (``npm run``,
#: lifecycle scripts, plugin hooks) is refused — see ``compiler.py``.
ALLOWED_BINARIES = ("esbuild", "tailwindcss")

#: Back-compat patch point: tests historically patched ``toolchain.which``
#: alongside ``shutil.which``. This wrapper delegates to ``shutil.which`` at
#: call time, so patching *either* ``shutil.which`` or ``toolchain.which``
#: makes hermetic fakes work; production still resolves via ``shutil``.
def which(name: str) -> str | None:
    return shutil.which(name)


@dataclass(frozen=True)
class ToolInfo:
    """A probed host binary: name, absolute path and raw version string."""

    name: str
    path: str
    version: str


def _parse_dotted(version: str) -> tuple[int, ...]:
    parts: list[int] = []
    for chunk in version.strip().lstrip("v").split("."):
        digits = "".join(ch for ch in chunk if ch.isdigit())
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts)


def _check_esbuild_version(raw: str) -> str:
    parsed = _parse_dotted(raw)
    if len(parsed) < 3 or parsed[:3] < ESBUILD_MIN:
        minimum = ".".join(str(v) for v in ESBUILD_MIN)
        raise _needs_extra(
            f"esbuild {raw.strip() or 'unknown'} is older than the pinned "
            f"minimum {minimum}; refusing to build instead of emitting "
            "output from an untested bundler",
            missing=[],
        )
    return raw.strip()


def _check_node_version(raw: str) -> str:
    parsed = _parse_dotted(raw)
    major = parsed[0] if parsed else 0
    if major < NODE_MIN_MAJOR:
        raise _needs_extra(
            f"node {raw.strip() or 'unknown'} is older than the pinned LTS "
            f"minimum (major >= {NODE_MIN_MAJOR}); refusing to build",
            missing=[],
        )
    return raw.strip()


def _needs_extra(reason: str, *, missing: list[str]) -> DomainError:
    summary = " ".join(reason.split())[:400]
    return err(
        "NEEDS_EXTRA",
        "code-video builds need a pinned offline JS toolchain: " + summary,
        location={"stage": "build"},
        details={"stage": "build", "missing": list(missing), "reason": summary},
        suggestions=[
            {
                "action": "install_node_and_esbuild",
                "reason": "a pinned Node LTS + esbuild host binary is required; "
                "VIDCraft never installs or downloads them",
            },
        ],
    )


def parse_tailwind_version(raw: str) -> str:
    """Extract a short version from Tailwind v4 output.

    v4 ``--version`` prints the version banner *and* a CSS bundle on stdout
    depending on the build; never store the bundle in a lockfile. Returns
    ``"x.y.z"`` or ``"unknown"``.
    """
    import re as _re

    text = raw or ""
    match = _re.search(r"v?(\d+\.\d+(?:\.\d+)?)", text)
    return match.group(1) if match else "unknown"


def probe_toolchain(
    probe_version: Any | None = None,
    *,
    require_tailwind: bool = False,
) -> dict[str, Any]:
    """Report the pinned toolchain without executing any package code.

    ``probe_version(name, path)`` is an injectable ``--version`` runner used
    by tests; production passes ``None`` and probes via a sandboxed argv run
    in :mod:`vidcraft.codevideo.worker.compiler`. When ``require_tailwind`` is
    ``False`` (default for TS/TSX-only builds with no ``.css`` inputs), a
    missing or failing Tailwind CLI is reported as ``tailwind_available: False``
    rather than raising ``NEEDS_EXTRA``. The report never contains absolute
    host paths — only binary names and version strings.
    """
    node = which("node")
    esbuild = which("esbuild")
    tailwind = which("tailwindcss")
    missing = [n for n, p in (("node", node), ("esbuild", esbuild)) if not p]
    if missing:
        raise _needs_extra(
            "missing " + " and ".join(missing)
            + ": code-video builds need Node LTS and an esbuild host binary; "
            "VIDCraft never installs or downloads them",
            missing=missing,
        )
    versions: dict[str, str] = {}
    assert node is not None and esbuild is not None
    if probe_version is None:
        from .compiler import run_version as _run_version

        versions["node"] = _check_node_version(_run_version("node", node))
        versions["esbuild"] = _check_esbuild_version(_run_version("esbuild", esbuild))
    else:
        versions["node"] = _check_node_version(probe_version("node", node))
        versions["esbuild"] = _check_esbuild_version(probe_version("esbuild", esbuild))

    tailwind_available = False
    if tailwind:
        try:
            if probe_version is None:
                from .compiler import run_version as _run_version

                raw_tw = _run_version("tailwindcss", tailwind)
            else:
                raw_tw = str(probe_version("tailwindcss", tailwind))
            versions["tailwindcss"] = parse_tailwind_version(raw_tw)
            tailwind_available = True
        except DomainError:
            if require_tailwind:
                raise
            tailwind_available = False
    elif require_tailwind:
        raise _needs_extra(
            "missing tailwindcss: CSS inputs need the pinned Tailwind CLI; "
            "VIDCraft never installs or downloads it",
            missing=["tailwindcss"],
        )

    return {
        "configured": True,
        "binaries": sorted(ALLOWED_BINARIES),
        "versions": versions,
        "tailwind_available": tailwind_available,
    }

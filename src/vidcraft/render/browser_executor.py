"""Synchronous Playwright frame executor for code-video compositions.

The executor loads one local composition directory in **Playwright's managed,
version-pinned Chromium** (never the host ``chromium``/``chrome`` on PATH),
injects deterministic shims before the package runs, seeks to integer frames,
and returns straight RGBA pixels captured with ``omit_background``.

Security posture
----------------
* The entry file is canonicalized with :meth:`Path.resolve` and must stay inside
  ``composition_dir`` (symlinks are re-resolved); ``..`` cannot escape.
* By default only ``file:``, ``data:``, ``blob:`` and ``about:`` requests are
  allowed (an allow-list, so ``chrome:``, ``filesystem:`` and every other
  scheme is aborted too); ``allow_network=True`` additionally permits
  ``http``/``https``/``ws``/``wss``.  ``file:`` requests must resolve inside
  ``composition_dir``, so a package cannot read arbitrary host files.  Service
  workers are blocked by the browser context.
* The Playwright driver and Chromium are stopped on every failure and by
  :meth:`BrowserExecutor.close` (idempotent). Runtime envelopes describe the
  failure stage without embedding browser logs or composition exception text.
* The Chromium child receives an explicit set of host variables for path,
  temporary directories, fonts, locale and platform startup.
* The process model stays one Chromium per executor (one browser per job), as
  required by master plan v3.6 §9/§38.  The executor is synchronous and must be
  driven by the thread/process that created it.

Determinism shims (installed before navigation)
-----------------------------------------------
* ``Math.random`` is a mulberry32 PRNG reseeded from ``seed ^ frame`` on every
  ``window.__vcmSetFrame(f)``; packages should call the injected seek contract.
* ``Date.now()`` is ``0`` and ``new Date()`` is the Unix epoch;
  ``Date.parse``/``Date.UTC`` still behave normally.
* ``performance.now()`` is ``0``.
* ``crypto.getRandomValues`` is filled from a separate seeded stream when the
  property is writable.
* ``requestAnimationFrame`` only queues callbacks in ``window.__vcmRaf``;
  ``window.__vcmFlushRaf(t=0)`` runs the current queue.  No wall-clock rAF is
  used to settle a frame.
* ``setTimeout``/``setInterval`` are **not** virtualized.  Packages must not
  rely on wall-clock timers; a timer that fires between frames is outside the
  determinism contract.
* Web Workers are not shimmed by the page init script; composition code must
  keep frame-critical work on the main thread.  Service workers are blocked.
* ``cancelAnimationFrame`` removes a queued callback; callbacks queued after a
  flush wait for the next flush.  The executor flushes twice per frame, so a
  package should not need to drain the queue itself.
* ``seek`` must not await a queued ``requestAnimationFrame``: callbacks are
  flushed after ``seek`` resolves, not while its promise is pending.  Update
  the DOM/canvas synchronously inside ``seek`` and let the executor flush.
* The executor reseeds clocks/randomness per frame but does not reset arbitrary
  DOM or module state.  A package must make ``seek`` idempotent; the out-of-order
  probe (§3.2) decides whether random-access caching is allowed.

Known determinism limits
-------------------------
* CSS animations/transitions are not paused or driven by the executor; packages
  must freeze them (or use ``seek``) themselves.
* WebGL/2D canvas rasterization can differ across GPU drivers and OS font
  stacks.  The screenshot waits for fonts, image decode and two rAF ticks, but
  does not call ``gl.finish()`` inside package code; vendor-to-vendor pixel
  identity is a tolerance, not a guarantee (§3.2, §9).
* Network blocking is enforced at the browser request layer; a package must not
  be treated as sandboxed by this alone. Only approved packages may render.
  ``codevideo.runtime.probe_render`` reports an OS sandbox helper separately
  (bubblewrap/nsjail/sandbox-exec); OS-level wrapping is a hardening step. The
  trust gate in ``codevideo preview``/``timeline_patch`` is what keeps
  unapproved hashes from executing.
"""
from __future__ import annotations

import contextlib
import importlib
import io
import os
import sys
import tempfile
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from shutil import which
from typing import Any, Literal
from urllib.parse import quote, urlparse
from urllib.request import url2pathname

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field

from vidcraft.codevideo import runtime
from vidcraft.domain.errors import DomainError, err
from vidcraft.platforms.chromium_linux import (
    NAMESPACE_COMPOSITION,
    cgroup_scope_available,
    make_launcher,
)
from vidcraft.settings import IsolationPolicy, _browser_isolation

__all__ = [
    "BrowserExecutor",
    "FRAME_CONTEXT_VERSION",
    "FrameRequest",
    "FrameResult",
    "IsolationPolicy",
    "Rational",
    "SandboxProfile",
    "enforce_browser_sandbox",
    "isolation_capabilities",
    "resolve_browser_sandbox",
    "sandbox_env",
    "sandbox_prefix",
    "sandbox_status",
]

FRAME_CONTEXT_VERSION = 1
_MAX_REASON = 400

#: Chromium flags favouring stable, non-adaptive rasterization.  Best effort:
#: the GPU compositor still decides how pixels are produced on a given host.
_LAUNCH_ARGS: tuple[str, ...] = (
    "--force-color-profile=srgb",
    "--disable-lcd-text",
    "--font-render-hinting=none",
    "--hide-scrollbars",
    "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
    "--disable-backgrounding-occluded-windows",
    "--run-all-compositor-stages-before-draw",
    "--disable-features=CalculateNativeWinOcclusion",
    "--disable-dev-shm-usage",
)

_CHROMIUM_ENV = frozenset({
    "PATH", "HOME", "TEMP", "TMP", "TMPDIR",
    "LANG", "LANGUAGE", "LC_ALL", "LC_ADDRESS", "LC_COLLATE", "LC_CTYPE",
    "LC_IDENTIFICATION", "LC_MEASUREMENT", "LC_MESSAGES", "LC_MONETARY", "LC_NAME",
    "LC_NUMERIC", "LC_PAPER", "LC_TELEPHONE", "LC_TIME", "TZ",
    "FONTCONFIG_FILE", "FONTCONFIG_PATH", "XDG_CACHE_HOME", "XDG_CONFIG_DIRS",
    "XDG_CONFIG_HOME", "XDG_DATA_DIRS", "XDG_DATA_HOME", "XDG_RUNTIME_DIR",
})
_CHROMIUM_WINDOWS_ENV = frozenset({
    "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "PROGRAMDATA",
})


_DRIVER_SCRUB_NAMES = frozenset({
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "NODE_AUTH_TOKEN",
    "NPM_TOKEN",
    "API_KEY",
    "SECRET",
    "TOKEN",
    "PASSWORD",
})
_DRIVER_SCRUB_PREFIXES = (
    "AWS_",
    "GCP_",
    "GOOGLE_",
    "GH_",
    "GITHUB_",
    "NPM_",
    "VIDCRAFT_",
)
_DRIVER_ENV_LOCK = threading.Lock()


def _scrubbed_driver_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """Scrub secrets and proxies from the Playwright Node driver environment.

    Preserves ``PLAYWRIGHT_BROWSERS_PATH``, ``PLAYWRIGHT_NODEJS_PATH``,
    ``PW_*``, ``PATH``, ``HOME``, ``XDG_*``, ``DBUS_SESSION_BUS_ADDRESS``,
    locale, temp dirs, and Windows system roots.
    """
    source = dict(os.environ) if base is None else dict(base)
    cleaned: dict[str, str] = {}
    for key, value in source.items():
        upper = key.upper()
        if upper in _DRIVER_SCRUB_NAMES:
            continue
        if upper.endswith(("_KEY", "_TOKEN", "_SECRET", "_PASSWORD")):
            continue
        if any(upper.startswith(prefix) for prefix in _DRIVER_SCRUB_PREFIXES):
            continue
        cleaned[key] = value
    return cleaned


@contextmanager
def _scrubbed_playwright_driver_env() -> Iterator[None]:
    """Temporarily wrap Playwright's internal driver env builder during start()."""
    try:
        from playwright._impl import _driver as pw_driver
    except Exception:  # noqa: BLE001
        yield
        return

    transport_mods: list[tuple[Any, Any]] = []
    for mod_name in ("playwright._impl.transport", "playwright._impl._transport"):
        with contextlib.suppress(Exception):
            mod = importlib.import_module(mod_name)
            fn = getattr(mod, "get_driver_env", None)
            if callable(fn):
                transport_mods.append((mod, fn))

    with _DRIVER_ENV_LOCK:
        orig_driver_fn = getattr(pw_driver, "get_driver_env", None)
        if not callable(orig_driver_fn):
            yield
            return

        def _wrapped_driver_env() -> dict[str, str]:
            raw = dict(orig_driver_fn())
            return _scrubbed_driver_env(raw)

        pw_driver.get_driver_env = _wrapped_driver_env  # type: ignore[assignment]
        for mod, _fn in transport_mods:
            mod.get_driver_env = _wrapped_driver_env
        try:
            yield
        finally:
            pw_driver.get_driver_env = orig_driver_fn
            for mod, orig_fn in transport_mods:
                mod.get_driver_env = orig_fn


def _chromium_env() -> dict[str, str | float | bool]:
    """Build the environment Chromium inherits from Playwright's launch call."""
    if os.name == "nt":
        allowed = _CHROMIUM_ENV | _CHROMIUM_WINDOWS_ENV
        return {key: value for key, value in os.environ.items() if key.upper() in allowed}
    return {key: value for key, value in os.environ.items() if key in _CHROMIUM_ENV}


_CONTRACT_JS = (
    "() => !!(window.VidCraft && typeof window.VidCraft.seek === 'function')"
)

_FONTS_JS = (
    "() => (document.fonts && document.fonts.ready "
    "? document.fonts.ready.then(() => true) : true)"
)

_IMAGES_JS = """
() => Promise.all(Array.from(document.images).map((img) => {
    if (typeof img.decode === "function") {
        return img.decode().catch(() => undefined);
    }
    return Promise.resolve();
}))
"""

_FLUSH_RAF_JS = """
() => {
    if (typeof window.__vcmFlushRaf === "function") {
        return window.__vcmFlushRaf(0);
    }
    return 0;
}
"""

#: ``__VCM_SEED__`` is replaced with the integer seed before the script is
#: installed.  The script is intentionally self-contained and uses no imports.
_INIT_SCRIPT = r"""
(() => {
    "use strict";

    const SEED = __VCM_SEED__ >>> 0;
    let currentFrame = 0;
    let randomState = null;
    let cryptoState = null;

    const mulberry32 = (a) => {
        a = a >>> 0;
        return function () {
            a = (a + 0x6D2B79F5) | 0;
            let t = a;
            t = Math.imul(t ^ (t >>> 15), 1 | t);
            t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
            return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
        };
    };

    const reseed = () => {
        randomState = mulberry32((SEED ^ currentFrame) >>> 0);
        cryptoState = mulberry32((SEED ^ currentFrame ^ 0x9E3779B9) >>> 0);
    };
    reseed();

    const rafQueue = [];
    let rafNextId = 1;
    window.__vcmRaf = rafQueue;
    window.__vcmSeed = SEED;
    window.__vcmFrame = 0;
    window.__VCM_FRAME__ = 0;
    window.__VCM_PROPS__ = {};

    window.__vcmSetFrame = (frame) => {
        const value = Number(frame) | 0;
        currentFrame = value;
        window.__vcmFrame = value;
        window.__VCM_FRAME__ = value;
        reseed();
        return value;
    };

    Math.random = () => randomState();

    const NativeDate = Date;
    const FIXED_TIME = 0;
    function VCMDate(...args) {
        if (!new.target) {
            return new NativeDate(FIXED_TIME).toString();
        }
        if (args.length === 0) {
            return new NativeDate(FIXED_TIME);
        }
        return new NativeDate(...args);
    }
    VCMDate.prototype = NativeDate.prototype;
    VCMDate.now = () => FIXED_TIME;
    VCMDate.parse = NativeDate.parse;
    VCMDate.UTC = NativeDate.UTC;
    try {
        Object.defineProperty(VCMDate, "name", { value: "Date" });
        // Keep ``new Date().constructor === Date`` true for packages that
        // branch on the constructor.
        Object.defineProperty(NativeDate.prototype, "constructor", {
            configurable: true,
            writable: true,
            value: VCMDate,
        });
    } catch (error) {
        /* non-critical */
    }
    window.Date = VCMDate;

    try {
        Object.defineProperty(window.performance, "now", {
            configurable: true,
            writable: true,
            value: () => 0,
        });
    } catch (error) {
        try {
            window.performance.now = () => 0;
        } catch (ignored) {
            /* non-critical */
        }
    }

    try {
        if (window.crypto && typeof window.crypto.getRandomValues === "function") {
            const fill = (array) => {
                if (!array || !array.buffer) {
                    throw new TypeError("getRandomValues expects an integer array");
                }
                const view = new Uint8Array(
                    array.buffer, array.byteOffset, array.byteLength
                );
                for (let i = 0; i < view.length; i += 1) {
                    view[i] = Math.floor(cryptoState() * 256) & 0xff;
                }
                return array;
            };
            Object.defineProperty(window.crypto, "getRandomValues", {
                configurable: true,
                writable: true,
                value: fill,
            });
        }
    } catch (error) {
        /* Some engines expose a non-configurable crypto object; the other shims
           still apply, and this limitation is reported in the module docs. */
    }

    window.requestAnimationFrame = (callback) => {
        if (typeof callback !== "function") {
            return 0;
        }
        const id = rafNextId;
        rafNextId += 1;
        rafQueue.push({ id, callback });
        return id;
    };
    window.cancelAnimationFrame = (id) => {
        const index = rafQueue.findIndex((entry) => entry.id === id);
        if (index >= 0) {
            rafQueue.splice(index, 1);
        }
    };

    window.__vcmFlushRaf = (timestamp = 0) => {
        const pending = rafQueue.splice(0, rafQueue.length);
        for (const entry of pending) {
            entry.callback(timestamp);
        }
        return pending.length;
    };
})();
"""


class Rational(BaseModel):
    """Integer rational rate, e.g. ``30000/1001`` for 29.97 fps."""

    model_config = ConfigDict(frozen=True)

    num: int = Field(gt=0)
    den: int = Field(gt=0)

    def seconds(self, frame: int) -> float:
        """Derived display time; canonical time remains the integer frame."""
        return (frame * self.den) / self.num


class FrameRequest(BaseModel):
    """Everything the executor needs for one deterministic frame."""

    frame: int = Field(ge=0)
    fps: Rational
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    seed: int = 0
    props: dict[str, Any] = Field(default_factory=dict)


class FrameResult(BaseModel):
    """Straight, sRGB, 8-bit RGBA pixels for one composition-local frame.

    ``rgba`` is the canonical payload (row-major, ``width * height * 4`` bytes,
    straight alpha).  ``png`` keeps the exact browser screenshot for tests and
    debugging; callers writing video frames should drop it to save memory.
    """

    model_config = ConfigDict(frozen=True)

    frame: int = Field(ge=0)
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    pixel_format: Literal["rgba8"] = "rgba8"
    alpha_mode: Literal["straight"] = "straight"
    color_space: Literal["srgb"] = "srgb"
    rgba: bytes
    png: bytes | None = None


# ------------------------------------------------------------------ sandbox
# OS sandbox wrapping for untrusted compositions (plan v3.6 §10, §30).
#
# The browser context alone is not a full sandbox. The isolated build
# worker can run under a helper built here: Linux ``bwrap`` (verified
# against bubblewrap 0.11.1) fronted by ``prlimit`` for CPU/RSS/NPROC/FSIZE
# caps. ``nsjail``/``sandbox-exec`` argv builders land when a host carrying
# those binaries is available for golden-shape tests; until then requesting
# them is a ``POLICY`` refusal, never a silent downgrade.
#
# Guarantees of every generated prefix (asserted by regression tests):
# * default no network (``--unshare-net``; ``--unshare-all`` already implies it),
# * the composition tree is mounted read-only, scratch space is a separate
#   writable bind — the package can never rewrite its own source,
# * the child runs as an unprivileged uid/gid (``--unshare-user`` + ``--uid``),
# * the environment is cleared (``--clearenv`` + minimal ``PATH``): no API key,
#   proxy setting or credential can cross, because none is passed at all,
# * list argv only, no shell; limits are numeric and bounded.


class SandboxProfile(BaseModel):
    """OS isolation request for one composition run.

    ``helper`` ``"auto"`` picks ``bwrap`` on Linux and reports unavailable
    elsewhere; ``"none"`` means "no OS wrapping" (explicit, auditable).
    ``user`` is the sandbox uid/gid (``None`` = 65534, ``nobody``).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    helper: str = "auto"  # auto | bwrap | none
    user: int | None = None
    cpu_sec: int = Field(default=120, gt=0, le=3600)
    memory_mb: int = Field(default=2048, gt=0, le=32768)
    max_processes: int = Field(default=64, gt=0, le=4096)
    max_file_mb: int = Field(default=512, gt=0, le=8192)
    no_net: bool = True
    policy: IsolationPolicy = "ISOLATION_REQUIRED"
    wall_seconds: int = Field(default=300, gt=0, le=3600)
    cpu_quota_pct: int = Field(default=200, gt=0, le=1600)


_SANDBOX_NOBODY = 65534
_SANDBOX_USER = "vidcraft-sbx"  # dedicated unprivileged account when present


def resolve_sandbox_uid() -> int:
    """Pick the sandbox uid: ``VIDCRAFT_SANDBOX_USER`` wins (uid or name).

    Falls back to the dedicated ``vidcraft-sbx`` account when it exists,
    else 65534 (``nobody``). Never raises: worst case is the least
    privileged generic id.
    """
    import os as _os

    raw = _os.environ.get("VIDCRAFT_SANDBOX_USER", "").strip()
    if raw:
        if raw.isdigit():
            return int(raw)
        try:
            import pwd as _pwd

            return _pwd.getpwnam(raw).pw_uid
        except (KeyError, ImportError, AttributeError):  # noqa: BLE001 — fall through
            pass
    try:
        import pwd as _pwd

        return _pwd.getpwnam(_SANDBOX_USER).pw_uid
    except (KeyError, ImportError, AttributeError):  # noqa: BLE001
        return _SANDBOX_NOBODY

_SANDBOX_HELPERS: dict[str, tuple[str, ...]] = {
    "linux": ("bwrap",),
    "darwin": (),
    "win32": (),
}


def _sandbox_names(system: str) -> tuple[str, ...]:
    key = (system or "").lower()
    if key.startswith("linux"):
        return _SANDBOX_HELPERS["linux"]
    if key.startswith("darwin"):
        return _SANDBOX_HELPERS["darwin"]
    if key.startswith("win"):
        return _SANDBOX_HELPERS["win32"]
    return ()


def _sandbox_unavailable(
    profile: SandboxProfile, helper: str, hint: str
) -> DomainError:
    return err(
        "SANDBOX_UNAVAILABLE",
        "OS sandbox is not available for this composition run: "
        + _clip(f"{helper}: {hint}"),
        location={"helper": helper},
        details={"helper": helper, "no_net": profile.no_net,
                 "reason": _clip(hint)},
        recoverable=True,
        suggestions=[
            {"action": "install_os_sandbox",
             "reason": "provide bubblewrap on Linux before running untrusted "
                       "compositions with OS isolation"},
        ],
    )


def sandbox_status(
    profile: SandboxProfile | None = None,
    *,
    platform: str | None = None,
) -> dict[str, Any]:
    """Report OS sandbox availability without launching anything.

    Returns ``{"available", "helper", "no_net", "limits", "reason"}`` with
    helper *names* only — never absolute host paths.
    """
    wanted = (profile.helper if profile is not None else "auto").strip().lower()
    if wanted == "none":
        return {"available": False, "helper": "none",
                "no_net": True, "limits": "none",
                "reason": "OS wrapping explicitly disabled by profile"}
    if wanted not in ("auto", "bwrap"):
        raise err(
            "POLICY",
            f"sandbox helper {wanted!r} is not supported by this builder; "
            "only 'bwrap' (Linux) is implemented",
            location={"helper": wanted},
            details={"helper": wanted, "reason": "unsupported_sandbox_helper"},
            suggestions=[{"action": "use_bwrap_or_none"}],
        )
    names = _sandbox_names(platform if platform is not None else sys.platform)
    if "bwrap" not in names:
        return {"available": False, "helper": wanted,
                "no_net": True, "limits": "none",
                "reason": "no OS sandbox helper is implemented for this platform"}
    path = which("bwrap")
    if not path:
        return {"available": False, "helper": "bwrap",
                "no_net": True, "limits": "none",
                "reason": "bubblewrap not found on PATH"}
    limits = "prlimit" if which("prlimit") else "none"
    report: dict[str, Any] = {"available": True, "helper": "bwrap",
                              "no_net": True, "limits": limits,
                              "reason": "bubblewrap with user, net and "
                                        "read-only bind isolation"}
    if limits == "none":
        report["reason"] += "; CPU/RAM/process/file caps unavailable (no prlimit)"
    return report


def sandbox_prefix(
    profile: SandboxProfile,
    *,
    composition_dir: str | Path,
    work_dir: str | Path,
    platform: str | None = None,
) -> list[str]:
    """Build the OS sandbox argv prefix for a composition run.

    Returns a list argv ending in ``"--"``; the caller appends the wrapped
    command. Raises ``SANDBOX_UNAVAILABLE`` when isolation was requested but
    the helper is missing, and ``POLICY`` for a non-absolute directory or an
    unimplemented helper. No secret, proxy value or host-specific detail ever
    enters the argv: the child environment is cleared (``--clearenv``).
    """
    wanted = profile.helper.strip().lower()
    if wanted == "none":
        return []
    status = sandbox_status(profile, platform=platform)
    if not status["available"]:
        raise _sandbox_unavailable(profile, str(status["helper"]),
                                   str(status["reason"]))
    comp = Path(composition_dir)
    work = Path(work_dir)
    if not comp.is_absolute() or not work.is_absolute():
        raise err(
            "POLICY",
            "sandbox directories must be absolute paths",
            location={"composition_dir": "composition_dir"},
            details={"reason": "sandbox_dir_not_absolute"},
            suggestions=[{"action": "pass_absolute_sandbox_dirs"}],
        )
    uid = profile.user if profile.user is not None else resolve_sandbox_uid()
    gid = uid
    prefix: list[str] = []
    if which("prlimit"):
        prefix.extend([
            "prlimit",
            f"--cpu={profile.cpu_sec}",
            f"--rss={profile.memory_mb * 1024 * 1024}",
            f"--nproc={profile.max_processes}",
            f"--fsize={profile.max_file_mb * 1024 * 1024}",
        ])
    prefix.extend([
        "bwrap",
        "--die-with-parent",
        "--unshare-all",
        "--unshare-user",
        "--uid", str(uid),
        "--gid", str(gid),
        "--clearenv",
        "--setenv", "PATH", "/usr/bin:/bin",
        "--ro-bind", str(comp), "/composition",
        "--bind", str(work), "/work",
        "--proc", "/proc",
        "--dev", "/dev",
        "--tmpfs", "/tmp",
        "--chdir", "/work",
    ])
    if profile.no_net:
        prefix.append("--unshare-net")
    prefix.append("--")
    return prefix


def sandbox_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """Child-process environment with proxies and credentials stripped.

    Single policy shared with the build worker: ``PATH`` survives, every
    proxy variable and every ``*_KEY``/``*_TOKEN``/``*_SECRET``/``*_PASSWORD``
    entry is dropped so an untrusted composition child can neither exfiltrate
    credentials nor reach the network through a proxy.
    """
    from vidcraft.codevideo.worker.compiler import scrubbed_env

    return scrubbed_env(base)


def isolation_capabilities(platform: str | None = None) -> dict[str, Any]:
    """Report separated browser and OS isolation capabilities for a platform."""
    target = (sys.platform if platform is None else platform).lower()
    host_platform = sys.platform.lower()
    same_host = target == host_platform
    status = sandbox_status(platform=target)
    render_probe = runtime.probe_render() if platform is None else runtime.probe_render(platform=target)

    if target.startswith("linux"):
        non_root = getattr(os, "geteuid", lambda: 1)() != 0 if same_host else True
        has_bwrap = bool(status.get("available"))
        has_prlimit = status.get("limits") == "prlimit"
        has_cgroup = cgroup_scope_available() if same_host else False
        os_enforced = bool(non_root and has_bwrap and has_prlimit)
        limitation: str | None = None
        if not non_root:
            limitation = "Linux Chromium namespace requires a non-root user"
        elif not has_bwrap:
            limitation = str(status.get("reason") or "bubblewrap not found on PATH")
        elif not has_prlimit:
            limitation = "prlimit not found on PATH"
        process_containment: dict[str, Any] = {
            "enforced": os_enforced,
            "mechanism": "bwrap_pid_user_ipc_namespaces" if os_enforced else "none",
            "non_root": non_root,
            "appcontainer": False,
            "job_object": False,
            "kill_on_close": os_enforced,
        }
        network_isolation: dict[str, Any] = {
            "enforced": os_enforced,
            "os_layer": "network_namespace_loopback_only" if os_enforced else "none",
            "browser_layer": "playwright_route_abort_and_websocket_close",
        }
        filesystem_isolation: dict[str, Any] = {
            "enforced": os_enforced,
            "os_layer": "bwrap_readonly_mounts_private_tmpfs" if os_enforced else "none",
            "browser_layer": "file_scheme_confined_to_composition_dir",
        }
        resource_budgeting: dict[str, Any] = {
            "enforced": os_enforced,
            "prlimit": has_prlimit,
            "cgroup_v2_user_scope": has_cgroup,
            "limits": (
                ["memory", "cpu", "processes", "file_size", "wall_clock"]
                if (has_prlimit and has_cgroup)
                else (["cpu", "processes", "file_size", "wall_clock"] if has_prlimit else [])
            ),
        }
        if limitation:
            process_containment["limitation"] = limitation
            network_isolation["limitation"] = limitation
            filesystem_isolation["limitation"] = limitation
    elif target.startswith("win"):
        win_limitation = (
            "No Windows OS browser sandbox (AppContainer) is shipped; "
            "WindowsJobObject handles child process-tree termination and memory limits only"
        )
        process_containment = {
            "enforced": False,
            "mechanism": "windows_job_object_child_containment",
            "appcontainer": False,
            "job_object": True,
            "kill_on_close": True,
            "limitation": win_limitation,
        }
        network_isolation = {
            "enforced": False,
            "os_layer": "none",
            "browser_layer": "playwright_route_abort_and_websocket_close",
            "limitation": "Browser request-layer blocking only; no Windows OS network isolation",
        }
        filesystem_isolation = {
            "enforced": False,
            "os_layer": "none",
            "browser_layer": "file_scheme_confined_to_composition_dir",
            "limitation": "No Windows OS filesystem namespace",
        }
        resource_budgeting = {
            "enforced": False,
            "prlimit": False,
            "cgroup_v2_user_scope": False,
            "job_object": True,
            "limitation": "Job Object memory/process caps exist for child helpers, not Playwright OS isolation",
        }
    else:
        other_limitation = f"No OS Chromium namespace wrapper implemented for {target!r}"
        process_containment = {
            "enforced": False,
            "mechanism": "none",
            "appcontainer": False,
            "job_object": False,
            "limitation": other_limitation,
        }
        network_isolation = {
            "enforced": False,
            "os_layer": "none",
            "browser_layer": "playwright_route_abort_and_websocket_close",
            "limitation": other_limitation,
        }
        filesystem_isolation = {
            "enforced": False,
            "os_layer": "none",
            "browser_layer": "file_scheme_confined_to_composition_dir",
            "limitation": other_limitation,
        }
        resource_budgeting = {
            "enforced": False,
            "prlimit": False,
            "cgroup_v2_user_scope": False,
            "limitation": other_limitation,
        }

    return {
        "platform": target,
        "browser_functionality": {
            "configured": bool(render_probe.get("configured")) if same_host else False,
            "playwright": bool(render_probe.get("playwright")) if same_host else False,
            "reason": str(render_probe.get("reason", "")),
        },
        "process_containment": process_containment,
        "network_isolation": network_isolation,
        "filesystem_isolation": filesystem_isolation,
        "resource_budgeting": resource_budgeting,
        "driver_isolation": "host_process_scrubbed_env",
        "driver_isolation_detail": (
            "Playwright Node driver runs as a host process with scrubbed credentials "
            "and proxies outside Chromium's bwrap namespace"
        ),
    }


def resolve_browser_sandbox(
    settings: Any = None,
    *,
    policy: IsolationPolicy | None = None,
    require_os_isolation: bool = False,
    wall_seconds: int | None = None,
) -> tuple[SandboxProfile | None, dict[str, Any]]:
    """Resolve the browser OS isolation profile and report from policy/settings.

    ``ISOLATION_REQUIRED`` fails closed with ``SANDBOX_UNAVAILABLE`` if Linux
    non-root ``bwrap`` + ``prlimit`` are unavailable.
    """
    if require_os_isolation:
        effective_policy: IsolationPolicy = "ISOLATION_REQUIRED"
    elif policy is not None:
        effective_policy = policy
    elif settings is not None and getattr(settings, "browser_isolation", None) is not None:
        effective_policy = settings.browser_isolation
    else:
        effective_policy = _browser_isolation()

    if effective_policy not in ("ISOLATION_REQUIRED", "ISOLATION_BEST_EFFORT", "TRUSTED_LOCAL_ONLY"):
        raise err(
            "POLICY",
            f"invalid browser isolation policy {effective_policy!r}",
            location={"policy": str(effective_policy)},
            details={"policy": str(effective_policy)},
        )

    caps = isolation_capabilities()
    if effective_policy == "TRUSTED_LOCAL_ONLY":
        return None, {
            "policy": "TRUSTED_LOCAL_ONLY",
            "enforced": False,
            "helper": "none",
            "mode": "trusted_local_only",
            "limits": "none",
            "cgroup": False,
            "reason": "OS isolation disabled by TRUSTED_LOCAL_ONLY policy",
            "capabilities": caps,
        }

    effective_wall = 300 if wall_seconds is None else wall_seconds
    is_linux = sys.platform.startswith("linux")
    is_root = getattr(os, "geteuid", lambda: 1)() == 0
    status = sandbox_status()
    has_bwrap = bool(status.get("available"))
    has_prlimit = status.get("limits") == "prlimit"
    available = bool(is_linux and not is_root and has_bwrap and has_prlimit)

    if not available:
        if not is_linux:
            reason = f"OS Chromium namespace isolation is not available on platform {sys.platform!r}"
        elif is_root:
            reason = "The Chromium namespace requires a non-root Linux process"
        elif not has_bwrap:
            reason = str(status.get("reason") or "bubblewrap not found on PATH")
        else:
            reason = "The Chromium namespace requires prlimit"

        if effective_policy == "ISOLATION_REQUIRED":
            raise _sandbox_unavailable(
                SandboxProfile(policy="ISOLATION_REQUIRED", wall_seconds=effective_wall),
                str(status.get("helper", "bwrap")),
                reason,
            )
        return None, {
            "policy": "ISOLATION_BEST_EFFORT",
            "enforced": False,
            "helper": "none",
            "mode": "unisolated_fallback",
            "limits": "none",
            "cgroup": False,
            "limitation": reason,
            "reason": reason,
            "capabilities": caps,
        }

    cgroup = cgroup_scope_available()
    limits = "cgroup+prlimit" if cgroup else "prlimit"
    profile = SandboxProfile(
        max_processes=4096,
        wall_seconds=effective_wall,
        policy=effective_policy,
    )
    reason = "Linux bwrap + prlimit" + (" + systemd cgroup v2 user scope" if cgroup else "")
    return profile, {
        "policy": effective_policy,
        "enforced": True,
        "helper": "bwrap",
        "mode": "linux-bwrap",
        "limits": limits,
        "cgroup": cgroup,
        "reason": reason,
        "capabilities": caps,
    }


def enforce_browser_sandbox(
    sandbox: SandboxProfile | None = None,
    settings: Any = None,
) -> tuple[SandboxProfile | None, dict[str, Any]]:
    """Resolve or validate an explicit ``SandboxProfile`` against active policy.

    Always resolves via :func:`resolve_browser_sandbox` when ``sandbox`` is
    ``None`` (including when ``settings`` is ``None``). When ``sandbox`` is
    explicitly supplied, refuses ``helper="none"`` or unavailable hosts whenever
    ``ISOLATION_REQUIRED`` is active in ``settings``, env, or ``sandbox.policy``.
    """
    if sandbox is None:
        return resolve_browser_sandbox(settings)

    settings_required = (
        settings is not None and getattr(settings, "browser_isolation", None) == "ISOLATION_REQUIRED"
    )
    env_required = os.environ.get("VIDCRAFT_BROWSER_ISOLATION", "").strip() == "ISOLATION_REQUIRED"
    profile_required = sandbox.policy == "ISOLATION_REQUIRED"

    if settings_required or env_required or profile_required:
        if sandbox.helper.strip().lower() == "none" or not sandbox.no_net:
            raise _sandbox_unavailable(
                sandbox,
                sandbox.helper,
                "unisolated sandbox profile refused under ISOLATION_REQUIRED",
            )
        _, report = resolve_browser_sandbox(
            settings,
            policy="ISOLATION_REQUIRED",
            wall_seconds=sandbox.wall_seconds,
        )
        return sandbox, report

    if sandbox.helper.strip().lower() == "none":
        mode = "trusted_local_only" if sandbox.policy == "TRUSTED_LOCAL_ONLY" else "unisolated_fallback"
        return sandbox, {
            "policy": sandbox.policy,
            "enforced": False,
            "helper": "none",
            "mode": mode,
            "limits": "none",
            "cgroup": False,
            "reason": "OS isolation disabled by explicit SandboxProfile(helper='none')",
            "capabilities": isolation_capabilities(),
        }

    _, report = resolve_browser_sandbox(
        settings,
        policy="ISOLATION_BEST_EFFORT",
        wall_seconds=sandbox.wall_seconds,
    )
    return sandbox, {**report, "policy": sandbox.policy}


def _clip(value: object, limit: int = _MAX_REASON) -> str:
    """Collapse whitespace and truncate a reason before it enters an envelope."""
    text = " ".join(str(value).split())
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "\u2026"


def _browser_error(
    code: str,
    message: object,
    *,
    location: dict[str, Any] | None = None,
    details: dict[str, Any] | None = None,
    recoverable: bool = True,
    suggestions: list[dict[str, Any]] | None = None,
) -> DomainError:
    return err(
        code,
        _clip(message),
        location=location,
        details=details,
        recoverable=recoverable,
        suggestions=suggestions,
    )


def _needs_extra(reason: object) -> DomainError:
    return err(
        "NEEDS_EXTRA",
        _clip("browser frame rendering is not configured: " + str(reason)),
        recoverable=True,
        details={"stage": "render", "reason": _clip(reason)},
        suggestions=[
            {
                "action": "install_playwright_chromium",
                "reason": "run `playwright install chromium`; VIDCraft never "
                "downloads a browser during render and never uses the host "
                "chromium/chrome on PATH",
            },
            {
                "action": "install_os_sandbox",
                "reason": "provide bubblewrap/nsjail on Linux or sandbox-exec "
                "on macOS before running untrusted compositions",
            },
        ],
    )


class BrowserExecutor:
    """One managed Chromium, one local composition, integer frames.

    ``entry`` must resolve inside ``composition_dir``; the check runs in the
    constructor so a traversal attempt is rejected before a browser starts.
    Use as a context manager or call :meth:`start` / :meth:`close` explicitly.

    ``evaluate`` is a read-only inspection hook for tests and diagnostics; it
    is deliberately not part of the package-facing contract and must not be
    wired into MCP tools or package code.
    """

    def __init__(
        self,
        composition_dir: Path,
        entry: str,
        *,
        width: int,
        height: int,
        fps: Rational,
        seed: int = 0,
        timeout_ms: int = 15000,
        allow_network: bool = False,
        sandbox: SandboxProfile | None = None,
        cancel: Callable[[], bool] | None = None,
    ) -> None:
        try:
            root = Path(composition_dir).resolve()
        except (OSError, ValueError) as exc:
            raise _browser_error(
                "BROWSER_LOAD_FAILED",
                "composition directory is not a usable path",
                location={"composition_dir": "composition_dir"},
            ) from exc
        if not root.is_dir():
            raise _browser_error(
                "BROWSER_LOAD_FAILED",
                "composition directory does not exist",
                location={"composition_dir": "composition_dir"},
            )

        try:
            entry_path = Path(entry)
            target = (
                entry_path.resolve()
                if entry_path.is_absolute()
                else (root / entry_path).resolve()
            )
        except (OSError, ValueError) as exc:
            raise _browser_error(
                "BROWSER_LOAD_FAILED",
                "entry path cannot be resolved inside the composition directory",
                location={"entry": "entry"},
            ) from exc
        if not target.is_relative_to(root):
            raise _browser_error(
                "BROWSER_LOAD_FAILED",
                "entry must resolve inside the composition directory; "
                "path traversal and symlink escapes are refused",
                location={"entry": "entry"},
            )
        if not target.is_file():
            raise _browser_error(
                "BROWSER_LOAD_FAILED",
                "entry file does not exist inside the composition directory",
                location={"entry": "entry"},
            )

        if (
            isinstance(width, bool)
            or not isinstance(width, int)
            or isinstance(height, bool)
            or not isinstance(height, int)
            or width <= 0
            or height <= 0
        ):
            raise _browser_error(
                "BROWSER_START_FAILED", "width and height must be positive integers"
            )

        self.composition_dir = root
        self.entry = target.relative_to(root).as_posix()
        self.width = width
        self.height = height
        if isinstance(fps, Rational):
            self.fps = fps
        elif isinstance(fps, int) and not isinstance(fps, bool) and fps > 0:
            self.fps = Rational(num=fps, den=1)
        else:
            try:
                self.fps = Rational.model_validate(fps)
            except Exception as exc:  # noqa: BLE001 - pydantic input boundary
                raise _browser_error(
                    "BROWSER_START_FAILED",
                    "fps must be a positive rational such as {num: 30000, den: 1001}",
                ) from exc
        self.seed = int(seed) & 0xFFFFFFFF
        self.timeout_ms = max(1, int(timeout_ms))
        self.allow_network = bool(allow_network)
        if sandbox is not None and not isinstance(sandbox, SandboxProfile):
            raise _browser_error(
                "BROWSER_START_FAILED",
                "sandbox must be a SandboxProfile or None",
            )
        self.sandbox = sandbox
        self._cancel = cancel
        self._launcher_dir: tempfile.TemporaryDirectory[str] | None = None
        self._isolated = sandbox is not None and sandbox.helper.strip().lower() != "none"
        self._entry_uri = (f"file://{quote(str(NAMESPACE_COMPOSITION / self.entry))}"
                           if self._isolated else target.as_uri())
        self._driver: Any | None = None
        self._browser: Any | None = None
        self._context: Any | None = None
        self._page: Any | None = None
        self._started = False

    # -- capability ---------------------------------------------------------

    @staticmethod
    def probe() -> dict[str, Any]:
        """Read-only capability report; never starts Playwright or Chromium."""
        report = runtime.probe_render()
        return {
            "configured": bool(report.get("configured")),
            "reason": str(report.get("reason", "")),
            "chromium": report.get("chromium"),
        }

    # Alias: the API may be called either ``probe()`` or ``available()``.
    available = probe

    # -- lifecycle ----------------------------------------------------------

    def _check_cancelled(self) -> None:
        if self._cancel is not None and self._cancel():
            self._shutdown()
            raise err("CANCELLED", "browser render cancelled")

    def start(self) -> BrowserExecutor:
        """Launch managed Chromium, load the entry and install shims.

        Raises ``NEEDS_EXTRA`` when the managed browser is absent.  The host
        browser is never used as a fallback. The runtime probe reports OS
        sandbox helpers separately from the managed browser.
        Every failure tears the browser down before raising.
        """
        if self._started:
            return self
        self._check_cancelled()

        if self._isolated:
            assert self.sandbox is not None
            if (not sys.platform.startswith("linux")
                    or getattr(os, "geteuid", lambda: 0)() == 0
                    or self.sandbox.helper.strip().lower() not in ("auto", "bwrap")
                    or self.allow_network or not self.sandbox.no_net or self.sandbox.user is not None):
                raise _sandbox_unavailable(
                    self.sandbox, "bwrap", "the Chromium namespace requires the Linux offline non-root profile")
            sb_status = sandbox_status(self.sandbox)
            if not sb_status.get("available") or sb_status.get("limits") != "prlimit":
                raise _sandbox_unavailable(
                    self.sandbox,
                    str(sb_status.get("helper", "bwrap")),
                    str(sb_status.get("reason") or "bubblewrap and prlimit are required"),
                )

        report = self.probe()
        if not report["configured"]:
            raise _needs_extra(report["reason"])

        managed = runtime._managed_chromium_path()
        if not managed:
            raise _needs_extra(
                "Playwright's version-pinned managed Chromium executable was not "
                "found; the host browser is intentionally not used"
            )

        try:
            from playwright.sync_api import sync_playwright
        except Exception as exc:  # noqa: BLE001 - optional dependency boundary
            raise _needs_extra(
                "the Playwright Python package is not importable"
            ) from exc

        if self._isolated:
            assert self.sandbox is not None
            try:
                self._launcher_dir = tempfile.TemporaryDirectory(prefix="vidcraft-chromium-")
                managed = str(make_launcher(
                    Path(self._launcher_dir.name), Path(managed), self.composition_dir,
                    cpu_sec=self.sandbox.cpu_sec,
                    max_processes=self.sandbox.max_processes,
                    max_file_mb=self.sandbox.max_file_mb,
                    wall_seconds=self.sandbox.wall_seconds,
                    memory_mb=self.sandbox.memory_mb,
                    cpu_quota_pct=self.sandbox.cpu_quota_pct,
                ))
            except (OSError, DomainError) as exc:
                self._shutdown()
                if isinstance(exc, DomainError):
                    raise
                raise _sandbox_unavailable(
                    self.sandbox, "bwrap", "could not prepare the isolated Chromium launcher",
                ) from None

        self._check_cancelled()
        try:
            with _scrubbed_playwright_driver_env():
                self._driver = sync_playwright().start()
        except Exception as exc:  # noqa: BLE001 - driver errors are external
            self._shutdown()
            raise _browser_error(
                "BROWSER_START_FAILED",
                "could not start the Playwright driver",
                location={"stage": "driver_start"},
            ) from exc

        self._check_cancelled()
        try:
            self._browser = self._driver.chromium.launch(
                headless=True,
                executable_path=managed,
                env=_chromium_env(),
                chromium_sandbox=os.environ.get("VIDCRAFT_CHROMIUM_SANDBOX", "").strip().lower()
                in {"1", "true", "yes", "on"},
                args=list(_LAUNCH_ARGS),
                timeout=self.timeout_ms,
            )
        except Exception as exc:  # noqa: BLE001
            self._shutdown()
            if self._isolated:
                assert self.sandbox is not None
                raise _sandbox_unavailable(
                    self.sandbox, "bwrap", "could not launch Chromium inside the namespace",
                ) from None
            raise _browser_error(
                "BROWSER_START_FAILED",
                "could not launch the managed Chromium",
                location={"stage": "browser_launch"},
                suggestions=[{"action": "run_vidcraft_doctor"}],
            ) from exc

        self._check_cancelled()
        try:
            self._open_context()
        except BaseException:
            self._shutdown()
            raise
        self._check_cancelled()
        self._started = True
        return self

    def reset_context(self) -> None:
        """Open a fresh page and storage partition without restarting Chromium."""
        self._require_page()
        context = self._context
        assert context is not None
        try:
            context.close()
            self._page = None
            self._context = None
            self._open_context()
        except BaseException:
            self._shutdown()
            raise

    def _open_context(self) -> None:
        browser = self._browser
        assert browser is not None
        try:
            self._context = browser.new_context(
                viewport={"width": self.width, "height": self.height},
                device_scale_factor=1,
                reduced_motion="reduce",
                color_scheme="light",
                service_workers="block",
                timezone_id="UTC",
            )
            self._context.set_default_timeout(self.timeout_ms)
            self._context.set_default_navigation_timeout(self.timeout_ms)
            self._install_request_guard()
            self._context.add_init_script(
                script=_INIT_SCRIPT.replace("__VCM_SEED__", str(self.seed))
            )
            self._page = self._context.new_page()
        except DomainError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise _browser_error(
                "BROWSER_START_FAILED",
                "could not create the browser context",
                location={"stage": "context_setup"},
            ) from exc

        try:
            self._page.goto(self._entry_uri, wait_until="load", timeout=self.timeout_ms)
        except Exception as exc:  # noqa: BLE001
            raise _browser_error(
                "BROWSER_LOAD_FAILED",
                "could not load the composition entry",
                location={"stage": "navigation", "entry": self.entry},
            ) from exc

        try:
            # Explicit host-side polling: the page's rAF is virtualized and must
            # not be relied on by the readiness check itself.
            self._page.wait_for_function(
                _CONTRACT_JS, timeout=self.timeout_ms, polling=100
            )
        except Exception as exc:  # noqa: BLE001
            raise _browser_error(
                "BROWSER_CONTRACT_MISSING",
                "the composition entry must expose window.VidCraft.seek(frame) "
                "before rendering starts",
                location={"stage": "seek_contract", "entry": self.entry},
            ) from exc

        try:
            self._settle()
        except Exception as exc:  # noqa: BLE001
            raise _browser_error(
                "BROWSER_LOAD_FAILED",
                "could not settle fonts, images and frame callbacks after load",
                location={"stage": "startup_settle", "entry": self.entry},
            ) from exc

    def close(self) -> None:
        """Stop the page, browser and Playwright driver.  Safe to call twice."""
        self._shutdown()

    def _shutdown(self) -> None:
        self._started = False
        for attribute in ("_page", "_context", "_browser"):
            handle = getattr(self, attribute, None)
            if handle is not None:
                try:
                    handle.close()
                except Exception:  # noqa: BLE001 - cleanup never masks the error
                    pass
                setattr(self, attribute, None)
        if self._driver is not None:
            try:
                self._driver.stop()
            except Exception:  # noqa: BLE001
                pass
            self._driver = None
        if self._launcher_dir is not None:
            try:
                self._launcher_dir.cleanup()
            except OSError:
                pass
            self._launcher_dir = None

    def __enter__(self) -> BrowserExecutor:
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    # -- network ------------------------------------------------------------

    def _install_request_guard(self) -> None:
        """Block network schemes (unless opted in) and confine file reads."""
        context = self._context
        if context is None:
            return

        blocked = {"http", "https", "ws", "wss"}
        local_schemes = {"file", "data", "blob", "about"}

        def _file_is_inside_root(url: str) -> bool:
            parsed = urlparse(url)
            if parsed.netloc not in ("", "localhost"):
                return False  # UNC / remote file share
            requested = Path(url2pathname(parsed.path))
            if self._isolated:
                if not requested.is_relative_to(NAMESPACE_COMPOSITION):
                    return False
                requested = self.composition_dir / requested.relative_to(NAMESPACE_COMPOSITION)
            return requested.resolve().is_relative_to(self.composition_dir)

        def _route(route: Any) -> None:
            try:
                url = route.request.url
                scheme = url.split(":", 1)[0].lower()
            except Exception:  # noqa: BLE001 - malformed request: block it
                route.abort()
                return
            if not self.allow_network and (
                    scheme in blocked or scheme not in local_schemes):
                # Default posture is an allow-list, not just "no http": a
                # package must not reach chrome://, filesystem: or another
                # unvetted scheme.
                route.abort()
                return
            if scheme == "file":
                try:
                    allowed = _file_is_inside_root(url)
                except (OSError, ValueError):
                    allowed = False
                if not allowed:
                    route.abort()
                    return
            route.continue_()

        context.route("**/*", _route)

        # HTTP routing does not cover WebSockets. Fail before navigation
        # unless both guards can be installed in the offline context.
        if not self.allow_network:
            try:
                context.route_web_socket("**/*", lambda ws: ws.close())
            except Exception as exc:  # noqa: BLE001 - Playwright capability boundary
                raise _browser_error(
                    "SANDBOX_UNAVAILABLE",
                    "could not install the offline Chromium WebSocket guard",
                    location={"stage": "request_guard"},
                    suggestions=[{"action": "check_managed_chromium_installation"}],
                ) from exc

    # -- rendering ----------------------------------------------------------

    def _require_page(self) -> Any:
        if not self._started or self._page is None:
            raise _browser_error(
                "BROWSER_START_FAILED",
                "browser executor is not started; call start() or use it as a "
                "context manager before rendering",
            )
        return self._page

    def _page_handle(self) -> Any:
        """Page available during startup before ``_started`` flips true."""
        if self._page is None:
            raise _browser_error(
                "BROWSER_START_FAILED", "the browser page is not available"
            )
        return self._page

    def _flush_raf(self) -> None:
        page = self._page_handle()
        page.evaluate(_FLUSH_RAF_JS)

    def _settle(self) -> None:
        """Fonts + image decode + two virtual animation ticks (no wall clock)."""
        page = self._page_handle()
        page.evaluate(_FONTS_JS)
        page.evaluate(_IMAGES_JS)
        self._flush_raf()
        page.evaluate(_FONTS_JS)
        page.evaluate(_IMAGES_JS)
        self._flush_raf()

    def _screenshot(self, page: Any) -> bytes:
        from playwright.sync_api import TimeoutError as PlaywrightTimeout

        # The compositor can miss a capture on a loaded host. Retry the
        # capture of the same DOM state within the original timeout budget.
        options = {"omit_background": True, "type": "png", "full_page": False}
        if self.timeout_ms < 3000:
            return page.screenshot(timeout=self.timeout_ms, **options)
        first = self.timeout_ms // 2
        try:
            return page.screenshot(timeout=first, **options)
        except PlaywrightTimeout:
            return page.screenshot(timeout=self.timeout_ms - first, **options)

    def render(self, frame: int, props: dict[str, Any] | None = None,
               media: dict[str, str] | None = None) -> FrameResult:
        """Seek to ``frame`` and capture one straight-RGBA screenshot.

        ``props`` is exposed to the page as ``window.__VCM_PROPS__`` (and is kept
        on the :class:`FrameRequest`); the required seek contract itself takes
        the integer frame, matching master plan v3.6 §3.1/§25.
        ``window.__VCM_CONTEXT__`` exposes the versioned frame clock, dimensions
        and seed before each seek. ``timeSeconds`` is derived display time.

        ``media`` maps a manifest slot port to a ``data:`` URI for this frame.
        It is exposed as ``window.__VCM_MEDIA__`` and auto-applied to
        ``<img data-vc-slot="port">`` elements, which is the host-composite
        contract for ``video_slot``/``image_slot`` bindings: FFmpeg owns
        decoding, the page owns layout, and no raw video bytes cross into JS.
        """
        self._check_cancelled()
        if isinstance(frame, bool) or not isinstance(frame, int):
            raise _browser_error(
                "BROWSER_RENDER_FAILED",
                "frame must be a non-negative integer",
                location={"frame": str(frame)},
            )
        if frame < 0:
            raise _browser_error(
                "BROWSER_RENDER_FAILED",
                "frame must be a non-negative integer",
                location={"frame": frame},
            )
        if props is not None and not isinstance(props, dict):
            raise _browser_error(
                "BROWSER_RENDER_FAILED", "props must be a mapping or None"
            )

        request = FrameRequest(
            frame=frame,
            fps=self.fps,
            width=self.width,
            height=self.height,
            seed=self.seed,
            props=props or {},
        )
        page = self._require_page()
        context = {
            "version": FRAME_CONTEXT_VERSION,
            "frame": request.frame,
            "fps": request.fps.model_dump(),
            "timeSeconds": request.fps.seconds(request.frame),
            "width": request.width,
            "height": request.height,
            "seed": request.seed,
        }

        stage = "frame_setup"
        try:
            page.evaluate(
                """
                ([context, props, media]) => {
                    Object.freeze(context.fps);
                    window.__VCM_CONTEXT__ = Object.freeze(context);
                    window.__VCM_PROPS__ = props;
                    window.__VCM_MEDIA__ = media || {};
                    window.__VCM_FRAME__ = context.frame;
                    for (const el of document.querySelectorAll('[data-vc-slot]')) {
                        const port = el.getAttribute('data-vc-slot');
                        const uri = (media || {})[port];
                        if (typeof uri === 'string' && uri.length > 0) {
                            if (el.tagName === 'IMG') { el.src = uri; }
                            else { el.style.backgroundImage = "url('" + uri + "')"; }
                            el.setAttribute('data-vc-bound', '1');
                        }
                    }
                    if (typeof window.__vcmSetFrame !== "function") {
                        throw new Error("deterministic frame shim is missing");
                    }
                    window.__vcmSetFrame(context.frame);
                }
                """,
                [context, request.props, media or {}],
            )
            stage = "seek"
            page.evaluate("(frame) => window.VidCraft.seek(frame)", request.frame)
            stage = "frame_settle"
            self._settle()
            self._check_cancelled()
            stage = "screenshot"
            png = self._screenshot(page)
            self._check_cancelled()
        except DomainError:
            self._shutdown()
            raise
        except Exception as exc:  # noqa: BLE001 - browser errors are external
            self._shutdown()
            raise _browser_error(
                "BROWSER_RENDER_FAILED",
                "could not render the composition frame",
                location={"stage": stage, "entry": self.entry, "frame": request.frame},
                suggestions=[{"action": "inspect_composition_source"}],
            ) from exc

        try:
            rgba, png_bytes = self._decode_png(png)
        except Exception as exc:  # noqa: BLE001
            self._shutdown()
            raise _browser_error(
                "BROWSER_RENDER_FAILED",
                "the composition frame produced an invalid capture",
                location={"stage": "capture_decode", "entry": self.entry,
                          "frame": request.frame},
            ) from exc

        return FrameResult(
            frame=request.frame,
            width=self.width,
            height=self.height,
            rgba=rgba,
            png=png_bytes,
        )

    def _decode_png(self, png: bytes) -> tuple[bytes, bytes]:
        """Convert a browser PNG to row-major straight RGBA and verify size."""
        data = bytes(png)
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            if image.size != (self.width, self.height):
                raise ValueError(
                    "capture is " + str(image.size) + ", expected "
                    + str((self.width, self.height))
                )
            rgba = image.convert("RGBA").tobytes("raw", "RGBA")
        expected = self.width * self.height * 4
        if len(rgba) != expected:
            raise ValueError(
                "RGBA length is " + str(len(rgba)) + ", expected " + str(expected)
            )
        return rgba, data

    # -- diagnostics --------------------------------------------------------

    def evaluate(self, script: str, arg: Any = None) -> Any:
        """Evaluate a read-only expression/page function for tests and checks.

        This is **not** for package code or MCP exposure: it exists so tests can
        inspect DOM state (network status, clock values) without another tool.
        """
        page = self._require_page()
        if arg is None:
            return page.evaluate(script)
        return page.evaluate(script, arg)

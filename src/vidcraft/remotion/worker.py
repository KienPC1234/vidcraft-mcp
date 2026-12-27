"""Fixed-argv subprocess bridge to the optional Node/Remotion worker.

No shell, no package installation, no implicit browser download. Child
environment strips credential/proxy variables. On Linux a bubblewrap prefix
isolates the whole Node+Chromium process tree when available; required
isolation fails closed, while best-effort retries directly and reports the
actual sandbox mode in ``_adapter``.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from vidcraft.codevideo.worker.compiler import scrubbed_env
from vidcraft.domain.errors import err
from vidcraft.platforms import detached_process_options, kill_process_tree
from vidcraft.remotion.probe import require_remotion

REMOTION_SANDBOX_MODES = ("best_effort", "required", "off")
_DEFAULT_TIMEOUT_SEC = 300
_POLL_SEC = 0.05
_PATH_TOKEN = re.compile(r"(?:[A-Za-z]:)?[/\\][^\s:'\"`]+")
_BWRAP_UNAVAILABLE = (
    "creating new namespace failed",
    "operation not permitted",
    "no permissions to create new namespace",
    "resource temporarily unavailable",
    "setting up uid map",
    "bwrap:",
)


def sandbox_mode() -> str:
    raw = os.environ.get("VIDCRAFT_REMOTION_SANDBOX", "best_effort").strip().lower()
    if raw in ("0", "false", "no", "off", "none"):
        return "off"
    if raw in ("required", "strict", "isolation_required"):
        return "required"
    return "best_effort"


def effective_sandbox_mode(settings: Any = None, *, require_os_isolation: bool = False) -> str:
    """Combine the Remotion override with VidCraft's host isolation policy.

    A required host policy (``VIDCRAFT_BROWSER_ISOLATION=ISOLATION_REQUIRED`` or
    an explicit ``require_os_isolation=True``) overrides an ``off``/best-effort
    Remotion setting so Remotion never claims isolation it did not apply.
    """
    requested = sandbox_mode()
    policy = str(getattr(settings, "browser_isolation", "ISOLATION_BEST_EFFORT"))
    if require_os_isolation or policy == "ISOLATION_REQUIRED":
        return "required"
    return requested


def _sanitize_detail(text: str, limit: int = 240) -> str:
    clean = _PATH_TOKEN.sub("<path>", " ".join(str(text or "").split()))
    return clean[:limit]


def _bwrap_prefix(*, runtime_root: Path, source_dir: Path, work_dir: Path,
                  bundle_root: Path, browser_dir: Path, node_bin: Path,
                  timeout_sec: int) -> list[str]:
    prefix: list[str] = []
    prlimit = shutil.which("prlimit")
    if prlimit:
        prefix.extend([
            prlimit,
            f"--cpu={max(60, timeout_sec)}",
            f"--rss={8192 * 1024 * 1024}",
            # RLIMIT_NPROC is per-UID: a low value starves bwrap/Chromium on
            # shared hosts with many existing user tasks, so keep it generous.
            "--nproc=4096",
            f"--fsize={4096 * 1024 * 1024}",
        ])
    prefix.extend([
        "bwrap",
        "--die-with-parent",
        "--unshare-all",
        "--unshare-user",
        "--uid", "0",
        "--gid", "0",
        "--ro-bind", "/usr", "/usr",
        "--ro-bind", "/bin", "/bin",
        "--ro-bind", "/lib", "/lib",
    ])
    for optional in ("/lib64", "/sbin", "/usr/sbin"):
        if Path(optional).exists():
            prefix.extend(["--ro-bind", optional, optional])
    prefix.extend([
        "--ro-bind", "/etc", "/etc",
        "--ro-bind", str(runtime_root), "/runtime",
        "--ro-bind", str(node_bin.parent), "/nodebin",
        "--ro-bind", str(source_dir), "/source",
        "--bind", str(work_dir), "/work",
        "--bind", str(bundle_root), "/bundles",
        "--ro-bind", str(browser_dir), "/browser",
        "--proc", "/proc",
        "--dev", "/dev",
        "--tmpfs", "/dev/shm",
        "--tmpfs", "/tmp",
        "--chdir", "/runtime",
        "--clearenv",
        "--setenv", "PATH", "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        "--setenv", "HOME", "/tmp",
        "--setenv", "TMPDIR", "/tmp",
        "--setenv", "XDG_CACHE_HOME", "/tmp/.cache",
        "--setenv", "XDG_CONFIG_HOME", "/tmp/.config",
        "--setenv", "REMOTION_BRING_LO_UP", "1",
        "--",
    ])
    return prefix


def _remap_request_for_sandbox(request: dict[str, Any], source_dir: Path,
                               work_dir: Path) -> dict[str, Any]:
    mapped = dict(request)
    browser = Path(str(request.get("browser_executable", "")))
    mapped["source_dir"] = "/source"
    mapped["work_dir"] = "/work"
    mapped["bundle_root"] = "/bundles"
    mapped["browser_executable"] = f"/browser/{browser.name}"
    if "output" in mapped and isinstance(mapped["output"], str):
        mapped["output"] = "/work/" + Path(mapped["output"]).name
    if "output_dir" in mapped and isinstance(mapped["output_dir"], str):
        mapped["output_dir"] = "/work/" + Path(mapped["output_dir"]).name
    return mapped


def _looks_like_bwrap_failure(stderr: str) -> bool:
    low = (stderr or "").lower()
    return any(marker in low for marker in _BWRAP_UNAVAILABLE)


def _execute(argv: list[str], *, cwd: Path, env: dict[str, str], timeout: float,
             cancel: Callable[[], bool] | None) -> tuple[int | None, str, bool, bool]:
    """Run one attempt with file-backed stderr (no pipe deadlock)."""
    started = time.perf_counter()
    proc: subprocess.Popen[bytes] | None = None
    timed_out = False
    cancelled = False
    with tempfile.TemporaryFile() as err_file:
        try:
            proc = subprocess.Popen(
                argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=err_file, shell=False,
                **detached_process_options(),
            )
            while proc.poll() is None:
                if cancel is not None and cancel():
                    cancelled = True
                    kill_process_tree(proc)
                    break
                if time.perf_counter() - started > timeout:
                    timed_out = True
                    kill_process_tree(proc)
                    break
                time.sleep(_POLL_SEC)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                kill_process_tree(proc)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            returncode = proc.returncode
        finally:
            if proc is not None and proc.poll() is None:
                kill_process_tree(proc)
            err_file.seek(0)
            stderr = err_file.read(16 * 1024).decode("utf-8", errors="replace")
    return returncode, stderr, timed_out, cancelled


def run_worker(
    request: dict[str, Any],
    *,
    timeout_sec: int | None = None,
    cancel: Callable[[], bool] | None = None,
    sandbox: str | None = None,
) -> dict[str, Any]:
    """Execute one worker request and return the parsed response mapping.

    Raises domain errors for NEEDS_EXTRA, CANCELLED, REMOTION_TIMEOUT,
    SANDBOX_UNAVAILABLE and worker-reported failures. No partial output is
    published by the worker: its response is written atomically only after
    success.
    """
    info = require_remotion()
    runtime_root = Path(info["runtime_root"])
    node_bin = Path(str(info["node_path"]))
    browser = str(info["browser_path"])
    mode = (sandbox or sandbox_mode()).strip().lower()
    if mode == "best-effort":
        mode = "best_effort"
    if mode not in REMOTION_SANDBOX_MODES:
        raise err("POLICY", f"unknown Remotion sandbox mode {mode!r}", location={"sandbox": mode})
    work_dir = Path(str(request["work_dir"])).resolve()
    bundle_root = Path(str(request["bundle_root"])).resolve()
    source_dir = Path(str(request["source_dir"])).resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    bundle_root.mkdir(parents=True, exist_ok=True)
    browser_exec = Path(browser)

    bwrap_available = bool(shutil.which("bwrap"))
    if mode == "required" and not bwrap_available:
        raise err(
            "SANDBOX_UNAVAILABLE",
            "Remotion sandbox is required but bubblewrap is unavailable",
            location={"backend": "remotion"},
            details={"helper": "bwrap", "mode": mode},
            suggestions=[{"action": "install bubblewrap on Linux or lower the isolation policy"}],
        )

    timeout = int(timeout_sec or os.environ.get("VIDCRAFT_REMOTION_TIMEOUT_SEC", str(_DEFAULT_TIMEOUT_SEC)))
    timeout = max(5, min(3600, timeout))
    started = time.perf_counter()

    worker_env = scrubbed_env()
    worker_env.update({
        "HOME": str(work_dir),
        "TMPDIR": str(work_dir),
        "XDG_CACHE_HOME": str(work_dir / ".cache"),
        "XDG_CONFIG_HOME": str(work_dir / ".config"),
        "NO_COLOR": "1",
        "FORCE_COLOR": "0",
        "CI": "1",
    })
    worker_env.pop("NODE_PATH", None)

    attempts = [True, False] if (mode != "off" and bwrap_available) else [False]
    last_failure: str = ""
    for attempt_index, use_bwrap in enumerate(attempts):
        request_path = work_dir / f"request-{os.getpid()}-{time.monotonic_ns()}.json"
        response_path = work_dir / "response.json"
        response_path.unlink(missing_ok=True)
        effective_request = dict(request)
        effective_request["browser_executable"] = str(browser_exec)
        if use_bwrap:
            effective_request = _remap_request_for_sandbox(effective_request, source_dir, work_dir)
            effective_request["work_dir"] = "/work"
            effective_request["bundle_root"] = "/bundles"
            request_path.write_text(json.dumps(effective_request, ensure_ascii=False), encoding="utf-8")
            prefix = _bwrap_prefix(
                runtime_root=runtime_root, source_dir=source_dir,
                work_dir=work_dir, bundle_root=bundle_root,
                browser_dir=browser_exec.parent, node_bin=node_bin,
                timeout_sec=timeout,
            )
            argv = prefix + [
                f"/nodebin/{node_bin.name}", "/runtime/worker.mjs",
                f"/work/{request_path.name}", "/work/response.json",
            ]
        else:
            request_path.write_text(json.dumps(effective_request, ensure_ascii=False), encoding="utf-8")
            argv = [str(node_bin), str(runtime_root / "worker.mjs"), str(request_path), str(response_path)]
        try:
            remaining = max(1.0, timeout - (time.perf_counter() - started))
            returncode, stderr, timed_out, cancelled = _execute(
                argv, cwd=runtime_root, env=worker_env, timeout=remaining, cancel=cancel,
            )
            if cancelled:
                raise err(
                    "CANCELLED", "Remotion render was cancelled",
                    location={"backend": "remotion"}, details={"reason": "cancelled"},
                )
            if timed_out:
                raise err(
                    "REMOTION_TIMEOUT",
                    f"Remotion worker exceeded the {timeout}s budget and was terminated",
                    location={"backend": "remotion"}, details={"timeout_sec": timeout},
                    suggestions=[{"action": "reduce frame count or raise the operator timeout"}],
                )
            if not response_path.is_file():
                last_failure = _sanitize_detail(stderr)
                is_bwrap_failure = use_bwrap and _looks_like_bwrap_failure(stderr)
                if is_bwrap_failure and attempt_index + 1 < len(attempts):
                    # best_effort: retry without bwrap and report direct honestly.
                    continue
                if is_bwrap_failure and mode == "required":
                    raise err(
                        "SANDBOX_UNAVAILABLE",
                        "Remotion sandbox could not create an isolated namespace",
                        location={"backend": "remotion"},
                        details={"helper": "bwrap", "mode": mode, "returncode": returncode},
                        suggestions=[{"action": "enable unprivileged user namespaces or lower the isolation policy"}],
                    )
                raise err(
                    "REMOTION_RENDER_FAILED",
                    "Remotion worker exited without a response"
                    + (f": {last_failure}" if last_failure else ""),
                    location={"backend": "remotion"},
                    details={"returncode": returncode, "sandbox": "bwrap" if use_bwrap else "direct"},
                )
            try:
                payload = json.loads(response_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, ValueError):
                raise err(
                    "REMOTION_RENDER_FAILED",
                    "Remotion worker returned an unreadable response",
                    location={"backend": "remotion"},
                ) from None
            if not isinstance(payload, dict) or not payload.get("ok"):
                error = payload.get("error") if isinstance(payload, dict) else {}
                code = str((error or {}).get("code", "REMOTION_RENDER_FAILED"))
                message = _sanitize_detail(str((error or {}).get("message", "Remotion worker failed")), 500)
                safe_codes = {"SCHEMA": "SCHEMA", "POLICY": "POLICY", "NEEDS_EXTRA": "NEEDS_EXTRA"}
                mapped = safe_codes.get(code, "REMOTION_RENDER_FAILED")
                raise err(
                    mapped,
                    f"Remotion worker failed ({code}): {message}",
                    location={"backend": "remotion"},
                    details={
                        "worker_code": code,
                        "sandbox": "bwrap" if use_bwrap else "direct",
                        "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
                    },
                )
            payload = dict(payload)
            payload["_adapter"] = {
                "sandbox": "bwrap" if use_bwrap else "direct",
                "isolation_requested": mode,
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
                "worker_version": payload.get("worker_version") or "remotion-worker/2",
            }
            return payload
        finally:
            request_path.unlink(missing_ok=True)
            response_path.unlink(missing_ok=True)
    raise err("REMOTION_RENDER_FAILED", "Remotion worker could not start", location={"backend": "remotion"},
              details={"reason": last_failure})


def run_worker_in_tempdir(
    request: dict[str, Any],
    *,
    work_root: Path,
    timeout_sec: int | None = None,
    cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Convenience wrapper allocating a fresh work directory under ``work_root``."""
    work_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="remotion-work-", dir=work_root) as temp:
        work = Path(temp)
        req = dict(request)
        req["work_dir"] = str(work)
        if "bundle_root" not in req:
            req["bundle_root"] = str(work / "bundles")
        return run_worker(req, timeout_sec=timeout_sec, cancel=cancel)


__all__ = [
    "REMOTION_SANDBOX_MODES",
    "effective_sandbox_mode",
    "run_worker",
    "run_worker_in_tempdir",
    "sandbox_mode",
]

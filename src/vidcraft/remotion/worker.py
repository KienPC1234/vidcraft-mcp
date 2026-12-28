"""Fixed-argv subprocess bridge to the optional Node/Remotion worker.

No shell, no package installation, no implicit browser download. Child
environment strips credential/proxy variables. On Linux a bubblewrap prefix
isolates the whole Node+Chromium process tree when available; required
isolation fails closed, while best-effort retries directly and reports the
actual sandbox mode in ``_adapter``.
"""
from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading as _threading
import time
import uuid as _uuid
from pathlib import Path
from typing import Any, Callable

from vidcraft.codevideo.worker.compiler import scrubbed_env
from vidcraft.domain.errors import DomainError, err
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
                  timeout_sec: int, fontconfig_dir: Path | None = None) -> list[str]:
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
    ])
    if fontconfig_dir is not None:
        # Chrome inside a fresh /tmp tmpfs otherwise rebuilds fontconfig's
        # cache (~1 s per worker). Mount a persistent cache under XDG_CACHE_HOME.
        prefix.extend([
            "--dir", "/tmp/.cache",
            "--bind", str(fontconfig_dir), "/tmp/.cache/fontconfig",
        ])
    prefix.extend([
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
    runtime: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute one worker request and return the parsed response mapping.

    Raises domain errors for NEEDS_EXTRA, CANCELLED, REMOTION_TIMEOUT,
    SANDBOX_UNAVAILABLE and worker-reported failures. No partial output is
    published by the worker: its response is written atomically only after
    success.
    """
    info = runtime if runtime is not None else require_remotion()
    if not info.get("runtime_root") or not info.get("node_path"):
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
    fontconfig_dir = bundle_root.parent / "fontconfig"
    fontconfig_dir.mkdir(parents=True, exist_ok=True)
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

    if mode == "required" and bwrap_available:
        # Required isolation never falls back to direct execution.
        attempts = [True]
    elif mode == "best_effort" and bwrap_available:
        attempts = [True, False]
    else:
        attempts = [False]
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
                timeout_sec=timeout, fontconfig_dir=fontconfig_dir,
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
                error = payload.get("error") if isinstance(payload, dict) else None
                if not isinstance(error, dict):
                    error = {}
                code = str(error.get("code", "REMOTION_RENDER_FAILED"))
                message = _sanitize_detail(str(error.get("message", "Remotion worker failed")), 500)
                mapped = code if code in _SAFE_WORKER_CODES else "REMOTION_RENDER_FAILED"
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


# ---------------------------------------------------------------- persistent still sessions

_SESSION_LOCK = _threading.Lock()
_SESSIONS: dict[str, "_PersistentSession"] = {}
_SESSION_IDLE_SEC = 60.0
_SESSION_MAX = 2
_SAFE_WORKER_CODES = frozenset({
    "SCHEMA", "POLICY", "NEEDS_EXTRA",
    "REMOTION_BUNDLE_FAILED", "REMOTION_COMPOSITION_FAILED",
    "REMOTION_COMPOSITION_MISMATCH", "REMOTION_FRAME_COUNT",
    "REMOTION_FRAMES_FAILED", "REMOTION_MEDIA_FAILED",
    "REMOTION_PREVIEW_BUILD_FAILED", "REMOTION_STILL_FAILED",
})


class _PersistentSession:
    """One sandboxed, long-lived ``worker.mjs --serve`` process for stills.

    The Node worker keeps a single Chromium browser and serve-url bundle;
    every request still gets a fresh work subdirectory and Python re-checks
    trust/package bytes before dispatching. One session is keyed by project,
    exact package hash, sandbox mode and runtime/browser fingerprint so
    different projects/packages never share browser state.
    """

    def __init__(self, *, key: str, runtime_root: Path, node_bin: Path,
                 browser_executable: Path, source_dir: Path, bundle_root: Path,
                 work_dir: Path, use_bwrap: bool, env: dict[str, str],
                 fontconfig_dir: Path, requested_mode: str = "best_effort"):
        import subprocess

        self.key = key
        self.runtime_root = runtime_root
        self.node_bin = node_bin
        self.browser_executable = browser_executable
        self.source_dir = source_dir
        self.bundle_root = bundle_root
        self.work_dir = work_dir
        self.use_bwrap = use_bwrap
        self.requested_mode = requested_mode
        self.env = env
        self.lock = _threading.Lock()
        self.last_used = time.monotonic()
        self.created = self.last_used
        self._stderr = tempfile.TemporaryFile()
        self.work_dir.mkdir(parents=True, exist_ok=True)
        if use_bwrap:
            prefix = _bwrap_prefix(
                runtime_root=runtime_root, source_dir=source_dir,
                work_dir=work_dir, bundle_root=bundle_root,
                browser_dir=browser_executable.parent, node_bin=node_bin,
                timeout_sec=3600, fontconfig_dir=fontconfig_dir,
            )
            argv = prefix + [f"/nodebin/{node_bin.name}", "/runtime/worker.mjs", "--serve"]
        else:
            argv = [str(node_bin), str(runtime_root / "worker.mjs"), "--serve"]
        self.proc = subprocess.Popen(
            argv, cwd=str(runtime_root), env=env, stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL, stderr=self._stderr, shell=False,
            **detached_process_options(),
        )
        self._reaper: _threading.Timer | None = None
        self._schedule_reap(_SESSION_IDLE_SEC)

    def _schedule_reap(self, delay: float) -> None:
        timer = _threading.Timer(max(1.0, delay), self._maybe_reap)
        timer.daemon = True
        self._reaper = timer
        timer.start()

    def _maybe_reap(self) -> None:
        if not self.lock.acquire(blocking=False):
            self._schedule_reap(1.0)
            return
        try:
            idle = time.monotonic() - self.last_used
            if idle < _SESSION_IDLE_SEC:
                self._schedule_reap(_SESSION_IDLE_SEC - idle)
                return
            with _SESSION_LOCK:
                if _SESSIONS.get(self.key) is self:
                    _SESSIONS.pop(self.key, None)
            self.close()
        finally:
            self.lock.release()

    def alive(self) -> bool:
        return self.proc.poll() is None

    def stderr_text(self) -> str:
        try:
            self._stderr.seek(0)
            return self._stderr.read(16 * 1024).decode("utf-8", errors="replace")
        except (OSError, ValueError):
            return ""

    def request(self, request: dict[str, Any], *, timeout: float,
                cancel: Callable[[], bool] | None,
                error_prefix: str = "") -> dict[str, Any]:
        import json as _json

        with self.lock:
            if not self.alive():
                raise RuntimeError("persistent Remotion worker is not running")
            request_id = _uuid.uuid4().hex[:12]
            req_dir = self.work_dir / f"req-{request_id}"
            req_dir.mkdir(parents=True, exist_ok=True)
            effective = dict(request)
            if self.use_bwrap:
                effective["source_dir"] = "/source"
                effective["work_dir"] = f"/work/{req_dir.name}"
                effective["bundle_root"] = "/bundles"
                effective["browser_executable"] = f"/browser/{self.browser_executable.name}"
                output_name = str(effective.pop("output_name", "frame.png"))
                effective["output"] = f"/work/{req_dir.name}/{Path(output_name).name}"
                node_req = f"/work/req-{request_id}.json"
                node_resp = f"/work/resp-{request_id}.json"
            else:
                effective["source_dir"] = str(self.source_dir)
                effective["work_dir"] = str(req_dir)
                effective["bundle_root"] = str(self.bundle_root)
                effective["browser_executable"] = str(self.browser_executable)
                output_name = str(effective.pop("output_name", "frame.png"))
                effective["output"] = str(req_dir / Path(output_name).name)
                node_req = str(self.work_dir / f"req-{request_id}.json")
                node_resp = str(self.work_dir / f"resp-{request_id}.json")
            request_host = self.work_dir / f"req-{request_id}.json"
            response_host = self.work_dir / f"resp-{request_id}.json"
            request_host.write_text(_json.dumps(effective, ensure_ascii=False), encoding="utf-8")
            line = _json.dumps({"request": node_req, "response": node_resp}) + "\n"
            try:
                assert self.proc.stdin is not None
                self.proc.stdin.write(line.encode("utf-8"))
                self.proc.stdin.flush()
            except (BrokenPipeError, OSError) as exc:
                raise RuntimeError(f"persistent Remotion worker pipe closed: {exc}") from exc
            started = time.perf_counter()
            cancelled = False
            timed_out = False
            keep_output = False
            payload: dict[str, Any] | None = None
            while True:
                if cancel is not None and cancel():
                    cancelled = True
                    kill_process_tree(self.proc)
                    break
                if time.perf_counter() - started > timeout:
                    timed_out = True
                    kill_process_tree(self.proc)
                    break
                if response_host.is_file():
                    try:
                        parsed = _json.loads(response_host.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        parsed = None
                    if isinstance(parsed, dict):
                        payload = parsed
                        break
                if not self.alive():
                    break
                time.sleep(0.015)
            self.last_used = time.monotonic()
            if cancelled:
                self.close()
                raise err("CANCELLED", "Remotion render was cancelled",
                          location={"backend": "remotion"}, details={"reason": "cancelled"})
            if timed_out:
                self.close()
                raise err(
                    "REMOTION_TIMEOUT",
                    f"Remotion worker exceeded the {int(timeout)}s budget and was terminated",
                    location={"backend": "remotion"}, details={"timeout_sec": int(timeout)},
                )
            try:
                if payload is None:
                    detail = _sanitize_detail(self.stderr_text() or "worker exited without a response")
                    self.close()
                    raise RuntimeError(detail)
                if not payload.get("ok"):
                    error = payload.get("error") if isinstance(payload, dict) else None
                    if not isinstance(error, dict):
                        error = {}
                    code = str(error.get("code", "REMOTION_RENDER_FAILED"))
                    message = _sanitize_detail(str(error.get("message", "Remotion worker failed")), 500)
                    mapped = code if code in _SAFE_WORKER_CODES else "REMOTION_RENDER_FAILED"
                    raise err(
                        mapped, f"Remotion worker failed ({code}): {message}",
                        location={"backend": "remotion"},
                        details={"worker_code": code, "sandbox": "bwrap" if self.use_bwrap else "direct"},
                    )
                payload = dict(payload)
                payload["_adapter"] = {
                    "sandbox": "bwrap" if self.use_bwrap else "direct",
                    "isolation_requested": self.requested_mode,
                    "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
                    "worker_version": payload.get("worker_version") or "remotion-worker/2",
                    "persistent": True,
                }
                payload["work_output"] = str(req_dir / Path(output_name).name)
                payload["work_dir"] = str(req_dir)
                keep_output = True
                return payload
            finally:
                # Request/response JSON are transport only; the output under
                # req_dir is removed by the service after it copies the PNG.
                for path in (request_host, response_host):
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
                if not keep_output and req_dir.is_dir():
                    shutil.rmtree(req_dir, ignore_errors=True)

    def close(self) -> None:
        if self._reaper is not None:
            try:
                self._reaper.cancel()
            except Exception:  # noqa: BLE001
                pass
        try:
            if self.proc.poll() is None:
                kill_process_tree(self.proc)
                try:
                    self.proc.wait(timeout=5)
                except Exception:  # noqa: BLE001
                    pass
        finally:
            for stream in (self.proc.stdin, self._stderr):
                try:
                    if stream is not None:
                        stream.close()
                except OSError:
                    pass
            shutil.rmtree(self.work_dir, ignore_errors=True)


def close_persistent_sessions() -> None:
    """Terminate every cached persistent worker (tests / interpreter exit)."""
    with _SESSION_LOCK:
        sessions = list(_SESSIONS.values())
        _SESSIONS.clear()
    for session in sessions:
        session.close()


def run_worker_still_persistent(
    request: dict[str, Any],
    *,
    session_key: str,
    timeout_sec: int | None = None,
    cancel: Callable[[], bool] | None = None,
    sandbox: str | None = None,
    runtime: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Render a still through a bounded persistent sandboxed worker.

    Falls back to the one-shot :func:`run_worker` for unusual failures so a
    crashed/unsupported persistent session never breaks an approved render.
    Cancellation/timeouts remain hard failures and tear the session down.
    """
    info = runtime if runtime is not None else require_remotion()
    if not info.get("runtime_root") or not info.get("node_path"):
        info = require_remotion()
    runtime_root = Path(info["runtime_root"])
    node_bin = Path(str(info["node_path"]))
    browser_executable = Path(str(info["browser_path"]))
    mode = (sandbox or sandbox_mode()).strip().lower()
    if mode == "best-effort":
        mode = "best_effort"
    if mode not in REMOTION_SANDBOX_MODES:
        raise err("POLICY", f"unknown Remotion sandbox mode {mode!r}", location={"sandbox": mode})
    bundle_root = Path(str(request["bundle_root"])).resolve()
    source_dir = Path(str(request["source_dir"])).resolve()
    bundle_root.mkdir(parents=True, exist_ok=True)
    fontconfig_dir = bundle_root.parent / "fontconfig"
    fontconfig_dir.mkdir(parents=True, exist_ok=True)
    sessions_root = bundle_root.parent / "sessions"
    sessions_root.mkdir(parents=True, exist_ok=True)
    timeout = int(timeout_sec or os.environ.get("VIDCRAFT_REMOTION_TIMEOUT_SEC", str(_DEFAULT_TIMEOUT_SEC)))
    timeout = max(5, min(3600, timeout))
    bwrap_available = bool(shutil.which("bwrap"))
    if mode == "required" and not bwrap_available:
        raise err(
            "SANDBOX_UNAVAILABLE",
            "Remotion sandbox is required but bubblewrap is unavailable",
            location={"backend": "remotion"},
            details={"helper": "bwrap", "mode": mode},
        )
    full_key = f"{session_key}|{mode}|{info.get('runtime_fingerprint', '')}|{info.get('browser_version', '')}"
    force_direct = False
    base_env = scrubbed_env()
    base_env.update({"NO_COLOR": "1", "FORCE_COLOR": "0", "CI": "1"})
    base_env.pop("NODE_PATH", None)

    def _new_session(use_bwrap: bool) -> _PersistentSession:
        work_dir = Path(tempfile.mkdtemp(prefix="sess-", dir=sessions_root))
        env = dict(base_env)
        env.update({
            "HOME": str(work_dir) if not use_bwrap else "/tmp",
            "TMPDIR": str(work_dir) if not use_bwrap else "/tmp",
            "XDG_CACHE_HOME": str(work_dir / ".cache") if not use_bwrap else "/tmp/.cache",
            "XDG_CONFIG_HOME": str(work_dir / ".config") if not use_bwrap else "/tmp/.config",
        })
        return _PersistentSession(
            key=full_key, runtime_root=runtime_root, node_bin=node_bin,
            browser_executable=browser_executable, source_dir=source_dir,
            bundle_root=bundle_root, work_dir=work_dir, use_bwrap=use_bwrap,
            env=env, fontconfig_dir=fontconfig_dir, requested_mode=mode,
        )

    def _get_session() -> _PersistentSession | None:
        stale: list[tuple[_PersistentSession, bool]] = []
        with _SESSION_LOCK:
            now = time.monotonic()
            for existing_key, existing in list(_SESSIONS.items()):
                if not existing.alive():
                    if existing.lock.acquire(blocking=False):
                        _SESSIONS.pop(existing_key, None)
                        stale.append((existing, True))
                elif now - existing.last_used > _SESSION_IDLE_SEC:
                    # Never close a session whose request lock is held (a
                    # long render can outlive the idle window).
                    if existing.lock.acquire(blocking=False):
                        if time.monotonic() - existing.last_used > _SESSION_IDLE_SEC:
                            _SESSIONS.pop(existing_key, None)
                            stale.append((existing, True))
                        else:
                            existing.lock.release()
            session = _SESSIONS.get(full_key)
            if session is None:
                while len(_SESSIONS) >= _SESSION_MAX:
                    victim_key = None
                    victim = None
                    for key, candidate in sorted(
                            _SESSIONS.items(), key=lambda kv: kv[1].last_used):
                        if candidate.lock.acquire(blocking=False):
                            victim_key, victim = key, candidate
                            break
                    if victim is None:
                        break
                    assert victim_key is not None
                    _SESSIONS.pop(victim_key, None)
                    stale.append((victim, True))
                if len(_SESSIONS) >= _SESSION_MAX:
                    # All cached sessions are busy: respect the hard cap and
                    # let the caller fall back to a one-shot worker.
                    session = None
                else:
                    use_bwrap = (not force_direct) and mode != "off" and bwrap_available
                    session = _new_session(use_bwrap)
                    _SESSIONS[full_key] = session
        for old, locked in stale:
            try:
                old.close()
            finally:
                if locked:
                    try:
                        old.lock.release()
                    except RuntimeError:
                        pass
        return session

    original_request = dict(request)
    persistent_request = dict(request)
    persistent_request["output_name"] = Path(str(persistent_request.get("output", "frame.png"))).name
    persistent_request.pop("output", None)
    request = persistent_request
    last_error = ""
    for attempt in range(2):
        session = _get_session()
        if session is None:
            break
        try:
            return session.request(request, timeout=float(timeout), cancel=cancel)
        except DomainError:
            raise
        except Exception as exc:  # noqa: BLE001 — recover/fallback once
            last_error = _sanitize_detail(str(exc))
            with _SESSION_LOCK:
                if _SESSIONS.get(full_key) is session:
                    _SESSIONS.pop(full_key, None)
            use_bwrap = session.use_bwrap
            stderr = session.stderr_text()
            session.close()
            if attempt == 0 and session.use_bwrap and _looks_like_bwrap_failure(stderr + " " + last_error):
                if mode == "required":
                    raise err(
                        "SANDBOX_UNAVAILABLE",
                        "Remotion sandbox could not create an isolated namespace",
                        location={"backend": "remotion"},
                        details={"helper": "bwrap", "mode": mode},
                    )
                # best_effort: retry direct under the requested mode/key so
                # isolation_requested stays accurate and the direct session is
                # reused without re-probing bwrap every call.
                force_direct = True
                continue
            if attempt == 0 and not use_bwrap:
                # Retry once on a direct path failure (e.g. a crashed worker);
                # the stale session was already removed above.
                continue
            break
    # Last resort: the one-shot sandboxed worker (same trust/package inputs).
    return run_worker(original_request, timeout_sec=timeout, cancel=cancel,
                      sandbox=mode, runtime=info)


atexit.register(close_persistent_sessions)

"""Background job manager: long renders never block the MCP request.

One FIFO worker (bounds CPU/RAM), segment-level progress, cancellation that
kills the ffmpeg process tree, request coalescing (same revision+preset
returns the running job instead of a duplicate), and time estimates so the
agent waits instead of spamming job.get.

Jobs persist to meta/jobs.json. Anything still marked running/queued when
the process (re)starts is flipped to interrupted (master §11).
"""
from __future__ import annotations

import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from vidcraft.domain.errors import DomainError
from vidcraft.settings import Settings
from vidcraft.storage.store import write_json

_POLL_MS = 2000


class Cancelled(Exception):
    pass


class JobContext:
    """Passed to worker functions. Cooperative cancellation + progress.

    job_id is filled in by the manager before the worker runs, so workers
    can register their ffmpeg process for kill-on-cancel without hacks.
    """

    def __init__(self, job_id: str, cancel: threading.Event,
                 on_progress: Callable[[str, int, int], None],
                 on_proc: Callable[[subprocess.Popen | None], None]):
        self.job_id = job_id
        self._cancel = cancel
        self._report = on_progress
        self.on_proc = on_proc
        self._abort_callbacks: list[Callable[[], None]] = []

    def on_abort(self, cleanup: Callable[[], None]) -> None:
        """Register worker-owned artifact cleanup if this job fails or is cancelled."""
        self._abort_callbacks.append(cleanup)

    def _abort(self) -> None:
        for cleanup in reversed(self._abort_callbacks):
            try:
                cleanup()
            except Exception:  # noqa: BLE001 — cleanup must preserve the original job error
                continue
        self._abort_callbacks.clear()

    def check(self) -> None:
        if self._cancel.is_set():
            raise Cancelled("job cancelled")

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def progress(self, stage: str, done: int, total: int) -> None:
        self._report(stage, max(0, done), max(1, total))


class _Manager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="vidcraft-job")
        self._jobs: dict[str, dict[str, Any]] = {}
        self._cancel: dict[str, threading.Event] = {}
        self._procs: dict[str, subprocess.Popen] = {}
        self._by_key: dict[str, str] = {}
        self._loaded: set[str] = set()  # projects whose disk state was adopted

    # -- persistence ------------------------------------------------------
    def _path(self, s: Settings, project_id: str):
        return s.project_dir(project_id) / "meta" / "jobs.json"

    def _ensure_loaded(self, s: Settings, project_id: str) -> None:
        """Adopt disk state once per process (startup recovery). In-memory is
        the source of truth afterwards; reloading on every call would mark
        live jobs as interrupted and break coalescing."""
        if project_id in self._loaded:
            return
        self._loaded.add(project_id)
        import json

        p = self._path(s, project_id)
        if not p.exists():
            return
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return
        for jid, rec in data.items():
            if rec.get("status") in ("queued", "running"):
                rec["status"] = "interrupted"
                rec["error"] = {"code": "INTERRUPTED",
                                "message": "server restarted mid-job; resubmit to retry"}
            self._jobs[jid] = rec
            if rec.get("dedupe_key") and rec.get("status") in ("queued", "running"):
                self._by_key[rec["dedupe_key"]] = jid

    def _save(self, s: Settings, project_id: str) -> None:
        mine = {jid: r for jid, r in self._jobs.items()
                if r.get("project_id") == project_id}
        # keep the file small: last 50 jobs per project
        items = sorted(mine.items(), key=lambda kv: kv[1].get("created_at", 0))[-50:]
        write_json(self._path(s, project_id), dict(items))

    # -- public API --------------------------------------------------------
    def submit(self, s: Settings, project_id: str, job_type: str, revision: int,
               dedupe_key: str, estimate_sec: float,
               fn: Callable[[JobContext], dict]) -> dict:
        """Submit work. Returns the live record immediately (never blocks)."""
        with self._lock:
            self._ensure_loaded(s, project_id)
            old = self._by_key.get(dedupe_key)
            if old is not None:
                rec = self._jobs.get(old)
                if rec is not None and rec.get("status") in ("queued", "running"):
                    return dict(rec)  # coalesce: no duplicate render
            jid = f"job_{uuid.uuid4().hex[:8]}"
            now = time.time()
            rec = {"job_id": jid, "type": job_type, "project_id": project_id,
                   "revision": revision, "status": "queued",
                   "progress": {"stage": "queued", "done": 0, "total": 1},
                   "estimate_sec": round(max(1.0, estimate_sec), 1),
                   "poll_interval_ms": _POLL_MS,
                   "artifacts": {}, "warnings": [], "error": None,
                   "created_at": now, "started_at": None, "finished_at": None,
                   "dedupe_key": dedupe_key}
            self._jobs[jid] = rec
            self._cancel[jid] = threading.Event()
            self._by_key[dedupe_key] = jid
            self._save(s, project_id)

        def _runner() -> None:
            ctx = JobContext(jid, self._cancel[jid],
                             lambda st, d, t: self._progress(s, project_id, jid, st, d, t),
                             lambda proc: self.register_proc(jid, proc))
            with self._lock:
                r = self._jobs.get(jid)
                if r is None or r.get("status") != "queued":
                    return
                r["status"] = "running"
                r["started_at"] = time.time()
                self._save(s, project_id)
            try:
                ctx.check()
                artifacts = fn(ctx) or {}
                with self._lock:
                    r = self._jobs.get(jid)
                    if r is None:
                        raise Cancelled("job no longer exists")
                    ctx.check()
                    previous = dict(r)
                    r["status"] = "completed"
                    r["artifacts"] = artifacts
                    r["progress"] = {"stage": "done", "done": 1, "total": 1}
                    r["finished_at"] = time.time()
                    try:
                        self._save(s, project_id)
                    except OSError:
                        # Do not expose a completed record that failed publication.
                        self._jobs[jid] = previous
                        raise
                    self._by_key.pop(r.get("dedupe_key", ""), None)
            except Cancelled as e:
                ctx._abort()
                self._finish_cancelled(s, project_id, jid, str(e))
            except Exception as e:  # noqa: BLE001 — job failure must not kill the worker
                ctx._abort()
                with self._lock:
                    r = self._jobs.get(jid)
                    if r is not None:
                        r["status"] = "failed"
                        r["artifacts"] = {}
                        if isinstance(e, DomainError):
                            r["error"] = e.payload
                        elif job_type.startswith("analysis."):
                            r["error"] = {"code": "MEDIA", "message": "Local analysis failed"}
                        else:
                            r["error"] = {"code": "RENDER_FAILED", "message": str(e)[:800]}
                        r["finished_at"] = time.time()
                        self._by_key.pop(r.get("dedupe_key", ""), None)
                        self._save(s, project_id)

        self._pool.submit(_runner)
        with self._lock:
            return dict(self._jobs[jid])

    def _progress(self, s: Settings, project_id: str, jid: str,
                  stage: str, done: int, total: int) -> None:
        with self._lock:
            r = self._jobs.get(jid)
            if r is None:
                return
            r["progress"] = {"stage": stage, "done": done, "total": total}
            self._save(s, project_id)

    def _finish_cancelled(self, s: Settings, project_id: str, jid: str, msg: str) -> None:
        with self._lock:
            r = self._jobs.get(jid)
            if r is not None:
                r["status"] = "cancelled"
                r["error"] = {"code": "CANCELLED", "message": msg[:300]}
                r["finished_at"] = time.time()
                self._by_key.pop(r.get("dedupe_key", ""), None)
                self._save(s, project_id)

    def get(self, s: Settings, project_id: str, job_id: str) -> dict:
        with self._lock:
            self._ensure_loaded(s, project_id)
            rec = self._jobs.get(job_id)
            if rec is None or rec.get("project_id") != project_id:
                from vidcraft.domain.errors import err as _err

                raise _err("NOT_FOUND", f"Job {job_id} not found",
                           location={"job_id": job_id})
            out = dict(rec)
            out.pop("dedupe_key", None)
            out["poll_interval_ms"] = _POLL_MS
            return out

    def cancel(self, s: Settings, project_id: str, job_id: str) -> dict:
        with self._lock:
            self._ensure_loaded(s, project_id)
            rec = self._jobs.get(job_id)
            if rec is None or rec.get("project_id") != project_id:
                from vidcraft.domain.errors import err as _err

                raise _err("NOT_FOUND", f"Job {job_id} not found",
                           location={"job_id": job_id})
            if rec.get("status") not in ("queued", "running"):
                return {"job_id": job_id, "status": rec.get("status"),
                        "cancelled": False,
                        "note": "job already finished; nothing to cancel"}
            ev = self._cancel.get(job_id)
            if ev is not None:
                ev.set()
            proc = self._procs.pop(job_id, None)
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except Exception:  # noqa: BLE001 — already exited
                pass
        # the worker observes the flag and records cancelled; report intent now
        return {"job_id": job_id, "status": "cancelling", "cancelled": True,
                "note": "worker stops at the next segment boundary; poll job.get"}

    # -- ffmpeg process tracking (kill on cancel) ---------------------------
    def register_proc(self, job_id: str, proc: subprocess.Popen | None) -> None:
        with self._lock:
            if proc is None:
                self._procs.pop(job_id, None)
            else:
                self._procs[job_id] = proc

    def is_cancelled(self, job_id: str) -> bool:
        ev = self._cancel.get(job_id)
        return bool(ev is not None and ev.is_set())


_MANAGER = _Manager()


def submit(s: Settings, project_id: str, job_type: str, revision: int,
           dedupe_key: str, estimate_sec: float,
           fn: Callable[[JobContext], dict]) -> dict:
    return _MANAGER.submit(s, project_id, job_type, revision,
                           dedupe_key, estimate_sec, fn)


def get_job(s: Settings, project_id: str, job_id: str) -> dict:
    return _MANAGER.get(s, project_id, job_id)


def cancel_job(s: Settings, project_id: str, job_id: str) -> dict:
    return _MANAGER.cancel(s, project_id, job_id)


def estimate_render(total_sec: float, n_segments: int, preset: str) -> float:
    """Cheap heuristic so the agent can decide to wait. Calibrated on the
    reference machine (1080x1920 ~0.3s/s veryfast); re-measure per machine
    with `vidcraft diagnostics` instead of trusting this number."""
    factor = 0.4 if preset == "veryfast" else 1.2
    return max(2.0, total_sec * factor + n_segments * 0.6 + 1.0)

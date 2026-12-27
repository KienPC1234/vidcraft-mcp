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
_TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled", "interrupted"})
_MAX_WAIT_MS = 30_000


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
        self._cond = threading.Condition(self._lock)
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="vidcraft-job")
        self._jobs: dict[str, dict[str, Any]] = {}
        self._cancel: dict[str, threading.Event] = {}
        self._procs: dict[str, subprocess.Popen] = {}
        self._by_key: dict[str, str] = {}
        self._loaded: set[str] = set()  # projects whose disk state was adopted
        self._listeners: list[Callable[[str, str, dict[str, Any]], None]] = []

    def add_listener(self, fn: Callable[[str, str, dict[str, Any]], None]) -> None:
        with self._cond:
            if fn not in self._listeners:
                self._listeners.append(fn)

    def remove_listener(self, fn: Callable[[str, str, dict[str, Any]], None]) -> None:
        with self._cond:
            self._listeners = [item for item in self._listeners if item is not fn]

    @staticmethod
    def _emit(listeners: list[Callable[[str, str, dict[str, Any]], None]],
              project_id: str, job_id: str, snapshot: dict[str, Any]) -> None:
        for fn in listeners:
            try:
                fn(project_id, job_id, dict(snapshot))
            except Exception:  # noqa: BLE001 — listeners must never break jobs
                continue

    @staticmethod
    def _snapshot(rec: dict[str, Any]) -> dict[str, Any]:
        out = dict(rec)
        out.pop("dedupe_key", None)
        status = out.get("status")
        out.setdefault("seq", 1)
        out.setdefault("recoverable", status in ("interrupted", "cancelled"))
        out["poll_interval_ms"] = 0 if status in _TERMINAL_STATUSES else _POLL_MS
        return out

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
            if not isinstance(rec, dict):
                continue
            if rec.get("status") in ("queued", "running"):
                rec["status"] = "interrupted"
                rec["error"] = {"code": "INTERRUPTED",
                                "message": "server restarted mid-job; resubmit to retry"}
                rec["recoverable"] = True
                rec["seq"] = int(rec.get("seq", 1)) + 1
            else:
                rec.setdefault("seq", 1)
                rec.setdefault("recoverable", rec.get("status") in ("interrupted", "cancelled"))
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
    def record_completed(self, s: Settings, project_id: str, job_type: str,
                         revision: int, dedupe_key: str,
                         artifacts: dict[str, Any], *,
                         estimate_sec: float = 0.0) -> dict[str, Any]:
        """Persist an immediately completed job record (e.g. verified cache hit)."""
        with self._cond:
            self._ensure_loaded(s, project_id)
            existing: dict[str, Any] | None = None
            for candidate in self._jobs.values():
                if (candidate.get("project_id") == project_id
                        and candidate.get("dedupe_key") == dedupe_key
                        and candidate.get("status") == "completed"
                        and candidate.get("revision") == revision):
                    existing = candidate
                    break
            now = time.time()
            if existing is not None:
                jid = str(existing["job_id"])
                existing["artifacts"] = dict(artifacts)
                existing["finished_at"] = now
                existing["poll_interval_ms"] = 0
                existing["seq"] = int(existing.get("seq", 1)) + 1
                rec = existing
            else:
                jid = f"job_{uuid.uuid4().hex[:8]}"
                rec = {
                    "job_id": jid, "type": job_type, "project_id": project_id,
                    "revision": revision, "status": "completed",
                    "seq": 1, "recoverable": False,
                    "progress": {"stage": "done", "done": 1, "total": 1},
                    "estimate_sec": round(max(0.0, estimate_sec), 1),
                    "poll_interval_ms": 0,
                    "artifacts": dict(artifacts), "warnings": [], "error": None,
                    "created_at": now, "started_at": now, "finished_at": now,
                    "dedupe_key": dedupe_key,
                }
                self._jobs[jid] = rec
            self._save(s, project_id)
            self._cond.notify_all()
            snap = self._snapshot(rec)
            listeners = list(self._listeners)
        self._emit(listeners, project_id, jid, snap)
        return snap

    def submit(self, s: Settings, project_id: str, job_type: str, revision: int,
               dedupe_key: str, estimate_sec: float,
               fn: Callable[[JobContext], dict]) -> dict:
        """Submit work. Returns the live record immediately (never blocks)."""
        with self._cond:
            self._ensure_loaded(s, project_id)
            old = self._by_key.get(dedupe_key)
            if old is not None:
                rec = self._jobs.get(old)
                if rec is not None and rec.get("status") in ("queued", "running"):
                    return self._snapshot(rec)  # coalesce: no duplicate render
            jid = f"job_{uuid.uuid4().hex[:8]}"
            now = time.time()
            rec = {"job_id": jid, "type": job_type, "project_id": project_id,
                   "revision": revision, "status": "queued",
                   "seq": 1, "recoverable": False,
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
            self._cond.notify_all()
            submit_snap = self._snapshot(rec)
            listeners = list(self._listeners)
        self._emit(listeners, project_id, jid, submit_snap)

        def _runner() -> None:
            ctx = JobContext(jid, self._cancel[jid],
                             lambda st, d, t: self._progress(s, project_id, jid, st, d, t),
                             lambda proc: self.register_proc(jid, proc))
            with self._cond:
                r = self._jobs.get(jid)
                if r is None or r.get("status") != "queued":
                    return
                r["status"] = "running"
                r["started_at"] = time.time()
                r["seq"] = int(r.get("seq", 1)) + 1
                r["recoverable"] = False
                self._save(s, project_id)
                self._cond.notify_all()
                run_snap = self._snapshot(r)
                run_listeners = list(self._listeners)
            self._emit(run_listeners, project_id, jid, run_snap)
            try:
                ctx.check()
                artifacts = fn(ctx) or {}
                with self._cond:
                    r = self._jobs.get(jid)
                    if r is None:
                        raise Cancelled("job no longer exists")
                    ctx.check()
                    previous = dict(r)
                    r["status"] = "completed"
                    r["artifacts"] = artifacts
                    r["progress"] = {"stage": "done", "done": 1, "total": 1}
                    r["finished_at"] = time.time()
                    r["seq"] = int(r.get("seq", 1)) + 1
                    r["recoverable"] = False
                    try:
                        self._save(s, project_id)
                    except OSError:
                        # Do not expose a completed record that failed publication.
                        self._jobs[jid] = previous
                        raise
                    self._by_key.pop(r.get("dedupe_key", ""), None)
                    self._cond.notify_all()
                    done_snap = self._snapshot(r)
                    done_listeners = list(self._listeners)
                self._emit(done_listeners, project_id, jid, done_snap)
            except Cancelled as e:
                ctx._abort()
                self._finish_cancelled(s, project_id, jid, str(e))
            except Exception as e:  # noqa: BLE001 — job failure must not kill the worker
                ctx._abort()
                fail_snap: dict[str, Any] | None = None
                fail_listeners: list[Callable[[str, str, dict[str, Any]], None]] = []
                with self._cond:
                    r = self._jobs.get(jid)
                    if r is not None:
                        r["status"] = "failed"
                        r["artifacts"] = {}
                        if isinstance(e, DomainError):
                            r["error"] = e.payload
                            r["recoverable"] = bool(e.payload.get("recoverable", True))
                        elif job_type.startswith("analysis."):
                            r["error"] = {"code": "MEDIA", "message": "Local analysis failed"}
                            r["recoverable"] = False
                        else:
                            r["error"] = {"code": "RENDER_FAILED", "message": str(e)[:800]}
                            r["recoverable"] = False
                        r["finished_at"] = time.time()
                        r["seq"] = int(r.get("seq", 1)) + 1
                        self._by_key.pop(r.get("dedupe_key", ""), None)
                        self._save(s, project_id)
                        self._cond.notify_all()
                        fail_snap = self._snapshot(r)
                        fail_listeners = list(self._listeners)
                if fail_snap is not None:
                    self._emit(fail_listeners, project_id, jid, fail_snap)

        self._pool.submit(_runner)
        with self._cond:
            out = self._snapshot(self._jobs[jid])
            out["poll_interval_ms"] = _POLL_MS
            return out

    def _progress(self, s: Settings, project_id: str, jid: str,
                  stage: str, done: int, total: int) -> None:
        with self._cond:
            r = self._jobs.get(jid)
            if r is None:
                return
            r["progress"] = {"stage": stage, "done": done, "total": total}
            r["seq"] = int(r.get("seq", 1)) + 1
            self._save(s, project_id)
            self._cond.notify_all()
            snap = self._snapshot(r)
            listeners = list(self._listeners)
        self._emit(listeners, project_id, jid, snap)

    def _finish_cancelled(self, s: Settings, project_id: str, jid: str, msg: str) -> None:
        snap: dict[str, Any] | None = None
        listeners: list[Callable[[str, str, dict[str, Any]], None]] = []
        with self._cond:
            r = self._jobs.get(jid)
            if r is not None:
                r["status"] = "cancelled"
                r["error"] = {"code": "CANCELLED", "message": msg[:300]}
                r["finished_at"] = time.time()
                r["seq"] = int(r.get("seq", 1)) + 1
                r["recoverable"] = True
                self._by_key.pop(r.get("dedupe_key", ""), None)
                self._save(s, project_id)
                self._cond.notify_all()
                snap = self._snapshot(r)
                listeners = list(self._listeners)
        if snap is not None:
            self._emit(listeners, project_id, jid, snap)

    def get(self, s: Settings, project_id: str, job_id: str) -> dict:
        with self._cond:
            self._ensure_loaded(s, project_id)
            rec = self._jobs.get(job_id)
            if rec is None or rec.get("project_id") != project_id:
                from vidcraft.domain.errors import err as _err

                raise _err("NOT_FOUND", f"Job {job_id} not found",
                           location={"job_id": job_id})
            return self._snapshot(rec)

    def wait(self, s: Settings, project_id: str, job_id: str, *,
             wait_ms: int = 0, since_seq: int | None = None,
             on_progress: Callable[[dict[str, Any]], None] | None = None) -> dict:
        clamped = max(0, min(_MAX_WAIT_MS, int(wait_ms)))
        if clamped == 0:
            return self.get(s, project_id, job_id)
        deadline = time.monotonic() + (clamped / 1000.0)
        with self._cond:
            self._ensure_loaded(s, project_id)
            rec = self._jobs.get(job_id)
            if rec is None or rec.get("project_id") != project_id:
                from vidcraft.domain.errors import err as _err

                raise _err("NOT_FOUND", f"Job {job_id} not found",
                           location={"job_id": job_id})
            last_seen_seq = int(rec.get("seq", 1))
            snap = self._snapshot(rec)
            if snap.get("status") in _TERMINAL_STATUSES or (
                since_seq is not None and last_seen_seq > since_seq
            ):
                return snap
        while True:
            notify_snap: dict[str, Any] | None = None
            with self._cond:
                rec = self._jobs.get(job_id)
                if rec is None or rec.get("project_id") != project_id:
                    from vidcraft.domain.errors import err as _err

                    raise _err("NOT_FOUND", f"Job {job_id} not found",
                               location={"job_id": job_id})
                cur_seq = int(rec.get("seq", 1))
                snap = self._snapshot(rec)
                if cur_seq > last_seen_seq:
                    last_seen_seq = cur_seq
                    if on_progress is not None:
                        notify_snap = snap
                terminal = snap.get("status") in _TERMINAL_STATUSES
                stepped = since_seq is not None and cur_seq > since_seq
                remaining = deadline - time.monotonic()
                if notify_snap is None and not terminal and not stepped and remaining > 0:
                    self._cond.wait(timeout=remaining)
                    rec = self._jobs.get(job_id)
                    if rec is None or rec.get("project_id") != project_id:
                        from vidcraft.domain.errors import err as _err

                        raise _err("NOT_FOUND", f"Job {job_id} not found",
                                   location={"job_id": job_id})
                    cur_seq = int(rec.get("seq", 1))
                    snap = self._snapshot(rec)
                    if cur_seq > last_seen_seq:
                        last_seen_seq = cur_seq
                        if on_progress is not None:
                            notify_snap = snap
                    terminal = snap.get("status") in _TERMINAL_STATUSES
                    stepped = since_seq is not None and cur_seq > since_seq
                    remaining = deadline - time.monotonic()
            if notify_snap is not None and on_progress is not None:
                try:
                    on_progress(notify_snap)
                except Exception:  # noqa: BLE001 — callback must not break waiter
                    pass
            if terminal or stepped or remaining <= 0:
                return snap

    def cancel(self, s: Settings, project_id: str, job_id: str) -> dict:
        with self._cond:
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
            self._cond.notify_all()
        if proc is not None and proc.poll() is None:
            try:
                from vidcraft import platforms

                platforms.kill_process_tree(proc)
            except Exception:  # noqa: BLE001 — already exited
                pass
        # the worker observes the flag and records cancelled; report intent now
        return {"job_id": job_id, "status": "cancelling", "cancelled": True,
                "note": "worker stops at the next segment boundary; poll job.get"}

    # -- ffmpeg process tracking (kill on cancel) ---------------------------
    def register_proc(self, job_id: str, proc: subprocess.Popen | None) -> None:
        with self._cond:
            if proc is None:
                self._procs.pop(job_id, None)
            else:
                self._procs[job_id] = proc

    def is_cancelled(self, job_id: str) -> bool:
        ev = self._cancel.get(job_id)
        return bool(ev is not None and ev.is_set())

    def list(self, s: Settings, project_id: str, *,
             limit: int = 50) -> list[dict[str, Any]]:
        with self._cond:
            self._ensure_loaded(s, project_id)
            rows = [
                rec for rec in self._jobs.values()
                if rec.get("project_id") == project_id
            ]
            rows.sort(key=lambda rec: float(rec.get("created_at") or 0.0),
                      reverse=True)
            return [self._snapshot(rec) for rec in rows[:max(1, int(limit))]]


_MANAGER = _Manager()


def submit(s: Settings, project_id: str, job_type: str, revision: int,
           dedupe_key: str, estimate_sec: float,
           fn: Callable[[JobContext], dict]) -> dict:
    return _MANAGER.submit(s, project_id, job_type, revision,
                           dedupe_key, estimate_sec, fn)


def record_completed(s: Settings, project_id: str, job_type: str, revision: int,
                     dedupe_key: str, artifacts: dict[str, Any], *,
                     estimate_sec: float = 0.0) -> dict[str, Any]:
    return _MANAGER.record_completed(s, project_id, job_type, revision,
                                     dedupe_key, artifacts, estimate_sec=estimate_sec)


def get_job(s: Settings, project_id: str, job_id: str) -> dict:
    return _MANAGER.get(s, project_id, job_id)


def wait_job(s: Settings, project_id: str, job_id: str, *,
             wait_ms: int = 0, since_seq: int | None = None,
             on_progress: Callable[[dict[str, Any]], None] | None = None) -> dict:
    return _MANAGER.wait(s, project_id, job_id, wait_ms=wait_ms,
                         since_seq=since_seq, on_progress=on_progress)


def cancel_job(s: Settings, project_id: str, job_id: str) -> dict:
    return _MANAGER.cancel(s, project_id, job_id)


def list_jobs(s: Settings, project_id: str, *, limit: int = 50) -> list[dict]:
    return _MANAGER.list(s, project_id, limit=limit)


def add_listener(fn: Callable[[str, str, dict[str, Any]], None]) -> None:
    _MANAGER.add_listener(fn)


def remove_listener(fn: Callable[[str, str, dict[str, Any]], None]) -> None:
    _MANAGER.remove_listener(fn)


def estimate_render(total_sec: float, n_segments: int, preset: str) -> float:
    """Cheap heuristic so the agent can decide to wait. Calibrated on the
    reference machine (1080x1920 ~0.3s/s veryfast); re-measure per machine
    with `vidcraft diagnostics` instead of trusting this number."""
    factor = 0.4 if preset == "veryfast" else 1.2
    return max(2.0, total_sec * factor + n_segments * 0.6 + 1.0)

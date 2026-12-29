"""Priority preview scheduler (Wave 9C).

The render job manager in :mod:`vidcraft.storage.jobs` is a single FIFO worker
and stays that way for delivery renders. Interactive preview needs different
properties, so this module adds a *separate*, explicitly bounded scheduler
with one worker:

* interaction classes have explicit priorities (interactive preview first),
* aging prevents a queued export/background task from starving forever,
* ``stream_key`` implements latest-request-wins (a new scrub position cancels
  the obsolete pending one and signals the running one to stop),
* identical ``dedupe_key`` requests coalesce on one future,
* queues are bounded and the lowest-priority pending job is dropped first,
* cancellation is cooperative via a shared ``threading.Event``.

It never preempts the delivery worker: an in-flight final export keeps
running. Previews run on their own worker so a long export cannot block a
scrub request, with the queue/budget preventing unbounded parallelism.
"""
from __future__ import annotations

import threading
import time
import uuid
from concurrent.futures import Future
from dataclasses import dataclass, field
from typing import Any, Callable

from vidcraft.domain.errors import err
from vidcraft.preview.contracts import PRIORITY_ORDER

#: Total pending jobs; the running job is extra.
DEFAULT_MAX_QUEUE = 64
DEFAULT_PER_PRIORITY = {
    "interactive_preview": 32,
    "thumbnail_render": 16,
    "background_preview": 16,
    "final_export": 8,
    "media_analysis": 8,
    "asset_acquisition": 8,
}
#: Priority points recovered per second waited (caps at PRIORITY_SPAN).
AGING_PER_SEC = 0.5
PRIORITY_SPAN = 6.0


class PreviewCancelled(Exception):
    """Raised in a job whose cancellation was requested."""


@dataclass
class _Job:
    job_id: str
    priority: str
    priority_value: float
    enqueued_at: float
    fn: Callable[[threading.Event], Any]
    future: Future
    cancel_event: threading.Event = field(default_factory=threading.Event)
    stream_key: str = ""
    dedupe_key: str = ""
    estimate_sec: float = 1.0
    started_at: float | None = None
    finished_at: float | None = None
    status: str = "queued"
    label: str = ""


class PreviewScheduler:
    def __init__(self, *, max_queue: int = DEFAULT_MAX_QUEUE,
                 per_priority: dict[str, int] | None = None,
                 aging_per_sec: float = AGING_PER_SEC):
        self._max_queue = max(1, int(max_queue))
        self._per_priority = dict(DEFAULT_PER_PRIORITY)
        if per_priority:
            self._per_priority.update(per_priority)
        self._aging = max(0.0, float(aging_per_sec))
        self._cond = threading.Condition()
        self._queue: list[_Job] = []
        self._running: _Job | None = None
        self._jobs: dict[str, _Job] = {}
        self._by_dedupe: dict[str, str] = {}
        self._by_stream: dict[str, str] = {}
        self._shutdown = False
        self._worker = threading.Thread(target=self._loop,
                                        name="vidcraft-preview", daemon=True)
        self._worker.start()
        self._submitted = 0
        self._completed = 0
        self._failed = 0
        self._cancelled = 0
        self._dropped = 0
        self._coalesced = 0

    # -- public API ------------------------------------------------------
    def submit(self, fn: Callable[[threading.Event], Any], *,
               priority: str = "interactive_preview",
               stream_key: str = "", dedupe_key: str = "",
               estimate_sec: float = 1.0, label: str = "") -> Future:
        if priority not in PRIORITY_ORDER:
            raise err("SCHEMA", f"unknown preview priority {priority!r}",
                      location={"priority": priority})
        with self._cond:
            if self._shutdown:
                raise err("POLICY", "preview scheduler is shut down",
                          location={}, recoverable=False)
            if dedupe_key:
                existing = self._by_dedupe.get(dedupe_key)
                if existing is not None:
                    job = self._jobs.get(existing)
                    if job is not None and job.status in ("queued", "running"):
                        self._coalesced += 1
                        return job.future
            if stream_key:
                self._cancel_stream_locked(stream_key, reason="superseded")
            self._make_room_locked(priority)
            job = _Job(
                job_id=f"pv_{uuid.uuid4().hex[:10]}",
                priority=priority,
                priority_value=float(PRIORITY_ORDER[priority]),
                enqueued_at=time.time(),
                fn=fn,
                future=Future(),
                stream_key=stream_key,
                dedupe_key=dedupe_key,
                estimate_sec=max(0.0, float(estimate_sec)),
                label=label,
            )
            self._jobs[job.job_id] = job
            if dedupe_key:
                self._by_dedupe[dedupe_key] = job.job_id
            if stream_key:
                self._by_stream[stream_key] = job.job_id
            self._queue.append(job)
            self._submitted += 1
            self._cond.notify_all()
            return job.future

    def cancel(self, job_id: str, *, reason: str = "cancelled") -> bool:
        with self._cond:
            job = self._jobs.get(job_id)
            if job is None:
                return False
            return self._cancel_job_locked(job, reason)

    def cancel_stream(self, stream_key: str, *,
                      reason: str = "superseded") -> int:
        with self._cond:
            return self._cancel_stream_locked(stream_key, reason=reason)

    def cancel_future(self, future: Future, *,
                      reason: str = "cancelled") -> bool:
        """Cancel the job that owns ``future`` (queued or running).

        Used when a caller's wait budget expires so a stateless preview does
        not leave its single-worker render running behind the timeout.
        """
        with self._cond:
            for job in self._jobs.values():
                if job.future is future:
                    return self._cancel_job_locked(job, reason)
            return False

    def stats(self) -> dict[str, Any]:
        with self._cond:
            now = time.time()
            running = None
            if self._running is not None:
                running = {
                    "job_id": self._running.job_id,
                    "priority": self._running.priority,
                    "stream_key": self._running.stream_key,
                    "elapsed_ms": round(
                        (now - (self._running.started_at or now)) * 1000, 1),
                    "label": self._running.label,
                }
            return {
                "queue_depth": len(self._queue),
                "max_queue": self._max_queue,
                "running": running,
                "queued_by_priority": {
                    key: sum(1 for job in self._queue if job.priority == key)
                    for key in PRIORITY_ORDER
                },
                "submitted": self._submitted,
                "completed": self._completed,
                "failed": self._failed,
                "cancelled": self._cancelled,
                "dropped": self._dropped,
                "coalesced": self._coalesced,
                "aging_per_sec": self._aging,
            }

    def shutdown(self, *, wait: bool = True, timeout: float = 10.0) -> None:
        with self._cond:
            self._shutdown = True
            for job in list(self._queue):
                self._cancel_job_locked(job, "scheduler shutdown")
            if self._running is not None:
                # A running v1 reference render must observe shutdown at its
                # next segment boundary; the worker thread is a daemon, but
                # leaving an un-cancelled render behind is not deterministic.
                self._running.cancel_event.set()
                self._running.status = "cancelling"
            self._cond.notify_all()
        if wait and self._worker.is_alive():
            self._worker.join(timeout=max(0.0, timeout))

    # -- internals -------------------------------------------------------
    def _effective_priority(self, job: _Job, now: float) -> float:
        age = max(0.0, now - job.enqueued_at)
        boost = min(PRIORITY_SPAN, age * self._aging)
        return job.priority_value - boost

    def _make_room_locked(self, priority: str) -> None:
        limit = int(self._per_priority.get(priority, self._max_queue))
        same = [job for job in self._queue if job.priority == priority]
        if len(same) >= limit:
            self._drop_one_locked(same, reason="queue limit for class")
        if len(self._queue) >= self._max_queue:
            # Never evict a more important queued job to admit a less
            # important one. If the queue is full of interactive work, a new
            # background request is rejected (recoverable) instead.
            new_value = float(PRIORITY_ORDER[priority])
            worst = max(self._queue,
                        key=lambda job: (job.priority_value, -job.enqueued_at))
            if worst.priority_value <= new_value:
                raise err(
                    "POLICY",
                    "preview queue is full of work at least as important as "
                    "this request; retry after a frame completes",
                    location={"priority": priority},
                    details={"queue_depth": len(self._queue),
                             "max_queue": self._max_queue},
                    recoverable=True)
            self._cancel_job_locked(worst, "global preview queue limit",
                                    dropped=True)

    def _drop_one_locked(self, jobs: list[_Job], *, reason: str) -> None:
        if not jobs:
            return
        victim = max(jobs, key=lambda job: (job.priority_value,
                                            -job.enqueued_at))
        self._cancel_job_locked(victim, reason, dropped=True)

    def _cancel_job_locked(self, job: _Job, reason: str,
                           *, dropped: bool = False) -> bool:
        if job.status == "queued":
            try:
                self._queue.remove(job)
            except ValueError:
                pass
            job.status = "cancelled"
            job.finished_at = time.time()
            job.cancel_event.set()
            if not job.future.done():
                job.future.set_exception(PreviewCancelled(reason))
            self._cancelled += 1
            if dropped:
                self._dropped += 1
            self._forget_locked(job)
            # Cancelled queued jobs never run; keeping them would let a
            # flood of cancelled requests grow _jobs without bound.
            self._jobs.pop(job.job_id, None)
            return True
        if job.status == "running":
            job.cancel_event.set()
            job.status = "cancelling"
            self._cancelled += 1
            return True
        return False

    def _cancel_stream_locked(self, stream_key: str, *, reason: str) -> int:
        if not stream_key:
            # An empty key is not a stream; cancelling it would hit every
            # stateless MCP preview in the queue.
            return 0
        count = 0
        for job in list(self._queue) + ([self._running]
                                        if self._running is not None else []):
            if job is not None and job.stream_key == stream_key \
                    and job.status in ("queued", "running", "cancelling"):
                if self._cancel_job_locked(job, reason):
                    count += 1
        return count

    def _forget_locked(self, job: _Job) -> None:
        if job.dedupe_key and self._by_dedupe.get(job.dedupe_key) == job.job_id:
            self._by_dedupe.pop(job.dedupe_key, None)
        if job.stream_key and self._by_stream.get(job.stream_key) == job.job_id:
            self._by_stream.pop(job.stream_key, None)

    def _next_job_locked(self) -> _Job | None:
        if not self._queue:
            return None
        now = time.time()
        return min(self._queue,
                   key=lambda job: (self._effective_priority(job, now),
                                    job.enqueued_at, job.job_id))

    def _loop(self) -> None:
        while True:
            with self._cond:
                while not self._shutdown and not self._queue:
                    self._cond.wait(timeout=0.5)
                if self._shutdown:
                    return
                job = self._next_job_locked()
                if job is None:
                    continue
                self._queue.remove(job)
                job.status = "running"
                job.started_at = time.time()
                self._running = job
            try:
                if job.cancel_event.is_set():
                    raise PreviewCancelled("cancelled before start")
                result = job.fn(job.cancel_event)
                with self._cond:
                    if job.cancel_event.is_set() and job.status == "cancelling":
                        job.status = "cancelled"
                        job.future.set_exception(
                            PreviewCancelled("cancelled during execution"))
                    else:
                        job.status = "completed"
                        job.future.set_result(result)
                    self._completed += 1
            except PreviewCancelled as exc:
                with self._cond:
                    job.status = "cancelled"
                    if not job.future.done():
                        job.future.set_exception(exc)
                    self._cancelled += 1
            except BaseException as exc:  # noqa: BLE001 — worker must survive
                with self._cond:
                    job.status = "failed"
                    if not job.future.done():
                        job.future.set_exception(exc)
                    self._failed += 1
            finally:
                with self._cond:
                    job.finished_at = time.time()
                    self._forget_locked(job)
                    self._running = None
                    # Keep the completed record small: drop old finished jobs.
                    if len(self._jobs) > 200:
                        for jid, old in list(self._jobs.items()):
                            if old.status in ("completed", "failed", "cancelled"):
                                self._jobs.pop(jid, None)
                                if len(self._jobs) <= 100:
                                    break
                    self._cond.notify_all()

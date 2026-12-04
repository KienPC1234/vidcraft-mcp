"""Wave 9C: priority scheduler, latest-wins, coalescing, sessions, transport."""
from __future__ import annotations

import http.client
import io
import threading
import time
from pathlib import Path

import pytest
from PIL import Image

from vidcraft.domain.errors import DomainError, err
from vidcraft.preview.contracts import ProjectFrameResult
from vidcraft.preview.scheduler import PreviewCancelled, PreviewScheduler
from vidcraft.preview.session import PreviewSessionManager
from vidcraft.preview.transport import FrameQuery, PreviewTransport


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (16, 9), (10, 20, 30)).save(buf, format="PNG")
    return buf.getvalue()


def _result(frame: int = 0) -> ProjectFrameResult:
    return ProjectFrameResult(
        project_id="p", revision=2, current_revision=2, frame_index=frame,
        timestamp_num=frame, timestamp_den=30, timestamp_sec=frame / 30,
        width=16, height=9, render_backend="v2-slice",
        content_signature="sig", png_bytes=_png())


def test_interactive_beats_background_while_both_are_queued():
    sched = PreviewScheduler()
    gate = threading.Event()
    started = threading.Event()
    order: list[str] = []

    def blocker(ev):
        started.set()
        gate.wait(5)
        return "blocker"

    def named(name):
        def run(ev):
            order.append(name)
            return name
        return run

    try:
        first = sched.submit(blocker, priority="interactive_preview")
        assert started.wait(5)
        bg = sched.submit(named("bg"), priority="background_preview")
        fg = sched.submit(named("fg"), priority="interactive_preview")
        gate.set()
        assert first.result(timeout=5) == "blocker"
        assert fg.result(timeout=5) == "fg"
        assert bg.result(timeout=5) == "bg"
        assert order == ["fg", "bg"]
    finally:
        sched.shutdown()


def test_latest_request_wins_cancels_running_same_stream():
    sched = PreviewScheduler()
    started = threading.Event()
    cancelled = threading.Event()

    def long_job(ev):
        started.set()
        for _ in range(400):
            if ev.is_set():
                cancelled.set()
                raise PreviewCancelled("superseded")
            time.sleep(0.01)
        return "late"

    try:
        old = sched.submit(long_job, priority="interactive_preview",
                           stream_key="scrub:p")
        assert started.wait(5)
        new = sched.submit(lambda ev: "new", priority="interactive_preview",
                           stream_key="scrub:p")
        with pytest.raises(PreviewCancelled):
            old.result(timeout=5)
        assert new.result(timeout=5) == "new"
        assert cancelled.wait(2)
        assert sched.stats()["cancelled"] >= 1
    finally:
        sched.shutdown()


def test_identical_dedupe_key_coalesces_on_one_future():
    sched = PreviewScheduler()
    calls: list[int] = []
    gate = threading.Event()

    def work(ev):
        calls.append(1)
        gate.wait(5)
        return "done"

    try:
        a = sched.submit(work, priority="interactive_preview",
                         dedupe_key="same")
        b = sched.submit(work, priority="interactive_preview",
                         dedupe_key="same")
        assert a is b
        gate.set()
        assert a.result(timeout=5) == "done"
        assert len(calls) == 1
        assert sched.stats()["coalesced"] == 1
    finally:
        sched.shutdown()


def test_latest_wins_never_interrupts_a_different_stream():
    sched = PreviewScheduler()
    gate = threading.Event()
    started = threading.Event()

    def export_like(ev):
        started.set()
        gate.wait(5)
        return "export"

    try:
        export = sched.submit(export_like, priority="final_export",
                              stream_key="export")
        assert started.wait(5)
        preview = sched.submit(lambda ev: "frame", priority="interactive_preview",
                               stream_key="scrub")
        gate.set()
        assert export.result(timeout=5) == "export"
        assert preview.result(timeout=5) == "frame"
    finally:
        sched.shutdown()


def test_bounded_queue_drops_lowest_priority_pending():
    sched = PreviewScheduler(max_queue=2, per_priority={"background_preview": 2})
    gate = threading.Event()
    started = threading.Event()

    def blocker(ev):
        started.set()
        gate.wait(5)
        return "b"

    try:
        first = sched.submit(blocker, priority="interactive_preview")
        assert started.wait(5)
        futures = [sched.submit(lambda ev: "x", priority="background_preview")
                   for _ in range(4)]
        assert sched.stats()["dropped"] >= 1
        gate.set()
        first.result(timeout=5)
        finished = 0
        for f in futures:
            try:
                f.result(timeout=1)
                finished += 1
            except Exception:  # noqa: BLE001 — dropped jobs are cancelled
                pass
        assert finished <= 2
    finally:
        sched.shutdown()


def test_cancel_pending_job_raises_preview_cancelled():
    sched = PreviewScheduler()
    gate = threading.Event()
    started = threading.Event()

    def blocker(ev):
        started.set()
        gate.wait(5)
        return "b"

    try:
        first = sched.submit(blocker)
        assert started.wait(5)

        def queued(ev):
            return "queued"

        fut = sched.submit(queued, priority="background_preview")
        ids = [jid for jid, job in sched._jobs.items() if job.status == "queued"]
        assert ids
        assert sched.cancel(ids[0]) is True
        with pytest.raises(PreviewCancelled):
            fut.result(timeout=5)
        gate.set()
        first.result(timeout=5)
    finally:
        sched.shutdown()


def test_background_cannot_evict_queued_interactive():
    sched = PreviewScheduler(max_queue=1)
    gate = threading.Event()
    started = threading.Event()

    def blocker(ev):
        started.set()
        gate.wait(5)
        return "blocker"

    try:
        first = sched.submit(blocker, priority="interactive_preview")
        assert started.wait(5)
        fg = sched.submit(lambda ev: "fg", priority="interactive_preview")
        with pytest.raises(DomainError):
            sched.submit(lambda ev: "bg", priority="background_preview")
        gate.set()
        assert first.result(timeout=5) == "blocker"
        assert fg.result(timeout=5) == "fg"
    finally:
        sched.shutdown()


def test_shutdown_cancels_a_running_job():
    sched = PreviewScheduler()
    started = threading.Event()
    stopped = threading.Event()

    def long_job(ev):
        started.set()
        for _ in range(500):
            if ev.is_set():
                stopped.set()
                raise PreviewCancelled("shutdown")
            time.sleep(0.01)
        return "late"

    fut = sched.submit(long_job, priority="interactive_preview")
    assert started.wait(5)
    sched.shutdown(wait=True, timeout=5)
    assert stopped.wait(2)
    with pytest.raises(PreviewCancelled):
        fut.result(timeout=5)


def test_cancel_empty_stream_is_a_noop():
    sched = PreviewScheduler()
    gate = threading.Event()
    started = threading.Event()

    def blocker(ev):
        started.set()
        gate.wait(5)
        return "b"

    try:
        first = sched.submit(blocker, priority="interactive_preview")
        assert started.wait(5)
        stateless = sched.submit(lambda ev: "stateless",
                                 priority="background_preview")
        assert sched.cancel_stream("") == 0
        gate.set()
        first.result(timeout=5)
        assert stateless.result(timeout=5) == "stateless"
    finally:
        sched.shutdown()


def test_session_idle_expiry_and_close_cancels_stream():
    sched = PreviewScheduler()
    sessions = PreviewSessionManager(sched, idle_sec=0.05, max_sessions=2)
    try:
        st = sessions.open("p", revision=4, quality="draft")
        assert sessions.get(st.session_id).project_id == "p"
        sessions.touch(st.session_id, frame=12)
        assert sessions.get(st.session_id).last_frame == 12
        time.sleep(0.1)
        assert sessions.close_expired() == 1
        with pytest.raises(DomainError):
            sessions.get(st.session_id)
    finally:
        sessions.shutdown()


def test_transport_requires_token_and_serves_only_frames(tmp_path: Path):
    calls: list[FrameQuery] = []

    def provider(query: FrameQuery) -> ProjectFrameResult:
        calls.append(query)
        if query.frame == 99:
            raise err("SCHEMA", "bad frame")
        return _result(query.frame)

    transport = PreviewTransport(
        provider, stats_provider=lambda: {"ok_stats": True},
        token="t0ken").start()
    try:
        port = transport.bound_port
        assert transport.url == f"http://127.0.0.1:{port}"

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request("GET", "/health")
        resp = conn.getresponse()
        assert resp.status == 200
        assert b"vidcraft-preview" in resp.read()

        conn.request("GET", "/frame?project_id=p&revision=2&frame=5&quality=draft")
        resp = conn.getresponse()
        assert resp.status == 401
        resp.read()

        headers = {"X-VidCraft-Token": "t0ken"}
        conn.request("GET", "/frame?project_id=p&revision=2&frame=5&quality=draft",
                     headers=headers)
        resp = conn.getresponse()
        body = resp.read()
        assert resp.status == 200
        assert resp.getheader("Content-Type") == "image/png"
        assert resp.getheader("X-VidCraft-Backend") == "v2-slice"
        assert body[:8] == b"\x89PNG\r\n\x1a\n"
        assert calls[-1].frame == 5

        conn.request("GET", "/frame?project_id=p&revision=2&frame=99", headers=headers)
        resp = conn.getresponse()
        assert resp.status == 422
        resp.read()

        conn.request("GET", "/frame?project_id=p&revision=2", headers=headers)
        resp = conn.getresponse()
        assert resp.status == 400
        resp.read()

        conn.request("GET", "/frame?project_id=p&revision=2&frame=1&evil=1",
                     headers=headers)
        resp = conn.getresponse()
        assert resp.status == 400
        resp.read()

        conn.request("GET", "/../../etc/passwd", headers=headers)
        resp = conn.getresponse()
        assert resp.status == 404
        resp.read()

        conn.request("GET", "/stats", headers=headers)
        resp = conn.getresponse()
        assert resp.status == 200
        assert b"ok_stats" in resp.read()
        conn.close()
    finally:
        transport.stop()


def test_transport_refuses_non_loopback_bind():
    with pytest.raises(ValueError):
        PreviewTransport(lambda q: _result(), host="0.0.0.0")


def test_transport_busy_oversize_and_stale_headers(monkeypatch):
    import vidcraft.preview.transport as transport_mod

    def provider(query: FrameQuery) -> ProjectFrameResult:
        result = _result(query.frame)
        if query.frame == 7:
            result.stale = True
        return result

    transport = PreviewTransport(provider, token="tok").start()
    try:
        port = transport.bound_port
        headers = {"X-VidCraft-Token": "tok"}
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)

        # Stale is explicit on the response, never presented as current.
        conn.request("GET", "/frame?project_id=p&revision=2&frame=7",
                     headers=headers)
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 200
        assert resp.getheader("X-VidCraft-Stale") == "true"

        # A full semaphore maps to a retryable 503, not a hang.
        transport._sem = threading.BoundedSemaphore(0)
        conn.request("GET", "/frame?project_id=p&revision=2&frame=5",
                     headers=headers)
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 503
        transport._sem = threading.BoundedSemaphore(2)

        # Oversized payload is rejected, not streamed.
        monkeypatch.setattr(transport_mod, "MAX_RESPONSE_BYTES", 8)
        conn.request("GET", "/frame?project_id=p&revision=2&frame=5",
                     headers=headers)
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 500
        conn.close()
    finally:
        transport.stop()

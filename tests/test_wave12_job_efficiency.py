"""W12-05: Event-driven job waiting, FastMCP progress/resources, cache-hit zero-poll, and cancellation."""
from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from fastmcp import Client
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image

import vidcraft
from vidcraft.domain.errors import err
from vidcraft.mcp import server as mcp_server
from vidcraft.mcp.tools import common as tools_common
from vidcraft.settings import Settings
from vidcraft.storage import jobs as J


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws")


def test_wait_ms_zero_backward_compatible_and_seq_monotonic(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    gate = threading.Event()

    def _work(ctx: J.JobContext) -> dict:
        gate.wait(timeout=10)
        ctx.progress("encode", 1, 2)
        ctx.progress("mux", 2, 2)
        return {"out": "ok.mp4"}

    try:
        submitted = J.submit(s, "prj_seq", "render.preview", 1, "k-seq", 3.0, _work)
        assert "dedupe_key" not in submitted
        assert submitted["seq"] >= 1
        assert submitted["recoverable"] is False
        assert submitted["poll_interval_ms"] >= 1000

        # wait_ms=0 returns immediately without blocking
        t0 = time.monotonic()
        immediate = J.wait_job(s, "prj_seq", submitted["job_id"], wait_ms=0)
        assert (time.monotonic() - t0) < 0.2
        assert immediate["job_id"] == submitted["job_id"]

        # Negative wait_ms clamps to 0
        clamped_zero = J.wait_job(s, "prj_seq", submitted["job_id"], wait_ms=-500)
        assert clamped_zero["job_id"] == submitted["job_id"]
    finally:
        gate.set()

    done = J.wait_job(s, "prj_seq", submitted["job_id"], wait_ms=5000)
    assert done["status"] == "completed"
    assert done["recoverable"] is False
    assert done["poll_interval_ms"] == 0
    # 1(submit) -> 2(running) -> 3(encode) -> 4(mux) -> 5(completed)
    assert done["seq"] >= 5

    # Recoverable DomainError vs non-recoverable RuntimeError
    def _fail_recoverable(_ctx: J.JobContext) -> dict:
        raise err("PREFLIGHT", "recoverable issue", recoverable=True)

    def _fail_fatal(_ctx: J.JobContext) -> dict:
        raise RuntimeError("boom")

    r_rec = J.submit(s, "prj_seq", "render.export", 1, "k-rec", 1.0, _fail_recoverable)
    d_rec = J.wait_job(s, "prj_seq", r_rec["job_id"], wait_ms=5000)
    assert d_rec["status"] == "failed"
    assert d_rec["recoverable"] is True
    assert d_rec["seq"] >= 3

    r_fat = J.submit(s, "prj_seq", "render.export", 1, "k-fat", 1.0, _fail_fatal)
    d_fat = J.wait_job(s, "prj_seq", r_fat["job_id"], wait_ms=5000)
    assert d_fat["status"] == "failed"
    assert d_fat["recoverable"] is False
    assert d_fat["seq"] >= 3


def test_wait_ms_wakes_immediately_on_condition(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    started = threading.Event()
    release = threading.Event()
    finished_at: list[float] = []

    def _work(ctx: J.JobContext) -> dict:
        started.set()
        release.wait(timeout=10)
        ctx.progress("step", 1, 2)
        time.sleep(0.02)
        finished_at.append(time.monotonic())
        return {"done": True}

    try:
        rec = J.submit(s, "prj_wake", "render.preview", 1, "k-wake", 5.0, _work)
        assert started.wait(timeout=5)

        def _trigger() -> None:
            time.sleep(0.08)
            release.set()

        threading.Thread(target=_trigger, daemon=True).start()
        seen_progress: list[dict] = []
        got = J.wait_job(s, "prj_wake", rec["job_id"], wait_ms=5000,
                         on_progress=seen_progress.append)
        woke_at = time.monotonic()
        assert got["status"] == "completed"
        assert finished_at and (woke_at - finished_at[0]) < 0.1
        assert any(p["progress"]["stage"] == "step" for p in seen_progress)
    finally:
        release.set()

    # Test since_seq stepping returns on intermediate progress without waiting for completion
    step_gate = threading.Event()
    step_release = threading.Event()

    def _stepped(ctx: J.JobContext) -> dict:
        step_gate.set()
        time.sleep(0.05)
        ctx.progress("half", 1, 2)
        step_release.wait(timeout=10)
        return {"ok": True}

    try:
        srec = J.submit(s, "prj_wake", "render.preview", 1, "k-step", 5.0, _stepped)
        assert step_gate.wait(timeout=5)
        stepped = J.wait_job(s, "prj_wake", srec["job_id"], wait_ms=5000, since_seq=2)
        assert stepped["seq"] >= 3
        assert stepped["status"] in ("running", "completed")
    finally:
        step_release.set()
    final = J.wait_job(s, "prj_wake", srec["job_id"], wait_ms=5000)
    assert final["status"] == "completed"


def test_fastmcp_progress_notifications_and_job_resource(tmp_path: Path, monkeypatch) -> None:
    s = _settings(tmp_path)
    monkeypatch.setattr(mcp_server, "SETTINGS", s)

    async def _run() -> tuple[dict, list[tuple[float, float | None, str | None]], dict]:
        progress_events: list[tuple[float, float | None, str | None]] = []

        async def _on_progress(progress: float, total: float | None, message: str | None) -> None:
            progress_events.append((progress, total, message))

        gate = threading.Event()

        def _work(ctx: J.JobContext) -> dict:
            gate.wait(timeout=5)
            ctx.progress("segments", 1, 2)
            time.sleep(0.03)
            ctx.progress("mux", 2, 2)
            return {"export": "/tmp/fake.mp4"}

        try:
            rec = J.submit(s, "prj_mcp", "render.export", 1, "k-mcp", 4.0, _work)

            def _release_soon() -> None:
                time.sleep(0.08)
                gate.set()

            threading.Thread(target=_release_soon, daemon=True).start()

            async with Client(mcp_server.mcp, progress_handler=_on_progress) as client:
                res = await client.call_tool(
                    "job_get",
                    {"project_id": "prj_mcp", "job_id": rec["job_id"], "wait_ms": 5000},
                )
                resource_contents = await client.read_resource(
                    f"vidcraft://jobs/prj_mcp/{rec['job_id']}"
                )
            payload = res.data if hasattr(res, "data") else json.loads(res.content[0].text)
            resource_json = json.loads(resource_contents[0].text)
            return payload, progress_events, resource_json
        finally:
            gate.set()

    payload, progress_events, resource_json = asyncio.run(_run())
    assert payload["ok"] is True
    assert payload["data"]["job"]["status"] == "completed"
    assert payload["next_actions"] == ["qa_inspect"]
    assert len(progress_events) >= 1
    assert any(msg in {"segments", "mux", "done"} for _, _, msg in progress_events)
    assert resource_json["status"] == "completed"
    assert resource_json["artifacts"] == {"export": "/tmp/fake.mp4"}


def test_mcp_stdio_wait_and_resource_read(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    img = tmp_path / "frame.png"
    Image.new("RGB", (160, 90), (20, 140, 220)).save(img)

    module = Path(vidcraft.__file__).resolve()
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "vidcraft.mcp.server"],
        env={
            "VIDCRAFT_WORKSPACE": str(ws),
            "VIDCRAFT_ALLOWED_ROOTS": str(tmp_path),
            "PYTHONPATH": str(module.parents[1]),
        },
    )

    async def _run() -> None:
        progress_seen: list[tuple[float, float | None, str | None]] = []

        async def _progress_cb(progress: float, total: float | None, message: str | None) -> None:
            progress_seen.append((progress, total, message))

        async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
            await session.initialize()

            async def call(tool: str, args: dict) -> dict:
                res = await session.call_tool(tool, args)
                data = res.structured_content
                if data is None and res.content:
                    data = json.loads(res.content[0].text)
                assert isinstance(data, dict) and data.get("ok"), data
                return data

            prj = await call("project_create", {"inp": {"name": "StdioJob", "profile": "youtube_landscape"}})
            pid = prj["data"]["project_id"]
            ing = await call("asset_ingest", {"inp": {"project_id": pid, "path": str(img)}})
            aid = ing["data"]["asset"]["asset_id"]
            patched = await call("timeline_patch", {
                "inp": {
                    "project_id": pid,
                    "base_revision": 1,
                    "request_id": "stdio-edit-1",
                    "ops": [{"op": "insert_clip", "track_id": "V1", "asset_id": aid, "duration_frames": 30}],
                }
            })
            rev = patched["data"]["new_revision"]
            prev = await call("render_preview", {"project_id": pid, "revision": rev})
            jid = prev["data"]["job_id"]

            res = await session.call_tool(
                "job_get",
                {"project_id": pid, "job_id": jid, "wait_ms": 20000},
                progress_callback=_progress_cb,
            )
            waited = res.structured_content or json.loads(res.content[0].text)
            assert waited["ok"] is True
            assert waited["data"]["job"]["status"] == "completed"
            assert waited["data"]["job"]["poll_interval_ms"] == 0
            assert len(progress_seen) >= 1

            resource = await session.read_resource(f"vidcraft://jobs/{pid}/{jid}")
            res_data = json.loads(resource.contents[0].text)
            assert res_data["job_id"] == jid
            assert res_data["status"] == "completed"

    asyncio.run(_run())


def test_cache_hit_render_returns_completed_without_polling(tmp_path: Path, monkeypatch) -> None:
    s = _settings(tmp_path)
    monkeypatch.setattr(mcp_server, "SETTINGS", s)

    img = tmp_path / "c.png"
    Image.new("RGB", (320, 180), (220, 80, 40)).save(img)

    pid = mcp_server.project_create(mcp_server.ProjectCreateIn(
        name="CacheHit", profile="youtube_landscape",
    ))["data"]["project_id"]
    aid = mcp_server.asset_ingest(mcp_server.AssetIngestIn(
        project_id=pid, path=str(img),
    ))["data"]["asset"]["asset_id"]
    rev = mcp_server.timeline_patch(mcp_server.PatchIn(
        project_id=pid, base_revision=1, request_id="cache-edit",
        ops=[{"op": "insert_clip", "track_id": "V1", "asset_id": aid, "duration_frames": 30}],
    ))["data"]["new_revision"]

    first_prev = mcp_server.render_preview(pid, revision=rev)
    assert first_prev["ok"]
    assert "dedupe_key" not in first_prev["data"]
    done_prev = mcp_server.job_get(pid, first_prev["data"]["job_id"], wait_ms=20000)
    assert done_prev["data"]["job"]["status"] == "completed"

    # Second render_preview with identical signature returns completed immediately with 0 polls!
    def _no_submit(*_args, **_kwargs):
        raise AssertionError("cache hit must not enqueue work onto background pool")

    monkeypatch.setattr(J._MANAGER, "submit", _no_submit)
    cached_prev = mcp_server.render_preview(pid, revision=rev)
    assert cached_prev["ok"], cached_prev
    assert "dedupe_key" not in cached_prev["data"]
    assert cached_prev["data"]["status"] == "completed"
    assert cached_prev["data"]["poll_interval_ms"] == 0
    assert cached_prev["data"]["artifacts"]["cached"] is True
    assert Path(cached_prev["data"]["artifacts"]["preview"]).is_file()
    assert mcp_server.job_get(pid, cached_prev["data"]["job_id"])["data"]["job"]["status"] == "completed"

    # Repeated cache hit with identical dedupe_key reuses the same job_id without churning jobs.json
    cached_prev_2 = mcp_server.render_preview(pid, revision=rev)
    assert cached_prev_2["ok"], cached_prev_2
    assert cached_prev_2["data"]["job_id"] == cached_prev["data"]["job_id"]
    assert cached_prev_2["data"]["seq"] == cached_prev["data"]["seq"] + 1
    assert "dedupe_key" not in cached_prev_2["data"]

    # Direct record_completed deduplication check
    rc1 = J.record_completed(s, pid, "render.preview", rev, "dedupe-direct", {"preview": "a.mp4"})
    rc2 = J.record_completed(s, pid, "render.preview", rev, "dedupe-direct", {"preview": "a.mp4"})
    assert rc1["job_id"] == rc2["job_id"]
    assert rc2["seq"] == rc1["seq"] + 1
    assert "dedupe_key" not in rc1 and "dedupe_key" not in rc2

    # Also verify render_export cache hit
    monkeypatch.undo()
    monkeypatch.setattr(mcp_server, "SETTINGS", s)
    qa = mcp_server.qa_inspect(mcp_server.QAInspectIn(project_id=pid, revision=rev))
    token = qa["data"]["review_token"]
    first_exp = mcp_server.render_export(pid, revision=rev, review_token=token, resolution="320x180")
    assert first_exp["ok"]
    done_exp = mcp_server.job_get(pid, first_exp["data"]["job_id"], wait_ms=20000)
    assert done_exp["data"]["job"]["status"] == "completed"

    monkeypatch.setattr(J._MANAGER, "submit", _no_submit)
    cached_exp = mcp_server.render_export(pid, revision=rev, review_token=token, resolution="320x180")
    assert cached_exp["ok"], cached_exp
    assert cached_exp["data"]["status"] == "completed"
    assert cached_exp["data"]["poll_interval_ms"] == 0
    assert cached_exp["data"]["artifacts"]["cached"] is True
    assert Path(cached_exp["data"]["artifacts"]["export"]).is_file()


def test_coalescing_idempotency_and_interrupted_recovery(tmp_path: Path, monkeypatch) -> None:
    s = _settings(tmp_path)
    monkeypatch.setattr(mcp_server, "SETTINGS", s)

    img = tmp_path / "id.png"
    Image.new("RGB", (160, 90), (40, 200, 120)).save(img)
    pid = mcp_server.project_create(mcp_server.ProjectCreateIn(
        name="Idem", profile="square_social",
    ))["data"]["project_id"]
    aid = mcp_server.asset_ingest(mcp_server.AssetIngestIn(
        project_id=pid, path=str(img),
    ))["data"]["asset"]["asset_id"]
    ops = [{"op": "insert_clip", "track_id": "V1", "asset_id": aid, "duration_frames": 30}]
    p1 = mcp_server.timeline_patch(mcp_server.PatchIn(
        project_id=pid, base_revision=1, request_id="idem-1", ops=ops,
    ))
    p2 = mcp_server.timeline_patch(mcp_server.PatchIn(
        project_id=pid, base_revision=1, request_id="idem-1", ops=ops,
    ))
    assert p1["ok"] and p2["ok"]
    assert p2["data"]["new_revision"] == p1["data"]["new_revision"]
    assert p2["data"].get("idempotent_replay") is True

    # Coalescing on identical dedupe key
    gate = threading.Event()
    try:
        r1 = J.submit(s, pid, "render.preview", 2, "coalesce-k", 5.0, lambda _c: gate.wait(5) or {"ok": True})
        r2 = J.submit(s, pid, "render.preview", 2, "coalesce-k", 5.0, lambda _c: {"ok": False})
        assert r1["job_id"] == r2["job_id"]
        assert "dedupe_key" not in r1 and "dedupe_key" not in r2
    finally:
        gate.set()
    assert J.wait_job(s, pid, r1["job_id"], wait_ms=5000)["status"] == "completed"

    # Disk recovery marks queued/running as interrupted & recoverable on fresh _Manager
    jobs_path = s.project_dir(pid) / "meta" / "jobs.json"
    jobs_path.parent.mkdir(parents=True, exist_ok=True)
    jobs_path.write_text(json.dumps({
        "job_oldrun": {
            "job_id": "job_oldrun", "type": "render.export", "project_id": pid,
            "revision": 2, "status": "running", "seq": 3, "recoverable": False,
            "progress": {"stage": "segments", "done": 1, "total": 4},
            "estimate_sec": 10.0, "poll_interval_ms": 2000,
            "artifacts": {}, "warnings": [], "error": None,
            "created_at": 1.0, "started_at": 1.0, "finished_at": None,
        },
    }), encoding="utf-8")
    fresh = J._Manager()
    recovered = fresh.get(s, pid, "job_oldrun")
    assert recovered["status"] == "interrupted"
    assert recovered["recoverable"] is True
    assert recovered["seq"] == 4
    assert recovered["error"]["code"] == "INTERRUPTED"


def test_process_tree_cancel_and_chromium_phase_cancel(tmp_path: Path, monkeypatch) -> None:
    s = _settings(tmp_path)
    child_pid_file = tmp_path / "grandchild.pid"
    started = threading.Event()

    def _spawn_tree(ctx: J.JobContext) -> dict:
        script = (
            "import subprocess, sys, time; "
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
            f"open({str(child_pid_file)!r}, 'w').write(str(p.pid)); "
            "p.wait()"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", script],
            start_new_session=(os.name != "nt"),
        )
        ctx.on_proc(proc)
        started.set()
        proc.wait()
        ctx.check()
        return {"should_not": "complete"}

    rec = J.submit(s, "prj_tree", "render.export", 1, "k-tree", 30.0, _spawn_tree)
    assert started.wait(timeout=5)
    deadline = time.monotonic() + 5
    while not child_pid_file.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert child_pid_file.exists()
    grandchild_pid = int(child_pid_file.read_text(encoding="utf-8").strip())

    t0 = time.monotonic()
    J.cancel_job(s, "prj_tree", rec["job_id"])
    cancelled = J.wait_job(s, "prj_tree", rec["job_id"], wait_ms=5000)
    elapsed = time.monotonic() - t0
    assert cancelled["status"] == "cancelled"
    assert cancelled["recoverable"] is True
    assert elapsed < 2.0

    # Verify grandchild was also terminated by kill_process_tree
    time.sleep(0.1)
    alive = True
    try:
        os.kill(grandchild_pid, 0)
    except OSError:
        alive = False
    if alive and hasattr(signal, "SIGKILL"):
        os.kill(grandchild_pid, signal.SIGKILL)
    assert not alive, f"grandchild {grandchild_pid} survived process-tree cancel"

    # Chromium VCM pre-render phase cancel: verify queue_render passes cancel=lambda: ctx.cancelled
    from vidcraft.app.projects import create_project
    from vidcraft.codevideo.trust import TrustStore
    from vidcraft.render import codevideo_render

    p = create_project(s, "VcmCancel", "youtube_landscape")
    trust = TrustStore(tmp_path / "trust.json")
    vcm_entered = threading.Event()
    observed_cancel_fn = []

    def _fake_prepare(_s, proj, assets, meta, *, trust_store=None, cancel=None):
        observed_cancel_fn.append(cancel)
        vcm_entered.set()
        deadline_inner = time.monotonic() + 5
        while time.monotonic() < deadline_inner:
            if cancel is not None and cancel():
                raise J.Cancelled("codevideo render was cancelled")
            time.sleep(0.01)
        raise AssertionError("cancel callback never became True")

    monkeypatch.setattr(codevideo_render, "prepare_codevideo_project", _fake_prepare)
    out = s.project_dir(p.project_id) / "renders" / "vcm_cancel.mp4"
    queued = tools_common.queue_render(
        s, trust, p.project_id, p, {}, {}, out,
        crf=30, preset="veryfast", kind="preview", sequence_context={},
    )
    assert queued["ok"]
    assert vcm_entered.wait(timeout=5)
    t_cancel = time.monotonic()
    J.cancel_job(s, p.project_id, queued["data"]["job_id"])
    vcm_done = J.wait_job(s, p.project_id, queued["data"]["job_id"], wait_ms=5000)
    assert vcm_done["status"] == "cancelled"
    assert (time.monotonic() - t_cancel) < 1.0
    assert observed_cancel_fn and callable(observed_cancel_fn[0])

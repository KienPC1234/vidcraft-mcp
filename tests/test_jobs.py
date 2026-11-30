"""Background jobs: immediate return, progress, coalescing, cancel, estimates."""
import threading
import time

import pytest
from PIL import Image

from vidcraft.settings import Settings
from vidcraft.storage import jobs as J
from vidcraft.storage.jobs import Cancelled, estimate_render


def test_submit_returns_immediately_with_estimate(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    started = threading.Event()

    def _work(ctx):
        started.set()
        ctx.progress("half", 1, 2)
        return {"done": True}

    rec = J.submit(s, "prj", "render.preview", 1, "k-est", 12.5, _work)
    assert rec["status"] in ("queued", "running", "completed")
    assert rec["estimate_sec"] == 12.5
    assert rec["poll_interval_ms"] >= 1000
    assert started.wait(timeout=10)
    for _ in range(100):
        got = J.get_job(s, "prj", rec["job_id"])
        if got["status"] == "completed":
            break
        time.sleep(0.1)
    assert got["status"] == "completed"
    assert got["artifacts"] == {"done": True}
    assert got["progress"]["stage"] == "done"


def test_coalescing_returns_running_job(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    release = threading.Event()

    def _slow(ctx):
        release.wait(timeout=10)
        return {"slow": True}

    r1 = J.submit(s, "prj", "render.preview", 1, "same-key", 5.0, _slow)
    r2 = J.submit(s, "prj", "render.preview", 1, "same-key", 5.0, _slow)
    assert r1["job_id"] == r2["job_id"]  # no duplicate render
    release.set()
    for _ in range(100):
        if J.get_job(s, "prj", r1["job_id"])["status"] == "completed":
            break
        time.sleep(0.1)
    assert J.get_job(s, "prj", r1["job_id"])["status"] == "completed"


def test_cancel_queued_and_running(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    gate = threading.Event()

    def _block(ctx):
        gate.wait(timeout=15)
        ctx.check()
        return {}

    def _quick(ctx):
        return {"fast": True}

    r1 = J.submit(s, "prj", "render.preview", 1, "k-block", 5.0, _block)
    r2 = J.submit(s, "prj", "render.preview", 1, "k-quick", 5.0, _quick)
    time.sleep(0.2)
    out = J.cancel_job(s, "prj", r2["job_id"])  # still queued behind r1
    assert out["cancelled"] is True
    gate.set()
    for _ in range(150):
        st1 = J.get_job(s, "prj", r1["job_id"])["status"]
        st2 = J.get_job(s, "prj", r2["job_id"])["status"]
        if st1 == "completed" and st2 == "cancelled":
            break
        time.sleep(0.1)
    assert J.get_job(s, "prj", r1["job_id"])["status"] == "completed"
    assert J.get_job(s, "prj", r2["job_id"])["status"] == "cancelled"
    with pytest.raises(Exception):
        J.get_job(s, "prj", "job_nope")


def test_cancel_running_job_kills_it(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")

    def _forever(ctx):
        while True:
            ctx.check()
            time.sleep(0.05)

    r = J.submit(s, "prj", "render.preview", 1, "k-forever", 5.0, _forever)
    time.sleep(0.5)  # let it start running
    J.cancel_job(s, "prj", r["job_id"])
    for _ in range(100):
        if J.get_job(s, "prj", r["job_id"])["status"] == "cancelled":
            break
        time.sleep(0.1)
    assert J.get_job(s, "prj", r["job_id"])["status"] == "cancelled"


def test_estimate_scales_with_work():
    short = estimate_render(5.0, 2, "veryfast")
    long = estimate_render(120.0, 20, "medium")
    assert long > short > 0


def test_render_reports_progress_and_cancel_aborts(tmp_path):
    from vidcraft.app.service import asset_paths, create_project, ingest_local
    from vidcraft.render import ffmpeg_backend
    from vidcraft.storage.store import load_project, save_revision
    from vidcraft.timeline.transaction import apply_ops

    s = Settings(data_dir=tmp_path / "ws")
    p = create_project(s, "Prog", "square_social")
    img = tmp_path / "f.png"
    Image.new("RGB", (320, 240), (10, 120, 200)).save(img)
    aid = ingest_local(s, p.project_id, img)["asset_id"]
    p = load_project(s, p.project_id)
    nxt, _ = apply_ops(p, [{"op": "insert_clip", "track_id": "V1",
                            "asset_id": aid, "duration_frames": 30}])
    nxt.revision = 2
    save_revision(s, nxt)
    from vidcraft.app.service import get_assets_manifest

    stages: list = []
    out = s.project_dir(p.project_id) / "renders" / "p.mp4"
    ffmpeg_backend.render_project(s, nxt, asset_paths(s, p.project_id), out,
                                  crf=30, preset="veryfast",
                                  asset_meta=get_assets_manifest(s, p.project_id),
                                  progress=lambda st, d, t: stages.append((st, d, t)))
    assert out.exists()
    kinds = [st for st, _, _ in stages]
    assert "segments" in kinds and "done" in kinds

    # cancel before anything renders
    with pytest.raises(Cancelled):
        ffmpeg_backend.render_project(
            s, nxt, asset_paths(s, p.project_id),
            s.project_dir(p.project_id) / "renders" / "p2.mp4",
            crf=30, preset="veryfast",
            asset_meta=get_assets_manifest(s, p.project_id),
            progress=lambda st, d, t: None, cancel=lambda: True)


def _slideshow_project(s, tmp_path, n=8, dur=30):
    from vidcraft.app.service import create_project, ingest_local
    from vidcraft.storage.store import load_project, save_revision
    from vidcraft.timeline.transaction import apply_ops

    p = create_project(s, "BgRender", "square_social")
    for i in range(n):
        f = tmp_path / f"f{i}.png"
        Image.new("RGB", (320, 240), ((i * 30) % 256, 100, 150)).save(f)
        aid = ingest_local(s, p.project_id, f)["asset_id"]
        p = load_project(s, p.project_id)
        nxt, _ = apply_ops(p, [{"op": "insert_clip", "track_id": "V1",
                                "asset_id": aid, "duration_frames": dur}])
        nxt.revision = p.revision + 1
        save_revision(s, nxt)
        p = nxt
    return p


def test_background_render_completes_with_progress(tmp_path):
    from vidcraft.app.service import asset_paths, get_assets_manifest
    from vidcraft.render import ffmpeg_backend

    s = Settings(data_dir=tmp_path / "ws")
    p = _slideshow_project(s, tmp_path)
    meta = get_assets_manifest(s, p.project_id)
    assets = asset_paths(s, p.project_id)
    out = s.project_dir(p.project_id) / "renders" / "bg.mp4"

    def _work(ctx):
        from vidcraft.storage import jobs as _jm

        ffmpeg_backend.render_project(
            s, p, assets, out, crf=30, preset="veryfast", asset_meta=meta,
            progress=ctx.progress, cancel=lambda: ctx.cancelled,
            on_proc=lambda proc: _jm._MANAGER.register_proc(ctx.job_id, proc))
        return {"preview": str(out)}

    rec = J.submit(s, p.project_id, "render.preview", p.revision,
                   f"bg|{p.project_id}", 30.0, _work)
    assert rec["status"] in ("queued", "running")
    assert rec["estimate_sec"] > 0
    final = None
    for _ in range(200):
        final = J.get_job(s, p.project_id, rec["job_id"])
        if final["status"] in ("completed", "failed"):
            break
        time.sleep(0.2)
    assert final["status"] == "completed", final.get("error")
    assert out.exists()
    assert final["progress"]["stage"] == "done"


def test_background_render_cancel_kills_ffmpeg(tmp_path):
    from vidcraft.app.service import asset_paths, get_assets_manifest

    s = Settings(data_dir=tmp_path / "ws")
    p = _slideshow_project(s, tmp_path, n=12, dur=60)  # ~24s of segments
    meta = get_assets_manifest(s, p.project_id)
    assets = asset_paths(s, p.project_id)
    out = s.project_dir(p.project_id) / "renders" / "bg2.mp4"

    def _work(ctx):
        from vidcraft.render import ffmpeg_backend as _be
        from vidcraft.storage import jobs as _jm

        _be.render_project(
            s, p, assets, out, crf=30, preset="veryfast", asset_meta=meta,
            progress=ctx.progress, cancel=lambda: ctx.cancelled,
            on_proc=lambda proc: _jm._MANAGER.register_proc(ctx.job_id, proc))
        return {"preview": str(out)}

    rec = J.submit(s, p.project_id, "render.preview", p.revision,
                   f"bgcancel|{p.project_id}", 60.0, _work)
    time.sleep(1.0)  # let segments start encoding
    J.cancel_job(s, p.project_id, rec["job_id"])
    final = None
    for _ in range(150):
        final = J.get_job(s, p.project_id, rec["job_id"])
        if final["status"] in ("cancelled", "completed", "failed"):
            break
        time.sleep(0.2)
    assert final["status"] == "cancelled", final

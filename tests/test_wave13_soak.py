"""Wave 13-09 production soak tests (fast deterministic suite + opt-in 600s test)."""
from __future__ import annotations

import gc
import os
import sys
import time
import zipfile
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bench import soak_wave13_longform as soak  # noqa: E402
from vidcraft.app.assets import get_assets_manifest, ingest_local  # noqa: E402
from vidcraft.app.maintain import package_project  # noqa: E402
from vidcraft.app.projects import create_project, open_project  # noqa: E402
from vidcraft.codevideo.model_scene import create_model_scene  # noqa: E402
from vidcraft.codevideo.runtime import probe_render  # noqa: E402
from vidcraft.codevideo.trust import TrustStore  # noqa: E402
from vidcraft.mcp.contracts import PatchIn  # noqa: E402
from vidcraft.mcp.tools import timeline as timeline_tool  # noqa: E402
from vidcraft.preview.cache import PreviewFrameCache  # noqa: E402
from vidcraft.preview.contracts import PreviewContext  # noqa: E402
from vidcraft.preview.evaluator import render_project_frame  # noqa: E402
from vidcraft.render import codevideo_render, ffmpeg_backend  # noqa: E402
from vidcraft.settings import Settings  # noqa: E402
from vidcraft.storage import jobs as job_mgr  # noqa: E402
from vidcraft.storage.jobs import Cancelled  # noqa: E402
from vidcraft.storage.store import load_project, save_revision  # noqa: E402

needs_browser = pytest.mark.skipif(
    not probe_render()["configured"],
    reason="Managed Chromium is unavailable",
)

FPS = 24
SHOT_FRAMES = 72  # 3.0 s per shot
XFADE_FRAMES = 8


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))


def _patch(s: Settings, trust: TrustStore, pid: str, base_rev: int, ops: list[dict], req: str) -> int:
    res = timeline_tool.timeline_patch_impl(
        s, trust, PatchIn(project_id=pid, base_revision=base_rev, ops=ops, request_id=req, dry_run=False),
    )
    assert res["ok"], res
    return int(res["revision"])


def _build_compact_multilayer_project(
    s: Settings,
    trust: TrustStore,
    work: Path,
    *,
    with_vcm_and_glb: bool = True,
) -> tuple[str, int, int]:
    """Build a compact 6-shot (432-frame, 18s) multi-layer project with CFR+VFR+duck+ASS."""
    p = create_project(s, "compact-soak", "youtube_landscape")
    p.canvas.width, p.canvas.height = 320, 180
    p.timebase.fps_num, p.timebase.fps_den = FPS, 1
    save_revision(s, p)
    pid = p.project_id

    cfr_a = ingest_local(s, pid, soak._make_cfr_video(s, work / "ca.mp4", "0x203050", dur=3.5, hz=330))["asset_id"]
    cfr_b = ingest_local(s, pid, soak._make_cfr_video(s, work / "cb.mp4", "0x205030", dur=3.5, hz=440))["asset_id"]
    vfr = ingest_local(s, pid, soak._make_vfr_video(s, work / "vfr.mp4", half_dur=1.5))["asset_id"]
    nar = ingest_local(s, pid, soak._make_audio_wav(s, work / "nar.wav", hz=390, dur=3.0))["asset_id"]
    mus = ingest_local(s, pid, soak._make_audio_wav(s, work / "mus.wav", hz=196, dur=3.0))["asset_id"]

    ops: list[dict] = []
    # Shots 0..5: 6 x 72 = 432 frames; shot 4 (288..360) is VFR
    for i in range(6):
        start = i * SHOT_FRAMES
        aid = vfr if i == 4 else (cfr_a if i % 2 == 0 else cfr_b)
        ops.append({
            "op": "insert_clip", "track_id": "V1", "clip_id": f"v{i}",
            "asset_id": aid, "at_frame": start, "duration_frames": SHOT_FRAMES, "src_in": 0,
        })
        ops.append({
            "op": "insert_clip", "track_id": "A1", "clip_id": f"nar{i}",
            "asset_id": nar, "at_frame": start, "duration_frames": SHOT_FRAMES, "src_in": 0,
        })

    ops.append({"op": "add_track", "track_id": "A2", "type": "audio"})
    for i in range(6):
        ops.append({
            "op": "insert_clip", "track_id": "A2", "clip_id": f"mus{i}",
            "asset_id": mus, "at_frame": i * SHOT_FRAMES, "duration_frames": SHOT_FRAMES, "src_in": 0,
        })
        ops.append({"op": "set_gain", "clip_id": f"mus{i}", "gain_db": -8.0})

    # Native crossfade v0 -> v1 (folds XFADE_FRAMES=8)
    ops.append({
        "op": "set_transition", "left_clip_id": "v0", "right_clip_id": "v1",
        "effect_id": "transition.crossfade", "duration_frames": XFADE_FRAMES,
    })

    if with_vcm_and_glb:
        vcm_hash = soak._install_2d_vcm(s, pid, work, trust)
        glb_aid = ingest_local(s, pid, soak._triangle_glb(work / "tri.glb"))["asset_id"]
        glb_scene = create_model_scene(s, pid, duration_frames=16, asset_id=glb_aid, props={"orbit_degrees": 90}, at_frame=152)
        trust.approve(glb_scene["sha256"], level="local", package_id=glb_scene["module_id"])
        ops.extend([
            {"op": "add_track", "track_id": "O1", "type": "overlay"},
            {
                "op": "add_vcm_clip", "clip_id": "vcm0", "track_id": "O1", "module_id": soak.MODULE_2D,
                "module_hash": vcm_hash, "entrypoint": "overlay", "at_frame": 72, "duration_frames": 16,
                "props": {"color": "#00aa66cc", "label": "SOAK"},
            },
            *glb_scene["draft_patch"]["ops"],
        ])

    ops.extend([
        {"op": "add_text", "clip_id": "cap_0", "text": "Intro", "start_frame": 10, "duration_frames": 24,
         "style_id": "caption.lower_third"},
        {"op": "add_text", "clip_id": "cap_mid", "text": "Xin chào", "start_frame": 220, "duration_frames": 32,
         "style_id": "caption.lower_third"},
    ])
    _patch(s, trust, pid, p.revision, ops, "compact-init")

    proj = load_project(s, pid)
    proj.audio_duck = {
        "voice_track": "A1", "music_tracks": ["A2"],
        "threshold_db": -20.0, "ratio": 4.0, "attack_ms": 20, "release_ms": 250,
    }
    cap_k = next(c for t in proj.tracks if t.type == "text" for c in t.clips if c.id == "cap_0")
    cap_k.words = [{"text": "Intro", "start_frame": 0, "end_frame": 24}]
    save_revision(s, proj)
    expected_frames = 6 * SHOT_FRAMES - XFADE_FRAMES
    return pid, load_project(s, pid).revision, expected_frames


def _prepare(s: Settings, pid: str, trust: TrustStore):
    proj = load_project(s, pid)
    meta = get_assets_manifest(s, pid)
    assets = {aid: s.project_dir(pid) / "source" / aid for aid in meta}
    return codevideo_render.prepare_codevideo_project(s, proj, assets, meta, trust_store=trust)


@needs_browser
def test_soak_multilayer_cfr_vfr_vcm_glb_duck_and_mid_edit(tmp_path):
    codevideo_render.close_preview_browser_pool()
    gc.collect()
    s = _settings(tmp_path)
    trust = TrustStore(tmp_path / "trust.json")
    pid, _, expected_frames = _build_compact_multilayer_project(s, trust, tmp_path / "media", with_vcm_and_glb=True)
    exports_dir = s.project_dir(pid) / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)

    fds_before = soak._open_fd_snapshot()
    prep1, assets1, meta1, _ = _prepare(s, pid, trust)
    out1 = exports_dir / "initial.mp4"
    rec1: dict = {}
    ffmpeg_backend.render_project(
        s, prep1, assets1, out1, crf=23, preset="ultrafast", asset_meta=meta1, record=rec1, incremental=True,
    )
    codevideo_render.close_preview_browser_pool()
    gc.collect()
    fds_after = soak._open_fd_snapshot()
    leaked = [p for p in fds_after.values() if p not in set(fds_before.values()) and str(tmp_path) in p]
    assert leaked == [], leaked

    av1 = soak._probe_av(s, out1)
    assert av1["nb_frames"] == expected_frames, av1
    assert abs(av1["video_duration_sec"] - av1["audio_duration_sec"]) <= 0.15, av1

    # Edit mid-timeline caption -> untouched frames match < 3.0 MAE and chunks reused
    proj = load_project(s, pid)
    cap_mid = next(c for t in proj.tracks if t.type == "text" for c in t.clips if c.id == "cap_mid")
    cap_mid.text = "Xin chào (Edited)"
    save_revision(s, proj)
    prep2, assets2, meta2, _ = _prepare(s, pid, trust)
    out2 = exports_dir / "edited.mp4"
    rec2: dict = {}
    ffmpeg_backend.render_project(
        s, prep2, assets2, out2, crf=23, preset="ultrafast", asset_meta=meta2, record=rec2, incremental=True,
    )
    assert rec2["incremental"]["used"] is True
    assert rec2["incremental"]["reused_chunks"] >= rec2["incremental"]["total_chunks"] - 1
    assert rec2["incremental"]["audio_reused"] is True
    assert soak._probe_av(s, out2)["nb_frames"] == expected_frames

    for f_idx in (76, 300):
        mae = float(np.abs(
            soak._decode_frame_rgb(out1, f_idx).astype(np.int16)
            - soak._decode_frame_rgb(out2, f_idx).astype(np.int16)
        ).mean())
        assert mae < 3.0, (f_idx, mae)


@needs_browser
def test_soak_concurrent_preview_and_background_export(tmp_path):
    codevideo_render.close_preview_browser_pool()
    try:
        s = _settings(tmp_path)
        trust = TrustStore(tmp_path / "trust.json")
        pid, _, expected_frames = _build_compact_multilayer_project(s, trust, tmp_path / "media", with_vcm_and_glb=True)
        exports_dir = s.project_dir(pid) / "exports"
        exports_dir.mkdir(parents=True, exist_ok=True)
        prep, assets, meta, _ = _prepare(s, pid, trust)
        out_conc = exports_dir / "concurrent.mp4"

        def _worker(ctx: job_mgr.JobContext) -> dict:
            ffmpeg_backend.render_project(
                s, prep, assets, out_conc, crf=23, preset="ultrafast",
                asset_meta=meta, progress=ctx.progress, cancel=lambda: ctx.cancelled,
                on_proc=lambda proc: job_mgr._MANAGER.register_proc(ctx.job_id, proc),
                incremental=True,
            )
            return {"export": str(out_conc)}

        job = job_mgr.submit(
            s, pid, "render.export", load_project(s, pid).revision, f"conc-{pid}", 5.0, _worker,
        )
        proj_cur = load_project(s, pid)
        meta_cur = get_assets_manifest(s, pid)
        assets_cur = {aid: s.project_dir(pid) / "source" / aid for aid in meta_cur}
        pv_cache = PreviewFrameCache(s, root=tmp_path / "pv_cache")
        for f_idx in (15, 76, 228, 380):
            res = render_project_frame(
                s, proj_cur, assets_cur, meta_cur, f_idx, quality="standard", cache=pv_cache,
                trust_store=trust, context=PreviewContext(allow_v1_fallback=True),
            )
            assert len(res.png_bytes) > 100
        done = job_mgr.wait_job(s, pid, job["job_id"], wait_ms=60_000)
        assert done["status"] == "completed", done
        assert soak._probe_av(s, out_conc)["nb_frames"] == expected_frames
    finally:
        codevideo_render.close_preview_browser_pool()


def test_soak_mid_encode_and_mid_mux_cancel_no_partial_or_orphans(tmp_path):
    s = _settings(tmp_path)
    trust = TrustStore(tmp_path / "trust.json")
    pid, _, _ = _build_compact_multilayer_project(s, trust, tmp_path / "media", with_vcm_and_glb=False)
    exports_dir = s.project_dir(pid) / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    prep, assets, meta, _ = _prepare(s, pid, trust)

    # 1. Mid-encode background job cancel
    out_enc = exports_dir / "cancel_enc.mp4"

    def _enc_worker(ctx: job_mgr.JobContext) -> dict:
        ffmpeg_backend.render_project(
            s, prep, assets, out_enc, crf=23, preset="ultrafast",
            asset_meta=meta, progress=ctx.progress, cancel=lambda: ctx.cancelled,
            on_proc=lambda proc: job_mgr._MANAGER.register_proc(ctx.job_id, proc),
            incremental=True,
        )
        return {"export": str(out_enc)}

    enc_job = job_mgr.submit(
        s, pid, "render.export", load_project(s, pid).revision, f"cancel-enc-{pid}", 5.0, _enc_worker,
    )
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        snap = job_mgr.get_job(s, pid, enc_job["job_id"])
        if (snap.get("progress") or {}).get("stage") == "incremental_chunk" or snap["status"] in ("completed", "cancelled"):
            break
        time.sleep(0.02)
    job_mgr.cancel_job(s, pid, enc_job["job_id"])
    term = job_mgr.wait_job(s, pid, enc_job["job_id"], wait_ms=20_000)
    assert term["status"] == "cancelled", term
    assert not out_enc.exists()

    # 2. Warm chunks + mid-mux cancel
    warm = exports_dir / "warm.mp4"
    ffmpeg_backend.render_project(s, prep, assets, warm, crf=23, preset="ultrafast", asset_meta=meta, incremental=True)
    out_mux = exports_dir / "cancel_mux.mp4"
    flag = {"hit": False}

    def _on_mux(proc) -> None:
        if proc is not None:
            flag["hit"] = True

    with pytest.raises(Cancelled):
        ffmpeg_backend.render_project(
            s, prep, assets, out_mux, crf=23, preset="ultrafast",
            asset_meta=meta, cancel=lambda: flag["hit"], on_proc=_on_mux, incremental=True,
        )
    assert not out_mux.exists()
    time.sleep(0.2)
    orphans = [
        p for p in soak._descendant_processes(os.getpid())
        if any(tok in (p["comm"] + " " + p["cmdline"]).lower() for tok in ("ffmpeg", "chrome", "headless"))
    ]
    assert orphans == [], orphans


def test_soak_corrupt_chunk_recovery_and_disk_quota_eviction(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    trust = TrustStore(tmp_path / "trust.json")
    pid, _, expected_frames = _build_compact_multilayer_project(s, trust, tmp_path / "media", with_vcm_and_glb=False)
    exports_dir = s.project_dir(pid) / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    prep, assets, meta, _ = _prepare(s, pid, trust)

    out1 = exports_dir / "base.mp4"
    rec1: dict = {}
    ffmpeg_backend.render_project(s, prep, assets, out1, crf=23, preset="ultrafast", asset_meta=meta, record=rec1, incremental=True)
    chunks_dir = exports_dir / "cache" / "chunks"
    chunks = sorted(chunks_dir.glob("chunk_*.mp4"))
    assert len(chunks) >= 2
    chunks[0].write_bytes(b"corrupted-soak-chunk")

    rec2: dict = {}
    out2 = exports_dir / "recovered.mp4"
    ffmpeg_backend.render_project(s, prep, assets, out2, crf=23, preset="ultrafast", asset_meta=meta, record=rec2, incremental=True)
    assert rec2["incremental"]["rendered_chunks"] >= 1
    assert soak._probe_av(s, out2)["nb_frames"] == expected_frames

    # Quota eviction: add stale unprotected blobs and enforce tight quota
    for idx in range(2):
        sp = chunks_dir / f"chunk_stale_{idx}.mp4"
        sp.write_bytes(b"X" * (1024 * 1024))
        sp.with_name(sp.name + ".meta.json").write_text("{}", encoding="utf-8")
        os.utime(sp, (1000 + idx, 1000 + idx))
    monkeypatch.setenv("VIDCRAFT_CHUNK_CACHE_MAX_MB", "1")
    rec3: dict = {}
    ffmpeg_backend.render_project(
        s, prep, assets, exports_dir / "quota.mp4", crf=23, preset="ultrafast", asset_meta=meta, record=rec3, incremental=True,
    )
    assert list(chunks_dir.glob("chunk_stale_*.mp4")) == []


@needs_browser
def test_soak_editable_zip_package_reopen_and_source_retention(tmp_path):
    codevideo_render.close_preview_browser_pool()
    try:
        s = _settings(tmp_path)
        trust = TrustStore(tmp_path / "trust.json")
        pid, _, _ = _build_compact_multilayer_project(s, trust, tmp_path / "media", with_vcm_and_glb=True)
        zip_path = tmp_path / "soak_handoff.zip"
        rep = package_project(s, pid, dest=str(zip_path))
        assert zip_path.is_file() and rep["bytes"] > 0

        with zipfile.ZipFile(zip_path) as zf:
            assert zf.testzip() is None
            names = set(zf.namelist())
            assert "vidcraft-handoff.json" in names
            vcm_entries = [n for n in names if n.endswith(".vcm")]
            assert len(vcm_entries) >= 2
            for ve in vcm_entries:
                with zf.open(ve) as vfp, zipfile.ZipFile(vfp) as mz:
                    mnames = set(mz.namelist())
                    assert "manifest.json" in mnames
                    assert any(n.endswith((".html", ".js", ".tsx", ".ts")) for n in mnames)

        reopen_ws = tmp_path / "reopen_ws"
        reopen_proj = reopen_ws / pid
        reopen_proj.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_path) as zf:
            for member in zf.infolist():
                if member.filename == "vidcraft-handoff.json":
                    continue
                target = (reopen_proj / member.filename).resolve()
                assert target.is_relative_to(reopen_proj.resolve())
                if member.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(zf.read(member.filename))

        reopen_s = Settings(data_dir=reopen_ws, allowed_roots=(tmp_path.resolve(),))
        info = open_project(reopen_s, pid)
        assert info["missing"] == [], info
        assert info["duration_frames"] == 6 * SHOT_FRAMES
        rp = load_project(reopen_s, pid)
        rmeta = get_assets_manifest(reopen_s, pid)
        rassets = {aid: reopen_s.project_dir(pid) / "source" / aid for aid in rmeta}
        pv = render_project_frame(
            reopen_s, rp, rassets, rmeta, 76, quality="standard",
            cache=PreviewFrameCache(reopen_s, root=tmp_path / "reopen_pv"),
            trust_store=trust, context=PreviewContext(allow_v1_fallback=True),
        )
        assert len(pv.png_bytes) > 100
    finally:
        codevideo_render.close_preview_browser_pool()


@needs_browser
@pytest.mark.skipif(
    os.environ.get("VIDCRAFT_SLOW_TESTS") != "1",
    reason="Set VIDCRAFT_SLOW_TESTS=1 to run the full 600s soak inside pytest",
)
def test_soak_longform_600s_opt_in(tmp_path):
    out_json = tmp_path / "soak_600s.json"
    rep = soak.run_soak(out_report=out_json)
    assert rep["phase1_full_export"]["nb_frames"] == soak.EXPECTED_OUT_FRAMES
    assert rep["phase1_full_export"]["leaked_fds"] == 0
    assert rep["phase4_cancellation_and_orphans"]["orphan_processes"] == 0
    assert rep["phase7_zip_reopen_retention"]["reopen_missing_assets"] == 0

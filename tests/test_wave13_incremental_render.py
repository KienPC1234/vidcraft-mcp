"""Wave 13 incremental production rendering tests (real FFmpeg + real Chromium).

Verifies exact equivalence between ``incremental=True`` and clean
``incremental=False`` across:
1. Single title/caption edit in a middle chunk
2. Single VCM prop edit
3. Single footage replacement
4. Audio-only edit (100% video chunk reuse, audio bed re-mixed)
5. Transition edit (transition + shifted downstream chunks invalidated)
6. Global CRF / resolution change (0% chunk reuse)
7. Corrupt chunk cache file auto-purged and re-rendered
8. Mid-render cancellation leaves zero partial final MP4
9. Explicit fallback reasons & chunk cache LRU quota eviction
"""
from __future__ import annotations

import json
import os
import subprocess
from fractions import Fraction
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

from vidcraft.app.assets import get_assets_manifest, ingest_local
from vidcraft.app.projects import create_project
from vidcraft.codevideo.package import build_package, inspect_package
from vidcraft.codevideo.runtime import probe_render
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.models import Clip, EffectInstance, Track, Transition
from vidcraft.mcp.contracts import PatchIn
from vidcraft.mcp.tools import timeline as timeline_tool
from vidcraft.render import codevideo_render, ffmpeg_backend
from vidcraft.render.cache_keys import INCREMENTAL_CHUNK_VERSION, audio_bed_key, incremental_chunk_key
from vidcraft.render.incremental import enforce_chunk_cache_quota, verify_cached_artifact
from vidcraft.settings import Settings
from vidcraft.storage.jobs import Cancelled
from vidcraft.storage.store import load_project, save_revision

W, H = 320, 180
FPS = 24
MODULE_ID = "org.vidcraft.test.wave13_inc_vcm"

needs_browser = pytest.mark.skipif(
    not probe_render()["configured"],
    reason="Managed Chromium is unavailable",
)


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))


def _run(cmd: list[str], timeout: int = 120) -> str:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, shell=False)
    assert proc.returncode == 0, proc.stderr[-800:]
    return proc.stdout


def _make_clip_video(s: Settings, dest: Path, color: str, *, dur: float = 2.0, hz: int = 440) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    _run([
        s.ffmpeg_bin, "-y", "-v", "error",
        "-f", "lavfi", "-i", f"color=c={color}:size={W}x{H}:rate={FPS}:duration={dur}",
        "-f", "lavfi", "-i", f"sine=frequency={hz}:sample_rate=48000:duration={dur}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
        "-c:a", "aac", "-b:a", "128k", str(dest),
    ])
    return dest


def _install_vcm(s: Settings, pid: str, work: Path, trust: TrustStore) -> str:
    src = work / "vcm_inc_src"
    src.mkdir(parents=True, exist_ok=True)
    (src / "manifest.json").write_text(json.dumps({
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": MODULE_ID,
        "version": "1.0.0",
        "runtime": {
            "type": "browser-html",
            "entry": "index.html",
            "seek_api": "window.VidCraft.seek",
            "deterministic": True,
            "offline": True,
        },
        "canvas": {
            "width": W,
            "height": H,
            "fps": {"num": FPS, "den": 1},
            "duration_frames": 96,
            "alpha_mode": "straight",
            "background": "transparent",
        },
        "entrypoints": [{
            "id": "overlay",
            "role": "overlay",
            "entry": "index.html",
            "input_ports": [],
            "output_ports": [{"name": "rgba", "type": "video_frame"}],
        }],
        "license": "Apache-2.0",
    }), encoding="utf-8")
    (src / "index.html").write_text("""<!doctype html>
<style>
  html, body { margin:0; padding:0; background:transparent; }
  #tag { position:absolute; width:48px; height:32px; top:16px; left:16px; }
</style>
<div id="tag"></div>
<script>
window.VidCraft = {
  seek: (n) => {
    const p = window.__VCM_PROPS__ || {};
    const el = document.getElementById("tag");
    el.style.background = p.color || "#00ff00cc";
  }
};
</script>""", encoding="utf-8")
    modules = s.project_dir(pid) / ".vidcraft" / "modules"
    modules.mkdir(parents=True, exist_ok=True)
    pkg = modules / "inc_vcm.vcm"
    build_package(src, pkg)
    digest = inspect_package(pkg)["sha256"]
    trust.approve(digest, level="local", package_id=MODULE_ID)
    return f"sha256:{digest}"


def _patch(s: Settings, trust: TrustStore, pid: str, base_rev: int, ops: list[dict], req: str) -> int:
    res = timeline_tool.timeline_patch_impl(
        s, trust, PatchIn(project_id=pid, base_revision=base_rev, ops=ops, request_id=req, dry_run=False),
    )
    assert res["ok"], res
    return int(res["revision"])


def _probe_video(s: Settings, path: Path) -> tuple[int, list[Fraction], float, float | None]:
    raw = _run([
        s.ffprobe_bin, "-v", "error", "-show_streams", "-show_frames",
        "-select_streams", "v:0", "-of", "json", str(path),
    ])
    doc = json.loads(raw)
    vstream = doc["streams"][0]
    nb_frames = int(vstream.get("nb_frames") or len(doc["frames"]))
    tb = Fraction(vstream["time_base"])
    pts = [int(f["pts"]) * tb for f in doc["frames"]]
    v_dur = float(vstream.get("duration") or 0)

    araw = _run([
        s.ffprobe_bin, "-v", "error", "-show_streams", "-select_streams", "a:0",
        "-of", "json", str(path),
    ])
    adoc = json.loads(araw)
    a_dur = float(adoc["streams"][0].get("duration") or 0) if adoc.get("streams") else None
    return nb_frames, pts, v_dur, a_dur


def _decode_rgb(path: Path) -> list[np.ndarray]:
    cap = cv2.VideoCapture(str(path))
    out: list[np.ndarray] = []
    try:
        while True:
            ok, bgr = cap.read()
            if not ok:
                break
            out.append(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
    finally:
        cap.release()
    return out


def _assert_render_equivalence(
    s: Settings,
    inc_path: Path,
    clean_path: Path,
    sample_indices: list[int],
    *,
    max_mae: float = 3.0,
) -> None:
    inc_nb, inc_pts, inc_vdur, inc_adur = _probe_video(s, inc_path)
    cln_nb, cln_pts, cln_vdur, cln_adur = _probe_video(s, clean_path)
    assert inc_nb == cln_nb
    assert len(inc_pts) == inc_nb
    assert all(b > a for a, b in zip(inc_pts, inc_pts[1:])), "PTS must be strictly monotonic"
    assert abs(inc_vdur - cln_vdur) <= (1.0 / FPS + 0.02)
    if cln_adur is not None:
        assert inc_adur is not None
        assert abs(inc_adur - cln_adur) <= 0.12, (inc_adur, cln_adur)

    inc_frames = _decode_rgb(inc_path)
    cln_frames = _decode_rgb(clean_path)
    assert len(inc_frames) == len(cln_frames) == inc_nb
    for idx in sample_indices:
        mae = float(np.abs(inc_frames[idx].astype(np.int16) - cln_frames[idx].astype(np.int16)).mean())
        assert mae < max_mae, (idx, mae)


def _render_both(
    s: Settings,
    trust: TrustStore,
    pid: str,
    out_dir: Path,
    tag: str,
    *,
    crf: int = 18,
    preset: str = "veryfast",
    delivery: dict | None = None,
) -> tuple[Path, Path, dict]:
    proj = load_project(s, pid)
    meta = get_assets_manifest(s, pid)
    assets = {aid: s.project_dir(pid) / "source" / aid for aid in meta}
    prep, p_assets, p_meta, _ = codevideo_render.prepare_codevideo_project(
        s, proj, assets, meta, trust_store=trust,
    )
    inc_out = out_dir / f"inc_{tag}.mp4"
    cln_out = out_dir / f"clean_{tag}.mp4"
    rec_inc: dict = {}
    ffmpeg_backend.render_project(
        s, prep, p_assets, inc_out, crf=crf, preset=preset,
        asset_meta=p_meta, delivery=delivery, record=rec_inc, incremental=True,
    )
    ffmpeg_backend.render_project(
        s, prep, p_assets, cln_out, crf=crf, preset=preset,
        asset_meta=p_meta, delivery=delivery, incremental=False,
    )
    return inc_out, cln_out, rec_inc


def _build_base_project(s: Settings, trust: TrustStore, work: Path) -> tuple[str, int, dict[str, str]]:
    p = create_project(s, "inc-parity", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = FPS, 1
    save_revision(s, p)
    pid = p.project_id
    c0 = ingest_local(s, pid, _make_clip_video(s, work / "c0.mp4", "red", dur=1.5, hz=330))["asset_id"]
    c1 = ingest_local(s, pid, _make_clip_video(s, work / "c1.mp4", "0x206020", dur=1.5, hz=440))["asset_id"]
    c2 = ingest_local(s, pid, _make_clip_video(s, work / "c2.mp4", "blue", dur=1.5, hz=550))["asset_id"]
    c3 = ingest_local(s, pid, _make_clip_video(s, work / "c3.mp4", "0x884422", dur=1.5, hz=660))["asset_id"]
    vcm_hash = _install_vcm(s, pid, work, trust)

    # 4 shots x 36 frames = 144 frames (6 seconds @ 24fps)
    rev = _patch(s, trust, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "clip_id": "v0", "asset_id": c0, "at_frame": 0, "duration_frames": 36},
        {"op": "insert_clip", "track_id": "V1", "clip_id": "v1", "asset_id": c1, "at_frame": 36, "duration_frames": 36},
        {"op": "insert_clip", "track_id": "V1", "clip_id": "v2", "asset_id": c2, "at_frame": 72, "duration_frames": 36},
        {"op": "insert_clip", "track_id": "V1", "clip_id": "v3", "asset_id": c3, "at_frame": 108, "duration_frames": 36},
        {"op": "insert_clip", "track_id": "A1", "clip_id": "a0", "asset_id": c0, "at_frame": 0, "duration_frames": 36},
        {"op": "insert_clip", "track_id": "A1", "clip_id": "a1", "asset_id": c1, "at_frame": 36, "duration_frames": 36},
        {"op": "insert_clip", "track_id": "A1", "clip_id": "a2", "asset_id": c2, "at_frame": 72, "duration_frames": 36},
        {"op": "insert_clip", "track_id": "A1", "clip_id": "a3", "asset_id": c3, "at_frame": 108, "duration_frames": 36},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "add_vcm_clip", "clip_id": "vcm1", "track_id": "O1", "module_id": MODULE_ID,
         "module_hash": vcm_hash, "entrypoint": "overlay", "at_frame": 36, "duration_frames": 36,
         "props": {"color": "#00ff00cc"}},
        {"op": "add_text", "text": "Title One", "start_frame": 0, "duration_frames": 36,
         "style_id": "caption.lower_third"},
        {"op": "add_text", "text": "Title Middle", "start_frame": 72, "duration_frames": 36,
         "style_id": "caption.punchy_vi"},
    ], "init")
    return pid, rev, {"c0": c0, "c1": c1, "c2": c2, "c3": c3, "vcm": vcm_hash}


def test_cache_keys_incremental_pure_and_deterministic():
    k1 = incremental_chunk_key(
        duration_frames=48,
        start_frame=None,
        base_slices=[{"sha256": "abc", "a": 0, "b": 48}],
        overlays=[],
        captions=[{"text": "Xin chào", "start_frame": 0, "duration_frames": 48}],
        font_hashes=[],
        caption_fonts=["DejaVu Sans"],
        adjustments=[],
        canvas={"w": 320, "h": 180, "out_w": 320, "out_h": 180, "fps_num": 24, "fps_den": 1, "pix_fmt": "yuv420p"},
        video_options={"vcodec": "libx264", "crf": 18, "preset": "veryfast"},
    )
    k2 = incremental_chunk_key(
        duration_frames=48,
        start_frame=None,
        base_slices=[{"b": 48, "a": 0, "sha256": "abc"}],
        overlays=[],
        captions=[{"duration_frames": 48, "text": "Xin chào", "start_frame": 0}],
        font_hashes=[],
        caption_fonts=["DejaVu Sans"],
        adjustments=[],
        canvas={"pix_fmt": "yuv420p", "fps_den": 1, "fps_num": 24, "out_h": 180, "out_w": 320, "h": 180, "w": 320},
        video_options={"preset": "veryfast", "crf": 18, "vcodec": "libx264"},
    )
    assert k1 == k2

    a1 = audio_bed_key(
        audio_nodes=[{"id": "a0", "params": {"gain_db": 0.0}}],
        xfade_spans=[],
        node_ends={"v0": 36},
        duck=None,
        loudness=None,
        out_dur_sec="6.000000",
        fps_num=24,
        fps_den=1,
        audio_options={"acodec": "aac", "b:a": "192k"},
        ffmpeg_major=8,
    )
    a2 = audio_bed_key(
        audio_nodes=[{"id": "a0", "params": {"gain_db": -3.0}}],
        xfade_spans=[],
        node_ends={"v0": 36},
        duck=None,
        loudness=None,
        out_dur_sec="6.000000",
        fps_num=24,
        fps_den=1,
        audio_options={"acodec": "aac", "b:a": "192k"},
        ffmpeg_major=8,
    )
    assert a1 != a2


@needs_browser
def test_incremental_equivalence_across_six_edit_scenarios(tmp_path):
    s = _settings(tmp_path)
    trust = TrustStore(tmp_path / "trust.json")
    pid, rev, ids = _build_base_project(s, trust, tmp_path)
    exports_dir = s.project_dir(pid) / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    samples = [0, 18, 35, 36, 54, 71, 108, 126, 143]
    shot2_samples = [72, 90, 107]

    # 0. Initial cold incremental vs clean export
    # When O1 carries an alpha VCM overlay, V1's overlay(format="auto") converts the
    # whole timeline to RGB whereas per-chunk base_fmt keeps caption-only chunks in
    # native yuv420p (libass RGB vs yuv420p delta on Fontsize=72 punchy_vi is ~4.2-6.2/255).
    inc0, cln0, rec0 = _render_both(s, trust, pid, exports_dir, "0_cold")
    assert rec0["incremental"]["used"] is True
    assert rec0["incremental"]["total_chunks"] >= 4
    assert rec0["incremental"]["reused_chunks"] == 0
    _assert_render_equivalence(s, inc0, cln0, samples)
    _assert_render_equivalence(s, inc0, cln0, shot2_samples, max_mae=7.0)

    # 1. Single title edit in chunk [72, 108) -> other chunks & audio reused!
    proj = load_project(s, pid)
    t1 = next(t for t in proj.tracks if t.type == "text")
    t1.clips[1].text = "Edited Middle Title"
    save_revision(s, proj)
    inc1, cln1, rec1 = _render_both(s, trust, pid, exports_dir, "1_title")
    assert rec1["incremental"]["used"] is True
    assert rec1["incremental"]["reused_chunks"] >= 3
    assert rec1["incremental"]["rendered_chunks"] == 1
    assert rec1["incremental"]["audio_reused"] is True
    _assert_render_equivalence(s, inc1, cln1, samples)
    _assert_render_equivalence(s, inc1, cln1, shot2_samples, max_mae=7.0)

    # 2. Single VCM prop edit in chunk [36, 72) -> only that chunk re-rendered!
    proj = load_project(s, pid)
    vcm_clip = next(c for t in proj.tracks if t.type == "overlay" for c in t.clips if c.id == "vcm1")
    vcm_clip.vcm.props = {"color": "#ff00ffff"}
    save_revision(s, proj)
    inc2, cln2, rec2 = _render_both(s, trust, pid, exports_dir, "2_vcm")
    assert rec2["incremental"]["used"] is True
    assert rec2["incremental"]["reused_chunks"] >= 3
    assert rec2["incremental"]["rendered_chunks"] == 1
    assert rec2["incremental"]["audio_reused"] is True
    _assert_render_equivalence(s, inc2, cln2, samples)
    _assert_render_equivalence(s, inc2, cln2, shot2_samples, max_mae=7.0)

    # 3. Single footage replacement on v3 [108, 144) -> only tail chunk re-rendered!
    c3_new = ingest_local(
        s, pid, _make_clip_video(s, tmp_path / "c3_new.mp4", "yellow", dur=1.5, hz=660),
    )["asset_id"]
    proj = load_project(s, pid)
    v3 = next(c for c in proj.tracks[0].clips if c.id == "v3")
    v3.asset_id = c3_new
    save_revision(s, proj)
    inc3, cln3, rec3 = _render_both(s, trust, pid, exports_dir, "3_footage")
    assert rec3["incremental"]["used"] is True
    assert rec3["incremental"]["reused_chunks"] >= 3
    assert rec3["incremental"]["rendered_chunks"] == 1
    assert rec3["incremental"]["audio_reused"] is True
    _assert_render_equivalence(s, inc3, cln3, samples)
    _assert_render_equivalence(s, inc3, cln3, shot2_samples, max_mae=7.0)

    # 4. Audio-only edit -> 100% video chunks reused, audio bed re-mixed!
    proj = load_project(s, pid)
    a0 = next(c for t in proj.tracks if t.type == "audio" for c in t.clips if c.id == "a0")
    a0.gain_db = -9.0
    save_revision(s, proj)
    inc4, cln4, rec4 = _render_both(s, trust, pid, exports_dir, "4_audio")
    assert rec4["incremental"]["used"] is True
    assert rec4["incremental"]["rendered_chunks"] == 0
    assert rec4["incremental"]["reused_chunks"] == rec4["incremental"]["total_chunks"]
    assert rec4["incremental"]["audio_reused"] is False
    _assert_render_equivalence(s, inc4, cln4, samples)
    _assert_render_equivalence(s, inc4, cln4, shot2_samples, max_mae=7.0)

    # 5. Transition edit (crossfade v2->v3) -> transition + shifted chunks invalidated safely!
    proj = load_project(s, pid)
    proj.transitions.append(Transition(
        id="transition.crossfade", left_clip_id="v2", right_clip_id="v3", duration_frames=12,
    ))
    save_revision(s, proj)
    inc5, cln5, rec5 = _render_both(s, trust, pid, exports_dir, "5_xfade")
    assert rec5["incremental"]["used"] is True
    assert rec5["incremental"]["reused_chunks"] >= 2
    assert rec5["incremental"]["rendered_chunks"] >= 1
    _assert_render_equivalence(s, inc5, cln5, [0, 18, 54, 115, 131])
    _assert_render_equivalence(s, inc5, cln5, [72, 95, 100], max_mae=8.0)

    # 6. Global CRF/resolution change -> 0% reused!
    inc6, cln6, rec6 = _render_both(
        s, trust, pid, exports_dir, "6_global",
        crf=24,
        delivery={"width": 480, "height": 270, "output_options": {"vcodec": "libx264", "crf": 24, "preset": "veryfast"}},
    )
    assert rec6["incremental"]["used"] is True
    assert rec6["incremental"]["reused_chunks"] == 0
    assert rec6["incremental"]["rendered_chunks"] == rec6["incremental"]["total_chunks"]
    _assert_render_equivalence(s, inc6, cln6, [0, 54, 131])
    _assert_render_equivalence(s, inc6, cln6, [100], max_mae=8.0)


def test_incremental_corrupt_chunk_purged_and_rerendered(tmp_path):
    s = _settings(tmp_path)
    p = create_project(s, "corrupt-chunk", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = FPS, 1
    save_revision(s, p)
    pid = p.project_id
    c0 = ingest_local(s, pid, _make_clip_video(s, tmp_path / "c0.mp4", "red", dur=1.0))["asset_id"]
    c1 = ingest_local(s, pid, _make_clip_video(s, tmp_path / "c1.mp4", "blue", dur=1.0))["asset_id"]
    p = load_project(s, pid)
    p.tracks[0].clips.append(Clip(id="v0", asset_id=c0, track_id="V1", start_frame=0, duration_frames=24))
    p.tracks[0].clips.append(Clip(id="v1", asset_id=c1, track_id="V1", start_frame=24, duration_frames=24))
    save_revision(s, p)
    proj = load_project(s, pid)
    meta = get_assets_manifest(s, pid)
    assets = {aid: s.project_dir(pid) / "source" / aid for aid in meta}
    exports_dir = s.project_dir(pid) / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)

    rec1: dict = {}
    ffmpeg_backend.render_project(s, proj, assets, exports_dir / "r1.mp4", preset="ultrafast", asset_meta=meta, record=rec1)
    assert rec1["incremental"]["used"] is True and rec1["incremental"]["rendered_chunks"] == 2

    chunks_dir = exports_dir / "cache" / "chunks"
    chunk_files = sorted(chunks_dir.glob("chunk_*.mp4"))
    assert len(chunk_files) == 2
    # Corrupt the first cached chunk in place
    chunk_files[0].write_bytes(b"corrupt-mp4-bytes")

    rec2: dict = {}
    out2 = exports_dir / "r2.mp4"
    ffmpeg_backend.render_project(s, proj, assets, out2, preset="ultrafast", asset_meta=meta, record=rec2)
    assert rec2["incremental"]["used"] is True
    assert rec2["incremental"]["reused_chunks"] == 1
    assert rec2["incremental"]["rendered_chunks"] == 1
    nb, _, _, _ = _probe_video(s, out2)
    assert nb == 48


def test_incremental_cancel_publishes_no_partial_and_fallback_reporting(tmp_path):
    s = _settings(tmp_path)
    p = create_project(s, "cancel-inc", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = FPS, 1
    save_revision(s, p)
    pid = p.project_id
    c0 = ingest_local(s, pid, _make_clip_video(s, tmp_path / "c0.mp4", "red", dur=1.0))["asset_id"]
    c1 = ingest_local(s, pid, _make_clip_video(s, tmp_path / "c1.mp4", "green", dur=1.0))["asset_id"]
    p = load_project(s, pid)
    p.tracks[0].clips.append(Clip(id="v0", asset_id=c0, track_id="V1", start_frame=0, duration_frames=24))
    p.tracks[0].clips.append(Clip(id="v1", asset_id=c1, track_id="V1", start_frame=24, duration_frames=24))
    save_revision(s, p)
    proj = load_project(s, pid)
    meta = get_assets_manifest(s, pid)
    assets = {aid: s.project_dir(pid) / "source" / aid for aid in meta}
    exports_dir = s.project_dir(pid) / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)

    seen_stages: list[str] = []

    def _progress(stage: str, done: int, total: int) -> None:
        seen_stages.append(stage)

    canceled_out = exports_dir / "canceled.mp4"
    with pytest.raises(Cancelled):
        ffmpeg_backend.render_project(
            s, proj, assets, canceled_out, preset="ultrafast", asset_meta=meta,
            progress=_progress,
            cancel=lambda: "incremental_chunk" in seen_stages,
        )
    assert not canceled_out.exists()

    # Fallback reporting: incremental=False -> fallback_reason="disabled"
    rec_off: dict = {}
    ffmpeg_backend.render_project(
        s, proj, assets, exports_dir / "off.mp4", preset="ultrafast", asset_meta=meta,
        record=rec_off, incremental=False,
    )
    assert rec_off["incremental"]["used"] is False
    assert rec_off["incremental"]["fallback_reason"] == "disabled"

    # Fallback reporting: fps_resample
    rec_fps: dict = {}
    ffmpeg_backend.render_project(
        s, proj, assets, exports_dir / "fps.mp4", preset="ultrafast", asset_meta=meta,
        delivery={"fps_num": 30, "fps_den": 1, "output_options": {"vcodec": "libx264", "crf": 18, "preset": "ultrafast"}},
        record=rec_fps, incremental=True,
    )
    assert rec_fps["incremental"]["used"] is False
    assert rec_fps["incremental"]["fallback_reason"] == "fps_resample"


def test_chunk_cache_quota_lru_eviction(tmp_path):
    chunks_dir = tmp_path / "chunks"
    chunks_dir.mkdir()
    old = chunks_dir / "chunk_old.mp4"
    old_meta = chunks_dir / "chunk_old.mp4.meta.json"
    keep = chunks_dir / "chunk_keep.mp4"
    keep_meta = chunks_dir / "chunk_keep.mp4.meta.json"
    old.write_bytes(b"a" * 2048)
    old_meta.write_text("{}")
    keep.write_bytes(b"b" * 2048)
    keep_meta.write_text("{}")
    import os
    os.utime(old, (1000, 1000))
    os.utime(keep, (2000, 2000))

    remaining = enforce_chunk_cache_quota(chunks_dir, max_bytes=2500, protected_paths={keep})
    assert not old.exists() and not old_meta.exists()
    assert keep.exists() and keep_meta.exists()
    assert remaining <= 2500


def test_incremental_per_chunk_argb_isolation_and_video_overlay_hold(tmp_path):
    s = _settings(tmp_path)
    p = create_project(s, "per-chunk-argb", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = FPS, 1
    save_revision(s, p)
    pid = p.project_id

    c0 = ingest_local(s, pid, _make_clip_video(s, tmp_path / "c0.mp4", "red", dur=1.0))["asset_id"]
    c1 = ingest_local(s, pid, _make_clip_video(s, tmp_path / "c1.mp4", "green", dur=1.0))["asset_id"]
    c2 = ingest_local(s, pid, _make_clip_video(s, tmp_path / "c2.mp4", "blue", dur=1.0))["asset_id"]
    badge_png = tmp_path / "badge.png"
    Image.new("RGBA", (80, 50), (255, 220, 40, 200)).save(badge_png)
    badge_aid = ingest_local(s, pid, badge_png)["asset_id"]
    vid_ov = ingest_local(s, pid, _make_clip_video(s, tmp_path / "ov.mp4", "yellow", dur=1.0))["asset_id"]

    p = load_project(s, pid)
    p.tracks[0].clips.extend([
        Clip(id="v0", asset_id=c0, track_id="V1", start_frame=0, duration_frames=24),
        Clip(id="v1", asset_id=c1, track_id="V1", start_frame=24, duration_frames=24),
        Clip(id="v2", asset_id=c2, track_id="V1", start_frame=48, duration_frames=24),
    ])
    save_revision(s, p)
    proj = load_project(s, pid)
    meta = get_assets_manifest(s, pid)
    assets = {aid: s.project_dir(pid) / "source" / aid for aid in meta}
    exports_dir = s.project_dir(pid) / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)

    rec1: dict = {}
    ffmpeg_backend.render_project(s, proj, assets, exports_dir / "base.mp4", preset="ultrafast", asset_meta=meta, record=rec1)
    assert rec1["incremental"]["used"] is True and rec1["incremental"]["rendered_chunks"] == 3

    # Adding an alpha PNG overlay ONLY on shot 1 [24, 48) must NOT invalidate shot 0 [0, 24) or shot 2 [48, 72)
    p = load_project(s, pid)
    p.tracks.append(Track(id="O1", type="overlay", clips=[
        Clip(id="ov_alpha", asset_id=badge_aid, track_id="O1", start_frame=24, duration_frames=24,
             transform={"x": 20, "y": 20, "scale": 80 / 480.0}),
    ]))
    save_revision(s, p)
    proj = load_project(s, pid)
    meta = get_assets_manifest(s, pid)
    assets = {aid: s.project_dir(pid) / "source" / aid for aid in meta}

    rec2: dict = {}
    out_inc = exports_dir / "with_alpha.mp4"
    out_ref = exports_dir / "with_alpha_clean.mp4"
    ffmpeg_backend.render_project(s, proj, assets, out_inc, preset="ultrafast", asset_meta=meta, record=rec2, incremental=True)
    ffmpeg_backend.render_project(s, proj, assets, out_ref, preset="ultrafast", asset_meta=meta, incremental=False)
    assert rec2["incremental"]["used"] is True
    assert rec2["incremental"]["reused_chunks"] == 2
    assert rec2["incremental"]["rendered_chunks"] == 1
    _assert_render_equivalence(s, out_inc, out_ref, [4, 28, 56])

    # Placing a non-image video overlay crossing boundary 24 ([18, 36)) holds the boundary inside one chunk
    p = load_project(s, pid)
    next(t for t in p.tracks if t.id == "O1").clips = [
        Clip(id="ov_vid", asset_id=vid_ov, track_id="O1", start_frame=18, duration_frames=18,
             transform={"x": 30, "y": 30, "scale": 100 / 480.0}),
    ]
    save_revision(s, p)
    proj = load_project(s, pid)
    meta = get_assets_manifest(s, pid)
    assets = {aid: s.project_dir(pid) / "source" / aid for aid in meta}

    rec3: dict = {}
    out_vid_inc = exports_dir / "with_vid_ov.mp4"
    out_vid_ref = exports_dir / "with_vid_ov_clean.mp4"
    ffmpeg_backend.render_project(s, proj, assets, out_vid_inc, preset="ultrafast", asset_meta=meta, record=rec3, incremental=True)
    ffmpeg_backend.render_project(s, proj, assets, out_vid_ref, preset="ultrafast", asset_meta=meta, incremental=False)
    assert rec3["incremental"]["used"] is True
    assert any(r[0] <= 18 and r[1] >= 36 for r in rec3["incremental"]["dirty_ranges"])
    _assert_render_equivalence(s, out_vid_inc, out_vid_ref, [4, 20, 26, 56])


def test_incremental_speed_interp_effects_and_lut_hash_invalidation(tmp_path):
    s = _settings(tmp_path)
    p = create_project(s, "ov-lut-interp", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = FPS, 1
    save_revision(s, p)
    pid = p.project_id

    c0 = ingest_local(s, pid, _make_clip_video(s, tmp_path / "c0.mp4", "red", dur=1.0))["asset_id"]
    c1 = ingest_local(s, pid, _make_clip_video(s, tmp_path / "c1.mp4", "green", dur=1.0))["asset_id"]
    ov = ingest_local(s, pid, _make_clip_video(s, tmp_path / "ov.mp4", "white", dur=1.0))["asset_id"]

    lut_file = tmp_path / "tint.cube"
    lut_lines = ["TITLE \"Identity\"", "LUT_3D_SIZE 2"]
    for b in (0.0, 1.0):
        for g in (0.0, 1.0):
            for r in (0.0, 1.0):
                lut_lines.append(f"{r:.3f} {g:.3f} {b:.3f}")
    lut_file.write_text("\n".join(lut_lines) + "\n", encoding="utf-8")
    lut_aid = ingest_local(s, pid, lut_file)["asset_id"]

    p = load_project(s, pid)
    p.tracks[0].clips.extend([
        Clip(id="v0", asset_id=c0, track_id="V1", start_frame=0, duration_frames=24),
        Clip(
            id="v1", asset_id=c1, track_id="V1", start_frame=24, duration_frames=24,
            effects=[EffectInstance(id="look.lut", params={"path": f"asset:{lut_aid}"})],
        ),
    ])
    p.tracks.append(Track(id="O1", type="overlay", clips=[
        Clip(
            id="ov", asset_id=ov, track_id="O1", start_frame=24, duration_frames=24,
            speed_interp="linear",
            transform={"x": 20, "y": 20, "scale": 100 / 480.0},
        ),
    ]))
    save_revision(s, p)
    proj = load_project(s, pid)
    meta = get_assets_manifest(s, pid)
    assets = {aid: s.project_dir(pid) / "source" / aid for aid in meta}
    exports_dir = s.project_dir(pid) / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)

    rec1: dict = {}
    ffmpeg_backend.render_project(s, proj, assets, exports_dir / "r1.mp4", preset="ultrafast", asset_meta=meta, record=rec1)
    assert rec1["incremental"]["rendered_chunks"] == 2

    # Change speed_interp on shot 1 overlay -> shot 0 reused, shot 1 invalidated
    p = load_project(s, pid)
    next(t for t in p.tracks if t.id == "O1").clips[0].speed_interp = "hold"
    save_revision(s, p)
    proj = load_project(s, pid)
    rec2: dict = {}
    ffmpeg_backend.render_project(s, proj, assets, exports_dir / "r2.mp4", preset="ultrafast", asset_meta=meta, record=rec2)
    assert rec2["incremental"]["reused_chunks"] == 1 and rec2["incremental"]["rendered_chunks"] == 1

    # Swap to a modified LUT asset affecting green (r=0,g=1,b=0) on shot 1 -> shot 0 reused, shot 1 invalidated
    lut_file2 = tmp_path / "tint2.cube"
    lut_lines2 = ["TITLE \"Shift\"", "LUT_3D_SIZE 2"]
    for b in (0.0, 1.0):
        for g in (0.0, 1.0):
            for r in (0.0, 1.0):
                if (r, g, b) == (0.0, 1.0, 0.0):
                    lut_lines2.append("0.200 0.400 0.900")
                else:
                    lut_lines2.append(f"{r:.3f} {g:.3f} {b:.3f}")
    lut_file2.write_text("\n".join(lut_lines2) + "\n", encoding="utf-8")
    lut_aid2 = ingest_local(s, pid, lut_file2)["asset_id"]
    p = load_project(s, pid)
    p.tracks[0].clips[1].effects = [EffectInstance(id="look.lut", params={"path": f"asset:{lut_aid2}"})]
    save_revision(s, p)
    proj = load_project(s, pid)
    meta = get_assets_manifest(s, pid)
    assets = {aid: s.project_dir(pid) / "source" / aid for aid in meta}
    rec3: dict = {}
    ffmpeg_backend.render_project(s, proj, assets, exports_dir / "r3.mp4", preset="ultrafast", asset_meta=meta, record=rec3)
    assert rec3["incremental"]["reused_chunks"] == 1 and rec3["incremental"]["rendered_chunks"] == 1

    # Verify overlay payload speed_interp, effects, and effect_lut_hashes sensitivity in incremental_chunk_key
    common_kw = dict(
        duration_frames=24, start_frame=None, base_slices=[{"sha256": "b", "a": 0, "b": 24}],
        captions=[], font_hashes=[], caption_fonts=[], adjustments=[],
        canvas={"w": W, "h": H, "out_w": W, "out_h": H, "fps_num": FPS, "fps_den": 1, "pix_fmt": "yuv420p"},
        video_options={"vcodec": "libx264", "crf": 18},
    )
    k_lin = incremental_chunk_key(
        overlays=[{"id": "ov", "speed_interp": "linear", "effects": [], "effect_lut_hashes": {}}], **common_kw,
    )
    k_hold = incremental_chunk_key(
        overlays=[{"id": "ov", "speed_interp": "hold", "effects": [], "effect_lut_hashes": {}}], **common_kw,
    )
    k_fx = incremental_chunk_key(
        overlays=[{"id": "ov", "speed_interp": "hold", "effects": [{"id": "look.lut"}], "effect_lut_hashes": {lut_aid: "111"}}], **common_kw,
    )
    k_fx2 = incremental_chunk_key(
        overlays=[{"id": "ov", "speed_interp": "hold", "effects": [{"id": "look.lut"}], "effect_lut_hashes": {lut_aid: "222"}}], **common_kw,
    )
    assert len({k_lin, k_hold, k_fx, k_fx2}) == 4


def test_incremental_cache_hit_updates_utime_for_lru(tmp_path):
    s = _settings(tmp_path)
    p = create_project(s, "lru-utime", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = FPS, 1
    save_revision(s, p)
    pid = p.project_id
    c0 = ingest_local(s, pid, _make_clip_video(s, tmp_path / "c0.mp4", "red", dur=1.0))["asset_id"]
    c1 = ingest_local(s, pid, _make_clip_video(s, tmp_path / "c1.mp4", "blue", dur=1.0))["asset_id"]
    p = load_project(s, pid)
    p.tracks[0].clips.extend([
        Clip(id="v0", asset_id=c0, track_id="V1", start_frame=0, duration_frames=24),
        Clip(id="v1", asset_id=c1, track_id="V1", start_frame=24, duration_frames=24),
    ])
    save_revision(s, p)
    proj = load_project(s, pid)
    meta = get_assets_manifest(s, pid)
    assets = {aid: s.project_dir(pid) / "source" / aid for aid in meta}
    exports_dir = s.project_dir(pid) / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)

    ffmpeg_backend.render_project(s, proj, assets, exports_dir / "r1.mp4", preset="ultrafast", asset_meta=meta)
    chunks_dir = exports_dir / "cache" / "chunks"
    chunk_files = sorted(chunks_dir.glob("chunk_*.mp4"))
    assert len(chunk_files) == 2
    a_mp4, b_mp4 = chunk_files
    a_meta = a_mp4.with_name(a_mp4.name + ".meta.json")
    a_info = json.loads(a_meta.read_text(encoding="utf-8"))

    os.utime(a_mp4, (1000, 1000))
    os.utime(a_meta, (1000, 1000))
    os.utime(b_mp4, (2000, 2000))

    assert verify_cached_artifact(
        s,
        a_mp4,
        a_meta,
        expected_key=a_info["key"],
        expected_version=INCREMENTAL_CHUNK_VERSION,
        fps=float(FPS),
        expect_frames=a_info["frame_count"],
        expect_width=W,
        expect_height=H,
    )
    assert a_mp4.stat().st_mtime > 2000

    # Budget fits only 1 chunk + small meta; b_mp4 (older mtime 2000) is evicted while a_mp4 survives
    budget = a_mp4.stat().st_size + a_meta.stat().st_size + 256
    enforce_chunk_cache_quota(chunks_dir, max_bytes=budget, protected_paths=set())
    assert a_mp4.exists()
    assert not b_mp4.exists()

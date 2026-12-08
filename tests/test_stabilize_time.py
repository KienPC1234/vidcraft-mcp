"""Stabilize + freeze-hold-last goldens."""
import subprocess

import cv2

from vidcraft.app.service import asset_paths, get_assets_manifest, ingest_local
from vidcraft.app.projects import create_project
from vidcraft.effects.registry import require_tested
from vidcraft.render import ffmpeg_backend
from vidcraft.render import qa as QA
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision
from vidcraft.timeline.transaction import apply_ops


def _half_video(s, path, half_dur=1.0):
    a, b = path.parent / "_a.mp4", path.parent / "_b.mp4"
    for color, dest in (("red", a), ("blue", b)):
        r = subprocess.run([s.ffmpeg_bin, "-hide_banner", "-v", "error",
                            "-f", "lavfi", "-i",
                            f"color=c={color}:s=160x120:r=30:d={half_dur}",
                            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(dest)],
                           capture_output=True, text=True, timeout=60, shell=False)
        assert r.returncode == 0, r.stderr[:200]
    lst = path.parent / "_lst.txt"
    lst.write_text("\n".join(f"file '{p.resolve().as_posix()}'" for p in (a, b)),
                   encoding="utf-8")
    r = subprocess.run([s.ffmpeg_bin, "-hide_banner", "-v", "error",
                        "-f", "concat", "-safe", "0", "-i", str(lst),
                        "-c", "copy", str(path)],
                       capture_output=True, text=True, timeout=60, shell=False)
    assert r.returncode == 0, r.stderr[:200]
    return path


def _mean_bgr(path, at_sec):
    cap = cv2.VideoCapture(str(path))
    assert cap.isOpened()
    cap.set(cv2.CAP_PROP_POS_MSEC, at_sec * 1000)
    ok, frame = cap.read()
    cap.release()
    assert ok and frame is not None
    h, w = frame.shape[:2]
    return frame[h // 4:3 * h // 4, w // 4:3 * w // 4].mean(axis=(0, 1))


def _dur(s, path):
    from vidcraft.media import probe as _probe

    return float(_probe.probe(s, path).get("duration", 0) or 0)


def test_freeze_hold_last(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p = create_project(s, "frz", "square_social")
    vid = ingest_local(s, p.project_id, _half_video(s, tmp_path / "rb.mp4"))["asset_id"]
    p = load_project(s, p.project_id)
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": vid, "duration_frames": 60},
    ])
    cid = nxt.track("V1").clips[0].id
    nxt2, _ = apply_ops(nxt, [{"op": "set_effect", "clip_id": cid,
                               "effect_id": "time.freeze",
                               "params": {"hold_frame": "last"}}])
    nxt2.revision = p.revision + 1
    save_revision(s, nxt2)
    out = s.project_dir(p.project_id) / "renders" / "frz.mp4"
    ffmpeg_backend.render_project(s, nxt2, asset_paths(s, p.project_id), out,
                                  crf=30, preset="veryfast")
    assert abs(_dur(s, out) - 2.0) < 0.3
    b, g, r = _mean_bgr(out, 0.5)
    assert b > 100 > r  # held LAST frame: blue everywhere (was red-first)


def test_ffmpeg_memory_guard(monkeypatch):
    """Runaway ffmpeg fails locally instead of triggering a system OOM."""
    import os

    assert ffmpeg_backend.process_rss_mb(os.getpid()) is None or \
        ffmpeg_backend.process_rss_mb(os.getpid()) > 0
    assert ffmpeg_backend.process_rss_mb(0) is None
    monkeypatch.setenv("VIDCRAFT_FFMPEG_MAXRSS_MB", "123")
    assert ffmpeg_backend._mem_cap_mb() == 123
    monkeypatch.setenv("VIDCRAFT_FFMPEG_MAXRSS_MB", "0")
    assert ffmpeg_backend._mem_cap_mb() == 0
    monkeypatch.setenv("VIDCRAFT_FFMPEG_MAXRSS_MB", "nonsense")
    assert ffmpeg_backend._mem_cap_mb() == 8192


def test_deshake_renders_and_catalogued(tmp_path):
    require_tested("stabilize.deshake")  # advertised = renders here
    s = Settings(data_dir=tmp_path / "ws")
    p = create_project(s, "shk", "square_social")
    vid = ingest_local(s, p.project_id, _half_video(s, tmp_path / "rb.mp4"))["asset_id"]
    p = load_project(s, p.project_id)
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": vid, "duration_frames": 60},
    ])
    cid = nxt.track("V1").clips[0].id
    nxt2, _ = apply_ops(nxt, [{"op": "set_effect", "clip_id": cid,
                               "effect_id": "stabilize.deshake",
                               "params": {"shakiness": 8}}])
    meta = get_assets_manifest(s, p.project_id)
    pre = QA.preflight(nxt2, {k: str(v) for k, v in asset_paths(s, p.project_id).items()},
                       meta, s)
    assert pre["ok"], pre["blocks"]
    nxt2.revision = p.revision + 1
    save_revision(s, nxt2)
    out = s.project_dir(p.project_id) / "renders" / "shk.mp4"
    ffmpeg_backend.render_project(s, nxt2, asset_paths(s, p.project_id), out,
                                  crf=30, preset="veryfast", asset_meta=meta)
    assert abs(_dur(s, out) - 2.0) < 0.3

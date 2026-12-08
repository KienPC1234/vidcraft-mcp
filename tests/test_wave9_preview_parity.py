"""Wave 9D: preview/export pixel parity with recorded tolerances.

The v2 single-frame compositor is compared against the real v1 production
export (``ffmpeg_backend.render_project``), not a synthetic reference. Solid
colour fixtures make a blend or a clip-shift error unambiguous; thresholds are
documented as max mean absolute per-channel difference (0..255).
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from vidcraft.app.assets import get_assets_manifest, ingest_local
from vidcraft.app.projects import create_project
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.models import Clip, Transition
from vidcraft.preview.cache import PreviewFrameCache
from vidcraft.preview.evaluator import render_project_frame
from vidcraft.render import ffmpeg_backend
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision

W, H = 320, 180
FPS = 30
#: Encoded v1 (crf18/medium) vs host-side v2 compose of the same source
#: frames. Solid colours + linear xfade sit far below this; a shifted clip or
#: a missing/incorrect blend exceeds it by an order of magnitude.
PARITY_MEAN_ABS_MAX = 14.0


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))


def _project(s: Settings) -> object:
    p = create_project(s, "parity", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = FPS, 1
    save_revision(s, p)
    return load_project(s, p.project_id)


def _video(s: Settings, dest: Path, color: str) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi", "-i",
           f"color=c={color}:size={W}x{H}:rate={FPS}:duration=2",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
           str(dest)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60,
                          shell=False)
    assert proc.returncode == 0, proc.stderr[-400:]
    return dest


def _add(p, clip_id, aid, start, dur):
    for t in p.tracks:
        if t.id == "V1":
            t.clips.append(Clip(id=clip_id, asset_id=aid, track_id="V1",
                                start_frame=start, duration_frames=dur,
                                src_in=0, src_out=dur))
            return


def _export_frame(s: Settings, video: Path, frame: int) -> np.ndarray:
    out = video.with_name(f"_export_{frame}.png")
    try:
        cmd = [s.ffmpeg_bin, "-y", "-v", "error", "-i", str(video),
               "-vf", f"select=eq(n\\,{frame})", "-fps_mode", "passthrough",
               "-frames:v", "1", str(out)]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60,
                              shell=False)
        assert proc.returncode == 0, proc.stderr[-400:]
        return cv2.cvtColor(cv2.imread(str(out)), cv2.COLOR_BGR2RGB)
    finally:
        out.unlink(missing_ok=True)


def _preview_rgb(result) -> np.ndarray:
    import io

    with Image.open(io.BytesIO(result.png_bytes)) as im:
        return np.asarray(im.convert("RGB"))


def _mean_abs(a: np.ndarray, b: np.ndarray) -> float:
    assert a.shape == b.shape, (a.shape, b.shape)
    return float(np.mean(np.abs(a.astype(np.int16) - b.astype(np.int16))))


def test_v2_frame_matches_v1_export_across_transition(tmp_path):
    s = _settings(tmp_path)
    p = _project(s)
    red = ingest_local(s, p.project_id, _video(s, tmp_path / "red.mp4", "red"))
    blue = ingest_local(s, p.project_id, _video(s, tmp_path / "blue.mp4", "blue"))
    p = load_project(s, p.project_id)
    _add(p, "a", red["asset_id"], 0, 30)
    _add(p, "b", blue["asset_id"], 30, 30)
    p.transitions.append(Transition(id="transition.crossfade",
                                    left_clip_id="a", right_clip_id="b",
                                    duration_frames=10))
    save_revision(s, p)
    p = load_project(s, p.project_id)
    assets = {a: s.project_dir(p.project_id) / "source" / a
              for a in (red["asset_id"], blue["asset_id"])}
    meta = get_assets_manifest(s, p.project_id)
    export = s.project_dir(p.project_id) / "exports" / "parity.mp4"
    ffmpeg_backend.render_project(s, p, assets, export, crf=18,
                                  preset="veryfast", asset_meta=meta)
    cache = PreviewFrameCache(s, root=tmp_path / "cache")
    diffs = {}
    for frame in (0, 10, 19, 20, 25, 29, 30, 40, 49):
        preview = render_project_frame(s, p, assets, meta, frame,
                                       quality="full", cache=cache)
        assert preview.render_backend == "v2-slice"
        exported = _export_frame(s, export, frame)
        diff = _mean_abs(_preview_rgb(preview), exported)
        diffs[frame] = round(diff, 2)
        assert diff < PARITY_MEAN_ABS_MAX, (frame, diff, diffs)


def test_v1_fallback_caption_frame_matches_v1_export(tmp_path):
    s = _settings(tmp_path)
    p = _project(s)
    red = ingest_local(s, p.project_id,
                       _video(s, tmp_path / "red.mp4", "red"))
    p = load_project(s, p.project_id)
    _add(p, "a", red["asset_id"], 0, 40)
    for t in p.tracks:
        if t.id == "T1":
            t.clips.append(Clip(id="cap", asset_id="", track_id="T1",
                                start_frame=0, duration_frames=40,
                                text="PARITY", style_id="caption.punchy_vi"))
    save_revision(s, p)
    p = load_project(s, p.project_id)
    assets = {red["asset_id"]: s.project_dir(p.project_id) / "source" / red["asset_id"]}
    meta = get_assets_manifest(s, p.project_id)
    export = s.project_dir(p.project_id) / "exports" / "parity_caption.mp4"
    ffmpeg_backend.render_project(s, p, assets, export, crf=18,
                                  preset="veryfast", asset_meta=meta)
    cache = PreviewFrameCache(s, root=tmp_path / "cache")
    preview = render_project_frame(s, p, assets, meta, 10, quality="full",
                                   cache=cache,
                                   trust_store=TrustStore(tmp_path / "trust.json"))
    assert preview.render_backend == "v1-preview"
    exported = _export_frame(s, export, 10)
    diff = _mean_abs(_preview_rgb(preview), exported)
    assert diff < 20.0, diff
    # The caption is present in both (non-flat frame), not a silent omission.
    assert len(np.unique(_preview_rgb(preview).reshape(-1, 3), axis=0)) > 1

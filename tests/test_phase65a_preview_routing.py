"""Phase 6.5A preview routing: audio-only features must not force V1."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from vidcraft.app.assets import ingest_local
from vidcraft.app.projects import create_project
from vidcraft.codevideo.trust import TrustStore
from vidcraft.mcp import server
from vidcraft.mcp.contracts import PatchIn, PreviewIn
from vidcraft.mcp.tools.timeline import timeline_patch_impl
from vidcraft.preview.service import reset_services
from vidcraft.settings import Settings
from vidcraft.storage.store import save_revision

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _fixture(tmp_path, monkeypatch):
    if not HAS_FFMPEG:
        pytest.skip("FFmpeg required")
    s = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))
    monkeypatch.setattr(server, "SETTINGS", s)
    reset_services()
    p = create_project(s, "Phase65 routing", profile="short_vertical")
    p.canvas.width, p.canvas.height = 192, 108
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    media = tmp_path / "media"
    media.mkdir()
    for i, color in enumerate(("red", "blue")):
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", f"color=c={color}:s=192x108:r=30:d=2",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-shortest", str(media / f"v{i}.mp4"),
        ], check=True)
    Image.new("RGBA", (48, 27), (250, 200, 40, 255)).save(media / "ov.png")
    v = [ingest_local(s, p.project_id, media / f"v{i}.mp4")["asset_id"]
         for i in range(2)]
    ov = ingest_local(s, p.project_id, media / "ov.png")["asset_id"]
    trust = TrustStore(tmp_path / "trust.json")
    res = timeline_patch_impl(s, trust, PatchIn(
        project_id=p.project_id, base_revision=p.revision, ops=[
            {"op": "add_track", "track_id": "O1", "type": "overlay"},
            {"op": "insert_clip", "track_id": "V1", "clip_id": "a",
             "asset_id": v[0], "at_frame": 0, "duration_frames": 30},
            {"op": "insert_clip", "track_id": "V1", "clip_id": "b",
             "asset_id": v[1], "at_frame": 30, "duration_frames": 30},
            {"op": "set_transition", "left_clip_id": "a",
             "right_clip_id": "b", "duration_frames": 10},
            {"op": "insert_clip", "track_id": "O1", "clip_id": "lo",
             "asset_id": ov, "at_frame": 10, "duration_frames": 40},
            {"op": "set_transform", "clip_id": "lo",
             "transform": {"x": 20, "y": 20, "scale": 0.5}},
            {"op": "add_text", "track_id": "T1", "clip_id": "cap",
             "text": "Xin chào Việt Nam", "start_frame": 5,
             "duration_frames": 45, "lang": "vi"},
            {"op": "set_fade", "clip_id": "a", "fade_in_frames": 5,
             "fade_out_frames": 8},
            {"op": "set_gain", "clip_id": "b", "gain_db": -6.0},
            {"op": "set_eq", "clip_id": "a", "low_db": 2.0,
             "mid_db": 0.0, "high_db": -1.0},
            {"op": "set_loudness", "target_lufs": -16.0},
        ]))
    assert res["ok"], res
    return s, p, trust


def _preview(pid, frame, **kw):
    env = server.preview(PreviewIn(project_id=pid, frame=frame,
                                   quality="standard", timeout_ms=120000, **kw))
    assert env["ok"], env
    return env["data"]


def test_audio_only_features_route_to_v2_since_frame_preview_is_silent(tmp_path, monkeypatch):
    try:
        s, p, _trust = _fixture(tmp_path, monkeypatch)
        data = _preview(p.project_id, 20)
        assert data["render_backend"] == "v2-slice", data
        assert data["telemetry"]["path"] == "v2"
        assert data["telemetry"]["fallback_reason"] == ""
        warm = _preview(p.project_id, 20)
        assert warm["cache_hit"] is True
    finally:
        reset_services()


def test_audio_only_edit_reuses_visual_frame_and_keeps_pixels(tmp_path, monkeypatch):
    try:
        s, p, trust = _fixture(tmp_path, monkeypatch)
        first = _preview(p.project_id, 20)
        before = Path(first["path"]).read_bytes()
        from vidcraft.storage.store import load_project

        current = load_project(s, p.project_id)
        patch = timeline_patch_impl(s, trust, PatchIn(
            project_id=p.project_id, base_revision=current.revision, ops=[
                {"op": "set_gain", "clip_id": "a", "gain_db": -12.0},
                {"op": "set_fade", "clip_id": "a", "fade_in_frames": 0,
                 "fade_out_frames": 0},
            ]))
        assert patch["ok"], patch
        after = _preview(p.project_id, 20)
        assert after["render_backend"] == "v2-slice"
        assert after["cache_hit"] is True
        assert Path(after["path"]).read_bytes() == before
    finally:
        reset_services()


def test_direct_overlay_window_end_is_exclusive(tmp_path, monkeypatch):
    """V2 direct overlay must end on the same exclusive frame as V1."""
    try:
        s, p, trust = _fixture(tmp_path, monkeypatch)
        arr = np.asarray(Image.open(_preview(p.project_id, 40)["path"]).convert("RGB"))
        yellow = (arr[..., 0] > 200) & (arr[..., 1] > 150) & (arr[..., 2] < 120)
        assert int(yellow.sum()) == 0
    finally:
        reset_services()

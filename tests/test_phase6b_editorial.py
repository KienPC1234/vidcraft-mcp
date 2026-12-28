"""Phase 6B editorial workflow and MCP usability regressions."""
from __future__ import annotations

import json

from vidcraft.app.projects import create_project
from vidcraft.codevideo.trust import TrustStore
from vidcraft.mcp.contracts import PatchIn
from vidcraft.mcp.tools.timeline import (
    timeline_get_impl,
    timeline_patch_impl,
)
from vidcraft.settings import Settings


def _settings(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))


def test_timeline_get_summary_includes_bounded_text_preview(tmp_path):
    s = _settings(tmp_path)
    trust = TrustStore(tmp_path / "trust.json")
    p = create_project(s, "Caption audit", profile="short_vertical")
    pid = p.project_id
    long_text = ("Đây là một câu phụ đề tiếng Việt rất dài cần được rút gọn trong phần "
                 "tóm tắt để tiết kiệm ngữ cảnh nhưng vẫn đủ ý cho người đọc kiểm tra lại "
                 "nội dung, thời lượng và kiểu chữ trước khi chỉnh sửa.")
    assert len(long_text) > 120
    res = timeline_patch_impl(s, trust, PatchIn(
        project_id=pid, base_revision=p.revision, ops=[
            {"op": "add_text", "track_id": "T1", "clip_id": "cap_long",
             "text": long_text, "start_frame": 0, "duration_frames": 60,
             "lang": "vi", "style_id": "caption.punchy_vi"},
            {"op": "add_text", "track_id": "T1", "clip_id": "cap_short",
             "text": "Câu ngắn", "start_frame": 70, "duration_frames": 40,
             "lang": "vi", "style_id": "caption.clean"},
        ]))
    assert res["ok"], res
    summary = timeline_get_impl(s, pid, summary=True)
    assert summary["ok"], summary
    text_track = next(t for t in summary["data"]["tracks"] if t["id"] == "T1")
    spans = {c["id"]: c for c in text_track["clip_list"]}
    long_span = spans["cap_long"]
    assert len(long_span["text"]) == 120
    assert long_span["text_truncated"] is True
    assert long_span["style_id"] == "caption.punchy_vi"
    assert long_span["lang"] == "vi"
    short_span = spans["cap_short"]
    assert short_span["text"] == "Câu ngắn"
    assert "text_truncated" not in short_span
    assert short_span["style_id"] == "caption.clean"
    # The summary stays far smaller than fetching each full clip individually.
    full_one = timeline_get_impl(s, pid, summary=True, clip_id="cap_long")
    assert full_one["ok"]
    assert full_one["data"]["clip"]["text"] == long_text
    summary_bytes = len(json.dumps(summary, ensure_ascii=False).encode())
    full_bytes = len(json.dumps(full_one, ensure_ascii=False).encode())
    assert summary_bytes < full_bytes * 2


def test_preview_default_timeout_supports_cold_v1_reference():
    from vidcraft.mcp.contracts import PreviewIn
    from vidcraft.preview.contracts import PreviewContext

    assert PreviewIn(project_id="p").timeout_ms == 120_000
    assert PreviewContext().timeout_ms == 120_000


def test_overlay_scale_motion_previews_without_filter_mode_error(tmp_path, monkeypatch):
    import shutil

    import pytest
    from PIL import Image

    from vidcraft.app.assets import ingest_local
    from vidcraft.mcp import server
    from vidcraft.mcp.contracts import PreviewIn
    from vidcraft.preview.service import reset_services
    from vidcraft.storage.store import save_revision

    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        pytest.skip("FFmpeg required for preview fixture")
    s = _settings(tmp_path)
    monkeypatch.setattr(server, "SETTINGS", s)
    p = create_project(s, "Overlay scale motion", profile="square_social")
    p.canvas.width, p.canvas.height = 192, 108
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    bg_path = tmp_path / "bg.png"
    ov_path = tmp_path / "ov.png"
    Image.new("RGB", (192, 108), (30, 50, 80)).save(bg_path)
    Image.new("RGBA", (96, 54), (240, 200, 40, 220)).save(ov_path)
    bg = ingest_local(s, p.project_id, bg_path, mode="copy")
    ov = ingest_local(s, p.project_id, ov_path, mode="copy")
    res = timeline_patch_impl(s, TrustStore(tmp_path / "trust.json"), PatchIn(
        project_id=p.project_id, base_revision=p.revision, ops=[
            {"op": "add_track", "track_id": "O1", "type": "overlay"},
            {"op": "insert_clip", "track_id": "V1", "clip_id": "bg",
             "asset_id": bg["asset_id"], "at_frame": 0, "duration_frames": 20},
            {"op": "insert_clip", "track_id": "O1", "clip_id": "ov",
             "asset_id": ov["asset_id"], "at_frame": 0, "duration_frames": 20},
            {"op": "set_transform", "clip_id": "ov",
             "transform": {"x": 10, "y": 10, "scale": 0.25}},
            {"op": "motion_add", "clip_id": "ov", "property": "scale",
             "keyframes": [{"frame": 0, "value": 0.8}, {"frame": 10, "value": 1.2}]},
        ]))
    assert res["ok"], res
    reset_services()

    def _overlay_width_at(frame: int) -> tuple[int, int]:
        from pathlib import Path

        import numpy as np

        env = server.preview(PreviewIn(project_id=p.project_id, frame=frame,
                                       quality="full", timeout_ms=60000))
        assert env["ok"], env
        assert env["data"]["render_backend"] == "v1-preview"
        img = np.asarray(Image.open(Path(env["data"]["path"])).convert("RGB"),
                         dtype=np.int16)
        mask = (img[..., 0] > 150) & (img[..., 1] > 120) & (img[..., 2] < 110)
        ys, xs = np.nonzero(mask)
        assert xs.size > 0, f"overlay not visible at frame {frame}"
        return int(xs.max() - xs.min() + 1), int(ys.max() - ys.min() + 1)

    w_start, h_start = _overlay_width_at(1)
    w_end, h_end = _overlay_width_at(15)
    assert w_end > w_start * 1.2, (w_start, w_end)
    assert h_end > h_start * 1.2, (h_start, h_end)
    reset_services()

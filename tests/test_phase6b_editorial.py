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
            {"op": "add_text", "track_id": "T1", "clip_id": "cap_empty",
             "text": "", "start_frame": 120, "duration_frames": 20,
             "lang": "vi", "style_id": "caption.clean"},
            {"op": "add_text", "track_id": "T1", "clip_id": "cap_emoji",
             "text": "a" * 118 + "\U0001f468\u200d\U0001f469\u200d\U0001f467\u200d\U0001f466" + "B",
             "start_frame": 150, "duration_frames": 30,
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
    empty_span = spans["cap_empty"]
    assert empty_span["text"] == ""
    assert empty_span["style_id"] == "caption.clean"
    assert empty_span["lang"] == "vi"
    emoji_span = spans["cap_emoji"]
    assert emoji_span["text_truncated"] is True
    assert len(emoji_span["text"]) <= 120
    assert not emoji_span["text"].endswith("\u200d")
    assert not emoji_span["text"].endswith("\u200d\ufe0f")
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


def _overlay_fixture(tmp_path, monkeypatch, ops_extra, *, overlay_start=0,
                     overlay_duration=20):
    import shutil

    import pytest
    from PIL import Image

    from vidcraft.app.assets import ingest_local
    from vidcraft.mcp import server
    from vidcraft.preview.service import reset_services
    from vidcraft.storage.store import save_revision

    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        pytest.skip("FFmpeg required for preview fixture")
    s = _settings(tmp_path)
    monkeypatch.setattr(server, "SETTINGS", s)
    p = create_project(s, "Overlay motion", profile="square_social")
    p.canvas.width, p.canvas.height = 192, 108
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    bg_path = tmp_path / "bg.png"
    ov_path = tmp_path / "ov.png"
    Image.new("RGB", (192, 108), (30, 50, 80)).save(bg_path)
    Image.new("RGBA", (96, 54), (240, 200, 40, 255)).save(ov_path)
    bg = ingest_local(s, p.project_id, bg_path, mode="copy")
    ov = ingest_local(s, p.project_id, ov_path, mode="copy")
    ops = [
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "insert_clip", "track_id": "V1", "clip_id": "bg",
         "asset_id": bg["asset_id"], "at_frame": 0,
         "duration_frames": max(40, overlay_start + overlay_duration)},
        {"op": "insert_clip", "track_id": "O1", "clip_id": "ov",
         "asset_id": ov["asset_id"], "at_frame": overlay_start,
         "duration_frames": overlay_duration},
    ]
    ops.extend(ops_extra(s, p, tmp_path))
    res = timeline_patch_impl(s, TrustStore(tmp_path / "trust.json"),
                             PatchIn(project_id=p.project_id,
                                     base_revision=p.revision, ops=ops))
    assert res["ok"], res
    reset_services()
    return s, p


def _preview_array(server, pid, frame):
    import numpy as np
    from PIL import Image

    from vidcraft.mcp.contracts import PreviewIn

    env = server.preview(PreviewIn(project_id=pid, frame=frame,
                                   quality="full", timeout_ms=60000))
    assert env["ok"], env
    from pathlib import Path

    return np.asarray(Image.open(Path(env["data"]["path"])).convert("RGB"),
                      dtype=np.int16)


def _yellow_visible(arr) -> bool:
    return bool(((arr[..., 0] > 150) & (arr[..., 1] > 120)
                 & (arr[..., 2] < 150)).any())


def _changed_from_bg(arr) -> bool:
    bg = arr[0, 0]
    return bool((abs(arr - bg).max() > 60) or bg[0] > 200)


def test_overlay_enable_window_is_frame_accurate(tmp_path, monkeypatch):
    from vidcraft.mcp import server
    from vidcraft.preview.service import reset_services

    def extra(s, p, tmp_path):
        from PIL import Image

        from vidcraft.app.assets import ingest_local

        matte_path = tmp_path / "matte.png"
        Image.new("L", (96, 54), 255).save(matte_path)
        matte = ingest_local(s, p.project_id, matte_path, mode="copy")
        return [
            {"op": "set_transform", "clip_id": "ov",
             "transform": {"blend": "screen"}},
            {"op": "set_clip_matte", "clip_id": "ov",
             "asset_id": matte["asset_id"], "mode": "luma"},
        ]

    try:
        s, p = _overlay_fixture(tmp_path, monkeypatch, extra,
                                overlay_start=5, overlay_duration=10)
        for frame, expected in ((4, False), (5, True), (14, True), (15, False)):
            assert _changed_from_bg(_preview_array(server, p.project_id, frame)) is expected, frame
    finally:
        reset_services()


def test_overlay_matte_with_keyframed_scale_renders(tmp_path, monkeypatch):
    from PIL import Image

    from vidcraft.mcp import server
    from vidcraft.preview.service import reset_services

    def extra(s, p, tmp_path):
        matte_path = tmp_path / "matte.png"
        Image.new("L", (96, 54), 255).save(matte_path)
        from vidcraft.app.assets import ingest_local

        matte = ingest_local(s, p.project_id, matte_path, mode="copy")
        return [
            {"op": "set_transform", "clip_id": "ov",
             "transform": {"x": 10, "y": 10, "scale": 0.25}},
            {"op": "motion_add", "clip_id": "ov", "property": "scale",
             "keyframes": [{"frame": 0, "value": 0.5},
                           {"frame": 10, "value": 1.5}]},
            {"op": "set_clip_matte", "clip_id": "ov",
             "asset_id": matte["asset_id"], "mode": "luma"},
        ]

    try:
        s, p = _overlay_fixture(tmp_path, monkeypatch, extra)
        arr = _preview_array(server, p.project_id, 10)
        assert _yellow_visible(arr)
    finally:
        reset_services()


def test_overlay_grade_keyframes_respect_clip_start_offset(tmp_path, monkeypatch):
    from vidcraft.mcp import server
    from vidcraft.preview.service import reset_services

    def extra(s, p, tmp_path):
        return [{"op": "motion_add", "clip_id": "ov", "property": "brightness",
                 "keyframes": [{"frame": 0, "value": -1.0},
                               {"frame": 10, "value": 0.0}]}]

    try:
        s, p = _overlay_fixture(tmp_path, monkeypatch, extra,
                                overlay_start=10, overlay_duration=20)
        dark = _preview_array(server, p.project_id, 10).mean()
        bright = _preview_array(server, p.project_id, 19).mean()
        assert bright > dark + 30, (dark, bright)
    finally:
        reset_services()


def test_stateless_preview_timeout_cancels_running_job(tmp_path, monkeypatch):
    import threading
    import time

    import pytest

    from vidcraft.domain.errors import DomainError
    from vidcraft.preview import service as service_mod
    from vidcraft.preview.contracts import PreviewContext
    from vidcraft.preview.service import PreviewService

    s = _settings(tmp_path)
    p = create_project(s, "Timeout cancel")
    started = threading.Event()
    cancelled = threading.Event()

    def slow(*args, **kwargs):
        cancel = kwargs.get("cancel")
        started.set()
        deadline = time.time() + 5.0
        while time.time() < deadline:
            if cancel is not None and cancel():
                cancelled.set()
                raise RuntimeError("cancelled")
            time.sleep(0.01)

    monkeypatch.setattr(service_mod, "render_project_frame", slow)
    svc = PreviewService(s)
    try:
        with pytest.raises(DomainError) as excinfo:
            svc.frame(p, {}, {}, 0, quality="standard",
                      context=PreviewContext(timeout_ms=150))
        assert excinfo.value.payload["code"] == "POLICY"
        assert started.wait(2.0)
        assert cancelled.wait(2.0)
        deadline = time.time() + 3.0
        while time.time() < deadline:
            if svc.scheduler.stats()["running"] is None:
                break
            time.sleep(0.02)
        assert svc.scheduler.stats()["running"] is None
    finally:
        svc.close()


def test_v2_direct_overlay_window_end_is_exclusive(tmp_path, monkeypatch):
    import shutil

    import numpy as np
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
    p = create_project(s, "Overlay end", profile="short_vertical")
    p.canvas.width, p.canvas.height = 192, 108
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    media = tmp_path / "media"
    media.mkdir()
    import subprocess

    for i, color in enumerate(("red", "blue")):
        subprocess.run([
            "ffmpeg", "-y", "-v", "error", "-f", "lavfi",
            "-i", f"color=c={color}:s=192x108:r=30:d=2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            str(media / f"v{i}.mp4"),
        ], check=True)
    Image.new("RGBA", (48, 27), (250, 200, 40, 255)).save(media / "ov.png")
    v = [ingest_local(s, p.project_id, media / f"v{i}.mp4")["asset_id"]
         for i in range(2)]
    ov = ingest_local(s, p.project_id, media / "ov.png")["asset_id"]
    res = timeline_patch_impl(s, TrustStore(tmp_path / "trust.json"), PatchIn(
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
        ]))
    assert res["ok"], res
    reset_services()
    try:
        from pathlib import Path

        env = server.preview(PreviewIn(project_id=p.project_id, frame=40,
                                       quality="standard", timeout_ms=120000))
        assert env["ok"], env
        assert env["data"]["render_backend"] == "v2-slice"
        arr = np.asarray(Image.open(Path(env["data"]["path"])).convert("RGB"))
        yellow = (arr[..., 0] > 200) & (arr[..., 1] > 150) & (arr[..., 2] < 120)
        assert int(yellow.sum()) == 0
    finally:
        reset_services()

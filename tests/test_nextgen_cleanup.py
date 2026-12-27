"""Regression tests for nextgen cleanup and measured fast paths."""
from __future__ import annotations

import io
import os

from PIL import Image

from vidcraft.codevideo.trust import TrustStore
from vidcraft.mcp.session import SessionManager
from vidcraft.mcp.simple_tools import SimpleToolsService
from vidcraft.media import probe as probe_mod
from vidcraft.preview.cache import PreviewFrameCache
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project


def _png(color=(40, 120, 210)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (32, 18), color).save(buf, format="PNG")
    return buf.getvalue()


def test_simple_caption_update_can_restore_default_style_lang_and_clear_font(tmp_path):
    settings = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))
    trust = TrustStore(tmp_path / "trust.json")
    svc = SimpleToolsService(
        get_settings=lambda: settings, get_trust_store=lambda: trust,
        session_manager=SessionManager(),
    )
    created = svc.video_project(action="create", name="Caption Reset")
    assert created["ok"]
    sid = created["session_id"]
    added = svc.video_caption(
        session_id=sid, action="add", text="Xin chào", start_sec=0.0,
        duration_sec=1.0, style="caption.lower_third", lang="vi",
        font_family="DejaVu Sans",
    )
    assert added["ok"], added
    clip_id = added["data"]["created_clip_ids"][0]
    project_id = created["project_id"]
    clip = load_project(settings, project_id).find_clip(clip_id)[1]
    assert clip.style_id == "caption.lower_third"
    assert clip.lang == "vi" and clip.font_family == "DejaVu Sans"

    # Omitting style/lang/font keeps existing values.
    untouched = svc.video_caption(session_id=sid, action="update", clip_id=clip_id, text="Xin chào lần nữa")
    assert untouched["ok"], untouched
    clip = load_project(settings, project_id).find_clip(clip_id)[1]
    assert clip.style_id == "caption.lower_third" and clip.lang == "vi"
    assert clip.font_family == "DejaVu Sans"

    # Passing the historical defaults explicitly must actually apply them.
    reset = svc.video_caption(
        session_id=sid, action="update", clip_id=clip_id,
        style="caption.punchy_vi", lang="en", font_family="",
    )
    assert reset["ok"], reset
    clip = load_project(settings, project_id).find_clip(clip_id)[1]
    assert clip.style_id == "caption.punchy_vi"
    assert clip.lang == "en"
    assert clip.font_family == ""


def test_simple_project_create_forwards_brand_kit(tmp_path):
    settings = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))
    svc = SimpleToolsService(
        get_settings=lambda: settings,
        get_trust_store=lambda: TrustStore(tmp_path / "trust.json"),
        session_manager=SessionManager(),
    )
    result = svc.video_project(
        action="create", name="Branded", brand_kit={"name": "Acme", "colors": {"primary": "#112233"}},
    )
    assert result["ok"], result
    project = load_project(settings, result["project_id"])
    assert project.brand_kit.get("name") == "Acme"
    assert project.brand_kit["colors"]["primary"]["hex"].lower() == "#112233"


def test_preview_memory_hit_skips_disk_and_sidecar(tmp_path, monkeypatch):
    cache = PreviewFrameCache(settings=None, root=tmp_path / "frames")  # type: ignore[arg-type]
    png = _png()
    cache.put("k", png, project_id="p", revision=1, frame_index=0,
              quality="full", render_backend="v2-slice", content_signature="sig")
    # A memory hit must not read the sidecar or re-decode the PNG.
    monkeypatch.setattr(cache, "_read_meta", lambda _key: (_ for _ in ()).throw(AssertionError("disk read")))
    monkeypatch.setattr(cache, "_entry_matches", lambda *a, **k: (_ for _ in ()).throw(AssertionError("revalidate")))
    hit = cache.get("k", expected_signature="sig", project_id="p", expected_quality="full")
    assert hit is not None and cache.read_png("k") == png
    # A different signature still misses (disk validation path) instead of
    # returning the in-memory entry under the wrong identity.
    monkeypatch.undo()
    assert cache.get("k", expected_signature="other") is None


def test_probe_cache_is_keyed_by_file_identity(tmp_path, monkeypatch):
    import subprocess

    import pytest

    settings = Settings()
    video = tmp_path / "small.mp4"
    proc = subprocess.run([
        settings.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi",
        "-i", "color=c=red:size=64x36:rate=30:duration=0.5",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video),
    ], capture_output=True, text=True, timeout=60, shell=False)
    assert proc.returncode == 0, proc.stderr
    probe_mod.clear_probe_cache()
    first = probe_mod.probe(settings, video)

    def _must_not_spawn(*args, **kwargs):
        raise AssertionError("ffprobe spawned for an unchanged file")

    monkeypatch.setattr(probe_mod.subprocess, "run", _must_not_spawn)
    assert probe_mod.probe(settings, video) == first  # cache hit, no subprocess
    stat = video.stat()
    os.utime(video, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
    with pytest.raises(AssertionError):
        probe_mod.probe(settings, video)  # file identity changed -> cache miss
    probe_mod.clear_probe_cache()

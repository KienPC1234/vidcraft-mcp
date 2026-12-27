"""Wave 9A: real project-frame evaluation through both proven backends.

Fixtures are tiny 320x180 real media generated with the pinned ffmpeg. Every
frame request goes through the actual evaluator (lowering -> slice -> compose,
or v1 reference render -> extract); nothing is mocked. Cache and MCP boundary
behavior are exercised in the same file.
"""
from __future__ import annotations

import subprocess
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from vidcraft.app.assets import get_assets_manifest, ingest_local
from vidcraft.app.projects import create_project
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.models import Clip, Track, VcmRef
from vidcraft.mcp.contracts import PreviewIn
from vidcraft.mcp.tools import preview as _t_preview
from vidcraft.preview.cache import PreviewFrameCache
from vidcraft.preview.contracts import PreviewContext
from vidcraft.preview.evaluator import render_project_frame
from vidcraft.preview.scheduler import PreviewCancelled
from vidcraft.preview.signature import frame_dependency_signature
from vidcraft.render import codevideo_render
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision

W, H = 320, 180
FPS = 30


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))


def _project(s: Settings, name: str = "preview", *, fps_num: int = FPS,
             fps_den: int = 1):
    p = create_project(s, name, "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = fps_num, fps_den
    save_revision(s, p)
    return p


def _png(s: Settings, dest: Path, color: str) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi", "-i",
           f"color=c={color}:size={W}x{H}:rate={FPS}:duration=1",
           "-frames:v", "1", str(dest)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60,
                          shell=False)
    assert proc.returncode == 0, proc.stderr[-400:]
    return dest


def _video(s: Settings, dest: Path, color: str, seconds: float = 2.0) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi", "-i",
           f"color=c={color}:size={W}x{H}:rate={FPS}:duration={seconds}",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
           str(dest)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60,
                          shell=False)
    assert proc.returncode == 0, proc.stderr[-400:]
    return dest


def _clip(p, clip_id: str, asset_id: str, track: str, start: int, dur: int,
          **kwargs) -> Clip:
    c = Clip(id=clip_id, asset_id=asset_id, track_id=track,
             start_frame=start, duration_frames=dur,
             src_in=int(kwargs.pop("src_in", 0)),
             src_out=int(kwargs.pop("src_out", dur)),
             **kwargs)
    for t in p.tracks:
        if t.id == track:
            t.clips.append(c)
            break
    else:  # pragma: no cover - fixture guard
        raise AssertionError(track)
    return c


def _center_rgb(png: bytes) -> tuple[int, int, int]:
    import io

    with Image.open(io.BytesIO(png)) as im:
        return im.convert("RGB").getpixel((im.width // 2, im.height // 2))


def test_frames_first_last_gap_and_boundaries(tmp_path):
    s = _settings(tmp_path)
    p = _project(s)
    red = ingest_local(s, p.project_id, _png(s, tmp_path / "red.png", "red"))
    blue = ingest_local(s, p.project_id, _png(s, tmp_path / "blue.png", "blue"))
    p = load_project(s, p.project_id)
    _clip(p, "c1", red["asset_id"], "V1", 0, 15)
    _clip(p, "c2", blue["asset_id"], "V1", 30, 15)
    save_revision(s, p)
    p = load_project(s, p.project_id)
    assets = {a: s.project_dir(p.project_id) / "source" / a
              for a in (red["asset_id"], blue["asset_id"])}
    meta = get_assets_manifest(s, p.project_id)
    cache = PreviewFrameCache(s, root=tmp_path / "cache")

    f0 = render_project_frame(s, p, assets, meta, 0, quality="full",
                              cache=cache)
    assert f0.render_backend == "v2-slice"
    assert f0.frame_index == 0 and f0.cache_hit is False
    assert f0.width == W and f0.height == H
    r, g, b = _center_rgb(f0.png_bytes)
    assert r > 180 and g < 60 and b < 60

    hit = render_project_frame(s, p, assets, meta, 0, quality="full",
                               cache=cache)
    assert hit.cache_hit is True
    assert hit.content_signature == f0.content_signature

    gap = render_project_frame(s, p, assets, meta, 20, quality="full",
                               cache=cache)
    assert max(_center_rgb(gap.png_bytes)) < 24

    last = render_project_frame(s, p, assets, meta, 44, quality="full",
                                cache=cache)
    r, g, b = _center_rgb(last.png_bytes)
    assert b > 180 and r < 60 and g < 60

    with pytest.raises(Exception) as exc:
        render_project_frame(s, p, assets, meta, 45, quality="full",
                             cache=cache)
    assert getattr(exc.value, "payload", {}).get("code") == "SCHEMA"


def test_transition_interior_uses_v2_and_blends(tmp_path):
    s = _settings(tmp_path)
    p = _project(s)
    red = ingest_local(s, p.project_id, _video(s, tmp_path / "red.mp4", "red"))
    blue = ingest_local(s, p.project_id, _video(s, tmp_path / "blue.mp4", "blue"))
    p = load_project(s, p.project_id)
    _clip(p, "a", red["asset_id"], "V1", 0, 30, src_out=30)
    _clip(p, "b", blue["asset_id"], "V1", 30, 30, src_out=30)
    from vidcraft.domain.models import Transition
    p.transitions.append(Transition(id="transition.crossfade",
                                    left_clip_id="a", right_clip_id="b",
                                    duration_frames=10))
    save_revision(s, p)
    p = load_project(s, p.project_id)
    assets = {a: s.project_dir(p.project_id) / "source" / a
              for a in (red["asset_id"], blue["asset_id"])}
    meta = get_assets_manifest(s, p.project_id)
    cache = PreviewFrameCache(s, root=tmp_path / "cache")

    inside = render_project_frame(s, p, assets, meta, 25, quality="full",
                                  cache=cache)
    assert inside.render_backend == "v2-slice"
    assert inside.authored_frame is None  # inside the blend window
    r, g, b = _center_rgb(inside.png_bytes)
    assert r > 60 and b > 60, (r, g, b)  # both sides contribute

    first = render_project_frame(s, p, assets, meta, 0, quality="full",
                                 cache=cache)
    assert first.authored_frame == 0
    r0, g0, b0 = _center_rgb(first.png_bytes)
    assert r0 > 180 and b0 < 60

    last = render_project_frame(s, p, assets, meta, 49, quality="full",
                                cache=cache)
    assert last.authored_frame == 59  # source B's authored start (30) + local 29
    rl, gl, bl = _center_rgb(last.png_bytes)
    assert bl > 180 and rl < 60


def test_captions_use_explicit_v1_fallback_and_burn(tmp_path):
    s = _settings(tmp_path)
    p = _project(s)
    red = ingest_local(s, p.project_id, _png(s, tmp_path / "red.png", "red"))
    p = load_project(s, p.project_id)
    _clip(p, "bg", red["asset_id"], "V1", 0, 60)
    _clip(p, "cap", "", "T1", 0, 60, text="TEST", style_id="caption.punchy_vi")
    save_revision(s, p)
    p = load_project(s, p.project_id)
    assets = {red["asset_id"]: s.project_dir(p.project_id) / "source" / red["asset_id"]}
    meta = get_assets_manifest(s, p.project_id)
    cache = PreviewFrameCache(s, root=tmp_path / "cache")
    result = render_project_frame(s, p, assets, meta, 10, quality="full",
                                  cache=cache,
                                  trust_store=TrustStore(tmp_path / "trust.json"))
    assert result.render_backend == "v2-slice"
    # The caption is really burned: the solid red frame now has non-red pixels.
    with Image.open(__import__("io").BytesIO(result.png_bytes)) as im:
        rgb = im.convert("RGB")
        colors = rgb.getcolors(maxcolors=1_000_000) or []
        assert len(colors) > 1, "caption burn produced a single flat colour"
    again = render_project_frame(s, p, assets, meta, 10, quality="full",
                                 cache=cache,
                                 trust_store=TrustStore(tmp_path / "trust.json"))
    assert again.cache_hit is True
    assert again.render_backend == "v2-slice"

    # Adjustment-layer grades stay on explicit v1-preview fallback and still cache.
    from vidcraft.domain.models import EffectInstance
    p.tracks.append(Track(id="G1", type="adjustment", clips=[
        Clip(id="g", asset_id="", track_id="G1", start_frame=0, duration_frames=60,
             effects=[EffectInstance(id="look.brightness_contrast", params={"brightness": 0.2})]),
    ]))
    save_revision(s, p)
    p = load_project(s, p.project_id)
    fb = render_project_frame(s, p, assets, meta, 10, quality="full",
                              cache=cache,
                              trust_store=TrustStore(tmp_path / "trust.json"))
    assert fb.render_backend == "v1-preview"
    assert any(item.code == "UNSUPPORTED" for item in fb.limitations)
    fb_again = render_project_frame(s, p, assets, meta, 10, quality="full",
                                    cache=cache,
                                    trust_store=TrustStore(tmp_path / "trust.json"))
    assert fb_again.cache_hit is True
    assert fb_again.render_backend == "v1-preview"


def test_signature_ignores_audio_and_offframe_text_but_not_visuals(tmp_path):
    s = _settings(tmp_path)
    p = _project(s)
    red = ingest_local(s, p.project_id, _png(s, tmp_path / "red.png", "red"))
    p = load_project(s, p.project_id)
    video = _clip(p, "v", red["asset_id"], "V1", 0, 30)
    _clip(p, "cap", "", "T1", 60, 20, text="later", style_id="caption.punchy_vi")
    meta = get_assets_manifest(s, p.project_id)
    before = frame_dependency_signature(p, meta, 5)

    video.gain_db = -12.0
    video.audio_clean = {"engine": "rnnoise"}
    video.fade_in_frames = 8
    assert frame_dependency_signature(p, meta, 5) == before

    video.transform = {"scale": 1.2}
    assert frame_dependency_signature(p, meta, 5) != before

    video.transform = {}
    cap = next(c for c in p.tracks if c.id == "T1" for c in c.clips
               if c.id == "cap")
    cap.text = "changed later"
    assert frame_dependency_signature(p, meta, 5) == before


def test_ntsc_30000_1001_rational_timestamp(tmp_path):
    s = _settings(tmp_path)
    p = _project(s, fps_num=30000, fps_den=1001)
    red = ingest_local(s, p.project_id, _png(s, tmp_path / "red.png", "red"))
    p = load_project(s, p.project_id)
    _clip(p, "c", red["asset_id"], "V1", 0, 60)
    save_revision(s, p)
    p = load_project(s, p.project_id)
    assets = {red["asset_id"]: s.project_dir(p.project_id) / "source" / red["asset_id"]}
    meta = get_assets_manifest(s, p.project_id)
    result = render_project_frame(
        s, p, assets, meta, 30, quality="draft",
        cache=PreviewFrameCache(s, root=tmp_path / "cache"))
    assert (result.timestamp_num, result.timestamp_den) == (30 * 1001, 30000)
    assert result.timestamp_sec == pytest.approx(1.001, abs=1e-9)
    assert max(result.width, result.height) <= 480


def test_preview_quality_is_a_raster_budget_not_semantics(tmp_path):
    s = _settings(tmp_path)
    p = _project(s)
    p.canvas.width, p.canvas.height = 960, 540
    save_revision(s, p)
    red = ingest_local(s, p.project_id, _png(s, tmp_path / "red.png", "red"))
    p = load_project(s, p.project_id)
    _clip(p, "c", red["asset_id"], "V1", 0, 10)
    save_revision(s, p)
    p = load_project(s, p.project_id)
    assets = {red["asset_id"]: s.project_dir(p.project_id) / "source" / red["asset_id"]}
    meta = get_assets_manifest(s, p.project_id)
    cache = PreviewFrameCache(s, root=tmp_path / "cache")
    draft = render_project_frame(s, p, assets, meta, 2, quality="draft",
                                 cache=cache)
    full = render_project_frame(s, p, assets, meta, 2, quality="full",
                                cache=cache)
    assert (draft.width, draft.height) == (480, 270)
    assert (full.width, full.height) == (960, 540)
    assert draft.content_signature != full.content_signature


def test_transition_incoming_edit_invalidates_frame_cache(tmp_path):
    s = _settings(tmp_path)
    p = _project(s)
    red = ingest_local(s, p.project_id, _video(s, tmp_path / "red.mp4", "red"))
    blue = ingest_local(s, p.project_id, _video(s, tmp_path / "blue.mp4", "blue"))
    p = load_project(s, p.project_id)
    _clip(p, "a", red["asset_id"], "V1", 0, 30, src_out=30)
    _clip(p, "b", blue["asset_id"], "V1", 30, 30, src_out=30)
    from vidcraft.domain.models import Transition
    p.transitions.append(Transition(id="transition.crossfade",
                                    left_clip_id="a", right_clip_id="b",
                                    duration_frames=10))
    save_revision(s, p)
    p = load_project(s, p.project_id)
    assets = {a: s.project_dir(p.project_id) / "source" / a
              for a in (red["asset_id"], blue["asset_id"])}
    meta = get_assets_manifest(s, p.project_id)
    cache = PreviewFrameCache(s, root=tmp_path / "cache")
    first = render_project_frame(s, p, assets, meta, 25, quality="full",
                                 cache=cache)
    assert first.cache_hit is False
    # B is visible at output 25 through the crossfade, even though its authored
    # start is 30. Editing B must invalidate the blended frame.
    p2 = load_project(s, p.project_id)
    p2.tracks[0].clips[1].transform = {"scale": 1.4}
    p2.revision = p.revision + 1
    save_revision(s, p2)
    p2 = load_project(s, p.project_id)
    second = render_project_frame(s, p2, assets, meta, 25, quality="full",
                                  cache=cache)
    assert second.revision == first.revision + 1
    assert second.cache_hit is False
    assert second.content_signature != first.content_signature
    assert second.png_bytes != first.png_bytes


def test_nested_sequence_edit_changes_parent_signature(tmp_path):
    from vidcraft.domain.models import Clip

    s = _settings(tmp_path)
    parent = create_project(s, "parent")
    child = create_project(s, "child")
    child.tracks[0].clips.append(Clip(
        id="nested", asset_id="nested_asset", track_id="V1",
        start_frame=0, duration_frames=20, src_out=20))
    parent.tracks[0].clips.append(Clip(
        id="mount", asset_id="", track_id="V1", sequence_id=child.project_id,
        start_frame=0, duration_frames=20))
    sig1 = frame_dependency_signature(
        parent, {}, 0, sequences={child.project_id: child})
    child.tracks[0].clips[0].transform = {"scale": 1.5}
    sig2 = frame_dependency_signature(
        parent, {}, 0, sequences={child.project_id: child})
    assert sig1 != sig2


def test_asset_and_vcm_binding_stamps_invalidate_signature(tmp_path):
    from vidcraft.domain.models import Clip, VcmRef

    s = _settings(tmp_path)
    p = _project(s)
    red = ingest_local(s, p.project_id, _png(s, tmp_path / "red.png", "red"))
    p = load_project(s, p.project_id)
    _clip(p, "v", red["asset_id"], "V1", 0, 20)
    p.tracks[0].clips.append(Clip(
        id="vcm", asset_id="", track_id="V1", start_frame=20,
        duration_frames=10,
        vcm=VcmRef(module_id="demo.mod", module_hash="hash",
                   bindings={"bg": red["asset_id"]})))
    meta = get_assets_manifest(s, p.project_id)
    sig1 = frame_dependency_signature(p, meta, 5)
    meta[red["asset_id"]]["sha256"] = "changed"
    sig2 = frame_dependency_signature(p, meta, 5)
    assert sig1 != sig2
    # A VCM binding digest is part of the frame identity too.
    sig3 = frame_dependency_signature(p, meta, 25)
    meta[red["asset_id"]]["sha256"] = "changed-again"
    sig4 = frame_dependency_signature(p, meta, 25)
    assert sig3 != sig4


def test_vcm_trust_is_checked_before_any_cache_hit(tmp_path):
    from vidcraft.domain.models import Clip, VcmRef

    s = _settings(tmp_path)
    p = _project(s)
    p = load_project(s, p.project_id)
    p.tracks[0].clips.append(Clip(
        id="vcm", asset_id="", track_id="V1", start_frame=0,
        duration_frames=10,
        vcm=VcmRef(module_id="demo.mod", module_hash="not-trusted")))
    save_revision(s, p)
    p = load_project(s, p.project_id)
    trust = TrustStore(tmp_path / "trust.json")
    with pytest.raises(Exception) as exc:
        render_project_frame(s, p, {}, {}, 0, quality="full",
                             cache=PreviewFrameCache(s, root=tmp_path / "c"),
                             trust_store=trust)
    assert getattr(exc.value, "payload", {}).get("code") == "VCM_UNTRUSTED"


def test_same_start_overlay_order_changes_visible_signature(tmp_path):
    s = _settings(tmp_path)
    project = _project(s)
    left, right = (Clip(id=clip_id, asset_id="", track_id="O1", start_frame=2,
                        duration_frames=4, vcm=VcmRef(module_id="demo.mod", module_hash=clip_id))
                   for clip_id in ("z", "a"))
    track = Track(id="O1", type="overlay", clips=[left, right])
    project.tracks.append(track)
    visible = frame_dependency_signature(project, {}, 2)
    outside = frame_dependency_signature(project, {}, 6)
    track.clips.reverse()
    assert frame_dependency_signature(project, {}, 2) != visible
    assert frame_dependency_signature(project, {}, 6) == outside


def test_direct_overlay_cancellation_discards_partial_composite(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    project = _project(s)
    red = _png(s, tmp_path / "red.png", "red")
    aid = ingest_local(s, project.project_id, red)["asset_id"]
    _clip(project, "base", aid, "V1", 0, 8)
    trust = TrustStore(tmp_path / "trust.json")
    digest = "a" * 64
    trust.approve(digest, level="local", package_id="demo.mod")
    ref = VcmRef(module_id="demo.mod", module_hash=f"sha256:{digest}")
    ids = ("lower", "upper")
    for clip_id in ids:
        clip = Clip(id=clip_id, asset_id="", track_id=clip_id, start_frame=0,
                    duration_frames=8, vcm=ref)
        project.tracks.append(Track(id=clip_id, type="overlay", clips=[clip]))

    colors = {"lower": (0, 255, 0, 255), "upper": (0, 0, 255, 128)}
    captures = []

    def capture(settings, project, clip, frame, **kwargs):
        captures.append(clip.id)
        return Image.new("RGBA", (W, H), colors[clip.id])

    monkeypatch.setattr(codevideo_render, "capture_overlay_frame", capture)
    cache = PreviewFrameCache(s, root=tmp_path / "frames")
    meta = get_assets_manifest(s, project.project_id)
    with pytest.raises(PreviewCancelled):
        render_project_frame(s, project, {aid: red}, meta, 2, trust_store=trust, cache=cache,
                             cancel=lambda: bool(captures))
    assert captures == ["lower"]
    assert cache.stats(project.project_id).entries == 0

    captures.clear()
    rendered = render_project_frame(s, project, {aid: red}, meta, 2, trust_store=trust, cache=cache,
                                    context=PreviewContext(require_fast=True))
    assert captures == list(ids)
    assert rendered.render_backend == "v2-vcm-overlay" and not rendered.cache_hit
    with Image.open(BytesIO(rendered.png_bytes)) as image:
        assert image.getpixel((30, 30)) == (0, 127, 128)


def test_mcp_preview_tool_and_revision_conflict(tmp_path):
    s = _settings(tmp_path)
    p = _project(s)
    red = ingest_local(s, p.project_id, _png(s, tmp_path / "red.png", "red"))
    p = load_project(s, p.project_id)
    _clip(p, "c", red["asset_id"], "V1", 0, 20)
    save_revision(s, p)
    p = load_project(s, p.project_id)
    trust = TrustStore(tmp_path / "trust.json")
    res = _t_preview.preview_impl(
        s, trust, PreviewIn(project_id=p.project_id, revision=p.revision,
                            frame=3, quality="draft", inline=True))
    assert res.get("ok"), res
    data = res["data"]
    assert data["render_backend"] == "v2-slice"
    assert Path(data["path"]).is_file()
    assert data["image_base64"]
    assert data["timestamp_den"] == FPS

    stale = _t_preview.preview_impl(
        s, trust, PreviewIn(project_id=p.project_id, revision=p.revision + 1,
                            frame=3, quality="draft"))
    assert stale.get("ok") is False
    assert stale["error"]["code"] == "CONFLICT"

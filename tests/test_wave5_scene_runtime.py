"""W5-02: VCM scene runtime — three scenes, real browser, random access.

Scene 1: kinetic title (TitleCard driven across frames by deterministic
motion). Scene 2: animated SVG infographic (rotating deco). Scene 3:
product card with a real video slot (extracted MP4 frame). Frames render in
non-sequential order through one session; timing, source selection, layout
and determinism are asserted. ``Composition.flatten`` alone cannot satisfy
this module — every assertion here needs staged pixels.
"""
from __future__ import annotations

import io
import subprocess
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from vidcraft.codevideo import runtime
from vidcraft.codevideo.composition import Composition, Layer, Scene
from vidcraft.domain.errors import DomainError
from vidcraft.render import frames as _frames
from vidcraft.render.scene_runtime import (
    CompositionSession,
    SceneRenderContext,
    composition_cache_key,
    render_composition_frame,
)
from vidcraft.settings import Settings

pytestmark = pytest.mark.skipif(
    not runtime.probe_render()["configured"],
    reason="Playwright's managed Chromium is not configured",
)

W, H = 320, 180


def _fixture_mp4(dest: Path) -> Path:
    s = Settings()
    cmd = [s.ffmpeg_bin, "-y", "-v", "error",
           "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30:duration=4",
           "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast",
           str(dest)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                          shell=False)
    assert proc.returncode == 0, proc.stderr[-500:]
    return dest


def _png_bytes(bgr) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(bgr[:, :, ::-1], "RGB").save(buf, "PNG")
    return buf.getvalue()


def _three_scenes() -> Composition:
    return Composition(
        id="wave5-demo", width=W, height=H,
        scenes=[
            Scene(id="title", duration_frames=12, background="#101828",
                  layers=[Layer(
                      id="kicker", kind="component", ref="TitleCard",
                      start_frame=0, duration_frames=12,
                      params={"headline": "MỞ ĐẦU — ơ ư đ",
                              "subline": "kinetic title",
                              "motion": {"translate_x_px_per_frame": 4.0}})]),
            Scene(id="info", duration_frames=12, background="#0B1526",
                  layers=[Layer(
                      id="diagram", kind="component", ref="ShapeBackground",
                      start_frame=0, duration_frames=12,
                      params={"shape": "diagonal", "color_a": "#14202E",
                              "color_b": "#1E3A5F",
                              "motion": {"rotate_deg_per_frame": 6.0}}),
                      Layer(id="stat", kind="component", ref="StatCard",
                            start_frame=0, duration_frames=12,
                            params={"value": "99.9%", "label": "ON AIR"})]),
            Scene(id="product", duration_frames=12, background="#000000",
                  layers=[Layer(
                      id="clip", kind="media", ref="footage", start_frame=0,
                      duration_frames=12),
                      Layer(id="card", kind="component", ref="LowerThird",
                            start_frame=0, duration_frames=12,
                            params={"name": "SẢN PHẨM", "role": "PiP"})]),
        ])


def _rgb(result) -> Image.Image:
    return Image.open(io.BytesIO(result.frame.png)).convert("RGB")


def test_three_scenes_random_access(tmp_path):
    mp4 = _fixture_mp4(tmp_path / "fixture.mp4")
    (grab,) = _frames.grab_frames(mp4, [1.0])
    comp = _three_scenes()
    ctx = SceneRenderContext(media_frames={"footage": _png_bytes(grab)})

    with CompositionSession(comp, ctx) as session:
        assert session.total_frames == 36
        # Non-sequential order: last scene first, then title, then infographic.
        last = session.render_frame(30)
        first = session.render_frame(2)
        mid = session.render_frame(15)
        assert (last.scene_id, last.local_frame) == ("product", 6)
        assert (first.scene_id, first.local_frame) == ("title", 2)
        assert (mid.scene_id, mid.local_frame) == ("info", 3)

        a, b, c = _rgb(last), _rgb(first), _rgb(mid)
        for img in (a, b, c):
            assert np.asarray(img).sum() > 0
        # Three scenes, three distinct looks.
        assert not np.array_equal(np.asarray(a), np.asarray(b))
        assert not np.array_equal(np.asarray(b), np.asarray(c))

        # Determinism: same frame twice, byte-identical capture.
        assert session.render_frame(2).frame.png == first.frame.png

    # One-shot API agrees with the session path.
    solo = render_composition_frame(comp, 15, ctx)
    assert (solo.scene_id, solo.local_frame) == ("info", 3)
    assert solo.frame.png == mid.frame.png


def test_scene_animation_is_frame_driven(tmp_path):
    mp4 = _fixture_mp4(tmp_path / "fixture.mp4")
    (grab,) = _frames.grab_frames(mp4, [1.0])
    ctx = SceneRenderContext(media_frames={"footage": _png_bytes(grab)})
    comp = _three_scenes()
    with CompositionSession(comp, ctx) as session:
        still = session.render_frame(12)   # info scene, local 0
        moved = session.render_frame(17)   # info scene, local 5
        assert still.scene_id == moved.scene_id == "info"
        assert not np.array_equal(np.asarray(_rgb(still)),
                                  np.asarray(_rgb(moved)))


def test_video_slot_shows_real_footage(tmp_path):
    mp4 = _fixture_mp4(tmp_path / "fixture.mp4")
    early, late = _frames.grab_frames(mp4, [0.5, 3.0])
    comp = _three_scenes()
    first = render_composition_frame(
        comp, 28, SceneRenderContext(media_frames={"footage": _png_bytes(early)}))
    second = render_composition_frame(
        comp, 28, SceneRenderContext(media_frames={"footage": _png_bytes(late)}))
    assert first.frame.png != second.frame.png  # slot content is real


def test_scene_cache_and_invalidation(tmp_path):
    mp4 = _fixture_mp4(tmp_path / "fixture.mp4")
    (grab,) = _frames.grab_frames(mp4, [1.0])
    ctx = SceneRenderContext(cache_dir=tmp_path / "cache",
                             media_frames={"footage": _png_bytes(grab)})
    comp = _three_scenes()
    with CompositionSession(comp, ctx) as session:
        key = session.cache_key
        assert key == composition_cache_key(comp, ctx)
        before = session.render_frame(2).frame.png
        assert (tmp_path / "cache" / key / "frame_000002.png").is_file()
    # Cache hit on a fresh session: byte-identical without re-rendering.
    with CompositionSession(comp, ctx) as session2:
        assert session2.render_frame(2).frame.png == before
    # Parameter change invalidates (different key, no stale reuse).
    changed = _three_scenes()
    changed.scenes[0].layers[0].params = {
        "headline": "TIÊU ĐỀ KHÁC", "subline": "changed"}
    assert composition_cache_key(changed, ctx) != key


def test_out_of_range_and_stateful_rejected():
    comp = _three_scenes()
    ctx = SceneRenderContext()
    with pytest.raises(DomainError) as exc:
        render_composition_frame(comp, 36, ctx)
    assert exc.value.payload["code"] == "SCHEMA"
    bad = _three_scenes()
    bad.stateful = True
    with pytest.raises(DomainError) as exc2:
        render_composition_frame(bad, 0, ctx)
    assert exc2.value.payload["code"] == "UNSUPPORTED"


def test_precomp_windows_media_and_cues_seek_independently(tmp_path):
    def media(ref, color):
        buf = io.BytesIO()
        Image.new("RGB", (2, 2), color).save(buf, "PNG")
        return ref, buf.getvalue()

    inner = Composition(id="inner", scenes=[
        Scene(id="blue", duration_frames=2, layers=[
            Layer(id="reuse", ref="blue", start_frame=0, duration_frames=2),
            Layer(id="cue", kind="audio_cue", ref="music", start_frame=1, duration_frames=1),
        ]),
        Scene(id="green", duration_frames=2, layers=[
            Layer(id="reuse", ref="green", start_frame=0, duration_frames=2),
        ]),
    ])
    outer = Composition(id="outer", width=64, height=64, scenes=[
        Scene(id="root", duration_frames=7, background="#ffffff", layers=[
            Layer(id="nested", kind="precomp", ref="inner", start_frame=2, duration_frames=4),
        ]),
    ])
    ctx = SceneRenderContext(library={"inner": inner}, cache_dir=tmp_path,
                             media_frames=dict([media("blue", "blue"), media("green", "lime")]))
    with CompositionSession(outer, ctx) as session:
        work = session._work
        expected = [(5, (0, 255, 0), []), (1, (255, 255, 255), []),
                    (3, (0, 0, 255), ["music"]), (2, (0, 0, 255), []),
                    (6, (255, 255, 255), [])]
        for frame, rgb, cues in expected:
            result = session.render_frame(frame)
            assert _rgb(result).getpixel((32, 32)) == rgb
            assert result.audio_cues == cues
        cached = tmp_path / session.cache_key / "frame_000005.png"
    assert not work.exists()
    with CompositionSession(outer, ctx) as warm:
        assert _rgb(warm.render_frame(5)).getpixel((32, 32)) == (0, 255, 0)
        assert warm._executor is None
        cached.write_bytes(b"corrupt png")
        assert _rgb(warm.render_frame(5)).getpixel((32, 32)) == (0, 255, 0)
        assert warm._executor is not None

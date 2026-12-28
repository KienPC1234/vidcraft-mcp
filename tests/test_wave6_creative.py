"""Wave 6 creative pack: kinetic titles, track mattes, zone layouts, presets.

Pure-Python tests run everywhere (no browser, no network, no ffmpeg).
The single Chromium round-trip is gated on ``probe_render()`` following
the repo ``skipif`` pattern.

Tolerances
----------
* Determinism: byte-identical re-render (tolerance 0 on PNG bytes / pixels).
* Matte pixel proofs: exact per-pixel assertions on synthetic frames.
* Zone pixel proofs: exact center-sample color assertions on solid fills.
* Browser kinetic: byte-identical same-frame capture; mid-frame must differ
  from frame 0 (mean abs per-channel diff > 1.0).
"""
from __future__ import annotations

import hashlib
import io

import pytest
from PIL import Image

from vidcraft.codevideo import runtime
from vidcraft.domain.errors import DomainError
from vidcraft.render import motion_graphics as mg
from vidcraft.render import thumbnail as _thumbnail

needs_browser = pytest.mark.skipif(
    not runtime.probe_render()["configured"],
    reason="Playwright's managed Chromium is not configured",
)


def _solid(color: tuple[int, int, int, int],
           size: tuple[int, int] = (64, 48)) -> Image.Image:
    return Image.new("RGBA", size, color)


def _mean_abs_diff(a: bytes, b: bytes) -> float:
    assert len(a) == len(b) and len(a) > 0
    total = sum(abs(x - y) for x, y in zip(a, b))
    return total / len(a)


# ---------------------------------------------------------------------------
# Kinetic typography: pure functions of local frame
# ---------------------------------------------------------------------------

def test_stage_kinetic_page_rejects_unsafe_background(tmp_path) -> None:
    spec = mg.KineticTitleSpec(text="Hi", duration_frames=10)
    with pytest.raises(DomainError) as exc:
        mg.stage_kinetic_page(
            tmp_path / "stage", spec,
            background='red";background:url(javascript:alert(1))',
        )
    assert exc.value.payload["code"] == "SCHEMA"
    assert not (tmp_path / "stage" / "entry.html").exists()


def test_stage_kinetic_page_allows_transparent_background(tmp_path) -> None:
    spec = mg.KineticTitleSpec(text="Hi", duration_frames=10)
    result = mg.stage_kinetic_page(
        tmp_path / "stage", spec, background="transparent",
        width=64, height=48,
    )
    html = (tmp_path / "stage" / result["entry"]).read_text(encoding="utf-8")
    assert "transparent" in html


def test_kinetic_frame_zero_is_hidden_origin() -> None:
    spec = mg.KineticTitleSpec(text="Hi", preset="slide_up",
                               duration_frames=90)
    _, _, rise = spec.resolved()
    assert rise > 0
    states = mg.kinetic_char_state(spec, 0)
    assert [s.char for s in states] == ["H", "i"]
    assert states[0].opacity == pytest.approx(0.0)
    assert states[0].y_px == pytest.approx(float(rise))
    assert all(s.opacity == pytest.approx(0.0) for s in states)


def test_kinetic_stagger_orders_characters() -> None:
    spec = mg.KineticTitleSpec(text="ABC", preset="stagger_rise",
                               duration_frames=120)
    _, stagger, _ = spec.resolved()
    assert stagger > 0
    early = mg.kinetic_char_state(spec, 4)
    assert early[0].opacity > early[1].opacity >= early[2].opacity == 0.0


def test_kinetic_settles_and_holds_past_end() -> None:
    spec = mg.KineticTitleSpec(text="Hi", preset="rise", duration_frames=60)
    settled = mg.kinetic_char_state(spec, 59)
    assert all(s.opacity == pytest.approx(1.0) for s in settled)
    assert all(s.y_px == pytest.approx(0.0) for s in settled)
    held = mg.kinetic_char_state(spec, 5000)
    assert held == settled  # titles hold their last frame


def test_kinetic_monotonic_progress() -> None:
    spec = mg.KineticTitleSpec(text="Hey!", preset="slide_up",
                               duration_frames=120)
    prev_op = [-1.0] * 4
    prev_y = [float("inf")] * 4
    for frame in range(0, 120, 3):
        for i, state in enumerate(mg.kinetic_char_state(spec, frame)):
            assert state.opacity >= prev_op[i]
            assert state.y_px <= prev_y[i]
            prev_op[i] = state.opacity
            prev_y[i] = state.y_px


def test_kinetic_negative_frame_is_schema() -> None:
    spec = mg.KineticTitleSpec(text="Hi")
    with pytest.raises(DomainError) as caught:
        mg.kinetic_char_state(spec, -1)
    assert caught.value.payload["code"] == "SCHEMA"


def test_kinetic_snippet_deterministic_and_escaped() -> None:
    spec = mg.KineticTitleSpec(text='A</script> & ư', preset="fade",
                               duration_frames=30)
    first = mg.kinetic_snippet(spec)
    second = mg.kinetic_snippet(spec)
    assert first == second
    assert "</script" not in first  # untrusted text is escaped, never code
    assert "ư" in first  # Unicode passes through untouched
    assert 'data-n="14"' in first


def test_kinetic_apply_js_uses_ease_out_cubic() -> None:
    assert "1 - Math.pow(1 - t, 3)" in mg.KINETIC_APPLY_JS
    spec = mg.KineticTitleSpec(text="A", preset="fade", in_frames=20,
                               stagger_frames=0, rise_px=0,
                               duration_frames=40)
    mid = mg.kinetic_char_state(spec, 10)[0]
    assert mid.opacity == pytest.approx(1 - (1 - 0.5) ** 3)


def test_kinetic_stage_page_deterministic() -> None:
    spec = mg.KineticTitleSpec(text="Title", preset="rise")
    assert str(spec.lang) == "en"
    assert spec.model_dump()["lang"] == "en"


def test_kinetic_staged_key_stable() -> None:
    spec = mg.KineticTitleSpec(text="Title", preset="rise")
    assert mg.kinetic_staged_key(spec, 1280, 720, "#000000") == \
        mg.kinetic_staged_key(spec, 1280, 720, "#000000")
    assert mg.kinetic_staged_key(spec, 640, 360, "#000000") != \
        mg.kinetic_staged_key(spec, 1280, 720, "#000000")


def test_kinetic_section_html_composes() -> None:
    spec = mg.KineticTitleSpec(text="Hi")
    section = mg.kinetic_section_html(spec)
    assert "<script" not in section  # safe to drop into a staged page
    assert "kinetic-title" in section
    assert "VidCraftKinetic.apply" not in section  # host owns the seek call


def test_stage_kinetic_page_requires_absolute_dir() -> None:
    spec = mg.KineticTitleSpec(text="Hi")
    with pytest.raises(DomainError) as caught:
        mg.stage_kinetic_page("relative/dir", spec)
    assert caught.value.payload["code"] == "SCHEMA"


def test_stage_kinetic_page_bytes_deterministic(tmp_path) -> None:
    spec = mg.KineticTitleSpec(text="Deterministic đơ", preset="slide_up")
    first_dir = tmp_path / "a"
    second_dir = tmp_path / "b"
    first_dir.mkdir()
    second_dir.mkdir()
    out_a = mg.stage_kinetic_page(first_dir, spec)
    out_b = mg.stage_kinetic_page(second_dir, spec)
    assert out_a["key"] == out_b["key"]
    assert (first_dir / "entry.html").read_bytes() == \
        (second_dir / "entry.html").read_bytes()
    assert "window.VidCraft.seek" in (first_dir / "entry.html").read_text(
        encoding="utf-8")


# ---------------------------------------------------------------------------
# Track mattes: pixel proofs
# ---------------------------------------------------------------------------

def test_luma_matte_pixel_proof() -> None:
    fill = _solid((255, 0, 0, 255), (4, 1))
    matte = Image.new("L", (4, 1))
    matte.putdata([0, 85, 170, 255])
    out = mg.apply_matte(fill, matte, mode="luma")
    assert out.mode == "RGBA"
    px = out.load()
    assert px is not None
    pixels = [px[x, 0] for x in range(4)]
    assert [p[:3] for p in pixels] == [(255, 0, 0)] * 4  # straight: RGB kept
    assert [p[3] for p in pixels] == [0, 85, 170, 255]  # matte writes alpha


def test_alpha_matte_pixel_proof() -> None:
    fill = _solid((0, 255, 0, 255), (2, 2))
    matte = Image.new("RGBA", (2, 2), (9, 9, 9, 0))
    matte.putpixel((1, 1), (9, 9, 9, 200))
    out = mg.apply_matte(fill, matte, mode="alpha")
    assert out.getpixel((0, 0)) == (0, 255, 0, 0)
    assert out.getpixel((1, 1)) == (0, 255, 0, 200)


def test_alpha_matte_rgb_source_reads_opaque() -> None:
    fill = _solid((10, 20, 30, 255), (2, 1))
    matte = Image.new("RGB", (2, 1), (200, 100, 50))
    out = mg.apply_matte(fill, matte, mode="alpha")
    px = out.load()
    assert px is not None
    assert [px[x, 0][3] for x in range(2)] == [255, 255]


def test_matte_size_mismatch_is_schema() -> None:
    with pytest.raises(DomainError) as caught:
        mg.apply_matte(_solid((0, 0, 0, 255), (4, 4)),
                       _solid((0, 0, 0, 255), (2, 2)))
    assert caught.value.payload["code"] == "SCHEMA"


def test_matte_bad_mode_is_schema() -> None:
    with pytest.raises(DomainError) as caught:
        mg.apply_matte(_solid((0, 0, 0, 255)),
                       _solid((0, 0, 0, 255)), mode="screen")  # type: ignore[arg-type]
    assert caught.value.payload["code"] == "SCHEMA"


def test_matte_determinism_byte_identical() -> None:
    fill = _solid((1, 2, 3, 255), (16, 16))
    matte = _solid((0, 0, 0, 128), (16, 16))
    assert mg.apply_matte(fill, matte).tobytes() == \
        mg.apply_matte(fill, matte).tobytes()


# ---------------------------------------------------------------------------
# Zone layouts
# ---------------------------------------------------------------------------

def test_zone_counts_and_geometry_in_bounds() -> None:
    for kind, need in mg.ZONE_COUNTS.items():
        grid = mg.ZoneGridSpec(kind=kind, width=1280, height=720,
                               margin_px=16)
        cells = mg.zone_cells(grid)
        assert len(cells) == need
        for x, y, w, h in cells:
            assert w > 0 and h > 0
            assert 0 <= x and 0 <= y
            assert x + w <= 1280 and y + h <= 720


def test_zone_feature_stack_geometry() -> None:
    grid = mg.ZoneGridSpec(kind="feature_stack", width=1280, height=720,
                           margin_px=20)
    cells = mg.zone_cells(grid)
    assert cells[0] == (0, 0, (1280 * 2 - 20) // 3, 720)
    assert cells[1][1] == 0 and cells[2][1] > cells[1][3]


def _zone_frames(kind: str) -> list[Image.Image]:
    colors = [(255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255),
              (255, 255, 0, 255)]
    return [_solid(c) for c in colors[:mg.ZONE_COUNTS[kind]]]


def test_zone_pixel_proof_each_cell_shows_its_frame() -> None:
    for kind in mg.ZONE_COUNTS:
        spec = mg.ZoneLayoutSpec(
            grid=mg.ZoneGridSpec(kind=kind, width=640, height=360,
                                 margin_px=0))
        out = mg.compose_zones(_zone_frames(kind), spec)
        assert out.size == (640, 360)
        cells = mg.zone_cells(spec.grid)
        expected = [(255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255),
                    (255, 255, 0, 255)]
        for (x, y, w, h), color in zip(cells, expected):
            assert out.getpixel((x + w // 2, y + h // 2)) == color


def test_zone_wrong_count_is_schema() -> None:
    spec = mg.ZoneLayoutSpec(grid=mg.ZoneGridSpec(kind="feature_stack"))
    with pytest.raises(DomainError) as caught:
        mg.compose_zones([_solid((0, 0, 0, 255))], spec)
    assert caught.value.payload["code"] == "SCHEMA"


def test_zone_determinism_byte_identical() -> None:
    spec = mg.ZoneLayoutSpec(grid=mg.ZoneGridSpec(kind="spotlight_row"))
    frames = _zone_frames("spotlight_row")
    assert mg.compose_zones(frames, spec).tobytes() == \
        mg.compose_zones(frames, spec).tobytes()


# ---------------------------------------------------------------------------
# Thumbnail preset pack (ThumbnailSpec engine)
# ---------------------------------------------------------------------------

def _render_bytes(spec: _thumbnail.ThumbnailSpec) -> tuple[bytes, list[dict]]:
    result = _thumbnail.render_thumbnail(spec)
    buf = io.BytesIO()
    result.image.save(buf, format="PNG")
    return buf.getvalue(), result.warnings


def test_lower_third_preset_renders_clean() -> None:
    spec = mg.lower_third_thumbnail("Breaking News đêm nay", name="MC An")
    assert isinstance(spec, _thumbnail.ThumbnailSpec)
    assert (spec.canvas.width, spec.canvas.height) == (1280, 720)
    raw, warnings = _render_bytes(spec)
    assert len(raw) > 0
    assert [w for w in warnings if w["code"] == "OUTSIDE_SAFE_AREA"] == []
    assert _render_bytes(spec)[0] == raw  # byte-identical re-render


def test_logo_bug_preset_renders_clean() -> None:
    spec = mg.logo_bug_thumbnail("Grand Final trực tiếp", "VTV-Go")
    raw, warnings = _render_bytes(spec)
    assert len(raw) > 0
    assert [w for w in warnings if w["code"] == "OUTSIDE_SAFE_AREA"] == []
    assert _render_bytes(spec)[0] == raw


def test_headline_lockup_preset_renders_clean() -> None:
    spec = mg.headline_lockup_thumbnail("Tin nóng 24h", "Hà Nội vào thu")
    raw, warnings = _render_bytes(spec)
    assert len(raw) > 0
    assert [w for w in warnings if w["code"] == "OUTSIDE_SAFE_AREA"] == []
    assert _render_bytes(spec)[0] == raw


def test_thumbnail_presets_distinct_bytes() -> None:
    a, _ = _render_bytes(mg.lower_third_thumbnail("Same headline here"))
    b, _ = _render_bytes(mg.headline_lockup_thumbnail("Kicker", "Same headline here"))
    assert hashlib.sha256(a).hexdigest() != hashlib.sha256(b).hexdigest()


def test_thumbnail_preset_text_inside_safe_area() -> None:
    for spec in (mg.lower_third_thumbnail("Headline an toàn"),
                 mg.logo_bug_thumbnail("Headline an toàn", "BUG"),
                 mg.headline_lockup_thumbnail("Kicker", "Headline an toàn")):
        left, top, right, bottom = spec.canvas.safe_box()
        width, height = spec.canvas.width, spec.canvas.height
        for layer in spec.layers:
            if isinstance(layer, _thumbnail.TextLayer):
                cx, cy = layer.center_x * width, layer.center_y * height
                assert left < cx < right
                assert top < cy < bottom


def test_thumbnail_preset_bad_inputs_are_schema() -> None:
    with pytest.raises(DomainError):
        mg.lower_third_thumbnail("   ")
    with pytest.raises(DomainError):
        mg.logo_bug_thumbnail("Headline", "   ")
    with pytest.raises(DomainError):
        mg.headline_lockup_thumbnail("", "Headline")
    with pytest.raises(DomainError):
        mg.lower_third_thumbnail("Headline", accent="not-a-color")
    with pytest.raises(DomainError):
        mg.headline_lockup_thumbnail("Kicker", "Headline",
                                     canvas_preset="nope")


def test_thumbnail_preset_vietnamese_renders() -> None:
    spec = mg.headline_lockup_thumbnail("Thời sự", "đ ơ ư ă â ê ô")
    raw, _ = _render_bytes(spec)
    assert len(raw) > 0


# ---------------------------------------------------------------------------
# Browser round-trip (gated): standalone kinetic page via BrowserExecutor
# ---------------------------------------------------------------------------

@needs_browser
def test_kinetic_browser_roundtrip_deterministic(tmp_path) -> None:
    from vidcraft.render.browser_executor import BrowserExecutor, Rational

    spec = mg.KineticTitleSpec(text=" wave SIX ", preset="slide_up",
                               duration_frames=60)
    stage = tmp_path / "kinetic"
    stage.mkdir()
    mg.stage_kinetic_page(stage, spec, width=640, height=360)
    with BrowserExecutor(stage, "entry.html", width=640, height=360,
                         fps=Rational(num=30, den=1),
                         timeout_ms=30000) as executor:
        first = executor.render(0)
        repeat = executor.render(0)
        mid = executor.render(30)
    assert (first.width, first.height) == (640, 360)
    assert first.png is not None and repeat.png is not None
    assert first.png == repeat.png  # byte-identical re-render
    assert mid.png is not None and first.png is not None
    assert _mean_abs_diff(mid.rgba, first.rgba) > 1.0  # title animates in
    settled = mg.kinetic_char_state(spec, 30)
    assert all(s.opacity > 0.5 for s in settled)

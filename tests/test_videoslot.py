"""VideoSlot geometry + matte tests. Pure Pillow, no ffmpeg, no network."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import ImageChops
from pydantic import ValidationError

from vidcraft.render.videoslot import (
    VideoSlot,
    clamp_radius,
    crop_rect,
    matte_png_bytes,
    rounded_rect_matte,
    shadow_matte,
    slot_ir,
)


def make_slot(name: str = "slot", **kw) -> VideoSlot:
    base = dict(name=name, x=0, y=0, width=100, height=100)
    base.update(kw)
    return VideoSlot(**base)


def test_matte_center_corner_and_antialias():
    slot = make_slot(x=10, y=10, width=100, height=80, radius=20, opacity=1.0)
    matte = rounded_rect_matte(200, 150, slot)

    assert matte.mode == "L"
    assert matte.size == (200, 150)
    assert matte.getpixel((60, 50)) == 255  # deep inside
    assert matte.getpixel((0, 0)) == 0  # outside the slot
    assert matte.getpixel((150, 100)) == 0

    # A rounded corner necessarily has partial coverage after LANCZOS.
    corner = set(matte.crop((8, 8, 40, 40)).tobytes())
    assert any(0 < v < 255 for v in corner)


def test_radius_is_clamped_at_use_time():
    huge = make_slot(width=100, height=80, radius=999)
    clamped = make_slot(width=100, height=80, radius=40)
    assert clamp_radius(huge) == 40
    assert clamp_radius(clamped) == 40

    a = rounded_rect_matte(200, 160, huge)
    b = rounded_rect_matte(200, 160, clamped)
    assert ImageChops.difference(a, b).getbbox() is None


def test_slot_xy_placement():
    slot = make_slot(x=40, y=30, width=60, height=50, radius=0)
    matte = rounded_rect_matte(120, 120, slot)

    assert matte.getpixel((70, 55)) == 255  # inside
    assert matte.getpixel((20, 20)) == 0  # outside, far from the edge
    assert matte.getpixel((38, 55)) == 0  # outside, just left of the slot
    assert matte.getpixel((41, 55)) > 240  # inside, just right of the edge


def test_opacity_scales_matte():
    slot = make_slot(x=5, y=5, width=40, height=40, opacity=0.5)
    matte = rounded_rect_matte(60, 60, slot)

    assert matte.getpixel((25, 25)) == pytest.approx(128, abs=2)
    assert matte.getpixel((0, 0)) == 0


def test_cover_center_crops_landscape_source():
    slot = make_slot(width=800, height=800)
    sx, sy, sw, sh = crop_rect(1920, 1080, slot)
    assert (sx, sy, sw, sh) == (420, 0, 1080, 1080)
    # Crop aspect matches the slot; scaling fills 800x800 exactly.
    assert sw * slot.height == sh * slot.width
    assert sx + sw / 2 == 1920 / 2
    assert sy == 0 and sh == 1080


def test_cover_center_crops_portrait_source():
    slot = make_slot(width=800, height=800)
    assert crop_rect(1080, 1920, slot) == (0, 420, 1080, 1080)


def test_cover_already_fitted_returns_slot_rect():
    slot = make_slot(width=640, height=360)
    assert crop_rect(640, 360, slot, already_fitted=True) == (0, 0, 640, 360)


def test_contain_letterboxes_inside_slot_space():
    slot = make_slot(width=800, height=800, fit="contain")
    x, y, w, h = crop_rect(1920, 1080, slot)

    assert (x, y, w, h) == (0, 175, 800, 450)
    assert w * 1080 == h * 1920  # exact 16:9 after one rounding
    assert x + w / 2 == 400 and y + h / 2 == 400  # centered


def test_contain_pillarboxes_portrait_source():
    slot = make_slot(width=800, height=800, fit="contain")
    x, y, w, h = crop_rect(1080, 1920, slot)

    assert (x, y, w, h) == (175, 0, 450, 800)
    assert x + w / 2 == 400 and y + h / 2 == 400


def test_contain_already_fitted_is_full_slot():
    slot = make_slot(width=640, height=360, fit="contain")
    assert crop_rect(640, 360, slot, already_fitted=True) == (0, 0, 640, 360)


def test_crop_rect_rejects_degenerate_source():
    slot = make_slot()
    with pytest.raises(ValueError):
        crop_rect(0, 1080, slot)
    with pytest.raises(ValueError):
        crop_rect(1920, 0, slot)
    with pytest.raises(ValueError):
        crop_rect(-1, 1080, slot)


def test_shadow_none_when_disabled():
    assert shadow_matte(200, 200, make_slot(shadow=0.0)) is None


def test_shadow_is_soft_and_clipped_to_canvas():
    slot = make_slot(
        x=50,
        y=50,
        width=100,
        height=100,
        radius=20,
        shadow=1.0,
        shadow_blur=12,
        shadow_offset_y=8,
    )
    shadow = shadow_matte(220, 220, slot)
    hard = rounded_rect_matte(220, 220, slot)

    assert shadow is not None
    assert shadow.mode == "L"
    assert shadow.size == (220, 220)
    assert shadow.getbbox() is not None

    outside = shadow.getpixel((100, 44))  # above the slot, inside blur reach
    inside = shadow.getpixel((100, 110))  # deep inside
    assert hard.getpixel((100, 44)) == 0
    assert 0 < outside < inside
    assert shadow.getpixel((0, 0)) == 0  # clipped canvas corner


def test_shadow_without_blur_stays_hard():
    slot = make_slot(x=50, y=50, width=100, height=100, shadow=1.0, shadow_blur=0)
    shadow = shadow_matte(220, 220, slot)
    assert shadow is not None
    assert shadow.getpixel((100, 40)) == 0
    assert shadow.getpixel((100, 110)) == 255


def test_slot_ir_is_json_safe_and_path_free():
    slot = make_slot(name="product_video", x=1, y=2, width=3, height=4, radius=5)
    ir = slot_ir(slot)

    assert list(ir) == [
        "name",
        "x",
        "y",
        "width",
        "height",
        "radius",
        "fit",
        "shadow",
        "shadow_blur",
        "shadow_offset_y",
        "opacity",
    ]
    assert json.loads(json.dumps(ir)) == ir
    for value in ir.values():
        assert isinstance(value, (str, int, float))
        if isinstance(value, str):
            assert not Path(value).is_absolute()
    assert ir["radius"] == 5  # declared radius; mattes clamp it


@pytest.mark.parametrize(
    "kw",
    [
        {"width": 0},
        {"height": 0},
        {"radius": -1},
        {"opacity": 0.0},
        {"opacity": 1.5},
        {"shadow": -0.1},
        {"shadow": 1.5},
        {"shadow_blur": -1},
        {"name": ""},
        {"name": "   "},
        {"fit": "stretch"},
        {"x": -1},
        {"y": -1},
    ],
)
def test_invalid_fields_rejected(kw):
    with pytest.raises(ValidationError):
        make_slot(**kw)


def test_matte_png_bytes_signature_and_determinism():
    slot = make_slot(x=10, y=10, width=80, height=60, radius=12)
    first = matte_png_bytes(rounded_rect_matte(120, 100, slot))
    second = matte_png_bytes(rounded_rect_matte(120, 100, slot))
    repeated = matte_png_bytes(rounded_rect_matte(120, 100, slot))

    assert first.startswith(b"\x89PNG\r\n\x1a\n")
    assert first == second == repeated


def test_matte_rejects_bad_canvas_and_supersample():
    slot = make_slot()
    with pytest.raises(ValueError):
        rounded_rect_matte(0, 100, slot)
    with pytest.raises(ValueError):
        rounded_rect_matte(100, 100, slot, supersample=0)
    with pytest.raises(ValueError):
        rounded_rect_matte(100, 100, slot, supersample=17)
    with pytest.raises(ValueError):
        shadow_matte(100, 100, make_slot(shadow=1.0), supersample=0)
    with pytest.raises(ValueError):
        rounded_rect_matte(100, 100, slot, supersample=2.5)  # type: ignore[arg-type]

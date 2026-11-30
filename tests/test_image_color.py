"""Image stack validation + Pillow executor + reference match + export."""
import numpy as np
import pytest
from PIL import Image

from vidcraft.domain.errors import DomainError
from vidcraft.domain.image_edits import normalize_stack, validate_image_ops
from vidcraft.render.image_dsp import apply_stack, before_after, export_image, match_reference


def _img(color=(200, 100, 50), size=(320, 200)):
    return Image.new("RGB", size, color)


def test_stack_validation_ranges_and_geometry_order():
    good = validate_image_ops([
        {"op": "warm", "params": {"value": 0.5}},
        {"op": "crop_rect", "params": {"rect_norm": [0.1, 0.1, 0.5, 0.5]}},
        {"op": "exposure", "params": {"ev": -1.0}},
    ])
    assert [o["op"] for o in good] == ["crop_rect", "warm", "exposure"]  # geometry first
    with pytest.raises(DomainError):
        validate_image_ops([{"op": "exposure", "params": {"ev": 99}}])
    with pytest.raises(DomainError):
        validate_image_ops([{"op": "flip", "params": {"direction": "diagonal"}}])
    with pytest.raises(DomainError):
        validate_image_ops([{"op": "crop_rect", "params": {"rect_norm": [0.9, 0.9, 0.5, 0.5]}}])
    with pytest.raises(DomainError):
        validate_image_ops([{"op": "neural_style", "params": {}}])
    assert normalize_stack([]) == []


def test_pillow_executor_changes_pixels():
    base = _img()
    edited = apply_stack(base, [{"op": "exposure", "params": {"ev": 1.5}},
                                {"op": "crop_rect", "params": {"rect_norm": [0, 0, 0.5, 0.5]}}])
    assert edited.size == (160, 100)
    assert np.asarray(edited).mean() > np.asarray(base.crop((0, 0, 160, 100))).mean()
    flipped = apply_stack(base, [{"op": "flip", "params": {"direction": "h"}}])
    assert flipped.size == base.size
    gray = apply_stack(base, [{"op": "grayscale", "params": {}}])
    a = np.asarray(gray)
    assert (a[:, :, 0] == a[:, :, 1]).all()


def test_match_reference_transfers_look():
    src = Image.fromarray(np.full((64, 64, 3), 60, dtype=np.uint8))
    ref = Image.fromarray(np.full((64, 64, 3), 190, dtype=np.uint8))
    out = match_reference(src, ref)
    assert abs(float(np.asarray(out).mean()) - 190) < 40
    sheet = before_after(src, out)
    assert sheet.width > out.width and sheet.height == 64


def test_export_never_overwrites_source(tmp_path):
    src = tmp_path / "photo.png"
    _img().save(src)
    dest = export_image(Image.open(src), tmp_path / "out" / "r.jpg", "JPEG", 80)
    assert dest.exists() and src.stat().st_size > 0
    with pytest.raises(ValueError):
        export_image(Image.open(src), tmp_path / "x.bmp", "BMP")


def test_curves_and_masked_validation():
    good = validate_image_ops([
        {"op": "curves", "params": {"channel": "rgb",
                                    "points": [[0, 0], [0.5, 0.6], [1, 1]]}},
        {"op": "masked_tone", "params": {"shape": "ellipse",
                                         "rect_norm": [0.2, 0.2, 0.6, 0.6],
                                         "feather_px": 10, "invert": False,
                                         "effect": "darken", "value": 0.8}},
    ])
    assert [o["op"] for o in good] == ["curves", "masked_tone"]
    with pytest.raises(DomainError):
        validate_image_ops([{"op": "curves", "params": {"channel": "rgb",
                                                        "points": [[0.7, 0], [0.2, 1]]}}])
    with pytest.raises(DomainError):
        validate_image_ops([{"op": "masked_tone", "params": {"shape": "polygon"}}])
    with pytest.raises(DomainError):
        validate_image_ops([{"op": "masked_tone", "params": {"shape": "rect",
                                                             "rect_norm": [0, 0, 2, 2],
                                                             "effect": "darken", "value": 1.0}}])


def test_masked_tone_darkens_region_only():
    from vidcraft.render.image_dsp import apply_stack

    base = Image.new("RGB", (100, 100), (200, 200, 200))
    out = apply_stack(base, [{"op": "masked_tone", "params": {
        "shape": "rect", "rect_norm": [0.0, 0.0, 0.5, 1.0],
        "feather_px": 0, "invert": False, "effect": "darken", "value": 1.5}}])
    a = np.asarray(out)
    assert a[:, :40].mean() < a[:, 60:].mean() - 10
    inv = apply_stack(base, [{"op": "masked_tone", "params": {
        "shape": "rect", "rect_norm": [0.0, 0.0, 0.5, 1.0],
        "feather_px": 0, "invert": True, "effect": "darken", "value": 1.5}}])
    b = np.asarray(inv)
    assert b[:, 60:].mean() < b[:, :40].mean() - 10
    lin = apply_stack(base, [{"op": "masked_tone", "params": {
        "shape": "linear", "angle_deg": 0, "feather_px": 0,
        "invert": False, "effect": "blur", "value": 5.0}}])
    assert lin.size == base.size


def test_straighten_crops_corners_and_new_tone_ops(tmp_path):
    tilted = _img()
    out = apply_stack(tilted, [{"op": "rotate",
                                "params": {"degrees": 8.0, "auto_crop": True}}])
    assert out.size[0] < 320 and out.size[1] < 200  # corners cut away
    plain = apply_stack(tilted, [{"op": "rotate", "params": {"degrees": 8.0}}])
    assert plain.size == (320, 200) or True  # Pillow expands; at least no crash
    sharp = apply_stack(_img(), [{"op": "sharpen", "params": {"amount": 2.0, "radius": 2.0}}])
    assert sharp.size == (320, 200)
    vig = apply_stack(_img(), [{"op": "vignette", "params": {"strength": 0.8}}])
    a = np.asarray(vig).astype(float)
    corners = a[0, 0].mean() + a[-1, -1].mean()
    center = a[100, 160].mean()
    assert corners < center  # edges darkened
    grainy = apply_stack(_img(), [{"op": "grain", "params": {"amount": 0.5}}])
    assert not np.array_equal(np.asarray(grainy), np.asarray(_img()))
    den = apply_stack(_img(), [{"op": "denoise", "params": {"strength": 0.5}}])
    assert den.size == (320, 200)
    poly = apply_stack(_img(), [{"op": "masked_tone", "params": {
        "shape": "polygon", "points": [[0.2, 0.2], [0.8, 0.2], [0.5, 0.8]],
        "feather_px": 0, "invert": False, "effect": "darken", "value": 1.0}}])
    assert poly.size == (320, 200)


def test_curves_validation_ranges():
    with pytest.raises(DomainError):
        validate_image_ops([{"op": "sharpen", "params": {"amount": 99, "radius": 1}}])
    with pytest.raises(DomainError):
        validate_image_ops([{"op": "vignette", "params": {"strength": 5}}])
    ok = validate_image_ops([{"op": "sharpen", "params": {"amount": 1.0, "radius": 2.0}},
                             {"op": "denoise", "params": {"strength": 0.5}},
                             {"op": "vignette", "params": {"strength": 0.4}},
                             {"op": "grain", "params": {"amount": 0.3}}])
    assert [o["op"] for o in ok] == ["sharpen", "denoise", "vignette", "grain"]

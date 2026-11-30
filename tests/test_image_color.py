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

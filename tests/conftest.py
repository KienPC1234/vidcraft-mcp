"""Shared fixtures for repository integration tests."""
from __future__ import annotations

import shutil

import pytest
from PIL import ImageFont

from vidcraft.render.design_tokens import resolve_font_stack


@pytest.fixture
def staged_caption_font(tmp_path):
    """Use a real local face and its actual family for strict caption exports."""
    source, _ = resolve_font_stack(["DejaVu Sans", "Arial", "LiberationSans-Regular"])
    assert source is not None, "The integration host needs a supported caption font"
    target = tmp_path / f"caption-font{source.suffix}"
    shutil.copyfile(source, target)
    family, _ = ImageFont.truetype(str(target), 16).getname()
    return target, family

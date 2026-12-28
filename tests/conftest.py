"""Shared fixtures for repository integration tests."""
from __future__ import annotations

import shutil

import pytest
from PIL import ImageFont

from vidcraft.render.design_tokens import resolve_font_stack


@pytest.fixture(scope="module", autouse=True)
def _close_preview_browser_pool_after_module():
    """Release persistent preview Chromium sessions between test modules.

    The preview pool is intentionally persistent inside a server process; in
    the shared test process it would otherwise leak browser descendants into
    unrelated later modules (e.g. browser-containment security tests).
    """
    yield
    try:
        from vidcraft.render import codevideo_render

        codevideo_render.close_preview_browser_pool()
    except Exception:  # noqa: BLE001 — optional browser runtime in core-only test envs
        pass


@pytest.fixture
def staged_caption_font(tmp_path):
    """Use a real local face and its actual family for strict caption exports."""
    source, _ = resolve_font_stack(["DejaVu Sans", "Arial", "LiberationSans-Regular"])
    assert source is not None, "The integration host needs a supported caption font"
    target = tmp_path / f"caption-font{source.suffix}"
    shutil.copyfile(source, target)
    family, _ = ImageFont.truetype(str(target), 16).getname()
    return target, family

"""VideoSlot compositor golden tests (master plan v3.6 §26, §39).

Real ffmpeg runs against tiny Pillow fixtures: no network, no browser, no
repository footage. Skips cleanly when the pinned binaries are unavailable.
"""

from __future__ import annotations

import shutil
import subprocess

import pytest
from PIL import Image

from vidcraft.render.ffmpeg_backend import compose_slot
from vidcraft.render.videoslot import VideoSlot, rounded_rect_matte
from vidcraft.settings import Settings

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe not installed",
)

RED = (220, 30, 30)
BLUE = (30, 60, 220)


def _settings(tmp_path) -> Settings:
    return Settings(data_dir=tmp_path / "workspace")


def _img(path, color, size) -> None:
    Image.new("RGB", size, color).save(path)


def _matte(path, width: int, height: int, radius: int = 0) -> None:
    shape = VideoSlot(name="slot", x=0, y=0, width=width, height=height,
                       radius=radius)
    rounded_rect_matte(width, height, shape).save(path)


def _rgb(path):
    with Image.open(path) as im:
        return im.convert("RGB")


def _blueish(px) -> bool:
    return px[2] > 150 and px[2] > px[0] + 80


def _redish(px) -> bool:
    return px[0] > 150 and px[0] > px[2] + 80


def _probe_duration(s: Settings, path) -> float:
    r = subprocess.run(
        [s.ffprobe_bin, "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True, text=True, timeout=30, shell=False)
    assert r.returncode == 0, r.stderr
    return float(r.stdout.strip())


def test_compose_image_slot_with_rounded_matte(tmp_path):
    s = _settings(tmp_path)
    base = tmp_path / "base.png"
    slot = tmp_path / "slot.png"
    matte = tmp_path / "matte.png"
    _img(base, RED, (320, 240))
    _img(slot, BLUE, (120, 120))
    _matte(matte, 120, 120, radius=30)

    out = tmp_path / "out.png"
    compose_slot(s, base, slot, matte, out,
                 x=100, y=60, width=120, height=120, fit="cover")

    assert out.exists()
    im = _rgb(out)
    assert im.size == (320, 240)
    assert _blueish(im.getpixel((160, 120)))       # inside the slot
    assert _redish(im.getpixel((0, 0)))            # untouched base corner
    # The rounded top-left corner of the slot must show base, not blue.
    assert not _blueish(im.getpixel((101, 61)))


def test_compose_contain_letterboxes_inside_slot(tmp_path):
    s = _settings(tmp_path)
    base = tmp_path / "base.png"
    slot = tmp_path / "slot.png"
    matte = tmp_path / "matte.png"
    _img(base, RED, (200, 200))
    _img(slot, BLUE, (120, 60))
    _matte(matte, 120, 120)

    out = tmp_path / "out.png"
    compose_slot(s, base, slot, matte, out,
                 x=40, y=40, width=120, height=120, fit="contain")

    im = _rgb(out)
    assert _blueish(im.getpixel((100, 100)))       # scaled source center
    top = im.getpixel((100, 45))                   # 5px into the slot
    assert max(top) < 70                           # letterbox pad, not blue


def test_compose_image_slot_on_video_base(tmp_path):
    s = _settings(tmp_path)
    base = tmp_path / "base.mp4"
    slot = tmp_path / "slot.png"
    matte = tmp_path / "matte.png"
    _img(slot, BLUE, (120, 120))
    _matte(matte, 120, 120)
    subprocess.run(
        [s.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", "color=c=red:s=320x240:d=1:r=30",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(base)],
        capture_output=True, text=True, timeout=60, shell=False, check=True)

    out = tmp_path / "out.mp4"
    compose_slot(s, base, slot, matte, out,
                 x=100, y=60, width=120, height=120, duration_sec=1.0)

    assert out.exists() and out.stat().st_size > 500
    assert abs(_probe_duration(s, out) - 1.0) < 0.25
    dec = subprocess.run(
        [s.ffmpeg_bin, "-v", "error", "-i", str(out), "-f", "null", "-"],
        capture_output=True, text=True, timeout=60, shell=False)
    assert dec.returncode == 0, dec.stderr
    assert dec.stderr.strip() == ""


def test_compose_rejects_bad_matte_size_and_fit(tmp_path):
    s = _settings(tmp_path)
    base = tmp_path / "base.png"
    slot = tmp_path / "slot.png"
    matte = tmp_path / "matte.png"
    bad = tmp_path / "bad.png"
    _img(base, RED, (320, 240))
    _img(slot, BLUE, (120, 120))
    _matte(matte, 120, 120)
    Image.new("L", (60, 60), 255).save(bad)

    with pytest.raises(RuntimeError, match="matte"):
        compose_slot(s, base, slot, bad, tmp_path / "x.png",
                     x=0, y=0, width=120, height=120)
    with pytest.raises(ValueError, match="fit"):
        compose_slot(s, base, slot, matte, tmp_path / "y.png",
                     x=0, y=0, width=120, height=120, fit="stretch")


def test_compose_paths_with_spaces(tmp_path):
    s = _settings(tmp_path)
    space = tmp_path / "with space"
    space.mkdir()
    base = space / "base image.png"
    slot = space / "slot image.png"
    matte = space / "slot matte.png"
    _img(base, RED, (160, 120))
    _img(slot, BLUE, (60, 60))
    _matte(matte, 60, 60)

    out = space / "out image.png"
    compose_slot(s, base, slot, matte, out,
                 x=50, y=30, width=60, height=60)

    assert out.exists()
    assert _blueish(_rgb(out).getpixel((80, 60)))

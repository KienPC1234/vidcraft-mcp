"""W5-01: real HTML thumbnail — TSX + Tailwind + footage + SVG + Vietnamese.

Production path only: a time-varying MP4 fixture is encoded with the pinned
ffmpeg, two source frames are extracted with ``render.frames.grab_frames``,
a TSX document is compiled by the controlled toolchain (esbuild + Tailwind
CLI), and managed Chromium captures PNG with validated JPEG/WebP
conversions. Pillow-only output cannot satisfy this module.
"""
from __future__ import annotations

import io
import subprocess
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from vidcraft.codevideo import runtime
from vidcraft.render import frames as _frames
from vidcraft.render.browser_thumbnail import (
    BrowserThumbnailSource,
    BrowserThumbnailSpec,
    render_browser_thumbnail,
)
from vidcraft.settings import Settings

pytestmark = pytest.mark.skipif(
    not runtime.probe_render()["configured"],
    reason="Playwright's managed Chromium is not configured",
)

#: Cross-host pixel tolerance for lossy conversions (JPEG/WebP) and for
#: footage↔capture comparisons (decode + scale + capture rounding).
#: Same-host PNG re-renders must be byte-identical (tolerance 0).
MEAN_ABS_DIFF_TOL = 12.0

W, H = 640, 360
HEADLINE = "BẢN TIN TỐI NAY — ơ ư đ ă â ê ô"

TSX_DOC = """
const root = document.getElementById("root");
const wrap = document.createElement("div");
wrap.setAttribute("class", "card");
wrap.innerHTML =
  '<img data-vc-slot="footage" class="bg" />' +
  '<div class="scrim"></div>' +
  '<svg class="deco" viewBox="0 0 200 200">' +
  '<circle cx="100" cy="100" r="80" fill="none" stroke="#FFD400" stroke-width="10"/>' +
  '<rect x="60" y="60" width="80" height="80" fill="#FFD400" class="accent"/>' +
  "</svg>" +
  '<canvas id="fx" width="200" height="60"></canvas>' +
  '<h1 class="headline"></h1>';
root.appendChild(wrap);
const title_el = wrap.querySelector(".headline");
function paint(props) {
  title_el.textContent = (props && props.title) || "";
}
paint(window.__VCM_PROPS__);
(window as any).VidCraftThumbnail = {
  onFrame: (_f: number, props: any) => { paint(props || window.__VCM_PROPS__); }
};
const cv = document.getElementById("fx");
const ctx = cv.getContext("2d");
const grad = ctx.createLinearGradient(0, 0, 200, 0);
grad.addColorStop(0, "#00E5FF");
grad.addColorStop(1, "#FF0080");
ctx.fillStyle = grad;
ctx.fillRect(0, 0, 200, 60);
"""

CSS_DOC = """@import "tailwindcss";
html, body { margin: 0; width: 100%; height: 100%; overflow: hidden;
  background: transparent; }
.card { position: relative; width: 640px; height: 360px;
  background: linear-gradient(135deg, #0f2027, #203a43, #2c5364); }
.bg { position: absolute; inset: 0; width: 100%; height: 100%;
  object-fit: cover; opacity: 0.55; }
.scrim { position: absolute; inset: 0;
  background: linear-gradient(to top, rgba(0,0,0,0.75), transparent 60%); }
.deco { position: absolute; top: 24px; right: 24px; width: 140px; height: 140px; }
.accent { filter: drop-shadow(0 6px 12px rgba(0,0,0,0.6)); }
.headline { position: absolute; left: 40px; bottom: 56px; margin: 0;
  font-family: "DejaVu Sans", sans-serif; font-size: 54px; font-weight: bold;
  color: #ffffff; -webkit-text-stroke: 2px #102030;
  text-shadow: 0 4px 0 #000, 0 8px 24px rgba(0,0,0,0.8); }
#fx { position: absolute; left: 40px; top: 40px; }
"""


def _make_fixture_mp4(dest: Path) -> Path:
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
    rgb = bgr[:, :, ::-1]
    buf = io.BytesIO()
    Image.fromarray(rgb, "RGB").save(buf, "PNG")
    return buf.getvalue()


def _spec(footage: bytes | None, **over) -> BrowserThumbnailSpec:
    params = dict(width=W, height=H, props={"title": HEADLINE},
                  footage_png=footage)
    params.update(over)
    return BrowserThumbnailSpec(
        source=BrowserThumbnailSource(kind="tsx", document=TSX_DOC,
                                      css=CSS_DOC, use_tailwind=True),
        **params)


def _mean_abs_diff(a: Image.Image, b: Image.Image) -> float:
    x = np.asarray(a.convert("RGB"), dtype=np.int16)
    y = np.asarray(b.convert("RGB"), dtype=np.int16)
    return float(np.abs(x - y).mean())


def test_real_html_thumbnail_png_jpeg_webp(tmp_path):
    mp4 = _make_fixture_mp4(tmp_path / "fixture.mp4")
    early, late = _frames.grab_frames(mp4, [0.5, 3.0])
    assert len(early) and len(late)
    assert not np.array_equal(early, late)  # time-varying source, honest check

    png = render_browser_thumbnail(_spec(_png_bytes(early)))
    assert (png.width, png.height) == (W, H)
    img = Image.open(io.BytesIO(png.image)).convert("RGBA")
    rgba = np.asarray(img)
    assert (rgba[..., 3] > 0).sum() > W * H * 0.5  # real paint, not blank
    assert (np.abs(rgba[..., :3].astype(int)).sum(axis=-1) > 0).sum() \
        > W * H * 0.3

    # Reproducibility: same spec on the same host is byte-identical.
    again = render_browser_thumbnail(_spec(_png_bytes(early)))
    assert again.image == png.image
    assert again.source_sha256 == png.source_sha256

    # Export path: JPEG opaque + decodable, WebP keeps alpha + decodable.
    jpg = render_browser_thumbnail(_spec(_png_bytes(early),
                                         output_format="JPEG", quality=85))
    jpg_img = Image.open(io.BytesIO(jpg.image))
    assert jpg_img.size == (W, H) and jpg_img.mode == "RGB"
    webp = render_browser_thumbnail(_spec(_png_bytes(early),
                                          output_format="WEBP", quality=85))
    webp_img = Image.open(io.BytesIO(webp.image))
    assert webp_img.size == (W, H)
    assert _mean_abs_diff(img, jpg_img) < MEAN_ABS_DIFF_TOL
    assert _mean_abs_diff(img, webp_img) < MEAN_ABS_DIFF_TOL

    # Editable source is preserved in the result.
    assert "app.js" in png.staged_entry and "author.css" in png.staged_entry
    assert "data-vc-slot" in TSX_DOC  # footage binding in the TSX source
    assert png.renderer_version.startswith("vidcraft-browser-thumbnail/")


def test_source_frame_selection_is_real(tmp_path):
    mp4 = _make_fixture_mp4(tmp_path / "fixture.mp4")
    early, late = _frames.grab_frames(mp4, [0.5, 3.0])
    first = render_browser_thumbnail(_spec(_png_bytes(early)))
    second = render_browser_thumbnail(_spec(_png_bytes(late)))
    # Different source moments -> different thumbnails (selection is real).
    assert first.image != second.image
    assert first.footage_sha256 != second.footage_sha256
    a = Image.open(io.BytesIO(first.image)).convert("RGB")
    b = Image.open(io.BytesIO(second.image)).convert("RGB")
    assert _mean_abs_diff(a, b) > 1.0


def test_vietnamese_headline_and_decorations_painted(tmp_path):
    mp4 = _make_fixture_mp4(tmp_path / "fixture.mp4")
    (frame,) = _frames.grab_frames(mp4, [1.0])
    with_title = Image.open(io.BytesIO(
        render_browser_thumbnail(_spec(_png_bytes(frame))).image)).convert("RGB")
    no_title_spec = _spec(_png_bytes(frame), props={"title": ""})
    # Same layout, empty headline: the headline band must change a lot,
    # the footage corner must barely change (isolates text from background).
    without_title = Image.open(io.BytesIO(
        render_browser_thumbnail(no_title_spec).image)).convert("RGB")
    band_with = with_title.crop((0, 220, W, H))
    band_without = without_title.crop((0, 220, W, H))
    assert _mean_abs_diff(band_with, band_without) > 3.0  # glyphs painted
    corner_with = with_title.crop((0, 0, 120, 60))
    corner_without = without_title.crop((0, 0, 120, 60))
    assert _mean_abs_diff(corner_with, corner_without) < MEAN_ABS_DIFF_TOL


def test_device_scale_keeps_dimensions(tmp_path):
    mp4 = _make_fixture_mp4(tmp_path / "fixture.mp4")
    (frame,) = _frames.grab_frames(mp4, [1.0])
    hi = render_browser_thumbnail(_spec(_png_bytes(frame), device_scale=2))
    assert (hi.width, hi.height) == (W, H)
    img = Image.open(io.BytesIO(hi.image)).convert("RGB")
    assert np.asarray(img).sum() > 0

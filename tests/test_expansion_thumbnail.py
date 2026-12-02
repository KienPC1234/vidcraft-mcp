"""EXP-02/03/04: static HTML-free thumbnail engine (Batch 1)."""
import io

import pytest
from PIL import Image

from vidcraft.render.design_tokens import CanvasSpec, Color, TextStyle
from vidcraft.render.thumbnail import (
    ColorBackground,
    FootageBackground,
    RectLayer,
    TextLayer,
    ThumbnailSpec,
    export_thumbnail,
    render_and_export,
    render_thumbnail,
)


def _solid_frame(color=(200, 30, 30, 255), size=(640, 360)):
    return Image.new("RGBA", size, color)


def test_youtube_canvas_png_deterministic(tmp_path):
    spec = ThumbnailSpec.youtube("Siêu phẩm 2026")
    first = render_thumbnail(spec)
    second = render_thumbnail(spec)
    assert (first.width, first.height) == (1280, 720)
    buf1, buf2 = io.BytesIO(), io.BytesIO()
    first.image.save(buf1, "PNG")
    second.image.save(buf2, "PNG")
    assert buf1.getvalue() == buf2.getvalue()


def test_vietnamese_headline_renders(tmp_path):
    spec = ThumbnailSpec(
        canvas=CanvasSpec(width=1280, height=720),
        background=ColorBackground(color=Color(hex="#14202E")),
        layers=[RectLayer(),
                TextLayer(text="Đánh giá LAPTOP mới — đ ơ ư ă â ê ô",
                          style=TextStyle(size_px=110, outline_px=5,
                                          shadow_px=10,
                                          gradient_to=Color(hex="#FFD34D")),
                          center_y=0.45)],
    )
    result = render_thumbnail(spec)
    assert result.font_faces, "expected the resolved face to be reported"
    # Text actually painted: sample the canvas for non-background pixels.
    import numpy as np
    rgb = np.asarray(result.image.convert("RGB"), dtype=np.int16)
    bg = np.array([0x14, 0x20, 0x2E], dtype=np.int16)
    deviation = np.abs(rgb - bg).sum(axis=2)
    assert int((deviation > 60).sum()) > 50


def test_safe_area_warning_on_edge_text():
    spec = ThumbnailSpec(canvas=CanvasSpec(width=1280, height=720),
                         layers=[TextLayer(text="Edge", center_y=0.02,
                                           style=TextStyle(size_px=200))])
    result = render_thumbnail(spec)
    assert any(w["code"] == "OUTSIDE_SAFE_AREA" for w in result.warnings)


def test_footage_cover_and_fit():
    frame = _solid_frame()
    cover = ThumbnailSpec(
        canvas=CanvasSpec(width=1280, height=720),
        background=FootageBackground(frame_id="a", fit="cover",
                                     brightness=0.1, contrast=1.1),
        layers=[TextLayer(text="Cover")])
    out = render_thumbnail(cover, {"a": frame})
    assert out.image.size == (1280, 720)
    fit = ThumbnailSpec(
        canvas=CanvasSpec(width=1280, height=720),
        background=FootageBackground(frame_id="a", fit="fit"),
        layers=[])
    out2 = render_thumbnail(fit, {"a": frame})
    assert out2.image.size == (1280, 720)


def test_missing_frame_id_is_schema_error():
    from vidcraft.domain.errors import DomainError
    spec = ThumbnailSpec(
        background=FootageBackground(frame_id="ghost"),
        layers=[])
    with pytest.raises(DomainError) as exc:
        render_thumbnail(spec, {})
    assert exc.value.payload["code"] == "SCHEMA"


def test_layer_cap_and_blank_text_rejected():
    with pytest.raises(Exception):
        ThumbnailSpec(layers=[TextLayer(text="x")] * 17)
    with pytest.raises(Exception):
        TextLayer(text="   ")


def test_export_jpeg_webp_png(tmp_path):
    spec = ThumbnailSpec.youtube("Export")
    for fmt in ("PNG", "JPEG", "WEBP"):
        dest = tmp_path / f"t.{fmt.lower()}"
        out = render_and_export(
            spec.model_copy(update={"output_format": fmt}), dest)
        assert out.is_file() and out.stat().st_size > 0
        check = export_thumbnail(render_thumbnail(spec),
                                 tmp_path / f"t2.{fmt.lower()}", fmt=fmt)
        assert check.is_file()


def test_hidpi_scale_changes_pixels():
    base = render_thumbnail(ThumbnailSpec.youtube("HiDPI"))
    big = render_thumbnail(
        ThumbnailSpec.youtube("HiDPI").model_copy(update={"render_scale": 2.0}))
    assert big.image.size == (2560, 1440)
    assert base.image.size == (1280, 720)

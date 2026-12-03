"""EXP-05: shared design tokens (Batch 1)."""
import pytest

from vidcraft.render import design_tokens as dt


def test_canvas_presets_youtube():
    spec = dt.CanvasSpec.from_preset("youtube_thumbnail")
    assert (spec.width, spec.height) == (1280, 720)
    left, top, right, bottom = spec.safe_box()
    assert (left, top, right, bottom) == (60, 40, 1220, 660)


def test_canvas_unknown_preset_schema_error():
    from vidcraft.domain.errors import DomainError
    with pytest.raises(DomainError) as exc:
        dt.CanvasSpec.from_preset("billboard_times_square")
    assert exc.value.payload["code"] == "SCHEMA"


def test_color_validation():
    assert dt.Color(hex="#FF0000").rgb() == (255, 0, 0)
    assert dt.Color(hex="#00FF0080").rgba() == (0, 255, 0, 128)
    with pytest.raises(Exception):
        dt.Color(hex="red")


def test_text_style_ranges():
    style = dt.TextStyle(size_px=96, outline_px=4, shadow_px=8)
    assert style.align == "center"
    with pytest.raises(Exception):
        dt.TextStyle(size_px=4)  # below minimum
    with pytest.raises(Exception):
        dt.TextStyle(outline_px=99)


def test_brand_kit_bounded():
    kit = dt.BrandKit(name="demo",
                      colors={"primary": dt.Color(hex="#FF0000")},
                      text_styles={"headline": dt.TextStyle()})
    assert kit.colors["primary"].rgb() == (255, 0, 0)
    with pytest.raises(Exception):
        dt.BrandKit(name="x", colors={f"c{i}": dt.Color(hex="#000000")
                                     for i in range(40)})


def test_resolve_font_stack_here():
    # Cross-platform stack: at least one base face must resolve on any
    # supported CI host (Linux DejaVu/Liberation, Windows Arial, mac Arial).
    stack = ["DejaVu Sans", "Liberation Sans", "Arial", "Calibri",
             "Helvetica", "Verdana", "Tahoma"]
    expected = next((face for face in stack
                     if dt.resolve_font(face) is not None), None)
    assert expected is not None  # no known base face on this host
    path, name = dt.resolve_font_stack(stack)
    assert name == expected
    assert path is not None and path.is_file()
    assert path == dt.resolve_font(expected)  # first resolvable wins


def test_resolve_unknown_face_returns_none():
    assert dt.resolve_font("No Such Face 12345 XYZ") is None
    path, name = dt.resolve_font_stack(["No Such Face 12345 XYZ"])
    assert path is None

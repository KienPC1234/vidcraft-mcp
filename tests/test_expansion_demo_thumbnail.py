"""EXP-19: end-to-end YouTube thumbnail demonstration (Batch 4 slice).

One video frame (synthetic stand-in for an extracted footage frame) +
headline + brand palette -> three editable thumbnail variants (PNG),
their JSON specs as the editable source, and a validation report.
Everything runs offline through the Pillow still pipeline.
"""
import json

from PIL import Image

from vidcraft.render.design_tokens import (
    BrandKit,
    CanvasSpec,
    Color,
    TextStyle,
)
from vidcraft.render.thumbnail import (
    ColorBackground,
    FootageBackground,
    RectLayer,
    TextLayer,
    ThumbnailSpec,
    render_and_export,
    render_thumbnail,
)


def _footage_frame() -> Image.Image:
    """Synthetic stand-in for `footage_storyboard` output (red->blue field)."""
    img = Image.new("RGBA", (640, 360))
    px = img.load()
    for y in range(360):
        for x in range(640):
            px[x, y] = (int(200 * x / 639), 40, int(200 * (1 - x / 639)), 255)
    return img


def _variants(frame: Image.Image) -> dict[str, ThumbnailSpec]:
    kit = BrandKit(name="demo-tech",
                   colors={"ink": Color(hex="#0B1526"),
                           "accent": Color(hex="#FFD34D")})
    base_style = TextStyle(size_px=104, outline_px=5, shadow_px=10)
    return {
        "bold_headline": ThumbnailSpec(
            canvas=CanvasSpec(width=1280, height=720),
            background=FootageBackground(frame_id="ep12", fit="cover",
                                         contrast=1.08),
            layers=[RectLayer(color=Color(hex="#00000080"),
                              box=(0.04, 0.60, 0.92, 0.34), radius_px=28),
                    TextLayer(text="Tôi đã TEST 30 ngày",
                              style=base_style, center_y=0.77)],
            output_format="PNG"),
        "gradient_pop": ThumbnailSpec(
            canvas=CanvasSpec(width=1280, height=720),
            background=FootageBackground(frame_id="ep12", fit="cover",
                                         brightness=-0.08),
            layers=[TextLayer(
                text="Siêu phẩm 2026 — đ ơ ư",
                style=TextStyle(size_px=120, outline_px=6, shadow_px=12,
                                fill=Color(hex="#FFFFFF"),
                                gradient_to=kit.colors["accent"]),
                center_y=0.5)],
            output_format="PNG"),
        "minimal_brand": ThumbnailSpec(
            canvas=CanvasSpec(width=1280, height=720),
            background=ColorBackground(color=kit.colors["ink"]),
            layers=[TextLayer(text="Review chân thật",
                              style=TextStyle(size_px=96),
                              center_y=0.5)],
            output_format="PNG"),
    }


def test_thumbnail_demo_three_variants(tmp_path):
    frame = _footage_frame()
    report: dict[str, object] = {"variants": []}
    for name, spec in _variants(frame).items():
        dest = tmp_path / f"{name}.png"
        out = render_and_export(spec, dest, {"ep12": frame})
        assert out.is_file() and out.stat().st_size > 0
        with Image.open(out) as check:
            assert check.size == (1280, 720) and check.format == "PNG"
        spec_path = tmp_path / f"{name}.spec.json"
        spec_path.write_text(spec.model_dump_json(indent=2), encoding="utf-8")
        # Editable source round-trips: reparse and re-render identically.
        reloaded = ThumbnailSpec.model_validate_json(
            spec_path.read_text(encoding="utf-8"))
        again = tmp_path / f"{name}.rerender.png"
        render_and_export(reloaded, again, {"ep12": frame})
        assert again.read_bytes() == out.read_bytes()
        result = render_thumbnail(spec, {"ep12": frame})
        assert isinstance(report["variants"], list)
        report["variants"].append({
            "name": name, "bytes": out.stat().st_size,
            "warnings": result.warnings, "font_faces": result.font_faces})
    report_path = tmp_path / "validation_report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    assert len(report["variants"]) == 3  # type: ignore[arg-type]

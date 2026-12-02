"""EXP-06: thumbnail templates + A/B variants."""
import pytest
from PIL import Image

from vidcraft.render.design_tokens import BrandKit, Color
from vidcraft.render.thumbnail import FootageBackground, render_thumbnail
from vidcraft.render.thumbnails import templates as T


def _frame():
    return Image.new("RGBA", (640, 360), (30, 120, 200, 255))


def test_all_templates_render_1280():
    frames = {"footage": _frame()}
    for name in T.TEMPLATE_NAMES:
        spec = T.build_template(name, "Đánh giá chi tiết đ ơ ư",
                                **({"guest": "Khách mời"} if name == "podcast"
                                   else {}))
        result = render_thumbnail(spec, frames
                                  if isinstance(spec.background,
                                                FootageBackground) else None)
        assert result.image.size == (1280, 720), name
    with pytest.raises(ValueError):
        T.build_template("nope", "x")


def test_make_variants_headline_palette_crop():
    base = T.product_review("Base giá tốt")
    variants = T.make_variants(base, headlines=["Mới 2026", "Rẻ bất ngờ"],
                               palettes=["#4DA3FF"], crops=["fit"])
    assert len(variants) == 5  # base + 2 headlines + palette + crop
    texts = [next(layer.text for layer in v.layers
                  if layer.kind == "text") for v in variants]
    assert texts[0] == "Base giá tốt" and texts[1] == "Mới 2026"
    assert variants[0] is base
    for variant in variants[1:]:
        out = render_thumbnail(variant, {"footage": _frame()})
        assert out.image.size == (1280, 720)


def test_variants_reject_bad_crop_and_brand_kit():
    base = T.product_review("Base")
    with pytest.raises(ValueError):
        T.make_variants(base, crops=["stretch"])
    kit = BrandKit(name="demo", colors={"accent": Color(hex="#00FFAA")})
    tinted = T.apply_brand_kit(base, kit)
    assert tinted.layers[1].style.gradient_to.hex == "#00FFAA"  # type: ignore[union-attr]
    # Base spec untouched (variants are deep copies).
    assert base.layers[1].style.gradient_to.hex == "#FFD34D"  # type: ignore[union-attr]


def test_templates_deterministic():
    a = T.gaming_highlight("Highlight đêm nay")
    b = T.gaming_highlight("Highlight đêm nay")
    assert a.model_dump_json() == b.model_dump_json()

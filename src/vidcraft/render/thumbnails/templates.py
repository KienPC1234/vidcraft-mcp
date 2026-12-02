"""Reusable thumbnail templates + A/B variants (EXP-06).

Seven parameterized builders (product review, tech tutorial, gaming,
explainer, podcast, news, travel) over the shared ``ThumbnailSpec`` schema —
no hardcoded one-off example. ``make_variants`` derives creative alternatives
(headline / crop / palette / emphasis swaps) from one base spec. Variants are
alternatives, never CTR predictions.
"""
from __future__ import annotations

from typing import Any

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
)

TEMPLATE_NAMES = (
    "product_review",
    "tech_tutorial",
    "gaming_highlight",
    "explainer",
    "podcast",
    "news",
    "travel",
)


def _base(headline: str, **kwargs: Any) -> ThumbnailSpec:
    spec = ThumbnailSpec(canvas=CanvasSpec(width=1280, height=720), **kwargs)
    return spec


def product_review(headline: str, *, frame_id: str = "footage",
                   accent: str = "#FFD34D") -> ThumbnailSpec:
    spec = _base(headline,
                 background=FootageBackground(frame_id=frame_id, fit="cover",
                                              contrast=1.06))
    spec.layers = [
        RectLayer(color=Color(hex="#000000B2"),
                  box=(0.04, 0.58, 0.92, 0.36), radius_px=28),
        TextLayer(text=headline,
                  style=TextStyle(size_px=104, outline_px=4, shadow_px=8,
                                  gradient_to=Color(hex=accent)),
                  center_y=0.76),
    ]
    return spec


def tech_tutorial(headline: str, *, frame_id: str = "footage",
                  accent: str = "#4DA3FF") -> ThumbnailSpec:
    spec = _base(headline,
                 background=FootageBackground(frame_id=frame_id, fit="cover",
                                              brightness=-0.06))
    spec.layers = [
        RectLayer(color=Color(hex="#0B1526D9"), box=(0.0, 0.0, 0.46, 1.0)),
        TextLayer(text=headline,
                  style=TextStyle(size_px=92, align="left",
                                  outline_px=3, shadow_px=6,
                                  fill=Color(hex="#FFFFFF"),
                                  gradient_to=Color(hex=accent)),
                  center_x=0.25, box_width=0.40, center_y=0.5),
    ]
    return spec


def gaming_highlight(headline: str, *, frame_id: str = "footage") -> ThumbnailSpec:
    spec = _base(headline,
                 background=FootageBackground(frame_id=frame_id, fit="cover",
                                              contrast=1.15, brightness=0.04))
    spec.layers = [
        TextLayer(text=headline,
                  style=TextStyle(size_px=132, outline_px=8, shadow_px=14,
                                  fill=Color(hex="#FFFFFF"),
                                  gradient_to=Color(hex="#FF4D6D")),
                  center_y=0.5),
    ]
    return spec


def explainer(headline: str, *, accent: str = "#7CFFB2") -> ThumbnailSpec:
    spec = _base(headline, background=ColorBackground(
        color=Color(hex="#101826")))
    spec.layers = [
        RectLayer(color=Color(hex=accent + "22")
                  if len(accent) == 7 else Color(hex="#7CFFB222"),
                  box=(0.06, 0.10, 0.88, 0.80), radius_px=36),
        TextLayer(text=headline, style=TextStyle(size_px=100),
                  center_y=0.5),
    ]
    return spec


def podcast(headline: str, *, frame_id: str = "footage",
            guest: str = "") -> ThumbnailSpec:
    spec = _base(headline,
                 background=FootageBackground(frame_id=frame_id, fit="cover",
                                              brightness=-0.10))
    layers: list = [
        TextLayer(text=headline, style=TextStyle(size_px=88),
                  center_y=0.30),
    ]
    if guest:
        layers.append(TextLayer(text=guest,
                                style=TextStyle(size_px=56,
                                                fill=Color(hex="#FFD34D")),
                                center_y=0.78))
    spec.layers = layers
    return spec


def news(headline: str, *, accent: str = "#FF3B30") -> ThumbnailSpec:
    spec = _base(headline, background=ColorBackground(
        color=Color(hex="#8E0E00")))
    spec.layers = [
        RectLayer(color=Color(hex="#FFFFFF"), box=(0.06, 0.12, 0.30, 0.10),
                  radius_px=6),
        TextLayer(text="TIN NÓNG", style=TextStyle(size_px=54,
                                                  fill=Color(hex="#8E0E00")),
                  center_x=0.21, center_y=0.17, box_width=0.30),
        TextLayer(text=headline, style=TextStyle(size_px=96),
                  center_y=0.58),
        RectLayer(color=Color(hex=accent), box=(0.0, 0.90, 1.0, 0.10)),
    ]
    return spec


def travel(headline: str, *, frame_id: str = "footage") -> ThumbnailSpec:
    spec = _base(headline,
                 background=FootageBackground(frame_id=frame_id, fit="cover",
                                              contrast=1.10, brightness=0.06))
    spec.layers = [
        TextLayer(text=headline,
                  style=TextStyle(size_px=112, outline_px=6, shadow_px=12,
                                  fill=Color(hex="#FFFFFF")),
                  center_y=0.82),
    ]
    return spec


BUILDERS: dict[str, Any] = {
    "product_review": product_review,
    "tech_tutorial": tech_tutorial,
    "gaming_highlight": gaming_highlight,
    "explainer": explainer,
    "podcast": podcast,
    "news": news,
    "travel": travel,
}


def build_template(name: str, headline: str, **kwargs: Any) -> ThumbnailSpec:
    """Build a named template (unknown names raise ``ValueError``)."""
    try:
        builder = BUILDERS[name]
    except KeyError:
        raise ValueError(f"unknown template {name!r}; "
                         f"use one of {sorted(BUILDERS)}") from None
    return builder(headline, **kwargs)


def make_variants(spec: ThumbnailSpec, *,
                  headlines: list[str] | None = None,
                  palettes: list[str] | None = None,
                  crops: list[str] | None = None) -> list[ThumbnailSpec]:
    """Derive A/B variants: headline / palette / crop (fit) swaps.

    Returns at least the base spec. Palette swaps re-tint the first
    gradient found in text layers; crop swaps flip footage ``fit``.
    """
    variants = [spec]
    for text in headlines or []:
        clone = spec.model_copy(deep=True)
        for layer in clone.layers:
            if isinstance(layer, TextLayer):
                layer.text = text
                break
        variants.append(clone)
    for color in palettes or []:
        clone = spec.model_copy(deep=True)
        for layer in clone.layers:
            if isinstance(layer, TextLayer) \
                    and layer.style.gradient_to is not None:
                layer.style.gradient_to = Color(hex=color)
                break
        variants.append(clone)
    for fit in crops or []:
        if fit not in ("cover", "fit"):
            raise ValueError("crops must be cover|fit")
        clone = spec.model_copy(deep=True)
        if isinstance(clone.background, FootageBackground):
            clone.background = clone.background.model_copy(
                update={"fit": fit})
            variants.append(clone)
    return variants


def apply_brand_kit(spec: ThumbnailSpec, kit: BrandKit) -> ThumbnailSpec:
    """Re-tint a spec from a brand kit (first two colors -> gradients)."""
    clone = spec.model_copy(deep=True)
    colors = list(kit.colors.values())
    if not colors:
        return clone
    for layer in clone.layers:
        if isinstance(layer, TextLayer):
            layer.style.gradient_to = colors[0]
    return clone

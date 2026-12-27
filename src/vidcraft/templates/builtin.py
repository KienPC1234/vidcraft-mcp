"""10 built-in production templates (P04).

Every template is declarative and compiles to standard typed timeline ops.
All ten support 9:16, 16:9 and 1:1; complex templates fall back to the minimal
``clean_tutorial`` profile when optional capabilities are unavailable.
"""
from __future__ import annotations

from typing import Any

from vidcraft.render.design_tokens import Color
from vidcraft.templates.schema import (
    SUPPORTED_ASPECTS,
    TemplateAudioComponent,
    TemplateCaptionComponent,
    TemplateFallback,
    TemplateMotionComponent,
    TemplatePalette,
    TemplateParam,
    TemplateSpec,
    TemplateTitleComponent,
)

_CAPTION_CHOICES = [
    "caption.punchy_vi", "caption.clean", "caption.karaoke",
    "caption.cinematic", "caption.news", "caption.corporate",
    "caption.product", "caption.lower_third",
]

_FALLBACK_BASIC = TemplateFallback(
    aspect="16:9", template_id="clean_tutorial",
    caption_style="caption.clean", on_missing_capabilities="fallback",
)

_BASE_CAPS: list[Any] = ["timeline", "text", "captions"]
_FULL_CAPS: list[Any] = [
    "timeline", "text", "captions", "overlay", "motion", "audio",
    "palette", "font_fallback",
]


def _p(
    *,
    caption_style: str,
    caption_size: int,
    headline: str,
    caption_text: str,
    title_size: int,
    motion_intensity: float = 0.5,
    loudness: float = -14.0,
    accent: str = "#FFB020",
) -> dict[str, TemplateParam]:
    return {
        "caption_style": TemplateParam(
            type="enum", default=caption_style, choices=_CAPTION_CHOICES,
            label="Caption style",
            description="Caption preset id rendered by the ASS caption engine.",
        ),
        "caption_size": TemplateParam(
            type="integer", default=caption_size, min=24, max=140,
            label="Caption size", description="Caption font size in canvas pixels.",
        ),
        "title_text": TemplateParam(
            type="string", default=headline, label="Title text",
            description="Headline/title text; empty hides the title layer.",
        ),
        "caption_text": TemplateParam(
            type="string", default=caption_text, label="Sample caption",
            description="Default caption text when no caption cues are supplied.",
        ),
        "show_title": TemplateParam(
            type="boolean", default=True, label="Show title",
            description="Add the template headline layer.",
        ),
        "title_size": TemplateParam(
            type="integer", default=title_size, min=28, max=220,
            label="Title size", description="Title font size in canvas pixels.",
        ),
        "motion_intensity": TemplateParam(
            type="number", default=motion_intensity, min=0.0, max=1.0,
            step=0.05, label="Motion intensity",
            description="Scales entrance/fade animation strength (0 disables).",
        ),
        "font_stack": TemplateParam(
            type="string", default="DejaVu Sans, Noto Sans, Be Vietnam Pro",
            label="Font stack",
            description="Ordered Vietnamese-capable font fallback chain.",
        ),
        "lang": TemplateParam(
            type="string", default="vi", label="Language tag",
            description="BCP-47 language tag stored on generated captions.",
        ),
        "accent_color": TemplateParam(
            type="color", default=accent, label="Accent color",
            description="Template accent color; brand kit colors override it.",
        ),
        "safe_margin_px": TemplateParam(
            type="integer", default=0, min=0, max=80, label="Safe margin",
            description="Extra inset inside the canvas title-safe box.",
        ),
        "loudness_lufs": TemplateParam(
            type="number", default=loudness, min=-30.0, max=-8.0, step=0.5,
            label="Loudness target (LUFS)",
            description="Master loudness target written by the audio preset.",
        ),
        "watermark_enabled": TemplateParam(
            type="boolean", default=True, label="Brand overlay",
            description="Wire brand-kit logo/watermark overlays when configured.",
        ),
        "karaoke_highlight": TemplateParam(
            type="enum", default="sweep", choices=["sweep", "instant"],
            label="Karaoke highlight",
            description="Word highlight mode for timed karaoke captions.",
        ),
    }


def _example(headline: str, caption: str, *, karaoke: bool = False) -> dict[str, Any]:
    captions: list[dict[str, Any]] = [
        {"text": caption, "start_sec": 0.0, "end_sec": 2.4, "lang": "vi"},
        {"text": "Hôm nay mình chia sẻ một mẹo quay dựng thật đơn giản.",
         "start_sec": 2.4, "end_sec": 4.8, "lang": "vi"},
    ]
    if karaoke:
        captions[0]["words"] = [
            {"text": "Xin", "start_ms": 0, "end_ms": 260},
            {"text": "chào", "start_ms": 260, "end_ms": 520},
            {"text": "Việt", "start_ms": 520, "end_ms": 820},
            {"text": "Nam", "start_ms": 820, "end_ms": 1120},
            {"text": "yêu", "start_ms": 1120, "end_ms": 1420},
            {"text": "thương", "start_ms": 1420, "end_ms": 1820},
        ]
    return {
        "title": headline,
        "captions": captions,
        "brand_kit": {
            "name": "sample",
            "colors": {"accent": "#FFB020", "text": "#FFFFFF"},
            "fonts": ["DejaVu Sans", "Noto Sans", "Be Vietnam Pro"],
        },
    }


def _palette(background: str, surface: str, accent: str,
             accent_alt: str, text: str = "#FFFFFF",
             muted: str = "#9AA4B2", outline: str = "#000000") -> TemplatePalette:
    return TemplatePalette(
        background=Color(hex=background), surface=Color(hex=surface),
        accent=Color(hex=accent), accent_alt=Color(hex=accent_alt),
        text=Color(hex=text), muted=Color(hex=muted),
        outline=Color(hex=outline),
    )


def _spec(
    *,
    id: str,
    name: str,
    description: str,
    category: str,
    palette: TemplatePalette,
    caption: TemplateCaptionComponent,
    title: TemplateTitleComponent,
    motion: TemplateMotionComponent,
    audio: TemplateAudioComponent,
    params: dict[str, TemplateParam],
    example: dict[str, Any],
    caps: list[Any] | None = None,
    fallback: TemplateFallback = _FALLBACK_BASIC,
    watermark: str = "logo",
    version: str = "1.0.0",
) -> TemplateSpec:
    return TemplateSpec(
        id=id, name=name, version=version, description=description,
        category=category, tags=[category, "p04", "creator"],
        supported_aspects=list(SUPPORTED_ASPECTS),
        required_capabilities=list(caps or _FULL_CAPS),
        params=params, fallback=fallback, palette=palette,
        caption=caption, title=title, motion=motion, audio=audio,
        watermark=watermark,  # type: ignore[arg-type]
        example_inputs=example,
    )


_BASIC_FALLBACK = TemplateFallback(
    aspect="16:9", template_id="corporate_minimal",
    caption_style="caption.clean", on_missing_capabilities="fallback",
)

BUILTIN_TEMPLATES: list[TemplateSpec] = [
    _spec(
        id="talking_head_pro",
        name="Talking Head Pro",
        description="Clean creator talking-head layout with a strong headline, "
                    "bottom captions, subtle fade motion and voice-over ducking.",
        category="creator",
        palette=_palette("#0B1220", "#141D2E", "#FFB020", "#38BDF8"),
        caption=TemplateCaptionComponent(style_id="caption.punchy_vi",
                                         position="bottom", outline_px=4),
        title=TemplateTitleComponent(style_id="caption.punchy_vi",
                                     position="top", size_px=82,
                                     fill_key="accent"),
        motion=TemplateMotionComponent(preset="fade", intensity=0.45,
                                       fade_in_frames=8, fade_out_frames=8),
        audio=TemplateAudioComponent(loudness_target_lufs=-14.0, ducking=True,
                                     music_tracks=["A2"]),
        params=_p(caption_style="caption.punchy_vi", caption_size=70,
                  headline="Nói chuyện trước ống kính tự tin hơn",
                  caption_text="Ngày 1 ở Đà Lạt — đ ơ ư ă â ê ô",
                  title_size=82, motion_intensity=0.45, accent="#FFB020"),
        example=_example("Nói chuyện trước ống kính tự tin hơn",
                         "Ngày 1 ở Đà Lạt — đ ơ ư ă â ê ô"),
    ),
    _spec(
        id="viral_shorts",
        name="Viral Shorts",
        description="High-energy vertical-first shorts style with bold pop "
                    "captions, top hook title and punchy accent palette.",
        category="shorts",
        palette=_palette("#09090B", "#18181B", "#FF2D87", "#22D3EE"),
        caption=TemplateCaptionComponent(style_id="caption.punchy_vi",
                                         position="center", outline_px=5),
        title=TemplateTitleComponent(style_id="caption.punchy_vi",
                                     position="top", size_px=96),
        motion=TemplateMotionComponent(preset="pop", intensity=0.8,
                                       fade_in_frames=4, fade_out_frames=4),
        audio=TemplateAudioComponent(loudness_target_lufs=-13.0, ducking=True,
                                     music_tracks=["A2"]),
        params=_p(caption_style="caption.punchy_vi", caption_size=86,
                  headline="3 mẹo quay video triệu view",
                  caption_text="Xem hết video để bỏ lỡ tiếc lắm nha!",
                  title_size=96, motion_intensity=0.8, loudness=-13.0,
                  accent="#FF2D87"),
        example=_example("3 mẹo quay video triệu view",
                         "Xem hết video để bỏ lỡ tiếc lắm nha!"),
    ),
    _spec(
        id="podcast_clips",
        name="Podcast Clips",
        description="Conversation-first clip layout with clean lower-third "
                    "name plates and balanced dialogue audio.",
        category="podcast",
        palette=_palette("#120E1F", "#211A35", "#A3E635", "#C084FC"),
        caption=TemplateCaptionComponent(style_id="caption.clean",
                                         position="bottom", outline_px=2),
        title=TemplateTitleComponent(style_id="caption.lower_third",
                                     position="bottom", size_px=56),
        motion=TemplateMotionComponent(preset="slide_up", intensity=0.4,
                                       fade_in_frames=6, fade_out_frames=6),
        audio=TemplateAudioComponent(loudness_target_lufs=-16.0, ducking=True,
                                     music_tracks=["A2"]),
        params=_p(caption_style="caption.clean", caption_size=58,
                  headline="Tập 12 — Kể chuyện nghề sáng tạo",
                  caption_text="Mình nghĩ điều quan trọng nhất là kiên trì.",
                  title_size=56, motion_intensity=0.4, loudness=-16.0,
                  accent="#A3E635"),
        example=_example("Tập 12 — Kể chuyện nghề sáng tạo",
                         "Mình nghĩ điều quan trọng nhất là kiên trì."),
        watermark="both",
    ),
    _spec(
        id="vietnamese_karaoke",
        name="Vietnamese Karaoke",
        description="Vietnamese karaoke captions with timed word highlight, "
                    "diacritic-safe wrapping and bright stage palette.",
        category="karaoke",
        palette=_palette("#071A2B", "#0E2A47", "#F472B6", "#38BDF8"),
        caption=TemplateCaptionComponent(style_id="caption.karaoke",
                                         position="bottom", outline_px=5,
                                         karaoke=True),
        title=TemplateTitleComponent(style_id="caption.karaoke",
                                     position="center", size_px=76),
        motion=TemplateMotionComponent(preset="pop", intensity=0.6,
                                       fade_in_frames=4, fade_out_frames=6),
        audio=TemplateAudioComponent(loudness_target_lufs=-12.0, ducking=False),
        params=_p(caption_style="caption.karaoke", caption_size=78,
                  headline="Xin chào Việt Nam yêu thương",
                  caption_text="Xin chào Việt Nam yêu thương",
                  title_size=76, motion_intensity=0.6, loudness=-12.0,
                  accent="#F472B6"),
        example=_example("Xin chào Việt Nam yêu thương",
                         "Xin chào Việt Nam yêu thương", karaoke=True),
        watermark="logo",
    ),
    _spec(
        id="clean_tutorial",
        name="Clean Tutorial",
        description="Minimal tutorial layout: crisp white captions, calm "
                    "blue accents and no motion dependency (safe fallback).",
        category="tutorial",
        palette=_palette("#F8FAFC", "#E2E8F0", "#2563EB", "#0EA5E9",
                         text="#0F172A", muted="#475569"),
        caption=TemplateCaptionComponent(style_id="caption.clean",
                                         position="bottom", outline_px=2),
        title=TemplateTitleComponent(style_id="caption.clean",
                                     position="top", size_px=64),
        motion=TemplateMotionComponent(preset="fade", intensity=0.2,
                                       fade_in_frames=6, fade_out_frames=6),
        audio=TemplateAudioComponent(loudness_target_lufs=-16.0, ducking=False),
        params=_p(caption_style="caption.clean", caption_size=56,
                  headline="Hướng dẫn nhanh từng bước",
                  caption_text="Bước 1: chọn nguyên liệu tươi và rửa sạch.",
                  title_size=64, motion_intensity=0.2, loudness=-16.0,
                  accent="#2563EB"),
        example=_example("Hướng dẫn nhanh từng bước",
                         "Bước 1: chọn nguyên liệu tươi và rửa sạch."),
        caps=list(_BASE_CAPS), fallback=_BASIC_FALLBACK,
    ),
    _spec(
        id="product_showcase",
        name="Product Showcase",
        description="Premium product reveal template with gold accents, bold "
                    "center hook and logo + watermark corners.",
        category="commerce",
        palette=_palette("#0B0A08", "#1C1915", "#F5C451", "#E5E7EB",
                         text="#FFFDF7", muted="#A8A29E"),
        caption=TemplateCaptionComponent(style_id="caption.product",
                                         position="bottom", outline_px=4),
        title=TemplateTitleComponent(style_id="caption.product",
                                     position="center", size_px=92),
        motion=TemplateMotionComponent(preset="pop", intensity=0.65,
                                       fade_in_frames=5, fade_out_frames=8),
        audio=TemplateAudioComponent(loudness_target_lufs=-14.0, ducking=True,
                                     music_tracks=["A2"]),
        params=_p(caption_style="caption.product", caption_size=64,
                  headline="Sản phẩm mới — trải nghiệm ngay",
                  caption_text="Thiết kế gọn nhẹ, chất liệu cao cấp.",
                  title_size=92, motion_intensity=0.65, accent="#F5C451"),
        example=_example("Sản phẩm mới — trải nghiệm ngay",
                         "Thiết kế gọn nhẹ, chất liệu cao cấp."),
        watermark="both",
    ),
    _spec(
        id="cinematic_travel",
        name="Cinematic Travel",
        description="Filmic travel storytelling with airy captions, teal and "
                    "warm palette, gentle fades and full-frame overlays.",
        category="travel",
        palette=_palette("#07110F", "#10221E", "#F59E0B", "#14B8A6",
                         text="#F8FAFC", muted="#94A3B8"),
        caption=TemplateCaptionComponent(style_id="caption.cinematic",
                                         position="bottom", outline_px=1),
        title=TemplateTitleComponent(style_id="caption.cinematic",
                                     position="center", size_px=72),
        motion=TemplateMotionComponent(preset="ken_burns", intensity=0.35,
                                       fade_in_frames=12, fade_out_frames=16),
        audio=TemplateAudioComponent(loudness_target_lufs=-16.0, ducking=True,
                                     music_tracks=["A2"]),
        params=_p(caption_style="caption.cinematic", caption_size=54,
                  headline="Đà Lạt — sáng sớm trong sương",
                  caption_text="Những con dốc nhỏ dẫn ra hồ thanh bình.",
                  title_size=72, motion_intensity=0.35, loudness=-16.0,
                  accent="#F59E0B"),
        example=_example("Đà Lạt — sáng sớm trong sương",
                         "Những con dốc nhỏ dẫn ra hồ thanh bình."),
        watermark="watermark",
    ),
    _spec(
        id="faceless_story",
        name="Faceless Story",
        description="Narrated faceless story template with clean readable "
                    "captions, dramatic red accent and slide-up text motion.",
        category="story",
        palette=_palette("#0C0C0D", "#1A1A1D", "#EF4444", "#F97316",
                         text="#FAFAFA", muted="#A1A1AA"),
        caption=TemplateCaptionComponent(style_id="caption.clean",
                                         position="center", outline_px=3),
        title=TemplateTitleComponent(style_id="caption.punchy_vi",
                                     position="top", size_px=74),
        motion=TemplateMotionComponent(preset="slide_up", intensity=0.5,
                                       fade_in_frames=8, fade_out_frames=10),
        audio=TemplateAudioComponent(loudness_target_lufs=-15.0, ducking=True,
                                     music_tracks=["A2"]),
        params=_p(caption_style="caption.clean", caption_size=62,
                  headline="Câu chuyện đêm khuya",
                  caption_text="Có một người đã đi qua cơn mưa ấy một mình.",
                  title_size=74, motion_intensity=0.5, loudness=-15.0,
                  accent="#EF4444"),
        example=_example("Câu chuyện đêm khuya",
                         "Có một người đã đi qua cơn mưa ấy một mình."),
        watermark="logo",
    ),
    _spec(
        id="news_explainer",
        name="News Explainer",
        description="Explainer news card style with high-contrast lower-third "
                    "titles, compact captions and trustworthy navy/red palette.",
        category="news",
        palette=_palette("#0A1020", "#17213A", "#DC2626", "#3B82F6",
                         text="#F8FAFC", muted="#CBD5E1"),
        caption=TemplateCaptionComponent(style_id="caption.news",
                                         position="bottom", outline_px=4),
        title=TemplateTitleComponent(style_id="caption.lower_third",
                                     position="bottom", size_px=52),
        motion=TemplateMotionComponent(preset="fade", intensity=0.3,
                                       fade_in_frames=5, fade_out_frames=5),
        audio=TemplateAudioComponent(loudness_target_lufs=-14.0, ducking=True,
                                     music_tracks=["A2"]),
        params=_p(caption_style="caption.news", caption_size=48,
                  headline="Bản tin nhanh hôm nay",
                  caption_text="Chính phủ công bố kế hoạch phát triển mới.",
                  title_size=52, motion_intensity=0.3, accent="#DC2626"),
        example=_example("Bản tin nhanh hôm nay",
                         "Chính phủ công bố kế hoạch phát triển mới."),
        watermark="both",
    ),
    _spec(
        id="corporate_minimal",
        name="Corporate Minimal",
        description="Restrained corporate look: slate/blue palette, compact "
                    "clean captions and zero decorative motion (safe fallback).",
        category="corporate",
        palette=_palette("#FFFFFF", "#F1F5F9", "#1D4ED8", "#0F766E",
                         text="#0F172A", muted="#475569"),
        caption=TemplateCaptionComponent(style_id="caption.corporate",
                                         position="bottom", outline_px=2),
        title=TemplateTitleComponent(style_id="caption.corporate",
                                     position="top", size_px=56),
        motion=TemplateMotionComponent(preset="none", intensity=0.0,
                                       fade_in_frames=0, fade_out_frames=0),
        audio=TemplateAudioComponent(loudness_target_lufs=-16.0, ducking=False),
        params=_p(caption_style="caption.corporate", caption_size=50,
                  headline="Giải pháp tối ưu cho doanh nghiệp",
                  caption_text="Tăng hiệu quả vận hành với quy trình rõ ràng.",
                  title_size=56, motion_intensity=0.0, loudness=-16.0,
                  accent="#1D4ED8"),
        example=_example("Giải pháp tối ưu cho doanh nghiệp",
                         "Tăng hiệu quả vận hành với quy trình rõ ràng."),
        caps=list(_BASE_CAPS),
        fallback=TemplateFallback(
            aspect="16:9", template_id="clean_tutorial",
            caption_style="caption.clean", on_missing_capabilities="fallback",
        ),
        watermark="logo",
    ),
]

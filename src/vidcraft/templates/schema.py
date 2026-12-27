"""Versioned creator template schema (P04).

A ``TemplateSpec`` is declarative: metadata, supported aspects, required
capabilities, bounded params with defaults/ranges, fallback behavior, style
components (palette/text/caption/motion/audio), and example inputs. It
compiles to standard typed ``timeline_patch`` ops via
:mod:`vidcraft.templates.compiler`; nothing here touches disk or the network.
"""
from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from vidcraft.render.design_tokens import Color

Aspect = Literal["9:16", "16:9", "1:1"]
TemplateCapability = Literal[
    "timeline", "text", "captions", "overlay", "motion", "audio",
    "palette", "font_fallback",
]
KNOWN_CAPABILITIES: frozenset[str] = frozenset({
    "timeline", "text", "captions", "overlay", "motion", "audio",
    "palette", "font_fallback",
})
SUPPORTED_ASPECTS: tuple[Aspect, ...] = ("9:16", "16:9", "1:1")
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_]{1,63}$")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
_HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")


class TemplateParam(BaseModel):
    """One bounded template parameter with default and UI metadata."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["string", "number", "integer", "boolean", "enum", "color"]
    default: Any
    label: str = ""
    description: str = ""
    min: float | None = None
    max: float | None = None
    step: float | None = None
    choices: list[Any] | None = None

    @model_validator(mode="after")
    def _validate_schema(self) -> "TemplateParam":
        if self.type == "enum":
            if not self.choices:
                raise ValueError("enum param requires non-empty choices")
        elif self.choices is not None:
            raise ValueError("choices is only valid for enum params")
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError("param min must be <= max")
        if self.step is not None and self.step <= 0:
            raise ValueError("param step must be > 0")
        self.validate_value(self.default)
        return self

    def validate_value(self, value: Any) -> Any:
        """Validate + normalize one override/default value, else ValueError."""
        kind = self.type
        if kind == "boolean":
            if not isinstance(value, bool):
                raise ValueError("must be a boolean")
            return value
        if kind == "integer":
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError("must be an integer")
            val: float | int = value
        elif kind == "number":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError("must be a number")
            val = float(value)
        elif kind == "string":
            if not isinstance(value, str) or len(value) > 4000:
                raise ValueError("must be a string (max 4000 chars)")
            return value
        elif kind == "color":
            if not isinstance(value, str) or not _HEX_RE.match(value):
                raise ValueError("must be #RRGGBB or #RRGGBBAA")
            return Color(hex=value).hex
        elif kind == "enum":
            choices = list(self.choices or [])
            if value not in choices:
                raise ValueError(f"must be one of {choices}")
            return value
        else:  # pragma: no cover - Literal exhaustiveness
            raise ValueError(f"unknown param type {kind!r}")
        if self.min is not None and float(val) < float(self.min):
            raise ValueError(f"must be >= {self.min}")
        if self.max is not None and float(val) > float(self.max):
            raise ValueError(f"must be <= {self.max}")
        return int(val) if kind == "integer" else float(val)


class TemplatePalette(BaseModel):
    """Default template palette; brand-kit colors override matching roles."""

    model_config = ConfigDict(extra="forbid")

    background: Color = Field(default_factory=lambda: Color(hex="#0B0F17"))
    surface: Color = Field(default_factory=lambda: Color(hex="#151B26"))
    accent: Color = Field(default_factory=lambda: Color(hex="#FFB020"))
    accent_alt: Color = Field(default_factory=lambda: Color(hex="#00C2FF"))
    text: Color = Field(default_factory=lambda: Color(hex="#FFFFFF"))
    muted: Color = Field(default_factory=lambda: Color(hex="#9AA4B2"))
    outline: Color = Field(default_factory=lambda: Color(hex="#000000"))

    def hex_map(self) -> dict[str, str]:
        return {
            "background": self.background.hex,
            "surface": self.surface.hex,
            "accent": self.accent.hex,
            "accent_alt": self.accent_alt.hex,
            "text": self.text.hex,
            "muted": self.muted.hex,
            "outline": self.outline.hex,
        }


class TemplateCaptionComponent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    style_id: str = "caption.punchy_vi"
    position: Literal["top", "center", "bottom"] = "bottom"
    max_lines: int = Field(default=3, ge=1, le=5)
    outline_px: int = Field(default=4, ge=0, le=12)
    karaoke: bool = False
    uppercase: bool = False


class TemplateTitleComponent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    style_id: str = "caption.punchy_vi"
    position: Literal["top", "center", "bottom"] = "top"
    size_px: int = Field(default=84, ge=24, le=240)
    max_lines: int = Field(default=2, ge=1, le=4)
    fill_key: str = "text"


class TemplateMotionComponent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preset: Literal["none", "fade", "pop", "slide_up", "ken_burns"] = "fade"
    intensity: float = Field(default=0.5, ge=0.0, le=1.0)
    fade_in_frames: int = Field(default=8, ge=0, le=60)
    fade_out_frames: int = Field(default=8, ge=0, le=60)


class TemplateAudioComponent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    loudness_target_lufs: float = Field(default=-14.0, ge=-30.0, le=-8.0)
    true_peak: float = Field(default=-1.5, ge=-9.0, le=-0.1)
    ducking: bool = True
    voice_track: str = "A1"
    music_tracks: list[str] = Field(default_factory=lambda: ["A2"])
    duck_threshold_db: float = Field(default=-20.0, ge=-60.0, le=0.0)
    duck_ratio: float = Field(default=8.0, ge=1.0, le=20.0)


class TemplateFallback(BaseModel):
    """Declarative compatibility fallback for aspect/capability gaps."""

    model_config = ConfigDict(extra="forbid")

    aspect: Aspect = "16:9"
    template_id: str = "clean_tutorial"
    caption_style: str = "caption.punchy_vi"
    on_missing_capabilities: Literal["fallback", "reject"] = "fallback"


class TemplateSpec(BaseModel):
    """Versioned production template definition."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = "1.0"
    id: str
    name: str = Field(min_length=2, max_length=80)
    version: str = "1.0.0"
    description: str = Field(default="", max_length=2000)
    category: str = Field(default="creator", max_length=48)
    tags: list[str] = Field(default_factory=list, max_length=24)
    supported_aspects: list[Aspect] = Field(min_length=1)
    required_capabilities: list[TemplateCapability] = Field(min_length=1)
    params: dict[str, TemplateParam] = Field(default_factory=dict, max_length=32)
    fallback: TemplateFallback = Field(default_factory=TemplateFallback)
    palette: TemplatePalette = Field(default_factory=TemplatePalette)
    caption: TemplateCaptionComponent = Field(default_factory=TemplateCaptionComponent)
    title: TemplateTitleComponent = Field(default_factory=TemplateTitleComponent)
    motion: TemplateMotionComponent = Field(default_factory=TemplateMotionComponent)
    audio: TemplateAudioComponent = Field(default_factory=TemplateAudioComponent)
    watermark: Literal["none", "logo", "watermark", "both"] = "logo"
    example_inputs: dict[str, Any] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def _id_shape(cls, value: str) -> str:
        if not _ID_RE.match(value):
            raise ValueError("id must match ^[a-z0-9][a-z0-9_]{1,63}$")
        return value

    @field_validator("version")
    @classmethod
    def _version_shape(cls, value: str) -> str:
        if not _VERSION_RE.match(value):
            raise ValueError("version must be MAJOR.MINOR.PATCH")
        return value

    @field_validator("supported_aspects")
    @classmethod
    def _aspects_unique(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("supported_aspects must be unique")
        return value

    @field_validator("required_capabilities")
    @classmethod
    def _caps_unique(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("required_capabilities must be unique")
        unknown = set(value) - KNOWN_CAPABILITIES
        if unknown:
            raise ValueError(f"unknown capability(ies): {sorted(unknown)}")
        return value

    @field_validator("params")
    @classmethod
    def _param_names(cls, value: dict[str, TemplateParam]) -> dict[str, TemplateParam]:
        for name in value:
            if not re.match(r"^[a-z][a-z0-9_]{0,47}$", name):
                raise ValueError(f"invalid param name {name!r}")
        return value

    def param_defaults(self) -> dict[str, Any]:
        return {name: param.default for name, param in self.params.items()}


class CompatibilityResult(BaseModel):
    """Result of aspect + capability compatibility resolution."""

    requested_template_id: str
    effective_template_id: str
    requested_aspect: str
    effective_aspect: str
    requested_capabilities: list[str]
    required_capabilities: list[str]
    missing_capabilities: list[str] = Field(default_factory=list)
    compatible: bool = True
    fallback_used: bool = False
    aspect_fallback_used: bool = False
    template_fallback_used: bool = False
    warnings: list[str] = Field(default_factory=list)


class CompileContext(BaseModel):
    """Inputs needed to compile a template into typed timeline ops."""

    project_id: str = "preview"
    revision: int = 1
    canvas_width: int = 1080
    canvas_height: int = 1920
    fps_num: int = 30
    fps_den: int = 1
    duration_frames: int = 90
    aspect: str | None = None
    instance_id: str = "default"
    overrides: dict[str, Any] = Field(default_factory=dict)
    brand_kit: Any | None = None
    captions: list[Any] = Field(default_factory=list)
    capabilities: list[str] | None = None
    available_assets: list[str] | None = None
    logo_asset_id: str = ""
    watermark_asset_id: str = ""
    existing_tracks: list[dict[str, Any]] = Field(default_factory=list)
    project_duration_frames: int = 0


class CompilationResult(BaseModel):
    """Deterministic template compilation output."""

    template_id: str
    template_name: str
    template_version: str
    schema_version: str = "1.0"
    instance_id: str
    aspect: str
    effective_params: dict[str, Any] = Field(default_factory=dict)
    compatibility: CompatibilityResult
    components: dict[str, Any] = Field(default_factory=dict)
    ops: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    preview: dict[str, Any] = Field(default_factory=dict)
    manifest: dict[str, Any] = Field(default_factory=dict)

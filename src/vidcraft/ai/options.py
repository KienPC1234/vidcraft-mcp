"""Typed, validated options for optional AI backends.

These are the single source of truth for "advanced model options": device,
compute type, decoding knobs, and embedding model identity. Backends receive
them as a Pydantic model, so a plugin cannot invent untyped kwargs and an MCP
caller gets a SCHEMA error instead of a crash deep inside torch/ctranslate2.
"""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from vidcraft.domain.language import normalize_tag

Device = Literal["auto", "cpu", "cuda"]
Task = Literal["transcribe", "translate"]
Hotword = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
_COMPUTE_TYPES = ("", "auto", "float16", "float32", "int8", "int8_float16",
                  "int8_float32", "bfloat16")


class SttSourceRange(BaseModel):
    """A bounded half-open window on the original source clock in milliseconds."""
    model_config = ConfigDict(extra="forbid", frozen=True)

    start_ms: int = Field(ge=0, strict=True)
    end_ms: int = Field(gt=0, strict=True)

    @property
    def duration_ms(self) -> int:
        return self.end_ms - self.start_ms

    @model_validator(mode="after")
    def _bounded(self) -> SttSourceRange:
        if not 0 < self.duration_ms <= 60_000:
            raise ValueError("source_range must have positive duration of at most 60000 ms")
        return self


class SttOptions(BaseModel):
    """Speech-to-text request. Defaults reproduce the pre-registry behavior."""
    model_config = ConfigDict(extra="forbid", frozen=True)

    backend: str = "auto"          # auto | faster-whisper | whisper.cpp | <plugin>
    model: str = ""                # name, preset name, or local path/dir
    device: Device = "auto"
    compute_type: str = ""         # "" = backend default (cuda f16 / cpu int8)
    language: str = ""             # BCP-47 hint; "" = auto-detect
    mixed_language: bool = False
    hotwords: list[Hotword] = Field(default_factory=list, max_length=24)
    beam_size: int = Field(default=5, ge=1, le=10)
    vad: bool = True
    vad_separate_windows: bool = False  # chunked analysis preserves distinct speech windows
    vad_threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    min_silence_ms: int = Field(default=2000, ge=0, le=10000)
    speech_pad_ms: int = Field(default=400, ge=0, le=5000)
    word_timestamps: bool = True
    temperature: float = Field(default=0.0, ge=0.0, le=1.0)
    task: Task = "transcribe"      # transcribe | translate (to English)
    initial_prompt: str = ""
    max_sec: float = Field(default=600.0, gt=0.0, le=3600.0)
    binary: str = ""               # whisper.cpp executable override

    @field_validator("language", mode="before")
    @classmethod
    def _language(cls, value):
        tag = str(value or "").strip()
        return "" if tag.casefold() in ("", "auto", "und") else normalize_tag(tag)

    @model_validator(mode="after")
    def _mixed(self):
        if self.mixed_language and self.language:
            raise ValueError("mixed_language requires automatic language detection")
        if self.language == "mul":
            raise ValueError("use mixed_language=true for multilingual speech")
        return self

    @field_validator("device", mode="before")
    @classmethod
    def _device(cls, v):
        text = str(v or "auto").strip().lower()
        if text not in ("auto", "cpu", "cuda"):
            raise ValueError("device must be auto|cpu|cuda")
        return text

    @field_validator("compute_type", mode="before")
    @classmethod
    def _compute(cls, v):
        text = str(v or "").strip().lower()
        if text not in _COMPUTE_TYPES:
            raise ValueError(f"compute_type must be one of {_COMPUTE_TYPES}")
        return text

    @field_validator("task", mode="before")
    @classmethod
    def _task(cls, v):
        text = str(v or "transcribe").strip().lower()
        if text not in ("transcribe", "translate"):
            raise ValueError("task must be transcribe|translate")
        return text

    @field_validator("backend", mode="before")
    @classmethod
    def _backend(cls, v):
        text = str(v or "auto").strip()
        return text or "auto"


class EmbedOptions(BaseModel):
    """Image/text embedding request (CLIP by default, plugins allowed)."""
    model_config = ConfigDict(extra="forbid", frozen=True)

    backend: str = "auto"          # auto | open-clip | <plugin>
    model: str = ""                # local checkpoint path or preset name
    arch: str = "ViT-B-32"         # open_clip architecture
    pretrained: str = ""           # open_clip tag/file; "" = local model path
    device: Device = "auto"
    image_size: int = Field(default=0, ge=0, le=4096)  # 0 = model default
    batch_size: int = Field(default=16, ge=1, le=256)
    normalize: bool = True
    frames_per_video: int = Field(default=8, ge=1, le=64)

    @field_validator("device", mode="before")
    @classmethod
    def _device(cls, v):
        text = str(v or "auto").strip().lower()
        if text not in ("auto", "cpu", "cuda"):
            raise ValueError("device must be auto|cpu|cuda")
        return text

    @field_validator("backend", mode="before")
    @classmethod
    def _backend(cls, v):
        text = str(v or "auto").strip()
        return text or "auto"


class DetectOptions(BaseModel):
    """Object detection request (Ultralytics YOLO by default, plugins allowed)."""
    model_config = ConfigDict(extra="forbid", frozen=True)

    backend: str = "auto"          # auto | ultralytics | <plugin>
    model: str = ""                # local .pt path or preset name
    device: Device = "auto"
    classes: list[str] = Field(default_factory=list)  # e.g. ["person"]; empty = all COCO
    conf: float = Field(default=0.25, ge=0.01, le=1.0)
    iou: float = Field(default=0.45, ge=0.01, le=1.0)
    image_size: int = Field(default=640, ge=160, le=2048)
    max_frames: int = Field(default=12, ge=1, le=128)
    min_track_gap_sec: float = Field(default=1.0, ge=0.0, le=30.0)

    @field_validator("device", mode="before")
    @classmethod
    def _device(cls, v):
        text = str(v or "auto").strip().lower()
        if text not in ("auto", "cpu", "cuda"):
            raise ValueError("device must be auto|cpu|cuda")
        return text

    @field_validator("backend", mode="before")
    @classmethod
    def _backend(cls, v):
        text = str(v or "auto").strip()
        return text or "auto"

    @field_validator("classes", mode="before")
    @classmethod
    def _classes(cls, v):
        if v is None:
            return []
        if isinstance(v, str):
            v = [c.strip() for c in v.split(",")]
        return [str(c).strip().lower() for c in v if str(c).strip()]

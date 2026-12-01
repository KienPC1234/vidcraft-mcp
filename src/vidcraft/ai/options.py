"""Typed, validated options for optional AI backends.

These are the single source of truth for "advanced model options": device,
compute type, decoding knobs, and embedding model identity. Backends receive
them as a Pydantic model, so a plugin cannot invent untyped kwargs and an MCP
caller gets a SCHEMA error instead of a crash deep inside torch/ctranslate2.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Device = Literal["auto", "cpu", "cuda"]
_COMPUTE_TYPES = ("", "auto", "float16", "float32", "int8", "int8_float16",
                  "int8_float32", "bfloat16")


class SttOptions(BaseModel):
    """Speech-to-text request. Defaults reproduce the pre-registry behavior."""
    model_config = ConfigDict(extra="forbid", frozen=True)

    backend: str = "auto"          # auto | faster-whisper | whisper.cpp | <plugin>
    model: str = ""                # name, preset name, or local path/dir
    device: Device = "auto"
    compute_type: str = ""         # "" = backend default (cuda f16 / cpu int8)
    language: str = ""             # BCP-47 hint; "" = auto-detect
    beam_size: int = Field(default=5, ge=1, le=10)
    vad: bool = True
    word_timestamps: bool = True
    temperature: float = Field(default=0.0, ge=0.0, le=1.0)
    initial_prompt: str = ""
    max_sec: float = Field(default=600.0, gt=0.0, le=3600.0)
    binary: str = ""               # whisper.cpp executable override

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

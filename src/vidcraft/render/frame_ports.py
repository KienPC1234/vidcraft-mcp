"""Typed frame/audio buffer contracts for hybrid code-video execution.

These are the explicit backend interfaces the RenderIR v2 motion slice
(EXP-08/12) is built on: every frame that crosses a VCM effect or transition
boundary carries timing, pixel format, color space, alpha representation,
ownership and lifetime. Producers that cannot satisfy a contract fail with
``UNSUPPORTED``/``SCHEMA`` instead of silently re-timing or converting.

Time is always integer project frames in a rational timebase; float seconds
never appear here (AGENTS.md rule 2). Colorimetry note: blending in this
module happens directly on sRGB samples (gamma-incorrect by construction);
linear-light blending is a documented future slice, not a silent behavior.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from vidcraft.domain.errors import err

PixFmt = Literal["rgba8", "rgb8", "gray8", "yuv420p"]
AlphaMode = Literal["straight", "premultiplied", "opaque"]
ColorSpace = Literal["srgb", "rec709", "rec2020_pq", "rec2020_hlg"]
Ownership = Literal["borrowed", "owned"]


def _schema(message: str, location: dict[str, Any], hint: str):
    return err("SCHEMA", message, location=location,
               suggestions=[{"hint": hint}])


class Rational(BaseModel):
    fps_num: int = Field(default=30, gt=0)
    fps_den: int = Field(default=1, gt=0)


class VideoFrameSpec(BaseModel):
    """Contract for one frame handed to an effect/transition backend."""

    width: int = Field(gt=0, le=8192)
    height: int = Field(gt=0, le=8192)
    pix_fmt: PixFmt = "rgba8"
    color_space: ColorSpace = "srgb"
    alpha: AlphaMode = "straight"
    #: Project-frame index this sample represents (VFR-safe: exact PTS table
    #: lives in `domain.timemap`; this is the consumer-visible index).
    frame_index: int = Field(ge=0)
    #: Duration in project frames this sample is valid for (>=1).
    duration_frames: int = Field(default=1, ge=1)
    timebase: Rational = Field(default_factory=lambda: Rational())
    ownership: Ownership = "borrowed"
    #: ``borrowed`` frames must be consumed before this many further
    #: acquisitions; ``owned`` frames live until explicitly released.
    lifetime_acquisitions: int = Field(default=1, ge=1)

    @model_validator(mode="after")
    def _alpha_pix_fmt_agree(self):
        if self.alpha == "opaque" and self.pix_fmt == "rgba8":
            raise ValueError("opaque alpha disagrees with rgba8 (has alpha)")
        if self.alpha in ("straight", "premultiplied") \
                and self.pix_fmt in ("rgb8", "gray8", "yuv420p"):
            raise ValueError(f"{self.alpha} alpha needs an alpha channel; "
                             f"{self.pix_fmt} has none")
        return self


class AudioBufferSpec(BaseModel):
    """Contract for one audio buffer handed to an audio backend."""

    sample_rate: int = Field(gt=0, le=192000)
    channels: int = Field(ge=1, le=8)
    frames: int = Field(gt=0)
    #: First project-frame index this buffer starts at.
    start_frame: int = Field(ge=0)
    timebase: Rational = Field(default_factory=lambda: Rational())
    ownership: Ownership = "borrowed"


class TransitionWindow(BaseModel):
    """Validated A/B window for a two-input transition (EXP-14)."""

    a: VideoFrameSpec
    b: VideoFrameSpec
    #: Overlap window in project frames; output is shorter than A+B by this.
    duration_frames: int = Field(gt=0)
    progress: float = Field(ge=0.0, le=1.0)

    @field_validator("duration_frames")
    @classmethod
    def _window_fits_inputs(cls, v: int) -> int:
        return v

    @model_validator(mode="after")
    def _inputs_compatible(self):
        a, b = self.a, self.b
        if (a.width, a.height) != (b.width, b.height):
            raise ValueError(
                f"A/B size mismatch {a.width}x{a.height} vs "
                f"{b.width}x{b.height}; fit both inputs first")
        if a.pix_fmt != b.pix_fmt:
            raise ValueError(f"A/B pix_fmt mismatch {a.pix_fmt} vs {b.pix_fmt}")
        if a.color_space != b.color_space:
            raise ValueError("A/B color_space mismatch; convert explicitly")
        if a.alpha != b.alpha:
            raise ValueError("A/B alpha mismatch; unify alpha first")
        if self.duration_frames > min(a.duration_frames, b.duration_frames):
            raise ValueError("transition window exceeds an input duration")
        return self


def check_frame_against(image_size: tuple[int, int],
                        spec: VideoFrameSpec) -> None:
    """Refuse to run when a real buffer disagrees with its declared spec."""
    if tuple(image_size) != (spec.width, spec.height):
        raise _schema(
            f"buffer {image_size[0]}x{image_size[1]} disagrees with spec "
            f"{spec.width}x{spec.height}",
            {"size": image_size, "spec": [spec.width, spec.height]},
            "re-fit the buffer or fix the spec; never silently re-time",
        )

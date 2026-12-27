"""Typed compact contracts for Simple MCP Mode."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class _SimpleOpBase(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SimpleAppendOp(_SimpleOpBase):
    """Append an ingested asset to the end of a track."""

    type: Literal["append"] = "append"
    asset_id: str = Field(min_length=1)
    track: Literal["video", "audio", "overlay"] = "video"
    duration_sec: float | None = Field(default=None, gt=0)
    duration_frames: int | None = Field(default=None, gt=0)
    in_sec: float | None = Field(default=None, ge=0)
    in_frames: int | None = Field(default=None, ge=0)
    clip_id: str | None = None


class SimpleInsertOp(_SimpleOpBase):
    """Insert an ingested asset at an explicit timeline timestamp or frame."""

    type: Literal["insert"] = "insert"
    asset_id: str = Field(min_length=1)
    track: Literal["video", "audio", "overlay"] = "video"
    at_sec: float | None = Field(default=None, ge=0)
    at_frames: int | None = Field(default=None, ge=0)
    duration_sec: float | None = Field(default=None, gt=0)
    duration_frames: int | None = Field(default=None, gt=0)
    in_sec: float | None = Field(default=None, ge=0)
    in_frames: int | None = Field(default=None, ge=0)
    clip_id: str | None = None


class SimpleTrimOp(_SimpleOpBase):
    """Trim a clip's timeline start/duration or source window."""

    type: Literal["trim"] = "trim"
    clip_id: str = Field(min_length=1)
    start_sec: float | None = Field(default=None, ge=0)
    start_frames: int | None = Field(default=None, ge=0)
    duration_sec: float | None = Field(default=None, gt=0)
    duration_frames: int | None = Field(default=None, gt=0)
    in_sec: float | None = Field(default=None, ge=0)
    in_frames: int | None = Field(default=None, ge=0)
    out_sec: float | None = Field(default=None, gt=0)
    out_frames: int | None = Field(default=None, gt=0)


class SimpleSplitOp(_SimpleOpBase):
    """Split a clip at a timeline timestamp or frame."""

    type: Literal["split"] = "split"
    clip_id: str = Field(min_length=1)
    at_sec: float | None = Field(default=None, gt=0)
    at_frames: int | None = Field(default=None, gt=0)


class SimpleMoveOp(_SimpleOpBase):
    """Move a clip in time or across compatible tracks."""

    type: Literal["move"] = "move"
    clip_id: str = Field(min_length=1)
    to_track_id: str | None = None
    to_sec: float | None = Field(default=None, ge=0)
    to_frames: int | None = Field(default=None, ge=0)


class SimpleRemoveOp(_SimpleOpBase):
    """Remove a clip (ripple=true closes the gap on the track)."""

    type: Literal["remove"] = "remove"
    clip_id: str = Field(min_length=1)
    ripple: bool = True


class SimpleReorderOp(_SimpleOpBase):
    """Reorder all clips sequentially on a track."""

    type: Literal["reorder"] = "reorder"
    track_id: str = "V1"
    clip_ids: list[str] = Field(min_length=2)


class SimpleTransitionOp(_SimpleOpBase):
    """Add or update a transition between two adjacent clips."""

    type: Literal["transition"] = "transition"
    left_clip_id: str = Field(min_length=1)
    right_clip_id: str = Field(min_length=1)
    effect: str = "crossfade"
    duration_sec: float | None = Field(default=None, ge=0)
    duration_frames: int | None = Field(default=None, ge=0)


class SimpleAudioGainOp(_SimpleOpBase):
    """Set static gain (dB) on an audio or video clip."""

    type: Literal["audio_gain"] = "audio_gain"
    clip_id: str = Field(min_length=1)
    gain_db: float = Field(ge=-60.0, le=24.0)


class SimpleTrackMuteOp(_SimpleOpBase):
    """Mute or unmute an audio, overlay, or adjustment track."""

    type: Literal["track_mute"] = "track_mute"
    track_id: str = "A1"
    muted: bool = True


class SimpleAddTitleOp(_SimpleOpBase):
    """Add a text overlay or title clip on a text track."""

    type: Literal["add_title"] = "add_title"
    text: str = Field(min_length=1, max_length=2000)
    start_sec: float | None = Field(default=None, ge=0)
    start_frames: int | None = Field(default=None, ge=0)
    duration_sec: float | None = Field(default=None, gt=0)
    duration_frames: int | None = Field(default=None, gt=0)
    style: str = "caption.punchy_vi"
    track_id: str = "T1"
    lang: str = "en"
    clip_id: str | None = None


class SimpleMotionOp(_SimpleOpBase):
    """Animate a clip property linearly or smoothly across its duration."""

    type: Literal["motion"] = "motion"
    clip_id: str = Field(min_length=1)
    property: Literal[
        "scale", "x", "y", "opacity", "gain", "brightness", "contrast", "saturation"
    ] = "scale"
    start_value: float
    end_value: float
    interp: Literal["linear", "hold", "smooth"] = "linear"
    mode: Literal["replace", "append"] = "replace"


class SimpleSpeedOp(_SimpleOpBase):
    """Set constant playback speed (0.25..4.0) on a clip."""

    type: Literal["speed"] = "speed"
    clip_id: str = Field(min_length=1)
    rate: float = Field(ge=0.25, le=4.0)


class SimpleRemoveSilenceOp(_SimpleOpBase):
    """Cut clip-local silence ranges ([start, end] pairs in sec or frames)."""

    type: Literal["remove_silence"] = "remove_silence"
    clip_id: str = Field(min_length=1)
    ranges_sec: list[list[float]] | None = None
    ranges_frames: list[list[int]] | None = None


class SimpleTranscriptOp(_SimpleOpBase):
    """Delete/trim video+audio+captions by transcript source ms ranges or fillers."""

    type: Literal["transcript"] = "transcript"
    asset_id: str = ""
    start_ms: int | None = None
    end_ms: int | None = None
    cue_indices: list[int] = Field(default_factory=list)
    action: Literal["delete", "trim"] = "delete"
    cleanup: Literal["none", "fillers", "repeats", "all"] = "none"
    min_confidence: float = 0.75


SimpleEditOp = Annotated[
    SimpleAppendOp
    | SimpleInsertOp
    | SimpleTrimOp
    | SimpleSplitOp
    | SimpleMoveOp
    | SimpleRemoveOp
    | SimpleReorderOp
    | SimpleTransitionOp
    | SimpleAudioGainOp
    | SimpleTrackMuteOp
    | SimpleAddTitleOp
    | SimpleMotionOp
    | SimpleSpeedOp
    | SimpleRemoveSilenceOp
    | SimpleTranscriptOp,
    Field(discriminator="type"),
]


class SimpleCaptionCue(BaseModel):
    """Timed caption cue in seconds or frames."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=2000)
    start_sec: float | None = Field(default=None, ge=0)
    end_sec: float | None = Field(default=None, gt=0)
    start_frames: int | None = Field(default=None, ge=0)
    end_frames: int | None = Field(default=None, gt=0)
    lang: str | None = None


__all__ = [
    "SimpleAddTitleOp",
    "SimpleAppendOp",
    "SimpleAudioGainOp",
    "SimpleCaptionCue",
    "SimpleEditOp",
    "SimpleInsertOp",
    "SimpleMotionOp",
    "SimpleMoveOp",
    "SimpleRemoveOp",
    "SimpleRemoveSilenceOp",
    "SimpleReorderOp",
    "SimpleSpeedOp",
    "SimpleSplitOp",
    "SimpleTrackMuteOp",
    "SimpleTransitionOp",
    "SimpleTrimOp",
    "SimpleTranscriptOp",
]

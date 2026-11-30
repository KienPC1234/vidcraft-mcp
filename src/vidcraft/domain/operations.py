"""Typed edit operations. Agents send these, never raw timeline JSON (master §7.2)."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field


class InsertClip(BaseModel):
    op: Literal["insert_clip"] = "insert_clip"
    track_id: str
    asset_id: str
    at_frame: int | None = None  # None = append
    duration_frames: int | None = None  # None = full asset (images need explicit)
    src_in: int = 0
    text: str = ""
    style_id: str = ""


class RemoveClip(BaseModel):
    op: Literal["remove_clip"] = "remove_clip"
    clip_id: str


class SplitAt(BaseModel):
    op: Literal["split_at"] = "split_at"
    clip_id: str
    at_frame: int  # project timeline frame


class TrimClip(BaseModel):
    op: Literal["trim"] = "trim"
    clip_id: str
    start_frame: int | None = None
    duration_frames: int | None = None
    src_in: int | None = None
    src_out: int | None = None


class MoveClip(BaseModel):
    op: Literal["move"] = "move_clip"
    clip_id: str
    to_track_id: str | None = None
    to_frame: int | None = None


class SetGain(BaseModel):
    op: Literal["set_gain"] = "set_gain"
    clip_id: str
    gain_db: float


class SetEffect(BaseModel):
    op: Literal["set_effect"] = "set_effect"
    clip_id: str
    effect_id: str
    params: dict = Field(default_factory=dict)


class RemoveEffect(BaseModel):
    op: Literal["remove_effect"] = "remove_effect"
    clip_id: str
    effect_id: str


class SetTransition(BaseModel):
    op: Literal["set_transition"] = "set_transition"
    left_clip_id: str
    right_clip_id: str
    effect_id: str = "transition.crossfade"
    duration_frames: int = 12


class AddText(BaseModel):
    op: Literal["add_text"] = "add_text"
    track_id: str = "T1"
    text: str
    start_frame: int = 0
    duration_frames: int = 60
    style_id: str = "caption.punchy_vi"


class ReplaceClip(BaseModel):
    op: Literal["replace_clip"] = "replace_clip"
    clip_id: str
    asset_id: str  # keep timing, swap source; handles revalidated at render


class DuplicateClip(BaseModel):
    op: Literal["duplicate_clip"] = "duplicate_clip"
    clip_id: str
    at_frame: int | None = None  # None = append after original, ripple-checked


class AddMarker(BaseModel):
    op: Literal["add_marker"] = "add_marker"
    frame: int
    label: str = ""
    color: str = "blue"


class SetSpeed(BaseModel):
    op: Literal["set_speed"] = "set_speed"
    clip_id: str
    rate: float  # 0.25..4; images always safe, video needs source handles


class SetFade(BaseModel):
    op: Literal["set_fade"] = "set_fade"
    clip_id: str
    fade_in_frames: int = 0
    fade_out_frames: int = 0


class SetTransform(BaseModel):
    op: Literal["set_transform"] = "set_transform"
    clip_id: str
    transform: dict  # {mode, x, y, scale, scale_x, scale_y, rotation_deg, flip}


class SetLock(BaseModel):
    op: Literal["set_lock"] = "set_lock"
    track_id: str
    locked: bool


class AddTrack(BaseModel):
    """Create an empty track (overlay, extra audio bus, text layer)."""
    op: Literal["add_track"] = "add_track"
    track_id: str
    type: str  # video | overlay | audio | text | adjustment


class ImageAdjust(BaseModel):
    """Non-destructive asset edit-stack op. Applied to the manifest on commit,
    validated here (ranges, known op ids). Timeline untouched."""
    op: Literal["image_adjust"] = "image_adjust"
    asset_id: str
    operations: list[dict]  # [{op: exposure|brightness|..., params...}]
    apply_mode: str = "append"  # append | replace


class ImportSrt(BaseModel):
    """Import user SRT cues. Expanded server-side to add_text ops (never ML)."""
    op: Literal["import_srt"] = "import_srt"
    track_id: str = "T1"
    path: str  # must live under approved roots
    style_id: str = "caption.punchy_vi"


class RippleDelete(BaseModel):
    """Remove a clip and close the gap: later clips on the track shift left."""
    op: Literal["ripple_delete"] = "ripple_delete"
    clip_id: str


class Slip(BaseModel):
    """Shift the source window, keep the timeline position and duration."""
    op: Literal["slip"] = "slip"
    clip_id: str
    delta_frames: int


class Slide(BaseModel):
    """Move a clip; neighbors absorb the change so total span is preserved."""
    op: Literal["slide"] = "slide"
    clip_id: str
    delta_frames: int


class Roll(BaseModel):
    """Move the shared edit point of two adjacent clips."""
    op: Literal["roll"] = "roll"
    left_clip_id: str
    right_clip_id: str
    delta_frames: int  # + extends left, - extends right


class SetEq(BaseModel):
    """Per-clip 3-band EQ + filters. dB gains, Hz cutoffs; 0 = bypass."""
    op: Literal["set_eq"] = "set_eq"
    clip_id: str
    low_db: float = 0.0
    mid_db: float = 0.0
    high_db: float = 0.0
    hp_hz: float = 0.0
    lp_hz: float = 0.0


class SetDucking(BaseModel):
    """Voice-over-music sidechain policy. Empty music_tracks clears it."""
    op: Literal["set_ducking"] = "set_ducking"
    voice_track: str = "A1"
    music_tracks: list[str] = Field(default_factory=list)
    threshold_db: float = -20.0
    ratio: float = 8.0
    attack_ms: float = 20.0
    release_ms: float = 400.0


class SetLoudness(BaseModel):
    """Single-pass loudnorm target on the master bus. enabled=False clears."""
    op: Literal["set_loudness"] = "set_loudness"
    target_lufs: float = -14.0
    true_peak: float = -1.5
    enabled: bool = True


class Keyframe(BaseModel):
    frame: int
    value: float
    interp: Literal["linear", "hold", "smooth"] = "linear"


class MotionAdd(BaseModel):
    """Keyframe animation. scale/x/y interpolate; opacity is fade-based so
    values are restricted to 0/1 endpoints (full ramps only)."""
    op: Literal["motion_add"] = "motion_add"
    clip_id: str
    property: Literal["scale", "x", "y", "opacity"]
    keyframes: list[Keyframe]
    mode: str = "append"  # append | replace


class MotionClear(BaseModel):
    op: Literal["motion_clear"] = "motion_clear"
    clip_id: str
    property: str = ""  # empty = all properties


Op = Annotated[
    InsertClip | RemoveClip | SplitAt | TrimClip | MoveClip | SetGain | SetEffect | RemoveEffect | SetTransition | AddText
    | ReplaceClip | DuplicateClip | AddMarker | SetSpeed | SetFade | SetTransform | SetLock | ImageAdjust | ImportSrt
    | RippleDelete | Slip | Slide | Roll | SetEq | SetDucking | SetLoudness | MotionAdd | MotionClear | AddTrack,
    Field(discriminator="op"),
]


class PatchRequest(BaseModel):
    project_id: str
    base_revision: int
    ops: list[Op]
    request_id: str = ""
    dry_run: bool = False

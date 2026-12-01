"""Canonical timeline models. Pydantic v2. timeline.json is the edit state (master §7)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

SCHEMA_VERSION = "3.1"

TrackType = Literal["video", "overlay", "audio", "text", "adjustment"]


class Timebase(BaseModel):
    fps_num: int = 30
    fps_den: int = 1


class Canvas(BaseModel):
    width: int = 1080
    height: int = 1920


class EffectInstance(BaseModel):
    id: str  # e.g. transition.crossfade, look.warm_vlog, caption.punchy_vi
    params: dict = Field(default_factory=dict)


class Transition(BaseModel):
    """Transition lives BETWEEN clips (master §9.5), not duplicated in/out."""

    id: str = "transition.cut"
    left_clip_id: str
    right_clip_id: str
    duration_frames: int = 0
    params: dict = Field(default_factory=dict)


class VcmRef(BaseModel):
    """Reference to an immutable, locally built code-video module (v3.6 §34).

    The timeline stores the module identity and its content hash, never the
    bundle bytes: the compiler resolves module_hash against the local build
    registry at render time. `bindings` maps module input ports to project
    asset ids; an empty string is not stored (the op clears the key instead).
    """

    module_id: str = Field(min_length=1)  # reverse-domain
    module_hash: str = Field(min_length=1)  # sha256 of the built bundle
    entrypoint: str = Field(default="scene", min_length=1)
    props: dict = Field(default_factory=dict)
    bindings: dict[str, str] = Field(default_factory=dict)  # port -> asset_id
    local_offset_frames: int = Field(default=0, ge=0)  # trim offset inside the scene


class Clip(BaseModel):
    id: str
    asset_id: str
    track_id: str
    # nested sequence mount (Batch B): exactly one of asset_id / sequence_id /
    # vcm is set on video clips. sequence range reuses src_in/src_out, counted
    # in the MOUNTED project's timebase; mount clips are pure windows (speed 1,
    # no transform/effects — styling mounts is P3, rejected at patch time).
    sequence_id: str = ""
    # code-video module mount (v3.6 §34). Exactly one source per video clip is
    # enforced at patch time (transaction), not on the model: text/audio clips
    # legitimately carry no source at all.
    vcm: VcmRef | None = None
    # source interval in source frames + source rate (VFR-safe, master §6)
    src_in: int = 0
    src_out: int = 0  # exclusive
    src_rate_num: int = 30
    src_rate_den: int = 1
    # editorial placement in project frames (integers only)
    start_frame: int = 0
    duration_frames: int = 0
    speed: float = 1.0  # 0.25..4 constant rate; images always safe, video needs handles
    speed_curve: list = Field(default_factory=list)  # [{frame, rate}] variable ramp; wins over speed
    speed_interp: str = "linear"  # linear | hold (step) for the ramp
    gain_db: float = 0.0
    fade_in_frames: int = 0  # audio bed fades, frames
    fade_out_frames: int = 0
    audio_layout: str = "stereo"  # stereo | mono | swap | invert_left | invert_right
    eq: dict = Field(default_factory=dict)  # {low,mid,high} dB + {hp,lp} Hz
    audio_space: dict = Field(default_factory=dict)  # {echo, reverb, delay_ms}: SFX send amounts, all 0 = bypass
    motion: dict = Field(default_factory=dict)  # {prop: [{frame,value,interp}]}
    masks: list = Field(default_factory=list)  # tracked masks [{id,shape,keyframes,...}]
    transform: dict = Field(default_factory=dict)  # fit/fill, x/y, scale, rotation, flip
    effects: list[EffectInstance] = Field(default_factory=list)
    text: str = ""  # only for text track
    style_id: str = ""
    font_family: str = ""  # per-clip caption face; "" = project/global stack
    words: list = Field(default_factory=list)  # [{text,start_ms,end_ms}] karaoke, clip-relative
    enabled: bool = True

    @model_validator(mode="after")
    def _vcm_excludes_other_sources(self):
        """A module clip is its own source: vcm plus asset_id/sequence_id is
        ambiguous. Only this pair is rejected here — clips with no source at
        all stay valid for text/audio, and the transaction still enforces the
        video "exactly one source" rule because assignment (replace_clip)
        bypasses validators."""
        if self.vcm is not None and (self.asset_id or self.sequence_id):
            raise ValueError(
                "VCM clips allow exactly one source: vcm cannot be combined "
                "with asset_id or sequence_id"
            )
        return self


class Track(BaseModel):
    id: str
    type: TrackType
    clips: list[Clip] = Field(default_factory=list)
    muted: bool = False
    locked: bool = False


class Project(BaseModel):
    schema_version: str = SCHEMA_VERSION
    project_id: str
    revision: int = 1
    profile_id: str = "short_vertical"
    timebase: Timebase = Field(default_factory=Timebase)
    canvas: Canvas = Field(default_factory=Canvas)
    tracks: list[Track] = Field(default_factory=list)
    transitions: list[Transition] = Field(default_factory=list)
    markers: list[dict] = Field(default_factory=list)
    # manual multicam (Batch B): [{id, clip_ids}] — angles of one take.
    # Angles share a video track and may overlap each other (only each other);
    # exactly one angle is enabled per range (enforced by group/cut ops).
    multicam_groups: list[dict] = Field(default_factory=list)
    policy_id: str = "personal_noncommercial"
    # project-level audio policy (P1): duck voice-over-music, loudness target
    audio_duck: dict = Field(default_factory=dict)  # {voice_track, music_tracks[], threshold_db, ratio, attack_ms, release_ms}
    audio_loudness: dict = Field(default_factory=dict)  # {target_lufs, true_peak}

    @model_validator(mode="before")
    @classmethod
    def _migrate_schema(cls, data):
        """3.0 -> 3.1 migration: stamp the current version, change nothing else.

        Clip.vcm already defaults to None, so old timelines load untouched.
        Unknown/newer versions are left alone (never relabel a future file).
        """
        if isinstance(data, dict) and data.get("schema_version") in (None, "", "3.0"):
            data = {**data, "schema_version": SCHEMA_VERSION}
        return data

    def track(self, track_id: str) -> Track:
        for t in self.tracks:
            if t.id == track_id:
                return t
        raise KeyError(track_id)

    def find_clip(self, clip_id: str) -> tuple[Track, Clip]:
        for t in self.tracks:
            for c in t.clips:
                if c.id == clip_id:
                    return t, c
        raise KeyError(clip_id)

    def duration_frames(self) -> int:
        end = 0
        for t in self.tracks:
            for c in t.clips:
                if c.enabled:
                    end = max(end, c.start_frame + c.duration_frames)
        return end

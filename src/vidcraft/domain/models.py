"""Canonical timeline models. Pydantic v2. timeline.json is the edit state (master §7)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from vidcraft.domain.language import DEFAULT_LANG, LanguageTag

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
    # "vcm" is the browser-HTML VCM runtime; "remotion" is the optional
    # experimental adapter. Both share the .vcm package/trust contract.
    backend: Literal["vcm", "remotion"] = "vcm"
    props: dict = Field(default_factory=dict)
    bindings: dict[str, str] = Field(default_factory=dict)  # port -> asset_id
    local_offset_frames: int = Field(default=0, ge=0)  # trim offset inside the scene


class MatteRef(BaseModel):
    """Reference to an alpha or luma track-matte asset driving an overlay clip."""

    asset_id: str = Field(min_length=1)
    mode: Literal["alpha", "alpha_inv", "luma", "luma_inv"] = "luma"
    src_in: int = Field(default=0, ge=0)
    feather_px: float = Field(default=0.0, ge=0.0, le=128.0)
    enabled: bool = True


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
    # Speech cleanup: {engine: rnnoise|spectral, model: voice, strength: 0..1,
    # highpass_hz: 0..300}. Empty = bypass. rnnoise uses the bundled local
    # model (CPU, no torch); spectral is FFmpeg afftdn (no model).
    audio_clean: dict = Field(default_factory=dict)
    motion: dict = Field(default_factory=dict)  # {prop: [{frame,value,interp}]}
    masks: list = Field(default_factory=list)  # tracked masks [{id,shape,keyframes,...}]
    matte: MatteRef | None = None
    transform: dict = Field(default_factory=dict)  # fit/fill, x/y, scale, rotation, flip
    effects: list[EffectInstance] = Field(default_factory=list)
    text: str = ""  # only for text track
    lang: LanguageTag = DEFAULT_LANG
    style_id: str = ""
    font_family: str = ""  # per-clip caption face; "" = project/global stack
    words: list = Field(default_factory=list)  # [{text,start_ms,end_ms}] karaoke, clip-relative
    # Additive P04 template provenance (legacy clips default empty).
    template_instance_id: str = ""
    template_role: str = ""
    # Optional per-clip caption styling overrides set by templates
    # ({fill, outline, outline_px, size_px, font_stack, position, ...}).
    text_style: dict = Field(default_factory=dict)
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
    # Additive P04 template provenance (legacy tracks default empty).
    template_instance_id: str = ""
    template_role: str = ""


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
    # Additive P04 template + brand-kit metadata. Legacy projects load with
    # every field empty; the optional manifest mirrors these values.
    template_id: str = ""
    template_version: str = ""
    template_instance_id: str = ""
    template_aspect: str = ""
    template_params: dict = Field(default_factory=dict)
    brand_kit: dict = Field(default_factory=dict)

    @field_validator("brand_kit", mode="before")
    @classmethod
    def _coerce_legacy_brand_kit(cls, value):
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return {}
            if text.startswith("{"):
                import json
                try:
                    parsed = json.loads(text)
                    if isinstance(parsed, dict):
                        return parsed
                except Exception:  # noqa: BLE001 — keep legacy string as name
                    pass
            return {"name": text[:80]}
        return value or {}

    @field_validator("markers")
    @classmethod
    def _tag_legacy_markers(cls, markers: list[dict]) -> list[dict]:
        return [{"lang": DEFAULT_LANG, **marker} for marker in markers]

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


# ------------------------------------------------------------------ P1-05
# Strictly-typed clip styling models (master plan v3.6 §20, §26).
#
# These are ADDITIVE only: existing ``Clip`` free-form fields (``transform``,
# ``motion``, ``masks``, ``eq``, ``audio_space``, ``effects[].params``) keep
# their names and defaults. New typed inputs validate with ``extra="forbid"``
# so unknown keys are rejected at the boundary instead of being silently
# ignored. Agents should prefer these models when constructing new ops; the
# timeline transaction layer migrates them onto the legacy dict fields.


class Transform2D(BaseModel):
    """Typed 2D placement for a clip or overlay (pixels of the project canvas)."""

    model_config = ConfigDict(extra="forbid")

    x: float = 0.0
    y: float = 0.0
    scale: float = 1.0
    scale_x: float = 1.0
    scale_y: float = 1.0
    rotation_deg: float = 0.0
    flip_h: bool = False
    flip_v: bool = False
    opacity: float = Field(default=1.0, gt=0.0, le=1.0)
    fit: str = Field(default="cover")  # cover | contain | fill | none


class MotionKeyframe(BaseModel):
    """One keyframe of a motion curve (integer frame, JSON-safe value)."""

    model_config = ConfigDict(extra="forbid")

    frame: int = Field(ge=0)
    value: float | int | str | bool
    interp: Literal["linear", "hold", "smooth"] = Field(default="linear")


class MotionCurve(BaseModel):
    """Typed motion channel: ordered keyframes for one property."""

    model_config = ConfigDict(extra="forbid")

    prop: str = Field(min_length=1)  # e.g. x | y | scale | opacity
    keyframes: list[MotionKeyframe] = Field(min_length=1)
    interp_default: str = Field(default="linear")  # linear | hold | smooth


class MaskRegion(BaseModel):
    """Typed tracked/static mask region (local clip coordinates)."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    shape: str = Field(default="rect")  # rect | ellipse | polygon
    # Rect/ellipse box: [x, y, w, h]; polygon: flat [x0, y0, x1, y1, ...].
    coords: list[float] = Field(min_length=4)
    feather_px: float = Field(default=0.0, ge=0.0)
    invert: bool = False
    enabled: bool = True


class ColorGrade(BaseModel):
    """Typed per-clip color correction (deltas applied by the compositor)."""

    model_config = ConfigDict(extra="forbid")

    brightness: float = 0.0
    contrast: float = 1.0
    saturation: float = 1.0
    temperature: float = 0.0
    tint: float = 0.0
    exposure: float = 0.0


class AudioChain(BaseModel):
    """Typed per-clip audio chain (EQ + space + dynamics, all 0 = bypass)."""

    model_config = ConfigDict(extra="forbid")

    gain_db: float = 0.0
    eq_low_db: float = 0.0
    eq_mid_db: float = 0.0
    eq_high_db: float = 0.0
    hp_hz: float = 0.0
    lp_hz: float = 0.0
    echo: float = 0.0
    reverb: float = 0.0
    delay_ms: float = 0.0
    layout: str = Field(default="stereo")


class MediaBinding(BaseModel):
    """Typed media binding: a manifest port bound to a project asset.

    ``port`` names a ``media_bindings[].name`` entry of the VCM manifest;
    ``asset_id`` names a project asset whose kind must match the port type
    (``video_slot`` <- video, ``image_slot`` <- image). An empty ``asset_id``
    unbinds the port.
    """

    model_config = ConfigDict(extra="forbid")

    port: str = Field(min_length=1)
    asset_id: str = Field(default="")
    fit: str = Field(default="cover")  # cover | contain

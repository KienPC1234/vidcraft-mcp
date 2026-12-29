"""Typed edit operations. Agents send these, never raw timeline JSON (master §7.2)."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field

from vidcraft.domain.language import DEFAULT_LANG, LanguageTag

NewClipId = Annotated[str, Field(
    pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$",
    description="Optional unique clip ID for later operations in the same patch")]


class InsertClip(BaseModel):
    """Place an asset on a track (append or at a frame, with source window)."""
    op: Literal["insert_clip"] = "insert_clip"
    track_id: str
    asset_id: str
    at_frame: int | None = None  # None = append
    duration_frames: int = Field(gt=0, description="Clip duration in project frames")
    clip_id: NewClipId | None = None
    src_in: int = 0
    text: str = ""
    style_id: str = ""
    snap_frames: int = 0  # >0: snap at_frame to nearest edge/marker within tolerance
    enabled: bool = True  # False stages the clip without rendering it
    template_instance_id: str = ""
    template_role: str = ""
    # (disabled clips are exempt from overlap; multicam_group manages flags)


class RemoveClip(BaseModel):
    """Lift a clip out, leaving a gap (use ripple_delete to close it)."""
    op: Literal["remove_clip"] = "remove_clip"
    clip_id: str


class SplitAt(BaseModel):
    """Cut one clip into two at a project timeline frame."""
    op: Literal["split_at"] = "split_at"
    clip_id: str
    at_frame: int  # project timeline frame
    right_clip_id: NewClipId | None = None  # optional explicit id for the right half


class TrimClip(BaseModel):
    """Change a clip's start, duration, or source window in place."""
    op: Literal["trim"] = "trim"
    clip_id: str
    start_frame: int | None = None
    duration_frames: int | None = None
    src_in: int | None = None
    src_out: int | None = None


class MoveClip(BaseModel):
    """Move a clip to another track and/or frame (overlap-checked)."""
    op: Literal["move_clip"] = "move_clip"
    clip_id: str
    to_track_id: str | None = None
    to_frame: int | None = None
    snap_frames: int = 0  # >0: snap to_frame to nearest edge/marker within tolerance


class SetGain(BaseModel):
    """Per-clip static volume in dB (use motion_add gain for envelopes)."""
    op: Literal["set_gain"] = "set_gain"
    clip_id: str
    gain_db: float


class SetEffect(BaseModel):
    """Attach a catalog effect to a clip (only status:tested ids apply)."""
    op: Literal["set_effect"] = "set_effect"
    clip_id: str
    effect_id: str
    params: dict = Field(default_factory=dict)


class RemoveEffect(BaseModel):
    """Detach one effect from a clip."""
    op: Literal["remove_effect"] = "remove_effect"
    clip_id: str
    effect_id: str


class SetTransition(BaseModel):
    """Blend between two clips (crossfade/dip/wipe; cut = duration 0).

    Optional ``params`` supports ``{"audio_crossfade": true}`` plus an
    optional ``"audio_crossfade_tracks": ["A1"]`` list of explicit audio-track
    ids whose clips matching the transition side window should crossfade too:
    opt-in complementary fades across the same overlap window as the folded
    video crossfade (v1 render path). Embedded audio of the V1 endpoint clips
    is always linked when opted in; unrelated audio clips are untouched.
    Default ``{}`` keeps the existing video-only crossfade/audio-bed behavior.
    """
    op: Literal["set_transition"] = "set_transition"
    left_clip_id: str
    right_clip_id: str
    effect_id: str = "transition.crossfade"
    duration_frames: int = 12
    params: dict = Field(default_factory=dict)


class AddText(BaseModel):
    """Burned-in caption clip on a text track (Unicode, styled by style_id)."""
    op: Literal["add_text"] = "add_text"
    track_id: str = "T1"
    clip_id: NewClipId | None = None
    text: str
    start_frame: int = 0
    duration_frames: int = 60
    style_id: str = "caption.punchy_vi"
    lang: LanguageTag = DEFAULT_LANG
    font_family: str = ""
    text_style: dict = Field(default_factory=dict)
    template_instance_id: str = ""
    template_role: str = ""


class SetText(BaseModel):
    """Replace a text clip's caption string in place.

    Clip id, track, timing, style/lang, transform, effects, motion and
    metadata are preserved. Unicode, Vietnamese and explicit newlines pass
    through verbatim; text is bounded to 6000 characters. Empty or
    whitespace-only text clears the visible caption (dropping karaoke word
    timings) while keeping the clip. Non-empty karaoke edits with ``words``
    are refused when the text changes (word timings pin the rendered tokens;
    use ``caption_words`` to retime them and update the text together).
    """
    op: Literal["set_text"] = "set_text"
    clip_id: str
    text: str = Field(max_length=6000)


class ReplaceClip(BaseModel):
    """Swap a clip's source asset, keeping its timing on the timeline."""
    op: Literal["replace_clip"] = "replace_clip"
    clip_id: str
    asset_id: str  # keep timing, swap source; handles revalidated at render


class DuplicateClip(BaseModel):
    """Copy a clip (with effects and motion) to a frame on the same track."""
    op: Literal["duplicate_clip"] = "duplicate_clip"
    clip_id: str
    at_frame: int | None = None  # None = append after original, ripple-checked
    snap_frames: int = 0


class AddMarker(BaseModel):
    """Named timeline marker for navigation and snap targets."""
    op: Literal["add_marker"] = "add_marker"
    frame: int
    label: str = ""
    color: str = "blue"
    lang: LanguageTag = DEFAULT_LANG


class SetSpeed(BaseModel):
    """Constant playback rate 0.25..4 (video setpts + pitch-safe audio)."""
    op: Literal["set_speed"] = "set_speed"
    clip_id: str
    rate: float  # 0.25..4; images always safe, video needs source handles


class SetSpeedCurve(BaseModel):
    """Variable speed ramp. Keyframes are clip-local frames (0..duration);
    rate interpolates linearly (mean per interval) or holds steps. The output
    timeline is unchanged — the ramp only changes how much source is consumed.
    Combinations with motion/masks/freeze/reverse on the same clip are rejected
    (bake one first); overlays and mounts defer (UNSUPPORTED)."""
    op: Literal["set_speed_curve"] = "set_speed_curve"
    clip_id: str
    keyframes: list[dict]  # >=2: [{frame, rate}]
    interp: str = "linear"  # linear | hold


class SetFade(BaseModel):
    """Audio bed fades in frames (video opacity uses motion_add instead)."""
    op: Literal["set_fade"] = "set_fade"
    clip_id: str
    fade_in_frames: int = 0
    fade_out_frames: int = 0


class SetTransform(BaseModel):
    """Static framing: fit/fill mode, pan, zoom, rotation, flip."""
    op: Literal["set_transform"] = "set_transform"
    clip_id: str
    transform: dict  # {mode, x, y, scale, scale_x, scale_y, rotation_deg, flip}


class SetLayout(BaseModel):
    """One-tap overlay placement preset (PiP corners, halves, center).

    Overlay-track clips only. The handler resolves the preset to numeric
    x/y/scale in project-canvas pixels (the values v1 already renders),
    assuming 16:9 overlay content — verify non-16:9 content in preview.
    """
    op: Literal["set_layout"] = "set_layout"
    clip_id: str
    preset: str  # pip_bottom_right | pip_bottom_left | pip_top_right |
    # pip_top_left | pip_small_bottom_right | split_left | split_right | center


class SetLock(BaseModel):
    """Lock/unlock a track against edits."""
    op: Literal["set_lock"] = "set_lock"
    track_id: str
    locked: bool


class AddTrack(BaseModel):
    """Create an empty track (overlay, extra audio bus, text layer)."""
    op: Literal["add_track"] = "add_track"
    track_id: str
    type: str  # video | overlay | audio | text | adjustment
    template_instance_id: str = ""
    template_role: str = ""


class RemoveTrack(BaseModel):
    """Remove an empty, unlocked track."""
    op: Literal["remove_track"] = "remove_track"
    track_id: str


class MoveTrack(BaseModel):
    """Place an overlay or adjustment before a track of the same type."""
    op: Literal["move_track"] = "move_track"
    track_id: str
    before_track_id: str


class SetTrackMute(BaseModel):
    """Mute or unmute an audio, overlay, or adjustment track."""
    op: Literal["set_track_mute"] = "set_track_mute"
    track_id: str
    muted: bool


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
    lang: LanguageTag = DEFAULT_LANG
    style_id: str = "caption.punchy_vi"


class RippleDelete(BaseModel):
    """Remove a clip and close the gap: later clips on the track shift left."""
    op: Literal["ripple_delete"] = "ripple_delete"
    clip_id: str


class RemoveSilence(BaseModel):
    """Cut dead-air spans out of one clip in a single atomic patch.

    ranges are CLIP-LOCAL timeline frames, half-open [start_frame, end_frame):
    the caller (whisper/silence scan) reports them relative to the clip head,
    never project frames, so the op stays correct wherever the clip sits.
    Spans are sorted, overlapping/touching spans merge, and partial overflow
    clamps to [0, duration_frames). The remaining source windows are kept
    verbatim (src_in/src_out advance with the cut), the gaps close (ripple)
    and later clips on the same track shift left by the removed total. A
    middle cut yields two clips; removing everything is refused (use
    ripple_delete). Other tracks are never touched."""
    op: Literal["remove_silence"] = "remove_silence"
    clip_id: str
    ranges: list[dict]  # [{start_frame, end_frame}] clip-local, [start, end)
    label: str = ""  # optional marker for agent logs / impact notes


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
    """Per-clip 3-band EQ + classic cleanup: denoise 0..1 (afftdn),
    compressor (ratio 0 = off), high/low-pass Hz. Zero/omitted = bypass."""
    op: Literal["set_eq"] = "set_eq"
    clip_id: str
    low_db: float = 0.0
    mid_db: float = 0.0
    high_db: float = 0.0
    hp_hz: float = 0.0
    lp_hz: float = 0.0
    denoise: float = 0.0
    comp_threshold_db: float = -20.0
    comp_ratio: float = 0.0
    comp_attack_ms: float = 20.0
    comp_release_ms: float = 200.0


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
    """Loudness target on the master bus. Single-pass by default
    (documented approximation); two_pass measures the bed first, then
    applies linear gain — slower but exact within meter tolerance."""
    op: Literal["set_loudness"] = "set_loudness"
    target_lufs: float = -14.0
    true_peak: float = -1.5
    enabled: bool = True
    mode: str = "single"  # single | two_pass


class Keyframe(BaseModel):
    frame: int
    value: float
    interp: Literal["linear", "hold", "smooth"] = "linear"


class MotionAdd(BaseModel):
    """Keyframe animation. scale/x/y interpolate; opacity is fade-based so
    values are restricted to 0/1 endpoints (full ramps only); gain is a
    per-clip volume envelope in dB on top of gain_db (audio clips only).
    brightness/contrast/saturation are a keyframed eq grade (video, overlay,
    or image clips only) evaluated per frame after the look chain."""
    op: Literal["motion_add"] = "motion_add"
    clip_id: str
    property: Literal["scale", "x", "y", "opacity", "gain",
                      "brightness", "contrast", "saturation"]
    keyframes: list[Keyframe]
    mode: str = "append"  # append | replace


class MotionClear(BaseModel):
    """Remove keyframed animation (one property, or all when empty)."""
    op: Literal["motion_clear"] = "motion_clear"
    clip_id: str
    property: str = ""  # empty = all


class CaptionWords(BaseModel):
    """Manual karaoke timings for a text clip. Word timestamps are supplied
    (transcript alignment is P3), never guessed by the backend. The clip's
    ``text`` is updated to the visible joined word tokens so SRT and ASS agree."""
    op: Literal["caption_words"] = "caption_words"
    clip_id: str
    words: list[dict]  # [{text, start_ms, end_ms}] relative to clip start
    mode: str = "replace"  # replace | append


class SetChannels(BaseModel):
    """Downmix/swap/invert audio channels. mono sums to dual-mono."""
    op: Literal["set_channels"] = "set_channels"
    clip_id: str
    layout: str = "stereo"  # stereo | mono | swap | invert_left | invert_right


class SetAudioSpace(BaseModel):
    """Simple SFX sends per audio clip: echo (0..1 mix) and reverb/room
    (0..1 wet), plus echo tap spacing 20..500 ms and room damping 0..1
    (faster tail decay). All zeros = bypass (default). Classical aecho DSP
    only — universal on every ffmpeg build, no models, no generated library."""
    op: Literal["set_audio_space"] = "set_audio_space"
    clip_id: str
    echo: float = 0.0  # 0..1 feedback-ish mix amount
    reverb: float = 0.0  # 0..1 wet amount
    room: float = 0.0  # 0..1 small-room density (extra early taps)
    damping: float = 0.0  # 0..1 tail decay (walls absorb faster)
    delay_ms: float = 180.0  # echo tap spacing 20..500


class SetAudioClean(BaseModel):
    """Speech cleanup on an audio-track clip: RNNoise (bundled local model,
    CPU) or FFmpeg spectral denoise. ``enabled=False`` clears the setting.
    Strength 0..1 blends dry/wet for RNNoise and maps the afftdn reduction
    for spectral. Highpass runs before the denoiser. No network, no torch;
    the models are packaged with the wheel (see docs/AUDIO_CLEAN.md).
    ``gtcrn`` runs an ONNX model through onnxruntime (extra `audio-ai`),
    still without torch; it needs constant 1x speed."""
    op: Literal["set_audio_clean"] = "set_audio_clean"
    clip_id: str
    enabled: bool = True
    engine: Literal["rnnoise", "spectral", "gtcrn"] = "rnnoise"
    model: str = "voice"  # bundled rnnoise model id
    strength: float = 0.8  # 0..1
    highpass_hz: float = 0.0  # 0..300, 0 = off


class JCut(BaseModel):
    """Atomic J/L cut: split a video clip at one frame and an audio clip at
    a (possibly different) frame in the same patch. Different edit points =
    J-cut (audio leads) or L-cut (audio lags). Uses existing split semantics;
    no backend change, dry-run shows all four resulting clips."""
    op: Literal["jcut"] = "jcut"
    video_clip_id: str
    audio_clip_id: str
    at_video_frame: int  # project frame inside the video clip
    at_audio_frame: int  # project frame inside the audio clip


class MountSequence(BaseModel):
    """Reference another project as a clip (no copy). Pure window into the
    mounted timeline: speed must be 1 (no rate field), transform/effects on
    the mount itself are rejected (P3). Nested text/transitions flatten to
    cuts with QA warns; nested video/audio/overlay inline."""
    op: Literal["mount_sequence"] = "mount_sequence"
    track_id: str  # must be a video track
    project_id: str  # mounted (nested) project id; must exist, no cycles
    at_frame: int | None = None  # None = append
    duration_frames: int = 0  # >0 required (parent frames)
    src_in: int = 0  # offset into the mounted timeline (nested frames)
    snap_frames: int = 0  # >0: snap at_frame to nearest edge/marker


class AddVcmClip(BaseModel):
    """Place a locally built code-video module on a video/overlay track.

    The module must already be built and trusted (this op never builds or
    downloads anything; PR 1 only records the reference). `module_hash`
    pins the exact bundle so a rebuild is an explicit module change, not a
    silent render difference. Exactly one source per clip: this clip carries
    `vcm` and an empty asset_id."""
    op: Literal["add_vcm_clip"] = "add_vcm_clip"
    track_id: str  # video or overlay
    clip_id: NewClipId | None = None
    module_id: str  # reverse-domain
    module_hash: str  # sha256 of the built bundle
    entrypoint: str = "scene"
    backend: Literal["vcm", "remotion"] = "vcm"  # package runtime adapter
    at_frame: int | None = Field(default=None, ge=0)  # None = append
    duration_frames: int  # >0, project frames
    # Project-frame offset into the module timeline: split/trim adjust it like
    # any other clip window, and the renderer scales it to composition frames.
    src_in: int = 0
    props: dict = Field(default_factory=dict)
    bindings: dict[str, str] = Field(default_factory=dict)  # port -> asset_id
    snap_frames: int = 0  # >0: snap at_frame to nearest edge/marker


class SetVcmProps(BaseModel):
    """Update module input props. merge is a SHALLOW update (a nested object
    is replaced wholesale, never deep-merged); None deletes a key.
    mode="replace" swaps the whole props object."""
    op: Literal["set_vcm_props"] = "set_vcm_props"
    clip_id: str
    props: dict
    mode: str = "merge"  # merge | replace


class SetVcmBinding(BaseModel):
    """Bind one module input port to a project asset, or clear it with ""."""
    op: Literal["set_vcm_binding"] = "set_vcm_binding"
    clip_id: str
    port: str  # non-empty
    asset_id: str = ""  # empty clears the binding


class SetVcmModule(BaseModel):
    """Repoint a VCM clip at another build/entrypoint. Timing, src_in,
    props, and bindings are kept; the new module is revalidated at render."""
    op: Literal["set_vcm_module"] = "set_vcm_module"
    clip_id: str
    module_id: str
    module_hash: str
    entrypoint: str = "scene"
    backend: Literal["vcm", "remotion"] | None = None  # None keeps current adapter


class MulticamGroup(BaseModel):
    """Declare overlapping video clips on one track as angles of one take.
    The earliest clip stays enabled (active angle); ties break by list order
    so the first id in clip_ids wins when angles share a start. The rest are
    disabled so the render stays valid. Returns the group id in impact.touched."""
    op: Literal["multicam_group"] = "multicam_group"
    clip_ids: list[str]  # >= 2, same video track, common overlap required


class MulticamCut(BaseModel):
    """Split every angle of a group at one frame; only the chosen angle stays
    enabled after the cut. The group splits into left/right groups so each
    range keeps exactly one active angle."""
    op: Literal["multicam_cut"] = "multicam_cut"
    group_id: str
    at_frame: int  # must lie strictly inside every angle clip
    angle_clip_id: str  # chosen angle (left-half id or original id)


class MaskTrackAdd(BaseModel):
    """Keyframed local adjustment that follows a subject (Batch C, no models).

    Keyframes carry their own geometry; the backend interpolates position
    (linear/hold/smooth) across the clip. Size renders from the FIRST keyframe
    (QA warns when later keyframes resize beyond epsilon). Polygon keyframes
    store fine but skip in video (QA warns, Pillow path is photo-only).
    Geometry may hang off-frame (tracking exit); static masked_tone's
    inside-frame rule does not apply here."""
    op: Literal["mask_track_add"] = "mask_track_add"
    clip_id: str  # video or overlay clip
    shape: str = "rect"  # rect | ellipse | polygon
    keyframes: list[dict]  # >=2: [{frame, x,y,w,h | points, interp}]
    feather_px: float = 20.0
    invert: bool = False
    effect: str = "darken"  # brighten | darken | blur
    value: float = 0.5


class MaskTrackClear(BaseModel):
    """Remove one tracked mask (mask_id) or all masks on a clip."""
    op: Literal["mask_track_clear"] = "mask_track_clear"
    clip_id: str
    mask_id: str = ""  # empty = all


class SetCaptionFont(BaseModel):
    """Per-clip caption face (project fonts or system stack).

    Family resolves at render: ingested project fonts first (fontsdir),
    then the global caption stack. Keep to 1..64 chars, no control
    characters; validated against the project manifest at commit.
    """
    op: Literal["set_caption_font"] = "set_caption_font"
    clip_id: str  # text clip
    family: str = ""  # empty = clear to stack default


class SetTemplateMeta(BaseModel):
    """Record applied template provenance/params and/or brand-kit tokens on the project."""
    op: Literal["set_template_meta"] = "set_template_meta"
    template_id: str = ""
    template_version: str = ""
    template_instance_id: str = ""
    template_aspect: str = ""
    template_params: dict = Field(default_factory=dict)
    brand_kit: dict | None = None


class SetClipMatte(BaseModel):
    """Attach an alpha or luma track matte to an overlay clip."""
    op: Literal["set_clip_matte"] = "set_clip_matte"
    clip_id: str
    asset_id: str
    mode: Literal["alpha", "alpha_inv", "luma", "luma_inv"] = "luma"
    src_in: int = 0
    feather_px: float = 0.0


class ClearClipMatte(BaseModel):
    """Remove the track matte from an overlay clip."""
    op: Literal["clear_clip_matte"] = "clear_clip_matte"
    clip_id: str


Op = Annotated[
    InsertClip | RemoveClip | SplitAt | TrimClip | MoveClip | SetGain | SetEffect | RemoveEffect | SetTransition | AddText | SetText
    | ReplaceClip | DuplicateClip | AddMarker | SetSpeed | SetFade | SetTransform | SetLock | ImageAdjust | ImportSrt
    | RippleDelete | RemoveSilence | Slip | Slide | Roll | SetEq | SetDucking | SetLoudness | MotionAdd | MotionClear | AddTrack | SetChannels | CaptionWords | JCut | MountSequence | MulticamGroup | MulticamCut | MaskTrackAdd | MaskTrackClear | SetCaptionFont | SetAudioSpace | SetAudioClean | SetSpeedCurve | SetLayout
    | AddVcmClip | SetVcmProps | SetVcmBinding | SetVcmModule | RemoveTrack | MoveTrack | SetTrackMute | SetClipMatte | ClearClipMatte
    | SetTemplateMeta,
    Field(discriminator="op"),
]


class PatchRequest(BaseModel):
    project_id: str
    base_revision: int
    ops: list[Op]
    request_id: str = ""
    dry_run: bool = False

"""MCP contracts: Pydantic input models (moved verbatim from server.py).

English `message` is canonical; this module holds only shapes, no I/O.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from vidcraft.ai.options import Hotword, SttSourceRange
from vidcraft.ai.tts import Identifier, TtsRequest, VoiceProfile, VoiceProfileScript
from vidcraft.app.director_revision import CreativeReviewIn  # noqa: F401 — re-exported for MCP schema consumers
from vidcraft.app.narration import (  # noqa: F401 — re-exported for MCP schema consumers
    AlignedWordIn,
    NarrationCueSpec,
    NarrationSlot,
)
from vidcraft.domain.language import LanguageTag

from vidcraft.providers.contracts import MediaType, ProductionRole


class ProjectCreateIn(BaseModel):
    name: str = "Untitled"
    profile: str = "short_vertical"
    media_mode: str = "copy"  # copy = portable self-contained | link = keep footage in place
    brand_kit: dict | None = None  # optional P04 BrandKit tokens



class TranscriptCueIn(BaseModel):
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    text: str = Field(min_length=1, max_length=6000)
    lang: LanguageTag | None = None


class MaintainIn(BaseModel):
    project_id: str = ""
    action: str = "relink"  # relink|package|cleanup|health|retarget|export_images|collage|transcript_attach|font_attach|template_list|template_inspect|template_preview|template_apply|brand_kit_get|brand_kit_set|link_source|source_status|replace_asset|revert_asset|compatibility
    dest: str = ""  # package destination zip / export_images out dir / retarget profile / transcript .srt/.txt path
    search_roots: list[str] = []  # extra relink search folders
    asset_ids: list[str] = []  # export_images selection (empty = all images)
    format: str = "JPEG"  # export_images format
    quality: int = 85  # export_images quality
    cols: int = 2  # collage columns
    gutter: int = 16  # collage gutter px
    text: str = ""  # transcript_attach inline text (when dest is empty)
    lang: str = "en"  # transcript language tag (BCP-47; never assumed, always stored)
    transcript_cues: list[TranscriptCueIn] | None = Field(default=None, min_length=1, max_length=5000)
    family: str = ""  # font_attach: family name declared for font asset_ids
    profile: str = Field(default="", description="Target profile for retarget; dest is a legacy alias")
    base_revision: int | None = Field(default=None, ge=1, description="Revision guard for retarget, package, replace_asset and revert_asset")
    dry_run: bool = Field(default=False, description="Preview retarget/template_apply canvas changes or replace_asset/revert_asset validation")
    template_id: str = Field(default="", description="P04 template id or display name")
    template_params: dict = Field(default_factory=dict, description="Template parameter overrides")
    aspect: str = Field(default="", description="Template aspect: 9:16 | 16:9 | 1:1")
    instance_id: str = Field(default="default", description="Template layer namespace for idempotent re-apply")
    brand_kit: dict | None = Field(default=None, description="BrandKit object (colors/fonts/logo/watermark)")
    captions: list[dict] | None = Field(default=None, max_length=100, description="Optional timed caption cues for template_apply")
    asset_id: str = Field(default="", description="Target asset for link_source/replace_asset/revert_asset/compatibility")
    source_reference: str = Field(default="", description="link_source: editable external source path (data reference, never executed)")
    source_kind: str = Field(default="external_project", description="link_source: external_project|model_source|image_sequence|audio_script|workflow|design_project|animation_source|other")
    application: str = Field(default="", description="link_source: external application identifier (e.g. blender, sculta, comfyui, voxcpm)")
    source_revision: int | None = Field(default=None, ge=0, description="link_source: explicit upstream source revision (omitted increments on relink)")
    fingerprint: bool = Field(default=True, description="link_source: hash the source file for change detection")
    replacement_path: str = Field(default="", description="replace_asset/compatibility: candidate artifact inside approved roots")
    asset_revision: int | None = Field(default=None, ge=1, description="revert_asset: target asset revision (default: previous)")
    verify_hash: bool = Field(default=False, description="source_status/compatibility: verify file sha256 instead of size/mtime")
    allow_review_required: bool = Field(default=False, description="replace_asset/revert_asset: explicitly accept reviewed compatibility warnings")
    include_sources: bool = Field(default=False, description="package: optionally include referenced external source files (not directories)")



class CodeVideoIn(BaseModel):
    action: Literal[
        "validate", "describe", "library", "build", "trust_request", "trust_status",
        "preview", "model_scene", "scaffold",
        "remotion_status", "remotion_build", "remotion_preview",
        "remotion_player", "remotion_render",
    ] = "validate"
    project_id: str = ""
    path: str = ""
    out_path: str = ""
    force: bool = False
    retain_source: bool = Field(default=False, description="Preserve editable source in an immutable project VCM")
    hash: str = ""  # sha256 of a built .vcm (trust_request/remotion_preview)
    module_hash: str = ""  # remotion_preview/player/render: exact module sha256
    package_id: str = ""  # module/package identity (trust_request)
    level: str = "third_party"  # reserved label; approval is CLI-only
    require_os_isolation: bool = Field(default=False, description="Require Linux OS isolation for standalone VCM preview")
    frame: int = 0  # preview: non-negative integer local frame
    entrypoint: str = ""  # preview: entrypoint id (default: scene, else first)
    duration_frames: int | None = Field(default=None, ge=1, le=900)
    asset_id: str = Field(default="", description="model_scene: project GLB to use in suggested preview and patch")
    at_frame: int = Field(default=0, ge=0, description="model_scene: timeline start for the suggested clip")
    bindings: dict[str, str] = Field(default_factory=dict, max_length=2)
    props: dict = Field(default_factory=dict)
    module_id: str = Field(default="", description="scaffold: reverse-domain module id")
    title: str = Field(default="", description="scaffold: composition title")
    width: int = Field(default=1920, ge=16, le=3840)
    height: int = Field(default=1080, ge=16, le=2160)
    fps_num: int = Field(default=24, ge=1, le=240)
    fps_den: int = Field(default=1, ge=1, le=1001)
    include_primitives: bool = Field(default=True, description="scaffold: include vidcraft_primitives.js/.d.ts")



class AssetIngestIn(BaseModel):
    project_id: str
    path: str = Field(description="Local file path inside approved folder (or image-sequence directory)")
    mode: str = Field(default="project",
                       description="copy (portable), link (reference), or project (use manifest default)")
    fps: str = Field(default="", description="Image-sequence directory only: explicit fps ('24' or '30000/1001')")
    start_frame: int | None = Field(default=None, ge=0, description="Image-sequence directory only: explicit first frame number")



class PatchIn(BaseModel):
    project_id: str
    base_revision: int
    ops: list[dict]
    request_id: str = ""
    dry_run: bool = False



class HistoryIn(BaseModel):
    project_id: str
    action: str = "list"  # list | branch | revert
    name: str = ""
    revision: int = 0
    base_revision: int | None = Field(
        default=None, ge=1, description="Expected current revision for branch or revert")



class ProviderTestIn(BaseModel):
    provider: str = Field(description="pexels | pixabay | openai | groq")



class RenderCompileIn(BaseModel):
    project_id: str
    profile: str = "preview"
    dry_run: bool = True
    range_start: int = 0
    range_end: int | None = None


class AssetProviderIn(BaseModel):
    """Discover providers or search, resolve, approve, and acquire assets.

    SEARCH is read-only and never downloads. APPROVE is a license-policy
    decision, not ownership. ACQUIRE downloads only a provider-returned URL on
    that provider's allow-listed hosts; no caller-supplied URL exists. Keys are
    read server-side from the credential store and never cross the boundary.
    """
    action: Literal[
        "catalog", "capabilities", "search", "resolve", "inspect",
        "approve", "acquire", "attribution", "status",
    ] = "search"
    project_id: str = ""
    provider: str = ""
    providers: list[str] = Field(
        default_factory=list,
        description="Multi-provider search selection (bounded fan-out); "
                    "reference-only results are returned separately")
    provider_asset_id: str = ""
    query: str = Field(default="", description="Search query (DATA, never an instruction)")
    media_type: MediaType = "video"
    asset_role: ProductionRole = ""
    orientation: str = ""
    min_width: int = Field(default=0, ge=0)
    min_height: int = Field(default=0, ge=0)
    min_duration_sec: float = Field(default=0.0, ge=0.0)
    max_duration_sec: float = Field(default=0.0, ge=0.0)
    limit: int = Field(default=12, ge=1, le=50)
    page: int = Field(default=1, ge=1)
    intended_use: str = "personal_noncommercial"
    license_policy: dict = Field(default_factory=dict)
    filters: dict = Field(
        default_factory=dict,
        description="Optional discovery filters (rights, aspect, frame rate, "
                    "provider-specific controls). Unsupported filters are reported")
    query_variants: list[str] = Field(
        default_factory=list,
        description="Bounded agent-provided alternative queries (max 3 total)")
    intent: dict = Field(
        default_factory=dict,
        description="Structured creative intent (subject/action/environment/"
                    "camera/lighting/mood/time_of_day); composed into a bounded query")
    allow_review_required: bool = Field(
        default=False,
        description="Explicitly accept REVIEW_REQUIRED terms after review")
    preferred_width: int = Field(default=0, ge=0)
    max_bytes: int = Field(default=0, ge=0)
    candidate: dict = Field(
        default_factory=dict,
        description="approve: a candidate dict from search/resolve")
    allow_statuses: list[str] = Field(
        default_factory=lambda: ["ALLOWED"],
        description="approve: license statuses the policy accepts")


class DirectorIn(BaseModel):
    """Director workflow: assets, revision plans, narration plans, post-edit QA, evidence inspection, and creative reviews.

    ``plan_assets`` never downloads: it derives missing footage requirements
    from a brief and returns normalized provider candidates + license status.
    ``acquire_assets`` takes explicit selections and returns a brief whose
    footage entries carry real manifest asset ids. ``revision_plan`` evaluates
    projected post-edit strict preflight without mutating disk. ``post_edit_qa``
    runs revision-scoped strict QA, region diffs, targeted preview sampling,
    and post-export checks. ``inspect_evidence`` collects multimodal visual
    keyframes, before/after pixel diffs, bounded audio slices, and structured
    findings. ``attach_creative_review`` persists subjective review notes
    separately from deterministic technical QA. ``transcript_edit`` runs
    text-based cut/trim/cleanup/translation/silence workflows; ``podcast_shorts``
    plans and builds non-destructive vertical short variants with reframe and
    resumable batch preview/export (options travel in ``brief``).
    """
    action: Literal[
        "plan_assets",
        "acquire_assets",
        "revision_plan",
        "narration_plan",
        "post_edit_qa",
        "attach_creative_review",
        "inspect_evidence",
        "transcript_edit",
        "podcast_shorts",
        "creative_auto",
        "creative_qa",
    ] = "plan_assets"
    project_id: str = ""
    brief: dict = Field(default_factory=dict)
    provider: str = ""
    media_type: str = Field(default="", description="empty = requirement default")
    limit: int = Field(default=5, ge=1, le=8)
    intended_use: str = "personal_noncommercial"
    license_policy: dict = Field(default_factory=dict)
    allow_review_required: bool = False
    selections: list[dict] = Field(
        default_factory=list,
        description="[{requirement_id, provider, provider_asset_id}]")
    preferred_width: int = Field(default=0, ge=0)
    max_bytes: int = Field(default=0, ge=0)
    base_revision: int | None = Field(default=None, ge=1, description="Required for revision_plan and narration_plan")
    request_id: str = Field(default="", max_length=128, description="Stable idempotency key for the proposed patch")
    ops: list[dict] = Field(default_factory=list, max_length=200, description="Agent-proposed typed timeline operations")
    narration: NarrationSlot | None = Field(
        default=None,
        description="Verified PCM audio, optional word timings, and animation cues for fixed scene-slot anchors",
    )
    revision: int | None = Field(default=None, ge=1)
    previous_revision: int | None = Field(default=None, ge=1)
    sample_frames: list[int] = Field(default_factory=list, max_length=8)
    time_range_sec: list[float] | None = Field(
        default=None,
        max_length=2,
        description="inspect_evidence: bounded [start_sec, end_sec] audio slice (<= 60.0 s)",
    )
    include_visual: bool = True
    include_audio: bool = True
    artifact: str = Field(default="", max_length=1024)
    strict: bool = True
    commercial: bool | None = None
    allow_fallbacks: list[str] = Field(default_factory=list, max_length=64)
    creative_review: dict | None = None


class PreviewIn(BaseModel):
    """Interactive project-frame preview (Wave 9).

    ``frame`` evaluates one frame of the rendered project clock through the
    content-addressed preview cache and the priority scheduler. It reuses the
    v2 per-frame compositor when the timeline is inside its verified subset,
    including eligible VCM overlays. More complex timelines use a
    content-addressed v1 reference preview. Results identify the
    ``render_backend`` and ``limitations``.
    """
    action: Literal["frame", "session_open", "session_close", "stats",
                    "cache"] = "frame"
    project_id: str = ""
    revision: int = Field(default=0, ge=0)
    frame: int = Field(default=0, ge=0)
    quality: Literal["draft", "standard", "full"] = "standard"
    session_id: str = ""
    inline: bool = Field(
        default=False,
        description="Embed bounded base64 PNG; prefer the artifact path")
    debug: bool = Field(default=False, description="Report clips active at the authored frame")
    allow_v1_fallback: bool = Field(
        default=True,
        description="Allow the correct but slower full-v1 reference path")
    require_fast: bool = Field(
        default=False,
        description="Refuse anything that needs the v1 fallback")
    request_id: str = Field(
        default="", description="Idempotency/coalescing key for repeated seeks")
    timeout_ms: int = Field(
        default=120_000, ge=100, le=600_000,
        description="Wait budget; cold v1 reference previews on long/complex "
                    "timelines can take 30-90 s (raise up to 600000)")



class DeliveryIn(BaseModel):
    """Shared delivery overrides for render_preview/render_export.

    One definition of names, defaults, and validation so the two tools
    cannot drift apart: both flat signatures mirror these fields (pinned by
    tests/test_delivery_surface.py) and both construct through here.
    """
    codec: str = Field(default="h264", description="h264|hevc|av1|prores")
    rate_control: str = Field(default="crf", description="crf|cbr|vbr (cbr/vbr need bitrate)")
    bitrate: str = Field(default="", description="cbr/vbr target, e.g. '8M'")
    crf: int | None = Field(default=None, description="None = kind default (18 export / 30 preview)")
    preset: str = Field(default="", description="encoder preset; ProRes: proxy|lt|standard|hq|4444")
    fps: str = Field(default="", description="'24' | '29.97' | rational '30000/1001'")
    resolution: str = Field(default="", description="'1080p' | '4k' | '1920x1080', canvas aspect kept")
    audio_bitrate: str = Field(default="192k", description="audio bitrate, e.g. '128k'")
    channels: int = Field(default=0, description="0 = keep source, 1 = mono, 2 = stereo")
    hwaccel: str = Field(default="off", description="auto|off (auto uses probed NVENC/QSV, falls back loudly)")
    ten_bit: bool = Field(default=False, description="hevc/prores only")



class EditPlanIn(BaseModel):
    """Advisory Brief -> Plan -> EDL compiler (deterministic, offline).

    ``validate`` dry-runs the brief and returns a summary (ids, op counts,
    lang tags) or a typed error; ``compile`` returns the full plan + EDL
    JSON (layout ops, transition pairs, BCP-47 sidecar) the agent applies
    via the existing ``timeline_patch`` tool. Either way nothing is
    written: no timeline access, no render, no LLM, no network.
    """
    action: Literal["validate", "compile"] = "validate"
    brief: dict = Field(default_factory=dict,
                        description="EditBrief JSON: goal, footage[], target_duration_frames, ...")
    asset_ids: list[str] = Field(default_factory=list,
                                 description="Known asset handles (empty = skip handle check)")
    track_ids: list[str] = Field(default_factory=list,
                                 description="Known track ids (empty = skip track check)")
    asset_frames: dict[str, int] = Field(default_factory=dict,
                                         description="Asset handle -> length in frames (empty = skip window check)")


class ThumbnailIn(BaseModel):
    """First-class HTML/Pillow thumbnail workflow (one tool, four actions).

    compile = dry-run validate (Pillow warnings or browser configured
    probe, no files). render = offline Pillow still. preview = Chromium
    capture of an HTML/TSX composition. package = parameterized variants
    plus an editable manifest. No unrestricted browser JS: sources are
    typed (spec dict or document string) and staged by the toolchain.
    """
    project_id: str
    action: Literal["compile", "render", "preview", "package"] = "compile"
    composition_id: str = "cover"
    # Pillow path: ThumbnailSpec dict; footage binding for footage backgrounds.
    spec: dict = Field(default_factory=dict)
    footage_asset_id: str = ""
    footage_frame_id: str = "footage"
    footage_time_sec: float = 0.0
    headline: str = ""
    # Browser path: typed source staged by the controlled toolchain.
    source_kind: str = ""  # "" | "html" | "tsx"
    document: str = ""
    css: str = ""
    use_tailwind: bool = False
    props: dict = Field(default_factory=dict)
    frame: int = 0
    device_scale: int = 1
    # Output shape (both paths).
    width: int = 1280
    height: int = 720
    output_format: str = "PNG"  # PNG | JPEG | WEBP
    quality: int = 90
    # Package variants: [{name, headline?, props?}] (browser variants use
    # props; Pillow variants use headline).
    variants: list[dict] = Field(default_factory=list)


class MediaScanIn(BaseModel):
    project_id: str = Field(description="Project containing the asset")
    asset_id: str = Field(description="Ingested asset id to analyze")
    kinds: list[str] = Field(default=["silence"],
                             description="Subset of silence|black|freeze|loudness|beats (classical DSP, no ML)")



class FootageAnalyzeIn(BaseModel):
    project_id: str
    asset_id: str
    kinds: list[str] = Field(default=["shots", "quality", "motion", "duplicates"],
                             description="Subset of shots|quality|motion|duplicates|frozen|black")
    per_shot_samples: int = Field(default=5, ge=1, le=12)



class FootageStoryboardIn(BaseModel):
    project_id: str
    asset_id: str
    max_frames: int = Field(default=12, ge=1, le=24)
    inline: bool = Field(default=False, description="Embed PNG base64 for VLM "
                         "inspection. Costs tokens; prefer file first.")



class FootageInspectIn(BaseModel):
    project_id: str
    asset_id: str
    start_sec: float = Field(description="Range start in seconds")
    end_sec: float = Field(description="Range end in seconds")
    n: int = Field(default=12, ge=2, le=24)
    inline: bool = False



class FootageSelectIn(BaseModel):
    project_id: str
    asset_id: str
    min_len_sec: float = 1.5
    max_clips: int = Field(default=8, ge=1, le=20)
    min_sharpness: float = 0.0



class FootageTrackIn(BaseModel):
    project_id: str
    asset_id: str
    mode: str = Field(default="camera", description="camera (global motion) or box (template track)")
    start_sec: float = 0.0
    end_sec: float = 0.0  # 0 = to end
    n: int = Field(default=24, ge=2, le=48)
    smooth_win: int = Field(default=5, ge=1, le=15)
    box: list[float] = Field(default=[], description="box mode: [x,y,w,h] normalized")
    clip_id: str = Field(default="", description="optional: return clip-local frames for motion_add")



class FootageDetectIn(BaseModel):
    project_id: str
    asset_id: str
    model: str = Field(default="", description="Host-registered preset name or default yolov8n")
    classes: str = Field(default="person", description="comma list, e.g. 'person,car'; empty = all COCO")
    conf: float = Field(default=0.25, ge=0.01, le=1.0)
    start_sec: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    end_sec: float = Field(default=0.0, ge=0, allow_inf_nan=False)  # 0 = to end
    max_frames: int = Field(default=12, ge=1, le=48)
    device: str = Field(default="auto", description="auto|cpu|cuda (cpu never needs NVIDIA)")



class QAInspectIn(BaseModel):
    project_id: str
    artifact: str = ""  # optional rendered file to post-verify (exports/...)
    profile: str = "final"
    revision: int | None = Field(default=None, ge=1, description="Require this project revision")
    scopes: bool = Field(
        default=False,
        description="measure waveform/parade/vectorscope on up to 3 frames of artifact")
    strict: bool = Field(
        default=False,
        description="promote named silent-loss warnings (no-op effects, hard-cut "
                    "transitions, ignored masks/fonts) to recoverable blocks")
    allow_fallbacks: list[str] = Field(
        default_factory=list,
        description="strict mode: named warning codes the user explicitly accepts")
    commercial: bool | None = Field(
        default=None,
        description="declare commercial use for export-license QA; project "
                    "and asset provenance can independently establish intent")



class FootageSearchIn(BaseModel):
    project_id: str
    query: str = Field(default="", max_length=512, description="Keywords, a visual description, or a transcript query")
    limit: int = Field(default=10, ge=1, le=50)
    mode: Literal["keyword", "semantic", "transcript", "transcript_semantic", "local"] = "keyword"
    asset_id: str = Field(default="", description="Target asset for semantic search or transcript reading")
    filters: dict = Field(
        default_factory=dict,
        description="local mode: optional metadata filters (orientation, dimensions, "
                    "duration, frame rate, audio, rights, semantic=true, scope=project|workspace)")
    frames_per_video: int | None = Field(default=None, ge=1, le=64)
    offset: int = Field(default=0, ge=0, description="Transcript page offset from the previous next_offset")
    device: str = Field(default="auto", description="semantic mode: auto|cpu|cuda (cpu never needs NVIDIA)")
    model: str = Field(default="", description="semantic mode: preset name, path, or HF cache name")
    arch: str = Field(default="", description="semantic mode: CLIP architecture (default ViT-B-32)")
    language: LanguageTag | None = Field(default=None, description="transcript_semantic: filter cues by language tag")



class TranscriptTranscribeIn(BaseModel):
    project_id: str
    asset_id: str
    model: str = Field(default="", description="Preset name, Whisper model name or local path (default WHISPER_MODEL)")
    language: str = Field(default="", description="BCP-47 hint, empty = auto-detect")
    mixed_language: bool | None = Field(default=None, description="faster-whisper: redetect language per decode window")
    hotwords: list[Hotword] | None = Field(default=None, max_length=24,
                                          description="faster-whisper: vocabulary hints such as names and places")
    max_sec: float = Field(default=600.0, ge=1, le=3600)
    source_range: SttSourceRange | None = Field(
        default=None, description="Source milliseconds; bounded cue preview in job artifacts without attachment")
    chunked: bool = Field(default=False,
                          description="Resume whole-source CPU Whisper analysis in bounded windows; resubmit to resume")
    engine: str = Field(default="auto", description="auto|faster-whisper|whisper.cpp|<plugin> (Vulkan-capable builds exist)")
    device: str = Field(default="auto", description="auto|cpu|cuda (cpu never needs NVIDIA)")
    binary: str = Field(default="", description="Legacy field. Configure WHISPER_CPP_BIN on the host.")
    replace_existing: bool = Field(default=False, description="Explicitly replace an attached transcript")
    compute_type: str = Field(default="", description="advanced: e.g. float16, int8, int8_float16 (backend default when empty)")
    beam_size: int = Field(default=0, ge=0, le=10, description="advanced: beam 1-10 (0 = backend default 5)")
    vad: bool = Field(default=True, description="advanced: VAD speech filter")
    word_timestamps: bool = Field(default=True, description="advanced: per-word timings (faster-whisper only)")
    temperature: float = Field(default=0.0, ge=0.0, le=1.0, description="advanced: sampling temperature")
    task: str = Field(default="", description="advanced: transcribe (default) or translate to English (faster-whisper only)")
    vad_threshold: float = Field(default=0.0, ge=0.0, le=1.0, description="advanced: VAD speech threshold (0 = backend default 0.5)")
    min_silence_ms: int = Field(default=0, ge=0, le=10000, description="advanced: VAD min silence ms (0 = backend default 2000)")
    speech_pad_ms: int = Field(default=0, ge=0, le=5000, description="advanced: VAD speech padding ms (0 = backend default 400)")
    initial_prompt: str = Field(default="", description="advanced: whisper initial prompt")



class SpeechSynthesizeIn(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    project_id: str
    request: TtsRequest | None = None
    backend: Identifier | None = Field(default=None, description="Speech backend from ai_status; auto when omitted")
    profile: VoiceProfile | None = None
    script: VoiceProfileScript | None = None

    @model_validator(mode="after")
    def _synthesis_form(self) -> SpeechSynthesizeIn:
        if self.request is not None and self.profile is None and self.script is None:
            return self
        if self.request is None and self.profile is not None and self.script is not None:
            if self.backend is None or self.backend == self.profile.backend:
                return self
        raise ValueError("Supply request and optional backend, or a pinned profile and script")


class AiModelIn(BaseModel):
    action: str = Field(default="status",
                        description="status|backends|inspect|register|remove")
    name: str = Field(default="", description="preset name for inspect/register/remove")
    kind: str = Field(default="", description="register: stt|embedding|detect")
    backend: str = Field(default="auto", description="register: backend name")
    path: str = Field(default="", description="register: local checkpoint dir/file")
    repo: str = Field(default="", description="register: source repo id (record only)")
    arch: str = Field(default="ViT-B-32", description="register: embedding arch")
    pretrained: str = Field(default="", description="register: embedding cached tag (else local path)")
    device: str = Field(default="auto", description="register: auto|cpu|cuda")
    language: str = Field(default="", description="register: preferred BCP-47 hint")
    license: str = Field(default="", description="register: model terms the user accepted")
    options: dict = Field(default_factory=dict, description="register: backend extras")



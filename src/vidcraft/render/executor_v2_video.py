"""Minimal honest RenderIR v2 video path (W5-05 vertical slice).

Executes a documented SUBSET of ``RenderPlanV2``-shaped timelines to a real
mp4: rational frame scheduling, host-side source decode (images via Pillow,
video via a pooled cv2 decoder), per-frame grading delegated to the still-
stage executor (:mod:`vidcraft.render.executor_v2` — imported, never
modified), Pillow alpha overlays, cut-only concatenation, VCM frame ingest
(caller-supplied PNG bytes — this module never touches a browser), exact VFR PTS mapping when a table is supplied, audio
passthrough muxed with ``apad``/``atrim`` so A/V sync is exact by
construction, content-addressed segment caching, and cancellation/failure
cleanup that never presents partial outputs as done.

Rendering is STREAMING (Wave 8): each output frame is composed, written to
the encoder's stdin (the pipe is the backpressure boundary) and released.
Retained frame memory is O(1) in timeline length; a 1080p timeline longer
than 30 s renders without a whole-timeline frame list.

V1 (``compiler`` + ``ffmpeg_backend``) remains the delivery path: this module
adds a new file only and changes no v1 byte. Anything outside the supported
subset raises ``UNSUPPORTED``/``SCHEMA`` loudly instead of rendering wrong.

Parity matrix (v1 ``compiler`` + ``ffmpeg_backend`` vs this slice)
------------------------------------------------------------------
``SUPPORTED`` (executed, differentially tested vs v1 where noted):

* ``rational-schedule`` — exact frame list from ``(fps_num/fps_den,
  duration_frames)``; 24/25/30 fps plus 30000/1001 NTSC; mixed source rates
  via floor-mapped resampling; VFR-stamped inputs via prior-stamp mapping
  (pure timing, no browser).
* ``image-decode`` — Pillow host-side decode, cover-fit to canvas.
* ``video-decode`` — pooled cv2 host-side decode at speed 1.0, no ramp
  (one reusable capture per source; sequential reads use ``read``, small
  gaps use ``grab``, random/reverse use a frame seek; decoded frames are
  LRU-cached).
* ``vfr-pts`` — an optional exact per-source PTS table (seconds as
  ``Fraction``, from ``media.pts.scan_frame_pts``) maps output frames with
  the prior-stamp rule and timestamp-seeks with index verification. Speed
  stays 1/1 on VFR; anything else is refused (never average-mapped).
* ``color-source`` — flat ``#RRGGBB`` canvas fill (gaps).
* ``still-grade`` — per-frame ``color_correct`` (numeric
  brightness/contrast/saturation) delegated to ``executor_v2.execute_still``.
* ``overlay-full-plan`` — Pillow straight-alpha ``normal``-mode overlay over
  the full plan window (v1 parity: full-plan picture-only overlays).
* ``partial-windows`` — sub-canvas overlays at ``(dx, dy)`` with
  ``0..1`` opacity over an output-frame window (``None`` duration runs to
  the end of the plan); Pillow clips out-of-bounds windows, the base
  outside the window is untouched (v1 parity: explicit ``transform``
  x/y/scale over an ``enable=between(t,start,end)`` window, exact only
  for the static integer placement subset in ``render.plan_to_slice``).
* ``cut`` — sequential concatenation (no overlap blending).
* ``transition-crossfade`` — overlap blend through the existing CPU
  ``tx.crossfade`` with the registry endpoint contract (progress 0 = all A,
  1 = all B). Each crossfade needs an explicit positive
  ``transition_durations`` entry; output shrinks by that many frames per
  boundary (the v1 ``_apply_transitions`` overlap model). Any other
  transition id stays ``complex-transitions``/UNSUPPORTED.
* ``constant-speed`` — exact rational ``speed_num``/``speed_den`` on video
  sources (``src_in``-relative floor mapping, one rounding at the boundary).
  Float ``speed``, ``speed_curve``, ``time.reverse``/``time.freeze`` stay
  ``speed-curves``/UNSUPPORTED (floats are never the source of truth here);
  any speed on stills (color/image) is refused — stills have no time axis in
  either path (v1 loops one still).
* ``audio-gain-mute`` — per-clip linear ``gain_db`` ([-60, 24] like v1
  ``set_gain``) applied before the timeline delay; ``muted`` beds are
  skipped (all-muted renders silent). General ducking/loudnorm dicts have
  no slice representation and raise explicitly when passed.
* ``audio-duck-constant`` — constant sidechain policy over stereo
  voice+music beds (``AudioDuckPolicy``): the exact v1 chain
  (``sidechaincompress`` with ``threshold=round(10^(db/20),4)``,
  ``ratio``/``attack``/``release`` mirrored, ``amix`` normalize=0, then
  ``alimiter`` limit=0.9). AAC muxing applies the ffmpeg 9.x ``twoloop``
  coder workaround shared with v1. Needs >=1 voice and >=1 music bed; ducking under a folded
  transition stays v1 (clock semantics unmodeled).
* ``audio-loudness-single`` / ``audio-loudness-two-pass`` — v1 master bus
  (``AudioLoudnessPolicy``: ``loudnorm`` with ``LRA=11`` after the limiter;
  two-pass measures the bed first via ``scan_loudness``, then applies
  linear gain, falling back to single-pass when measurement fails — the
  v1 rule). Needs at least one audible bed.
* ``caption-static`` — static timed text (``SliceCaption``:
  non-empty text, empty karaoke ``words``, empty ``motion``) burned with
  the v1 ASS writer (``subtitle_ass.write_ass``) through libass ``ass``,
  so pixels match the v1 burn. Partial windows, karaoke and motion stay
  v1 (each refused with its own reason).
* ``vcm-ingest`` — caller-supplied PNG bytes per output frame; composited
  as full-frame overlays.
* ``vcm-placement`` — per-source ``vcm_fit: none`` pastes a smaller-than-
  canvas VCM frame at ``(vcm_dx, vcm_dy)`` instead of stretching it
  (``cover`` keeps the legacy full-frame resize); frames may span source
  boundaries (keyed by output frame, later sources win ties).
* ``audio-passthrough`` — per-clip audio extracted, delayed onto the timeline,
  mixed with ``amix``, padded/trimmed to the exact video duration, muxed with
  ``-c:v copy`` (sync exact by construction; asserted with ffprobe stream
  durations in tests).
* ``cache`` — content-addressed output cache (name hit + non-empty +
  ffprobe-decodable, else re-render).
* ``cancel-cleanup`` — ``Cancelled`` on request; partials removed, never
  presented as done (atomic publish from a staged file).

``UNSUPPORTED`` (typed ``DomainError``, never silently rendered wrong):

* ``speed-curves`` — float ``speed != 1.0``, ``speed_curve``,
  ``time.reverse``, ``time.freeze``, any speed on stills (v1 renders
  still-speed as a no-op; refusing is louder than ignoring).
* ``audio-duck`` / ``audio-loudness`` — the legacy raw-dict policies
  (``VideoSliceSpec.audio_duck``/``audio_loudness``) stay v1-only and
  raise explicitly when passed. The constant-policy subset executes
  through the typed ``duck``/``loudness`` fields instead (see
  ``audio-duck-constant`` / ``audio-loudness-single`` / two-pass above):
  the adapter sets those, never the raw dicts.
* ``complex-transitions`` — every non-crossfade overlap transition
  (``transition.*``, ``tx.*`` wipes/dips/slides), crossfade ids without a
  positive ``transition_durations`` entry, and crossfades whose overlap
  exceeds either side's handles (v1 would silently fall back to a cut).
* ``blend-modes`` — overlay ``blend`` other than ``normal`` (the slice has
  no blend field; out-of-range opacity is also reported here).
* ``motion-masks-fx`` — motion keyframes, tracked masks, clip effects outside
  the still-stage ``color_correct`` numerics, HDR tonemap/passthrough,
  deinterlace, Ken Burns zoompan.
* ``vcm-render`` — this module never stages or drives a browser; VCM pixels
  arrive as caller-supplied PNG bytes.
"""

from __future__ import annotations

import functools
import hashlib
import io
import json
import math
import subprocess
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Literal

from PIL import Image
from pydantic import BaseModel, Field

from vidcraft.domain.errors import DomainError, err
from vidcraft.domain.models import Timebase
from vidcraft.platforms import replace_file
from vidcraft.render import executor_v2, ir_v2
from vidcraft.settings import Settings
from vidcraft.storage.jobs import Cancelled

__all__ = [
    "LOUDNESS_LRA",
    "PARITY_V2VIDEO",
    "RENDERER_VERSION",
    "AudioDuckPolicy",
    "AudioLoudnessPolicy",
    "SliceAudio",
    "SliceCaption",
    "SourceDecoder",
    "VideoSliceSpec",
    "VideoSliceResult",
    "audio_duration_sec",
    "audio_start_shift",
    "check_support",
    "clear_decoder_cache",
    "composition_cache_key",
    "compose_slice_frame",
    "decode_image",
    "decode_video_frame",
    "ensure_supported",
    "frame_plan_entry",
    "frame_timestamp",
    "get_decoder",
    "map_source_frame",
    "map_source_frame_at_speed",
    "map_vfr_output_index",
    "map_vfr_stamps",
    "probe_streams",
    "render_slice",
    "render_slice_cached",
    "schedule_frames",
    "slice_frame_plan",
    "video_duration_sec",
]

#: Bump when scheduling/decode/compose/encode semantics change.
#: /4 = v2 duck/loudness/caption stages (integrated batch).
#: /5 = streaming encode (one composed frame at a time; no whole-timeline
#: frame list) + pooled decoder + exact VFR frame selection.
RENDERER_VERSION = "vidcraft-v2video/5"

#: Feature -> "supported" | "unsupported". ``check_support`` + the parity test
#: assert this table against real specs; nothing is marked supported without
#: harness proof, and v1 output is never changed to match v2. The legacy
#: ``audio-duck``/``audio-loudness`` keys stay "unsupported" (raw-dict
#: policies are refused); the proven constant-policy subsets advertise
#: under their own keys below.
PARITY_V2VIDEO: dict[str, str] = {
    "rational-schedule": "supported",
    "image-decode": "supported",
    "video-decode": "supported",
    "color-source": "supported",
    "still-grade": "supported",
    "overlay-full-plan": "supported",
    "partial-windows": "supported",
    "cut": "supported",
    "transition-crossfade": "supported",
    "constant-speed": "supported",
    "audio-gain-mute": "supported",
    "audio-duck-constant": "supported",
    "audio-loudness-single": "supported",
    "audio-loudness-two-pass": "supported",
    "caption-static": "supported",
    "vcm-ingest": "supported",
    "vcm-placement": "supported",
    "audio-passthrough": "supported",
    "cache": "supported",
    "cancel-cleanup": "supported",
    "vfr-pts": "supported",
    "speed-curves": "unsupported",
    "audio-duck": "unsupported",
    "audio-loudness": "unsupported",
    "complex-transitions": "unsupported",
    "blend-modes": "unsupported",
    "motion-masks-fx": "unsupported",
    "vcm-render": "unsupported",
}


# ---------------------------------------------------------------------------
# Spec models (new types only; no existing file touched)
# ---------------------------------------------------------------------------


class SliceSource(BaseModel):
    """One base timeline segment (concatenated in list order).

    Constant-speed sources carry ``speed_num``/``speed_den`` inside
    ``params`` (exact rational rate, default 1/1; video only — stills play
    at speed 1). Optional ``src_rate_num``/``src_rate_den`` stamps the
    source rate for mixed-rate timelines (default: the project rate, i.e.
    identity). Float ``speed``/``speed_curve``/``time.*`` effects stay
    unsupported (see ``PARITY_V2VIDEO``).
    """

    model_config = {"arbitrary_types_allowed": True}

    kind: str = Field(description="color | image | video")
    duration_frames: int = Field(gt=0)
    # color: {"color": "#RRGGBB"}; image/video: {"path": ...} (+ optional
    # {"src_in": int} source-frame offset for video).
    params: dict[str, Any] = Field(default_factory=dict)
    # Still-stage grade: numeric brightness/contrast/saturation only.
    grade: dict[str, float] = Field(default_factory=dict)
    # VCM ingest: {output_frame: PNG bytes} composited over the finished base.
    vcm_frames: dict[int, bytes] = Field(default_factory=dict)
    # VCM placement: "cover" (default) resizes to the full canvas (legacy);
    # "none" pastes the PNG at native size at (vcm_dx, vcm_dy), clipped.
    vcm_dx: int = 0
    vcm_dy: int = 0
    vcm_fit: str = "cover"
    # Exact VFR presentation timestamps (seconds, one per source frame, from
    # media.pts.scan_frame_pts). When set, ``local`` output frames map through
    # the prior-stamp rule and the decoder timestamp-seeks with verification;
    # speed must stay 1/1 (speed on irregular PTS is refused, never averaged).
    vfr_pts: list[Fraction] | None = None


class SliceOverlay(BaseModel):
    """One Pillow alpha overlay (normal mode only) over a frame window.

    The caller-decoded image pastes at native size at ``(dx, dy)`` with
    ``opacity`` scaling the alpha; Pillow clips out-of-bounds parts.
    ``[start_frame, start_frame + duration_frames)`` selects the output
    frames the overlay covers (``duration_frames=None`` runs to the end
    of the plan). Windows are the temporal bridge RenderIR v2 overlay
    nodes need (see ``render.plan_to_slice``); the pre-window slice
    composited every overlay on every frame.
    """

    model_config = {"arbitrary_types_allowed": True}

    image: Any = Field(repr=False, description="caller-decoded PIL image")
    opacity: float = 1.0
    dx: int = 0
    dy: int = 0
    start_frame: int = Field(default=0, ge=0)
    duration_frames: int | None = Field(default=None, gt=0)
    blend: str = "normal"
    flip: str = "none"
    matte_image: Any = Field(default=None, repr=False)
    matte_mode: str = "luma"
    matte_feather_px: float = 0.0


class SliceAudio(BaseModel):
    """One audio bed clip placed on the output timeline.

    ``gain_db`` ([-60, 24], like v1 ``set_gain``) applies as a linear
    volume stage before the timeline delay; ``muted`` beds are skipped
    (all-muted renders silent). No ducking/loudnorm representation exists
    here — those stay v1-only (see ``VideoSliceSpec.audio_duck``).
    """

    asset: Path
    start_frame: int = Field(ge=0)
    duration_frames: int = Field(gt=0)
    src_in_sec: float = 0.0
    gain_db: float = 0.0
    muted: bool = False
    # Duck bus (adapter-set): "voice" keys compression of "music" (v1
    # grouping: clips on the voice track vs everything else). "all" is
    # the no-duck bed. Raw specs must not mix "all" with a duck policy.
    bus: Literal["voice", "music", "all"] = "all"


class AudioDuckPolicy(BaseModel):
    """Constant sidechain-duck policy (exact v1 ``audio_duck`` mapping).

    ``threshold_db`` maps to ``threshold=round(10^(db/20),4)`` (linear
    gain, the v1 formula verbatim); ``ratio``/``attack_ms``/``release_ms``
    ride ``sidechaincompress`` as v1 passes them (float/int coercion).
    Non-numeric entries never reach the filter: the support gate refuses
    them. Needs >= 1 voice and >= 1 music bed (``SliceAudio.bus``).
    """

    voice_track: str = ""
    music_tracks: list[str] = Field(default_factory=list)
    threshold_db: float = -20.0
    ratio: float = 8.0
    attack_ms: int = 20
    release_ms: int = 400


#: Fixed LRA for the v1 master bus (``ffmpeg_backend`` hardcodes 11).
LOUDNESS_LRA = 11.0


class AudioLoudnessPolicy(BaseModel):
    """Master-bus loudness (v1 ``audio_loudness`` mapping).

    Single-pass applies ``loudnorm`` directly; two-pass measures the bed
    first (``scan_loudness``) then applies linear gain with the measured
    values, falling back to single-pass when measurement fails (the v1
    rule). LRA is fixed at 11.0 like v1; only ``single``/``two_pass``
    modes map — anything else is refused, never approximated.
    """

    target_lufs: float = -14.0
    true_peak: float = -1.5
    mode: str = "single"


class SliceCaption(BaseModel):
    """One static caption burned through libass (v1 ASS writer).

    Static only: non-empty ``text`` with empty karaoke ``words`` and empty
    ``motion``. Timing uses integer project frames.
    """

    text: str = Field(min_length=1)
    style_id: str = ""
    font_family: str = ""
    start_frame: int = Field(ge=0)
    duration_frames: int = Field(gt=0)


class VideoSliceSpec(BaseModel):
    """Everything the minimal video path needs (no timeline.json I/O)."""

    model_config = {"arbitrary_types_allowed": True}

    width: int = Field(gt=0)
    height: int = Field(gt=0)
    fps_num: int = Field(gt=0)
    fps_den: int = Field(gt=0)
    sources: list[SliceSource] = Field(min_length=1)
    overlays: list[SliceOverlay] = Field(default_factory=list)
    audio: list[SliceAudio] = Field(default_factory=list)
    # Transition between consecutive sources: "cut" concatenates; the
    # crossfade family ("crossfade" | "transition.crossfade" |
    # "tx.crossfade") blends an overlap of transition_durations[i] frames
    # through CPU tx.crossfade (output shrinks accordingly). Any other id
    # — or a crossfade with a missing/zero duration — is UNSUPPORTED.
    transitions: list[str] = Field(default_factory=list)
    transition_durations: list[int] = Field(default_factory=list)
    # v1-only audio policies: no slice representation. Non-empty values
    # raise UNSUPPORTED explicitly instead of rendering un-ducked/unlimited.
    # (Legacy raw-dict aliases; the typed adapter path uses ``duck`` /
    # ``loudness`` below — the adapter never sets these dicts.)
    audio_duck: dict[str, Any] = Field(default_factory=dict)
    audio_loudness: dict[str, Any] = Field(default_factory=dict)
    # Typed constant-policy bridge (adapter-set, differentially tested):
    # sidechain duck over voice/music buses, master-bus loudness, and
    # static captions burned through libass. None/empty = off.
    duck: AudioDuckPolicy | None = None
    loudness: AudioLoudnessPolicy | None = None
    captions: list[SliceCaption] = Field(default_factory=list)
    caption_font_paths: list[Path] = Field(default_factory=list)


class VideoSliceResult(BaseModel):
    """Render artifact + execution metadata."""

    model_config = {"arbitrary_types_allowed": True}

    path: Path
    width: int
    height: int
    fps_num: int
    fps_den: int
    frame_count: int
    duration_sec: float
    cache_hit: bool = False
    warnings: list[dict[str, Any]] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Support gate (honest limits: unsupported raises, never renders wrong)
# ---------------------------------------------------------------------------


def _unsup(code: str, message: str, **location: Any) -> Any:
    raise err("UNSUPPORTED", message, location=dict(location),
              suggestions=[{"hint": "render through v1 until a v2 stage "
                                    "consumes this feature"}])


#: Transition ids the slice executes honestly (see module docstring).
_CROSSFADE_IDS = frozenset({"crossfade", "transition.crossfade", "tx.crossfade"})
_CUT_IDS = frozenset({"cut"})


def _parse_speed(params: dict[str, Any]) -> tuple[int, int]:
    """Exact rational constant speed from params (default 1/1).

    Raises ``SCHEMA`` on non-integer or non-positive entries (bools
    rejected: they are not frame counts). Float ``speed`` is handled
    separately by the support gate — it is never the source of truth.
    """
    raw_num = params.get("speed_num", 1)
    raw_den = params.get("speed_den", 1)
    if isinstance(raw_num, bool) or isinstance(raw_den, bool):
        raise err("SCHEMA", "speed_num/speed_den must be positive integers",
                  location={"speed_num": raw_num, "speed_den": raw_den},
                  suggestions=[{"hint": "use e.g. speed_num=2, speed_den=1"}])
    try:
        num, den = int(raw_num), int(raw_den)
    except (TypeError, ValueError):
        raise err("SCHEMA", "speed_num/speed_den must be positive integers",
                  location={"speed_num": raw_num, "speed_den": raw_den},
                  suggestions=[{"hint": "use e.g. speed_num=2, speed_den=1"}]
                  ) from None
    if (isinstance(raw_num, float) and not float(raw_num).is_integer()
            or isinstance(raw_den, float) and not float(raw_den).is_integer()):
        raise err("SCHEMA", "speed_num/speed_den must be whole numbers",
                  location={"speed_num": raw_num, "speed_den": raw_den},
                  suggestions=[{"hint": "rational rates only, e.g. 1/2 not 0.5"}])
    if num <= 0 or den <= 0:
        raise err("SCHEMA", "speed_num/speed_den must be > 0",
                  location={"speed_num": raw_num, "speed_den": raw_den},
                  suggestions=[{"hint": "reverse playback is not supported"}])
    return num, den


def _parse_src_rate(params: dict[str, Any],
                    fps_num: int, fps_den: int) -> tuple[int, int]:
    """Stamped source rate from params (default: the project rate)."""
    raw_num = params.get("src_rate_num", fps_num)
    raw_den = params.get("src_rate_den", fps_den)
    if isinstance(raw_num, bool) or isinstance(raw_den, bool):
        raise err("SCHEMA", "src_rate_num/src_rate_den must be positive integers",
                  location={"src_rate_num": raw_num,
                            "src_rate_den": raw_den},
                  suggestions=[{"hint": "omit them for project-rate sources"}])
    try:
        num, den = int(raw_num), int(raw_den)
    except (TypeError, ValueError):
        raise err("SCHEMA", "src_rate_num/src_rate_den must be positive integers",
                  location={"src_rate_num": raw_num,
                            "src_rate_den": raw_den},
                  suggestions=[{"hint": "omit them for project-rate sources"}]
                  ) from None
    if num <= 0 or den <= 0:
        raise err("SCHEMA", "src_rate_num/src_rate_den must be > 0",
                  location={"src_rate_num": raw_num,
                            "src_rate_den": raw_den},
                  suggestions=[{"hint": "omit them for project-rate sources"}])
    return num, den


def _boundary_windows(spec: VideoSliceSpec) -> list[tuple[str, int]]:
    """Normalized ``(transition_id, overlap_frames)`` per source boundary.

    Best-effort ints (missing entries default to ``"cut"``/``0``); input
    validation lives in ``ensure_supported`` — this helper never raises.
    """
    n = max(0, len(spec.sources) - 1)
    out: list[tuple[str, int]] = []
    for i in range(n):
        tid = spec.transitions[i] if i < len(spec.transitions) else "cut"
        raw = spec.transition_durations[i] \
            if i < len(spec.transition_durations) else 0
        try:
            duration = int(raw) if not isinstance(raw, bool) else -1
        except (TypeError, ValueError):
            duration = -1
        out.append((str(tid), duration))
    return out


def _duck_numbers(duck: AudioDuckPolicy) -> str | None:
    """Reason when duck numerics do not map exactly (v1 coercion), else None.

    v1 passes ``threshold=round(10^(db/20),4)``, ``ratio=float(...)``,
    ``attack/release=int(...)`` straight to ``sidechaincompress``: only
    finite numbers with whole-millisecond attack/release map; anything
    else is refused, never approximated.
    """
    for name in ("threshold_db", "ratio"):
        value = getattr(duck, name)
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(float(value))):
            return f"{name} must be a finite number"
    if not float(duck.ratio) > 0:
        return "ratio must be > 0"
    for name in ("attack_ms", "release_ms"):
        value = getattr(duck, name)
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(float(value))):
            return f"{name} must be a number"
        if float(value) < 0 or not float(value).is_integer():
            return f"{name} must be a whole number >= 0"
    return None


def _check_duck_policy(spec: VideoSliceSpec,
                       unsupported: list[dict[str, Any]]) -> None:
    """Gate the constant-policy duck subset (needs voice + music buses)."""
    duck = spec.duck
    assert duck is not None
    reason = _duck_numbers(duck)
    if reason is not None:
        unsupported.append({"feature": "audio-duck", "reason": reason})
        return
    voice = [c for c in spec.audio if not c.muted and c.bus == "voice"]
    music = [c for c in spec.audio if not c.muted and c.bus == "music"]
    if not voice or not music:
        unsupported.append({
            "feature": "audio-duck",
            "reason": "needs >= 1 voice and >= 1 music bed (a policy "
                      "without both buses names no executable subset)",
        })
        return
    if [c for c in spec.audio if not c.muted and c.bus == "all"]:
        unsupported.append({
            "feature": "audio-duck",
            "reason": "unbussed ('all') beds cannot ride a duck policy; "
                      "tag every bed voice|music",
        })
        return
    for tid, d in _boundary_windows(spec):
        if tid in _CROSSFADE_IDS and d > 0:
            unsupported.append({
                "feature": "audio-duck",
                "reason": "ducking under a folded transition stays a v1 "
                          "feature (clock semantics unmodeled)",
            })
            return


def _check_loudness_policy(spec: VideoSliceSpec,
                           unsupported: list[dict[str, Any]]) -> None:
    """Gate the master-bus loudness subset (needs an audible bed)."""
    loud = spec.loudness
    assert loud is not None
    if loud.mode not in ("single", "two_pass"):
        unsupported.append({
            "feature": "audio-loudness",
            "reason": f"mode {loud.mode!r} has no v2 mapping "
                      "(single|two_pass only)",
        })
        return
    for name in ("target_lufs", "true_peak"):
        value = getattr(loud, name)
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(float(value))):
            unsupported.append({"feature": "audio-loudness",
                                "reason": f"{name} must be a finite number"})
            return
    if not any(not c.muted for c in spec.audio):
        unsupported.append({
            "feature": "audio-loudness",
            "reason": "nothing to normalize: no audible beds "
                      "(pass no policy for silent video)",
        })


def check_support(spec: VideoSliceSpec) -> dict[str, Any]:
    """Report which slice features this path can execute (no I/O)."""
    unsupported: list[dict[str, Any]] = []
    windows = _boundary_windows(spec)
    for i, src in enumerate(spec.sources):
        loc: dict[str, Any] = {"source": i, "kind": src.kind}
        if src.kind not in ("color", "image", "video"):
            unsupported.append({"feature": "unknown-source", **loc})
            continue
        params = dict(src.params or {})
        if float(params.get("speed", 1.0) or 1.0) != 1.0 \
                or params.get("speed_curve"):
            unsupported.append({"feature": "speed-curves", **loc})
        else:
            try:
                speed = _parse_speed(params)
            except DomainError:
                unsupported.append({"feature": "constant-speed",
                                    "reason": "speed_num/speed_den must be "
                                              "positive integers",
                                    **loc})
                speed = (1, 1)
            if speed != (1, 1) and src.kind in ("color", "image"):
                unsupported.append({"feature": "speed-curves",
                                    "reason": "stills play at speed 1",
                                    **loc})
        if params.get("motion") or params.get("masks"):
            unsupported.append({"feature": "motion-masks-fx", **loc})
        effects = params.get("effects") or []
        if [e for e in effects if isinstance(e, dict)
                and str(e.get("id", "")).startswith("time.")]:
            unsupported.append({"feature": "speed-curves", **loc})
        if [e for e in effects if not (isinstance(e, dict)
                and str(e.get("id", "")).startswith("time."))]:
            unsupported.append({"feature": "motion-masks-fx", **loc})
        for key in ("tonemap", "deinterlace", "hdr"):
            if params.get(key):
                unsupported.append({"feature": "motion-masks-fx", **loc})
        for key in src.grade:
            if key not in ("brightness", "contrast", "saturation"):
                unsupported.append({"feature": "motion-masks-fx", **loc})
        if src.kind == "video" and not str(params.get("path", "")):
            unsupported.append({"feature": "unknown-source", **loc})
        if src.kind == "image" and not str(params.get("path", "")):
            unsupported.append({"feature": "unknown-source", **loc})
        if src.vfr_pts is not None:
            if src.kind != "video":
                unsupported.append({"feature": "vfr-pts",
                                    "reason": "VFR tables apply to video only",
                                    **loc})
            elif not src.vfr_pts:
                unsupported.append({"feature": "vfr-pts",
                                    "reason": "empty PTS table", **loc})
            else:
                try:
                    speed = _parse_speed(params)
                except DomainError:
                    speed = (1, 1)
                if speed != (1, 1) or float(params.get("speed", 1.0)
                                            or 1.0) != 1.0:
                    unsupported.append(
                        {"feature": "vfr-pts",
                         "reason": "VFR sources play at speed 1 only; "
                                   "speed/ramp on irregular PTS is not "
                                   "average-mapped", **loc})
                src_in = int(params.get("src_in", 0) or 0)
                if src_in < 0 or src_in >= len(src.vfr_pts):
                    unsupported.append(
                        {"feature": "vfr-pts",
                         "reason": f"src_in {src_in} is outside a "
                                   f"{len(src.vfr_pts)}-frame PTS table",
                         **loc})
        if str(src.vcm_fit) not in ("cover", "none"):
            unsupported.append({"feature": "vcm-placement",
                                "reason": "vcm_fit must be cover|none", **loc})
    for i, (tid, duration) in enumerate(windows):
        if tid in _CUT_IDS:
            continue
        if tid in _CROSSFADE_IDS:
            if duration <= 0:
                unsupported.append({"feature": "complex-transitions",
                                    "transition_id": tid, "boundary": i,
                                    "reason": "crossfade needs a positive "
                                              "transition_durations entry"})
            continue
        unsupported.append({"feature": "complex-transitions",
                            "transition_id": tid, "boundary": i})
    for i, ov in enumerate(spec.overlays):
        if not 0.0 <= float(ov.opacity) <= 1.0:
            unsupported.append({"feature": "blend-modes",
                                "overlay": i, "opacity": ov.opacity})
        blend = str(getattr(ov, "blend", "normal") or "normal")
        if blend not in ("normal", "screen", "multiply", "add", "darken", "lighten"):
            unsupported.append({"feature": "blend-modes",
                                "overlay": i, "blend": blend})
        flip = str(getattr(ov, "flip", "none") or "none")
        if flip not in ("none", "h", "v", "hv"):
            unsupported.append({"feature": "motion-masks-fx",
                                "overlay": i, "flip": flip})
        matte_mode = str(getattr(ov, "matte_mode", "luma") or "luma")
        if matte_mode not in ("alpha", "alpha_inv", "luma", "luma_inv"):
            unsupported.append({"feature": "motion-masks-fx",
                                "overlay": i, "matte_mode": matte_mode})
        if float(getattr(ov, "matte_feather_px", 0.0) or 0.0) < 0.0:
            unsupported.append({"feature": "motion-masks-fx",
                                "overlay": i, "matte_feather_px": ov.matte_feather_px})
    for clip in spec.audio:
        try:
            gain = float(clip.gain_db)
        except (TypeError, ValueError):
            gain = float("nan")
        if not -60.0 <= gain <= 24.0:
            unsupported.append({"feature": "audio-gain-mute",
                                "reason": "gain_db out of [-60, 24]"})
    if dict(spec.audio_duck or {}):
        unsupported.append({"feature": "audio-duck"})
    if dict(spec.audio_loudness or {}):
        unsupported.append({"feature": "audio-loudness"})
    if spec.duck is not None:
        _check_duck_policy(spec, unsupported)
    if spec.loudness is not None:
        _check_loudness_policy(spec, unsupported)
    total = sum(s.duration_frames for s in spec.sources) \
        - sum(d for tid, d in windows
              if tid in _CROSSFADE_IDS and d > 0)
    for i, ov in enumerate(spec.overlays):
        if ov.start_frame >= total:
            unsupported.append({"feature": "overlay-window",
                                "overlay": i, "start_frame": ov.start_frame,
                                "reason": "window starts past the end of "
                                          "the plan (renders nothing)"})
    for i, cap in enumerate(spec.captions):
        if cap.start_frame >= total:
            unsupported.append({"feature": "captions",
                                "caption": i, "start_frame": cap.start_frame,
                                "reason": "caption starts past the end of "
                                          "the plan (renders nothing)"})
    supported = [f for f, s in PARITY_V2VIDEO.items() if s == "supported"]
    return {"supported": supported, "unsupported": unsupported,
            "executable": not unsupported, "total_frames": total}


def ensure_supported(spec: VideoSliceSpec) -> int:
    """Raise ``UNSUPPORTED``/``SCHEMA`` unless the slice is fully supported."""
    if spec.width < 16 or spec.height < 16:
        raise err("SCHEMA", f"canvas {spec.width}x{spec.height} too small",
                  location={"width": spec.width, "height": spec.height},
                  suggestions=[{"hint": "use >= 16px per side"}])
    # Frames are composed and piped to the encoder one at a time (streaming,
    # RENDERER_VERSION /4), so length no longer multiplies retained RAM. The
    # remaining honest limit is a single composited RGBA frame: compositing
    # holds a handful of canvas-sized buffers at once, so refuse sizes that
    # cannot fit comfortably in one process rather than risk an OOM.
    max_frame_bytes = 512 * 1024 * 1024
    if spec.width * spec.height * 4 > max_frame_bytes:
        raise err("UNSUPPORTED",
                  f"canvas {spec.width}x{spec.height} needs "
                  f"{spec.width * spec.height * 4 // (1024 * 1024)} MiB per "
                  "RGBA frame (cap 512 MiB)",
                  location={"width": spec.width, "height": spec.height},
                  suggestions=[{"hint": "render the delivery canvas through "
                                        "the v1 path"}])
    n_bounds = max(0, len(spec.sources) - 1)
    if len(spec.transitions) > n_bounds:
        raise err("SCHEMA", "more transitions than source boundaries",
                  location={"transitions": len(spec.transitions),
                            "sources": len(spec.sources)},
                  suggestions=[{"hint": "pass <= len(sources)-1 ids"}])
    if len(spec.transition_durations) > n_bounds:
        raise err("SCHEMA", "more transition_durations than source boundaries",
                  location={"transition_durations":
                            len(spec.transition_durations),
                            "sources": len(spec.sources)},
                  suggestions=[{"hint": "pass <= len(sources)-1 durations"}])
    for i, raw in enumerate(list(spec.transition_durations)):
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
            raise err("SCHEMA", "transition_durations must be whole frames >= 0",
                      location={"boundary": i, "duration": raw},
                      suggestions=[{"hint": "use 0 for cuts, > 0 for crossfades"}])
    for i, (tid, duration) in enumerate(_boundary_windows(spec)):
        if tid in _CUT_IDS and duration > 0:
            raise err("SCHEMA", f"cut boundary {i} carries duration "
                                f"{duration}: cuts do not overlap",
                      location={"boundary": i},
                      suggestions=[{"hint": "use a crossfade id or duration 0"}])
    for i, ov in enumerate(spec.overlays):
        if (isinstance(ov.start_frame, bool)
                or not isinstance(ov.start_frame, int)
                or ov.start_frame < 0):
            raise err("SCHEMA", f"overlay {i} start_frame must be an "
                                 "integer >= 0",
                      location={"overlay": i},
                      suggestions=[{"hint": "use whole output frames"}])
        dur = ov.duration_frames
        if dur is not None and (isinstance(dur, bool)
                                or not isinstance(dur, int) or dur < 1):
            raise err("SCHEMA", f"overlay {i} duration_frames must be a "
                                 "positive integer or null",
                      location={"overlay": i},
                      suggestions=[{"hint": "use null for through-end"}])
    for i, src in enumerate(spec.sources):
        if str(src.vcm_fit) not in ("cover", "none"):
            raise err("SCHEMA", f"vcm_fit must be cover|none, got {src.vcm_fit!r}",
                      location={"source": i},
                      suggestions=[{"hint": "none pastes native-size at "
                                            "(vcm_dx, vcm_dy)"}])
        if src.vfr_pts is not None:
            if not src.vfr_pts:
                raise err("SCHEMA", f"source {i} has an empty VFR PTS table",
                          location={"source": i},
                          suggestions=[{"hint": "omit the field for CFR "
                                                "sources"}])
            for j, stamp in enumerate(src.vfr_pts):
                if not isinstance(stamp, Fraction) or stamp < 0:
                    raise err("SCHEMA",
                              f"source {i} PTS[{j}] must be a non-negative "
                              "rational",
                              location={"source": i, "index": j})
                if j and stamp < src.vfr_pts[j - 1]:
                    raise err("SCHEMA",
                              f"source {i} VFR PTS table is not sorted at {j} "
                              "(equal timestamps are allowed and kept)",
                              location={"source": i, "index": j},
                              suggestions=[{"hint": "use distinct, sorted "
                                                    "timestamps"}])
        _parse_speed(dict(src.params or {}))
        _parse_src_rate(dict(src.params or {}), spec.fps_num, spec.fps_den)
    report = check_support(spec)
    if report["unsupported"]:
        first = report["unsupported"][0]
        _unsup(str(first.get("feature", "unknown")),
               f"v2 video slice does not implement {first}",
               **{k: v for k, v in first.items() if k != "feature"})
    for i, (tid, duration) in enumerate(_boundary_windows(spec)):
        if tid in _CROSSFADE_IDS and duration > 0:
            left = spec.sources[i].duration_frames
            right = spec.sources[i + 1].duration_frames
            if left <= duration or right <= duration:
                raise err("SCHEMA",
                          f"crossfade boundary {i} overlaps {duration} frames "
                          f"but the sides hold {left}/{right} (v1 would "
                          "silently fall back to a cut)",
                          location={"boundary": i, "duration": duration,
                                    "left_frames": left,
                                    "right_frames": right},
                          suggestions=[{"hint": "shorten the overlap or "
                                                "lengthen the sides"}])
    # A source must hold its head overlap (consumed by the previous fold)
    # plus its tail overlap. Without this the frame plan overruns the source
    # and render_slice raised a bare RuntimeError after validation passed.
    head = 0
    for i, src in enumerate(spec.sources):
        tail = 0
        if i < len(_boundary_windows(spec)):
            tid, duration = _boundary_windows(spec)[i]
            if tid in _CROSSFADE_IDS and duration > 0:
                tail = duration
        if src.duration_frames < head + tail:
            raise err("SCHEMA",
                      f"source {i} holds {src.duration_frames} frames but its "
                      f"head+tail overlaps need {head + tail} "
                      f"({head} + {tail}); it has no solo frames",
                      location={"source": i, "duration_frames":
                                src.duration_frames, "head": head,
                                "tail": tail},
                      suggestions=[{"hint": "shorten the overlaps or lengthen "
                                            "the source"}])
        head = tail
    total = int(report["total_frames"])
    return total


# ---------------------------------------------------------------------------
# Rational frame scheduler (pure timing, no browser, no I/O)
# ---------------------------------------------------------------------------


def _positive(name: str, value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise err("SCHEMA", f"{name} must be a positive integer",
                  location={name: value},
                  suggestions=[{"hint": "use e.g. fps_num=30000, fps_den=1001"}])
    return value


def frame_timestamp(frame: int, fps_num: int, fps_den: int) -> Fraction:
    """Exact presentation time of ``frame`` (rational seconds, no float)."""
    if frame < 0:
        raise err("SCHEMA", "frame must be >= 0", location={"frame": frame},
                  suggestions=[{"hint": "use whole project frames"}])
    _positive("fps_num", fps_num)
    _positive("fps_den", fps_den)
    return Fraction(frame * fps_den, fps_num)


def schedule_frames(fps_num: int, fps_den: int,
                    duration_frames: int) -> list[Fraction]:
    """Exact per-frame timestamps for a ``duration_frames``-long render."""
    _positive("fps_num", fps_num)
    _positive("fps_den", fps_den)
    if duration_frames <= 0:
        raise err("SCHEMA", "duration_frames must be > 0",
                  location={"duration_frames": duration_frames},
                  suggestions=[{"hint": "render at least one frame"}])
    return [Fraction(i * fps_den, fps_num) for i in range(duration_frames)]


def map_source_frame(out_frame: int, src_num: int, src_den: int,
                     dst_num: int, dst_den: int) -> int:
    """Floor-map an output frame onto a mixed-rate source (exact rational).

    ``out_frame`` sits at ``t = out_frame * dst_den / dst_num``; the source
    frame is ``floor(t * src_num / src_den)`` — one rounding at the boundary,
    never float division as the source of truth.
    """
    for name, value in (("src_num", src_num), ("src_den", src_den),
                        ("dst_num", dst_num), ("dst_den", dst_den)):
        _positive(name, value)
    if out_frame < 0:
        raise err("SCHEMA", "out_frame must be >= 0",
                  location={"out_frame": out_frame},
                  suggestions=[{"hint": "use whole project frames"}])
    return int(Fraction(out_frame * dst_den, dst_num)
               * Fraction(src_num, src_den))


def map_source_frame_at_speed(out_frame: int, src_num: int, src_den: int,
                              dst_num: int, dst_den: int,
                              speed_num: int = 1,
                              speed_den: int = 1) -> int:
    """Floor-map an output frame onto a constant-speed source (exact).

    ``out_frame`` sits at ``t = out_frame * dst_den / dst_num``; the source
    advances ``speed_num/speed_den`` times faster, so the source frame is
    ``floor(t * speed * src_num/src_den)`` — one rounding at the boundary,
    never float division as the source of truth. Speed 1/1 with matched
    rates is the identity (``map_source_frame`` parity).
    """
    for name, value in (("src_num", src_num), ("src_den", src_den),
                        ("dst_num", dst_num), ("dst_den", dst_den),
                        ("speed_num", speed_num), ("speed_den", speed_den)):
        _positive(name, value)
    if isinstance(out_frame, bool) or not isinstance(out_frame, int):
        raise err("SCHEMA", "out_frame must be a whole frame",
                  location={"out_frame": out_frame},
                  suggestions=[{"hint": "use whole project frames"}])
    if out_frame < 0:
        raise err("SCHEMA", "out_frame must be >= 0",
                  location={"out_frame": out_frame},
                  suggestions=[{"hint": "use whole project frames"}])
    return ((out_frame * dst_den * speed_num * src_num)
            // (dst_num * speed_den * src_den))


def map_vfr_output_index(times: list[Fraction] | tuple[Fraction, ...],
                         src_in: int, rel_frame: int,
                         fps_num: int, fps_den: int) -> int:
    """Map a clip-local output frame onto a VFR source frame (prior stamp).

    The clip starts on source frame ``src_in``; its PTS is the anchor. Output
    frame ``rel_frame`` sits ``rel_frame * fps_den / fps_num`` seconds later
    (speed is 1/1 on VFR — enforced by the support gate), and the source frame
    is the newest one whose PTS is ``<=`` that instant. Exact rationals, one
    bisect, no float seconds. Never returns a frame before ``src_in``.
    """
    if not times:
        raise err("SCHEMA", "VFR PTS table is empty",
                  location={},
                  suggestions=[{"hint": "scan the source timestamps first"}])
    _positive("fps_num", fps_num)
    _positive("fps_den", fps_den)
    if isinstance(src_in, bool) or not isinstance(src_in, int):
        raise err("SCHEMA", "src_in must be a whole source frame",
                  location={"src_in": src_in})
    if src_in < 0 or src_in >= len(times):
        raise err("SCHEMA", f"src_in {src_in} is outside a {len(times)}-frame "
                            "PTS table",
                  location={"src_in": src_in, "frames": len(times)},
                  suggestions=[{"hint": "keep src_in inside the source"}])
    if isinstance(rel_frame, bool) or not isinstance(rel_frame, int) \
            or rel_frame < 0:
        raise err("SCHEMA", "rel_frame must be a whole frame >= 0",
                  location={"rel_frame": rel_frame})
    import bisect

    anchor = times[src_in]
    instant = anchor + Fraction(rel_frame * fps_den, fps_num)
    index = bisect.bisect_right(times, instant) - 1
    return max(src_in, int(index))


def map_vfr_stamps(stamps: list[Fraction], out_time: Fraction) -> int:
    """Map an output time onto VFR-stamped source frames (prior-stamp rule).

    Pure timing: returns the index of the latest stamp ``<= out_time``.
    Empty stamps or an ``out_time`` before the first stamp is ``SCHEMA``.
    """
    if not stamps:
        raise err("SCHEMA", "VFR stamp table is empty",
                  location={},
                  suggestions=[{"hint": "supply one timestamp per source frame"}])
    if out_time < stamps[0]:
        raise err("SCHEMA", "output time precedes the first VFR stamp",
                  location={"out_time": str(out_time)},
                  suggestions=[{"hint": "start the range at the first stamp"}])
    best = 0
    for i, stamp in enumerate(stamps):
        if stamp <= out_time:
            best = i
        else:
            break
    return best


# ---------------------------------------------------------------------------
# Source decode (host-side: Pillow for images, cv2 for video)
# ---------------------------------------------------------------------------


def decode_image(path: str | Path, width: int, height: int) -> Image.Image:
    """Decode an image file and cover-fit it to the canvas (RGBA)."""
    try:
        with Image.open(path) as handle:
            frame = handle.convert("RGBA")
    except FileNotFoundError:
        raise err("NOT_FOUND", f"image source not found: {path}",
                  location={"path": str(path)},
                  suggestions=[{"hint": "ingest the asset first"}])
    except OSError as exc:
        raise err("MEDIA", f"image source undecodable: {exc}",
                  location={"path": str(path)},
                  suggestions=[{"hint": "use a PNG/JPEG/WebP still"}]) from exc
    return _cover_fit(frame, width, height)


def _cover_fit(frame: Image.Image, width: int, height: int) -> Image.Image:
    """Cover-fit an RGBA image to ``(width, height)`` (crop, never distort)."""
    if frame.width == width and frame.height == height:
        # Exact-size source: ratio 1.0 and centered crop are pixel-identical,
        # so skip the LANCZOS resize/crop copy on the per-frame hot path.
        return frame
    ratio = max(width / frame.width, height / frame.height)
    resized = frame.resize((max(1, int(frame.width * ratio)),
                            max(1, int(frame.height * ratio))),
                           Image.Resampling.LANCZOS)
    left = (resized.width - width) // 2
    top = (resized.height - height) // 2
    return resized.crop((left, top, left + width, top + height))


#: Extensions Pillow can read as a single still image. A still placed on a
#: video track (v1 ``media_decode`` over a PNG/JPG asset) loops in v1; the v2
#: slice must do the same instead of asking cv2 for frame N of a 1-frame file.
_STILL_SUFFIXES = frozenset({
    ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff",
})


def is_single_frame_image(path: str | Path) -> bool:
    """True when ``path`` is a decodable single-frame image (never guesses)."""
    target = Path(path)
    if target.suffix.lower() not in _STILL_SUFFIXES:
        return False
    try:
        with Image.open(target) as handle:
            return int(getattr(handle, "n_frames", 1)) == 1
    except (OSError, ValueError):
        return False


@functools.lru_cache(maxsize=8)
def _still_frame_cached(path: str, mtime_ns: int, ctime_ns: int, size: int,
                        width: int, height: int) -> Image.Image:
    return decode_image(path, width, height)


def decode_still_looped(path: str | Path, width: int,
                        height: int) -> Image.Image:
    """Decode a still for any frame index (v1 loops a still on a video track).

    Cached by path + mtime + ctime + size + canvas, and a copy is returned so
    callers may composite in place without corrupting the cached cover-fit.
    """
    target = Path(path)
    try:
        st = target.stat()
    except OSError:
        raise err("NOT_FOUND", f"image source not found: {target}",
                  location={"path": str(target)},
                  suggestions=[{"hint": "ingest the asset first"}]) from None
    return _still_frame_cached(str(target), st.st_mtime_ns,
                               st.st_ctime_ns, st.st_size,
                               width, height).copy()


class SourceDecoder:
    """Reusable video decoder: one capture per source, deterministic seeks.

    ``decode_video_frame`` used to open and close a ``cv2.VideoCapture`` for
    every frame (a real cost: container open + first-keyframe seek each time).
    This class keeps the capture open, decodes sequential requests with
    ``read`` (no seek at all), bridges small forward gaps with ``grab``, and
    falls back to an explicit ``CAP_PROP_POS_FRAMES`` seek for random /
    reverse requests. Decoded RGB frames are held in a small LRU cache so
    repeated frames (still holds, speed ramps) are byte-identical and free.

    cv2 frame-index seeking is exact for CFR sources; for VFR sources callers
    pass an exact PTS table and use :meth:`read_vfr`, which seeks by frame
    index and verifies the landed frame against the table. This class never
    claims timestamp-exact seeking (``CAP_PROP_POS_MSEC`` is backend-
    dependent) and falls back to a full sequential decode when verification
    fails.
    """

    #: Forward gaps up to this many frames are bridged with ``grab`` instead
    #: of a seek (seeking is the expensive part, grabbing is cheap).
    MAX_GRAB = 12

    def __init__(self, path: str | Path, *, cache_size: int = 4) -> None:
        self.path = Path(path)
        self.cache_size = max(0, int(cache_size))
        self._cap: Any = None
        self._pos = -1
        self._cache: "OrderedDict[int, Any]" = OrderedDict()
        self._lock = threading.RLock()

    # -- lifecycle ---------------------------------------------------------
    def _ensure_open(self) -> None:
        import cv2  # local import: keeps the module importable without cv2

        if self._cap is not None:
            return
        cap = cv2.VideoCapture(str(self.path))
        if not cap.isOpened():
            cap.release()
            missing = not self.path.exists()
            raise err("NOT_FOUND" if missing else "MEDIA",
                      f"video source not openable: {self.path}",
                      location={"path": str(self.path)},
                      suggestions=[{"hint": "ingest a decodable mp4 first"}])
        self._cap = cap
        self._pos = -1

    def close(self) -> None:
        with self._lock:
            cap, self._cap = self._cap, None
            self._pos = -1
            self._cache.clear()
        if cap is not None:
            try:
                cap.release()
            except OSError:
                pass

    def __enter__(self) -> "SourceDecoder":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # -- cache -------------------------------------------------------------
    def _remember(self, index: int, rgb: Any) -> None:
        if self.cache_size <= 0:
            return
        self._cache[index] = rgb
        self._cache.move_to_end(index)
        while len(self._cache) > self.cache_size:
            self._cache.popitem(last=False)

    def clear_cache(self) -> None:
        """Explicit eviction of decoded frames (capture stays open)."""
        with self._lock:
            self._cache.clear()

    # -- reads -------------------------------------------------------------
    def _fail(self, frame_index: int) -> Any:
        raise err("MEDIA", f"video source has no frame {frame_index}: "
                           f"{self.path}",
                  location={"path": str(self.path), "frame": frame_index},
                  suggestions=[{"hint": "keep src_in inside the source"}])

    def read(self, index: int) -> Any:
        """Decode source frame ``index`` (RGB uint8 array), LRU-cached."""
        if isinstance(index, bool) or not isinstance(index, int):
            raise err("SCHEMA", "frame_index must be a whole frame",
                      location={"frame_index": index},
                      suggestions=[{"hint": "use whole source frames"}])
        if index < 0:
            raise err("SCHEMA", "frame_index must be >= 0",
                      location={"frame_index": index},
                      suggestions=[{"hint": "use whole source frames"}])
        import cv2

        with self._lock:
            cached = self._cache.get(index)
            if cached is not None:
                self._cache.move_to_end(index)
                return cached
            self._ensure_open()
            cap = self._cap
            if self._pos < 0 and index == 0:
                ok, frame = cap.read()
            elif self._pos >= 0 and index == self._pos + 1:
                ok, frame = cap.read()
            elif self._pos >= 0 and self._pos < index <= self._pos + self.MAX_GRAB:
                for _ in range(index - self._pos - 1):
                    cap.grab()
                ok, frame = cap.read()
            else:
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(index))
                ok, frame = cap.read()
            if not ok or frame is None:
                self._fail(index)
            self._pos = index
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            self._remember(index, rgb)
            return rgb

    def read_vfr(self, pts: list[Fraction], index: int) -> Any:
        """Exact VFR frame read (frame-index seek, verified by PTS).

        cv2 ``CAP_PROP_POS_MSEC`` seeking is not reliable on every backend
        (OpenCV 5.1 silently returns frame 0 for some VFR mp4s), so this
        path seeks by **frame index** and verifies the landed frame against
        the exact PTS table: ``CAP_PROP_POS_MSEC`` after the read must equal
        ``pts[index]`` within 1.5 ms. A backend that lands elsewhere is
        corrected by a full sequential decode from frame 0 (exact, never
        silently wrong). Sequential requests skip the seek entirely.
        """
        if not pts:
            raise err("SCHEMA", "VFR frame read needs a PTS table",
                      location={"index": index},
                      suggestions=[{"hint": "scan the source timestamps "
                                            "first"}])
        if index < 0 or index >= len(pts):
            raise err("SCHEMA", f"VFR frame {index} is outside a "
                                f"{len(pts)}-frame table",
                      location={"index": index, "frames": len(pts)},
                      suggestions=[{"hint": "clamp src_in to the source"}])
        import cv2

        with self._lock:
            cached = self._cache.get(index)
            if cached is not None:
                self._cache.move_to_end(index)
                return cached
            if self._pos >= 0 and index < self._pos:
                self._restart()
            self._ensure_open()
            cap = self._cap
            sequential = (self._pos < 0 and index == 0) or (
                self._pos >= 0 and index == self._pos + 1)
            if sequential:
                ok, frame = cap.read()
                landed = index
            else:
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(index))
                ok, frame = cap.read()
                landed = -1
                if ok and frame is not None:
                    try:
                        realised = float(cap.get(cv2.CAP_PROP_POS_MSEC))
                    except (TypeError, ValueError):
                        realised = -1.0
                    expected = float(pts[index])
                    if realised >= 0 and abs(realised / 1000.0
                                             - expected) <= 0.0015:
                        landed = index
            if not ok or frame is None:
                self._fail(index)
            if landed != index:
                # Exact fallback: decode from the first frame forward.
                self._restart()
                rgb = None
                for pos in range(index + 1):
                    rgb = self.read(pos)
                return rgb
            self._pos = index
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            self._remember(index, rgb)
            return rgb

    def _restart(self) -> None:
        """Drop the capture and caches; the next read reopens at frame 0."""
        self.close()


#: Bounded pool of open decoders (identity = resolved path + mtime + size).
_DECODERS: "OrderedDict[tuple[str, int, int, int], SourceDecoder]" = OrderedDict()
_DECODER_LOCK = threading.RLock()
_MAX_OPEN_DECODERS = 4


def _decoder_key(path: str | Path) -> tuple[str, int, int, int]:
    """Pool identity: path + mtime + ctime + size.

    ctime catches an in-place rewrite whose mtime was restored (POSIX). It is
    a cheap stat, not a content hash: the composition cache hashes bytes,
    while a per-frame decoder lookup cannot afford to. On Windows ctime is a
    creation time, so a same-size rewrite with a restored mtime could still
    reuse a pooled capture — Windows decoding is NOT_VERIFIED and the render
    cache's content hash only selects the output path, it does not refresh
    the decoder pool.
    """
    resolved = Path(path).expanduser().resolve()
    try:
        st = resolved.stat()
        return (str(resolved), int(st.st_mtime_ns), int(st.st_ctime_ns),
                int(st.st_size))
    except OSError:
        return (str(resolved), 0, 0, 0)


def get_decoder(path: str | Path) -> SourceDecoder:
    """Return a pooled decoder for ``path`` (reused across calls/renders).

    Identity includes mtime and size so a re-ingested file never inherits a
    stale capture. Eviction closes the least-recently-used capture.
    """
    key = _decoder_key(path)
    with _DECODER_LOCK:
        decoder = _DECODERS.get(key)
        if decoder is None:
            decoder = SourceDecoder(key[0])
            _DECODERS[key] = decoder
            while len(_DECODERS) > _MAX_OPEN_DECODERS:
                _, evicted = _DECODERS.popitem(last=False)
                evicted.close()
        else:
            _DECODERS.move_to_end(key)
        return decoder


def clear_decoder_cache() -> None:
    """Close every pooled decoder (tests, shutdown, explicit memory release)."""
    with _DECODER_LOCK:
        decoders = list(_DECODERS.values())
        _DECODERS.clear()
    for decoder in decoders:
        decoder.close()


def decode_video_frame(path: str | Path, frame_index: int,
                       width: int, height: int) -> Image.Image:
    """Decode one video frame host-side (pooled cv2) and cover-fit it (RGBA)."""
    rgb = get_decoder(path).read(frame_index)
    img = Image.fromarray(rgb, "RGB").convert("RGBA")
    return _cover_fit(img, width, height)


# ---------------------------------------------------------------------------
# Compose (still-stage grading + Pillow overlays + VCM ingest + cuts)
# ---------------------------------------------------------------------------


def _grade_frame(base: Image.Image, grade: dict[str, float],
                 width: int, height: int) -> Image.Image:
    """Delegate per-frame grading to the still-stage executor (no fallback)."""
    if not grade:
        return base
    still = executor_v2.execute_still(
        ir_v2.RenderPlanV2(
            project_revision=0, width=width, height=height,
            timebase=Timebase(fps_num=30, fps_den=1),
            nodes=[
                ir_v2.IRNodeV2(id="src", kind="image_decode",
                               params={"asset_id": "frame"}),
                ir_v2.IRNodeV2(id="grade", kind="color_correct",
                               inputs={"frame": "src"}, params=dict(grade)),
                ir_v2.IRNodeV2(id="out", kind="encode",
                               inputs={"frame": "grade"}),
            ],
            outputs=["out"],
        ),
        images={"frame": base},
    )
    return still.image.convert("RGBA")


def _place_layer_rgba(over: Image.Image, cw: int, ch: int,
                      dx: int, dy: int) -> Image.Image:
    """Place ``over`` onto a transparent ``(cw, ch)`` canvas, clipping out-of-bounds."""
    layer = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    sx0 = max(0, -dx)
    sy0 = max(0, -dy)
    sx1 = min(over.width, cw - dx)
    sy1 = min(over.height, ch - dy)
    if sx1 > sx0 and sy1 > sy0:
        cropped = (
            over
            if (sx0 == 0 and sy0 == 0 and sx1 == over.width and sy1 == over.height)
            else over.crop((sx0, sy0, sx1, sy1))
        )
        layer.paste(cropped, (max(0, dx), max(0, dy)))
    return layer


def _composite_overlays(base: Image.Image,
                        overlays: list[SliceOverlay],
                        out_frame: int) -> Image.Image:
    """Composite Pillow overlays (normal/blend modes, flip, track mattes) over a frame window."""
    from PIL import ImageOps
    from vidcraft.render import compositing

    def _active(ov: SliceOverlay) -> bool:
        if out_frame < ov.start_frame:
            return False
        return not (ov.duration_frames is not None
                    and out_frame >= ov.start_frame + ov.duration_frames)

    if not any(_active(ov) for ov in overlays):
        # No overlay contributes at this frame: avoid the full-canvas copy,
        # but keep the historical RGBA output mode for RGB callers.
        return base if base.mode == "RGBA" else base.convert("RGBA")
    canvas = base if base.mode == "RGBA" else base.convert("RGBA")
    cw, ch = canvas.size
    for ov in overlays:
        if not _active(ov):
            continue
        over = ov.image if ov.image.mode == "RGBA" else ov.image.convert("RGBA")
        flip = str(getattr(ov, "flip", "none") or "none")
        if flip in ("h", "hv"):
            over = ImageOps.mirror(over)
        if flip in ("v", "hv"):
            over = ImageOps.flip(over)
        matte_img = getattr(ov, "matte_image", None)
        if matte_img is not None:
            if matte_img.size != over.size:
                matte_img = matte_img.resize(over.size, Image.Resampling.BICUBIC)
            over = compositing.apply_track_matte(
                over,
                matte_img,
                mode=str(getattr(ov, "matte_mode", "luma") or "luma"),  # type: ignore[arg-type]
                feather_px=float(getattr(ov, "matte_feather_px", 0.0) or 0.0),
            )
        opacity = float(ov.opacity)
        blend = str(getattr(ov, "blend", "normal") or "normal")
        if blend != "normal":
            layer = _cover_fit(over, cw, ch)
            canvas = compositing.composite_rgba(
                canvas, layer, blend=blend, opacity=opacity,  # type: ignore[arg-type]
            )
        else:
            layer = _place_layer_rgba(over, cw, ch, int(ov.dx), int(ov.dy))
            clamped = max(0.0, min(1.0, opacity))
            if clamped < 1.0:
                alpha_ch = layer.getchannel("A").point(lambda v: int(v * clamped))
                layer.putalpha(alpha_ch)
            canvas = Image.alpha_composite(canvas, layer)
    return canvas


def _ingest_vcm_png(raw: bytes, width: int, height: int,
                    frame: int, fit: str = "cover") -> Image.Image:
    """Decode caller-supplied VCM PNG bytes (browser pixels stay outside).

    ``cover`` (default) resizes to the full canvas — the legacy ingest.
    ``none`` keeps the native size for placed ingest (see ``_finish_frame``).
    """
    try:
        img = Image.open(io.BytesIO(raw)).convert("RGBA")
    except OSError as exc:
        raise err("SCHEMA", f"VCM frame {frame} is not decodable PNG bytes",
                  location={"frame": frame},
                  suggestions=[{"hint": "pass PNG bytes in the VCM frame map"}]
                  ) from exc
    if fit == "none":
        return img
    if img.size != (width, height):
        img = img.resize((width, height), Image.Resampling.LANCZOS)
    return img


def _db_to_gain(db: float) -> float:
    """Linear amplitude for a dB gain (same formula as the v1 backend)."""
    return 10.0 ** (float(db) / 20.0)


def _frame_plan(spec: VideoSliceSpec) -> list[tuple[Any, ...]]:
    """One entry per output frame: singles or crossfade overlap blends.

    Singles are ``("single", seg, local)``; overlaps are
    ``("xfade", segA, segB, localA, k, d)`` where ``localA`` is the
    A-side source-local frame and ``k``/``d`` the blend position
    (progress ``k / d`` — the first overlap frame is all A, the last is
    ``(d-1)/d`` toward B, exactly the v1 ``offset=0`` xfade clock). Assumes
    ``ensure_supported`` passed (handles validated there).
    """
    windows = _boundary_windows(spec)
    is_xfade = [tid in _CROSSFADE_IDS and d > 0
                for tid, d in windows]
    head = [0] * len(spec.sources)  # frames consumed by the previous overlap
    for i in range(1, len(spec.sources)):
        head[i] = windows[i - 1][1] if is_xfade[i - 1] else 0
    plan: list[tuple[Any, ...]] = []
    for i, src in enumerate(spec.sources):
        tail = windows[i][1] if i < len(windows) and is_xfade[i] else 0
        for local in range(head[i], src.duration_frames - tail):
            plan.append(("single", i, local))
        if tail:
            for k in range(tail):
                plan.append(("xfade", i, i + 1,
                             src.duration_frames - tail + k, k, tail))
    return plan


def audio_start_shift(spec: VideoSliceSpec, start_frame: int) -> int:
    """Frames a folded crossfade moves an authored timeline item left.

    Each applied overlap shrinks the output, so content authored at or after
    the left side's end plays ``d`` frames earlier (the v1 ``_xfade_shift``
    rule). Without this an audio bed authored at the second clip start sits
    ``d`` frames late relative to the picture.
    """
    windows = _boundary_windows(spec)
    end = 0
    shift = 0
    for i, (tid, duration) in enumerate(windows):
        end += spec.sources[i].duration_frames
        if tid in _CROSSFADE_IDS and duration > 0 \
                and int(start_frame) >= end:
            shift += int(duration)
    return shift


def _finish_frame(base: Image.Image, spec: VideoSliceSpec,
                  out_frame: int) -> Image.Image:
    """Apply the global overlays, then every source's VCM ingest for the frame.

    VCM hits are keyed by *output* frame so spans survive crossfade shrinks;
    later sources win ties. ``vcm_fit: none`` pastes native-size at
    ``(vcm_dx, vcm_dy)`` (Pillow clips); ``cover`` keeps the legacy stretch.
    """
    composed = _composite_overlays(base, list(spec.overlays), out_frame)
    for src in spec.sources:
        raw = src.vcm_frames.get(out_frame)
        if raw is None:
            continue
        vcm = _ingest_vcm_png(raw, spec.width, spec.height, out_frame,
                              fit=src.vcm_fit)
        if str(src.vcm_fit) == "none" and vcm.size != (spec.width,
                                                      spec.height):
            layer = Image.new("RGBA", (spec.width, spec.height),
                              (0, 0, 0, 0))
            layer.alpha_composite(vcm, (int(src.vcm_dx), int(src.vcm_dy)))
            vcm = layer
        composed = Image.alpha_composite(composed, vcm.convert("RGBA"))
    return composed


def _compose_output_frame(spec: VideoSliceSpec, out_frame: int,
                          entry: tuple[Any, ...]) -> Image.Image:
    """Grade (per side) and blend one planned output frame, then finish it."""
    from vidcraft.render import code_effects as _fx

    if entry[0] == "xfade":
        _, seg_a, seg_b, local_a, k, d = entry
        # localA rides the A-side tail; localB is head-relative (the overlap
        # consumes the first d frames of side B, so localB == k).
        base_a, grade_a = _decode_base(spec, spec.sources[seg_a],
                                       seg_a, int(local_a))
        base_b, grade_b = _decode_base(spec, spec.sources[seg_b],
                                       seg_b, int(k))
        graded_a = _grade_frame(base_a, grade_a, spec.width, spec.height)
        graded_b = _grade_frame(base_b, grade_b, spec.width, spec.height)
        # Honest xfade progress: the overlap window is exactly d frames and
        # the first one sits at transition start (p=0, all A); the last at
        # (d-1)/d — the same clock v1's offset=0 xfade uses. The old
        # (k+1)/(d+1) never hit either endpoint and drifted from v1.
        blended = _fx.apply_transition("tx.crossfade", graded_a, graded_b,
                                       int(k) / int(d), {})
        return _finish_frame(blended, spec, out_frame)
    _, seg, local = entry
    base, grade = _decode_base(spec, spec.sources[seg], seg, int(local))
    return _finish_frame(_grade_frame(base, grade, spec.width,
                                      spec.height), spec, out_frame)


def slice_frame_plan(spec: VideoSliceSpec) -> list[tuple[Any, ...]]:
    """Public read-only view of the per-output-frame plan (no encoding).

    Entries are ``("single", seg, local)`` or
    ``("xfade", segA, segB, localA, k, d)`` — the exact schedule the render
    loop consumes. Interactive preview uses it to map an output frame back to
    its authored source frame without re-deriving the transition clock.
    """
    ensure_supported(spec)
    return _frame_plan(spec)


def frame_plan_entry(spec: VideoSliceSpec, out_frame: int) -> tuple[Any, ...]:
    """Compute the plan entry for ONE output frame without materializing the
    whole schedule (O(#sources) instead of O(#output_frames)).

    Mathematically identical to ``slice_frame_plan(spec)[out_frame]``; used by
    interactive single-frame preview so long timelines do not allocate/lookup
    a per-frame table on every compile.
    """
    total = ensure_supported(spec)
    frame = int(out_frame)
    if frame < 0 or frame >= total:
        raise err("SCHEMA",
                  f"frame {frame} outside rendered timeline [0,{total})",
                  location={"frame": frame, "frames": total})
    windows = _boundary_windows(spec)
    is_xfade = [tid in _CROSSFADE_IDS and d > 0 for tid, d in windows]
    head = [0] * len(spec.sources)
    for i in range(1, len(spec.sources)):
        head[i] = windows[i - 1][1] if is_xfade[i - 1] else 0
    pos = 0
    for i, src in enumerate(spec.sources):
        tail = windows[i][1] if i < len(windows) and is_xfade[i] else 0
        singles = max(0, int(src.duration_frames) - tail - head[i])
        width = singles + (tail if tail else 0)
        if frame < pos + width:
            offset = frame - pos
            if offset < singles:
                return ("single", i, head[i] + offset)
            k = offset - singles
            return ("xfade", i, i + 1, int(src.duration_frames) - tail + k,
                    k, tail)
        pos += width
    raise err("SCHEMA",
              f"frame {frame} outside rendered timeline [0,{total})",
              location={"frame": frame, "frames": total})


def compose_slice_frame(spec: VideoSliceSpec, out_frame: int, *,
                        settings: Settings | None = None,
                        plan: list[tuple[Any, ...]] | None = None,
                        entry: tuple[Any, ...] | None = None,
                        cancel: Callable[[], bool] | None = None) -> Image.Image:
    """Compose exactly one output frame of a supported slice (no encode).

    Reuses the production per-frame compositor (base decode, grades,
    crossfade blend, overlays, VCM ingest) without writing a video. This is
    the single-frame primitive behind interactive preview; it must never
    drift from ``render_slice`` because both call ``_frame_plan`` +
    ``_compose_output_frame``.

    Captions are deliberately refused: the production path burns them with
    libass *after* encoding, so returning the un-captioned base here would be
    a silent visual omission. Callers fall back to the v1 preview path when
    captions are present.
    """
    _ = settings  # accepted for call-site symmetry; decode uses the shared pool
    if spec.captions:
        raise err("UNSUPPORTED",
                  "single-frame v2 compose does not burn captions; use the v1 "
                  "preview fallback",
                  location={"captions": len(spec.captions)},
                  suggestions=[{"hint": "preview.evaluator falls back to v1 "
                                        "when captions are present"}])
    total = ensure_supported(spec)
    if out_frame < 0 or out_frame >= total:
        raise err("SCHEMA",
                  f"frame {out_frame} outside rendered timeline [0,{total})",
                  location={"frame": out_frame, "frames": total})
    if cancel is not None and cancel():
        raise Cancelled("cancel requested before single-frame compose")
    if entry is None:
        schedule = plan if plan is not None else _frame_plan(spec)
        entry = schedule[out_frame]
    image = _compose_output_frame(spec, out_frame, entry)
    if cancel is not None and cancel():
        raise Cancelled("cancel requested after single-frame compose")
    return image


def compose_frame(base: Image.Image, spec: VideoSliceSpec,
                  out_frame: int, grade: dict[str, float]) -> Image.Image:
    """Grade one base frame, then overlays, then the VCM ingest (if any).

    Single-frame entry point (no crossfade blending — use the render loop
    for overlap windows). Placement-aware: honors per-source ``vcm_fit``.
    """
    graded = _grade_frame(base, grade, spec.width, spec.height)
    return _finish_frame(graded, spec, out_frame)


# ---------------------------------------------------------------------------
# Encode / mux (pinned binary only, list argv, atomic publish)
# ---------------------------------------------------------------------------


def _run(cmd: list[str], timeout: int = 300,
         data: bytes | None = None, cwd: Path | None = None) -> None:
    try:
        proc = subprocess.run(cmd, input=data, capture_output=True,
                              timeout=timeout, shell=False,
                              cwd=str(cwd) if cwd is not None else None)
    except FileNotFoundError as exc:
        raise RuntimeError("ffmpeg not found. Install FFmpeg 7.") from exc
    if proc.returncode != 0:
        raise RuntimeError(
            f"ffmpeg failed: {(proc.stderr or b'').decode(errors='replace')[-800:]}")


def _ffmpeg_major(s: Settings) -> int:
    """Major version of the pinned ffmpeg (0 = unknown -> legacy behavior).

    Local mirror of the v1 probe (``ffmpeg_backend._ffmpeg_major``): one
    ``-version`` call per render is cheap enough that no cache is needed.
    """
    try:
        import re as _re

        proc = subprocess.run(
            [s.ffmpeg_bin, "-version"], capture_output=True, text=True,
            timeout=15, shell=False)
        match = _re.search(r"ffmpeg version (?:n?)(\d+)", proc.stdout or "")
        return int(match.group(1)) if match else 0
    except Exception:  # noqa: BLE001 — unknown version means legacy path
        return 0


def probe_streams(s: Settings, path: Path) -> dict[str, Any]:
    """ffprobe stream durations (video + audio) for the A/V sync assertion."""
    from vidcraft.media import probe as _probe

    info = _probe.probe(s, path)
    cmd = [s.ffprobe, "-v", "error", "-show_streams", "-of", "json", str(path)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30,
                          shell=False)
    streams: list[dict[str, Any]] = []
    try:
        streams = json.loads(proc.stdout or "{}").get("streams", [])
    except json.JSONDecodeError:
        streams = []
    out: dict[str, Any] = {"duration": float(info.get("duration", 0) or 0),
                           "has_audio": bool(info.get("has_audio", False)),
                           "video_duration": None, "audio_duration": None,
                           "width": int(info.get("width", 0) or 0),
                           "height": int(info.get("height", 0) or 0),
                           "fps_num": 0, "fps_den": 1}
    for stream in streams:
        try:
            dur = float(stream.get("duration", 0) or 0)
        except (TypeError, ValueError):
            dur = 0.0
        if stream.get("codec_type") == "video" and out["video_duration"] is None:
            out["video_duration"] = dur
            try:
                out["width"] = int(stream.get("width") or out["width"])
                out["height"] = int(stream.get("height") or out["height"])
            except (TypeError, ValueError):
                pass
            rate = str(stream.get("avg_frame_rate")
                       or stream.get("r_frame_rate") or "")
            if "/" in rate:
                try:
                    a, b = rate.split("/", 1)
                    if int(a) > 0 and int(b) > 0:
                        out["fps_num"], out["fps_den"] = int(a), int(b)
                except (TypeError, ValueError):
                    pass
        if stream.get("codec_type") == "audio" and out["audio_duration"] is None:
            out["audio_duration"] = dur
    if out["video_duration"] in (None, 0.0):
        out["video_duration"] = out["duration"]
    return out


def video_duration_sec(frame_count: int, fps_num: int, fps_den: int) -> float:
    """Exact timeline duration in seconds (rational, one float at boundary)."""
    return float(Fraction(frame_count * fps_den, fps_num))


def audio_duration_sec(s: Settings, path: Path) -> float:
    """Probe one audio asset's duration (rational source of truth is ffprobe)."""
    from vidcraft.media import probe as _probe

    return float(_probe.probe(s, path).get("duration", 0) or 0)


def _encoder_cmd(s: Settings, spec: VideoSliceSpec, dest: Path) -> list[str]:
    return [s.ffmpeg_bin, "-y", "-v", "error",
            "-f", "rawvideo", "-pix_fmt", "rgb24",
            "-s", f"{spec.width}x{spec.height}",
            "-r", f"{spec.fps_num}/{spec.fps_den}",
            "-i", "-",
            "-an", "-c:v", "libx264", "-preset", "ultrafast",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            str(dest)]


def _open_encoder(s: Settings, spec: VideoSliceSpec,
                  dest: Path) -> subprocess.Popen[bytes]:
    """Spawn the pinned encoder with a piped raw-RGB stdin (list argv only).

    The pipe is the backpressure boundary: ``stdin.write`` blocks while the
    encoder catches up, so the compose loop cannot outrun the encoder and
    cannot accumulate frames in RAM.
    """
    try:
        return subprocess.Popen(_encoder_cmd(s, spec, dest),
                                stdin=subprocess.PIPE,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, shell=False)
    except FileNotFoundError as exc:
        raise RuntimeError("ffmpeg not found. Install FFmpeg 7.") from exc


def _encoder_stderr(proc: subprocess.Popen[bytes]) -> str:
    """Kill and reap the encoder, returning truncated stderr for the error.

    Idempotent: a second call after the process was reaped returns the same
    text instead of trying to read an already-consumed pipe.
    """
    cached = getattr(proc, "_vidcraft_stderr", None)
    if cached is not None:
        return str(cached)
    try:
        proc.kill()
    except OSError:
        pass
    try:
        _, serr = proc.communicate(timeout=30)
    except subprocess.TimeoutExpired:
        serr = b""
    except ValueError:  # stdin already closed by communicate()
        serr = b""
    text = (serr or b"").decode(errors="replace")[-800:]
    try:
        setattr(proc, "_vidcraft_stderr", text)
    except (AttributeError, TypeError):  # pragma: no cover - Popen allows it
        pass
    return text


#: A single frame write must not block forever when the encoder stalls.
ENCODER_WRITE_TIMEOUT_SEC = 300.0


def _write_encoder(proc: subprocess.Popen[bytes], frame: Image.Image,
                   done: int, total: int,
                   cancel: Callable[[], bool] | None,
                   timeout: float = ENCODER_WRITE_TIMEOUT_SEC) -> None:
    """Write one composited frame without an uninterruptible pipe block.

    The actual ``stdin.write`` runs on a short-lived thread; the caller
    waits in 50 ms slices, so cancellation is observed even while the pipe
    is full, and a stalled encoder is killed by the caller instead of
    hanging the job forever. The pipe still provides backpressure.
    """
    if cancel is not None and cancel():
        raise Cancelled("cancel requested during v2 video encode")
    if proc.stdin is None:  # pragma: no cover - Popen always gives a pipe
        raise RuntimeError("v2 video encoder stdin is unavailable")
    data = frame.convert("RGB").tobytes()
    outcome: dict[str, Any] = {}

    def _writer() -> None:
        try:
            assert proc.stdin is not None
            proc.stdin.write(data)
            proc.stdin.flush()
            outcome["ok"] = True
        except BaseException as exc:  # noqa: BLE001 - re-raised by the caller
            outcome["error"] = exc

    thread = threading.Thread(target=_writer, name="v2-encoder-write",
                              daemon=True)
    started = time.monotonic()
    thread.start()
    while thread.is_alive():
        thread.join(0.05)
        if cancel is not None and cancel():
            raise Cancelled("cancel requested while waiting for the encoder")
        if time.monotonic() - started > timeout:
            raise RuntimeError(
                f"ffmpeg encoder stalled writing frame {done}/{total} "
                f"(>{timeout:.0f}s)")
    error = outcome.get("error")
    if error is not None:
        if isinstance(error, (BrokenPipeError, OSError)):
            raise RuntimeError(
                f"ffmpeg encode stopped after {done}/{total} frames: "
                f"{_encoder_stderr(proc)}") from error
        raise RuntimeError(f"ffmpeg encode write failed: {error}") from error


def _finish_encoder(proc: subprocess.Popen[bytes]) -> None:
    """Close stdin, wait for the encoder, raise on a non-zero exit."""
    # communicate() owns closing stdin. Python 3.11 tries to flush it first.
    try:
        _, serr = proc.communicate(timeout=300)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"ffmpeg encode timed out: {_encoder_stderr(proc)}") from exc
    if proc.returncode != 0:
        raise RuntimeError(
            f"ffmpeg encode failed: "
            f"{(serr or b'').decode(errors='replace')[-800:]}")


def _encode_silent(s: Settings, frames: list[Image.Image] | Any,
                   spec: VideoSliceSpec, tmp_video: Path,
                   cancel: Callable[[], bool] | None,
                   on_frame: Callable[[int, int], None] | None = None,
                   total: int | None = None) -> None:
    """Pipe frames to the pinned ffmpeg (silent video first).

    Kept as a thin convenience wrapper: ``frames`` may be any iterable and
    is consumed lazily, so callers never need a materialized frame list.
    """
    proc = _open_encoder(s, spec, tmp_video)
    count = 0
    try:
        for frame in frames:
            count += 1
            _write_encoder(proc, frame, count,
                           int(total) if total is not None else count, cancel)
            if on_frame is not None:
                on_frame(count, int(total) if total is not None else count)
        _finish_encoder(proc)
    except Cancelled:
        _encoder_stderr(proc)
        raise
    except Exception:
        _encoder_stderr(proc)
        raise


def _mix_wavs(s: Settings, beds: list[Path], tmp: Path, name: str,
              cancel: Callable[[], bool] | None) -> Path:
    """Mix extracted bed wavs (single bed passes through, like v1)."""
    if len(beds) == 1:
        return beds[0]
    if cancel is not None and cancel():
        raise Cancelled("cancel requested during v2 audio mix")
    out = tmp / f"{name}_mix.wav"
    inputs: list[str] = []
    for bed in beds:
        inputs += ["-i", str(bed)]
    _run([s.ffmpeg_bin, "-y", "-v", "error", *inputs,
          "-filter_complex", f"amix=inputs={len(beds)}:normalize=0",
          "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(out)])
    return out


def _duck_buses(s: Settings, vbus: Path, mbus: Path, duck: AudioDuckPolicy,
                tmp: Path) -> Path:
    """Sidechain-duck the music bus under the voice bus (exact v1 mapping).

    ``threshold=round(10^(db/20),4)`` is the v1 formula verbatim; ratio /
    attack / release ride ``sidechaincompress`` as v1 passes them, then
    ``amix`` normalize=0 and ``alimiter`` limit=0.9 (the v1 post-duck
    chain position). ffmpeg duplicates ``[0:a]`` for detector + mix, the
    same stream v1 splits with ``asplit``.
    """
    thr = round(10.0 ** (float(duck.threshold_db) / 20.0), 4)
    ratio = float(duck.ratio)
    attack = int(duck.attack_ms)
    release = int(duck.release_ms)
    out = tmp / "ducked.wav"
    _run([s.ffmpeg_bin, "-y", "-v", "error", "-i", str(vbus), "-i", str(mbus),
          "-filter_complex",
          f"[1:a][0:a]sidechaincompress=threshold={thr}:ratio={ratio}:"
          f"attack={attack}:release={release}[ducked];"
          "[0:a][ducked]amix=inputs=2:normalize=0,alimiter=limit=0.9",
          "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(out)])
    return out


def _loudnorm_filter(loud: AudioLoudnessPolicy,
                     measured: tuple[float, float, float] | None) -> str:
    """v1 master-bus filter: single-pass, or measured linear two-pass."""
    base = (f"loudnorm=I={float(loud.target_lufs)}:"
            f"TP={float(loud.true_peak)}:LRA={LOUDNESS_LRA}")
    if measured is None:
        return base
    return (f"{base}:measured_I={measured[0]}:measured_TP={measured[1]}:"
            f"measured_LRA={measured[2]}:linear=true")


def _measure_bed(s: Settings, bed: Path) -> tuple[float, float, float] | None:
    """Measure the bed (``scan_loudness``); None when unmeasurable.

    v1 falls back to single-pass loudnorm on measurement failure (qa
    warns there); the slice mirrors the fallback.
    """
    from vidcraft.render import scan as _scan

    try:
        got = _scan.scan_loudness(s, bed)
    except Exception:  # noqa: BLE001 — doubt means single-pass, never a lie
        return None
    try:
        return (float(got["integrated_lufs"]),
                float(got["true_peak_dbtp"]), float(got["lra"]))
    except (KeyError, TypeError, ValueError):
        return None


def _mux_audio_bed(s: Settings, silent: Path, spec: VideoSliceSpec,
                   out_dur: float, tmp: Path,
                   cancel: Callable[[], bool] | None) -> Path | None:
    """Extract/mix audio beds to exactly ``out_dur`` and mux with copy video.

    Plain beds keep the legacy path byte-identical (gain -> delay -> amix
    -> pad/trim). Duck/loudness policies ride the v1 chain positions
    instead: bus mixes -> sidechain -> amix -> limiter -> (optional
    single/measured loudnorm) -> pad/trim. Two-pass loudnorm is two
    ffmpeg passes with timeouts (no MCP blocking concern inside the
    slice: every call already carries a timeout).
    """
    from vidcraft.render import ffmpeg_backend

    audible = [clip for clip in spec.audio if not clip.muted]
    if not audible:
        return None
    duck = spec.duck
    loud = spec.loudness
    fps = spec.fps_num / max(spec.fps_den, 1)
    tagged: list[tuple[SliceAudio, Path]] = []
    for i, clip in enumerate(audible):
        if cancel is not None and cancel():
            raise Cancelled("cancel requested during v2 audio extract")
        if not clip.asset.exists():
            raise err("NOT_FOUND", f"audio asset missing: {clip.asset}",
                      location={"audio": i},
                      suggestions=[{"hint": "ingest the audio asset first"}])
        bed = tmp / f"bed_{i}.wav"
        # Post-fold output clock: beds authored after a crossfade boundary
        # start earlier by the overlap, matching the picture and v1.
        authored_start = int(clip.start_frame) - audio_start_shift(
            spec, int(clip.start_frame))
        delay_ms = int(max(0.0, authored_start / fps) * 1000)
        dur_sec = clip.duration_frames / fps
        extract: list[str] = [s.ffmpeg_bin, "-y", "-v", "error",
                              "-ss", f"{max(clip.src_in_sec, 0.0):.3f}",
                              "-i", str(clip.asset),
                              "-t", f"{dur_sec:.3f}"]
        chain: list[str] = []
        if abs(float(clip.gain_db)) > 1e-9:
            # Per-clip static gain before the timeline delay (v1 applies its
            # gain stage in the same position: after EQ/space, before delay).
            chain.append(f"volume={_db_to_gain(clip.gain_db):.6f}")
        if chain:
            extract += ["-af", ",".join(chain)]
        extract += ["-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(bed)]
        _run(extract)
        if delay_ms > 0:
            delayed = tmp / f"bed_{i}_d.wav"
            _run([s.ffmpeg_bin, "-y", "-v", "error", "-i", str(bed),
                  "-af", f"adelay={delay_ms}|{delay_ms}",
                  "-c:a", "pcm_s16le", str(delayed)])
            bed = delayed
        tagged.append((clip, bed))
    beds = [bed for _, bed in tagged]
    if duck is None and loud is None:
        mixed = tmp / "mixed.wav"
        if len(beds) == 1:
            _run([s.ffmpeg_bin, "-y", "-v", "error", "-i", str(beds[0]),
                  "-af", f"apad,atrim=duration={out_dur:.3f},asetpts=PTS-STARTPTS",
                  "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(mixed)])
        else:
            inputs: list[str] = []
            for bed in beds:
                inputs += ["-i", str(bed)]
            _run([s.ffmpeg_bin, "-y", "-v", "error", *inputs,
                  "-filter_complex",
                  f"amix=inputs={len(beds)}:normalize=0,"
                  f"apad,atrim=duration={out_dur:.3f},asetpts=PTS-STARTPTS",
                  "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(mixed)])
    else:
        if duck is not None:
            # check_support guarantees both buses non-empty.
            voice = [bed for clip, bed in tagged if clip.bus == "voice"]
            music = [bed for clip, bed in tagged if clip.bus == "music"]
            vbus = _mix_wavs(s, voice, tmp, "voice", cancel)
            mbus = _mix_wavs(s, music, tmp, "music", cancel)
            premix = _duck_buses(s, vbus, mbus, duck, tmp)
        elif len(beds) == 1:
            premix = beds[0]
        else:
            premix = _mix_wavs(s, beds, tmp, "premix", cancel)
        chain = []
        if duck is None:
            # v1 applies the limiter after every mix; the duck path
            # already carries it inside _duck_buses.
            chain.append("alimiter=limit=0.9")
        if loud is not None:
            measured = None
            if loud.mode == "two_pass":
                measured = _measure_bed(s, premix)
            chain.append(_loudnorm_filter(loud, measured))
        # Bound the WAV by samples even if FFmpeg synthesizes non-advancing
        # timestamps after a policy filter. Loudnorm can change the rate.
        samples = round(out_dur * 48000)
        chain += ["aresample=48000", f"apad=whole_len={samples}",
                  f"atrim=end_sample={samples}", "asetpts=PTS-STARTPTS"]
        mixed = tmp / "mixed.wav"
        _run([s.ffmpeg_bin, "-y", "-v", "error", "-i", str(premix),
              "-af", ",".join(chain),
              "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(mixed)])
    muxed = tmp / "muxed.mp4"
    _run([s.ffmpeg_bin, "-y", "-v", "error", "-i", str(silent),
          "-i", str(mixed),
          "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
          *ffmpeg_backend._aac_coder_args(_ffmpeg_major(s)),
          "-movflags", "+faststart", "-t", f"{out_dur:.3f}", str(muxed)])
    return muxed


# ---------------------------------------------------------------------------
# Cache (content-addressed, validated hits, no partial as done)
# ---------------------------------------------------------------------------


def _file_digest(path: Path) -> str:
    """Streaming SHA-256 of a source file (content identity, not mtime).

    A same-size in-place rewrite with a restored mtime is a different input
    and MUST miss the cache; mtime+size is not an identity. Hashing is O(file
    size) once per key computation; render cost dwarfs it for real footage.
    Falls back to a stat marker only when the file cannot be read (the caller
    then re-renders and fails loudly elsewhere).
    """
    try:
        digest = hashlib.sha256()
        with Path(path).open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        try:
            st = Path(path).stat()
            return f"unreadable|{st.st_mtime_ns}|{st.st_size}"
        except OSError:
            return "unreadable|missing"


def _source_fingerprint(spec: VideoSliceSpec) -> str:
    """Source identity: path + content digest + every timing/effect param."""
    parts: list[str] = []
    for src in spec.sources:
        path = str((src.params or {}).get("path", ""))
        if src.kind in ("image", "video") and path and Path(path).exists():
            parts.append(f"{path}|{_file_digest(Path(path))}")
        elif src.kind == "color":
            parts.append(f"color:{(src.params or {}).get('color', '#000000')}")
        else:
            parts.append(f"{src.kind}:{path}")
        # Full params (speed/src_in/src_rate/...) are part of the identity:
        # two specs over the same file with different windows must never
        # share a cache key (a false hit would serve the wrong mp4).
        parts.append("params:" + json.dumps(dict(src.params or {}),
                                            sort_keys=True, default=str))
        grade = dict(src.grade or {})
        if grade:
            parts.append("grade:" + json.dumps(grade, sort_keys=True))
        if src.vcm_frames:
            digest = hashlib.sha256()
            for key in sorted(src.vcm_frames):
                digest.update(str(key).encode())
                digest.update(src.vcm_frames[key])
            parts.append("vcm:" + digest.hexdigest())
        parts.append(f"vcmfit:{src.vcm_fit}|{src.vcm_dx}|{src.vcm_dy}")
        if src.vfr_pts:
            digest = hashlib.sha256()
            for stamp in src.vfr_pts:
                digest.update(f"{stamp.numerator}/{stamp.denominator};"
                              .encode("utf-8"))
            parts.append("vfr:" + digest.hexdigest())
    for clip in spec.audio:
        if clip.asset.exists():
            parts.append(f"audio:{clip.asset}|{_file_digest(clip.asset)}"
                         f"|{clip.start_frame}|{clip.duration_frames}"
                         f"|{clip.src_in_sec}|{clip.gain_db}|{clip.muted}"
                         f"|{clip.bus}")
        else:
            parts.append(f"audio:{clip.asset}")
    if spec.duck is not None:
        parts.append("duck:" + json.dumps(spec.duck.model_dump(),
                                          sort_keys=True, default=str))
    if spec.loudness is not None:
        parts.append("loudness:" + json.dumps(spec.loudness.model_dump(),
                                              sort_keys=True, default=str))
    for cap in spec.captions:
        parts.append(f"caption:{cap.text}|{cap.style_id}|{cap.font_family}"
                     f"|{cap.start_frame}|{cap.duration_frames}")
    parts.extend(f"font:{_file_digest(path)}" for path in spec.caption_font_paths)
    for ov in spec.overlays:
        digest = hashlib.sha256(np_bytes(ov.image))
        parts.append(f"overlay:{digest.hexdigest()}|{ov.opacity}|{ov.dx}|{ov.dy}"
                     f"|{ov.start_frame}|{ov.duration_frames}")
    return "|".join(parts)


def np_bytes(image: Any) -> bytes:
    """Stable bytes for an overlay image (straight RGBA pixels).

    Alpha is included: two overlays with identical RGB but different alpha
    must never share a cache key (false hits served the wrong mp4).
    """
    return image.convert("RGBA").tobytes()


def composition_cache_key(spec: VideoSliceSpec) -> str:
    """Content signature: renderer + canvas + rate + spec + source bytes."""
    canonical = json.dumps({
        "renderer": RENDERER_VERSION,
        "canvas": [spec.width, spec.height],
        "fps": [spec.fps_num, spec.fps_den],
        "durations": [s.duration_frames for s in spec.sources],
        "kinds": [s.kind for s in spec.sources],
        "transitions": list(spec.transitions),
        "transition_durations": list(spec.transition_durations),
        "audio": [(str(c.asset), c.start_frame, c.duration_frames,
                   c.src_in_sec, c.gain_db, c.muted, c.bus)
                  for c in spec.audio],
        "duck": spec.duck.model_dump() if spec.duck is not None else None,
        "loudness": (spec.loudness.model_dump()
                     if spec.loudness is not None else None),
        "captions": [(c.text, c.style_id, c.font_family, c.start_frame,
                      c.duration_frames) for c in spec.captions],
        "sources": _source_fingerprint(spec),
    }, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _cache_usable(s: Settings, path: Path, expect_frames: int,
                  fps_num: int, fps_den: int,
                  width: int | None = None,
                  height: int | None = None) -> bool:
    """Cache-hit validation: decodable + duration + canvas match.

    A same-duration but wrong-resolution (or poisoned) file must be a miss:
    the sidecar/name proves identity of inputs, never the bytes.
    """
    try:
        if not path.is_file() or path.stat().st_size <= 0:
            return False
    except OSError:
        return False
    try:
        info = probe_streams(s, path)
    except Exception:  # noqa: BLE001 — doubt means re-render, never false hit
        return False
    if float(info.get("duration", 0) or 0) <= 0:
        return False
    if width is not None and int(info.get("width", 0) or 0) != int(width):
        return False
    if height is not None and int(info.get("height", 0) or 0) != int(height):
        return False
    got_num = int(info.get("fps_num", 0) or 0)
    got_den = int(info.get("fps_den", 1) or 1)
    if got_num > 0:
        expected_rate = fps_num / fps_den
        if abs(got_num / got_den - expected_rate) > 0.01:
            return False
    expect = video_duration_sec(expect_frames, fps_num, fps_den)
    # Tight, frame-scaled tolerance: the old flat 0.25 s accepted a 1-frame
    # file for a 3-frame spec (a decodable false hit).
    frame_sec = float(fps_den) / float(fps_num)
    tolerance = max(0.04, 1.5 * frame_sec)
    return abs(float(info["duration"]) - expect) <= tolerance


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------


def _decode_base(spec: VideoSliceSpec, src: SliceSource, index: int,
                 local: int) -> tuple[Image.Image, dict[str, float]]:
    """Decode the base pixels for one segment-relative ``local`` frame."""
    params = dict(src.params or {})
    if src.kind == "color":
        raw = str(params.get("color", "#000000"))
        if len(raw) == 7:
            rgb = tuple(int(raw[i:i + 2], 16) for i in (1, 3, 5))
        elif len(raw) == 9:
            rgb = tuple(int(raw[i:i + 2], 16) for i in (1, 3, 5))
        else:
            raise err("SCHEMA", f"color must be #RRGGBB[AA], got {raw!r}",
                      location={"source": index},
                      suggestions=[{"hint": "use e.g. #FF0000"}])
        return Image.new("RGBA", (spec.width, spec.height), (*rgb, 255)), {}
    if src.kind == "image":
        return decode_image(str(params.get("path", "")),
                            spec.width, spec.height), dict(src.grade or {})
    if src.kind == "video":
        params = dict(src.params or {})
        src_in = int(params.get("src_in", 0) or 0)
        path = str(params.get("path", ""))
        # Still image on a video slot: v1 loops the still (media_decode of an
        # image asset). cv2 cannot seek frame N of a 1-frame file, so decode
        # it through Pillow for every local frame (matching v1 exactly).
        if is_single_frame_image(path):
            return decode_still_looped(path, spec.width, spec.height), \
                dict(src.grade or {})
        decoder = get_decoder(path)
        if src.vfr_pts:
            index = map_vfr_output_index(src.vfr_pts, src_in, local,
                                         spec.fps_num, spec.fps_den)
            rgb = decoder.read_vfr(list(src.vfr_pts), index)
        else:
            speed_num, speed_den = _parse_speed(params)
            rate_num, rate_den = _parse_src_rate(params, spec.fps_num,
                                                 spec.fps_den)
            mapped = map_source_frame_at_speed(
                local, rate_num, rate_den, spec.fps_num, spec.fps_den,
                speed_num, speed_den)
            rgb = decoder.read(src_in + mapped)
        img = Image.fromarray(rgb, "RGB").convert("RGBA")
        return _cover_fit(img, spec.width, spec.height), dict(src.grade or {})
    _unsup("unknown-source", f"unknown source kind {src.kind!r}", source=index)
    raise AssertionError("unreachable")


def _burn_captions_ass(s: Settings, silent: Path, spec: VideoSliceSpec,
                       tmp: Path) -> Path:
    """Burn static captions with the shared ASS writer and any project fonts."""
    from shutil import copyfile

    from vidcraft.domain.models import Canvas, Clip, Project, Track
    from vidcraft.render.subtitle_ass import write_ass

    clips = [Clip(id=f"cap{i}", asset_id="", track_id="T",
                  start_frame=cap.start_frame,
                  duration_frames=cap.duration_frames,
                  text=cap.text, style_id=cap.style_id,
                  font_family=cap.font_family)
             for i, cap in enumerate(spec.captions)]
    project = Project(
        project_id="v2slice", timebase=Timebase(fps_num=spec.fps_num,
                                                fps_den=spec.fps_den),
        canvas=Canvas(width=spec.width, height=spec.height),
        tracks=[Track(id="T", type="text", clips=clips)],
    )
    burned = (tmp / "burned.mp4").resolve()
    with tempfile.TemporaryDirectory(prefix="caption-", dir=tmp) as staging:
        work = Path(staging)
        if write_ass(project, work / "slice.ass", fonts=s.caption_fonts) is None:
            return silent
        ass_filter = "ass=slice.ass"
        if spec.caption_font_paths:
            fonts = work / "fonts"
            fonts.mkdir()
            for index, font in enumerate(spec.caption_font_paths):
                if font.suffix.lower() not in (".ttf", ".otf", ".ttc") or not font.is_file():
                    raise err("MEDIA", "A project caption font is unavailable")
                copyfile(font, fonts / f"{index}{font.suffix.lower()}")
            ass_filter += ":fontsdir=fonts"
        _run([s.ffmpeg_bin, "-y", "-v", "error", "-i", str(silent.resolve()),
              "-vf", ass_filter, "-c:v", "libx264", "-preset", "ultrafast",
              "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(burned)], cwd=work)
    return burned


def _cleanup_slice_work(work: Path) -> None:
    """Remove every transient file this slice can create in ``work``."""
    for pattern in ("silent-*.mp4", "final-*.mp4", "bed_*.wav", "*_mix.wav"):
        for leftover in work.glob(pattern):
            try:
                leftover.unlink()
            except OSError:
                pass
    for name in ("mixed.wav", "muxed.mp4", "ducked.wav", "burned.mp4",
                 "slice.ass"):
        try:
            (work / name).unlink()
        except OSError:
            pass


def render_slice(spec: VideoSliceSpec, out: Path, *,
                 settings: Settings | None = None,
                 cancel: Callable[[], bool] | None = None,
                 on_frame: Callable[[int, int], None] | None = None,
                 work_dir: Path | None = None) -> VideoSliceResult:
    """Render the supported slice to ``out`` (mp4). Never half-publishes."""
    s = settings or Settings()
    total = ensure_supported(spec)
    out_dur = video_duration_sec(total, spec.fps_num, spec.fps_den)

    # A private work dir per render: the default used to be a shared
    # ``_v2video`` whose glob cleanup could delete another concurrent
    # render's in-flight files. Callers may still pass one explicitly.
    own_work = work_dir is None
    work = (Path(work_dir) if work_dir is not None
            else out.parent / f"_v2video_{uuid.uuid4().hex[:8]}")
    if cancel is not None and cancel():
        raise Cancelled("cancel requested before v2 video render")

    # Cut + crossfade assembly: one plan entry per output frame. Overlap
    # boundaries shrink the output (the v1 xfade model); pure cuts keep
    # every source frame 1:1.
    plan = _frame_plan(spec)
    if len(plan) != total:
        raise RuntimeError(
            f"v2 frame plan covers {len(plan)} frames, expected {total}")

    work.mkdir(parents=True, exist_ok=True)
    tmp_video = work / f"silent-{uuid.uuid4().hex[:8]}.mp4"
    encoder: subprocess.Popen[bytes] | None = None
    try:
        # STREAMING (W8-01): compose one frame, write it to the encoder, drop
        # the reference, repeat. Retained frame memory is O(1) in timeline
        # length; the encoder pipe applies backpressure. Cancellation aborts
        # the encoder and never publishes a partial file.
        encoder = _open_encoder(s, spec, tmp_video)
        for out_frame, entry in enumerate(plan):
            if cancel is not None and cancel():
                raise Cancelled("cancel requested during v2 frame compose")
            frame = _compose_output_frame(spec, out_frame, entry)
            _write_encoder(encoder, frame, out_frame + 1, total, cancel)
            del frame
            if on_frame is not None:
                on_frame(out_frame + 1, total)
        _finish_encoder(encoder)
        encoder = None  # finished; do not signal it again

        if spec.captions:
            # libass burn re-encodes the silent video (same frames);
            # the audio mux below copies this picture untouched.
            tmp_video = _burn_captions_ass(s, tmp_video, spec, work)
        muxed = _mux_audio_bed(s, tmp_video, spec, out_dur, work, cancel)
        staged = muxed if muxed is not None else tmp_video
        final_tmp = work / f"final-{uuid.uuid4().hex[:8]}.mp4"
        if staged != final_tmp:
            try:
                if final_tmp.exists():
                    final_tmp.unlink()
            except OSError:
                pass
            replace_file(staged, final_tmp)
            staged = final_tmp
        try:
            probe_streams(s, staged)
        except Exception as exc:  # noqa: BLE001 — keep an existing output on a probe error
            raise RuntimeError(f"v2 video render produced no decodable file: {exc}") from exc
        out.parent.mkdir(parents=True, exist_ok=True)
        replace_file(staged, out)
    except Cancelled:
        if encoder is not None:
            _encoder_stderr(encoder)
        raise
    except Exception:
        if encoder is not None:
            _encoder_stderr(encoder)
        raise
    finally:
        # Runs for success, cancel and failure alike: a failed/cancelled
        # render never leaves partials behind, and the private work dir is
        # removed. A previous good `out` is untouched.
        _cleanup_slice_work(work)
        if own_work:
            import shutil

            shutil.rmtree(work, ignore_errors=True)
    return VideoSliceResult(path=out, width=spec.width, height=spec.height,
                            fps_num=spec.fps_num, fps_den=spec.fps_den,
                            frame_count=total, duration_sec=out_dur,
                            cache_hit=False,
                            warnings=[{"code": "V2VIDEO_SLICE",
                                       "severity": "warn",
                                       "message": "minimal v2 video slice; "
                                                  "v1 remains the delivery path"}])


def render_slice_cached(spec: VideoSliceSpec, out_dir: Path, *,
                        settings: Settings | None = None,
                        cancel: Callable[[], bool] | None = None,
                        on_frame: Callable[[int, int], None] | None = None,
                        ) -> VideoSliceResult:
    """Content-addressed render: validated hit returns the cached file."""
    s = settings or Settings()
    total = ensure_supported(spec)
    key = composition_cache_key(spec)
    out_dir.mkdir(parents=True, exist_ok=True)
    cached = out_dir / f"v2video_{key}.mp4"
    if _cache_usable(s, cached, total, spec.fps_num, spec.fps_den,
                     spec.width, spec.height):
        return VideoSliceResult(
            path=cached, width=spec.width, height=spec.height,
            fps_num=spec.fps_num, fps_den=spec.fps_den, frame_count=total,
            duration_sec=video_duration_sec(total, spec.fps_num, spec.fps_den),
            cache_hit=True, warnings=[])
    # Unique work + staging names: concurrent same-key renders must not
    # delete each other's in-flight files, and a failed re-render must never
    # leave a stale/poisoned file under the cache name looking like success.
    token = uuid.uuid4().hex[:8]
    work = out_dir / f"_work_{key[:12]}_{token}"
    staging = out_dir / f".v2video_{key}.{token}.tmp.mp4"
    try:
        result = render_slice(spec, staging, settings=s, cancel=cancel,
                              on_frame=on_frame, work_dir=work)
        if not _cache_usable(s, staging, total, spec.fps_num, spec.fps_den,
                             spec.width, spec.height):
            raise RuntimeError("v2 render did not produce a valid staged file")
        replace_file(staging, cached)
        result.path = cached
        result.cache_hit = False
        return result
    finally:
        try:
            if staging.exists():
                staging.unlink()
        except OSError:
            pass
        import shutil

        shutil.rmtree(work, ignore_errors=True)

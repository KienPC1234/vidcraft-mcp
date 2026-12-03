"""Minimal honest RenderIR v2 video path (W5-05 vertical slice).

Executes a documented SUBSET of ``RenderPlanV2``-shaped timelines to a real
mp4: rational frame scheduling, host-side source decode (images via Pillow,
video via cv2), per-frame grading delegated to the still-stage executor
(:mod:`vidcraft.render.executor_v2` — imported, never modified), Pillow alpha
overlays, cut-only concatenation, VCM frame ingest (frames produced by
:mod:`vidcraft.render.scene_runtime` — this module never touches a browser),
audio passthrough muxed with ``apad``/``atrim`` so A/V sync is exact by
construction, content-addressed segment caching, and cancellation/failure
cleanup that never presents partial outputs as done.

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
* ``video-decode`` — cv2 host-side decode at speed 1.0, no ramp.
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
  skipped (all-muted renders silent). Ducking/loudnorm have no slice
  representation and raise explicitly when passed.
* ``vcm-ingest`` — caller-supplied PNG bytes per output frame (produced e.g.
  by ``scene_runtime``); composited as full-frame overlays.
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
  presented as done (atomic publish via tmp + ``os.replace``).

``UNSUPPORTED`` (typed ``DomainError``, never silently rendered wrong):

* ``speed-curves`` — float ``speed != 1.0``, ``speed_curve``,
  ``time.reverse``, ``time.freeze``, any speed on stills (v1 renders
  still-speed as a no-op; refusing is louder than ignoring).
* ``audio-duck`` / ``audio-loudness`` — sidechain + loudnorm stay in v1
  (passing ``audio_duck``/``audio_loudness`` raises explicitly).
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

import hashlib
import io
import json
import os
import subprocess
import uuid
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable

from PIL import Image
from pydantic import BaseModel, Field

from vidcraft.domain.errors import DomainError, err
from vidcraft.domain.models import Timebase
from vidcraft.render import executor_v2, ir_v2
from vidcraft.settings import Settings
from vidcraft.storage.jobs import Cancelled

__all__ = [
    "PARITY_V2VIDEO",
    "RENDERER_VERSION",
    "VideoSliceSpec",
    "VideoSliceResult",
    "audio_duration_sec",
    "check_support",
    "composition_cache_key",
    "decode_image",
    "decode_video_frame",
    "ensure_supported",
    "frame_timestamp",
    "map_source_frame",
    "map_source_frame_at_speed",
    "map_vfr_stamps",
    "probe_streams",
    "render_slice",
    "render_slice_cached",
    "schedule_frames",
    "video_duration_sec",
]

#: Bump when scheduling/decode/compose/encode semantics change.
RENDERER_VERSION = "vidcraft-v2video/3"

#: Feature -> "supported" | "unsupported". ``check_support`` + the parity test
#: assert this table against real specs; nothing is marked supported without
#: harness proof, and v1 output is never changed to match v2.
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
    "vcm-ingest": "supported",
    "vcm-placement": "supported",
    "audio-passthrough": "supported",
    "cache": "supported",
    "cancel-cleanup": "supported",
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
    audio_duck: dict[str, Any] = Field(default_factory=dict)
    audio_loudness: dict[str, Any] = Field(default_factory=dict)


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
    total = sum(s.duration_frames for s in spec.sources) \
        - sum(d for tid, d in windows
              if tid in _CROSSFADE_IDS and d > 0)
    for i, ov in enumerate(spec.overlays):
        if ov.start_frame >= total:
            unsupported.append({"feature": "overlay-window",
                                "overlay": i, "start_frame": ov.start_frame,
                                "reason": "window starts past the end of "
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
    # The slice composes every frame in RAM before encoding (no streaming
    # yet): cap the canvas and length honestly instead of risking an OOM.
    if spec.width * spec.height > 3840 * 2160:
        raise err("UNSUPPORTED",
                  f"canvas {spec.width}x{spec.height} exceeds the in-RAM "
                  "slice cap of 3840x2160",
                  location={"width": spec.width, "height": spec.height},
                  suggestions=[{"hint": "render 4K through the v1 path"}])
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
    total = int(report["total_frames"])
    # In-RAM compose (see canvas cap above): refuse slices whose decoded
    # frames would exhaust memory instead of OOMing mid-render.
    if total * spec.width * spec.height * 4 > 2 * 1024 * 1024 * 1024:
        raise err("UNSUPPORTED",
                  f"slice needs ~{total * spec.width * spec.height * 4 // (1024 * 1024)} MiB "
                  "of frame RAM (cap 2 GiB)",
                  location={"total_frames": total},
                  suggestions=[{"hint": "split the slice or use the v1 path"}])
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
    ratio = max(width / frame.width, height / frame.height)
    resized = frame.resize((max(1, int(frame.width * ratio)),
                            max(1, int(frame.height * ratio))),
                           Image.Resampling.LANCZOS)
    left = (resized.width - width) // 2
    top = (resized.height - height) // 2
    return resized.crop((left, top, left + width, top + height))


def decode_video_frame(path: str | Path, frame_index: int,
                       width: int, height: int) -> Image.Image:
    """Decode one video frame host-side (cv2) and cover-fit it (RGBA)."""
    import cv2  # local import: keeps module importable without cv2

    if frame_index < 0:
        raise err("SCHEMA", "frame_index must be >= 0",
                  location={"frame_index": frame_index},
                  suggestions=[{"hint": "use whole source frames"}])
    cap = cv2.VideoCapture(str(path))
    try:
        if not cap.isOpened():
            raise err("NOT_FOUND" if not Path(path).exists() else "MEDIA",
                      f"video source not openable: {path}",
                      location={"path": str(path)},
                      suggestions=[{"hint": "ingest a decodable mp4 first"}])
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(frame_index))
        ok, frame = cap.read()
        if not ok or frame is None:
            raise err("MEDIA", f"video source has no frame {frame_index}: {path}",
                      location={"path": str(path), "frame": frame_index},
                      suggestions=[{"hint": "keep src_in inside the source"}])
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    finally:
        cap.release()
    img = Image.fromarray(rgb, "RGB").convert("RGBA")
    ratio = max(width / img.width, height / img.height)
    resized = img.resize((max(1, int(img.width * ratio)),
                          max(1, int(img.height * ratio))),
                         Image.Resampling.LANCZOS)
    left = (resized.width - width) // 2
    top = (resized.height - height) // 2
    return resized.crop((left, top, left + width, top + height))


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


def _composite_overlays(base: Image.Image,
                        overlays: list[SliceOverlay],
                        out_frame: int) -> Image.Image:
    """Straight-alpha ``normal``-mode Pillow overlays over a frame window.

    Overlays whose ``[start_frame, start_frame + duration_frames)`` window
    excludes ``out_frame`` are skipped (a ``None`` duration runs to the end
    of the plan); the base outside an active window is untouched.
    """
    canvas = base.convert("RGBA")
    for ov in overlays:
        if out_frame < ov.start_frame:
            continue
        if (ov.duration_frames is not None
                and out_frame >= ov.start_frame + ov.duration_frames):
            continue
        over = ov.image.convert("RGBA")
        opacity = float(ov.opacity)
        if opacity < 1.0:
            alpha = over.getchannel("A").point(lambda v: int(v * opacity))
            over.putalpha(alpha)
        layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        layer.alpha_composite(over, (int(ov.dx), int(ov.dy)))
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
                  suggestions=[{"hint": "pass PNG bytes from scene_runtime"}]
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
    (progress ``(k + 1) / (d + 1)`` — pure endpoints live outside the
    window, matching the v1 xfade overlap model). Assumes ``ensure_supported``
    passed (handles validated there).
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
        blended = _fx.apply_transition("tx.crossfade", graded_a, graded_b,
                                       (int(k) + 1) / (int(d) + 1), {})
        return _finish_frame(blended, spec, out_frame)
    _, seg, local = entry
    base, grade = _decode_base(spec, spec.sources[seg], seg, int(local))
    return _finish_frame(_grade_frame(base, grade, spec.width,
                                      spec.height), spec, out_frame)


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
         data: bytes | None = None) -> None:
    try:
        proc = subprocess.run(cmd, input=data, capture_output=True,
                              timeout=timeout, shell=False)
    except FileNotFoundError as exc:
        raise RuntimeError("ffmpeg not found. Install FFmpeg 7.") from exc
    if proc.returncode != 0:
        raise RuntimeError(
            f"ffmpeg failed: {(proc.stderr or b'').decode(errors='replace')[-800:]}")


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
                           "video_duration": None, "audio_duration": None}
    for stream in streams:
        try:
            dur = float(stream.get("duration", 0) or 0)
        except (TypeError, ValueError):
            dur = 0.0
        if stream.get("codec_type") == "video" and out["video_duration"] is None:
            out["video_duration"] = dur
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


def _encode_silent(s: Settings, frames: list[Image.Image], spec: VideoSliceSpec,
                   tmp_video: Path, cancel: Callable[[], bool] | None,
                   on_frame: Callable[[int, int], None] | None = None) -> None:
    """Pipe raw RGB frames to the pinned ffmpeg (silent video first)."""
    cmd = [s.ffmpeg_bin, "-y", "-v", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{spec.width}x{spec.height}",
           "-r", f"{spec.fps_num}/{spec.fps_den}",
           "-i", "-",
           "-an", "-c:v", "libx264", "-preset", "ultrafast",
           "-pix_fmt", "yuv420p", "-movflags", "+faststart",
           str(tmp_video)]
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, shell=False)
    except FileNotFoundError as exc:
        raise RuntimeError("ffmpeg not found. Install FFmpeg 7.") from exc
    try:
        assert proc.stdin is not None
        for i, frame in enumerate(frames):
            if cancel is not None and cancel():
                try:
                    proc.kill()
                except OSError:
                    pass
                raise Cancelled("cancel requested during v2 video encode")
            proc.stdin.write(frame.convert("RGB").tobytes())
            if on_frame is not None:
                on_frame(i + 1, len(frames))
        proc.stdin.close()
        _, serr = proc.communicate(timeout=300)
        if proc.returncode != 0:
            raise RuntimeError(
                f"ffmpeg encode failed: "
                f"{(serr or b'').decode(errors='replace')[-800:]}")
    except Cancelled:
        try:
            proc.kill()
        except OSError:
            pass
        raise
    except Exception:
        try:
            proc.kill()
        except OSError:
            pass
        raise


def _mux_audio_bed(s: Settings, silent: Path, spec: VideoSliceSpec,
                   out_dur: float, tmp: Path,
                   cancel: Callable[[], bool] | None) -> Path | None:
    """Extract/mix audio beds to exactly ``out_dur`` and mux with copy video."""
    audible = [clip for clip in spec.audio if not clip.muted]
    if not audible:
        return None
    fps = spec.fps_num / max(spec.fps_den, 1)
    beds: list[Path] = []
    for i, clip in enumerate(audible):
        if cancel is not None and cancel():
            raise Cancelled("cancel requested during v2 audio extract")
        if not clip.asset.exists():
            raise err("NOT_FOUND", f"audio asset missing: {clip.asset}",
                      location={"audio": i},
                      suggestions=[{"hint": "ingest the audio asset first"}])
        bed = tmp / f"bed_{i}.wav"
        delay_ms = int(max(0.0, clip.start_frame / fps) * 1000)
        extract: list[str] = [s.ffmpeg_bin, "-y", "-v", "error",
                              "-ss", f"{max(clip.src_in_sec, 0.0):.3f}",
                              "-i", str(clip.asset),
                              "-t", f"{clip.duration_frames / fps:.3f}"]
        if abs(float(clip.gain_db)) > 1e-9:
            # Per-clip static gain before the timeline delay (v1 applies its
            # gain stage in the same position: after EQ/space, before delay).
            extract += ["-af", f"volume={_db_to_gain(clip.gain_db):.6f}"]
        extract += ["-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(bed)]
        _run(extract)
        if delay_ms > 0:
            delayed = tmp / f"bed_{i}_d.wav"
            _run([s.ffmpeg_bin, "-y", "-v", "error", "-i", str(bed),
                  "-af", f"adelay={delay_ms}|{delay_ms}",
                  "-c:a", "pcm_s16le", str(delayed)])
            bed = delayed
        beds.append(bed)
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
    muxed = tmp / "muxed.mp4"
    _run([s.ffmpeg_bin, "-y", "-v", "error", "-i", str(silent),
          "-i", str(mixed),
          "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
          "-movflags", "+faststart", "-t", f"{out_dur:.3f}", str(muxed)])
    return muxed


# ---------------------------------------------------------------------------
# Cache (content-addressed, validated hits, no partial as done)
# ---------------------------------------------------------------------------


def _source_fingerprint(spec: VideoSliceSpec) -> str:
    """Source identity: path + mtime + size (mtime/size proxy, NOT a content
    hash — copy-mode sha256 belongs to the asset manifest, not this slice)."""
    parts: list[str] = []
    for src in spec.sources:
        path = str((src.params or {}).get("path", ""))
        if src.kind in ("image", "video") and path and Path(path).exists():
            st = Path(path).stat()
            parts.append(f"{path}|{st.st_mtime_ns}|{st.st_size}")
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
    for clip in spec.audio:
        if clip.asset.exists():
            st = clip.asset.stat()
            parts.append(f"audio:{clip.asset}|{st.st_mtime_ns}|{st.st_size}"
                         f"|{clip.start_frame}|{clip.duration_frames}"
                         f"|{clip.src_in_sec}|{clip.gain_db}|{clip.muted}")
        else:
            parts.append(f"audio:{clip.asset}")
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
                   c.src_in_sec, c.gain_db, c.muted) for c in spec.audio],
        "sources": _source_fingerprint(spec),
    }, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _cache_usable(s: Settings, path: Path, expect_frames: int,
                  fps_num: int, fps_den: int) -> bool:
    """Cache-hit validation: non-empty + ffprobe-decodable + duration match."""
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
    expect = video_duration_sec(expect_frames, fps_num, fps_den)
    return abs(float(info["duration"]) - expect) < 0.25


def _atomic_publish(src: Path, final: Path) -> None:
    """Atomically publish ``src`` as ``final`` (``os.replace`` is atomic)."""
    os.replace(src, final)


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
        speed_num, speed_den = _parse_speed(params)
        rate_num, rate_den = _parse_src_rate(params, spec.fps_num,
                                             spec.fps_den)
        mapped = map_source_frame_at_speed(
            local, rate_num, rate_den, spec.fps_num, spec.fps_den,
            speed_num, speed_den)
        return decode_video_frame(str(params.get("path", "")),
                                  src_in + mapped,
                                  spec.width, spec.height), dict(src.grade or {})
    _unsup("unknown-source", f"unknown source kind {src.kind!r}", source=index)
    raise AssertionError("unreachable")


def render_slice(spec: VideoSliceSpec, out: Path, *,
                 settings: Settings | None = None,
                 cancel: Callable[[], bool] | None = None,
                 on_frame: Callable[[int, int], None] | None = None,
                 work_dir: Path | None = None) -> VideoSliceResult:
    """Render the supported slice to ``out`` (mp4). Never half-publishes."""
    s = settings or Settings()
    total = ensure_supported(spec)
    out_dur = video_duration_sec(total, spec.fps_num, spec.fps_den)

    work = Path(work_dir) if work_dir is not None else out.parent / "_v2video"
    work.mkdir(parents=True, exist_ok=True)
    if cancel is not None and cancel():
        raise Cancelled("cancel requested before v2 video render")

    # Cut + crossfade assembly: one plan entry per output frame. Overlap
    # boundaries shrink the output (the v1 xfade model); pure cuts keep
    # every source frame 1:1.
    plan = _frame_plan(spec)
    if len(plan) != total:
        raise RuntimeError(
            f"v2 frame plan covers {len(plan)} frames, expected {total}")

    frames: list[Image.Image] = []
    try:
        for out_frame, entry in enumerate(plan):
            if cancel is not None and cancel():
                raise Cancelled("cancel requested during v2 frame compose")
            frames.append(_compose_output_frame(spec, out_frame, entry))
            if on_frame is not None:
                on_frame(len(frames), total)

        tmp_video = work / f"silent-{uuid.uuid4().hex[:8]}.mp4"
        try:
            _encode_silent(s, frames, spec, tmp_video, cancel)
            muxed = _mux_audio_bed(s, tmp_video, spec, out_dur, work, cancel)
            staged = muxed if muxed is not None else tmp_video
            final_tmp = work / f"final-{uuid.uuid4().hex[:8]}.mp4"
            if staged != final_tmp:
                try:
                    if final_tmp.exists():
                        final_tmp.unlink()
                except OSError:
                    pass
                os.replace(staged, final_tmp)
                staged = final_tmp
            out.parent.mkdir(parents=True, exist_ok=True)
            _atomic_publish(staged, out)
        finally:
            for leftover in work.glob("silent-*.mp4"):
                try:
                    leftover.unlink()
                except OSError:
                    pass
            for leftover in work.glob("final-*.mp4"):
                try:
                    leftover.unlink()
                except OSError:
                    pass
            for leftover in work.glob("bed_*.wav"):
                try:
                    leftover.unlink()
                except OSError:
                    pass
            for name in ("mixed.wav", "muxed.mp4"):
                try:
                    (work / name).unlink()
                except OSError:
                    pass
    except (Cancelled, Exception):
        # Failure cleanup: a failed/cancelled render never leaves `out`
        # behind as if it were done (fresh partials removed; a previous
        # good output is left untouched — absence, never a lie).
        raise
    try:
        probe_streams(s, out)  # decodability gate; raises when unusable
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"v2 video render produced no decodable file: {exc}"
                           ) from exc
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
    if _cache_usable(s, cached, total, spec.fps_num, spec.fps_den):
        return VideoSliceResult(
            path=cached, width=spec.width, height=spec.height,
            fps_num=spec.fps_num, fps_den=spec.fps_den, frame_count=total,
            duration_sec=video_duration_sec(total, spec.fps_num, spec.fps_den),
            cache_hit=True, warnings=[])
    work = out_dir / f"_work_{key[:12]}"
    result = render_slice(spec, cached, settings=s, cancel=cancel,
                          on_frame=on_frame, work_dir=work)
    result.cache_hit = False
    return result

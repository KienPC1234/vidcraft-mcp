"""RenderPlanV2 -> VideoSliceSpec bridge (Wave 7, Gate B).

Converts the proven-exact subset of lowered plans into the v2 video slice
input and renders it. Anything outside the subset raises ``UNSUPPORTED``
with the node id and reason — never rendered wrong, never silently
dropped. Diagnostics from lowering are informational; the verdict always
comes from revalidating the graph here (defense in depth, so hand-built
plans get the same gate).

Consumable subset (each pinned by ``tests/test_wave7_plan_to_slice.py``)
------------------------------------------------------------------------
* Base chain: ``media_decode`` (video, speed 1.0 or an exactly-rational
  constant rate), ``image_decode``, ``color_source``, cut-concatenated;
  gaps pad black via ``color_source``.
* Crossfade-family transitions with sufficient handles and clean params.
  The output shrinks by the overlap (the v1 xfade rule). Refused when any
  audio bed exists (v1 audio-over-xfade clock semantics are not modeled
  here — a follow-up, not a guess).
* Static image overlays: asset kind image, integer x/y, a scale with
  ``480 * scale == image width`` (the v1 PiP rendering rule), full
  opacity, over an explicit output-frame window. Overlay windows are
  remapped through xfade shrinks (post-shrink clock, like v1).
* Audio beds: ``gain_db`` in [-60, 24], speed exactly 1.0, stereo layout,
  no fades/eq/space/motion/curve/effects. Source offsets convert
  frames -> seconds with the stamped source rate.
* Audio duck: a ``duck`` node whose voice/music tails map bed-by-bed
  (constant policy only — finite ``threshold_db``/``ratio`` > 0 and whole
  ``attack_ms``/``release_ms`` >= 0; >= 1 voice and >= 1 music bed after
  the still-bed drop; no folded transition underneath). The exact v1
  sidechain mapping executes in the slice (``audio-duck-constant``).
* Audio loudness: a ``loudness`` node with finite ``target_lufs`` /
  ``true_peak`` and ``mode`` single|two_pass over at least one audible
  bed (the v1 master-bus mapping, measured two-pass included).
* Captions: full-plan static ``caption`` nodes (non-empty text, empty
  karaoke ``words``, empty ``motion``) burned through the v1 ASS writer
  + libass (``caption-static``). Event order follows track order.

Refused (``UNSUPPORTED``): VCM code_scene/code_overlay (the v2 slice has
no browser stage), unmapped duck/loudness params (non-numeric policy,
unknown loudness mode, empty buses, ducking under a folded transition),
caption karaoke words / motion / partial windows, masks/motion/effect
stacks (except the benign static-placement overlay wrapper), video
overlays, non-crossfade transitions, and every adjustment grade (v1
additive eq vs slice still-stage tonemap differ — mapping would need
per-effect proof).
"""
from __future__ import annotations

import os
import threading
from collections import OrderedDict

import math
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Literal

from PIL import Image

from vidcraft.domain.errors import DomainError, err
from vidcraft.render import executor_v2_video as v2v
from vidcraft.render import lowering as _lowering
from vidcraft.settings import Settings
from vidcraft.render.executor_v2_video import (
    AudioDuckPolicy,
    AudioLoudnessPolicy,
    SliceAudio,
    SliceCaption,
    SliceOverlay,
    SliceSource,
    VideoSliceSpec,
)
from vidcraft.render.ir_v2 import IRNodeV2, RenderPlanV2

__all__ = [
    "ADAPTER_SUBSET",
    "compose_direct_overlay",
    "plan_to_slice",
    "render_plan_slice",
    "validate_direct_overlay_clip",
]

#: Human-readable contract of what the adapter consumes (mirrors PARITY).
#: "consumed" = the documented subset maps exactly; anything outside the
#: subset refuses with UNSUPPORTED (never rendered wrong, never dropped).
ADAPTER_SUBSET: dict[str, str] = {
    "base-cuts": "consumed",
    "transition-crossfade": "consumed",
    "constant-speed": "consumed",
    "partial-window-image-overlay": "consumed",
    "audio-gain": "consumed",
    "grades": "refused",
    "captions": "consumed",
    "audio-duck": "consumed",
    "audio-loudness": "consumed",
    "video-overlay": "refused",
    "vcm-render": "refused",
    "motion-masks-fx": "refused",
    "complex-transitions": "refused",
    "audio-over-xfade": "refused",
}


def _unsup(feature: str, message: str, **location: Any) -> Any:
    raise err("UNSUPPORTED", message, location={"feature": feature,
                                                **location},
              suggestions=[{"hint": "render through v1 until the adapter "
                                    "subset covers this feature"}])


#: Decoded still cache is bounded by both entries and pixel bytes (64 MiB),
#: and disabled on Windows where st_ctime is creation time rather than a
#: change timestamp (same-size rewrite + restored mtime would look unchanged).
_NATIVE_IMAGE_CACHE: OrderedDict[tuple[str, int, int, int],
                                 tuple[Image.Image, int]] = OrderedDict()
_NATIVE_IMAGE_LOCK = threading.Lock()
_NATIVE_IMAGE_MAX_ENTRIES = 32
_NATIVE_IMAGE_MAX_BYTES = 64 * 1024 * 1024
_NATIVE_IMAGE_CACHE_ENABLED = os.name != "nt"


def _decode_native_image_cached(path: str, mtime_ns: int, ctime_ns: int,
                                size: int) -> Image.Image:
    key = (path, mtime_ns, ctime_ns, size)
    if not _NATIVE_IMAGE_CACHE_ENABLED:
        with Image.open(path) as handle:
            return handle.convert("RGBA")
    with _NATIVE_IMAGE_LOCK:
        hit = _NATIVE_IMAGE_CACHE.get(key)
        if hit is not None:
            _NATIVE_IMAGE_CACHE.move_to_end(key)
            return hit[0]
    with Image.open(path) as handle:
        image = handle.convert("RGBA")
    nbytes = int(image.width) * int(image.height) * 4
    if nbytes <= _NATIVE_IMAGE_MAX_BYTES:
        with _NATIVE_IMAGE_LOCK:
            _NATIVE_IMAGE_CACHE[key] = (image, nbytes)
            _NATIVE_IMAGE_CACHE.move_to_end(key)
            total = sum(v[1] for v in _NATIVE_IMAGE_CACHE.values())
            while (_NATIVE_IMAGE_CACHE and
                   (len(_NATIVE_IMAGE_CACHE) > _NATIVE_IMAGE_MAX_ENTRIES
                    or total > _NATIVE_IMAGE_MAX_BYTES)):
                _, (_img, dropped) = _NATIVE_IMAGE_CACHE.popitem(last=False)
                total -= dropped
    return image


def _decode_native_image(path: str | Path) -> Image.Image:
    """Decode an overlay/matte still with a stat-keyed bounded cache.

    The returned image is a copy so callers may composite/transform freely;
    any file change (mtime/ctime/size) is a cache miss. Windows skips the
    cache because st_ctime there is creation time, not a change timestamp.
    """
    target = Path(path)
    try:
        st = target.stat()
    except FileNotFoundError:
        raise err("NOT_FOUND", f"overlay image not found: {path}",
                  location={"path": str(path)},
                  suggestions=[{"hint": "ingest the asset first"}]) from None
    except OSError as exc:
        raise err("MEDIA", f"overlay image undecodable: {exc}",
                  location={"path": str(path)},
                  suggestions=[{"hint": "use a PNG/JPEG/WebP still"}]) from exc
    try:
        return _decode_native_image_cached(
            str(target.resolve()), st.st_mtime_ns, st.st_ctime_ns,
            st.st_size).copy()
    except FileNotFoundError:
        raise err("NOT_FOUND", f"overlay image not found: {path}",
                  location={"path": str(path)},
                  suggestions=[{"hint": "ingest the asset first"}]) from None
    except OSError as exc:
        raise err("MEDIA", f"overlay image undecodable: {exc}",
                  location={"path": str(path)},
                  suggestions=[{"hint": "use a PNG/JPEG/WebP still"}]) from exc


def _check_speed(params: dict[str, Any], node_id: str) -> tuple[int, int]:
    """Exact rational rate for a video source (refuses curves/floats)."""
    if params.get("speed_curve"):
        _unsup("speed-curves", "speed_curve has no slice representation",
               node=node_id)
    raw = params.get("speed", 1.0)
    ratio = _lowering._exact_rational_speed(raw, [])
    if ratio is None:
        _unsup("speed-curves",
               f"float speed {raw!r} is not exactly rational", node=node_id)
    assert ratio is not None
    return ratio


def _attach_vfr_table(source: SliceSource, node_id: str,
                      settings: Settings | None,
                      asset_id: str = "",
                      infos: dict[str, Any] | None = None) -> SliceSource:
    """Attach an exact PTS table when the source is VFR (cached scan).

    The fast ``probe()`` only flags ``vfr_suspect``; the controlled
    ``media.pts`` scan runs once per content hash and caches the table, so a
    bridge render uses real presentation timestamps instead of the container
    average. A known-VFR source whose scan fails is refused, never
    average-mapped. When the ingest manifest already recorded ``vfr_suspect``
    for this asset, use it instead of spawning ffprobe for every source during
    a preview compile (legacy manifests without the field still probe).
    """
    if settings is None:
        return source
    path = str(source.params.get("path", ""))
    if not path:
        return source
    from vidcraft.media import probe as _probe
    from vidcraft.media import pts as _pts

    manifest_info = (infos or {}).get(asset_id) if asset_id else None
    suspect: bool | None = None
    if (isinstance(manifest_info, dict) and "vfr_suspect" in manifest_info
            and os.name != "nt"):
        # Trust recorded VFR metadata only when the live file still matches
        # the full ingest stat identity (size+mtime+ctime+dev+ino; POSIX ctime
        # advances on writes). Older manifests, Windows (st_ctime is creation
        # time), or out-of-band replacements re-probe so a VFR source is never
        # silently average-mapped.
        fields = ("file_mtime_ns", "file_ctime_ns", "file_dev", "file_ino")
        if all(manifest_info.get(k) is not None for k in fields):
            try:
                st = Path(path).stat()
                if (st.st_mtime_ns == int(manifest_info["file_mtime_ns"])
                        and st.st_ctime_ns == int(manifest_info["file_ctime_ns"])
                        and st.st_size == int(manifest_info.get("size") or -1)
                        and int(getattr(st, "st_dev", 0)) == int(manifest_info["file_dev"])
                        and int(getattr(st, "st_ino", 0)) == int(manifest_info["file_ino"])):
                    suspect = bool(manifest_info.get("vfr_suspect"))
            except (OSError, TypeError, ValueError):
                suspect = None
    if suspect is None:
        try:
            info = _probe.probe(settings, Path(path))
        except Exception:  # noqa: BLE001 - unprobeable falls back (v1 guard)
            return source
        suspect = bool(info.get("vfr_suspect"))
    if not suspect:
        return source
    try:
        table = _pts.scan_frame_pts_cached(settings, Path(path))
    except DomainError as exc:
        raise err("UNSUPPORTED",
                  "VFR source needs an exact PTS table but the scan failed",
                  location={"node": node_id, "path": path,
                            "error": exc.payload.get("code", "MEDIA")},
                  suggestions=[{"hint": "transcode to CFR or retry the scan"}]
                  ) from exc
    return source.model_copy(update={"vfr_pts": list(table.times)})


def _leaf_source(node: IRNodeV2, asset_paths: dict[str, Any],
                 fps_num: int, fps_den: int,
                 settings: Settings | None = None,
                 asset_meta: dict[str, Any] | None = None) -> SliceSource:
    """Map one base-chain leaf to a slice source (no transitions yet)."""
    params = dict(node.params or {})
    duration = int(node.duration_frames)
    if node.kind == "color_source":
        return SliceSource(kind="color", duration_frames=duration,
                           params={"color": str(params.get("color", "#000000"))})
    if node.kind == "image_decode":
        # Stills have no time axis: an exact constant rate is accepted and
        # ignored (v1 no-op parity), but a curve claims animation and stays
        # a v1 feature.
        if params.get("speed_curve"):
            _unsup("speed-curves", "speed_curve on a still stays a v1 "
                                    "feature", node=node.id)
        if _lowering._exact_rational_speed(
                params.get("speed", 1.0), []) is None:
            _unsup("speed-curves",
                   f"float speed {params.get('speed', 1.0)!r} is not "
                   "exactly rational", node=node.id)
        asset_id = str(params.get("asset_id", ""))
        try:
            path = str(asset_paths[asset_id])
        except KeyError:
            _unsup("unknown-source", f"no file for asset {asset_id!r}",
                   node=node.id)
            raise AssertionError("unreachable")
        if not Path(path).exists():
            _unsup("unknown-source", f"asset file missing: {path}",
                   node=node.id)
        return SliceSource(kind="image", duration_frames=duration,
                           params={"path": path})
    if node.kind == "media_decode":
        asset_id = str(params.get("asset_id", ""))
        try:
            path = str(asset_paths[asset_id])
        except KeyError:
            _unsup("unknown-source", f"no file for asset {asset_id!r}",
                   node=node.id)
            raise AssertionError("unreachable")
        if not Path(path).exists():
            _unsup("unknown-source", f"asset file missing: {path}",
                   node=node.id)
        num, den = _check_speed(params, node.id)
        source = SliceSource(
            kind="video", duration_frames=duration,
            params={"path": path, "src_in": int(params.get("src_in", 0) or 0),
                    "speed_num": num, "speed_den": den,
                    "src_rate_num": int(params.get("src_rate_num", fps_num)
                                        or fps_num),
                    "src_rate_den": int(params.get("src_rate_den", fps_den)
                                        or fps_den)})
        return _attach_vfr_table(source, node.id, settings,
                                 asset_id=asset_id, infos=asset_meta)
    _unsup("motion-masks-fx" if node.kind == "effect" else "unknown-source",
           f"base node {node.id} kind {node.kind!r} is not consumable",
           node=node.id)
    raise AssertionError("unreachable")


def _collect_base_leaves(node: IRNodeV2, by_id: dict[str, IRNodeV2],
                         ) -> list[IRNodeV2]:
    """Single decode/color leaf (concat/blend/adjustment unwrap above).

    Any ``effect`` wrapper on the base chain refuses (look stacks stay a
    v1 feature); overlay wrappers are handled at the blend step, never
    here. VCM/caption/transition/duck/loudness/mask nodes refuse loudly.
    """
    del by_id  # single leaf: no graph walk.
    if node.kind in ("media_decode", "image_decode", "color_source"):
        return [node]
    if node.kind in ("code_scene", "code_overlay"):
        _unsup("vcm-render", "VCM nodes need the v1 browser stage",
               node=node.id)
    if node.kind == "caption":
        _unsup("captions", "caption burn stays a v1 (libass) feature",
               node=node.id)
    if node.kind in ("duck", "loudness"):
        _unsup("audio-duck" if node.kind == "duck" else "audio-loudness",
               "project audio policy stays a v1 feature", node=node.id)
    _unsup("motion-masks-fx", f"base node kind {node.kind!r} is not "
                              "consumable", node=node.id)
    raise AssertionError("unreachable")


def _duck_policy(params: dict[str, Any], node_id: str) -> AudioDuckPolicy:
    """Validate raw duck params exactly (v1 defaults, v1 coercion).

    Missing entries fall back to the v1 defaults (the lowering always
    fills them); present entries must be numbers (no bools) with whole
    non-negative attack/release. Anything unmapped refuses loudly —
    never approximated.
    """

    def _num(name: str, default: float) -> float:
        value = params.get(name, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            _unsup("audio-duck",
                   f"duck {name} must be a number, got {value!r}",
                   node=node_id)
            raise AssertionError("unreachable")
        if not math.isfinite(float(value)):
            _unsup("audio-duck", f"duck {name} must be finite",
                   node=node_id)
            raise AssertionError("unreachable")
        return float(value)

    def _whole(name: str, default: int) -> int:
        value = params.get(name, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            _unsup("audio-duck",
                   f"duck {name} must be a number, got {value!r}",
                   node=node_id)
            raise AssertionError("unreachable")
        if float(value) < 0 or not float(value).is_integer():
            _unsup("audio-duck",
                   f"duck {name} must be a whole number >= 0, "
                   f"got {value!r}", node=node_id)
            raise AssertionError("unreachable")
        return int(value)

    voice_track = params.get("voice_track", "")
    if not isinstance(voice_track, str):
        _unsup("audio-duck", "duck voice_track must be a track id",
               node=node_id)
        raise AssertionError("unreachable")
    music_tracks = params.get("music_tracks", []) or []
    if (not isinstance(music_tracks, list)
            or any(not isinstance(t, str) for t in music_tracks)):
        _unsup("audio-duck", "duck music_tracks must be a list of track ids",
               node=node_id)
        raise AssertionError("unreachable")
    ratio = _num("ratio", 8.0)
    if not ratio > 0:
        _unsup("audio-duck", f"duck ratio must be > 0, got {ratio!r}",
               node=node_id)
        raise AssertionError("unreachable")
    return AudioDuckPolicy(
        voice_track=voice_track, music_tracks=list(music_tracks),
        threshold_db=_num("threshold_db", -20.0), ratio=ratio,
        attack_ms=_whole("attack_ms", 20),
        release_ms=_whole("release_ms", 400),
    )


def _loudness_policy(params: dict[str, Any],
                     node_id: str) -> AudioLoudnessPolicy:
    """Validate raw loudness params (single|two_pass, finite targets)."""
    mode = params.get("mode", "single")
    if mode not in ("single", "two_pass"):
        _unsup("audio-loudness",
               f"loudness mode {mode!r} stays a v1 feature "
               "(single|two_pass only)", node=node_id)
        raise AssertionError("unreachable")

    def _target(name: str, default: float) -> float:
        value = params.get(name, default)
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(float(value))):
            _unsup("audio-loudness",
                   f"loudness {name} must be a finite number, got {value!r}",
                   node=node_id)
            raise AssertionError("unreachable")
        return float(value)

    return AudioLoudnessPolicy(
        target_lufs=_target("target_lufs", -14.0),
        true_peak=_target("true_peak", -1.5),
        mode=mode,
    )


def _consume_audio_tail(
    node: IRNodeV2, by_id: dict[str, IRNodeV2],
    bus: Literal["voice", "music", "all"] = "all",
) -> tuple[list[tuple[IRNodeV2, Literal["voice", "music", "all"]]],
           tuple[dict[str, Any], str] | None,
           tuple[dict[str, Any], str] | None]:
    """Split the mux audio tail into beds + policies.

    Returns ``(beds, duck, loud)`` where ``beds`` is ``[(leaf, bus)]``
    (``bus`` is ``voice``/``music`` under a duck node, else the outer
    bus) and ``duck``/``loud`` are ``(params, node_id)`` or None. Nested
    policies (a policy under a bus, two policies on one tail) stay v1 —
    the lowering never emits them.
    """
    if node.kind == "audio_decode":
        return ([(node, bus)], None, None)
    if node.kind == "audio_mix":
        beds: list[tuple[IRNodeV2, Literal["voice", "music", "all"]]] = []
        duck: tuple[dict[str, Any], str] | None = None
        loud: tuple[dict[str, Any], str] | None = None
        for port in ("a", "b"):
            sub, d, lo = _consume_audio_tail(by_id[node.inputs[port]],
                                             by_id, bus)
            beds.extend(sub)
            if d is not None:
                if duck is not None:
                    _unsup("audio-duck",
                           "two duck policies on one tail stay a v1 feature",
                           node=node.id)
                    raise AssertionError("unreachable")
                duck = d
            if lo is not None:
                if loud is not None:
                    _unsup("audio-loudness",
                           "two loudness policies on one tail stay a v1 "
                           "feature", node=node.id)
                    raise AssertionError("unreachable")
                loud = lo
        return (beds, duck, loud)
    if node.kind == "duck":
        if "music" not in node.inputs:
            _unsup("audio-duck",
                   "duck music bus unconnected (v1 renders silent here); "
                   "refusing instead of muxing silence-as-signal",
                   node=node.id)
            raise AssertionError("unreachable")
        voice, vd, vl = _consume_audio_tail(by_id[node.inputs["voice"]],
                                            by_id, "voice")
        music, md, ml = _consume_audio_tail(by_id[node.inputs["music"]],
                                            by_id, "music")
        if vd is not None or vl is not None or md is not None or ml is not None:
            _unsup("audio-duck",
                   "nested audio policy under a duck bus stays a v1 feature",
                   node=node.id)
            raise AssertionError("unreachable")
        return (voice + music, (dict(node.params or {}), node.id), None)
    if node.kind == "loudness":
        beds, duck, loud = _consume_audio_tail(
            by_id[node.inputs["samples"]], by_id, bus)
        if loud is not None:
            _unsup("audio-loudness",
                   "two loudness policies on one tail stay a v1 feature",
                   node=node.id)
            raise AssertionError("unreachable")
        return (beds, duck, (dict(node.params or {}), node.id))
    _unsup("unknown-source",
           f"audio node kind {node.kind!r} is not consumable", node=node.id)
    raise AssertionError("unreachable")


def _map_audio(leaf: IRNodeV2, asset_paths: dict[str, Any],
               fps_num: int, fps_den: int,
               bus: Literal["voice", "music", "all"] = "all") -> SliceAudio:
    """Map one audio_decode leaf (strict gate, v1 semantics preserved)."""
    params = dict(leaf.params or {})
    asset_id = str(params.get("asset_id", ""))
    try:
        path = Path(str(asset_paths[asset_id]))
    except KeyError:
        _unsup("unknown-source", f"no file for asset {asset_id!r}",
               node=leaf.id)
        raise AssertionError("unreachable")
    if not path.exists():
        _unsup("unknown-source", f"asset file missing: {path}", node=leaf.id)
    for key in ("eq", "motion", "speed_curve", "effects"):
        if params.get(key):
            _unsup("motion-masks-fx", f"audio {key} stays a v1 feature",
                   node=leaf.id)
    if params.get("audio_clean"):
        _unsup("audio-clean", "speech cleanup stays a v1 feature",
               node=leaf.id)
    space = params.get("audio_space") or {}
    if any(space.values()) if isinstance(space, dict) else space:
        _unsup("motion-masks-fx", "audio_space sends stay a v1 feature",
               node=leaf.id)
    if str(params.get("layout", "stereo")) != "stereo":
        _unsup("audio-gain-mute", "non-stereo layout stays a v1 feature",
               node=leaf.id)
    if int(params.get("fade_in_frames", 0) or 0) != 0 or int(
            params.get("fade_out_frames", 0) or 0) != 0:
        _unsup("audio-gain-mute", "audio fades stay a v1 feature",
               node=leaf.id)
    if float(params.get("speed", 1.0) or 1.0) != 1.0:
        _unsup("speed-curves", "audio rate changes stay a v1 feature",
               node=leaf.id)
    try:
        gain = float(params.get("gain_db", 0.0))
    except (TypeError, ValueError):
        gain = float("nan")
    if not -60.0 <= gain <= 24.0:
        _unsup("audio-gain-mute", "gain_db out of [-60, 24]",
               node=leaf.id)
    # Audio source offsets follow the v1 compiler, which never stamps audio
    # nodes: src_in is converted with the PROJECT rate in both paths
    # (25 fps src_in=30 -> 1.2 s). Stamped video rates stay video-only.
    src_in = int(params.get("src_in", 0) or 0)
    return SliceAudio(asset=path, start_frame=int(leaf.start_frame),
                      duration_frames=int(leaf.duration_frames),
                      src_in_sec=float(Fraction(src_in * fps_den, fps_num)),
                      gain_db=gain, muted=False, bus=bus)


def _consume_caption(node: IRNodeV2, plan_len: int) -> SliceCaption:
    """Map static text on the authored timeline to the libass burn."""
    params = dict(node.params or {})
    text = params.get("text", "")
    if not isinstance(text, str) or not text.strip():
        _unsup("captions", "blank caption text has no burn subset",
               node=node.id)
        raise AssertionError("unreachable")
    if params.get("words"):
        _unsup("captions",
               f"caption {node.id} karaoke words stay a v1 feature",
               node=node.id)
        raise AssertionError("unreachable")
    if params.get("motion"):
        _unsup("captions",
               f"caption {node.id} motion stays a v1 feature",
               node=node.id)
        raise AssertionError("unreachable")
    style_id = params.get("style_id", "")
    font_family = params.get("font_family", "")
    if not isinstance(style_id, str) or not isinstance(font_family, str):
        _unsup("captions",
               f"caption {node.id} style_id/font_family must be strings",
               node=node.id)
        raise AssertionError("unreachable")
    start, duration = int(node.start_frame), int(node.duration_frames)
    if start < 0 or duration <= 0 or start + duration > plan_len:
        _unsup("captions",
               f"caption clip {node.id} covers plan frames {start}.."
               f"{start + duration} outside the authored {plan_len}-frame plan",
               node=node.id)
        raise AssertionError("unreachable")
    return SliceCaption(text=text, style_id=style_id,
                        font_family=font_family,
                        start_frame=start, duration_frames=duration)


def _map_overlay(blend: IRNodeV2, by_id: dict[str, IRNodeV2],
                 asset_paths: dict[str, Any]) -> SliceOverlay:
    """Map one blend node to a static image overlay (strict gate)."""
    params = dict(blend.params or {})
    placement = params.get("placement")
    if not isinstance(placement, dict):
        _unsup("motion-masks-fx", "overlay without static integer "
                                  "placement stays a v1 feature",
               node=blend.id)
        raise AssertionError("unreachable")
    if str(params.get("asset_kind", "")) != "image":
        _unsup("video-overlay", "video overlays stay a v1 feature",
               node=blend.id)
    over = by_id[blend.inputs["over"]]
    if over.kind == "effect":
        stack = dict(over.params or {})
        if (list(stack.get("effects", []) or []) or stack.get("motion")
                or stack.get("masks")):
            _unsup("motion-masks-fx", "overlay look stacks stay a v1 "
                                      "feature", node=over.id)
        if set(stack.get("transform", {}) or {}) - {"x", "y", "scale"}:
            _unsup("motion-masks-fx", "overlay transform beyond static "
                                      "placement stays a v1 feature",
                   node=over.id)
        over = by_id[over.inputs["frame"]]
    if over.kind != "image_decode":
        _unsup("video-overlay", "only still overlays are consumable",
               node=blend.id)
    # The window rides the over node (the blend spans the full plan for
    # static placements; the consumer clips per-frame windows itself).
    asset_id = str(params.get("asset_id", ""))
    try:
        path = str(asset_paths[asset_id])
    except KeyError:
        _unsup("unknown-source", f"no file for asset {asset_id!r}",
               node=blend.id)
        raise AssertionError("unreachable")
    img = _decode_native_image(path)
    scale = float(placement["scale"])
    if abs(scale * 480 - img.width) > 0.01:
        _unsup("motion-masks-fx",
               f"overlay width {img.width}px != 480*scale "
               f"({scale * 480:.2f}); v1 scales overlays to 480*scale px",
               node=blend.id)
    x, y = placement["x"], placement["y"]
    if (isinstance(x, bool) or isinstance(y, bool)
            or not isinstance(x, int) or not isinstance(y, int)):
        _unsup("motion-masks-fx", "overlay placement must be integer "
                                  "pixels", node=blend.id)
    return SliceOverlay(image=img, opacity=1.0, dx=x, dy=y,
                        start_frame=int(over.start_frame),
                        duration_frames=int(over.duration_frames))


def plan_to_slice(plan: RenderPlanV2, diagnostics: list[dict] | None,
                  asset_paths: dict[str, Any], *,
                  settings: Settings | None = None,
                  asset_meta: dict[str, Any] | None = None) -> VideoSliceSpec:
    """Convert a lowered plan to an executable slice spec.

    Raises ``UNSUPPORTED`` naming the first unconsumable node (never a
    silent drop, never a re-time). ``diagnostics`` is accepted for
    call-site symmetry and ignored: the verdict comes from the graph.
    Overlay beds (``overlay_bed``) from still images drop exactly as v1
    drops them (stills never carry audio); only still overlays are
    consumable, so a surviving video-kind bed is impossible — if video
    overlays are ever bridged, this rule must be revisited.
    """
    del diagnostics  # informational only; the graph decides.
    by_id = {node.id: node for node in plan.nodes}
    fps_num = int(plan.timebase.fps_num)
    fps_den = int(max(plan.timebase.fps_den, 1))

    try:
        encode = next(n for n in plan.nodes if n.kind == "encode")
        mux = next(n for n in plan.nodes if n.kind == "mux")
    except StopIteration:
        _unsup("unknown-source", "plan has no encode/mux tail", node="mux")
        raise AssertionError("unreachable")

    cur = by_id[encode.inputs["frame"]]
    plan_len = int(encode.duration_frames)
    overlays: list[SliceOverlay] = []
    captions: list[SliceCaption] = []
    consumed: set[str] = set()  # policy/caption nodes bridged, not refused
    leaves: list[IRNodeV2] = []

    def _walk(node: IRNodeV2) -> None:
        # One recursive pass over the video tail (tail-pad concats unwrap
        # transparently; overlays and captions append outermost-first and
        # are reversed below into slice compose order).
        if node.kind == "concat":
            _walk(by_id[node.inputs["a"]])
            _walk(by_id[node.inputs["b"]])
            return
        if node.kind == "blend":
            if "over" not in node.inputs or "base" not in node.inputs:
                _unsup("blend-modes", "blend node without base/over ports",
                       node=node.id)
            over_node = by_id[node.inputs["over"]]
            if over_node.kind == "caption":
                captions.append(_consume_caption(over_node, plan_len))
                consumed.add(over_node.id)
                _walk(by_id[node.inputs["base"]])
                return
            overlays.append(_map_overlay(node, by_id, asset_paths))
            _walk(by_id[node.inputs["base"]])
            return
        if node.kind == "adjustment":
            # Grade DSP differs between paths (v1 additive eq vs the slice
            # still-stage tonemap): mapping would need per-effect proof, so
            # every grade stays a v1 feature — never an approximate burn.
            _unsup("motion-masks-fx", "grades stay a v1 feature",
                   node=node.id)
            return
        leaves.extend(_collect_base_leaves(node, by_id))

    _walk(cur)
    overlays.reverse()  # innermost blend first = slice compose order.
    captions.reverse()  # track order (matches the v1 ASS event order).
    transitions = [n for n in plan.nodes if n.kind == "transition"]
    # Consume the mux audio tail BEFORE the global revalidation below, so
    # on-tail duck/loudness policies are bridged (not refused); anything
    # outside the tail is still refused there.
    audio: list[SliceAudio] = []
    duck_pol: AudioDuckPolicy | None = None
    loud_pol: AudioLoudnessPolicy | None = None
    if "audio" in mux.inputs:
        audio_tail = by_id[mux.inputs["audio"]]
        raw_beds, raw_duck, raw_loud = _consume_audio_tail(
            audio_tail, by_id)
        if raw_duck is not None:
            duck_pol = _duck_policy(raw_duck[0], raw_duck[1])
            consumed.add(raw_duck[1])
        if raw_loud is not None:
            loud_pol = _loudness_policy(raw_loud[0], raw_loud[1])
            consumed.add(raw_loud[1])
        bedless = [(leaf, bus) for leaf, bus in raw_beds
                   if not dict(leaf.params or {}).get("overlay_bed")]
        # Still-image beds drop exactly as v1 drops them (stills never
        # carry audio). Only surviving audio gates the xfade rule.
        if transitions and bedless:
            _unsup("audio-over-xfade", "audio under transitions stays a "
                                        "v1 feature (clock semantics)",
                   node="mux")
        if duck_pol is not None:
            assert raw_duck is not None  # set iff duck_pol is set above
            if (not [1 for _, b in bedless if b == "voice"]
                    or not [1 for _, b in bedless if b == "music"]):
                _unsup("audio-duck",
                       "duck policy with an empty voice/music bus renders "
                       "silent in v1; refusing instead of muxing "
                       "silence-as-signal", node=raw_duck[1])
                raise AssertionError("unreachable")
        for leaf, bus in bedless:
            audio.append(_map_audio(leaf, asset_paths, fps_num, fps_den,
                                    bus=bus))
    # Global revalidation: the walk only consumes nodes on the encode chain
    # and the mux audio tail. Any remaining node of a bridgeable kind is
    # refused here so an off-chain node (partial grade, karaoke caption,
    # VCM, ...) can never be dropped silently. Diagnostics are
    # informational; the graph decides.
    for node in plan.nodes:
        if node.id in consumed:
            continue
        if node.kind == "adjustment":
            _unsup("motion-masks-fx", "grades stay a v1 feature",
                   node=node.id)
        if node.kind == "caption":
            # Report the caption constraint before reporting a disconnected node.
            _consume_caption(node, plan_len)
            _unsup("captions",
                   f"caption {node.id} is off the encode chain; only "
                   "chain-composited static captions burn",
                   node=node.id)
        if node.kind in ("code_scene", "code_overlay"):
            _unsup("vcm-render", "VCM nodes need the v1 browser stage",
                   node=node.id)
        if node.kind in ("duck", "loudness"):
            _unsup("audio-duck" if node.kind == "duck" else "audio-loudness",
                   "project audio policy outside the mux tail stays a v1 "
                   "feature", node=node.id)

    leaf_index = {leaf.id: i for i, leaf in enumerate(leaves)}
    bounds: dict[int, tuple[str, int]] = {}  # leaf idx -> (tid, overlap d)
    for tr in transitions:
        params = dict(tr.params or {})
        tid = str(params.get("effect_id", params.get("transition_id", "")))
        if tid not in _lowering._ADAPTER_XFADE_IDS:
            _unsup("complex-transitions",
                   f"transition {tid!r} stays a v1 feature", node=tr.id)
        if dict(params.get("transition_params", {}) or {}):
            _unsup("complex-transitions", "parameterized transitions stay "
                                          "a v1 feature", node=tr.id)
        d = int(params.get("duration_frames", 0) or 0)
        if d <= 0:
            _unsup("complex-transitions", "zero-duration transitions are "
                                          "cuts, not overlaps", node=tr.id)
        try:
            i = leaf_index[tr.inputs["a"]]
            j = leaf_index[tr.inputs["b"]]
        except KeyError:
            _unsup("complex-transitions", "transition over effect-wrapped "
                                          "or missing sides stays a v1 "
                                          "feature", node=tr.id)
            raise AssertionError("unreachable")
        if j != i + 1:
            _unsup("complex-transitions", "non-adjacent transition sides "
                                          "stay a v1 feature", node=tr.id)
        if leaves[i].duration_frames <= d or leaves[j].duration_frames <= d:
            _unsup("complex-transitions", "overlap exceeds a side handle "
                                          "(v1 would silently cut)",
                   node=tr.id)
        bounds[i] = (tid, d)

    sources: list[SliceSource] = []
    spec_transitions: list[str] = []
    spec_durations: list[int] = []
    for i, leaf in enumerate(leaves):
        src = _leaf_source(leaf, asset_paths, fps_num, fps_den,
                           settings=settings, asset_meta=asset_meta)
        if (i in bounds or (i - 1) in bounds) and src.kind == "video":
            # The slice blends full side windows (head and tail decode
            # from the same source window); constant speed under an
            # overlap has no proven v1 resampling equivalent, so it stays
            # a v1 feature even though the plumbing is linear.
            if (int(src.params.get("speed_num", 1)),
                    int(src.params.get("speed_den", 1))) != (1, 1):
                _unsup("speed-curves", "speed under transitions stays a "
                                        "v1 feature", node=leaf.id)
        if i in bounds:
            # Full side windows ride the spec: the slice shrinks the
            # output by the overlap itself (the v1 xfade rule), so no
            # pre-shrink and no src_in shift happen here.
            tid, d = bounds[i]
            spec_transitions.append(tid)
            spec_durations.append(d)
        elif i < len(leaves) - 1:
            spec_transitions.append("cut")
            spec_durations.append(0)
        sources.append(src)

    # Remap overlay windows through xfade shrinks (v1 post-shrink clock):
    # output_frame = plan_frame - (overlaps fully before plan_frame).
    def _shrink_before(plan_frame: int) -> int:
        total = 0
        for i, (tid, d) in bounds.items():
            # The shrink bites after the overlap: plan frames before the
            # right-hand side start (overlap start + d) map 1:1; the
            # overlap itself shares output frames (blend), frames at and
            # past the right side shift left by d.
            boundary_at = leaves[i + 1].start_frame
            if boundary_at <= plan_frame:
                total += d
        return total

    remapped: list[SliceOverlay] = []
    for ov in overlays:
        window = int(ov.duration_frames or 0)
        if window <= 0:
            _unsup("overlay-window", "overlay window must be positive",
                   node="overlay")
        out_start = ov.start_frame - _shrink_before(ov.start_frame)
        out_end = (ov.start_frame + window
                   - _shrink_before(ov.start_frame + window))
        if out_end <= out_start:
            _unsup("overlay-window", "overlay window collapses inside an "
                                     "xfade overlap", node="overlay")
        # v1 enables overlays with enable=between(t,start,end) — the end
        # frame is INCLUSIVE; the slice window is half-open, so extend by
        # one frame to keep the same visible interval.
        remapped.append(ov.model_copy(update={"start_frame": out_start,
                                              "duration_frames": out_end
                                              - out_start + 1}))

    families = {caption.font_family.strip().casefold() for caption in captions
                if caption.font_family.strip()}
    font_paths = [
        Path(asset_paths[asset_id])
        for asset_id, info in sorted((asset_meta or {}).items())
        if isinstance(info, dict) and info.get("kind") == "font"
        and str(info.get("font_family") or "").strip().casefold() in families
        and asset_id in asset_paths
    ]
    spec = VideoSliceSpec(width=int(plan.width),
                          height=int(plan.height),
                          fps_num=fps_num, fps_den=fps_den,
                          sources=sources, overlays=remapped, audio=audio,
                          transitions=spec_transitions,
                          transition_durations=spec_durations,
                          duck=duck_pol, loudness=loud_pol,
                          captions=captions, caption_font_paths=font_paths)
    total = v2v.ensure_supported(spec)
    expected = int(encode.duration_frames) - sum(
        d for _, d in bounds.values())
    if total != expected:
        raise err("SCHEMA",
                  f"adapter total {total} != encode {encode.duration_frames} "
                  f"minus overlaps ({expected})",
                  location={"total": total, "expected": expected},
                  suggestions=[{"hint": "the plan graph and the adapter "
                                        "walk disagree; do not render"}])
    return spec


def _is_image_asset(path: Path, info: dict[str, Any]) -> bool:
    kind = str(info.get("kind", "") or "").lower()
    if kind == "image":
        return True
    if kind == "video":
        return False
    return path.suffix.lower() in v2v._STILL_SUFFIXES


def _read_video_frame_clamped(path: Path, frame_idx: int) -> Any:
    decoder = v2v.get_decoder(path)
    try:
        return decoder.read(frame_idx)
    except DomainError:
        for probe_idx in range(frame_idx - 1, -1, -1):
            try:
                return decoder.read(probe_idx)
            except DomainError:
                continue
        raise


def validate_direct_overlay_clip(
    clip: Any,
    assets: dict[str, Any],
    meta: dict[str, Any] | None = None,
) -> None:
    """Validate that an overlay clip is within the direct preview subset."""
    infos = meta or {}
    if not getattr(clip, "enabled", True):
        return
    if getattr(clip, "sequence_id", ""):
        _unsup("motion-masks-fx", "nested overlay mount stays a v1 feature",
               node=clip.id)
    if (getattr(clip, "effects", None) or getattr(clip, "motion", None)
            or getattr(clip, "masks", None) or getattr(clip, "speed_curve", None)
            or float(getattr(clip, "speed", 1.0) or 1.0) != 1.0):
        _unsup("motion-masks-fx", "overlay motion/effects/masks/speed stay a v1 feature",
               node=clip.id)

    tf = dict(getattr(clip, "transform", None) or {})
    allowed_tf = {"x", "y", "scale", "flip", "opacity", "blend"}
    extra_tf = set(tf) - allowed_tf
    if extra_tf:
        _unsup("motion-masks-fx",
               f"overlay transform keys {sorted(extra_tf)} stay a v1 feature",
               node=clip.id)
    for axis in ("x", "y"):
        if axis in tf:
            val = tf[axis]
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
                _unsup("motion-masks-fx", f"overlay {axis} must be finite number",
                       node=clip.id)
    if "scale" in tf:
        sc = tf["scale"]
        if isinstance(sc, bool) or not isinstance(sc, (int, float)) or not math.isfinite(float(sc)) or float(sc) <= 0.0:
            _unsup("motion-masks-fx", "overlay scale must be > 0", node=clip.id)
    flip = str(tf.get("flip", "none") or "none")
    if flip not in ("none", "h", "v", "hv"):
        _unsup("motion-masks-fx", f"overlay flip {flip!r} stays a v1 feature",
               node=clip.id)
    if "opacity" in tf:
        op = tf["opacity"]
        if isinstance(op, bool) or not isinstance(op, (int, float)) or not 0.0 <= float(op) <= 1.0:
            _unsup("blend-modes", "overlay opacity must be in [0, 1]", node=clip.id)
    blend = str(tf.get("blend", "normal") or "normal")
    if blend != "normal":
        _unsup("blend-modes", f"overlay blend {blend!r} stays on v1-preview "
                              "(v1 applies yuv420p blend)", node=clip.id)

    if getattr(clip, "vcm", None) is None:
        aid = str(getattr(clip, "asset_id", "") or "")
        path_raw = assets.get(aid)
        if path_raw is None or not path_raw or not Path(path_raw).exists():
            _unsup("unknown-source", f"overlay asset {aid!r} missing", node=clip.id)
        assert path_raw is not None
        info = infos.get(aid, {}) or {}
        if info.get("edit_stack"):
            _unsup("motion-masks-fx", "overlay asset edits stay a v1 feature", node=clip.id)
        if info.get("vfr_suspect"):
            _unsup("vfr-pts", "VFR overlay stays a v1 feature", node=clip.id)
        kind = str(info.get("kind", "") or "")
        if kind and kind not in ("image", "video"):
            _unsup("unknown-source", f"overlay asset kind {kind!r} unsupported", node=clip.id)
        if not _is_image_asset(Path(path_raw), info) and bool(info.get("alpha")):
            _unsup("motion-masks-fx", "RGBA video overlay stays on v1-preview", node=clip.id)

    matte = getattr(clip, "matte", None)
    if matte is not None and getattr(matte, "enabled", True):
        mode = str(getattr(matte, "mode", "luma") or "luma")
        if mode not in ("alpha", "alpha_inv", "luma", "luma_inv"):
            _unsup("motion-masks-fx", f"unsupported matte mode {mode!r}", node=clip.id)
        feather = float(getattr(matte, "feather_px", 0.0) or 0.0)
        if not math.isfinite(feather) or feather < 0.0:
            _unsup("motion-masks-fx", "matte feather_px must be >= 0", node=clip.id)
        if int(getattr(matte, "src_in", 0) or 0) < 0:
            _unsup("motion-masks-fx", "matte src_in must be >= 0", node=clip.id)
        m_aid = str(getattr(matte, "asset_id", "") or "")
        m_raw = assets.get(m_aid)
        if m_raw is None or not m_raw or not Path(m_raw).exists():
            _unsup("unknown-source", f"matte asset {m_aid!r} missing", node=clip.id)
        assert m_raw is not None
        m_info = infos.get(m_aid, {}) or {}
        if m_info.get("vfr_suspect"):
            _unsup("vfr-pts", "VFR matte stays a v1 feature", node=clip.id)
        if mode in ("alpha", "alpha_inv") and not _is_image_asset(Path(m_raw), m_info):
            _unsup("motion-masks-fx", f"video matte with {mode!r} mode stays on v1-preview", node=clip.id)


def compose_direct_overlay(
    canvas: Image.Image,
    clip: Any,
    frame_index: int,
    *,
    out_start: int,
    fps_num: int,
    fps_den: int,
    assets: dict[str, Any],
    meta: dict[str, Any] | None = None,
    vcm_image: Image.Image | None = None,
) -> Image.Image:
    """Composite one overlay clip (image/video/VCM, static transforms, blend, track matte)."""
    from PIL import ImageOps
    from vidcraft.render import compositing

    infos = meta or {}
    validate_direct_overlay_clip(clip, assets, infos)
    tf = dict(getattr(clip, "transform", None) or {})
    cw, ch = canvas.size
    full_frame_vcm = vcm_image is not None
    local_out = min(
        max(0, int(frame_index) - int(out_start)),
        max(0, int(getattr(clip, "duration_frames", 1) or 1) - 1),
    )

    if full_frame_vcm:
        assert vcm_image is not None
        src_img = vcm_image.convert("RGBA")
        scale = float(tf.get("scale", 1.0) or 1.0)
        if abs(scale - 1.0) > 1e-6:
            pw = max(1, int(round(float(cw) * scale)))
            ph = max(1, int(round(src_img.height * pw / max(1, src_img.width))))
            pip = src_img.resize((pw, ph), Image.Resampling.BICUBIC)
        else:
            pip = src_img
        default_ox = 0
        default_oy = 0
    else:
        aid = str(clip.asset_id)
        path = Path(assets[aid])
        info = infos.get(aid, {}) or {}
        if _is_image_asset(path, info):
            src_img = _decode_native_image(path)
        else:
            from vidcraft.domain import timemap as _tm

            stamped = _tm.seek_for_node(clip, Fraction(fps_num, fps_den))
            stamp_n = int(stamped.get("src_rate_num") or fps_num) or fps_num
            stamp_d = int(stamped.get("src_rate_den") or fps_den) or fps_den
            file_rn = int(info.get("fps_num") or stamp_n) or stamp_n
            file_rd = int(info.get("fps_den") or stamp_d) or stamp_d
            src_in_frames = int(getattr(clip, "src_in", 0) or 0)
            t_sec = (
                Fraction(src_in_frames * stamp_d, stamp_n)
                + Fraction(local_out * fps_den, fps_num)
            )
            src_idx = int(t_sec * Fraction(file_rn, file_rd))
            rgb = _read_video_frame_clamped(path, src_idx)
            src_img = Image.fromarray(rgb, "RGB").convert("RGBA")
        scale = float(tf.get("scale", 1.0) or 1.0)
        pw = max(1, int(round(480.0 * scale)))
        ph = max(1, int(round(src_img.height * pw / max(1, src_img.width))))
        pip = (
            src_img.resize((pw, ph), Image.Resampling.BICUBIC)
            if src_img.size != (pw, ph)
            else src_img
        )
        default_ox = cw - pip.width - 40
        default_oy = ch - pip.height - 40

    flip = str(tf.get("flip", "none") or "none")
    if flip in ("h", "hv"):
        pip = ImageOps.mirror(pip)
    if flip in ("v", "hv"):
        pip = ImageOps.flip(pip)

    matte = getattr(clip, "matte", None)
    if matte is not None and getattr(matte, "enabled", True):
        m_aid = str(matte.asset_id)
        m_path = Path(assets[m_aid])
        m_info = infos.get(m_aid, {}) or {}
        if _is_image_asset(m_path, m_info):
            matte_img = _decode_native_image(m_path)
        else:
            mrn = int(m_info.get("fps_num") or fps_num) or fps_num
            mrd = int(m_info.get("fps_den") or fps_den) or fps_den
            m_idx = int(getattr(matte, "src_in", 0) or 0) + v2v.map_source_frame(
                local_out, mrn, mrd, fps_num, fps_den,
            )
            m_rgb = _read_video_frame_clamped(m_path, m_idx)
            matte_img = Image.fromarray(m_rgb, "RGB").convert("RGBA")
        if matte_img.size != pip.size:
            matte_img = matte_img.resize(pip.size, Image.Resampling.BICUBIC)
        pip = compositing.apply_track_matte(
            pip,
            matte_img,
            mode=str(getattr(matte, "mode", "luma") or "luma"),  # type: ignore[arg-type]
            feather_px=float(getattr(matte, "feather_px", 0.0) or 0.0),
        )

    blend = str(tf.get("blend", "normal") or "normal")
    opacity = float(tf.get("opacity", 1.0) if "opacity" in tf else 1.0)
    out = canvas if canvas.mode == "RGBA" else canvas.convert("RGBA")
    if blend != "normal":
        layer = v2v._cover_fit(pip, cw, ch)
        return compositing.composite_rgba(
            out, layer, blend=blend, opacity=opacity,  # type: ignore[arg-type]
        )
    ox = int(round(float(tf["x"]))) if "x" in tf else default_ox
    oy = int(round(float(tf["y"]))) if "y" in tf else default_oy
    layer = v2v._place_layer_rgba(pip, cw, ch, ox, oy)
    if opacity == 1.0:
        return Image.alpha_composite(out, layer)
    return compositing.composite_rgba(out, layer, blend="normal", opacity=opacity)


def render_plan_slice(plan: RenderPlanV2, diagnostics: list[dict] | None,
                      out: Path, *, settings: Settings | None = None,
                      asset_paths: dict[str, Any],
                      asset_meta: dict[str, Any] | None = None,
                      cancel: Callable[[], bool] | None = None,
                      work_dir: Path | None = None,
                      ) -> Any:
    """Convert a lowered plan and render it through the v2 video slice."""
    s = settings or Settings()
    spec = plan_to_slice(plan, diagnostics, asset_paths, settings=s, asset_meta=asset_meta)
    return v2v.render_slice(spec, out, settings=s, cancel=cancel,
                            work_dir=work_dir)

"""ffprobe wrapper. List-args only, timeouts, no shell (master §17)."""
from __future__ import annotations

import json
import subprocess
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

from vidcraft.settings import Settings

# Process-local ffprobe result cache keyed by binary + canonical path + file
# identity (size/mtime/ctime) + timeout. Any file change misses; errors are
# never cached. Bounded so long soak runs cannot grow it without limit.
_PROBE_CACHE_SIZE = 512
_probe_cache: "OrderedDict[tuple[Any, ...], dict[str, Any]]" = OrderedDict()
_probe_cache_lock = threading.Lock()


def clear_probe_cache() -> None:
    """Drop cached ffprobe results (tests and explicit cache hygiene)."""
    with _probe_cache_lock:
        _probe_cache.clear()


class MediaProbeError(RuntimeError):
    """Typed ffprobe failure preserving RuntimeError compatibility."""

    def __init__(self, code: str, message: str, *, capability: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.capability = dict(capability or {})


def _rate_pair(text: object) -> tuple[int, int]:
    """Parse ``'num/den'`` safely. ``(0, 1)`` = unknown (never guessed).

    ffprobe emits ``'0/0'`` for unknown rates; the old ``fps`` string keeps
    its raw value for backward compatibility, while the parsed pair stays
    honest about what is actually known.
    """
    s = str(text or "").strip()
    if "/" not in s:
        return (0, 1)
    a, b = s.split("/", 1)
    try:
        n, d = int(a.strip()), int(b.strip())
    except ValueError:
        return (0, 1)
    if n <= 0 or d <= 0:
        return (0, 1)
    return (n, d)


def _has_alpha_pix_fmt(pix_fmt: str) -> bool:
    """Pixel formats that carry an alpha channel (never guessed from codec)."""
    f = (pix_fmt or "").strip().lower()
    if not f:
        return False
    return (
        f.startswith(("yuva", "rgba", "bgra", "argb", "abgr", "ya8", "ya16",
                      "gbrap", "ayuv", "pal8_"))
        or f in {"rgba64be", "rgba64le", "bgra64be", "bgra64le",
                 "gbrap16be", "gbrap16le", "gbrapf32be", "gbrapf32le"}
    )


def _int_or_zero(value: object) -> int:
    try:
        parsed = int(str(value))
        return parsed if parsed >= 0 else 0
    except (TypeError, ValueError):
        return 0


def probe(s: Settings, path: Path, timeout: int = 30) -> dict:
    cache_key: tuple[Any, ...] | None = None
    try:
        resolved = Path(path).expanduser().resolve()
        stat = resolved.stat()
        binary_stamp: tuple[Any, ...] = (str(s.ffprobe),)
        try:
            probe_bin = Path(str(s.ffprobe)).resolve()
            bstat = probe_bin.stat()
            binary_stamp = (
                str(probe_bin), bstat.st_size, bstat.st_mtime_ns,
                int(getattr(bstat, "st_dev", 0)), int(getattr(bstat, "st_ino", 0)),
            )
        except OSError:
            pass
        cache_key = (
            binary_stamp, str(resolved), stat.st_size,
            stat.st_mtime_ns, stat.st_ctime_ns,
            int(getattr(stat, "st_dev", 0)), int(getattr(stat, "st_ino", 0)),
            int(timeout),
        )
        with _probe_cache_lock:
            cached = _probe_cache.get(cache_key)
            if cached is not None:
                _probe_cache.move_to_end(cache_key)
                return dict(cached)
    except OSError:
        cache_key = None
    cmd = [
        s.ffprobe,
        "-v", "error",
        "-show_format", "-show_streams",
        "-of", "json",
        str(path),
    ]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, shell=False)
    except FileNotFoundError as e:
        raise MediaProbeError(
            "FFPROBE_MISSING",
            f"ffprobe not found: {s.ffprobe}. Install FFmpeg/ffprobe.",
            capability={"ffprobe_available": False, "ffprobe_bin": str(s.ffprobe)},
        ) from e
    except subprocess.TimeoutExpired as e:
        raise MediaProbeError(
            "PROBE_TIMEOUT",
            f"ffprobe timed out after {timeout}s while inspecting {path.name}.",
            capability={"ffprobe_available": True, "timeout_sec": int(timeout)},
        ) from e
    if out.returncode != 0:
        raise MediaProbeError(
            "MEDIA_UNREADABLE",
            f"ffprobe failed: {out.stderr[:500]}",
            capability={"ffprobe_available": True},
        )
    try:
        data = json.loads(out.stdout or "{}")
    except json.JSONDecodeError as e:
        raise MediaProbeError(
            "MEDIA_UNREADABLE",
            f"ffprobe returned invalid JSON: {e}",
            capability={"ffprobe_available": True},
        ) from e
    fmt = data.get("format", {})
    streams = data.get("streams", [])
    video: dict[str, Any] = next((x for x in streams if x.get("codec_type") == "video"), {})
    audio: dict[str, Any] = next((x for x in streams if x.get("codec_type") == "audio"), {})
    field_order = str(video.get("field_order", "progressive") or "progressive").lower()
    interlaced = field_order in ("tt", "bb", "tb", "bt", "interlaced")
    avg_txt = str(video.get("avg_frame_rate") or video.get("r_frame_rate") or "30/1")
    r_txt = str(video.get("r_frame_rate") or video.get("avg_frame_rate") or "30/1")
    fps_num, fps_den = _rate_pair(avg_txt)
    r_num, r_den = _rate_pair(r_txt)
    # VFR suspicion (signal, never verdict): CFR sources report avg == r_frame
    # rate; differing valid pairs mean the container average hides variance.
    # Per-frame PTS tables stay out of probe() (needs -show_frames, too slow
    # for the default path); use probe_frames() below for the opt-in slow
    # path and feed its table to timemap.vfr_index_at / vfr_pts_at.
    vfr_suspect = (
        fps_num > 0 and r_num > 0
        and (fps_num * r_den != r_num * fps_den)
    )
    pix_fmt = str(video.get("pix_fmt") or "").lower()
    rotation = 0
    for side in video.get("side_data_list", []) or []:
        if isinstance(side, dict) and side.get("rotation") is not None:
            rotation = _int_or_zero(side.get("rotation"))
            break
    if not rotation:
        rotation = _int_or_zero((video.get("tags") or {}).get("rotate"))
    result = {
        "duration": float(fmt.get("duration") or video.get("duration") or 0),
        "width": int(video.get("width") or 0),
        "height": int(video.get("height") or 0),
        "fps": avg_txt,
        "fps_num": fps_num,
        "fps_den": fps_den,
        "r_fps": r_txt,
        "vfr_suspect": vfr_suspect,
        "time_base": str(video.get("time_base", "") or ""),
        "nb_frames": str(video.get("nb_frames", "") or ""),
        "nb_frames_int": _int_or_zero(video.get("nb_frames")),
        "has_video": bool(video),
        "has_audio": bool(audio),
        "vcodec": video.get("codec_name", ""),
        "acodec": audio.get("codec_name", ""),
        "field_order": field_order,
        "interlaced": interlaced,
        # color pipeline tags (HDR detection + tonemap decisions, never guessed)
        "color_transfer": str(video.get("color_transfer", "unknown") or "unknown").lower(),
        "color_primaries": str(video.get("color_primaries", "unknown") or "unknown").lower(),
        "color_space": str(video.get("color_space", "unknown") or "unknown").lower(),
        "color_range": str(video.get("color_range", "unknown") or "unknown").lower(),
        "pix_fmt": pix_fmt,
        "has_alpha": _has_alpha_pix_fmt(pix_fmt),
        "alpha": _has_alpha_pix_fmt(pix_fmt),
        "chroma_location": str(video.get("chroma_location", "") or "").lower(),
        "sample_aspect_ratio": str(video.get("sample_aspect_ratio", "") or ""),
        "rotation": rotation,
        "format_name": str(fmt.get("format_name", "") or ""),
        "format_long_name": str(fmt.get("format_long_name", "") or ""),
        "bit_rate": _int_or_zero(fmt.get("bit_rate")),
        "video_duration": float(video.get("duration") or 0),
        "audio_duration": float(audio.get("duration") or 0),
        "audio_codec": str(audio.get("codec_name", "") or ""),
        "audio_channels": _int_or_zero(audio.get("channels")),
        "audio_channel_layout": str(audio.get("channel_layout", "") or ""),
        "audio_sample_rate": _int_or_zero(audio.get("sample_rate")),
        "audio_sample_fmt": str(audio.get("sample_fmt", "") or ""),
        "video_streams": sum(1 for x in streams if x.get("codec_type") == "video"),
        "audio_streams": sum(1 for x in streams if x.get("codec_type") == "audio"),
        "subtitle_streams": sum(1 for x in streams if x.get("codec_type") == "subtitle"),
        "streams": len(streams),
    }
    if cache_key is not None:
        with _probe_cache_lock:
            _probe_cache[cache_key] = dict(result)
            _probe_cache.move_to_end(cache_key)
            while len(_probe_cache) > _PROBE_CACHE_SIZE:
                _probe_cache.popitem(last=False)
    return result


def probe_frames(s: Settings, path: Path, *, timeout: int = 60,
                 max_frames: int = 10000) -> dict:
    """Opt-in per-frame PTS table for VFR sources (slow path, explicit only).

    ``probe()`` stays fast (``-show_streams`` only) and reports only the
    average rate + ``vfr_suspect``; call this when ``vfr_suspect`` is true
    and a remap needs exact timestamps. The returned ``pts`` list (seconds,
    file order) feeds ``timemap.vfr_pts_at`` / ``timemap.vfr_index_at``
    directly — the map never invents timestamps, so an empty or capped
    table raises instead of guessing.

    List-args only (``shell=False``), pinned ``settings`` binary, ``timeout``
    enforced, stderr truncated. ``max_frames`` caps the decoded frame table;
    exceeding it raises (pass a larger explicit cap, or transcode
    to CFR) rather than silently truncating the timeline.
    """
    import math

    if int(max_frames) <= 0:
        raise ValueError(f"max_frames must be > 0, got {max_frames!r}")
    raw = Path(path).expanduser()
    try:
        canon = raw.resolve()
    except OSError as e:
        raise RuntimeError(f"cannot resolve media path {raw}: {e}") from e
    # Policy boundary: only regular files are probed (parity with the ingest
    # layer, which owns approved-root enforcement — see settings.is_path_allowed).
    if not canon.is_file():
        raise RuntimeError(f"media file not found: {canon}")
    try:
        if canon.stat().st_size <= 0:
            raise RuntimeError(f"media file is empty: {canon}")
    except OSError as e:
        raise RuntimeError(f"cannot stat media file {canon}: {e}") from e
    cmd = [
        s.ffprobe,
        "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "frame=pkt_pts_time,best_effort_timestamp_time",
        "-of", "json",
        str(canon),
    ]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True,
                             timeout=int(timeout), shell=False)
    except FileNotFoundError as e:
        raise RuntimeError(f"ffprobe not found: {s.ffprobe}. Install FFmpeg 7.") from e
    if out.returncode != 0:
        raise RuntimeError(f"ffprobe frame PTS probe failed: {out.stderr[:500]}")
    try:
        data = json.loads(out.stdout or "{}")
    except json.JSONDecodeError as e:
        raise RuntimeError(f"ffprobe frame PTS probe emitted invalid JSON: {e}") from e
    pts: list[float] = []
    for fr in data.get("frames", []) or []:
        raw_ts = fr.get("pkt_pts_time", fr.get("best_effort_timestamp_time"))
        try:
            t = float(raw_ts)
        except (TypeError, ValueError):
            continue
        if math.isfinite(t):
            pts.append(t)
    if not pts:
        raise RuntimeError(
            f"ffprobe -show_frames found no video timestamps in {canon.name} "
            "(not a video stream?)")
    if len(pts) > int(max_frames):
        raise RuntimeError(
            f"frame table has {len(pts)} frames over max_frames={max_frames}; "
            "pass a larger explicit cap or transcode to CFR")
    monotonic = all(b >= a for a, b in zip(pts, pts[1:]))
    return {"pts": pts, "count": len(pts), "monotonic": monotonic,
            "source": canon.name}

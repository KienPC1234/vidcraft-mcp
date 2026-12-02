"""ffprobe wrapper. List-args only, timeouts, no shell (master §17)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from vidcraft.settings import Settings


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


def probe(s: Settings, path: Path, timeout: int = 30) -> dict:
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
        raise RuntimeError(f"ffprobe not found: {s.ffprobe}. Install FFmpeg 7.") from e
    if out.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {out.stderr[:500]}")
    data = json.loads(out.stdout or "{}")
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
    # Per-frame PTS tables stay out of probe (needs -show_frames, too slow);
    # timemap consumes explicit tables supplied by a later scan step.
    vfr_suspect = (
        fps_num > 0 and r_num > 0
        and (fps_num * r_den != r_num * fps_den)
    )
    return {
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
        "streams": len(streams),
    }

"""ffprobe wrapper. List-args only, timeouts, no shell (master §17)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from vidcraft.settings import Settings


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
    video = next((x for x in streams if x.get("codec_type") == "video"), {})
    audio = next((x for x in streams if x.get("codec_type") == "audio"), {})
    field_order = str(video.get("field_order", "progressive") or "progressive").lower()
    interlaced = field_order in ("tt", "bb", "tb", "bt", "interlaced")
    return {
        "duration": float(fmt.get("duration") or video.get("duration") or 0),
        "width": int(video.get("width") or 0),
        "height": int(video.get("height") or 0),
        "fps": str(video.get("avg_frame_rate") or video.get("r_frame_rate") or "30/1"),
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

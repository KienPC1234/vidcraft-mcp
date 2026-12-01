"""SRT subtitle sidecar generated from the timeline's text clips.

The timeline is canonical (AGENTS §0.2): a cue exists only because a text
track clip exists. No transcript is invented here, and no language is
assumed — text passes through as Unicode exactly as authored.

Frames stay integers until this boundary: cue boundaries convert once with
``round(frame * 1000 / fps)`` then format as ``HH:MM:SS,mmm`` (AGENTS §0.3).
Cues are ordered by start, then track id, then clip id so two renders of the
same revision produce byte-identical SRT.
"""
from __future__ import annotations

import re
import unicodedata
from fractions import Fraction
from pathlib import Path
from typing import Union

from vidcraft.domain.errors import err
from vidcraft.domain.models import Project

FpsLike = Union[int, float, Fraction]

# Control characters that are really whitespace inside a caption line.
_SPACE_CTRL = {"\t": " ", "\x0b": " ", "\x0c": " "}


def _as_fraction(fps: FpsLike) -> Fraction:
    """Exact frame rate. Floats go through their decimal spelling so
    29.97 stays 2997/100 instead of a binary-float approximation."""
    if isinstance(fps, Fraction):
        out = fps
    elif isinstance(fps, int):
        out = Fraction(fps, 1)
    else:
        out = Fraction(str(fps))
    if out <= 0:
        raise err("SCHEMA", f"fps must be positive, got {fps!r}",
                  location={"fps": str(fps)})
    return out


def _frame_ms(frame: int, fps: Fraction) -> int:
    """One rounding, at the frame -> display boundary."""
    return int(round(Fraction(int(frame)) * 1000 / fps))


def _srt_time(ms: int) -> str:
    if ms < 0:
        ms = 0
    hours, rem = divmod(ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def _clean_text(text: str) -> str:
    """Keep the authored text (any script), normalise line endings, drop
    control bytes that would corrupt an SRT block, and collapse blank lines
    into single SRT line breaks. Tabs become spaces instead of gluing words."""
    text = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    kept: list[str] = []
    for ch in text:
        if ch == "\n":
            kept.append(ch)
        elif ch in _SPACE_CTRL:
            kept.append(_SPACE_CTRL[ch])
        elif unicodedata.category(ch) == "Cc":
            continue  # NUL, BEL, ESC, ... never belong in a subtitle body
        else:
            kept.append(ch)
    body = "".join(kept)
    # A blank line terminates an SRT block, so collapse runs of blank lines.
    body = re.sub(r"\n[^\S\n]*\n(?:[^\S\n]*\n)*", "\n", body)
    body = "\n".join(line.rstrip() for line in body.split("\n"))
    return body.strip()


def collect_cues(project: Project, fps: FpsLike) -> list[dict]:
    """Enabled text clips -> cue dicts with integer millisecond bounds."""
    rate = _as_fraction(fps)
    cues: list[dict] = []
    for track in project.tracks:
        if track.type != "text":
            continue
        for clip in track.clips:
            if not clip.enabled:
                continue
            body = _clean_text(clip.text)
            if not body:
                continue  # empty/whitespace-only captions are not cues
            start_frame = int(clip.start_frame)
            end_frame = start_frame + int(clip.duration_frames)
            start_ms = _frame_ms(start_frame, rate)
            end_ms = _frame_ms(end_frame, rate)
            if end_ms <= start_ms:
                # Sub-millisecond cue (very high fps): SRT cannot express a
                # zero-length block, so keep one visible millisecond.
                end_ms = start_ms + 1
            cues.append({"start_ms": start_ms, "end_ms": end_ms,
                         "text": body, "track_id": track.id,
                         "clip_id": clip.id})
    cues.sort(key=lambda c: (c["start_ms"], c["track_id"], c["clip_id"]))
    return cues


def to_srt(project: Project, fps: FpsLike) -> str:
    """Render the timeline's captions as SubRip text (no file I/O)."""
    blocks = []
    for idx, cue in enumerate(collect_cues(project, fps), start=1):
        blocks.append(
            f"{idx}\n{_srt_time(cue['start_ms'])} --> {_srt_time(cue['end_ms'])}\n"
            f"{cue['text']}")
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def write_srt(project: Project, fps: FpsLike, path: Path) -> Path:
    """Write UTF-8 SRT with deterministic ``\\n`` newlines. Returns the path."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(to_srt(project, fps), encoding="utf-8", newline="\n")
    return target

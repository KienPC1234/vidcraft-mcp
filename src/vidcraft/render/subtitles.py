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
from typing import Any, Union

from vidcraft.domain.captions import karaoke_plain_text
from vidcraft.domain.errors import err
from vidcraft.domain.models import Project

FpsLike = Union[int, float, Fraction]

# Control characters that are really whitespace inside a caption line.
_SPACE_CTRL = {"\t": " ", "\x0b": " ", "\x0c": " "}


def _remap_clip_words(
    words: list,
    orig_dur_frames: int,
    new_dur_frames: int,
    fps: Fraction,
) -> list[dict[str, Any]]:
    """Remap and clamp clip-relative karaoke word timings onto [0, new_dur_ms]."""
    if not words or new_dur_frames <= 0:
        return []
    new_dur_ms = _frame_ms(new_dur_frames, fps)
    if new_dur_ms <= 0:
        return []
    orig_dur_ms = _frame_ms(orig_dur_frames, fps) if orig_dur_frames > 0 else new_dur_ms
    scale = (new_dur_ms / orig_dur_ms) if (orig_dur_ms > 0 and new_dur_ms < orig_dur_ms) else 1.0

    remapped: list[dict[str, Any]] = []
    prev_end = 0
    for w in words:
        if not isinstance(w, dict):
            continue
        try:
            ws = float(w["start_ms"])
            we = float(w["end_ms"])
        except (KeyError, TypeError, ValueError):
            continue
        if we <= ws:
            continue
        adj_s = int(round(max(0.0, ws) * scale))
        adj_e = int(round(min(float(orig_dur_ms), we) * scale)) if scale < 1.0 else int(round(we))
        adj_s = max(prev_end, min(adj_s, new_dur_ms))
        adj_e = max(adj_s, min(adj_e, new_dur_ms))
        if adj_e <= adj_s and adj_s < new_dur_ms:
            adj_e = adj_s + 1
        if adj_e <= adj_s:
            continue
        remapped.append({**w, "start_ms": adj_s, "end_ms": adj_e})
        prev_end = adj_e
    return remapped


def remap_captions(project: Project, folds: list[tuple[int, int]]) -> Project:
    """Map text onto applied overlaps. Each pair is (incoming start, overlap)."""
    if not folds:
        return project
    rate = Fraction(project.timebase.fps_num, max(project.timebase.fps_den, 1))
    tracks = []
    for track in project.tracks:
        if track.type != "text":
            tracks.append(track)
            continue
        clips = []
        for clip in track.clips:
            start = clip.start_frame
            end = start + clip.duration_frames
            shift = 0
            for boundary, overlap in sorted(folds):
                edge = boundary - shift
                if start >= edge:
                    start -= overlap
                    end -= overlap
                elif end > edge:
                    start = min(start, edge - overlap)
                    end = max(edge, end - overlap)
                shift += overlap
            new_dur = max(0, end - start)
            update: dict[str, Any] = {"start_frame": start, "duration_frames": new_dur}
            if clip.words:
                update["words"] = _remap_clip_words(
                    clip.words, clip.duration_frames, new_dur, rate
                )
            clips.append(clip.model_copy(update=update))
        tracks.append(track.model_copy(update={"clips": clips}))
    return project.model_copy(update={"tracks": tracks})


def caption_windows(project: Project) -> dict[str, tuple[int, int]]:
    return {clip.id: (clip.start_frame, clip.duration_frames)
            for track in project.tracks if track.type == "text"
            for clip in track.clips}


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


def collect_cues(project: Project, fps: FpsLike, *,
                 windows: dict[str, tuple[int, int]] | None = None) -> list[dict]:
    """Enabled text clips -> cue dicts with integer millisecond bounds."""
    rate = _as_fraction(fps)
    cues: list[dict] = []
    for track in project.tracks:
        if track.type != "text":
            continue
        for clip in track.clips:
            if not clip.enabled:
                continue
            text = (karaoke_plain_text(clip.words, clip.text)
                    if clip.words else clip.text)
            body = _clean_text(text)
            if not body:
                continue  # empty/whitespace-only captions are not cues
            start_frame, duration = (clip.start_frame, clip.duration_frames) if windows is None else (
                windows.get(clip.id, (0, 0)))
            if duration <= 0:
                continue
            end_frame = start_frame + duration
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


def to_srt(project: Project, fps: FpsLike, *,
           windows: dict[str, tuple[int, int]] | None = None) -> str:
    """Render the timeline's captions as SubRip text (no file I/O)."""
    blocks = []
    for idx, cue in enumerate(collect_cues(project, fps, windows=windows), start=1):
        blocks.append(
            f"{idx}\n{_srt_time(cue['start_ms'])} --> {_srt_time(cue['end_ms'])}\n"
            f"{cue['text']}")
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def write_srt(project: Project, fps: FpsLike, path: Path, *,
              windows: dict[str, tuple[int, int]] | None = None) -> Path:
    """Write UTF-8 SRT with deterministic ``\\n`` newlines. Returns the path."""
    from vidcraft.storage.atomic import write_bytes

    return write_bytes(path, to_srt(project, fps, windows=windows).encode("utf-8"))

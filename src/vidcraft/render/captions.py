"""Caption helpers: SRT import (user cues, never ML) + cue expansion to ops.

v3.4 §12: captions come from manual text, imported SRT/VTT/ASS, or user-timed
scripts. No transcript guessing without timestamps.
"""
from __future__ import annotations

import re
from html import unescape
from pathlib import Path

_TS = re.compile(
    r"(\d+):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d+):(\d{2}):(\d{2})[,.](\d{1,3})"
)
_VTT_TS = re.compile(r"(?:(\d+):)?(\d{2}):(\d{2})\.(\d{3})")
_VTT_LINE = re.compile(rf"^{_VTT_TS.pattern}\s+-->\s+{_VTT_TS.pattern}(?:\s+.*)?$")


def _to_ms(h: str, m: str, s: str, ms: str) -> int:
    return (int(h) * 3600 + int(m) * 60 + int(s)) * 1000 + int(ms.ljust(3, "0")[:3])


def parse_srt(text: str) -> tuple[list[dict], int]:
    """Parse SubRip into [{start_ms, end_ms, text}]. Strict-ish, junk-tolerant.

    Malformed blocks are skipped (reported), never crash the patch path.
    Returns (cues, skipped) — caller decides whether skipped > 0 is a warning.
    """
    cues: list[dict] = []
    skipped = 0
    blocks = re.split(r"\r?\n\r?\n", text.strip())
    for block in blocks:
        lines = [ln.strip() for ln in block.strip().splitlines() if ln.strip() != ""]
        if not lines:
            continue
        # optional numeric counter first line
        if lines[0].isdigit():
            lines = lines[1:]
        if not lines:
            skipped += 1
            continue
        m = _TS.match(lines[0])
        if not m or len(lines) < 2:
            skipped += 1
            continue
        start = _to_ms(*m.groups()[:4])
        end = _to_ms(*m.groups()[4:])
        body = "\n".join(lines[1:])
        if end <= start or not body:
            skipped += 1
            continue
        cues.append({"start_ms": start, "end_ms": end, "text": body})
    cues.sort(key=lambda c: c["start_ms"])
    return cues, skipped


def parse_vtt(text: str) -> tuple[list[dict], int]:
    """Read WebVTT cue timings and plain text, retaining Unicode."""
    normalized = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n[ \t]*\n", normalized.strip())
    if not blocks or not re.fullmatch(r"WEBVTT(?:[ \t].*)?", blocks[0].split("\n", 1)[0]):
        return [], 1
    cues: list[dict] = []
    skipped = 0
    for block in blocks[1:]:
        lines = block.splitlines()
        if not lines or not lines[0].strip() or lines[0].split(maxsplit=1)[0] in ("NOTE", "STYLE", "REGION"):
            continue
        timing_row = 0 if "-->" in lines[0] else 1
        match = _VTT_LINE.fullmatch(lines[timing_row].strip()) if timing_row < len(lines) else None
        if match is None:
            skipped += 1
            continue
        h1, m1, s1, ms1, h2, m2, s2, ms2 = match.groups()
        start, end = _to_ms(h1 or "0", m1, s1, ms1), _to_ms(h2 or "0", m2, s2, ms2)
        markup = "\n".join(lines[timing_row + 1:])
        body = unescape(re.sub(r"<[^>]*>", "", markup)).strip()
        if end <= start or not body:
            skipped += 1
            continue
        cues.append({"start_ms": start, "end_ms": end, "text": body})
    cues.sort(key=lambda c: c["start_ms"])
    return cues, skipped


def read_srt_file(path: Path, max_kb: int = 1024) -> str:
    if path.stat().st_size > max_kb * 1024:
        from vidcraft.domain.errors import err as _err

        raise _err("POLICY", f"SRT too large (> {max_kb} KB)", location={"path": str(path)})
    return path.read_text(encoding="utf-8-sig")


def cues_to_ops(cues: list[dict], track_id: str, fps_num: int, fps_den: int,
                style_id: str = "caption.punchy_vi", *, lang: str = "en") -> list[dict]:
    """Cue timings (ms) -> add_text ops in project frames. No word guessing."""
    fps = fps_num / max(fps_den, 1)
    ops = []
    for c in cues:
        start_frame = int(round(c["start_ms"] / 1000.0 * fps))
        dur = max(1, int(round((c["end_ms"] - c["start_ms"]) / 1000.0 * fps)))
        ops.append({"op": "add_text", "track_id": track_id, "text": c["text"],
                    "start_frame": start_frame, "duration_frames": dur,
                    "style_id": style_id, "lang": c.get("lang") or lang})
    return ops

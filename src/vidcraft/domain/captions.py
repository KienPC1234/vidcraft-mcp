"""Shared caption text helpers (karaoke token spacing / plain text join)."""
from __future__ import annotations

CLOSING_PUNCT = frozenset(",.!?:;)]}»”’…%")
OPENING_PUNCT = frozenset("([{«“‘")


def needs_leading_space(prev_raw: str, curr_raw: str) -> bool:
    """Return True when two adjacent karaoke tokens need a single space separator."""
    if not prev_raw or not curr_raw:
        return False
    if prev_raw[-1].isspace() or curr_raw[0].isspace():
        return False
    if curr_raw[0] in CLOSING_PUNCT or prev_raw[-1] in OPENING_PUNCT:
        return False
    return True


def valid_karaoke_words(words: list) -> list[tuple[float, float, str]]:
    """Filter/sort stored karaoke words the same way for ASS and plain text."""
    valid: list[tuple[float, float, str]] = []
    for w in words or []:
        if not isinstance(w, dict):
            continue
        try:
            ws = max(0.0, float(w["start_ms"]))
            we = float(w["end_ms"])
        except (KeyError, TypeError, ValueError):
            continue
        raw = str(w.get("text", ""))
        if not raw.strip() or we <= ws:
            continue
        valid.append((ws, we, raw))
    valid.sort(key=lambda item: (item[0], item[1]))
    return valid


def karaoke_plain_text(words: list, fallback: str = "") -> str:
    """Visible text for word tokens (same spacing as burnt ASS karaoke)."""
    valid = valid_karaoke_words(words)
    if not valid:
        return fallback
    parts: list[str] = []
    prev_raw = ""
    for _ws, _we, raw in valid:
        if parts and needs_leading_space(prev_raw, raw):
            parts.append(" ")
        parts.append(raw)
        prev_raw = raw
    return "".join(parts)

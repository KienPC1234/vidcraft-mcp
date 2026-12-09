"""ASS subtitle generation from T1 text clips. Unicode safe, any script.

Static titles + lower thirds, plus motion from validated keyframes:
\\move for x/y (absolute ASS pixels) and \\fad from 0/1 opacity endpoints.
Uses libass via ffmpeg `ass=` filter with a configurable font stack.
No drawtext (fontconfig fragile on Windows). Full kinetic typography
(particles, per-word curves) stays out of scope.
"""
from __future__ import annotations

from pathlib import Path

from vidcraft.domain.models import Project


def _ass_time(sec: float) -> str:
    if sec < 0:
        sec = 0
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _motion_tags(motion: dict, dur_frames: int, fps: float,
                 base_size: int = 72) -> str:
    """ASS override tags from validated keyframes: move (absolute pixels),
    fade (0/1 opacity endpoints), and \t size ramp (first->last scale,
    same linearization the Ken Burns path uses). Durations in milliseconds."""
    tags = ""
    mo = motion or {}
    xs = mo.get("x", [])
    ys = mo.get("y", [])
    if len(xs) >= 2 and len(ys) >= 2:
        x0, x1 = int(xs[0]["value"]), int(xs[-1]["value"])
        y0, y1 = int(ys[0]["value"]), int(ys[-1]["value"])
        t0 = int(xs[0]["frame"] / fps * 1000)
        t1 = int(xs[-1]["frame"] / fps * 1000)
        if (x0, y0) != (x1, y1) and t1 > t0:
            tags += f"\\move({x0},{y0},{x1},{y1},{t0},{t1})"
    ops = mo.get("opacity", [])
    if len(ops) >= 2:
        first_up = next((k for k in ops if k["value"] >= 1.0), None)
        lasts = [k for k in reversed(ops) if k["value"] >= 1.0]
        last_down = lasts[0] if lasts else None
        fade_in = int((first_up["frame"] if first_up else 0) / fps * 1000)
        fade_out = int((dur_frames - last_down["frame"]) / fps * 1000) if (
            last_down and last_down["frame"] < dur_frames) else 0
        if fade_in > 0 or fade_out > 0:
            tags += f"\\fad({fade_in},{fade_out})"
    sc = mo.get("scale", [])
    if len(sc) >= 2:
        fs_end = max(8, round(base_size * float(sc[-1]["value"])))
        dur_ms = int(dur_frames / fps * 1000)
        if fs_end != base_size and dur_ms > 0:
            tags += f"\\t(0,{dur_ms},\\fs{fs_end})"
    return ("{" + tags + "}") if tags else ""


_CLOSING_PUNCT = frozenset(",.!?:;)]}»”’…%")
_OPENING_PUNCT = frozenset("([{«“‘")


def _needs_leading_space(prev_raw: str, curr_raw: str) -> bool:
    """Return True when two adjacent karaoke tokens need a single space separator."""
    if not prev_raw or not curr_raw:
        return False
    if prev_raw[-1].isspace() or curr_raw[0].isspace():
        return False
    if curr_raw[0] in _CLOSING_PUNCT or prev_raw[-1] in _OPENING_PUNCT:
        return False
    return True


def _karaoke_text(words: list, fallback: str, *, highlight: str = "sweep") -> str:
    """Word-by-word sweep (\\kf) or instant (\\k) from word timings.

    Tracks cumulative centiseconds from event start (0 ms) and emits silent
    \\k<gap_cs> spacers before delayed words or inter-word pauses so lead-in
    silence and gaps do not cause cumulative early highlight drift. Preserves
    inter-word spacing when word tokens were stripped upstream.
    """
    tag = "\\k" if highlight == "instant" else "\\kf"
    valid: list[tuple[float, float, str]] = []
    for w in words:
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
    if not valid:
        return fallback
    valid.sort(key=lambda item: (item[0], item[1]))

    parts: list[str] = []
    cursor_cs = 0
    prev_raw = ""
    for ws, we, raw in valid:
        need_space = bool(parts) and _needs_leading_space(prev_raw, raw)
        esc = raw.replace("{", "\\{").replace("}", "\\}").replace("\n", "\\N")
        start_cs = int(round(ws / 10.0))
        end_cs = int(round(we / 10.0))
        gap_cs = max(0, start_cs - cursor_cs)
        if gap_cs > 0:
            if need_space:
                parts.append(f"{{\\k{gap_cs}}} ")
                need_space = False
            else:
                parts.append(f"{{\\k{gap_cs}}}")
            cursor_cs += gap_cs
        dur_cs = max(1, end_cs - cursor_cs)
        prefix_space = " " if need_space else ""
        parts.append(f"{prefix_space}{{{tag}{dur_cs}}}{esc}")
        cursor_cs += dur_cs
        prev_raw = raw
    return "".join(parts) if parts else fallback


def _style_line(name: str, font: str, size: int, bold: int, outline_w: int,
                align: int, back: str, spacing: float, ml: int, mr: int,
                mv: int) -> str:
    """One ASS V4+ style row. Punchy vs LowerThird differ in size/weight/
    outline/alignment/margins; per-family variants inherit their base row."""
    return (f"Style: {name},{font},{size},&H00FFFFFF,&H00C4B8B0,&H80000000,{back},"
            f"{bold},0,0,0,100,100,{spacing},0,1,{outline_w},1,{align},"
            f"{ml},{mr},{mv},1")


def _base_rows(base: str) -> tuple:
    if base == "LowerThird":
        return (52, -1, 3, 1, "&HA0000000", 0.3, 80, 80, 70)
    return (72, 1, 4, 5, "&H80000000", 0.5, 60, 60, 90)


def _style_name(base: str, family: str) -> str:
    """ASS style names are [A-Za-z0-9_]; sanitize, keep readable."""
    if not (family or "").strip():
        return base
    safe = "".join(c if (c.isalnum() or c == "_") else "_" for c in family.strip())[:40]
    return f"{base}_{safe or 'Custom'}"


def write_ass(project: Project, out: Path, fonts: list[str] | tuple[str, ...] | None = None) -> Path | None:
    fps = project.timebase.fps_num / max(project.timebase.fps_den, 1)
    events: list[str] = []
    for t in project.tracks:
        if t.type != "text":
            continue
        for c in sorted(t.clips, key=lambda x: x.start_frame):
            if not c.enabled or not c.text.strip():
                continue
            start = c.start_frame / fps
            end = (c.start_frame + c.duration_frames) / fps
            # escape ASS special chars; keep Unicode intact (NFC preserved by Python str)
            txt = c.text.replace("{", "\\{").replace("}", "\\}").replace("\n", "\\N")
            base = "LowerThird" if "lower" in (c.style_id or "").lower() else "Punchy"
            style = _style_name(base, getattr(c, "font_family", "") or "")
            base_size = _base_rows(base)[0]
            prefix = _motion_tags(c.motion or {}, c.duration_frames, fps, base_size)
            highlight = "instant" if (c.motion or {}).get("karaoke_style") == "instant" else "sweep"
            body = _karaoke_text(c.words or [], txt, highlight=highlight) if getattr(c, "words", None) else txt
            events.append(
                f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},{style},,{0},{0},{0},,{prefix}{body}"
            )
    if not events:
        return None
    # First stack entry is the primary face; the rest are fontconfig fallbacks
    # resolved at render time by libass (no hard dependency on one foundry).
    stack = [f.strip() for f in (fonts or ("DejaVu Sans",)) if f and f.strip()]
    primary = stack[0] if stack else "DejaVu Sans"
    styles = [_style_line("Punchy", primary, *_base_rows("Punchy")),
              _style_line("LowerThird", primary, *_base_rows("LowerThird"))]
    seen = {"Punchy", "LowerThird"}
    for t in project.tracks:
        if t.type != "text":
            continue
        for c in t.clips:
            if not c.enabled or not (c.text or "").strip():
                continue
            fam = (getattr(c, "font_family", "") or "").strip()
            if not fam:
                continue
            base = "LowerThird" if "lower" in (c.style_id or "").lower() else "Punchy"
            name = _style_name(base, fam)
            if name not in seen:
                seen.add(name)
                styles.append(_style_line(name, fam, *_base_rows(base)))
    style_block = "\n".join(styles)
    header = """[Script Info]
ScriptType: v4.00+
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709
PlayResX: {W}
PlayResY: {H}

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
{STYLES}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
""".format(W=project.canvas.width, H=project.canvas.height,
             STYLES=style_block)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return out

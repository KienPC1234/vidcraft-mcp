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


def _motion_tags(motion: dict, dur_frames: int, fps: float) -> str:
    """ASS override tags from validated keyframes (move and fade).
    Coordinates are absolute ASS pixels; durations in milliseconds."""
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
    return ("{" + tags + "}") if tags else ""


def _karaoke_text(words: list, fallback: str) -> str:
    """Word-by-word sweep (\\kf) from manual timings. Durations are centiseconds
    from the event start; validated upstream, clamped here defensively."""
    parts = []
    for w in words:
        try:
            cs = max(1, int(round((float(w["end_ms"]) - float(w["start_ms"])) / 10.0)))
            txt = str(w.get("text", "")).replace("{", "\\{").replace("}", "\\}")
        except (KeyError, TypeError, ValueError):
            continue
        if txt:
            parts.append(f"{{\\kf{cs}}}{txt}")
    return "".join(parts) if parts else fallback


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
            style = "LowerThird" if "lower" in (c.style_id or "").lower() else "Punchy"
            prefix = _motion_tags(c.motion or {}, c.duration_frames, fps)
            body = _karaoke_text(c.words or [], txt) if getattr(c, "words", None) else txt
            events.append(
                f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},{style},,{0},{0},{0},,{prefix}{body}"
            )
    if not events:
        return None
    # First stack entry is the primary face; the rest are fontconfig fallbacks
    # resolved at render time by libass (no hard dependency on one foundry).
    stack = [f.strip() for f in (fonts or ("DejaVu Sans",)) if f and f.strip()]
    primary = stack[0] if stack else "DejaVu Sans"
    header = """[Script Info]
ScriptType: v4.00+
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709
PlayResX: {W}
PlayResY: {H}

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Punchy,{FONT},72,&H00FFFFFF,&H000000FF,&H80000000,&H80000000,1,0,0,0,100,100,0.5,0,1,4,1,5,60,60,90,1
Style: LowerThird,{FONT},52,&H00FFFFFF,&H000000FF,&H80000000,&HA0000000,-1,0,0,0,100,100,0.3,0,1,3,1,1,80,80,70,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
""".format(W=project.canvas.width, H=project.canvas.height,
             FONT=primary)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return out

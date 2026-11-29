"""ASS subtitle generation from T1 text clips. Unicode Vietnamese safe (master §13, §33.5).

M1: static titles + lower thirds only. Karaoke/motion typography deferred to M4.
Uses libass via ffmpeg `ass=` filter; DejaVu Sans bundled with most ffmpeg builds
renders đ/ơ/ư/ă/â/ê correctly. No drawtext (fontconfig fragile on Windows).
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


def write_ass(project: Project, out: Path) -> Path | None:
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
            events.append(
                f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},{style},,{0},{0},{0},,{txt}"
            )
    if not events:
        return None
    header = """[Script Info]
ScriptType: v4.00+
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709
PlayResX: {W}
PlayResY: {H}

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Punchy,DejaVu Sans,72,&H00FFFFFF,&H000000FF,&H80000000,&H80000000,1,0,0,0,100,100,0.5,0,1,4,1,5,60,60,90,1
Style: LowerThird,DejaVu Sans,52,&H00FFFFFF,&H000000FF,&H80000000,&HA0000000,-1,0,0,0,100,100,0.3,0,1,3,1,1,80,80,70,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
""".format(W=project.canvas.width, H=project.canvas.height)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return out

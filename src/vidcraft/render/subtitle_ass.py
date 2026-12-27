"""ASS subtitle generation from T1 text clips. Unicode safe, any script.

Static titles + lower thirds, plus motion from validated keyframes:
\\move for x/y (absolute ASS pixels) and \\fad from 0/1 opacity endpoints.
Uses libass via ffmpeg `ass=` filter with a configurable font stack.
No drawtext (fontconfig fragile on Windows). Full kinetic typography
(particles, per-word curves) stays out of scope.
"""
from __future__ import annotations

import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import BaseModel, Field

from vidcraft.domain.models import Project
from vidcraft.render.design_tokens import (
    CanvasSpec,
    canvas_spec_for_dimensions,
    resolve_font_stack,
)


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


#: Caption style presets keyed by base style name. Existing Punchy and
#: LowerThird rows are preserved byte-for-byte; additional presets back P04
#: templates. Each tuple is (size, bold, outline_w, align, back, spacing,
#: margin_l, margin_r, margin_v).
_STYLE_BASES: dict[str, tuple[int, int, int, int, str, float, int, int, int]] = {
    "Punchy": (72, 1, 4, 5, "&H80000000", 0.5, 60, 60, 90),
    "LowerThird": (52, -1, 3, 1, "&HA0000000", 0.3, 80, 80, 70),
    "Clean": (58, 0, 2, 2, "&HA0000000", 0.2, 80, 80, 110),
    "Karaoke": (76, 1, 5, 2, "&H80000000", 0.5, 70, 70, 130),
    "Cinematic": (54, 0, 1, 2, "&H90000000", 0.4, 100, 100, 120),
    "News": (48, 1, 4, 2, "&HC0000000", 0.2, 80, 80, 110),
    "Corporate": (50, 1, 2, 2, "&HA0000000", 0.1, 80, 80, 110),
    "Product": (64, 1, 4, 2, "&H90000000", 0.3, 80, 80, 120),
}

#: Public caption preset ids exposed to templates/clients.
CAPTION_PRESETS: dict[str, str] = {
    "caption.punchy_vi": "Punchy",
    "caption.lower_third": "LowerThird",
    "caption.clean": "Clean",
    "caption.clean_white": "Clean",
    "caption.karaoke": "Karaoke",
    "caption.karaoke_vi": "Karaoke",
    "caption.cinematic": "Cinematic",
    "caption.news": "News",
    "caption.news_explainer": "News",
    "caption.corporate": "Corporate",
    "caption.corporate_minimal": "Corporate",
    "caption.product": "Product",
    "caption.product_showcase": "Product",
}


def caption_preset_base(style_id: str) -> str:
    """Resolve any style id to a known base row without breaking legacy ids."""
    raw = (style_id or "").strip().lower()
    if raw in CAPTION_PRESETS:
        return CAPTION_PRESETS[raw]
    if "lower" in raw:
        return "LowerThird"
    if "karaoke" in raw:
        return "Karaoke"
    if "clean" in raw:
        return "Clean"
    if "cinematic" in raw:
        return "Cinematic"
    if "news" in raw:
        return "News"
    if "corporate" in raw:
        return "Corporate"
    if "product" in raw:
        return "Product"
    return "Punchy"


class CaptionLayout(BaseModel):
    """Measured safe-zone caption layout (bounding box + preserved lines)."""

    text: str
    lines: list[str]
    font_size: int
    font_face: str = ""
    line_height: float = 1.15
    width: int = 0
    height: int = 0
    x: int = 0
    y: int = 0
    safe_box: tuple[int, int, int, int]
    bbox: tuple[int, int, int, int]
    fits: bool = True
    warnings: list[str] = Field(default_factory=list)


def _grapheme_clusters(word: str) -> list[str]:
    """Split a word into base+combining-mark clusters (never drops marks)."""
    clusters: list[str] = []
    for ch in word:
        if clusters and unicodedata.combining(ch):
            clusters[-1] += ch
        else:
            clusters.append(ch)
    return clusters or [word]


@lru_cache(maxsize=64)
def _load_pillow_font(path: str, size: int) -> Any:
    try:
        from PIL import ImageFont

        return ImageFont.truetype(path, size)
    except Exception:  # noqa: BLE001 — fallback heuristic measurement
        return None


def _measure_line(line: str, size_px: int, font: Any) -> float:
    if font is not None:
        try:
            return float(font.getlength(line))
        except Exception:  # noqa: BLE001
            pass
    return float(size_px) * 0.62 * max(1, len(line))


def _wrap_lines_for_width(
    text: str,
    max_width_px: float,
    size_px: int,
    font: Any,
) -> list[str]:
    """Word-wrap text for pixel width, preserving every original character."""
    normalized = str(text).replace("\r\n", "\n").replace("\r", "\n")
    out: list[str] = []
    for paragraph in normalized.split("\n"):
        words = paragraph.split(" ")
        line = ""
        for raw_word in words:
            if raw_word == "":
                continue
            candidate = raw_word if not line else f"{line} {raw_word}"
            if _measure_line(candidate, size_px, font) <= max_width_px:
                line = candidate
                continue
            if line:
                out.append(line)
                line = ""
            if _measure_line(raw_word, size_px, font) <= max_width_px:
                line = raw_word
                continue
            # Single word wider than the safe area: split on grapheme clusters.
            chunk = ""
            for cluster in _grapheme_clusters(raw_word):
                test = chunk + cluster
                if chunk and _measure_line(test, size_px, font) > max_width_px:
                    out.append(chunk)
                    chunk = cluster
                else:
                    chunk = test
            line = chunk
        if line or not words:
            out.append(line)
        elif paragraph == "":
            out.append("")
    return out or [""]


def fit_caption_to_safe_zone(
    text: str,
    canvas: CanvasSpec,
    *,
    size_px: int = 72,
    font_stack: list[str] | tuple[str, ...] | None = None,
    max_lines: int = 3,
    min_size_px: int = 16,
    line_height: float = 1.15,
    position: Literal["top", "center", "bottom"] = "bottom",
    align: Literal["left", "center", "right"] = "center",
    margin_px: int = 0,
    title_safe: bool = True,
) -> CaptionLayout:
    """Wrap captions inside the title-safe box, preserving Vietnamese marks.

    The safe box always comes from ``CanvasSpec`` (which mirrors
    resources/formats.yaml). When the text does not fit at ``size_px`` the
    wrapper reduces the font size in small steps (never truncating or
    stripping characters). If it still cannot fit, all lines remain present
    and ``fits=False`` is reported so QA/compiler can warn explicitly.
    """
    safe_box = canvas.safe_box() if title_safe else (0, 0, canvas.width, canvas.height)
    left = safe_box[0] + max(0, int(margin_px))
    top = safe_box[1] + max(0, int(margin_px))
    right = safe_box[2] - max(0, int(margin_px))
    bottom = safe_box[3] - max(0, int(margin_px))
    max_w = max(8, right - left)
    max_h = max(8, bottom - top)
    resolved_path, resolved_face = resolve_font_stack(list(font_stack or []))
    font_path = str(resolved_path) if resolved_path is not None else ""
    size = max(min_size_px, int(size_px))
    final_lines: list[str] = []
    final_font: Any = None
    fits = False
    while True:
        font = _load_pillow_font(font_path, size) if font_path else None
        lines = _wrap_lines_for_width(text, float(max_w), size, font)
        line_h = max(1, int(round(size * float(line_height))))
        total_h = line_h * max(1, len(lines))
        widths = [_measure_line(line, size, font) for line in lines]
        fits = len(lines) <= max_lines and max(widths, default=0) <= max_w and total_h <= max_h
        final_lines, final_font = lines, font
        if fits or size <= min_size_px:
            break
        # Reduce proportionally to the next candidate but never below min.
        size = max(min_size_px, size - max(2, size // 10))
    line_h = max(1, int(round(size * float(line_height))))
    widths = [_measure_line(line, size, final_font) for line in final_lines]
    block_w = int(round(max(widths, default=0)))
    block_h = line_h * max(1, len(final_lines))
    if align == "left":
        x = left
    elif align == "right":
        x = right - block_w
    else:
        x = left + (max_w - block_w) // 2
    if position == "top":
        y = top
    elif position == "center":
        y = top + (max_h - block_h) // 2
    else:
        y = bottom - block_h
    x = max(left, min(right - block_w, x)) if block_w <= (right - left) else left
    y = max(top, min(bottom - block_h, y)) if block_h <= (bottom - top) else top
    bbox = (int(x), int(y), int(x + block_w), int(y + block_h))
    warnings: list[str] = []
    if not fits:
        warnings.append(
            f"CAPTION_SAFE_OVERFLOW: {len(final_lines)} line(s) / {block_h}px "
            f"exceed safe box {max_w}x{max_h} at {size}px"
        )
    return CaptionLayout(
        text="\n".join(final_lines), lines=final_lines, font_size=size,
        font_face=resolved_face, line_height=float(line_height),
        width=block_w, height=block_h, x=int(x), y=int(y),
        safe_box=(int(safe_box[0]), int(safe_box[1]), int(safe_box[2]), int(safe_box[3])), bbox=bbox, fits=fits,
        warnings=warnings,
    )


def wrap_caption_text(
    text: str,
    *,
    canvas: CanvasSpec | None = None,
    max_width_px: int | None = None,
    size_px: int = 72,
    font_stack: list[str] | tuple[str, ...] | None = None,
    max_lines: int = 3,
    line_height: float = 1.15,
    position: Literal["top", "center", "bottom"] = "bottom",
    align: Literal["left", "center", "right"] = "center",
    margin_px: int = 0,
) -> CaptionLayout:
    """Convenience wrapper: safe-zone fit, or explicit max width layout."""
    spec = canvas or CanvasSpec(width=1080, height=1920,
                                safe_top=150, safe_bottom=350,
                                safe_left=60, safe_right=60)
    if max_width_px is not None:
        # Mirror the measured layout into a synthetic safe box at center.
        width = max(int(max_width_px) + 2 * 40, 64)
        height = max(540, int(size_px * max_lines * line_height) + 2 * 80)
        spec = CanvasSpec(width=width, height=height, safe_top=40,
                          safe_bottom=40, safe_left=40, safe_right=40)
    return fit_caption_to_safe_zone(
        text, spec, size_px=size_px, font_stack=font_stack,
        max_lines=max_lines, line_height=line_height, position=position,
        align=align, margin_px=margin_px,
    )


def _ass_bgr(color: str, *, alpha: bool = False) -> str:
    """#RRGGBB / #RRGGBBAA -> ASS inline colour (&HBBGGRR& or &HAABBGGRR&)."""
    h = str(color or "").strip().lstrip("#")
    if len(h) not in (6, 8):
        return "&H00000000&" if alpha else "&H000000&"
    r, g, b = h[0:2], h[2:4], h[4:6]
    if len(h) == 8:
        a = int(h[6:8], 16)
        ass_a = 255 - a
        return f"&H{ass_a:02X}{b.upper()}{g.upper()}{r.upper()}&"
    return f"&H00{b.upper()}{g.upper()}{r.upper()}&" if alpha else f"&H{b.upper()}{g.upper()}{r.upper()}&"


def _clip_style_prefix(clip: Any, base: str) -> tuple[int, str]:
    """Return (effective base size, ASS inline override tag string)."""
    style = getattr(clip, "text_style", None) or {}
    rows = _STYLE_BASES.get(base, _STYLE_BASES["Punchy"])
    size = int(style.get("size_px") or rows[0])
    tags: list[str] = []
    if size != rows[0]:
        tags.append(f"\\fs{max(8, size)}")
    fill = style.get("fill")
    if isinstance(fill, str) and fill.strip():
        tags.append(f"\\c{_ass_bgr(fill)}")
    outline = style.get("outline")
    if isinstance(outline, str) and outline.strip():
        tags.append(f"\\3c{_ass_bgr(outline)}")
    outline_px = style.get("outline_px")
    if outline_px is not None:
        tags.append(f"\\bord{max(0, int(outline_px))}")
    if "bold" in style:
        tags.append(f"\\b{1 if style.get('bold') else 0}")
    position = str(style.get("position") or "").lower()
    align = str(style.get("align") or "center").lower()
    if position in ("top", "center", "bottom"):
        row = {"bottom": 0, "center": 3, "top": 6}[position]
        col = {"left": 0, "center": 1, "right": 2}.get(align, 1)
        tags.append(f"\\an{row + col + 1}")
    return size, ("{" + "".join(tags) + "}" if tags else "")


def _style_line(name: str, font: str, size: int, bold: int, outline_w: int,
                align: int, back: str, spacing: float, ml: int, mr: int,
                mv: int) -> str:
    """One ASS V4+ style row. Punchy vs LowerThird differ in size/weight/
    outline/alignment/margins; per-family variants inherit their base row."""
    return (f"Style: {name},{font},{size},&H00FFFFFF,&H00C4B8B0,&H80000000,{back},"
            f"{bold},0,0,0,100,100,{spacing},0,1,{outline_w},1,{align},"
            f"{ml},{mr},{mv},1")


def _base_rows(base: str) -> tuple:
    return _STYLE_BASES.get(base, _STYLE_BASES["Punchy"])


def _style_name(base: str, family: str) -> str:
    """ASS style names are [A-Za-z0-9_]; sanitize, keep readable."""
    if not (family or "").strip():
        return base
    safe = "".join(c if (c.isalnum() or c == "_") else "_" for c in family.strip())[:40]
    return f"{base}_{safe or 'Custom'}"


def write_ass(project: Project, out: Path, fonts: list[str] | tuple[str, ...] | None = None) -> Path | None:
    fps = project.timebase.fps_num / max(project.timebase.fps_den, 1)
    canvas = canvas_spec_for_dimensions(int(project.canvas.width), int(project.canvas.height))
    events: list[str] = []
    needed_styles: dict[str, tuple[str, str]] = {}  # row name -> (base, font)
    for t in project.tracks:
        if t.type != "text":
            continue
        for c in sorted(t.clips, key=lambda x: x.start_frame):
            if not c.enabled or not c.text.strip():
                continue
            start = c.start_frame / fps
            end = (c.start_frame + c.duration_frames) / fps
            base = caption_preset_base(getattr(c, "style_id", "") or "")
            text_style = getattr(c, "text_style", None) or {}
            eff_size, style_prefix = _clip_style_prefix(c, base)
            family = (getattr(c, "font_family", "") or "").strip()
            if not family and isinstance(text_style.get("font_stack"), (list, tuple)):
                _p, resolved = resolve_font_stack([str(f) for f in text_style["font_stack"]])
                family = resolved if resolved else ""
            style = _style_name(base, family)
            needed_styles.setdefault(style, (base, family))
            # Motion tags are computed against the effective base size.
            prefix = _motion_tags(c.motion or {}, c.duration_frames, fps, eff_size)
            highlight = "instant" if (c.motion or {}).get("karaoke_style") == "instant" else "sweep"
            if getattr(c, "words", None):
                body = _karaoke_text(c.words or [], c.text, highlight=highlight)
            else:
                # Preserve explicit newlines; wrap long plain text inside the
                # title-safe box so Vietnamese diacritics are never clipped.
                position = str(text_style.get("position") or (
                    "bottom" if base == "LowerThird" else "bottom"
                )).lower()
                align = str(text_style.get("align") or (
                    "left" if base == "LowerThird" else "center"
                )).lower()
                pos_value = cast(
                    Literal["top", "center", "bottom"],
                    position if position in ("top", "center", "bottom") else "bottom",
                )
                align_value = cast(
                    Literal["left", "center", "right"],
                    align if align in ("left", "center", "right") else "center",
                )
                layout = fit_caption_to_safe_zone(
                    c.text, canvas, size_px=eff_size,
                    font_stack=list(fonts or ("DejaVu Sans",)),
                    max_lines=int(text_style.get("max_lines") or 3),
                    position=pos_value, align=align_value,
                )
                body = "\\N".join(
                    line.replace("{", "\\{").replace("}", "\\}")
                    for line in layout.lines
                )
            events.append(
                f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},{style},,{0},{0},{0},,{prefix}{style_prefix}{body}"
            )
    if not events:
        return None
    # First stack entry is the primary face; the rest are fontconfig fallbacks
    # resolved at render time by libass (no hard dependency on one foundry).
    stack = [f.strip() for f in (fonts or ("DejaVu Sans",)) if f and f.strip()]
    primary = stack[0] if stack else "DejaVu Sans"
    styles: list[str] = []
    seen: set[str] = set()
    for base in ("Punchy", "LowerThird"):
        styles.append(_style_line(base, primary, *_base_rows(base)))
        seen.add(base)
    for name, (base, family) in needed_styles.items():
        if name in seen:
            continue
        seen.add(name)
        font_name = family or primary
        styles.append(_style_line(name, font_name, *_base_rows(base)))
    style_block = "\n".join(styles)
    header = """[Script Info]
ScriptType: v4.00+
WrapStyle: 2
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

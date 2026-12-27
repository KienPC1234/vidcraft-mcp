"""Offline flagship product demo and legacy smoke demo builders (Phase P01).

Builds real editable VidCraft projects through ``create_project``,
``ingest_local``, ``apply_ops``, ``qa.preflight``, and ``ffmpeg_backend``.
Requires only Python, FFmpeg (with libass), and Pillow — zero API keys,
zero AI model weights, zero Chromium/Node, and zero network access.
"""
from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from PIL import Image, ImageDraw, ImageFont

from vidcraft.app.assets import asset_paths, get_assets_manifest, ingest_local
from vidcraft.app.projects import create_project
from vidcraft.render import ffmpeg_backend, qa
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision
from vidcraft.timeline.transaction import apply_ops

FPS = 30
WIDTH = 1080
HEIGHT = 1920

_FONT_CANDIDATES_BOLD = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "C:/Windows/Fonts/segoeuib.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
)
_FONT_CANDIDATES_REGULAR = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "C:/Windows/Fonts/segoeui.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
)


def load_font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Resolve a Unicode-capable system font with Pillow fallback."""
    candidates = _FONT_CANDIDATES_BOLD if bold else _FONT_CANDIDATES_REGULAR
    for raw in candidates:
        p = Path(raw)
        if p.is_file():
            try:
                return ImageFont.truetype(str(p), size=size)
            except OSError:
                continue
    fc_match = shutil.which("fc-match")
    if fc_match:
        pattern = "DejaVu Sans:bold:file" if bold else "DejaVu Sans:file"
        try:
            proc = subprocess.run(
                [fc_match, "-f", "%{file}\n", pattern],
                capture_output=True,
                text=True,
                timeout=5,
                shell=False,
            )
            found = (proc.stdout or "").strip().splitlines()
            if proc.returncode == 0 and found and Path(found[0]).is_file():
                return ImageFont.truetype(found[0], size=size)
        except Exception:  # noqa: BLE001
            pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def create_editorial_canvas(width: int = WIDTH, height: int = HEIGHT) -> Image.Image:
    """Create a dark editorial canvas with a subtle architectural grid."""
    img = Image.new("RGB", (width, height), (11, 15, 23))
    draw = ImageDraw.Draw(img)
    for y in range(0, height, 60):
        draw.line([(0, y), (width, y)], fill=(19, 27, 42), width=1)
    for x in range(0, width, 60):
        draw.line([(x, 0), (x, height)], fill=(19, 27, 42), width=1)
    # Top accent hairline inside safe margins
    bar_x = 90 if width < height else 96
    bar_y = 175 if width < height else 74
    draw.rectangle([bar_x, bar_y, bar_x + 130, bar_y + 8], fill=(56, 189, 248))
    return img


def draw_badge(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    text: str,
    *,
    fill: tuple[int, int, int] = (20, 34, 56),
    outline: tuple[int, int, int] = (56, 189, 248),
    text_fill: tuple[int, int, int] = (125, 211, 252),
    font_size: int = 28,
) -> None:
    font = load_font(font_size, bold=True)
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    x, y = xy
    pad_x, pad_y = 24, 14
    draw.rounded_rectangle(
        [x, y, x + tw + pad_x * 2, y + th + pad_y * 2],
        radius=24,
        fill=fill,
        outline=outline,
        width=2,
    )
    draw.text((x + pad_x, y + pad_y - 2), text, fill=text_fill, font=font)


def draw_card(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    *,
    fill: tuple[int, int, int] = (19, 27, 41),
    outline: tuple[int, int, int] = (38, 53, 80),
    radius: int = 28,
) -> None:
    draw.rounded_rectangle(list(box), radius=radius, fill=fill, outline=outline, width=2)


def draw_wrapped_text(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    text: str,
    *,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    fill: tuple[int, int, int],
    max_width: int,
    line_spacing: int = 16,
) -> int:
    words = text.split()
    lines: list[str] = []
    cur = ""
    for word in words:
        trial = f"{cur} {word}".strip()
        bbox = draw.textbbox((0, 0), trial, font=font)
        if bbox[2] - bbox[0] <= max_width or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    x, y = xy
    for line in lines:
        draw.text((x, y), line, fill=fill, font=font)
        bbox = draw.textbbox((0, 0), line, font=font)
        y += int(round(bbox[3] - bbox[1])) + line_spacing
    return y


def _render_scene_cards(out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    f_hero = load_font(86, bold=True)
    f_h2 = load_font(66, bold=True)
    f_sub = load_font(38, bold=False)
    f_mono = load_font(28, bold=True)
    f_small = load_font(26, bold=False)

    paths: list[Path] = []

    # Scene 1: Hook
    s1 = create_editorial_canvas()
    d1 = ImageDraw.Draw(s1)
    draw_badge(d1, (90, 230), "LOCAL-FIRST  •  MCP  •  FFMPEG")
    y_after = draw_wrapped_text(
        d1, (90, 420), "Edit videos with AI.", font=f_hero, fill=(248, 250, 252), max_width=900,
    )
    draw_wrapped_text(
        d1,
        (90, y_after + 24),
        "Describe your cut. Inspect every frame. Keep full timeline control on your machine.",
        font=f_sub,
        fill=(148, 163, 184),
        max_width=900,
    )
    draw_card(d1, (90, 920, 990, 1280))
    d1.text((134, 968), "PROMPT", fill=(56, 189, 248), font=f_mono)
    draw_wrapped_text(
        d1,
        (134, 1024),
        '"Assemble my 5 scenes into a crisp 9:16 vertical edit with captions and music."',
        font=f_sub,
        fill=(226, 232, 240),
        max_width=812,
    )
    d1.rounded_rectangle([134, 1210, 620, 1226], radius=8, fill=(56, 189, 248))
    p1 = out_dir / "scene_01_hook.png"
    s1.save(p1)
    paths.append(p1)

    # Scene 2: From raw footage (Timeline layout)
    s2 = create_editorial_canvas()
    d2 = ImageDraw.Draw(s2)
    draw_badge(d2, (90, 230), "02  •  TIMELINE ASSEMBLY", outline=(129, 140, 248), text_fill=(165, 180, 252))
    draw_wrapped_text(d2, (90, 380), "From raw footage", font=f_h2, fill=(248, 250, 252), max_width=900)
    draw_wrapped_text(
        d2,
        (90, 488),
        "Rational frame-accurate tracks for video, overlays, audio, and captions.",
        font=f_sub,
        fill=(148, 163, 184),
        max_width=900,
    )
    draw_card(d2, (90, 680, 990, 1320))
    tracks = [
        ("V1  VIDEO", [(255, 740, 470, 820, (37, 99, 235)), (484, 740, 710, 820, (56, 189, 248)), (724, 740, 946, 820, (14, 165, 233))]),
        ("T1  CAPTIONS", [(255, 880, 540, 950, (99, 102, 241)), (560, 880, 910, 950, (129, 140, 248))]),
        ("A1  AUDIO", [(255, 1010, 946, 1090, (16, 185, 129))]),
    ]
    for label, blocks in tracks:
        d2.text((122, blocks[0][1] + 22), label, fill=(148, 163, 184), font=f_small)
        for bx0, by0, bx1, by1, col in blocks:
            d2.rounded_rectangle([bx0 + 75, by0, bx1, by1], radius=14, fill=col)
    # Playhead marker
    d2.line([(595, 710), (595, 1140)], fill=(248, 250, 252), width=4)
    d2.text((126, 1190), "timebase: 30/1 fps   •   atomic revisioning   •   dry_run first", fill=(148, 163, 184), font=f_small)
    p2 = out_dir / "scene_02_timeline.png"
    s2.save(p2)
    paths.append(p2)

    # Scene 3: To an editable video
    s3 = create_editorial_canvas()
    d3 = ImageDraw.Draw(s3)
    draw_badge(d3, (90, 230), "03  •  CAPTIONS & AUDIO", outline=(52, 211, 153), text_fill=(110, 231, 183))
    y3 = draw_wrapped_text(d3, (90, 380), "To an editable video", font=f_h2, fill=(248, 250, 252), max_width=900)
    draw_wrapped_text(
        d3,
        (90, y3 + 16),
        "Unicode captions, balanced audio fades, and smooth transitions.",
        font=f_sub,
        fill=(148, 163, 184),
        max_width=900,
    )
    draw_card(d3, (90, 680, 990, 1320))
    d3.text((134, 730), "AUDIO BED  •  -14 dBFS  •  NO CLIPPING", fill=(52, 211, 153), font=f_mono)
    # Deterministic waveform bars
    for i in range(34):
        bx = 134 + i * 24
        amp = 24 + int(78 * abs(np.sin(i * 0.45)))
        d3.rounded_rectangle([bx, 880 - amp, bx + 14, 880 + amp], radius=6, fill=(52, 211, 153))
    draw_card(d3, (134, 1020, 946, 1260), fill=(26, 36, 54), outline=(56, 189, 248))
    d3.text((168, 1054), "MULTILINGUAL CAPTIONS (UTF-8 / LIBASS)", fill=(56, 189, 248), font=f_small)
    draw_wrapped_text(
        d3,
        (168, 1110),
        "Dựng phim tự nhiên. Chỉnh sửa dễ dàng.",
        font=load_font(44, bold=True),
        fill=(248, 250, 252),
        max_width=740,
    )
    p3 = out_dir / "scene_03_polish.png"
    s3.save(p3)
    paths.append(p3)

    # Scene 4: Review. Refine. Repeat.
    s4 = create_editorial_canvas()
    d4 = ImageDraw.Draw(s4)
    draw_badge(d4, (90, 230), "04  •  SAFE ITERATION")
    y4 = draw_wrapped_text(d4, (90, 380), "Review. Refine. Repeat.", font=f_h2, fill=(248, 250, 252), max_width=900)
    draw_wrapped_text(
        d4,
        (90, y4 + 16),
        "Every edit is revisioned, previewable, and reversible without touching originals.",
        font=f_sub,
        fill=(148, 163, 184),
        max_width=900,
    )
    revs = [
        ("rev 1", "Project created & assets verified", (100, 116, 139)),
        ("rev 2", "5 scenes, transitions, audio & captions", (56, 189, 248)),
        ("rev 3", "Your next AI prompt edits this cut", (52, 211, 153)),
    ]
    for idx, (tag, desc, col) in enumerate(revs):
        ry = 700 + idx * 190
        draw_card(d4, (90, ry, 990, ry + 150), outline=col)
        d4.text((134, ry + 26), tag.upper(), fill=col, font=f_mono)
        d4.text((134, ry + 78), desc, fill=(241, 245, 249), font=f_sub)
    p4 = out_dir / "scene_04_review.png"
    s4.save(p4)
    paths.append(p4)

    # Scene 5: End card
    s5 = create_editorial_canvas()
    d5 = ImageDraw.Draw(s5)
    # Geometric play emblem
    cx, cy = WIDTH // 2, 620
    d5.rounded_rectangle([cx - 120, cy - 120, cx + 120, cy + 120], radius=48, fill=(24, 38, 64), outline=(56, 189, 248), width=4)
    d5.polygon([(cx - 34, cy - 52), (cx - 34, cy + 52), (cx + 58, cy)], fill=(56, 189, 248))
    title_font = load_font(96, bold=True)
    tb = d5.textbbox((0, 0), "VidCraft", font=title_font)
    d5.text(((WIDTH - (tb[2] - tb[0])) // 2, 820), "VidCraft", fill=(248, 250, 252), font=title_font)
    sub_txt = "Your AI video editing engine."
    sb = d5.textbbox((0, 0), sub_txt, font=f_sub)
    d5.text(((WIDTH - (sb[2] - sb[0])) // 2, 955), sub_txt, fill=(148, 163, 184), font=f_sub)
    tag_txt = "Local-First  •  Editable  •  AGPL-3.0"
    gb = d5.textbbox((0, 0), tag_txt, font=f_mono)
    d5.text(((WIDTH - (gb[2] - gb[0])) // 2, 1080), tag_txt, fill=(56, 189, 248), font=f_mono)
    p5 = out_dir / "scene_05_endcard.png"
    s5.save(p5)
    paths.append(p5)

    return paths


def generate_ambient_bed(
    out_path: Path,
    duration_sec: float = 18.0,
    *,
    sample_rate: int = 48000,
    scene_cuts_sec: tuple[float, ...] = (0.0, 3.0, 7.0, 11.0, 15.0),
) -> Path:
    """Generate a deterministic, clipping-free stereo procedural audio bed."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    n = max(1, int(round(duration_sec * sample_rate)))
    t = np.arange(n, dtype=np.float64) / float(sample_rate)

    chords = [
        (220.00, 261.63, 329.63),  # Am
        (174.61, 220.00, 261.63),  # F
        (261.63, 329.63, 392.00),  # C
        (196.00, 246.94, 293.66),  # G
        (261.63, 329.63, 523.25),  # C octave
    ]
    signal = np.zeros(n, dtype=np.float64)
    bounds = list(scene_cuts_sec) + [duration_sec]
    for idx in range(len(scene_cuts_sec)):
        s_idx = int(round(bounds[idx] * sample_rate))
        e_idx = min(n, int(round(bounds[idx + 1] * sample_rate)))
        if e_idx <= s_idx:
            continue
        local_t = t[s_idx:e_idx] - bounds[idx]
        dur = max(0.2, bounds[idx + 1] - bounds[idx])
        env = np.minimum(local_t / 0.18, 1.0) * np.minimum((dur - local_t) / 0.18, 1.0)
        f1, f2, f3 = chords[idx % len(chords)]
        pad = (
            0.16 * np.sin(2.0 * np.pi * f1 * local_t)
            + 0.11 * np.sin(2.0 * np.pi * f2 * local_t)
            + 0.08 * np.sin(2.0 * np.pi * f3 * local_t)
        )
        # Subtle warm scene-entry chime on each transition
        chime = 0.14 * np.exp(-5.0 * local_t) * np.sin(2.0 * np.pi * (f3 * 2.0) * local_t)
        signal[s_idx:e_idx] = env * (pad + chime)

    # Gentle stereo width + safety peak normalization well below 0 dBFS (-6 dBFS max)
    fade_in = np.minimum(t / 0.4, 1.0)
    fade_out = np.minimum((duration_sec - t) / 0.6, 1.0)
    master = signal * fade_in * fade_out
    peak = float(np.max(np.abs(master))) if n else 1.0
    if peak > 0.45:
        master = master * (0.45 / peak)
    right = np.roll(master, int(0.004 * sample_rate))
    stereo = np.stack([master, right], axis=1).astype(np.float32)
    sf.write(str(out_path), stereo, sample_rate, subtype="PCM_16")
    return out_path


def run_smoke_demo(settings: Settings, *, out: Path | None = None) -> dict[str, Any]:
    """Run the legacy 3-color 3-second vertical smoke demo."""
    t0 = time.perf_counter()
    p = create_project(settings, "demo-smoke", "short_vertical")
    work = settings.project_dir(p.project_id) / "demo_src"
    work.mkdir(parents=True, exist_ok=True)
    colors = [(90, 169, 255), (255, 120, 120), (120, 220, 150)]
    srcs = []
    for i, c in enumerate(colors):
        f = work / f"frame_{i}.png"
        Image.new("RGB", (WIDTH, HEIGHT), c).save(f)
        srcs.append(f)
    aids = [ingest_local(settings, p.project_id, f)["asset_id"] for f in srcs]
    loaded = load_project(settings, p.project_id)
    ops = [{"op": "insert_clip", "track_id": "V1", "asset_id": a, "duration_frames": 30} for a in aids]
    nxt, _ = apply_ops(loaded, ops)
    nxt.revision = loaded.revision + 1
    save_revision(settings, nxt)
    dest = out.expanduser() if out is not None else settings.project_dir(p.project_id) / "renders" / "demo.mp4"
    ffmpeg_backend.render_project(settings, nxt, asset_paths(settings, p.project_id), dest, crf=23, preset="veryfast")
    return {
        "mode": "smoke",
        "project_id": p.project_id,
        "project_dir": str(settings.project_dir(p.project_id)),
        "revision": nxt.revision,
        "output": str(dest),
        "duration_sec": 3.0,
        "resolution": f"{WIDTH}x{HEIGHT}",
        "fps": FPS,
        "render_time_sec": round(time.perf_counter() - t0, 2),
    }


def run_flagship_demo(
    settings: Settings,
    *,
    out: Path | None = None,
    crf: int = 22,
    preset: str = "veryfast",
) -> dict[str, Any]:
    """Build and render the 18-second offline VidCraft flagship product demo."""
    t0 = time.perf_counter()
    proj = create_project(settings, "vidcraft-demo", "short_vertical")
    pid = proj.project_id
    proj_dir = settings.project_dir(pid)
    src_dir = proj_dir / "demo_src"
    src_dir.mkdir(parents=True, exist_ok=True)

    scene_imgs = _render_scene_cards(src_dir)
    bed_wav = generate_ambient_bed(src_dir / "demo_bed.wav", duration_sec=18.0)

    scene_aids = [ingest_local(settings, pid, p)["asset_id"] for p in scene_imgs]
    audio_aid = ingest_local(settings, pid, bed_wav)["asset_id"]

    # Authored clip durations fold by 12f per transition (4 x 12 = 48f fold -> 540f = 18.0s).
    durations = [102, 132, 132, 132, 90]
    clip_ids = ["scene_1", "scene_2", "scene_3", "scene_4", "scene_5"]
    ops: list[dict[str, Any]] = []
    for cid, aid, dur in zip(clip_ids, scene_aids, durations, strict=True):
        ops.append({"op": "insert_clip", "track_id": "V1", "asset_id": aid, "duration_frames": dur, "clip_id": cid})

    transitions = [
        ("scene_1", "scene_2", "transition.crossfade", 12),
        ("scene_2", "scene_3", "transition.crossfade", 12),
        ("scene_3", "scene_4", "transition.crossfade", 12),
        ("scene_4", "scene_5", "transition.dip_to_black", 12),
    ]
    for left, right, eff_id, tdur in transitions:
        ops.append({
            "op": "set_transition",
            "left_clip_id": left,
            "right_clip_id": right,
            "effect_id": eff_id,
            "duration_frames": tdur,
        })

    # Gentle Ken Burns zoom motion across scenes
    ops.extend([
        {
            "op": "motion_add",
            "clip_id": "scene_1",
            "property": "scale",
            "keyframes": [{"frame": 0, "value": 1.0}, {"frame": 101, "value": 1.05}],
        },
        {
            "op": "motion_add",
            "clip_id": "scene_2",
            "property": "scale",
            "keyframes": [{"frame": 0, "value": 1.04}, {"frame": 131, "value": 1.0}],
        },
        {
            "op": "motion_add",
            "clip_id": "scene_3",
            "property": "scale",
            "keyframes": [{"frame": 0, "value": 1.0}, {"frame": 131, "value": 1.05}],
        },
        {
            "op": "motion_add",
            "clip_id": "scene_4",
            "property": "scale",
            "keyframes": [{"frame": 0, "value": 1.04}, {"frame": 131, "value": 1.0}],
        },
        {
            "op": "insert_clip",
            "track_id": "A1",
            "asset_id": audio_aid,
            "duration_frames": 540,
            "clip_id": "bed_1",
        },
        {
            "op": "set_fade",
            "clip_id": "bed_1",
            "fade_in_frames": 24,
            "fade_out_frames": 36,
        },
        {
            "op": "add_text",
            "track_id": "T1",
            "clip_id": "cap_title",
            "text": "AI-native video editing on your machine",
            "start_frame": 6,
            "duration_frames": 78,
            "style_id": "caption.lower_third",
            "lang": "en",
        },
        {
            "op": "add_text",
            "track_id": "T1",
            "clip_id": "cap_timeline",
            "text": "Typed timeline ops with frame precision",
            "start_frame": 102,
            "duration_frames": 96,
            "style_id": "caption.lower_third",
            "lang": "en",
        },
        {
            "op": "add_text",
            "track_id": "T1",
            "clip_id": "cap_vi",
            "text": "Phụ đề tiếng Việt rõ nét và đồng bộ",
            "start_frame": 222,
            "duration_frames": 96,
            "style_id": "caption.lower_third",
            "lang": "vi",
        },
        {
            "op": "add_text",
            "clip_id": "cap_review",
            "track_id": "T1",
            "text": "Dry-run, inspect frames, and revert anytime",
            "start_frame": 348,
            "duration_frames": 96,
            "style_id": "caption.lower_third",
            "lang": "en",
        },
    ])

    loaded = load_project(settings, pid)
    nxt, _ = apply_ops(loaded, ops)
    nxt.revision = loaded.revision + 1
    save_revision(settings, nxt)

    paths = asset_paths(settings, pid)
    meta = get_assets_manifest(settings, pid)
    pre = qa.preflight(nxt, paths, meta, settings)
    if not pre["ok"]:
        raise RuntimeError(f"Demo preflight failed: {pre['blocks']}")

    dest = out.expanduser().resolve() if out is not None else (proj_dir / "renders" / "demo.mp4")
    dest.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_backend.render_project(settings, nxt, paths, dest, crf=crf, preset=preset)

    contact_sheet = dest.with_name(f"{dest.stem}_contact_sheet.jpg")
    ffmpeg_backend.storyboard(settings, dest, contact_sheet, n=6)

    return {
        "mode": "flagship",
        "project_id": pid,
        "project_dir": str(proj_dir),
        "revision": nxt.revision,
        "output": str(dest),
        "contact_sheet": str(contact_sheet),
        "duration_sec": 18.0,
        "resolution": f"{WIDTH}x{HEIGHT}",
        "fps": FPS,
        "render_time_sec": round(time.perf_counter() - t0, 2),
        "preflight_warnings": pre["warns"],
        "suggested_prompt": f"Open project {pid} and change the title to My First VidCraft Video.",
    }

"""Shared reproducible showcase workflows (Phase P01).

All 5 showcases reuse the core project, timeline, QA, packaging, and
FFmpeg render pipelines plus shared editorial drawing/audio helpers from
:mod:`vidcraft.app.demo`. Everything runs offline without API keys, AI model
weights, or managed Chromium.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from PIL import Image, ImageDraw

from vidcraft.app.assets import asset_paths, get_assets_manifest, ingest_local
from vidcraft.app.demo import (
    create_editorial_canvas,
    draw_badge,
    draw_card,
    draw_wrapped_text,
    generate_ambient_bed,
    load_font,
)
from vidcraft.app.maintain import package_project
from vidcraft.app.projects import create_project
from vidcraft.render import ffmpeg_backend, qa
from vidcraft.render.captions import cues_to_ops, parse_srt
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision
from vidcraft.timeline.transaction import apply_ops

SHOWCASE_NAMES = (
    "creator_product_intro",
    "vietnamese_caption_editing",
    "multi_clip_vertical_edit",
    "motion_typography",
    "audio_mixing_delivery",
)


def _render_card(
    out_path: Path,
    *,
    width: int,
    height: int,
    badge: str,
    title: str,
    subtitle: str,
    accent: tuple[int, int, int] = (56, 189, 248),
    footer: str = "",
) -> Path:
    img = create_editorial_canvas(width, height)
    draw = ImageDraw.Draw(img)
    pad = 72 if width < height else 96
    top_y = 210 if width < height else 120
    draw_badge(draw, (pad, top_y), badge, outline=accent, text_fill=accent, font_size=24)
    title_font = load_font(62 if width < height else 58, bold=True)
    sub_font = load_font(34 if width < height else 32, bold=False)
    y = draw_wrapped_text(
        draw, (pad, top_y + 110), title, font=title_font, fill=(248, 250, 252), max_width=width - pad * 2,
    )
    draw_wrapped_text(
        draw, (pad, y + 18), subtitle, font=sub_font, fill=(148, 163, 184), max_width=width - pad * 2,
    )
    if footer:
        card_top = height - (560 if width < height else 260)
        draw_card(draw, (pad, card_top, width - pad, card_top + 120), outline=accent)
        draw.text((pad + 32, card_top + 40), footer, fill=(226, 232, 240), font=load_font(28, bold=True))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path)
    return out_path


def _generate_lavfi_clip(
    settings: Settings,
    out_path: Path,
    *,
    source: str,
    width: int,
    height: int,
    fps: int = 30,
    duration_sec: float = 2.5,
) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    frames = max(1, round(duration_sec * fps))
    sep = ":" if "=" in source else "="
    proc = subprocess.run(
        [
            settings.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"{source}{sep}s={width}x{height}:r={fps}:d={duration_sec}",
            "-frames:v", str(frames), "-c:v", "libx264", "-preset", "ultrafast",
            "-pix_fmt", "yuv420p", str(out_path),
        ],
        capture_output=True, text=True, timeout=60, shell=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"lavfi showcase generation failed: {proc.stderr[:300]}")
    return out_path


def _generate_speech_envelope(out_path: Path, duration_sec: float = 6.0, *, sample_rate: int = 48000) -> Path:
    """Deterministic speech-cadence harmonic burst WAV for ducking demonstrations."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    n = int(round(duration_sec * sample_rate))
    t = np.arange(n, dtype=np.float64) / float(sample_rate)
    voice = np.zeros(n, dtype=np.float64)
    for start_s, end_s, pitch in ((0.4, 2.2, 185.0), (3.0, 5.2, 210.0)):
        s_i = int(start_s * sample_rate)
        e_i = min(n, int(end_s * sample_rate))
        lt = t[s_i:e_i] - start_s
        env = np.minimum(lt / 0.08, 1.0) * np.minimum((end_s - start_s - lt) / 0.08, 1.0)
        voice[s_i:e_i] = 0.28 * env * (
            np.sin(2.0 * np.pi * pitch * lt) + 0.4 * np.sin(2.0 * np.pi * pitch * 2.0 * lt)
        )
    stereo = np.stack([voice, voice], axis=1).astype(np.float32)
    sf.write(str(out_path), stereo, sample_rate, subtype="PCM_16")
    return out_path


def _commit_and_render(
    settings: Settings,
    pid: str,
    ops: list[dict[str, Any]],
    out_mp4: Path,
    *,
    frame_idx: int = 30,
) -> dict[str, Any]:
    loaded = load_project(settings, pid)
    nxt, _ = apply_ops(loaded, ops)
    nxt.revision = loaded.revision + 1
    save_revision(settings, nxt)

    paths = asset_paths(settings, pid)
    meta = get_assets_manifest(settings, pid)
    pre = qa.preflight(nxt, paths, meta, settings)
    if not pre["ok"]:
        raise RuntimeError(f"Showcase preflight failed for {pid}: {pre['blocks']}")

    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_backend.render_project(settings, nxt, paths, out_mp4, crf=23, preset="veryfast")
    sheet = out_mp4.with_name(f"{out_mp4.stem}_contact_sheet.jpg")
    ffmpeg_backend.storyboard(settings, out_mp4, sheet, n=4)
    still = out_mp4.with_name(f"{out_mp4.stem}_preview.png")
    seek_sec = max(0.2, float(frame_idx) / max(1.0, nxt.timebase.fps_num / nxt.timebase.fps_den))
    subprocess.run(
        [
            settings.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{seek_sec:.3f}", "-i", str(out_mp4), "-frames:v", "1", str(still),
        ],
        check=True,
        shell=False,
        timeout=30,
    )
    return {
        "project_id": pid,
        "project_dir": str(settings.project_dir(pid)),
        "revision": nxt.revision,
        "output": str(out_mp4),
        "contact_sheet": str(sheet),
        "preview_frame": str(still),
        "preflight_warnings": pre["warns"],
    }


def run_showcase(settings: Settings, name: str, *, out_dir: Path | None = None) -> dict[str, Any]:
    """Execute one reproducible showcase workflow by name."""
    if name not in SHOWCASE_NAMES:
        raise ValueError(f"Unknown showcase {name!r}; expected one of {SHOWCASE_NAMES}")

    target_dir = out_dir.resolve() if out_dir is not None else (settings.data_dir / "showcases" / name)
    target_dir.mkdir(parents=True, exist_ok=True)

    if name == "creator_product_intro":
        proj = create_project(settings, "Showcase Product Intro", "short_vertical")
        pid = proj.project_id
        src = settings.project_dir(pid) / "showcase_src"
        c1 = _render_card(
            src / "intro_1.png", width=1080, height=1920,
            badge="PRODUCT INTRO", title="Meet VidCraft Studio Engine",
            subtitle="Scripted edits, real-time frame inspection, local FFmpeg export.",
            footer="9:16 Vertical  •  30 fps",
        )
        c2 = _render_card(
            src / "intro_2.png", width=1080, height=1920,
            badge="READY TO SHIP", title="Editable from first draft to final cut",
            subtitle="Every scene, caption, and fade remains adjustable.",
            accent=(52, 211, 153),
        )
        bed = generate_ambient_bed(src / "bed.wav", duration_sec=6.0, scene_cuts_sec=(0.0, 3.0))
        a1 = ingest_local(settings, pid, c1)["asset_id"]
        a2 = ingest_local(settings, pid, c2)["asset_id"]
        aud = ingest_local(settings, pid, bed)["asset_id"]
        ops = [
            {"op": "insert_clip", "track_id": "V1", "asset_id": a1, "duration_frames": 96, "clip_id": "s1"},
            {"op": "insert_clip", "track_id": "V1", "asset_id": a2, "duration_frames": 96, "clip_id": "s2"},
            {"op": "set_transition", "left_clip_id": "s1", "right_clip_id": "s2", "effect_id": "transition.crossfade", "duration_frames": 12},
            {"op": "motion_add", "clip_id": "s1", "property": "scale", "keyframes": [{"frame": 0, "value": 1.0}, {"frame": 95, "value": 1.06}]},
            {"op": "insert_clip", "track_id": "A1", "asset_id": aud, "duration_frames": 180, "clip_id": "m1"},
            {"op": "set_fade", "clip_id": "m1", "fade_in_frames": 15, "fade_out_frames": 20},
            {"op": "add_text", "track_id": "T1", "text": "Creator Product Intro", "start_frame": 6, "duration_frames": 75, "style_id": "caption.lower_third", "lang": "en"},
        ]
        res = _commit_and_render(settings, pid, ops, target_dir / f"{name}.mp4", frame_idx=30)
        res["showcase"] = name
        return res

    if name == "vietnamese_caption_editing":
        proj = create_project(settings, "Showcase Vietnamese Captions", "short_vertical")
        pid = proj.project_id
        src = settings.project_dir(pid) / "showcase_src"
        c1 = _render_card(
            src / "vi_bg_1.png", width=1080, height=1920,
            badge="TIẾNG VIỆT UTF-8", title="Đà Lạt buổi sớm",
            subtitle="Phụ đề tiếng Việt đầy đủ dấu thanh và chỉnh thời gian theo frame.",
            accent=(129, 140, 248),
        )
        c2 = _render_card(
            src / "vi_bg_2.png", width=1080, height=1920,
            badge="SRT & LIBASS", title="Sửa nội dung nhanh chóng",
            subtitle="Cập nhật phụ đề, đổi kiểu chữ và kiểm tra từng khung hình.",
            accent=(56, 189, 248),
        )
        srt_text = (
            "1\n00:00:00,200 --> 00:00:02,800\n"
            "Xin chào Đà Lạt, ngày đầu tiên!\n\n"
            "2\n00:00:03,000 --> 00:00:05,700\n"
            "Phụ đề tiếng Việt: đ ơ ư ă â ê ô rõ nét.\n"
        )
        cues, _ = parse_srt(srt_text)
        cap_ops = cues_to_ops(cues, "T1", 30, 1, "caption.lower_third", lang="vi")
        a1 = ingest_local(settings, pid, c1)["asset_id"]
        a2 = ingest_local(settings, pid, c2)["asset_id"]
        ops = [
            {"op": "insert_clip", "track_id": "V1", "asset_id": a1, "duration_frames": 96, "clip_id": "v1"},
            {"op": "insert_clip", "track_id": "V1", "asset_id": a2, "duration_frames": 96, "clip_id": "v2"},
            {"op": "set_transition", "left_clip_id": "v1", "right_clip_id": "v2", "effect_id": "transition.crossfade", "duration_frames": 12},
            *cap_ops,
        ]
        res = _commit_and_render(settings, pid, ops, target_dir / f"{name}.mp4", frame_idx=120)
        res["showcase"] = name
        return res

    if name == "multi_clip_vertical_edit":
        proj = create_project(settings, "Showcase Multi-Clip Vertical", "short_vertical")
        pid = proj.project_id
        src = settings.project_dir(pid) / "showcase_src"
        clip1 = _generate_lavfi_clip(settings, src / "clip1.mp4", source="testsrc2", width=720, height=1280, duration_sec=2.5)
        clip2 = _generate_lavfi_clip(settings, src / "clip2.mp4", source="smptebars", width=720, height=1280, duration_sec=2.5)
        clip3 = _render_card(
            src / "outro.png", width=1080, height=1920,
            badge="MULTI-CLIP EDIT", title="Three sources, one clean cut",
            subtitle="Crossfade transitions and safe-area titles on a 9:16 canvas.",
            accent=(52, 211, 153),
        )
        a1 = ingest_local(settings, pid, clip1)["asset_id"]
        a2 = ingest_local(settings, pid, clip2)["asset_id"]
        a3 = ingest_local(settings, pid, clip3)["asset_id"]
        ops = [
            {"op": "insert_clip", "track_id": "V1", "asset_id": a1, "duration_frames": 66, "clip_id": "m1"},
            {"op": "insert_clip", "track_id": "V1", "asset_id": a2, "duration_frames": 66, "clip_id": "m2"},
            {"op": "insert_clip", "track_id": "V1", "asset_id": a3, "duration_frames": 72, "clip_id": "m3"},
            {"op": "set_transition", "left_clip_id": "m1", "right_clip_id": "m2", "effect_id": "transition.crossfade", "duration_frames": 12},
            {"op": "set_transition", "left_clip_id": "m2", "right_clip_id": "m3", "effect_id": "transition.dip_to_black", "duration_frames": 12},
            {"op": "add_text", "track_id": "T1", "text": "Multi-clip 9:16 assembly", "start_frame": 10, "duration_frames": 100, "style_id": "caption.lower_third", "lang": "en"},
        ]
        res = _commit_and_render(settings, pid, ops, target_dir / f"{name}.mp4", frame_idx=80)
        res["showcase"] = name
        return res

    if name == "motion_typography":
        proj = create_project(settings, "Showcase Motion Typography", "youtube_landscape")
        pid = proj.project_id
        src = settings.project_dir(pid) / "showcase_src"
        bg = _render_card(
            src / "bg.png", width=1920, height=1080,
            badge="MOTION TYPOGRAPHY", title="Keyframe motion and overlay badges",
            subtitle="Zoom, pan, fade, and animated lower thirds rendered locally.",
            accent=(56, 189, 248),
        )
        badge = Image.new("RGBA", (420, 108), (14, 165, 233, 245))
        bd = ImageDraw.Draw(badge)
        bd.rounded_rectangle([2, 2, 417, 105], radius=16, fill=(14, 116, 144, 245), outline=(125, 211, 252, 255), width=3)
        bd.text((34, 34), "VIDCRAFT  30 FPS", fill=(248, 250, 252), font=load_font(32, bold=True))
        badge_path = src / "badge.png"
        badge.save(badge_path)

        a_bg = ingest_local(settings, pid, bg)["asset_id"]
        a_badge = ingest_local(settings, pid, badge_path)["asset_id"]
        ops = [
            {"op": "insert_clip", "track_id": "V1", "asset_id": a_bg, "duration_frames": 150, "clip_id": "bg1"},
            {"op": "motion_add", "clip_id": "bg1", "property": "scale", "keyframes": [{"frame": 0, "value": 1.0}, {"frame": 149, "value": 1.08}]},
            {"op": "add_track", "track_id": "V2", "type": "overlay"},
            {"op": "insert_clip", "track_id": "V2", "asset_id": a_badge, "duration_frames": 120, "clip_id": "ov1", "at_frame": 15},
            {"op": "set_transform", "clip_id": "ov1", "transform": {"scale": 1.0, "x": 1340, "y": 110}},
            {"op": "motion_add", "clip_id": "ov1", "property": "x", "keyframes": [{"frame": 0, "value": 1280.0}, {"frame": 45, "value": 1360.0}]},
            {"op": "motion_add", "clip_id": "ov1", "property": "y", "keyframes": [{"frame": 0, "value": 110.0}, {"frame": 45, "value": 110.0}]},
            {"op": "add_text", "track_id": "T1", "text": "Animated Title & Overlay", "start_frame": 15, "duration_frames": 110, "style_id": "caption.lower_third", "lang": "en"},
        ]
        res = _commit_and_render(settings, pid, ops, target_dir / f"{name}.mp4", frame_idx=60)
        res["showcase"] = name
        return res

    # 5. audio_mixing_delivery
    proj = create_project(settings, "Showcase Audio Mixing Delivery", "youtube_landscape")
    pid = proj.project_id
    src = settings.project_dir(pid) / "showcase_src"
    card = _render_card(
        src / "mix_card.png", width=1920, height=1080,
        badge="AUDIO MIX & HANDOFF", title="Ducking, QA, SRT, and portable ZIP",
        subtitle="Music automatically ducks under dialogue and exports cleanly.",
        accent=(52, 211, 153),
        footer="A1 Voice  •  A2 Music (ducked)  •  SRT + ZIP Handoff",
    )
    voice_wav = _generate_speech_envelope(src / "voice.wav", duration_sec=6.0)
    music_wav = generate_ambient_bed(src / "music.wav", duration_sec=6.0, scene_cuts_sec=(0.0, 3.0))

    a_card = ingest_local(settings, pid, card)["asset_id"]
    a_voice = ingest_local(settings, pid, voice_wav)["asset_id"]
    a_music = ingest_local(settings, pid, music_wav)["asset_id"]

    ops = [
        {"op": "insert_clip", "track_id": "V1", "asset_id": a_card, "duration_frames": 180, "clip_id": "v_main"},
        {"op": "insert_clip", "track_id": "A1", "asset_id": a_voice, "duration_frames": 180, "clip_id": "a_voice"},
        {"op": "add_track", "track_id": "A2", "type": "audio"},
        {"op": "insert_clip", "track_id": "A2", "asset_id": a_music, "duration_frames": 180, "clip_id": "a_music"},
        {"op": "set_fade", "clip_id": "a_music", "fade_in_frames": 15, "fade_out_frames": 24},
        {"op": "set_ducking", "voice_track": "A1", "music_tracks": ["A2"], "threshold_db": -28.0, "ratio": 4.0},
        {"op": "add_text", "track_id": "T1", "text": "Balanced voice + ducked music bed", "start_frame": 12, "duration_frames": 150, "style_id": "caption.lower_third", "lang": "en"},
    ]
    res = _commit_and_render(settings, pid, ops, target_dir / f"{name}.mp4", frame_idx=45)
    pkg = package_project(settings, pid)
    zip_src = Path(pkg["package"])
    zip_dest = target_dir / f"{name}_handoff.zip"
    if zip_src.resolve() != zip_dest.resolve():
        zip_dest.write_bytes(zip_src.read_bytes())
    res["handoff_zip"] = str(zip_dest)
    res["showcase"] = name
    return res


def run_all_showcases(settings: Settings, out_dir: Path) -> dict[str, dict[str, Any]]:
    """Run all 5 reproducible showcases into ``out_dir``."""
    return {name: run_showcase(settings, name, out_dir=out_dir / name) for name in SHOWCASE_NAMES}

"""Deterministic reusable fixtures for VidCraft Creator Experience (Phase P00).

Generates lightweight, reproducible media assets and project scenarios on
demand via FFmpeg, Pillow, NumPy, and SoundFile without committing large
binary fixtures to git.
"""
from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from PIL import Image, ImageDraw

from vidcraft.app.service import create_project, ingest_local
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision
from vidcraft.timeline.transaction import apply_ops

SRT_SAMPLE_VI = (
    "1\n"
    "00:00:00,000 --> 00:00:01,500\n"
    "Xin chào Đà Lạt, ngày đầu tiên!\n\n"
    "2\n"
    "00:00:01,500 --> 00:00:03,000\n"
    "Âm thanh và phụ đề tiếng Việt chuẩn.\n"
)

VTT_SAMPLE_VI = (
    "WEBVTT\n\n"
    "00:00:00.000 --> 00:00:01.500\n"
    "Xin chào Đà Lạt, ngày đầu tiên!\n\n"
    "00:00:01.500 --> 00:00:03.000\n"
    "Âm thanh và phụ đề tiếng Việt chuẩn.\n"
)


@dataclass(frozen=True)
class CreatorFixturePack:
    """Paths to all generated deterministic creator fixtures inside ``root``."""

    root: Path
    clip_a: Path
    clip_b: Path
    frame_marker_video: Path
    audio_tone: Path
    audio_with_silence: Path
    caption_srt_vi: Path
    caption_vtt_vi: Path
    transcript_json: Path
    video_vertical_9x16: Path
    video_landscape_16x9: Path
    video_square_1x1: Path
    unicode_image: Path
    unicode_video: Path
    invalid_corrupt_mp4: Path
    invalid_empty_mp4: Path


def _run_ffmpeg(settings: Settings, args: list[str], timeout: int = 120) -> None:
    proc = subprocess.run(
        [settings.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        shell=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg fixture generation failed: {(proc.stderr or '')[:400]}")


def generate_test_video(
    settings: Settings,
    out_path: Path,
    *,
    source: str = "testsrc2",
    width: int = 640,
    height: int = 360,
    fps: int = 30,
    duration_sec: float = 2.0,
    tone_hz: int | None = 440,
) -> Path:
    """Generate a deterministic H.264/AAC MP4 video using FFmpeg ``lavfi``."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    frames = max(1, round(duration_sec * fps))
    sep = ":" if "=" in source else "="
    args = [
        "-f", "lavfi",
        "-i", f"{source}{sep}s={width}x{height}:r={fps}:d={duration_sec}",
    ]
    if tone_hz is not None:
        args.extend([
            "-f", "lavfi",
            "-i", f"sine=frequency={tone_hz}:sample_rate=48000:duration={duration_sec}",
            "-shortest",
            "-c:a", "aac",
            "-b:a", "96k",
        ])
    else:
        args.append("-an")
    args.extend([
        "-frames:v", str(frames),
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-pix_fmt", "yuv420p",
        str(out_path),
    ])
    _run_ffmpeg(settings, args)
    return out_path


def generate_frame_marker_video(
    settings: Settings,
    out_path: Path,
    *,
    width: int = 320,
    height: int = 180,
    fps: int = 30,
    frame_count: int = 30,
) -> Path:
    """Generate an MP4 whose frames encode deterministic index bars and labels."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    frames_dir = out_path.parent / f"._{out_path.stem}_frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    try:
        for idx in range(frame_count):
            bg = ((idx * 17) % 200 + 30, (idx * 37) % 200 + 30, (idx * 53) % 200 + 30)
            img = Image.new("RGB", (width, height), bg)
            draw = ImageDraw.Draw(img)
            bar_x = int((idx / max(1, frame_count - 1)) * (width - 24))
            draw.rectangle([bar_x, height - 28, bar_x + 24, height - 6], fill=(255, 255, 255))
            draw.text((12, 12), f"F{idx:03d}", fill=(255, 255, 255))
            img.save(frames_dir / f"f_{idx:04d}.png")
        _run_ffmpeg(
            settings,
            [
                "-framerate", str(fps),
                "-i", str(frames_dir / "f_%04d.png"),
                "-c:v", "libx264",
                "-preset", "ultrafast",
                "-pix_fmt", "yuv420p",
                str(out_path),
            ],
        )
    finally:
        for png in frames_dir.glob("*.png"):
            png.unlink(missing_ok=True)
        if frames_dir.exists():
            frames_dir.rmdir()
    return out_path


def generate_audio_tone(
    out_path: Path,
    *,
    sample_rate: int = 48000,
    duration_sec: float = 2.0,
    freq_hz: float = 440.0,
    amplitude: float = 0.25,
) -> Path:
    """Generate a deterministic PCM16 stereo sine wave WAV."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    n = max(1, int(round(duration_sec * sample_rate)))
    t = np.arange(n, dtype=np.float64) / float(sample_rate)
    mono = amplitude * np.sin(2.0 * np.pi * freq_hz * t)
    stereo = np.stack([mono, mono], axis=1)
    sf.write(str(out_path), stereo, sample_rate, subtype="PCM_16")
    return out_path


def generate_audio_with_silence(
    out_path: Path,
    *,
    sample_rate: int = 48000,
) -> Path:
    """Generate a deterministic 3.0s WAV with [0.0-0.8s tone, 0.8-1.8s silence, 1.8-3.0s tone]."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    seg1_n = int(0.8 * sample_rate)
    sil_n = int(1.0 * sample_rate)
    seg2_n = int(1.2 * sample_rate)
    t1 = np.arange(seg1_n, dtype=np.float64) / float(sample_rate)
    t2 = np.arange(seg2_n, dtype=np.float64) / float(sample_rate)
    s1 = 0.30 * np.sin(2.0 * np.pi * 440.0 * t1)
    silence = np.zeros(sil_n, dtype=np.float64)
    s2 = 0.30 * np.sin(2.0 * np.pi * 523.25 * t2)
    mono = np.concatenate([s1, silence, s2])
    stereo = np.stack([mono, mono], axis=1)
    sf.write(str(out_path), stereo, sample_rate, subtype="PCM_16")
    return out_path


def generate_creator_fixture_pack(
    settings: Settings,
    dest_dir: Path,
) -> CreatorFixturePack:
    """Materialize all deterministic Phase P00 fixtures inside ``dest_dir``."""
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)

    clip_a = generate_test_video(
        settings, dest_dir / "clip_a.mp4", source="testsrc2", duration_sec=2.0, tone_hz=440,
    )
    clip_b = generate_test_video(
        settings, dest_dir / "clip_b.mp4", source="smptebars", duration_sec=2.0, tone_hz=554,
    )
    frame_marker_video = generate_frame_marker_video(
        settings, dest_dir / "markers_video.mp4",
    )
    audio_tone = generate_audio_tone(dest_dir / "tone_440hz.wav")
    audio_with_silence = generate_audio_with_silence(dest_dir / "speech_gaps.wav")

    caption_srt_vi = dest_dir / "captions_vi.srt"
    caption_srt_vi.write_text(SRT_SAMPLE_VI, encoding="utf-8")
    caption_vtt_vi = dest_dir / "captions_vi.vtt"
    caption_vtt_vi.write_text(VTT_SAMPLE_VI, encoding="utf-8")

    transcript_payload = {
        "schema_version": 1,
        "language": "vi",
        "cues": [
            {
                "start_ms": 0,
                "end_ms": 1500,
                "lang": "vi",
                "text": "Xin chào Đà Lạt, ngày đầu tiên!",
                "words": [
                    {"start_ms": 0, "end_ms": 300, "word": "Xin"},
                    {"start_ms": 300, "end_ms": 600, "word": "chào"},
                    {"start_ms": 600, "end_ms": 1000, "word": "Đà"},
                    {"start_ms": 1000, "end_ms": 1500, "word": "Lạt,"},
                ],
            },
            {
                "start_ms": 1500,
                "end_ms": 3000,
                "lang": "en",
                "text": "Creator workflow baseline sample.",
                "words": [
                    {"start_ms": 1500, "end_ms": 1900, "word": "Creator"},
                    {"start_ms": 1900, "end_ms": 2400, "word": "workflow"},
                    {"start_ms": 2400, "end_ms": 3000, "word": "sample."},
                ],
            },
        ],
    }
    transcript_json = dest_dir / "transcript_vi_en.json"
    transcript_json.write_text(
        json.dumps(transcript_payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    video_vertical_9x16 = generate_test_video(
        settings, dest_dir / "vertical_9x16.mp4",
        source="color=c=0x1e3a5f", width=360, height=640, duration_sec=1.0, tone_hz=None,
    )
    video_landscape_16x9 = generate_test_video(
        settings, dest_dir / "landscape_16x9.mp4",
        source="color=c=0x2c5f2d", width=640, height=360, duration_sec=1.0, tone_hz=None,
    )
    video_square_1x1 = generate_test_video(
        settings, dest_dir / "square_1x1.mp4",
        source="color=c=0x973d4c", width=360, height=360, duration_sec=1.0, tone_hz=None,
    )

    unicode_image = dest_dir / "cảnh_đẹp_Đà_Lạt_01.png"
    Image.new("RGB", (320, 180), (40, 130, 180)).save(unicode_image)
    unicode_video = generate_test_video(
        settings, dest_dir / "video_tiếng_Việt_đầu_tiên.mp4",
        source="testsrc2", width=320, height=180, duration_sec=1.0, tone_hz=440,
    )

    invalid_corrupt_mp4 = dest_dir / "corrupt_media.mp4"
    invalid_corrupt_mp4.write_bytes(b"NOT_A_VALID_MP4_CONTAINER_HEADER_0000")
    invalid_empty_mp4 = dest_dir / "empty_media.mp4"
    invalid_empty_mp4.write_bytes(b"")

    return CreatorFixturePack(
        root=dest_dir,
        clip_a=clip_a,
        clip_b=clip_b,
        frame_marker_video=frame_marker_video,
        audio_tone=audio_tone,
        audio_with_silence=audio_with_silence,
        caption_srt_vi=caption_srt_vi,
        caption_vtt_vi=caption_vtt_vi,
        transcript_json=transcript_json,
        video_vertical_9x16=video_vertical_9x16,
        video_landscape_16x9=video_landscape_16x9,
        video_square_1x1=video_square_1x1,
        unicode_image=unicode_image,
        unicode_video=unicode_video,
        invalid_corrupt_mp4=invalid_corrupt_mp4,
        invalid_empty_mp4=invalid_empty_mp4,
    )


def create_sample_creator_project(
    workspace_dir: Path,
    pack: CreatorFixturePack,
    *,
    profile: str = "youtube_landscape",
    name: str = "Creator Sample Project",
) -> dict[str, Any]:
    """Create a populated editable project using ``pack`` fixtures."""
    settings = Settings(
        data_dir=workspace_dir,
        allowed_roots=(workspace_dir.resolve(), pack.root.resolve()),
    )
    proj = create_project(settings, name, profile=profile, media_mode="copy")
    a_info = ingest_local(settings, proj.project_id, pack.clip_a)
    b_info = ingest_local(settings, proj.project_id, pack.clip_b)
    aud_info = ingest_local(settings, proj.project_id, pack.audio_tone)

    loaded = load_project(settings, proj.project_id)
    ops = [
        {"op": "insert_clip", "track_id": "V1", "asset_id": a_info["asset_id"], "duration_frames": 30},
        {"op": "insert_clip", "track_id": "V1", "asset_id": b_info["asset_id"], "duration_frames": 30},
        {"op": "insert_clip", "track_id": "A1", "asset_id": aud_info["asset_id"], "duration_frames": 60},
        {
            "op": "add_text",
            "track_id": "T1",
            "text": "Xin chào Đà Lạt",
            "start_frame": 0,
            "duration_frames": 45,
            "style_id": "caption.punchy_vi",
            "lang": "vi",
        },
    ]
    nxt, impact = apply_ops(loaded, ops)
    nxt.revision = loaded.revision + 1
    save_revision(settings, nxt)
    return {
        "settings": settings,
        "project_id": proj.project_id,
        "revision": nxt.revision,
        "asset_ids": [a_info["asset_id"], b_info["asset_id"], aud_info["asset_id"]],
        "impact": impact,
    }


def create_missing_asset_scenario(
    workspace_dir: Path,
    pack: CreatorFixturePack,
) -> dict[str, Any]:
    """Create a link-mode project whose linked source clip is removed from disk."""
    external_dir = workspace_dir / "external_footage"
    external_dir.mkdir(parents=True, exist_ok=True)
    linked_src = external_dir / "missing_later.mp4"
    linked_src.write_bytes(pack.clip_a.read_bytes())

    settings = Settings(
        data_dir=workspace_dir / "ws",
        allowed_roots=(
            (workspace_dir / "ws").resolve(),
            external_dir.resolve(),
            pack.root.resolve(),
        ),
    )
    proj = create_project(settings, "Missing Media Scenario", profile="youtube_landscape", media_mode="link")
    ingested = ingest_local(settings, proj.project_id, linked_src, mode="link")
    loaded = load_project(settings, proj.project_id)
    nxt, _ = apply_ops(
        loaded,
        [{"op": "insert_clip", "track_id": "V1", "asset_id": ingested["asset_id"], "duration_frames": 30}],
    )
    nxt.revision = loaded.revision + 1
    save_revision(settings, nxt)
    linked_src.unlink()
    return {
        "settings": settings,
        "project_id": proj.project_id,
        "revision": nxt.revision,
        "missing_asset_id": ingested["asset_id"],
        "removed_path": str(linked_src),
    }

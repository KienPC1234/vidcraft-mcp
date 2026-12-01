"""Subtitle sidecar + audio-only delivery.

SRT generation is pure (no ffmpeg). The single ffmpeg test renders a 1s sine
project to .m4a and checks its duration; run this file on its own.
"""
import inspect
import subprocess
from fractions import Fraction

import pytest

from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import Clip, Project, Timebase, Track
from vidcraft.render import audio_export, subtitles


def _text_project() -> Project:
    return Project(
        project_id="srt_demo",
        timebase=Timebase(fps_num=30, fps_den=1),
        tracks=[
            Track(id="T1", type="text", clips=[
                Clip(id="c1", asset_id="", track_id="T1", start_frame=0,
                     duration_frames=30,
                     text="Xin chào thế giới — đ ơ ư ă â ê ô"),
                Clip(id="c2", asset_id="", track_id="T1", start_frame=30,
                     duration_frames=45, text="Dòng một\nDòng hai"),
                Clip(id="c3", asset_id="", track_id="T1", start_frame=0,
                     duration_frames=30, text="hidden", enabled=False),
                Clip(id="c4", asset_id="", track_id="T1", start_frame=75,
                     duration_frames=15, text="A\x07B\n\nC"),
            ]),
        ],
    )


def test_srt_is_exact_unicode_and_skips_disabled():
    srt = subtitles.to_srt(_text_project(), 30)
    assert srt == (
        "1\n00:00:00,000 --> 00:00:01,000\n"
        "Xin chào thế giới — đ ơ ư ă â ê ô\n\n"
        "2\n00:00:01,000 --> 00:00:02,500\n"
        "Dòng một\nDòng hai\n\n"
        "3\n00:00:02,500 --> 00:00:03,000\n"
        "AB\nC\n"
    )
    assert "hidden" not in srt
    assert "\x07" not in srt


def test_srt_rational_timebase_rounds_once():
    p = Project(
        project_id="srt_ntsc",
        timebase=Timebase(fps_num=30000, fps_den=1001),
        tracks=[Track(id="T1", type="text", clips=[
            Clip(id="c1", asset_id="", track_id="T1", start_frame=0,
                 duration_frames=1001, text="NTSC"),
        ])],
    )
    srt = subtitles.to_srt(p, Fraction(30000, 1001))
    # 1001 frames at 30000/1001 fps = 33.40003s -> one round to 33400ms
    assert "00:00:00,000 --> 00:00:33,400" in srt


def test_srt_ordering_is_start_then_track_and_clip():
    p = Project(project_id="srt_order", tracks=[
        Track(id="T2", type="text", clips=[
            Clip(id="b", asset_id="", track_id="T2", start_frame=15,
                 duration_frames=15, text="T2 later start"),
        ]),
        Track(id="T1", type="text", clips=[
            Clip(id="z", asset_id="", track_id="T1", start_frame=0,
                 duration_frames=15, text="T1 clip z"),
            Clip(id="a", asset_id="", track_id="T1", start_frame=0,
                 duration_frames=15, text="T1 clip a"),
        ]),
    ])
    cues = subtitles.collect_cues(p, 30)
    assert [c["text"] for c in cues] == [
        "T1 clip a", "T1 clip z", "T2 later start"]


def test_write_srt_returns_path_and_utf8(tmp_path):
    target = tmp_path / "nested" / "captions.srt"
    got = subtitles.write_srt(_text_project(), 30, target)
    assert got == target and target.exists()
    assert "Xin chào" in target.read_text(encoding="utf-8")
    assert b"\r\n" not in target.read_bytes()


def test_audio_only_without_audio_raises_media(tmp_path):
    from vidcraft.settings import Settings

    p = Project(project_id="nada", tracks=[
        Track(id="V1", type="video", clips=[
            Clip(id="v1", asset_id="missing", track_id="V1",
                 start_frame=0, duration_frames=30),
        ]),
    ])
    with pytest.raises(DomainError) as exc:
        audio_export.render_audio_only(
            Settings(data_dir=tmp_path / "ws"), p, {}, tmp_path / "a.m4a")
    assert exc.value.payload["code"] == "MEDIA"


def test_render_export_defaults_are_false():
    import vidcraft.mcp.server as m

    sig = inspect.signature(m.render_export)
    assert sig.parameters["audio_only"].default is False
    assert sig.parameters["subtitles"].default is False


def test_audio_only_renders_one_second(tmp_path):
    from vidcraft.app.projects import create_project
    from vidcraft.app.service import asset_paths, ingest_local
    from vidcraft.settings import Settings
    from vidcraft.storage.store import load_project, save_revision
    from vidcraft.timeline.transaction import apply_ops

    s = Settings(data_dir=tmp_path / "ws")
    wav = tmp_path / "tone.wav"
    made = subprocess.run(
        [s.ffmpeg_bin, "-hide_banner", "-v", "error", "-f", "lavfi",
         "-i", "sine=frequency=440:duration=1", "-ar", "48000", "-ac", "1",
         str(wav)], capture_output=True, text=True, timeout=60, shell=False)
    assert made.returncode == 0, made.stderr[:300]

    p = create_project(s, "audio_only_test", "square_social")
    aid = ingest_local(s, p.project_id, wav)["asset_id"]
    p = load_project(s, p.project_id)
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "A1", "asset_id": aid,
         "duration_frames": 30},
    ])
    nxt.revision = p.revision + 1
    save_revision(s, nxt)

    out = s.project_dir(p.project_id) / "exports" / "bed.m4a"
    got = audio_export.render_audio_only(
        s, nxt, asset_paths(s, p.project_id), out, bitrate="128k", channels=2)
    assert got == out and out.exists() and out.stat().st_size > 0

    probe = subprocess.run(
        [s.ffprobe_bin, "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(out)],
        capture_output=True, text=True, timeout=60, shell=False)
    assert probe.returncode == 0, probe.stderr[:300]
    assert abs(float(probe.stdout.strip()) - 1.0) < 0.15

"""Temporary Windows joint-hang diagnostic v2 (delete after root cause fixed).

The raw audio filters all PASS on Windows; only the renderer's
concat-video + delayed-audio assembly hangs. This file replays the exact
assembly argv with ONE factor swapped per case (bounded 40s each) to find
the hanging interaction.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ffmpeg = shutil.which("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(
    not ffmpeg, reason="needs real ffmpeg")


def _settings(tmp_path):
    from vidcraft.settings import Settings

    return Settings(data_dir=tmp_path / "ws")


def _mkseg(out: Path, rate: int = 30, dur: float = 1.0) -> Path:
    r = subprocess.run(
        [ffmpeg, "-y", "-v", "error", "-f", "lavfi",
         "-i", f"testsrc=rate={rate}:size=160x120:duration={dur}",
         "-c:v", "libx264", "-preset", "ultrafast",
         "-pix_fmt", "yuv420p", str(out)],
        capture_output=True, text=True, timeout=60, shell=False)
    assert r.returncode == 0, r.stderr[-300:]
    return out


def _sine_wav(s, path, dur=1.0):
    r = subprocess.run(
        [s.ffmpeg_bin, "-hide_banner", "-v", "error",
         "-f", "lavfi", "-i", f"sine=frequency=440:duration={dur}",
         "-ar", "48000", "-ac", "1", str(path)],
        capture_output=True, text=True, timeout=60, shell=False)
    assert r.returncode == 0, r.stderr[:300]
    return path


def _probe(cmd, timeout=40):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=timeout, shell=False)
    except subprocess.TimeoutExpired:
        return ("HANG", "")
    if r.returncode != 0:
        return ("ERROR", (r.stderr or "")[-400:])
    return ("PASS", "")


@needs_ffmpeg
def test_joint_hang_bisect_v2(tmp_path):
    s = _settings(tmp_path)
    wav = _sine_wav(s, tmp_path / "s.wav", dur=1.0)
    seg0 = _mkseg(tmp_path / "seg0.mp4")
    seg1 = _mkseg(tmp_path / "seg1.mp4")
    lst = tmp_path / "concat.txt"
    lst.write_text("\n".join(f"file '{p.as_posix()}'" for p in (seg0, seg1)),
                   encoding="utf-8")
    afull = ("atempo=1.0,atrim=duration=1.0:start=0.0,asetpts=PTS-STARTPTS,"
             "volume=1.0,adelay=1000|1000,alimiter=limit=0.9,"
             "apad,atrim=duration=2.000,asetpts=PTS-STARTPTS")
    ano_lim = ("atempo=1.0,atrim=duration=1.0:start=0.0,asetpts=PTS-STARTPTS,"
               "volume=1.0,adelay=1000|1000,"
               "apad,atrim=duration=2.000,asetpts=PTS-STARTPTS")
    ano_pad = ("atempo=1.0,atrim=duration=1.0:start=0.0,asetpts=PTS-STARTPTS,"
               "volume=1.0,adelay=1000|1000,alimiter=limit=0.9")
    outflags = ["-map", "[s0]", "-map", "[s9]",
                "-acodec", "aac", "-ar", "48000", "-b:a", "192k",
                "-crf", "30", "-movflags", "+faststart",
                "-pix_fmt", "yuv420p", "-preset", "ultrafast",
                "-t", "2.000", "-vcodec", "libx264"]

    results = {}
    cases = {
        # A: exact renderer shape (concat video + full audio) -> expect HANG
        "A-concat-full": (
            [ffmpeg, "-y", "-v", "error", "-f", "concat", "-safe", "0",
             "-i", str(lst), "-i", str(wav),
             "-filter_complex",
             "[0:v]tpad=stop=-1:stop_duration=2.000:stop_mode=clone[s0];"
             "[1:a]" + afull + "[s9]",
             *outflags, str(tmp_path / "A.mp4")]),
        # B: same but lavfi color video -> expect PASS
        "B-color-full": (
            [ffmpeg, "-y", "-v", "error",
             "-f", "lavfi", "-i", "color=c=black:s=160x120:r=30:d=2",
             "-i", str(wav),
             "-filter_complex",
             "[0:v]tpad=stop=-1:stop_duration=2.000:stop_mode=clone[s0];"
             "[1:a]" + afull + "[s9]",
             *outflags, str(tmp_path / "B.mp4")]),
        # D: concat + audio without alimiter
        "D-concat-no-limiter": (
            [ffmpeg, "-y", "-v", "error", "-f", "concat", "-safe", "0",
             "-i", str(lst), "-i", str(wav),
             "-filter_complex",
             "[0:v]tpad=stop=-1:stop_duration=2.000:stop_mode=clone[s0];"
             "[1:a]" + ano_lim + "[s9]",
             *outflags, str(tmp_path / "D.mp4")]),
        # E: concat + audio without apad tail (output -t caps instead)
        "E-concat-no-apad": (
            [ffmpeg, "-y", "-v", "error", "-f", "concat", "-safe", "0",
             "-i", str(lst), "-i", str(wav),
             "-filter_complex",
             "[0:v]tpad=stop=-1:stop_duration=2.000:stop_mode=clone[s0];"
             "[1:a]" + ano_pad + "[s9]",
             *outflags, str(tmp_path / "E.mp4")]),
        # F: concat + full audio + genpts (candidate timestamp fix)
        "F-concat-genpts": (
            [ffmpeg, "-y", "-v", "error", "-fflags", "+genpts",
             "-f", "concat", "-safe", "0",
             "-i", str(lst), "-i", str(wav),
             "-filter_complex",
             "[0:v]tpad=stop=-1:stop_duration=2.000:stop_mode=clone[s0];"
             "[1:a]" + afull + "[s9]",
             *outflags, str(tmp_path / "F.mp4")]),
    }
    for name, cmd in cases.items():
        status, detail = _probe(cmd)
        results[name] = status
        print(f"joint-bisect {name}: {status} {detail[:200]}")
    bad = {k: v for k, v in results.items() if v != "PASS"}
    assert bad == {}, bad

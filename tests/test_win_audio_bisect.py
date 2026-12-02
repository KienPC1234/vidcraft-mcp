"""Temporary Windows audio-hang diagnostic (delete after root cause fixed).

Runs the suspect audio filters as raw ffmpeg commands with short timeouts
to find which one hangs on the Windows Chocolatey build. Each case is
bounded (25s); a hang is reported by name, never burns the suite.
"""
from __future__ import annotations

import shutil
import subprocess

import pytest

ffmpeg = shutil.which("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(
    not ffmpeg, reason="needs real ffmpeg")


def _sine_wav(s, path, dur=1.0):
    r = subprocess.run(
        [s.ffmpeg_bin, "-hide_banner", "-v", "error",
         "-f", "lavfi", "-i", f"sine=frequency=440:duration={dur}",
         "-ar", "48000", "-ac", "1", str(path)],
        capture_output=True, text=True, timeout=60, shell=False)
    assert r.returncode == 0, r.stderr[:300]
    return path


def _settings(tmp_path):
    from vidcraft.settings import Settings

    return Settings(data_dir=tmp_path / "ws")


def _probe(cmd, timeout=25):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=timeout, shell=False)
    except subprocess.TimeoutExpired:
        return ("HANG", "")
    if r.returncode != 0:
        return ("ERROR", (r.stderr or "")[-500:])
    return ("PASS", "")


@needs_ffmpeg
def test_audio_filter_bisect(tmp_path):
    s = _settings(tmp_path)
    wav = _sine_wav(s, tmp_path / "s.wav", dur=1.0)
    color = ["-f", "lavfi", "-i", "color=c=black:s=160x120:r=30:d=2"]
    cases = {
        # mono input + two-delay adelay (current production syntax)
        "adelay-bar": [ffmpeg, "-y", "-v", "error", "-i", str(wav),
                       "-af", "adelay=1000|1000",
                       "-c:a", "aac", str(tmp_path / "c1.m4a")],
        # channel-agnostic single delay (candidate fix syntax)
        "adelay-all": [ffmpeg, "-y", "-v", "error", "-i", str(wav),
                       "-af", "adelay=delays=1000:all=1",
                       "-c:a", "aac", str(tmp_path / "c2.m4a")],
        # + limiter (production order)
        "adelay-limiter": [ffmpeg, "-y", "-v", "error", "-i", str(wav),
                           "-af", "adelay=1000|1000,alimiter=limit=0.9",
                           "-c:a", "aac", str(tmp_path / "c3.m4a")],
        # + apad/atrim tail (production order, the suspect tail)
        "adelay-limiter-apad": [
            ffmpeg, "-y", "-v", "error", "-i", str(wav),
            "-af", "adelay=1000|1000,alimiter=limit=0.9,"
                   "apad,atrim=duration=2.000,asetpts=PTS-STARTPTS",
            "-c:a", "aac", str(tmp_path / "c4.m4a")],
        # all=1 variant of the full tail (candidate fixed chain)
        "all1-limiter-apad": [
            ffmpeg, "-y", "-v", "error", "-i", str(wav),
            "-af", "adelay=delays=1000:all=1,alimiter=limit=0.9,"
                   "apad,atrim=duration=2.000,asetpts=PTS-STARTPTS",
            "-c:a", "aac", str(tmp_path / "c5.m4a")],
        # joint video+audio graph shaped like the hanging assembly
        "joint-graph": [
            ffmpeg, "-y", "-v", "error", *color, "-i", str(wav),
            "-filter_complex",
            "[0:v]tpad=stop=-1:stop_duration=2.000:stop_mode=clone[s0];"
            "[1:a]atempo=1.0,atrim=duration=1.0:start=0.0,"
            "asetpts=PTS-STARTPTS,volume=1.0,adelay=1000|1000,"
            "alimiter=limit=0.9,apad,atrim=duration=2.000,"
            "asetpts=PTS-STARTPTS[s1]",
            "-map", "[s0]", "-map", "[s1]",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-t", "2.000", str(tmp_path / "c6.mp4")],
    }
    results = {}
    for name, cmd in cases.items():
        status, detail = _probe(cmd)
        results[name] = status
        print(f"audio-bisect {name}: {status} {detail[:200]}")
    bad = {k: v for k, v in results.items() if v != "PASS"}
    assert bad == {}, bad

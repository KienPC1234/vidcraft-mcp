"""Proxy/thumb/waveform. Offline, CPU-first, best-effort (never blocks ingest)."""
from __future__ import annotations

import subprocess
from pathlib import Path

from vidcraft.settings import Settings


def _run(cmd: list[str], timeout: int = 120) -> tuple[bool, str]:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, shell=False)
        return r.returncode == 0, (r.stderr or "")[:800]
    except Exception as e:  # noqa: BLE001 — best effort
        return False, str(e)[:800]


def make_thumb(s: Settings, src: Path, dst: Path) -> bool:
    dst.parent.mkdir(parents=True, exist_ok=True)
    ok, _ = _run([s.ffmpeg, "-y", "-v", "error", "-i", str(src), "-frames:v", "1", "-q:v", "4", str(dst)])
    return ok


def make_proxy(s: Settings, src: Path, dst: Path, height: int = 720) -> bool:
    dst.parent.mkdir(parents=True, exist_ok=True)
    from vidcraft.render.ffmpeg_backend import _aac_coder_args, _ffmpeg_major

    ok, _ = _run([
        s.ffmpeg, "-y", "-v", "error", "-i", str(src),
        "-vf", f"scale=-2:{height}", "-c:a", "aac",
        *_aac_coder_args(_ffmpeg_major(s)),
        "-movflags", "+faststart", str(dst),
    ], timeout=300)
    return ok


def make_waveform(s: Settings, src: Path, dst: Path) -> bool:
    dst.parent.mkdir(parents=True, exist_ok=True)
    ok, _ = _run([
        s.ffmpeg, "-y", "-v", "error", "-i", str(src),
        "-filter_complex", "showwavespic=s=800x200:colors=0x5aa9ff",
        "-frames:v", "1", str(dst),
    ])
    return ok

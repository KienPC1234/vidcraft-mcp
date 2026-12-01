"""Classical signal-based media scan: silence, black, frozen frames,
loudness, and beat grid.

No ML, no speech understanding — these are DSP detectors whose ranges become
edit SUGGESTIONS (dry-run first, user approves). v3.4 §13.3.
Parses ffmpeg filter logs (silencedetect, blackdetect, freezedetect).
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

from vidcraft.settings import Settings

_SIL_START = re.compile(r"silence_start:\s*([0-9.]+)")
_SIL_END = re.compile(r"silence_end:\s*([0-9.]+)\s*\|\s*silence_duration:\s*([0-9.]+)")
_BLACK = re.compile(
    r"black_start:\s*([0-9.]+).*?black_end:\s*([0-9.]+).*?black_duration:\s*([0-9.]+)")
_FREEZE = re.compile(
    r"freeze_start:\s*([0-9.]+).*?freeze_end:\s*([0-9.]+).*?freeze_duration:\s*([0-9.]+)")


def _filter_log(s: Settings, path: Path, filt: str, stream: str = "v",
                timeout: int = 120) -> str:
    """Run a single detector filter. Audio detectors (silencedetect) need
    -af; video detectors (blackdetect, freezedetect) need -vf. Mixing them
    up yields empty logs, never an error."""
    if stream == "a":
        cmd = [s.ffmpeg_bin, "-hide_banner", "-i", str(path),
               "-af", filt, "-vn", "-f", "null", "-"]
    else:
        cmd = [s.ffmpeg_bin, "-hide_banner", "-i", str(path),
               "-vf", filt, "-an", "-f", "null", "-"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, shell=False)
    except FileNotFoundError as e:
        raise RuntimeError("ffmpeg not found") from e
    return r.stderr or ""


def scan_silence(s: Settings, path: Path, threshold_db: float = -35.0,
                 min_sec: float = 0.4) -> list[dict]:
    """Return [{start, end, duration}] silence ranges. Suggest-only, never auto-cut."""
    log = _filter_log(s, path,
                      f"silencedetect=noise={threshold_db}dB:d={min_sec}", stream="a")
    ranges: list[dict] = []
    starts = [float(m.group(1)) for m in _SIL_START.finditer(log)]
    ends = [(float(m.group(1)), float(m.group(2))) for m in _SIL_END.finditer(log)]
    for i, st in enumerate(starts):
        if i < len(ends):
            en, dur = ends[i]
            ranges.append({"start": round(st, 3), "end": round(en, 3),
                           "duration": round(dur, 3)})
    return ranges


def scan_black(s: Settings, path: Path, min_sec: float = 0.5) -> list[dict]:
    log = _filter_log(s, path, f"blackdetect=d={min_sec}:pix_th=0.10")
    return [{"start": round(float(a), 3), "end": round(float(b), 3),
             "duration": round(float(c), 3)}
            for a, b, c in _BLACK.findall(log)]


def scan_freeze(s: Settings, path: Path, min_sec: float = 1.0) -> list[dict]:
    log = _filter_log(s, path, f"freezedetect=n=0.003:d={min_sec}")
    return [{"start": round(float(a), 3), "end": round(float(b), 3),
             "duration": round(float(c), 3)}
            for a, b, c in _FREEZE.findall(log)]


def scan_loudness(s: Settings, path: Path) -> dict:
    """Measured integrated loudness + true peak (single analysis pass).
    Numbers for QA and mix decisions, not a mastering certificate."""
    import json as _json

    log = _filter_log(s, path, "loudnorm=print_format=json", stream="a")
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", log, re.DOTALL)
    if not m:
        return {"integrated_lufs": None, "true_peak_dbtp": None, "lra": None,
                "note": "loudnorm produced no summary"}
    try:
        data = _json.loads(m.group(0))
    except Exception:  # noqa: BLE001
        return {"integrated_lufs": None, "true_peak_dbtp": None, "lra": None,
                "note": "loudnorm summary unparseable"}
    try:
        return {"integrated_lufs": round(float(data["input_i"]), 1),
                "true_peak_dbtp": round(float(data["input_tp"]), 1),
                "lra": round(float(data["input_lra"]), 1)}
    except (KeyError, TypeError, ValueError):
        return {"integrated_lufs": None, "true_peak_dbtp": None, "lra": None,
                "note": "loudnorm summary incomplete"}


def scan_media(s: Settings, path: Path, kinds: list[str],
               silence_db: float = -35.0) -> dict[str, Any]:
    out: dict[str, Any] = {"asset": str(path), "findings": {}}
    if "silence" in kinds:
        out["findings"]["silence"] = scan_silence(s, path, silence_db)
    if "black" in kinds:
        out["findings"]["black"] = scan_black(s, path)
    if "freeze" in kinds:
        out["findings"]["freeze"] = scan_freeze(s, path)
    if "loudness" in kinds:
        out["findings"]["loudness"] = scan_loudness(s, path)
    if "beats" in kinds:
        from vidcraft.media import audio_dsp as _dsp

        try:
            data, sr = _dsp.decode_mono(s, path, sr=48000)
            out["findings"]["beats"] = _dsp.beats(data, sr)
        except Exception as e:  # noqa: BLE001 — bounded DSP; report, don't crash scan
            out["findings"]["beats"] = {"bpm": 0.0, "beats": [],
                                        "note": f"beat scan failed: {e}"[:200]}
    return out

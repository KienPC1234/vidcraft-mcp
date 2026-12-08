"""Whisper.cpp engine for local STT (P3 extra, no new Python deps).

whisper.cpp ships CPU/CUDA/Metal/OpenCL/Vulkan-capable builds — pick the
release matching the machine's GPU. VIDCraft treats it like ffmpeg: a pinned
external binary invoked with a fixed argv (list-args, timeouts, truncated
stderr), never a shell, never a download. The model (.bin) and the binary
are user-provided; missing pieces yield NEEDS_BINARY / NEEDS_MODEL.
(whisper.cpp itself is MIT-licensed and runs as a separate process.)
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, cast

from vidcraft.settings import Settings

_CANDIDATE_BINS = ("whisper-cli", "whisper-cpp", "whisper", "main")
_TIMEOUT_BASE_SEC = 180


def _err(code: str, message: str, **kw):
    from vidcraft.domain.errors import err as _err

    raise _err(code, message, **kw)


def find_binary(explicit: str | None = None) -> str | None:
    """Locate the whisper.cpp CLI without raising. Windows trap: PATHEXT
    makes shutil.which("main") match main.CPL (a Control Panel applet, not
    an executable) — only real executable suffixes count."""
    cands: list[str] = []
    if explicit:
        cands.append(str(Path(str(explicit)).expanduser()))
    env = os.environ.get("WHISPER_CPP_BIN", "").strip()
    if env:
        cands.append(str(Path(env).expanduser()))
    cands.extend(_CANDIDATE_BINS)
    for name in cands:
        p = name if Path(name).is_absolute() or Path(name).parent != Path(".") else (shutil.which(name) or "")
        if not p:
            continue
        fp = Path(p)
        if not fp.exists() or not fp.is_file():
            continue
        if os.name == "nt" and fp.suffix.lower() not in (".exe", ".bat", ".cmd", ".com"):
            continue
        return str(fp)
    return None


def resolve_binary(explicit: str | None = None) -> str:
    """Locate the whisper.cpp CLI. Env WHISPER_CPP_BIN wins, then PATH names
    (newest first: whisper-cli). Raises NEEDS_BINARY with setup instructions."""
    found = find_binary(explicit)
    if found:
        return found
    if explicit:
        _err("NEEDS_BINARY", f"whisper.cpp binary not found: {explicit}",
             location={"binary": str(explicit)}, recoverable=True,
             suggestions=[{"hint": "set WHISPER_CPP_BIN to the real path"}])
    _err("NEEDS_BINARY", "No whisper.cpp binary found (tried WHISPER_CPP_BIN, "
                         + ", ".join(_CANDIDATE_BINS) + ")",
         location={}, recoverable=True,
         suggestions=[{"hint": "install a whisper.cpp release build matching the GPU "
                               "(CPU/Vulkan/CUDA variants exist), drop a whisper model "
                               ".bin next to it, set WHISPER_CPP_BIN, retry"}])
    raise AssertionError("unreachable")  # noqa: S101 — _err always raises


def build_argv(binary: str, model: str, wav: str, lang: str, out_prefix: str) -> list[str]:
    """Fixed argv (pure, unit-tested). Long-stable whisper.cpp flags only:
    -m model, -f audio, -l lang, -oj JSON, -of prefix, --no-prints."""
    return [binary, "-m", model, "-f", wav, "-l", lang or "auto",
            "-oj", "-of", out_prefix, "--no-prints"]


def _ts_to_ms(ts: str) -> int | None:
    """HH:MM:SS,mmm -> ms. whisper.cpp JSON timestamp fallback shape."""
    try:
        hms, ms = str(ts).split(",")
        h, m, s = hms.split(":")
        return (int(h) * 3600 + int(m) * 60 + int(s)) * 1000 + int(ms)
    except (ValueError, AttributeError):
        return None


def parse_output(doc: dict) -> list[dict]:
    """whisper.cpp -oj JSON -> cues. Accepts offset-ms and timestamp-string
    segment shapes; skips malformed segments instead of failing the batch."""
    cues: list[dict[str, Any]] = []
    segs = doc.get("transcription", []) if isinstance(doc, dict) else []
    if not isinstance(segs, list):
        return []
    for sg in segs:
        if not isinstance(sg, dict):
            continue
        off = sg.get("offsets", {}) or {}
        start = off.get("from", off.get("start"))
        end = off.get("to", off.get("end"))
        if start is None or end is None:
            ts = sg.get("timestamps", {}) or {}
            start = _ts_to_ms(ts.get("from", ""))
            end = _ts_to_ms(ts.get("to", ""))
        try:
            st, en = int(cast(Any, start)), int(cast(Any, end))
        except (TypeError, ValueError):
            continue
        txt = str(sg.get("text", "") or "").strip()
        if txt and en > st and st >= 0:
            cues.append({"start_ms": st, "end_ms": en, "text": txt})
    cues.sort(key=lambda c: c["start_ms"])
    return cues


def detect_backend(stderr: str) -> str:
    """Best-effort: whisper.cpp logs its ggml backend at startup
    ("using Vulkan", "using CUDA", ...). Absent on old builds -> unknown."""
    low = (stderr or "").lower()
    for name in ("vulkan", "cuda", "metal", "opencl", "sycl", "hip", "musa"):
        if name in low and "backend" in low:
            return name
    if "vulkan" in low:
        return "vulkan?"
    if "cuda" in low:
        return "cuda?"
    return "unknown"


def transcribe_wav(s: Settings, wav: str, model: str, language: str | None,
                   binary: str | None, duration_sec: float) -> dict:
    """Run the binary on a 16k mono wav, parse JSON cues."""
    bin_path = resolve_binary(binary)
    mp = Path(str(model)).expanduser()
    if not mp.exists():
        _err("NEEDS_MODEL", f"Whisper model file not found: {model} "
                             "(VIDCraft never downloads weights)",
             location={"model": str(model)}, recoverable=True,
             suggestions=[{"hint": "point WHISPER_MODEL (or model=) at a local "
                                   "whisper.cpp .bin (e.g. ggml-tiny.bin)"}])
    with tempfile.TemporaryDirectory(prefix="vidcraft_wcpp_") as td:
        prefix = str(Path(td) / "out")
        cmd = build_argv(bin_path, str(mp), wav, language or "auto", prefix)
        try:
            r = subprocess.run(cmd, capture_output=True, text=True,
                               timeout=max(_TIMEOUT_BASE_SEC, duration_sec * 4),
                               shell=False)
        except FileNotFoundError:
            _err("NEEDS_BINARY", f"whisper.cpp binary vanished: {bin_path}",
                 location={"binary": bin_path})
        if r.returncode != 0:
            raise RuntimeError(f"whisper.cpp failed: {(r.stderr or '')[-800:]}")
        jp = Path(prefix + ".json")
        if not jp.exists():
            raise RuntimeError("whisper.cpp produced no JSON "
                               f"(stdout: {(r.stdout or '')[-300:]})")
        try:
            doc = json.loads(jp.read_text(encoding="utf-8"))
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(f"whisper.cpp JSON unreadable: {e}") from e
        cues = parse_output(doc)
    result = doc.get("result") if isinstance(doc, dict) else None
    return {"cues": cues, "model": f"whisper.cpp:{mp.name}",
            "detected": result.get("language", "") if isinstance(result, dict) else "",
            "backend": detect_backend(r.stderr or "")}

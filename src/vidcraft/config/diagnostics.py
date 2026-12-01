"""System diagnostics: hardware, ffmpeg capabilities, storage, quick benchmark.

Best-effort everywhere, no new dependencies (no psutil). Used by the
Settings GUI diagnostics tab, settings_capabilities tool, and CLI doctor.
"""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from vidcraft.settings import Settings


def _run(cmd: list[str], timeout: int = 15) -> tuple[bool, str]:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, shell=False)
        return r.returncode == 0, (r.stdout or "")[:4000]
    except Exception as e:  # noqa: BLE001
        return False, str(e)[:300]


def _usable(s: Settings, encoder: str) -> bool:
    """Runtime probe: encode one 256x256 frame. Compile-time presence alone
    lies on machines without the GPU/driver, and an honest capability report
    must not send a render down a path that fails after the whole decode."""
    ok, _ = _run([s.ffmpeg_bin, "-hide_banner", "-v", "error", "-f", "lavfi",
                  "-i", "color=c=black:s=256x256:r=1:d=1", "-frames:v", "1",
                  "-c:v", encoder, "-f", "null", "-"], timeout=20)
    return ok


def ffmpeg_caps(s: Settings) -> dict[str, Any]:
    ok, ver = _run([s.ffmpeg_bin, "-hide_banner", "-version"])
    first_line = (ver.splitlines() or ["unknown"])[0][:160]

    def _has(what: str, args: list[str]) -> bool:
        good, out = _run([s.ffmpeg_bin, "-hide_banner", *args])
        return good and what in out

    # NOTE: never parse the truncated full -filters/-encoders dump; probe each item.
    # NOTE: `-h filter=X` exits 0 even for unknown filters ("Unknown filter
    # 'x'."), so presence requires the AVOptions block, never a name match.
    def _has_filter(args: list[str]) -> bool:
        good, out = _run([s.ffmpeg_bin, "-hide_banner", *args])
        return good and "AVOptions" in out

    enc = {
        "libx264": _has("libx264", ["-hide_banner", "-h", "encoder=libx264"]),
        "libx265": _has("libx265", ["-hide_banner", "-h", "encoder=libx265"]),
        "aac": _has("AAC", ["-hide_banner", "-h", "encoder=aac"]),
        "prores": _has("prores_ks", ["-hide_banner", "-h", "encoder=prores_ks"]),
        "svtav1": _has("libsvtav1", ["-hide_banner", "-h", "encoder=libsvtav1"]),
        "libaom_av1": _has("libaom-av1", ["-hide_banner", "-h", "encoder=libaom-av1"]),
        # Hardware slots report RUNTIME usability, not just compile-time
        # presence: an encoder built into ffmpeg but missing a GPU/driver must
        # never be advertised (the render would fail after the whole decode).
        "nvenc_h264": _usable(s, "h264_nvenc"),
        "nvenc_hevc": _usable(s, "hevc_nvenc"),
        "qsv_h264": _usable(s, "h264_qsv"),
        "qsv_hevc": _usable(s, "hevc_qsv"),
    }
    return {
        "available": ok,
        "version": first_line,
        "libass": _has_filter(["-hide_banner", "-h", "filter=ass"]),
        "xfade": _has_filter(["-hide_banner", "-h", "filter=xfade"]),
        "tonemap": _has_filter(["-hide_banner", "-h", "filter=tonemap"]),
        "zscale": _has_filter(["-hide_banner", "-h", "filter=zscale"]),
        "frei0r": _has_filter(["-hide_banner", "-h", "filter=frei0r"]),
        "ocio": _has_filter(["-hide_banner", "-h", "filter=ocio"]),
        "aecho": _has_filter(["-hide_banner", "-h", "filter=aecho"]),
        "areverb": _has_filter(["-hide_banner", "-h", "filter=areverb"]),
        "adelay": _has_filter(["-hide_banner", "-h", "filter=adelay"]),
        "encoders": enc,
    }


def hardware() -> dict[str, Any]:
    gpu: dict[str, Any] = {"hint": "none_detected"}
    ok, out = _run(["nvidia-smi", "--query-gpu=name,memory.total",
                    "--format=csv,noheader"], timeout=10)
    if ok and out.strip():
        gpu = {"hint": "nvidia", "gpus": [line.strip() for line in out.strip().splitlines()][:4]}
    return {
        "os": f"{platform.system()} {platform.release()}",
        "arch": platform.machine(),
        "python": sys.version.split()[0],
        "cpu_count": os.cpu_count() or 0,
        "gpu": gpu,
    }


def storage(s: Settings) -> dict[str, Any]:
    info: dict[str, Any] = {}
    for label, path in (("workspace", s.data_dir), ("cache", s.shared_cache_dir)):
        try:
            usage = shutil.disk_usage(path if path.exists() else path.parent)
            info[label] = {"path": str(path),
                           "free_gb": round(usage.free / 1e9, 1),
                           "total_gb": round(usage.total / 1e9, 1)}
        except Exception:  # noqa: BLE001
            info[label] = {"path": str(path), "free_gb": -1, "total_gb": -1}
    info["cache_size_mb"] = _dir_size_mb(s.shared_cache_dir)
    return info


def _dir_size_mb(path: Path, cap_files: int = 5000) -> float:
    total = 0
    n = 0
    if not path.exists():
        return 0.0
    for p in path.rglob("*"):
        if n >= cap_files:
            break
        if p.is_file():
            try:
                total += p.stat().st_size
                n += 1
            except OSError:
                continue
    return round(total / 1e6, 1)


def quick_bench(s: Settings) -> dict[str, Any]:
    """~1s 1080x1920 encode. Measures pipeline throughput, not a universal SLA."""
    import tempfile

    t0 = time.monotonic()
    with tempfile.TemporaryDirectory() as tmp:
        out = str(Path(tmp) / "bench.mp4")
        ok, err = _run([
            s.ffmpeg_bin, "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=c=0x5aa9ff:s=1080x1920:r=30:d=1",
            "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", out,
        ], timeout=60)
    dt = time.monotonic() - t0
    return {"ok": ok, "seconds": round(dt, 2), "detail": "" if ok else err[:200]}


def _soname_present(name: str) -> bool:
    """Cheap read-only check for a shared library by SONAME (no dlopen).

    ctranslate2 is built against a specific CUDA major (libcublas.so.12 in
    4.9), so a machine with only CUDA 13 sees the GPU but cannot run STT on
    it. Checking the soname keeps `settings_capabilities` honest without
    importing torch or initializing a model.
    """
    import ctypes.util
    import glob
    import os
    import sysconfig

    short = name[3:].split(".so", 1)[0] if name.startswith("lib") else name
    try:
        found = ctypes.util.find_library(short) or ""
        if name in found:  # must be the SAME major, not just any libcublas
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        roots = {sysconfig.get_paths().get("purelib", ""),
                 sysconfig.get_paths().get("platlib", "")}
        for root in roots:
            if root and glob.glob(os.path.join(root, "nvidia", "*", "lib", name + "*")):
                return True
    except Exception:  # noqa: BLE001
        pass
    for d in ("/usr/lib", "/usr/lib/x86_64-linux-gnu", "/usr/local/lib",
              "/usr/local/cuda/lib64",
              "/usr/local/cuda/targets/x86_64-linux/lib"):
        try:
            if glob.glob(os.path.join(d, name + "*")):
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _torch_cuda() -> str:
    """yes|no|unknown for torch's CUDA (CLIP path). Imports torch when present."""
    try:
        import torch

        return "yes" if torch.cuda.is_available() else "no"
    except Exception:  # noqa: BLE001 — absent/broken torch means unknown
        return "unknown"


def ai_backends() -> dict[str, Any]:
    """Optional-AI readiness without importing heavy deps.

    Presence only (importlib), except ctranslate2's CUDA count (light import,
    ships with the stt extra). No torch import here: if torch is present but
    ctranslate2 is not, CUDA stays "unknown" rather than paying an import.
    Vulkan is not an inference EP for these stacks (ORT offers CUDA/DirectML/
    CPU); the honest GPU story is: CUDA where present, CPU int8 otherwise.
    """
    import importlib.util as _ilu

    def present(mod: str) -> bool:
        try:
            return _ilu.find_spec(mod) is not None
        except Exception:  # noqa: BLE001
            return False

    cuda: str = "unknown"
    try:
        if present("ctranslate2"):
            import ctranslate2

            cuda = "yes" if int(ctranslate2.get_cuda_device_count() or 0) > 0 else "no"
    except Exception:  # noqa: BLE001
        cuda = "unknown"
    try:
        from vidcraft.media import stt_cpp as _cpp

        whisper_cpp = _cpp.find_binary() is not None
    except Exception:  # noqa: BLE001
        whisper_cpp = False
    has_torch = present("torch")
    # ctranslate2 4.9 is built for CUDA 12 (libcublas.so.12); a CUDA-13 host
    # sees the device but cannot encode. Report the usable path, not the wish.
    stt_cuda = ("yes" if cuda == "yes" and _soname_present("libcublas.so.12")
                else "no" if cuda in ("yes", "no") else "unknown")
    return {
        "faster_whisper": present("faster_whisper"),
        "open_clip": present("open_clip"),
        "torch": has_torch,
        "onnxruntime": present("onnxruntime"),
        "whisper_cpp": whisper_cpp,
        "cuda": cuda,
        "stt_cuda": stt_cuda,
        "clip_cuda": _torch_cuda() if has_torch else "unknown",
        "note": "CPU-first: STT runs int8 on any CPU, CLIP runs on torch CPU; "
                "CUDA float16 is used only when detected. `cuda` is the raw "
                "ctranslate2 device count; `stt_cuda` is whether its required "
                "cuBLAS major is loadable; `clip_cuda` is torch's. No Vulkan "
                "inference path exists for these stacks; whisper.cpp release "
                "builds cover Vulkan/CUDA GPUs.",
    }


def collect(s: Settings, bench: bool = False) -> dict[str, Any]:
    out = {"hardware": hardware(), "ffmpeg": ffmpeg_caps(s), "storage": storage(s),
           "ai": ai_backends()}
    if bench:
        out["bench_1080x1920_1s"] = quick_bench(s)
    return out

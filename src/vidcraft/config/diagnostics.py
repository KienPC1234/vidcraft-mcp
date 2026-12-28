"""System diagnostics: hardware, ffmpeg capabilities, storage, quick benchmark.

Best-effort everywhere, no new dependencies (no psutil). Used by the
Settings GUI diagnostics tab, settings_capabilities tool, and CLI doctor.
"""
from __future__ import annotations

import importlib.util as _ilu
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from vidcraft.settings import Settings

STATUS_READY = "READY"
STATUS_OPTIONAL_MISSING = "OPTIONAL_MISSING"
STATUS_REQUIRED_MISSING = "REQUIRED_MISSING"
STATUS_MISCONFIGURED = "MISCONFIGURED"
STATUS_UNSUPPORTED = "UNSUPPORTED"
STATUS_UNVERIFIED = "UNVERIFIED"
STATUS_ERROR = "ERROR"


def _resolve_executable(binary: str) -> str | None:
    """Resolve an executable path or command name without invoking a shell."""
    raw = str(binary or "").strip()
    if not raw or "\x00" in raw:
        return None
    candidate = Path(raw).expanduser()
    if candidate.is_file():
        return str(candidate)
    if candidate.parent != Path("."):
        return None
    return shutil.which(raw)


def _run(cmd: list[str], timeout: int = 15) -> tuple[bool, str]:
    if not cmd or not cmd[0]:
        return False, "empty command"
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, shell=False)
        return r.returncode == 0, (r.stdout or "")[:4000]
    except subprocess.TimeoutExpired:
        return False, f"timeout after {timeout}s"
    except Exception as e:  # noqa: BLE001
        return False, str(e)[:300]


def _usable(s: Settings, encoder: str) -> bool:
    """Runtime probe: encode one 256x256 frame. Compile-time presence alone
    lies on machines without the GPU/driver, and an honest capability report
    must not send a render down a path that fails after the whole decode."""
    exe = _resolve_executable(s.ffmpeg_bin)
    if not exe:
        return False
    ok, _ = _run([exe, "-hide_banner", "-v", "error", "-f", "lavfi",
                  "-i", "color=c=black:s=256x256:r=1:d=1", "-frames:v", "1",
                  "-c:v", encoder, "-f", "null", "-"], timeout=10)
    return ok


def ffmpeg_caps(s: Settings) -> dict[str, Any]:
    exe = _resolve_executable(s.ffmpeg_bin)
    if not exe:
        return {
            "available": False,
            "executable": None,
            "version": "missing",
            "libass": False,
            "xfade": False,
            "tonemap": False,
            "zscale": False,
            "frei0r": False,
            "ocio": False,
            "aecho": False,
            "areverb": False,
            "adelay": False,
            "encoders": {
                "libx264": False,
                "libx265": False,
                "aac": False,
                "prores": False,
                "svtav1": False,
                "libaom_av1": False,
                "nvenc_h264": False,
                "nvenc_hevc": False,
                "qsv_h264": False,
                "qsv_hevc": False,
            },
        }
    ok, ver = _run([exe, "-hide_banner", "-version"], timeout=10)
    first_line = (ver.splitlines() or ["unknown"])[0][:160] if ok else "error"
    if not ok:
        return {
            "available": False,
            "executable": exe,
            "version": first_line,
            "error": ver[:200],
            "libass": False,
            "xfade": False,
            "tonemap": False,
            "zscale": False,
            "frei0r": False,
            "ocio": False,
            "aecho": False,
            "areverb": False,
            "adelay": False,
            "encoders": {
                "libx264": False,
                "libx265": False,
                "aac": False,
                "prores": False,
                "svtav1": False,
                "libaom_av1": False,
                "nvenc_h264": False,
                "nvenc_hevc": False,
                "qsv_h264": False,
                "qsv_hevc": False,
            },
        }

    def _has(what: str, args: list[str]) -> bool:
        good, out = _run([exe, "-hide_banner", *args], timeout=10)
        return good and what in out

    # NOTE: never parse the truncated full -filters/-encoders dump; probe each item.
    # NOTE: `-h filter=X` exits 0 even for unknown filters ("Unknown filter
    # 'x'."), so presence requires the AVOptions block, never a name match.
    def _has_filter(args: list[str]) -> bool:
        good, out = _run([exe, "-hide_banner", *args], timeout=10)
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
        "executable": exe,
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


def ffprobe_caps(s: Settings) -> dict[str, Any]:
    """Read-only probe for ffprobe availability and version."""
    exe = _resolve_executable(s.ffprobe_bin)
    if not exe:
        return {"available": False, "executable": None, "version": "missing", "error": ""}
    ok, ver = _run([exe, "-hide_banner", "-version"], timeout=10)
    first_line = (ver.splitlines() or ["unknown"])[0][:160] if ok else "error"
    return {
        "available": ok,
        "executable": exe,
        "version": first_line,
        "error": "" if ok else ver[:200],
    }


def _physical_cpu_count() -> int | None:
    if sys.platform.startswith("linux"):
        try:
            pairs: set[tuple[str, str]] = set()
            phys = ""
            core = ""
            for line in Path("/proc/cpuinfo").read_text(encoding="ascii", errors="ignore").splitlines():
                if not line.strip():
                    if phys or core:
                        pairs.add((phys, core))
                    phys = ""
                    core = ""
                elif ":" in line:
                    k, v = (part.strip() for part in line.split(":", 1))
                    if k == "physical id":
                        phys = v
                    elif k == "core id":
                        core = v
            if phys or core:
                pairs.add((phys, core))
            if pairs:
                return len(pairs)
        except OSError:
            return None
    return None


def _ram_gb() -> tuple[float | None, float | None]:
    if sys.platform.startswith("linux"):
        try:
            vals: dict[str, int] = {}
            for line in Path("/proc/meminfo").read_text(encoding="ascii", errors="ignore").splitlines():
                if ":" in line:
                    k, rest = line.split(":", 1)
                    nums = rest.strip().split()
                    if nums and nums[0].isdigit():
                        vals[k] = int(nums[0])
            total_kb = vals.get("MemTotal")
            avail_kb = vals.get("MemAvailable", vals.get("MemFree"))
            total = round(total_kb / (1024.0 * 1024.0), 1) if total_kb else None
            avail = round(avail_kb / (1024.0 * 1024.0), 1) if avail_kb else None
            return total, avail
        except OSError:
            return None, None
    if sys.platform == "win32":
        try:
            import ctypes

            class _MemStat(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MemStat()
            stat.dwLength = ctypes.sizeof(_MemStat)
            windll = getattr(ctypes, "windll", None)
            if windll is not None and windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return (
                    round(stat.ullTotalPhys / (1024.0 ** 3), 1),
                    round(stat.ullAvailPhys / (1024.0 ** 3), 1),
                )
        except Exception:  # noqa: BLE001
            return None, None
    return None, None


def _parse_vram_mb(gpu_lines: list[str]) -> int | None:
    best: int | None = None
    for line in gpu_lines:
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 2:
            continue
        tokens = parts[-1].split()
        if not tokens:
            continue
        try:
            val = int(float(tokens[0]))
        except ValueError:
            continue
        unit = tokens[1].lower() if len(tokens) > 1 else "mib"
        mb = val * 1024 if unit.startswith("g") else val
        if best is None or mb > best:
            best = mb
    return best


def hardware() -> dict[str, Any]:
    gpu: dict[str, Any] = {
        "hint": "none_detected",
        "vendor": "unknown",
        "hardware_present": False,
        "driver_present": False,
        "gpus": [],
        "vram_total_mb": None,
    }
    nvidia_smi = _resolve_executable("nvidia-smi")
    if nvidia_smi:
        ok, out = _run([nvidia_smi, "--query-gpu=name,memory.total",
                        "--format=csv,noheader"], timeout=3)
        if ok and out.strip():
            lines = [line.strip() for line in out.strip().splitlines()][:4]
            gpu = {
                "hint": "nvidia",
                "vendor": "nvidia",
                "hardware_present": True,
                "driver_present": True,
                "gpus": lines,
                "vram_total_mb": _parse_vram_mb(lines),
            }
    logical = os.cpu_count() or 0
    total_ram_gb, avail_ram_gb = _ram_gb()
    return {
        "os": f"{platform.system()} {platform.release()}",
        "platform": sys.platform,
        "arch": platform.machine(),
        "python": sys.version.split()[0],
        "cpu_count": logical,
        "logical_cpus": logical,
        "physical_cpus": _physical_cpu_count(),
        "total_ram_gb": total_ram_gb,
        "available_ram_gb": avail_ram_gb,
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


def _norm_platform(platform_override: str | None = None) -> str:
    val = (platform_override or sys.platform).lower()
    if val.startswith("win"):
        return "win32"
    if val.startswith("darwin") or "mac" in val:
        return "darwin"
    return "linux"


def _os_ffmpeg_hint(plat: str) -> str:
    if plat == "win32":
        return (
            "Install a full FFmpeg build with libass (for example `choco install ffmpeg` "
            "or a BtbN/Gyan full release), add its `bin` folder to PATH, or set VIDCRAFT_FFMPEG."
        )
    if plat == "darwin":
        return "Install FFmpeg with Homebrew (`brew install ffmpeg`) or set VIDCRAFT_FFMPEG."
    return "Install FFmpeg with your package manager (for example `sudo apt install ffmpeg`) or set VIDCRAFT_FFMPEG."


def _os_libass_hint(plat: str) -> str:
    if plat == "win32":
        return "Install a full Windows FFmpeg build compiled with `--enable-libass` (e.g. Gyan or BtbN full build)."
    if plat == "darwin":
        return "Install FFmpeg with libass support (`brew install ffmpeg` or `homebrew-ffmpeg/ffmpeg/ffmpeg --with-libass`)."
    return "Install an FFmpeg package built with `--enable-libass` (standard Ubuntu/Debian `ffmpeg` includes libass)."


def font_caps(s: Settings) -> dict[str, Any]:
    """Read-only inspection of configured fonts and Vietnamese glyph availability."""
    from vidcraft.platforms import system_font_dirs

    fc_list = _resolve_executable("fc-list")
    configured = list(s.caption_fonts)
    dirs_existing = [str(d) for d in system_font_dirs() if d.is_dir()]
    if not fc_list:
        from vidcraft.render.design_tokens import native_system_font_families

        native = native_system_font_families()
        if not native:
            return {
                "fc_list_available": False,
                "configured": configured,
                "resolved_configured": [],
                "vietnamese_fonts": [],
                "vietnamese_count": 0,
                "system_font_dirs_present": dirs_existing,
                "status": STATUS_UNVERIFIED,
            }
        resolved_configured = [c for c in configured if c.casefold() in native]
        return {
            "fc_list_available": False,
            "configured": configured,
            "resolved_configured": resolved_configured,
            "vietnamese_fonts": [],
            "vietnamese_count": 0,
            "system_font_dirs_present": dirs_existing,
            "verification_method": "native-font-scan",
            "status": STATUS_READY if resolved_configured else STATUS_OPTIONAL_MISSING,
        }

    ok_all, out_all = _run([fc_list, ":family", "family"], timeout=5)
    families: set[str] = set()
    if ok_all:
        for line in out_all.splitlines():
            for part in line.split(","):
                name = part.strip()
                if name:
                    families.add(name)
    lower_map = {f.lower(): f for f in families}
    resolved_configured = [lower_map[c.lower()] for c in configured if c.lower() in lower_map]

    ok_vi, out_vi = _run([fc_list, ":lang=vi", "family"], timeout=5)
    vi_families: list[str] = []
    seen_vi: set[str] = set()
    if ok_vi:
        for line in out_vi.splitlines():
            for part in line.split(","):
                name = part.strip()
                if name and name not in seen_vi:
                    seen_vi.add(name)
                    vi_families.append(name)

    status = STATUS_READY if (resolved_configured or vi_families) else STATUS_OPTIONAL_MISSING
    return {
        "fc_list_available": True,
        "configured": configured,
        "resolved_configured": resolved_configured,
        "vietnamese_fonts": sorted(vi_families)[:12],
        "vietnamese_count": len(vi_families),
        "system_font_dirs_present": [str(d) for d in system_font_dirs() if d.is_dir()],
        "status": status,
    }


def _nearest_existing_parent(path: Path) -> Path | None:
    cur = path
    while True:
        if cur.exists():
            return cur
        if cur.parent == cur:
            return None
        cur = cur.parent


def _probe_dir_writable(path: Path, *, allow_create: bool) -> tuple[bool, bool, str]:
    """Return (writable, created_anything, error_message)."""
    raw = str(path)
    if "\x00" in raw:
        return False, False, "Path contains invalid null character"
    if path.exists():
        if not path.is_dir():
            return False, False, f"Path exists and is not a directory: {path}"
        if allow_create:
            probe = path / f".vidcraft_write_probe_{os.getpid()}"
            try:
                probe.write_text("ok", encoding="utf-8")
                probe.unlink(missing_ok=True)
                return True, False, ""
            except OSError as exc:
                return False, False, str(exc)
        writable = os.access(path, os.W_OK | os.X_OK)
        return writable, False, "" if writable else f"Directory is not writable: {path}"

    parent = _nearest_existing_parent(path)
    if parent is None:
        return False, False, f"No existing parent directory for: {path}"
    if not parent.is_dir():
        return False, False, f"Ancestor path is not a directory: {parent}"
    if allow_create:
        try:
            path.mkdir(parents=True, exist_ok=True)
            probe = path / f".vidcraft_write_probe_{os.getpid()}"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return True, True, ""
        except OSError as exc:
            return False, False, str(exc)
    writable = os.access(parent, os.W_OK | os.X_OK)
    return writable, False, "" if writable else f"Parent directory is not writable: {parent}"


def workspace_caps(s: Settings, *, check_write: bool = False) -> dict[str, Any]:
    """Inspect workspace, project registry, and temp directory without side effects unless check_write=True."""
    ws = s.data_dir
    ws_writable, _, ws_err = _probe_dir_writable(ws, allow_create=check_write)
    ws_exists = ws.exists()
    ws_is_dir = ws.is_dir()

    project_count: int | None = None
    registry_error = ""
    if ws_exists and ws_is_dir:
        try:
            from vidcraft.storage import registry as _reg

            project_count = len(_reg.list_all(s))
        except Exception as exc:  # noqa: BLE001
            registry_error = str(exc)[:200]

    free_gb = -1.0
    total_gb = -1.0
    disk_target = ws if ws_exists else _nearest_existing_parent(ws)
    if disk_target is not None:
        try:
            usage = shutil.disk_usage(disk_target)
            free_gb = round(usage.free / 1e9, 1)
            total_gb = round(usage.total / 1e9, 1)
        except OSError:
            pass

    tmp_path = Path(tempfile.gettempdir())
    tmp_writable, _, tmp_err = _probe_dir_writable(tmp_path, allow_create=False)

    ws_str = str(ws)
    has_non_ascii = any(ord(ch) > 127 for ch in ws_str)
    has_spaces = " " in ws_str

    if ws_err and "not a directory" in ws_err:
        ws_status = STATUS_MISCONFIGURED
    elif not ws_writable:
        ws_status = STATUS_ERROR if ws_err else STATUS_MISCONFIGURED
    else:
        ws_status = STATUS_READY

    return {
        "path": ws_str,
        "exists": ws_exists,
        "is_dir": ws_is_dir,
        "writable": ws_writable,
        "error": ws_err,
        "status": ws_status,
        "free_gb": free_gb,
        "total_gb": total_gb,
        "project_count": project_count,
        "registry_error": registry_error,
        "has_unicode": has_non_ascii,
        "has_spaces": has_spaces,
        "temp_dir": str(tmp_path),
        "temp_writable": tmp_writable,
        "temp_error": tmp_err,
    }


def python_extras_caps() -> dict[str, Any]:
    """Read-only importlib inspection for declared optional extras."""
    def _present(mod: str) -> bool:
        try:
            return _ilu.find_spec(mod) is not None
        except (ImportError, ValueError, OSError):
            return False

    return {
        "settings": {"installed": _present("keyring"), "extra": "settings"},
        "gui": {"installed": _present("dearpygui"), "extra": "gui"},
        "image_large": {"installed": _present("pyvips"), "extra": "image-large"},
        "codevideo_render": {"installed": _present("playwright"), "extra": "codevideo-render"},
        "audio_ai": {"installed": _present("onnxruntime"), "extra": "audio-ai"},
        "stt": {
            "installed": _present("faster_whisper") and _present("huggingface_hub"),
            "extra": "stt",
        },
        "text_ai": {
            "installed": _present("onnxruntime") and _present("tokenizers") and _present("huggingface_hub"),
            "extra": "text-ai",
        },
        "vision": {"installed": _present("open_clip") and _present("torch"), "extra": "vision"},
        "interop": {"installed": _present("opentimelineio"), "extra": "interop"},
    }


def _issue(
    *,
    code: str,
    severity: str,
    status: str,
    component: str,
    message: str,
    affected_features: list[str],
    recommended_action: str,
    verification_method: str,
    available_alternative: str = "",
) -> dict[str, Any]:
    return {
        "code": code,
        "severity": severity,
        "status": status,
        "component": component,
        "message": message,
        "affected_features": affected_features,
        "available_alternative": available_alternative,
        "recommended_action": recommended_action,
        "verification_method": verification_method,
    }


def inspect_environment(
    s: Settings,
    *,
    create_workspace_probe: bool = False,
    platform_override: str | None = None,
    include_codevideo: bool = True,
) -> dict[str, Any]:
    """Single source of truth for CLI doctor, MCP capabilities, and setup inspection."""
    plat = _norm_platform(platform_override)
    hw = hardware()
    ff = ffmpeg_caps(s)
    fp = ffprobe_caps(s)
    ws = workspace_caps(s, check_write=create_workspace_probe)
    st = storage(s)
    ai = ai_backends()
    fonts = font_caps(s)
    extras = python_extras_caps()

    models_status: dict[str, Any] = {}
    try:
        from vidcraft.media import fetch as _fetch

        models_status = _fetch.status()
    except Exception:  # noqa: BLE001
        models_status = {"stt_cached": [], "clip_cached": [], "detect_cached": [], "text_models": []}

    cv_probe: dict[str, Any] = {}
    remotion_probe: dict[str, Any] = {}
    if include_codevideo:
        try:
            from vidcraft.codevideo.runtime import probe_codevideo

            cv_probe = probe_codevideo()
        except Exception:  # noqa: BLE001
            cv_probe = {}
        try:
            from vidcraft.remotion.probe import probe_remotion

            remotion_probe = probe_remotion()
        except Exception:  # noqa: BLE001
            remotion_probe = {}

    sandbox_probe: dict[str, Any] = {}
    try:
        from vidcraft.render.browser_executor import (
            SandboxProfile,
            resolve_sandbox_uid,
            sandbox_status,
        )

        sb = sandbox_status(SandboxProfile())
        sandbox_probe = {
            "available": bool(sb.get("available")),
            "helper": sb.get("helper"),
            "uid": resolve_sandbox_uid(),
            "limits": sb.get("limits"),
        }
    except Exception:  # noqa: BLE001
        sandbox_probe = {"available": False, "helper": None, "uid": None, "limits": None}

    issues: list[dict[str, Any]] = []
    components: dict[str, dict[str, Any]] = {}

    py_ok = sys.version_info >= (3, 11)
    components["python"] = {"status": STATUS_READY if py_ok else STATUS_UNSUPPORTED, "version": hw["python"]}

    if not ff["available"]:
        components["ffmpeg"] = {"status": STATUS_REQUIRED_MISSING, "version": ff["version"]}
        issues.append(_issue(
            code="FFMPEG_MISSING",
            severity="error",
            status=STATUS_REQUIRED_MISSING,
            component="ffmpeg",
            message=f"FFmpeg executable `{s.ffmpeg_bin}` was not found or failed to run.",
            affected_features=["Video rendering", "Audio mixing", "Frame extraction", "Offline demo"],
            recommended_action=_os_ffmpeg_hint(plat),
            verification_method="uv run vidcraft doctor",
        ))
    else:
        components["ffmpeg"] = {"status": STATUS_READY, "version": ff["version"], "executable": ff.get("executable")}

    if not fp["available"]:
        components["ffprobe"] = {"status": STATUS_REQUIRED_MISSING, "version": fp["version"]}
        issues.append(_issue(
            code="FFPROBE_MISSING",
            severity="error",
            status=STATUS_REQUIRED_MISSING,
            component="ffprobe",
            message=f"FFprobe executable `{s.ffprobe_bin}` was not found or failed to run.",
            affected_features=["Media ingest verification", "Stream probing", "Export verification"],
            recommended_action=_os_ffmpeg_hint(plat).replace("VIDCRAFT_FFMPEG", "VIDCRAFT_FFPROBE"),
            verification_method="uv run vidcraft doctor",
        ))
    else:
        components["ffprobe"] = {"status": STATUS_READY, "version": fp["version"], "executable": fp.get("executable")}

    if ff["available"] and not (ff["encoders"].get("libx264") and ff["encoders"].get("aac")):
        components["encoders"] = {"status": STATUS_REQUIRED_MISSING, "encoders": ff["encoders"]}
        issues.append(_issue(
            code="CORE_CODEC_MISSING",
            severity="error",
            status=STATUS_REQUIRED_MISSING,
            component="encoders",
            message="FFmpeg is missing core `libx264` or `aac` encoders.",
            affected_features=["Standard MP4 video/audio export"],
            recommended_action=_os_ffmpeg_hint(plat),
            verification_method="uv run vidcraft doctor",
        ))
    elif ff["available"]:
        components["encoders"] = {"status": STATUS_READY, "encoders": ff["encoders"]}
    else:
        components["encoders"] = {"status": STATUS_UNVERIFIED, "encoders": ff["encoders"]}

    if ff["available"] and not ff["libass"]:
        components["libass"] = {"status": STATUS_OPTIONAL_MISSING}
        issues.append(_issue(
            code="LIBASS_MISSING",
            severity="warning",
            status=STATUS_OPTIONAL_MISSING,
            component="libass",
            message="FFmpeg is available, but subtitle rendering is unavailable because this build does not include libass.",
            affected_features=["Burned-in captions", "ASS karaoke overlays"],
            available_alternative="Export an SRT sidecar with `subtitles=true`.",
            recommended_action=_os_libass_hint(plat),
            verification_method="uv run vidcraft doctor",
        ))
    elif ff["available"]:
        components["libass"] = {"status": STATUS_READY}
    else:
        components["libass"] = {"status": STATUS_UNVERIFIED}

    components["fonts"] = {
        "status": fonts["status"],
        "vietnamese_count": fonts["vietnamese_count"],
        "configured": fonts["configured"],
    }
    if fonts["status"] == STATUS_UNVERIFIED:
        issues.append(_issue(
            code="FONT_UNVERIFIED",
            severity="info",
            status=STATUS_UNVERIFIED,
            component="fonts",
            message="fontconfig (`fc-list`) is not installed, so system caption fonts could not be pre-verified.",
            affected_features=["Automatic font resolution checks"],
            available_alternative="Attach a project font with `uv run vidcraft font-attach` or `project_maintain(action='font_attach')`.",
            recommended_action="Install fontconfig (`fc-list`) or configure `VIDCRAFT_FONTS` with an installed font family.",
            verification_method="uv run vidcraft doctor",
        ))
    elif fonts["status"] == STATUS_OPTIONAL_MISSING:
        issues.append(_issue(
            code="FONT_MISSING",
            severity="warning",
            status=STATUS_OPTIONAL_MISSING,
            component="fonts",
            message="No configured caption font or Vietnamese-capable system font was resolved via `fc-list`.",
            affected_features=["Burned-in Vietnamese captions"],
            available_alternative="Attach a `.ttf`/`.otf` font to each project.",
            recommended_action="Install Noto Sans or DejaVu Sans and configure `VIDCRAFT_FONTS`.",
            verification_method="uv run vidcraft doctor",
        ))

    components["workspace"] = {"status": ws["status"], "path": ws["path"], "writable": ws["writable"]}
    if ws["status"] != STATUS_READY:
        issues.append(_issue(
            code="WORKSPACE_UNWRITABLE",
            severity="error",
            status=ws["status"],
            component="workspace",
            message=ws["error"] or f"Workspace directory is not writable: {ws['path']}",
            affected_features=["Project creation", "Media ingest", "Exports"],
            recommended_action="Set `VIDCRAFT_WORKSPACE` or pass `--workspace <writable-dir>` to `vidcraft setup`.",
            verification_method="uv run vidcraft doctor",
        ))

    components["temp_dir"] = {"status": STATUS_READY if ws["temp_writable"] else STATUS_ERROR, "path": ws["temp_dir"]}
    if not ws["temp_writable"]:
        issues.append(_issue(
            code="TEMP_DIR_UNWRITABLE",
            severity="error",
            status=STATUS_ERROR,
            component="temp_dir",
            message=ws["temp_error"] or f"Temporary directory is not writable: {ws['temp_dir']}",
            affected_features=["Atomic staging", "Render scratch files"],
            recommended_action="Set `TMPDIR` (or `TEMP`/`TMP` on Windows) to a user-writable folder.",
            verification_method="uv run vidcraft doctor",
        ))

    # Optional capabilities
    stt_cached = models_status.get("stt_cached") or []
    stt_runtime = bool(extras["stt"]["installed"] or ai.get("whisper_cpp"))
    if stt_runtime and stt_cached:
        stt_status = STATUS_READY
    elif stt_runtime:
        stt_status = STATUS_OPTIONAL_MISSING
    else:
        stt_status = STATUS_OPTIONAL_MISSING
    components["stt"] = {
        "status": stt_status,
        "runtime_installed": stt_runtime,
        "models_cached": len(stt_cached) > 0,
    }

    components["audio_ai"] = {"status": STATUS_READY if extras["audio_ai"]["installed"] else STATUS_OPTIONAL_MISSING}

    text_models = models_status.get("text_models") or []
    text_cached = bool(text_models and text_models[0].get("cached"))
    components["text_ai"] = {
        "status": STATUS_READY if (extras["text_ai"]["installed"] and text_cached) else STATUS_OPTIONAL_MISSING,
        "runtime_installed": extras["text_ai"]["installed"],
        "models_cached": text_cached,
    }

    clip_cached = models_status.get("clip_cached") or []
    components["vision"] = {
        "status": STATUS_READY if (extras["vision"]["installed"] and clip_cached) else STATUS_OPTIONAL_MISSING,
        "runtime_installed": extras["vision"]["installed"],
        "models_cached": len(clip_cached) > 0,
    }

    if cv_probe:
        components["codevideo_build"] = {
            "status": STATUS_READY if cv_probe.get("build", {}).get("configured") else STATUS_OPTIONAL_MISSING,
            "reason": cv_probe.get("build", {}).get("reason", ""),
        }
        components["codevideo_render"] = {
            "status": STATUS_READY if cv_probe.get("render", {}).get("configured") else STATUS_OPTIONAL_MISSING,
            "reason": cv_probe.get("render", {}).get("reason", ""),
        }
    else:
        components["codevideo_build"] = {"status": STATUS_UNVERIFIED}
        components["codevideo_render"] = {"status": STATUS_UNVERIFIED}

    if remotion_probe:
        components["remotion"] = {
            "status": STATUS_READY if remotion_probe.get("configured") else STATUS_OPTIONAL_MISSING,
            "experimental": True,
            "reason": remotion_probe.get("reason", ""),
        }

    components["browser_sandbox"] = {
        "status": STATUS_READY if sandbox_probe.get("available") else STATUS_OPTIONAL_MISSING,
        "helper": sandbox_probe.get("helper"),
    }
    components["gui"] = {"status": STATUS_READY if extras["gui"]["installed"] else STATUS_OPTIONAL_MISSING}

    nvenc_usable = bool(ff["encoders"].get("nvenc_h264") or ff["encoders"].get("nvenc_hevc"))
    gpu_present = bool(hw["gpu"].get("hardware_present"))
    if gpu_present and ai.get("cuda") == "yes" and ai.get("stt_cuda") == "no":
        components["gpu"] = {"status": STATUS_MISCONFIGURED, "nvenc_usable": nvenc_usable, "stt_cuda": ai.get("stt_cuda")}
        issues.append(_issue(
            code="CUDA_RUNTIME_MISMATCH",
            severity="warning",
            status=STATUS_MISCONFIGURED,
            component="gpu",
            message="NVIDIA GPU detected, but ctranslate2 requires CUDA 12 `libcublas.so.12` which is not loadable.",
            affected_features=["CUDA-accelerated faster-whisper STT"],
            available_alternative="STT falls back to CPU int8 cleanly.",
            recommended_action="Install CUDA 12 runtime libraries (`uv pip install nvidia-cublas-cu12 nvidia-cuda-runtime-cu12 nvidia-cuda-nvrtc-cu12`) or keep CPU int8.",
            verification_method="uv run vidcraft setup --verify",
        ))
    elif gpu_present or nvenc_usable:
        components["gpu"] = {"status": STATUS_READY, "nvenc_usable": nvenc_usable, "stt_cuda": ai.get("stt_cuda")}
    else:
        components["gpu"] = {"status": STATUS_OPTIONAL_MISSING, "nvenc_usable": False, "stt_cuda": ai.get("stt_cuda")}

    required_bad = any(
        components[k]["status"] in (STATUS_REQUIRED_MISSING, STATUS_MISCONFIGURED, STATUS_ERROR, STATUS_UNSUPPORTED)
        for k in ("python", "ffmpeg", "ffprobe", "encoders", "workspace", "temp_dir")
    )
    warn_only = any(iss["severity"] == "warning" for iss in issues)
    overall = "UNHEALTHY" if required_bad else ("DEGRADED" if warn_only else "GREEN")

    return {
        "schema_version": "1.0",
        "ok": not required_bad,
        "overall_status": overall,
        "hardware": hw,
        "ffmpeg": ff,
        "ffprobe": fp,
        "storage": st,
        "workspace": ws,
        "fonts": fonts,
        "extras": extras,
        "ai": ai,
        "ai_models": models_status,
        "codevideo": cv_probe,
        "remotion": remotion_probe,
        "os_sandbox": sandbox_probe,
        "components": components,
        "issues": issues,
    }

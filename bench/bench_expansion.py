"""Expansion benchmarks (EXP-21): cold/warm still render, effect throughput.

Usage: `uv run python bench/bench_expansion.py [--out report.json]`.
Same hardware + fixture comparisons only — numbers are not portable claims.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PIL import Image  # noqa: E402

from vidcraft.domain.models import Timebase  # noqa: E402
from vidcraft.render import code_effects as fx  # noqa: E402
from vidcraft.render import compositing as comp  # noqa: E402
from vidcraft.render import executor_v2 as ex  # noqa: E402
from vidcraft.render import ir_v2  # noqa: E402
from vidcraft.render.design_tokens import CanvasSpec  # noqa: E402
from vidcraft.render.thumbnail import (  # noqa: E402
    ColorBackground,
    TextLayer,
    ThumbnailSpec,
    render_thumbnail,
)


def _peak_rss_mb() -> tuple[float, str]:
    """Process RSS in MiB plus the source that produced it.

    POSIX uses ``resource`` (peak working set). Windows has no ``resource``,
    so the same peak figure comes from ``GetProcessMemoryInfo`` — tried via
    Psapi first, then the Kernel32 ``K32`` alias, with explicit argtypes
    (the bare untyped call failed on hosted Windows runners). If both are
    unavailable, ``tasklist`` contributes the current working set, honestly
    labeled ``tasklist-current`` (current <= peak, still a sane bound).
    Every layer reports real OS memory figures; nothing is synthesized.
    """
    try:
        import resource
    except ImportError:
        pass
    else:
        units_per_mib = 1024.0 ** (2 if sys.platform == "darwin" else 1)
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / units_per_mib, "resource"
    import ctypes
    import os as _os

    from ctypes import wintypes as _wt

    class _Counters(ctypes.Structure):
        _fields_ = [
            ("cb", ctypes.c_ulong),
            ("PageFaultCount", ctypes.c_ulong),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    errors: list[str] = []
    kernel32 = ctypes.windll.kernel32
    kernel32.GetCurrentProcess.restype = _wt.HANDLE
    handle = kernel32.GetCurrentProcess()
    for lib_name, func_name, source in (
            ("psapi", "GetProcessMemoryInfo", "psapi"),
            ("kernel32", "K32GetProcessMemoryInfo", "k32")):
        try:
            lib = getattr(ctypes.windll, lib_name)
            func = getattr(lib, func_name, None)
            if func is None:
                errors.append(f"{lib_name}.{func_name} missing")
                continue
            func.argtypes = [_wt.HANDLE,
                             ctypes.POINTER(_Counters), _wt.DWORD]
            func.restype = _wt.BOOL
            counters = _Counters()
            counters.cb = ctypes.sizeof(_Counters)
            if func(handle, ctypes.byref(counters), counters.cb):
                return (counters.PeakWorkingSetSize / (1024.0 * 1024.0),
                        source)
            errors.append(f"{lib_name}.{func_name} returned 0 "
                          f"(last-error={ctypes.get_last_error()})")
        except (OSError, AttributeError) as exc:
            errors.append(f"{lib_name}.{func_name}: {exc.__class__.__name__}")
    # Last resort: tasklist reports the CURRENT working set (real OS data,
    # labeled as such — never presented as a peak).
    import re as _re
    import subprocess as _sp

    try:
        proc = _sp.run(
            ["tasklist", "/FI", f"PID eq {_os.getpid()}",
             "/FO", "CSV", "/NH"],
            capture_output=True, text=True, timeout=30, shell=False)
        match = _re.search(r'"([\d,]+)\s*K"', proc.stdout or "")
        if proc.returncode == 0 and match:
            kb = int(match.group(1).replace(",", ""))
            return kb / 1024.0, "tasklist-current"
        errors.append(f"tasklist unparseable: {(proc.stdout or '')[:80]!r}")
    except (OSError, ValueError) as exc:
        errors.append(f"tasklist: {exc.__class__.__name__}")
    raise OSError("no RSS source available (" + "; ".join(errors) + ")")


def _bench(fn, rounds: int = 5) -> dict:
    samples = []
    for _ in range(rounds):
        start = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - start) * 1000.0)
    return {"rounds": rounds, "ms_min": round(min(samples), 2),
            "ms_median": round(statistics.median(samples), 2),
            "ms_max": round(max(samples), 2)}


def main() -> dict:
    frame = Image.new("RGBA", (640, 360), (200, 60, 40, 255))
    spec = ThumbnailSpec(
        canvas=CanvasSpec(width=1280, height=720),
        background=ColorBackground(),
        layers=[TextLayer(text="Benchmark — hiệu năng")])
    plan = ir_v2.RenderPlanV2(
        project_revision=1, width=320, height=180,
        timebase=Timebase(fps_num=30, fps_den=1),
        nodes=[ir_v2.IRNodeV2(id="c", kind="color_source",
                              params={"color": "#4060C0"}),
               ir_v2.IRNodeV2(id="e", kind="effect", inputs={"frame": "c"},
                              params={"effect_id": "fx.pixelate",
                                      "block_px": 8})],
        outputs=["e"])

    start = time.perf_counter()
    render_thumbnail(spec)
    cold_ms = round((time.perf_counter() - start) * 1000.0, 2)
    report = {
        "thumbnail_cold_ms": cold_ms,
        "thumbnail_warm": _bench(lambda: render_thumbnail(spec)),
        "executor_still": _bench(lambda: ex.execute_still(plan)),
        "effect_pixelate": _bench(
            lambda: fx.apply_effect("fx.pixelate", frame, {"block_px": 16})),
        "blend_screen": _bench(
            lambda: comp.blend(frame, frame, "screen", 0.5)),
    }
    rss_mb, rss_source = _peak_rss_mb()
    report.update({
        "peak_rss_mb": round(rss_mb, 1),
        # Honest provenance: resource/psapi/k32 are peaks; tasklist-current
        # is the current working set (never presented as a peak).
        "rss_source": rss_source,
    })
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    data = main()
    print(json.dumps(data, indent=2))
    if args.out:
        Path(args.out).write_text(json.dumps(data, indent=2), encoding="utf-8")

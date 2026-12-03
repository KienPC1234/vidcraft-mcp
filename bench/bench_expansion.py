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


def _rss_mb() -> float:
    """Peak RSS in MiB, portable (POSIX resource, else Windows API).

    ``resource`` only exists on POSIX; on Windows the same figure comes
    from ``GetProcessMemoryInfo``. Both report peak working set, so the
    report schema and sanity bounds hold on every CI platform.
    """
    try:
        import resource
    except ImportError:
        pass
    else:
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
    import ctypes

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

    counters = _Counters()
    counters.cb = ctypes.sizeof(_Counters)
    handle = ctypes.windll.kernel32.GetCurrentProcess()
    ok = ctypes.windll.psapi.GetProcessMemoryInfo(
        handle, ctypes.byref(counters), counters.cb)
    if not ok:  # pragma: no cover - GetProcessMemoryInfo never fails here
        raise OSError("GetProcessMemoryInfo failed")
    return counters.PeakWorkingSetSize / (1024.0 * 1024.0)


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

    report = {
        "thumbnail_cold_ms": None,  # filled below (first-ever render)
        "thumbnail_warm": _bench(lambda: render_thumbnail(spec)),
        "executor_still": _bench(lambda: ex.execute_still(plan)),
        "effect_pixelate": _bench(
            lambda: fx.apply_effect("fx.pixelate", frame, {"block_px": 16})),
        "blend_screen": _bench(
            lambda: comp.blend(frame, frame, "screen", 0.5)),
        "peak_rss_mb": round(_rss_mb(), 1),
    }
    start = time.perf_counter()
    render_thumbnail(spec)
    report["thumbnail_cold_ms"] = round((time.perf_counter() - start) * 1000.0, 2)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    data = main()
    print(json.dumps(data, indent=2))
    if args.out:
        Path(args.out).write_text(json.dumps(data, indent=2), encoding="utf-8")

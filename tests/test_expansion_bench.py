"""EXP-21: benchmark harness produces a valid, sane report."""
import json
import subprocess
import sys


def test_bench_report_schema_and_sanity(tmp_path):
    from pathlib import Path as _P
    repo = _P(__file__).resolve().parents[1]
    out = tmp_path / "bench.json"
    proc = subprocess.run(
        [sys.executable, str(repo / "bench" / "bench_expansion.py"),
         "--out", str(out)],
        capture_output=True, text=True, timeout=300, cwd=str(repo))
    assert proc.returncode == 0, proc.stderr[-2000:]
    report = json.loads(out.read_text(encoding="utf-8"))
    for key in ("thumbnail_warm", "executor_still", "effect_pixelate",
                "blend_screen"):
        block = report[key]
        assert block["rounds"] >= 3
        assert 0 < block["ms_median"] < 60_000
        assert block["ms_min"] <= block["ms_median"] <= block["ms_max"]
    assert 0 < report["thumbnail_cold_ms"] < 60_000
    assert 0 < report["peak_rss_mb"] < 8192
    assert report["rss_source"] in (
        "resource", "psapi", "k32", "tasklist-current")

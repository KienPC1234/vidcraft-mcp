"""Wave 12 benchmark for persistent isolated VieNeu warm worker vs cold synthesis.

Usage:
    VIDCRAFT_VIENEU_PYTHON=/tmp/vidcraft-wave11-vieneu-python/bin/python \
    VIDCRAFT_VIENEU_HUB_CACHE=/home/kien/.cache/huggingface/hub \
    uv run python bench/bench_wave12_tts.py --out /tmp/vidcraft-wave12-evidence/tts_warm
"""
from __future__ import annotations

import argparse
import json
import math
import os
import signal
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from vidcraft.ai import tts_vieneu
from vidcraft.ai.tts import TtsRequest, TtsSpan, synthesize_speech


def _default_env() -> None:
    os.environ.setdefault("VIDCRAFT_VIENEU_PYTHON", "/tmp/vidcraft-wave11-vieneu-python/bin/python")
    os.environ.setdefault("VIDCRAFT_VIENEU_HUB_CACHE", "/home/kien/.cache/huggingface/hub")


def _proc_stats(pid: int) -> dict[str, float | None]:
    rss_mb: float | None = None
    hwm_mb: float | None = None
    cpu_sec: float | None = None
    try:
        for line in (Path("/proc") / str(pid) / "status").read_text(encoding="ascii", errors="ignore").splitlines():
            if line.startswith("VmRSS:"):
                rss_mb = int(line.split()[1]) / 1024.0
            elif line.startswith("VmHWM:"):
                hwm_mb = int(line.split()[1]) / 1024.0
    except (OSError, ValueError):
        pass
    try:
        raw = (Path("/proc") / str(pid) / "stat").read_text(encoding="ascii", errors="ignore")
        rparen = raw.rfind(")")
        if rparen != -1:
            fields = raw[rparen + 2 :].split()
            utime = int(fields[11])
            stime = int(fields[12])
            clk_tck = os.sysconf("SC_CLK_TCK")
            cpu_sec = (utime + stime) / float(clk_tck)
    except (OSError, ValueError, IndexError):
        pass
    return {
        "rss_mb": round(rss_mb, 2) if rss_mb is not None else None,
        "peak_rss_mb": round(hwm_mb, 2) if hwm_mb is not None else None,
        "cpu_sec": round(cpu_sec, 4) if cpu_sec is not None else None,
    }


def _percentile(values: list[float], pct: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * (pct / 100.0)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return ordered[low]
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)


def _req_vi(text: str) -> TtsRequest:
    return TtsRequest(voice_id="minh-quan", spans=(TtsSpan(lang="vi", text=text),))


def _req_en(text: str) -> TtsRequest:
    return TtsRequest(voice_id="minh-quan", spans=(TtsSpan(lang="en", text=text),))


def _req_mixed() -> TtsRequest:
    return TtsRequest(
        voice_id="minh-quan",
        spans=(
            TtsSpan(lang="vi", text="Hôm nay chúng ta tìm hiểu "),
            TtsSpan(lang="en", text="machine learning"),
            TtsSpan(lang="vi", text=" và "),
            TtsSpan(lang="en", text="customer churn."),
        ),
    )


def run_benchmark(out_dir: Path) -> dict[str, Any]:
    _default_env()
    out_dir.mkdir(parents=True, exist_ok=True)
    tts_vieneu.shutdown_warm_worker()

    base_vi = "Xin chào, hôm nay chúng ta kiểm tra tốc độ tổng hợp giọng nói."
    with tempfile.TemporaryDirectory(prefix="vidcraft-bench-tts-") as tmp:
        tmp_root = Path(tmp)

        # 1. Cold synthesis with warm reuse disabled (IDLE_SEC=0).
        os.environ["VIDCRAFT_VIENEU_IDLE_SEC"] = "0"
        t0 = time.perf_counter()
        cold_res = synthesize_speech(_req_vi(base_vi), tmp_root / "cold.wav", backend="vieneu-turbo")
        cold_latency_sec = round(time.perf_counter() - t0, 4)
        assert not tts_vieneu.warm_worker_status()["active"]

        # 2. Warm worker lifecycle: initial load + 6 varied/repeat warm utterances.
        os.environ["VIDCRAFT_VIENEU_IDLE_SEC"] = "180"
        t_first = time.perf_counter()
        first_res = synthesize_speech(_req_vi(base_vi), tmp_root / "warm_0.wav", backend="vieneu-turbo")
        first_total_sec = round(time.perf_counter() - t_first, 4)
        st_first = tts_vieneu.warm_worker_status()
        worker_pid = st_first["pid"]
        assert isinstance(worker_pid, int) and worker_pid > 0
        model_load_sec = st_first["model_load_sec"] or 0.0
        first_inference_sec = round(max(0.0, first_total_sec - model_load_sec), 4)

        cpu_before = _proc_stats(worker_pid)["cpu_sec"] or 0.0
        warm_wall_t0 = time.perf_counter()
        warm_cases: list[tuple[str, TtsRequest]] = [
            ("vi_repeat_1", _req_vi(base_vi)),
            ("en", _req_en("Local neural text to speech runs completely offline on CPU.")),
            ("mixed_1", _req_mixed()),
            ("vi_varied", _req_vi("Hệ thống giữ mô hình nóng trong bộ nhớ để phản hồi nhanh hơn.")),
            ("vi_repeat_2", _req_vi(base_vi)),
            ("mixed_repeat", _req_mixed()),
        ]
        warm_runs: list[dict[str, Any]] = []
        for idx, (label, req) in enumerate(warm_cases, start=1):
            started = time.perf_counter()
            res = synthesize_speech(req, tmp_root / f"warm_{idx}.wav", backend="vieneu-turbo")
            elapsed = round(time.perf_counter() - started, 4)
            audio_sec = round(res.samples / float(res.sample_rate), 4)
            warm_runs.append({
                "label": label,
                "latency_sec": elapsed,
                "samples": res.samples,
                "audio_sec": audio_sec,
                "rtf": round(elapsed / audio_sec, 4) if audio_sec > 0 else None,
                "sha256": res.sha256,
            })

        warm_wall_sec = time.perf_counter() - warm_wall_t0
        stats_after_warm = _proc_stats(worker_pid)
        cpu_after = stats_after_warm["cpu_sec"] or cpu_before
        cpu_used_sec = max(0.0, cpu_after - cpu_before)
        cpu_utilization_pct = round((cpu_used_sec / warm_wall_sec) * 100.0, 2) if warm_wall_sec > 0 else 0.0

        time.sleep(1.0)
        idle_stats = _proc_stats(worker_pid)
        st_after_warm = tts_vieneu.warm_worker_status()

        # 3. Concurrent requests against the warm worker (bounded queue + single-worker serialization).
        conc_reqs = [
            ("conc_vi", _req_vi("Kiểm tra xử lý đồng thời.")),
            ("conc_en", _req_en("Concurrent warm worker check.")),
            ("conc_mixed", _req_mixed()),
        ]
        conc_t0 = time.perf_counter()

        def _run_conc(item: tuple[int, tuple[str, TtsRequest]]) -> dict[str, Any]:
            idx, (label, req) = item
            req_t0 = time.perf_counter()
            res = synthesize_speech(req, tmp_root / f"conc_{idx}.wav", backend="vieneu-turbo")
            return {
                "label": label,
                "latency_sec": round(time.perf_counter() - req_t0, 4),
                "sha256": res.sha256,
                "samples": res.samples,
            }

        with ThreadPoolExecutor(max_workers=3) as pool:
            conc_results = list(pool.map(_run_conc, enumerate(conc_reqs)))
        conc_wall_sec = round(time.perf_counter() - conc_t0, 4)
        st_after_conc = tts_vieneu.warm_worker_status()

        # 4. Crash recovery latency: kill active worker with SIGKILL and immediately synthesize.
        crashed_pid = st_after_conc["pid"]
        assert isinstance(crashed_pid, int) and crashed_pid > 0
        os.kill(crashed_pid, signal.SIGKILL)
        time.sleep(0.05)
        rec_t0 = time.perf_counter()
        recovered_res = synthesize_speech(_req_vi(base_vi), tmp_root / "recovered.wav", backend="vieneu-turbo")
        recovery_sec = round(time.perf_counter() - rec_t0, 4)
        st_recovered = tts_vieneu.warm_worker_status()

    tts_vieneu.shutdown_warm_worker()

    warm_latencies = [item["latency_sec"] for item in warm_runs]
    warm_p50 = round(_percentile(warm_latencies, 50.0), 4)
    warm_p95 = round(_percentile(warm_latencies, 95.0), 4)

    vi_hashes = {
        "cold": cold_res.sha256,
        "warm_first": first_res.sha256,
        "warm_repeat_1": warm_runs[0]["sha256"],
        "warm_repeat_2": warm_runs[4]["sha256"],
        "recovered": recovered_res.sha256,
    }
    mixed_hashes = {
        "warm_mixed_1": warm_runs[2]["sha256"],
        "warm_mixed_repeat": warm_runs[5]["sha256"],
        "conc_mixed": conc_results[2]["sha256"],
    }

    report: dict[str, Any] = {
        "host": "same-machine comparison only (not portable)",
        "model_version": first_res.model_version,
        "cold": {
            "total_latency_sec": cold_latency_sec,
            "first_warm_session_total_sec": first_total_sec,
            "model_load_sec": model_load_sec,
            "first_inference_sec": first_inference_sec,
            "samples": cold_res.samples,
            "sha256": cold_res.sha256,
        },
        "warm": {
            "worker_pid": worker_pid,
            "requests_served": st_after_warm["requests_served"],
            "p50_sec": warm_p50,
            "p95_sec": warm_p95,
            "mean_sec": round(sum(warm_latencies) / len(warm_latencies), 4),
            "min_sec": min(warm_latencies),
            "max_sec": max(warm_latencies),
            "speedup_vs_cold": round(cold_latency_sec / warm_p50, 2) if warm_p50 > 0 else None,
            "runs": warm_runs,
        },
        "resources": {
            "peak_rss_mb": stats_after_warm["peak_rss_mb"],
            "retained_idle_rss_mb": idle_stats["rss_mb"],
            "cpu_sec_during_warm": round(cpu_used_sec, 4),
            "cpu_utilization_pct": cpu_utilization_pct,
        },
        "determinism": {
            "vi_all_identical": len(set(vi_hashes.values())) == 1,
            "mixed_all_identical": len(set(mixed_hashes.values())) == 1,
            "vi_hashes": vi_hashes,
            "mixed_hashes": mixed_hashes,
        },
        "concurrency": {
            "workers": 3,
            "all_succeeded": len(conc_results) == 3,
            "same_worker_pid": st_after_conc["pid"] == worker_pid,
            "requests_served_after": st_after_conc["requests_served"],
            "wall_sec": conc_wall_sec,
            "runs": conc_results,
        },
        "crash_recovery": {
            "crashed_pid": crashed_pid,
            "recovered_pid": st_recovered["pid"],
            "new_pid_assigned": st_recovered["pid"] != crashed_pid,
            "recovery_total_sec": recovery_sec,
            "output_matches_cold": recovered_res.sha256 == cold_res.sha256,
        },
    }
    report_path = out_dir / "report.json"
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    report = run_benchmark(args.out)
    print(
        f"cold={report['cold']['total_latency_sec']}s "
        f"(load={report['cold']['model_load_sec']}s, infer={report['cold']['first_inference_sec']}s) "
        f"warm_p50={report['warm']['p50_sec']}s warm_p95={report['warm']['p95_sec']}s "
        f"speedup={report['warm']['speedup_vs_cold']}x "
        f"peak_rss={report['resources']['peak_rss_mb']}MiB "
        f"idle_rss={report['resources']['retained_idle_rss_mb']}MiB "
        f"determinism={report['determinism']['vi_all_identical'] and report['determinism']['mixed_all_identical']} "
        f"recovery={report['crash_recovery']['recovery_total_sec']}s"
    )
    print(f"wrote {args.out / 'report.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

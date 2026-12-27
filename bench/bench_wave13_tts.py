"""Wave 13 benchmark for hardened VieNeu TTS: cold/warm inference, disk cache, RSS, determinism, and cancel.

Usage:
    VIDCRAFT_VIENEU_PYTHON=/tmp/vidcraft-wave11-vieneu-python/bin/python \
    VIDCRAFT_VIENEU_HUB_CACHE=/home/kien/.cache/huggingface/hub \
    uv run --no-sync python bench/bench_wave13_tts.py --out /tmp/vidcraft-wave13-evidence/bench_tts
"""
from __future__ import annotations

import argparse
import json
import math
import os
import signal
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from vidcraft.ai import tts_vieneu
from vidcraft.ai.tts import TtsRequest, TtsSpan, prepare_speech, synthesize_speech
from vidcraft.app.projects import create_project
from vidcraft.app.speech import queue_speech
from vidcraft.domain.errors import DomainError
from vidcraft.settings import Settings
from vidcraft.storage import jobs
from vidcraft.storage.store import sha256_file

DEFAULT_OUT_DIR = Path("/tmp/vidcraft-wave13-evidence/bench_tts")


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


def _wait_job(settings: Settings, project_id: str, rec: dict[str, Any]) -> dict[str, Any]:
    job_id = rec["job_id"]
    deadline = time.monotonic() + 120.0
    while time.monotonic() < deadline:
        cur = jobs.get_job(settings, project_id, job_id)
        if cur["status"] not in {"queued", "running"}:
            return cur
        time.sleep(0.02)
    raise TimeoutError(f"job {job_id} timed out")


def run_benchmark(out_dir: Path) -> dict[str, Any]:
    _default_env()
    out_dir.mkdir(parents=True, exist_ok=True)
    tts_vieneu.shutdown_warm_worker()

    base_vi = "Xin chào, hôm nay chúng ta kiểm tra tốc độ tổng hợp giọng nói."
    backend = tts_vieneu.VieneuTurboTts()

    with tempfile.TemporaryDirectory(prefix="vidcraft-w13-bench-tts-") as tmp:
        tmp_root = Path(tmp)

        # 1. Cold start (IDLE_SEC=0, use_cache=False).
        os.environ["VIDCRAFT_VIENEU_IDLE_SEC"] = "0"
        cold_req = _req_vi(base_vi)
        cold_spans, _ = prepare_speech(cold_req)
        cold_out = tmp_root / "cold.wav"
        t0 = time.perf_counter()
        cold_ver = backend.synthesize(cold_req, cold_spans, cold_out, use_cache=False)
        cold_latency_sec = round(time.perf_counter() - t0, 4)
        cold_sha = sha256_file(cold_out)
        assert not tts_vieneu.warm_worker_status()["active"]

        # 2. Warm worker raw inference (use_cache=False).
        os.environ["VIDCRAFT_VIENEU_IDLE_SEC"] = "180"
        warm_0_out = tmp_root / "warm_0.wav"
        t_first = time.perf_counter()
        first_ver = backend.synthesize(cold_req, cold_spans, warm_0_out, use_cache=False)
        first_total_sec = round(time.perf_counter() - t_first, 4)
        first_sha = sha256_file(warm_0_out)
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
            spans, _ = prepare_speech(req)
            out_wav = tmp_root / f"warm_{idx}.wav"
            started = time.perf_counter()
            backend.synthesize(req, spans, out_wav, use_cache=False)
            elapsed = round(time.perf_counter() - started, 4)
            samples, sr, _, digest = tts_vieneu.verify_pcm16_wav(out_wav, expected_sample_rate=48000)
            audio_sec = round(samples / float(sr), 4)
            warm_runs.append({
                "label": label,
                "latency_sec": elapsed,
                "samples": samples,
                "audio_sec": audio_sec,
                "rtf": round(elapsed / audio_sec, 4) if audio_sec > 0 else None,
                "sha256": digest,
            })

        warm_wall_sec = time.perf_counter() - warm_wall_t0
        stats_after_warm = _proc_stats(worker_pid)
        cpu_after = stats_after_warm["cpu_sec"] or cpu_before
        cpu_used_sec = max(0.0, cpu_after - cpu_before)
        cpu_utilization_pct = round((cpu_used_sec / warm_wall_sec) * 100.0, 2) if warm_wall_sec > 0 else 0.0

        time.sleep(0.5)
        idle_stats = _proc_stats(worker_pid)
        st_after_warm = tts_vieneu.warm_worker_status()

        # 3. Concurrent requests against warm worker (use_cache=False).
        conc_reqs = [
            ("conc_vi", _req_vi("Kiểm tra xử lý đồng thời.")),
            ("conc_en", _req_en("Concurrent warm worker check.")),
            ("conc_mixed", _req_mixed()),
        ]
        conc_t0 = time.perf_counter()

        def _run_conc(item: tuple[int, tuple[str, TtsRequest]]) -> dict[str, Any]:
            idx, (label, req) = item
            spans, _ = prepare_speech(req)
            out_wav = tmp_root / f"conc_{idx}.wav"
            req_t0 = time.perf_counter()
            backend.synthesize(req, spans, out_wav, use_cache=False)
            elapsed = round(time.perf_counter() - req_t0, 4)
            samples, _, _, digest = tts_vieneu.verify_pcm16_wav(out_wav, expected_sample_rate=48000)
            return {
                "label": label,
                "latency_sec": elapsed,
                "sha256": digest,
                "samples": samples,
            }

        with ThreadPoolExecutor(max_workers=3) as pool:
            conc_results = list(pool.map(_run_conc, enumerate(conc_reqs)))
        conc_wall_sec = round(time.perf_counter() - conc_t0, 4)
        st_after_conc = tts_vieneu.warm_worker_status()

        # 4. Crash recovery latency (SIGKILL active worker, then synthesize).
        crashed_pid = st_after_conc["pid"]
        assert isinstance(crashed_pid, int) and crashed_pid > 0
        os.kill(crashed_pid, signal.SIGKILL)
        time.sleep(0.05)
        rec_out = tmp_root / "recovered.wav"
        rec_t0 = time.perf_counter()
        backend.synthesize(cold_req, cold_spans, rec_out, use_cache=False)
        recovery_sec = round(time.perf_counter() - rec_t0, 4)
        recovered_sha = sha256_file(rec_out)
        st_recovered = tts_vieneu.warm_worker_status()

        # 5. Mid-inference cancellation latency.
        cancel_ev = threading.Event()
        seen_procs: list[subprocess.Popen | None] = []
        cancel_trigger_ts: list[float] = []

        def trigger_cancel() -> None:
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline and not any(p is not None for p in seen_procs):
                time.sleep(0.01)
            time.sleep(0.05)
            cancel_trigger_ts.append(time.perf_counter())
            cancel_ev.set()

        cancel_req = _req_vi("Đây là một đoạn văn bản đủ dài để kiểm tra thời gian hủy giữa chừng trên worker thật.")
        cancel_thread = threading.Thread(target=trigger_cancel, daemon=True)
        cancel_thread.start()
        cancel_start_t0 = time.perf_counter()
        cancel_code = None
        try:
            synthesize_speech(
                cancel_req,
                tmp_root / "cancelled.wav",
                backend="vieneu-turbo",
                on_proc=seen_procs.append,
                cancel=cancel_ev.is_set,
            )
        except DomainError as exc:
            cancel_code = exc.payload["code"]
        cancel_done_ts = time.perf_counter()
        cancel_thread.join(timeout=2.0)
        assert cancel_code == "INTERRUPTED"
        assert not tts_vieneu.warm_worker_status()["active"]
        cancel_response_sec = round(
            cancel_done_ts - (cancel_trigger_ts[0] if cancel_trigger_ts else cancel_start_t0),
            4,
        )

        # 6. Content-addressed disk cache (use_cache=True) via backend + app.speech.queue_speech.
        settings = Settings(data_dir=tmp_root / "ws", allowed_roots=(tmp_root,))
        cache_dir = settings.shared_cache_dir / "tts_cache"
        proj = create_project(settings, "BenchW13Cache", "youtube_landscape")

        # Seed cache (miss -> put).
        seed_t0 = time.perf_counter()
        seed_job = _wait_job(
            settings,
            proj.project_id,
            queue_speech(settings, proj.project_id, cold_req, backend="vieneu-turbo", use_cache=True),
        )
        cache_miss_sec = round(time.perf_counter() - seed_t0, 4)
        assert seed_job["status"] == "completed"
        assert seed_job["artifacts"]["cache_hit"] is False

        # Shutdown warm worker to prove cached hits do not touch the neural worker.
        tts_vieneu.shutdown_warm_worker()
        hit_latencies_ms: list[float] = []
        hit_shas: list[str] = []
        for idx in range(5):
            out_hit = tmp_root / f"cache_hit_{idx}.wav"
            h_t0 = time.perf_counter()
            backend.synthesize(cold_req, cold_spans, out_hit, cache_dir=cache_dir, use_cache=True)
            hit_latencies_ms.append(round((time.perf_counter() - h_t0) * 1000.0, 3))
            hit_shas.append(sha256_file(out_hit))
        assert not tts_vieneu.warm_worker_status()["active"]

        # App queue_speech hit check on second project sharing cache_dir.
        proj2 = create_project(settings, "BenchW13CacheHit", "youtube_landscape")
        app_hit_t0 = time.perf_counter()
        app_hit_job = _wait_job(
            settings,
            proj2.project_id,
            queue_speech(settings, proj2.project_id, cold_req, backend="vieneu-turbo", use_cache=True),
        )
        app_hit_sec = round(time.perf_counter() - app_hit_t0, 4)
        assert app_hit_job["status"] == "completed"
        assert app_hit_job["artifacts"]["cache_hit"] is True

    tts_vieneu.shutdown_warm_worker()

    warm_latencies = [item["latency_sec"] for item in warm_runs]
    warm_p50 = round(_percentile(warm_latencies, 50.0), 4)
    warm_p95 = round(_percentile(warm_latencies, 95.0), 4)
    cache_hit_p50_ms = round(_percentile(hit_latencies_ms, 50.0), 3)

    vi_hashes = {
        "cold": cold_sha,
        "warm_first": first_sha,
        "warm_repeat_1": warm_runs[0]["sha256"],
        "warm_repeat_2": warm_runs[4]["sha256"],
        "recovered": recovered_sha,
        "cache_miss_job": seed_job["artifacts"]["sha256"],
        "cache_hit_backend": hit_shas[0],
        "cache_hit_job": app_hit_job["artifacts"]["sha256"],
    }
    mixed_hashes = {
        "warm_mixed_1": warm_runs[2]["sha256"],
        "warm_mixed_repeat": warm_runs[5]["sha256"],
        "conc_mixed": conc_results[2]["sha256"],
    }

    report: dict[str, Any] = {
        "host": "same-machine comparison only (not portable)",
        "model_version": first_ver,
        "cold_version": cold_ver,
        "rss_cap_mb": tts_vieneu._max_rss_mb(),
        "cold": {
            "total_latency_sec": cold_latency_sec,
            "first_warm_session_total_sec": first_total_sec,
            "model_load_sec": model_load_sec,
            "first_inference_sec": first_inference_sec,
            "sha256": cold_sha,
        },
        "warm": {
            "use_cache": False,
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
        "cache": {
            "use_cache": True,
            "seed_miss_job_sec": cache_miss_sec,
            "hit_p50_ms": cache_hit_p50_ms,
            "hit_latencies_ms": hit_latencies_ms,
            "app_hit_job_sec": app_hit_sec,
            "speedup_vs_warm_p50": round((warm_p50 * 1000.0) / cache_hit_p50_ms, 1) if cache_hit_p50_ms > 0 else None,
            "speedup_vs_cold": round((cold_latency_sec * 1000.0) / cache_hit_p50_ms, 1) if cache_hit_p50_ms > 0 else None,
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
            "output_matches_cold": recovered_sha == cold_sha,
        },
        "cancellation": {
            "code": cancel_code,
            "response_latency_sec": cancel_response_sec,
            "worker_terminated": True,
        },
    }
    report_path = out_dir / "report.json"
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR)
    args = parser.parse_args()
    report = run_benchmark(args.out)
    print(
        f"cold={report['cold']['total_latency_sec']}s "
        f"(load={report['cold']['model_load_sec']}s, infer={report['cold']['first_inference_sec']}s) "
        f"warm_p50={report['warm']['p50_sec']}s warm_p95={report['warm']['p95_sec']}s "
        f"cache_hit_p50={report['cache']['hit_p50_ms']}ms "
        f"peak_rss={report['resources']['peak_rss_mb']}MiB "
        f"idle_rss={report['resources']['retained_idle_rss_mb']}MiB "
        f"determinism={report['determinism']['vi_all_identical'] and report['determinism']['mixed_all_identical']} "
        f"cancel={report['cancellation']['response_latency_sec']}s "
        f"recovery={report['crash_recovery']['recovery_total_sec']}s"
    )
    print(f"wrote {args.out / 'report.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

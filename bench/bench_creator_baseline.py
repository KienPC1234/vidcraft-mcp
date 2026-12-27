"""Creator Experience Baseline Benchmark Harness (Phase P00).

Measures real end-to-end MCP stdio server latency, schema footprint,
editing/preview/export timings (distinguishing cold and warm cache states),
call counts, failure rates, and peak RSS on deterministic generated media.

Usage::

    uv run --no-sync python bench/bench_creator_baseline.py
    uv run --no-sync python bench/bench_creator_baseline.py --quick --out /tmp/creator_bench.json
    uv run --no-sync python bench/bench_creator_baseline.py --samples 3 --out /tmp/creator_bench.json
"""
from __future__ import annotations

import argparse
import asyncio
import datetime
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.fixtures.creator_fixtures import generate_test_video  # noqa: E402
from vidcraft.config.diagnostics import ffmpeg_caps, hardware  # noqa: E402
from vidcraft.settings import Settings  # noqa: E402


def _git_commit() -> str:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=10,
            shell=False,
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
    except Exception:  # noqa: BLE001
        pass
    return "unknown"


def _cpu_model() -> str:
    try:
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "unknown"


def _available_ram_mb() -> float | None:
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemAvailable:"):
                kb = int(line.split()[1])
                return round(kb / 1024.0, 1)
    except (OSError, ValueError, IndexError):
        pass
    return None


def _peak_rss_mb() -> dict[str, float | None]:
    try:
        import resource

        divisor = 1024.0 * 1024.0 if sys.platform == "darwin" else 1024.0
        self_rss = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / divisor, 2)
        child_rss = round(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / divisor, 2)
        return {"client_peak_rss_mb": self_rss, "child_peak_rss_mb": child_rss}
    except Exception:  # noqa: BLE001
        return {"client_peak_rss_mb": None, "child_peak_rss_mb": None}


def _extract_payload(res: Any) -> dict[str, Any]:
    sc = getattr(res, "structured_content", None)
    if sc is None:
        sc = getattr(res, "structuredContent", None)
    if isinstance(sc, dict):
        return sc
    content = getattr(res, "content", None) or []
    for item in content:
        if getattr(item, "type", None) == "text":
            try:
                parsed = json.loads(str(getattr(item, "text", "")))
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                continue
    return {"ok": False, "error": {"code": "PARSE", "message": "Unparseable MCP response"}}


async def _call_tool(
    session: ClientSession,
    stats: dict[str, int],
    name: str,
    args: dict[str, Any],
) -> tuple[dict[str, Any], float]:
    t0 = time.perf_counter()
    res = await session.call_tool(name, args)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    stats["calls"] += 1
    payload = _extract_payload(res)
    if not payload.get("ok"):
        stats["failures"] += 1
    return payload, elapsed_ms


async def _wait_for_job(
    session: ClientSession,
    stats: dict[str, int],
    project_id: str,
    initial_payload: dict[str, Any],
    *,
    timeout_s: float = 180.0,
) -> tuple[dict[str, Any], float]:
    data = initial_payload.get("data") or {}
    if data.get("cache_hit") and "job" not in data and "job_id" not in data:
        return initial_payload, 0.0
    job = data.get("job") or {}
    job_id = str(data.get("job_id") or job.get("job_id") or "")
    if not job_id:
        return initial_payload, 0.0

    deadline = time.monotonic() + timeout_s
    t_poll = 0.0
    while True:
        status = str(job.get("status") or "")
        if status in ("completed", "done"):
            return {"ok": True, "data": {"job": job}}, t_poll
        if status in ("failed", "cancelled"):
            stats["failures"] += 1
            return {"ok": False, "data": {"job": job}}, t_poll
        if time.monotonic() >= deadline:
            stats["failures"] += 1
            return {"ok": False, "error": {"code": "TIMEOUT", "message": f"Job {job_id} timed out"}}, t_poll
        res, dt = await _call_tool(
            session,
            stats,
            "job_get",
            {"project_id": project_id, "job_id": job_id, "wait_ms": 15000},
        )
        t_poll += dt
        if not res.get("ok"):
            return res, t_poll
        job = (res.get("data") or {}).get("job") or {}


async def _run_single_sample(
    sample_idx: int,
    work_root: Path,
    *,
    width: int,
    height: int,
    fps: int,
    duration_sec: float,
) -> dict[str, Any]:
    sample_dir = work_root / f"sample_{sample_idx}"
    ws_dir = sample_dir / "workspace"
    media_dir = sample_dir / "media"
    ws_dir.mkdir(parents=True, exist_ok=True)
    media_dir.mkdir(parents=True, exist_ok=True)

    s = Settings(data_dir=ws_dir, allowed_roots=(ws_dir.resolve(), media_dir.resolve()))
    clip_a = generate_test_video(
        s, media_dir / "clip_a.mp4", source="testsrc2", width=width, height=height, fps=fps, duration_sec=duration_sec,
    )
    clip_b = generate_test_video(
        s, media_dir / "clip_b.mp4", source="smptebars", width=width, height=height, fps=fps, duration_sec=duration_sec,
    )

    env = dict(os.environ)
    env["VIDCRAFT_WORKSPACE"] = str(ws_dir.resolve())
    env["VIDCRAFT_ALLOWED_ROOTS"] = f"{ws_dir.resolve()}{os.pathsep}{media_dir.resolve()}"

    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "vidcraft.mcp.server"],
        env=env,
    )
    stats = {"calls": 0, "failures": 0}
    metrics_ms: dict[str, float] = {}
    schema_summary: dict[str, Any] = {}

    t_start = time.perf_counter()
    async with stdio_client(server_params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            metrics_ms["server_startup_ms"] = round((time.perf_counter() - t_start) * 1000.0, 2)

            t0 = time.perf_counter()
            tools_resp = await session.list_tools()
            metrics_ms["mcp_tool_discovery_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)

            per_tool: dict[str, dict[str, int]] = {}
            schema_bytes = 0
            desc_bytes = 0
            total_payload_bytes = 0
            for tool in sorted(tools_resp.tools, key=lambda item: item.name):
                raw_schema = (
                    getattr(tool, "input_schema", None)
                    if getattr(tool, "input_schema", None) is not None
                    else getattr(tool, "inputSchema", None)
                ) or {}
                s_len = len(json.dumps(raw_schema, ensure_ascii=False).encode("utf-8"))
                d_len = len((tool.description or "").encode("utf-8"))
                full_len = len(json.dumps(tool.model_dump(mode="json"), ensure_ascii=False).encode("utf-8"))
                schema_bytes += s_len
                desc_bytes += d_len
                total_payload_bytes += full_len
                per_tool[tool.name] = {
                    "schema_bytes": s_len,
                    "description_bytes": d_len,
                    "total_bytes": full_len,
                }
            schema_summary = {
                "tool_count": len(tools_resp.tools),
                "input_schema_bytes": schema_bytes,
                "description_bytes": desc_bytes,
                "total_payload_bytes": total_payload_bytes,
                "per_tool": per_tool,
            }

            # 1. Project create
            res, dt = await _call_tool(
                session, stats, "project_create",
                {"inp": {"name": f"Creator Bench {sample_idx}", "profile": "youtube_landscape", "media_mode": "copy"}},
            )
            if not res.get("ok"):
                raise RuntimeError(f"project_create failed: {res}")
            metrics_ms["project_create_ms"] = round(dt, 2)
            project_id = res["data"]["project_id"]
            rev = int(res["data"]["revision"])

            # 2. Asset ingest (2 clips)
            res_a, dt_a = await _call_tool(
                session, stats, "asset_ingest", {"inp": {"project_id": project_id, "path": str(clip_a)}},
            )
            res_b, dt_b = await _call_tool(
                session, stats, "asset_ingest", {"inp": {"project_id": project_id, "path": str(clip_b)}},
            )
            if not (res_a.get("ok") and res_b.get("ok")):
                raise RuntimeError(f"asset_ingest failed: {res_a} / {res_b}")
            metrics_ms["asset_ingest_ms"] = round(dt_a + dt_b, 2)
            aid_a = res_a["data"]["asset"]["asset_id"]
            aid_b = res_b["data"]["asset"]["asset_id"]

            # 3. Timeline dry-run + commit
            frames_each = max(15, round(duration_sec * fps))
            ops = [
                {"op": "insert_clip", "track_id": "V1", "asset_id": aid_a, "duration_frames": frames_each},
                {"op": "insert_clip", "track_id": "V1", "asset_id": aid_b, "duration_frames": frames_each},
            ]
            req_id = f"bench-{uuid.uuid4().hex[:12]}"
            dry_res, dt_dry = await _call_tool(
                session, stats, "timeline_patch",
                {"inp": {"project_id": project_id, "base_revision": rev, "ops": ops, "request_id": req_id, "dry_run": True}},
            )
            if not dry_res.get("ok"):
                raise RuntimeError(f"timeline_patch dry_run failed: {dry_res}")
            metrics_ms["timeline_dry_run_ms"] = round(dt_dry, 2)

            commit_res, dt_commit = await _call_tool(
                session, stats, "timeline_patch",
                {"inp": {"project_id": project_id, "base_revision": rev, "ops": ops, "request_id": req_id, "dry_run": False}},
            )
            if not commit_res.get("ok"):
                raise RuntimeError(f"timeline_patch commit failed: {commit_res}")
            metrics_ms["timeline_commit_ms"] = round(dt_commit, 2)
            rev = int(commit_res["revision"])

            # 4. Frame preview (cold vs warm)
            prev_cold, dt_prev_cold = await _call_tool(
                session, stats, "preview",
                {"inp": {"project_id": project_id, "revision": rev, "frame": 5, "quality": "standard"}},
            )
            if not prev_cold.get("ok"):
                raise RuntimeError(f"frame preview cold failed: {prev_cold}")
            metrics_ms["frame_preview_cold_ms"] = round(dt_prev_cold, 2)

            prev_warm, dt_prev_warm = await _call_tool(
                session, stats, "preview",
                {"inp": {"project_id": project_id, "revision": rev, "frame": 5, "quality": "standard"}},
            )
            if not prev_warm.get("ok"):
                raise RuntimeError(f"frame preview warm failed: {prev_warm}")
            metrics_ms["frame_preview_warm_ms"] = round(dt_prev_warm, 2)

            # 5. Render preview (cold vs warm)
            t_rp0 = time.perf_counter()
            rp_sub, _ = await _call_tool(
                session, stats, "render_preview", {"project_id": project_id, "revision": rev},
            )
            rp_done, _ = await _wait_for_job(session, stats, project_id, rp_sub)
            if not rp_done.get("ok"):
                raise RuntimeError(f"render_preview cold failed: {rp_done}")
            metrics_ms["render_preview_cold_ms"] = round((time.perf_counter() - t_rp0) * 1000.0, 2)

            t_rpw = time.perf_counter()
            rp_warm_sub, _ = await _call_tool(
                session, stats, "render_preview", {"project_id": project_id, "revision": rev},
            )
            rp_warm_done, _ = await _wait_for_job(session, stats, project_id, rp_warm_sub)
            if not rp_warm_done.get("ok"):
                raise RuntimeError(f"render_preview warm failed: {rp_warm_done}")
            metrics_ms["render_preview_warm_ms"] = round((time.perf_counter() - t_rpw) * 1000.0, 2)

            # 6. QA inspect + Render export (cold vs warm)
            qa_res, _ = await _call_tool(
                session, stats, "qa_inspect",
                {"inp": {"project_id": project_id, "revision": rev, "strict": True}},
            )
            if not qa_res.get("ok"):
                raise RuntimeError(f"qa_inspect failed: {qa_res}")
            review_token = (qa_res.get("data") or {}).get("review_token")

            t_ex0 = time.perf_counter()
            ex_sub, _ = await _call_tool(
                session, stats, "render_export",
                {
                    "project_id": project_id,
                    "revision": rev,
                    "strict": True,
                    "review_token": review_token,
                    "preset": "veryfast",
                },
            )
            ex_done, _ = await _wait_for_job(session, stats, project_id, ex_sub)
            if not ex_done.get("ok"):
                raise RuntimeError(f"render_export cold failed: {ex_done}")
            metrics_ms["render_export_cold_ms"] = round((time.perf_counter() - t_ex0) * 1000.0, 2)

            t_exw = time.perf_counter()
            ex_warm_sub, _ = await _call_tool(
                session, stats, "render_export",
                {
                    "project_id": project_id,
                    "revision": rev,
                    "strict": True,
                    "review_token": review_token,
                    "preset": "veryfast",
                },
            )
            ex_warm_done, _ = await _wait_for_job(session, stats, project_id, ex_warm_sub)
            if not ex_warm_done.get("ok"):
                raise RuntimeError(f"render_export warm failed: {ex_warm_done}")
            metrics_ms["render_export_warm_ms"] = round((time.perf_counter() - t_exw) * 1000.0, 2)

            # 7. Caption edit to preview latency
            cap_ops = [
                {
                    "op": "add_text",
                    "track_id": "T1",
                    "text": "Xin chào Đà Lạt",
                    "start_frame": 0,
                    "duration_frames": frames_each,
                    "style_id": "caption.punchy_vi",
                    "lang": "vi",
                },
            ]
            cap_req = f"bench-cap-{uuid.uuid4().hex[:12]}"
            t_cap0 = time.perf_counter()
            cap_dry, _ = await _call_tool(
                session, stats, "timeline_patch",
                {"inp": {"project_id": project_id, "base_revision": rev, "ops": cap_ops, "request_id": cap_req, "dry_run": True}},
            )
            cap_commit, _ = await _call_tool(
                session, stats, "timeline_patch",
                {"inp": {"project_id": project_id, "base_revision": rev, "ops": cap_ops, "request_id": cap_req, "dry_run": False}},
            )
            if not (cap_dry.get("ok") and cap_commit.get("ok")):
                raise RuntimeError(f"caption patch failed: {cap_dry} / {cap_commit}")
            cap_rev = int(cap_commit["revision"])
            cap_prev, _ = await _call_tool(
                session, stats, "preview",
                {"inp": {"project_id": project_id, "revision": cap_rev, "frame": 5, "quality": "standard"}},
            )
            if not cap_prev.get("ok"):
                raise RuntimeError(f"caption preview failed: {cap_prev}")
            metrics_ms["caption_edit_to_preview_ms"] = round((time.perf_counter() - t_cap0) * 1000.0, 2)

    failure_rate = round(stats["failures"] / max(1, stats["calls"]), 4)
    return {
        "sample_index": sample_idx,
        "cache_state": {
            "initial": "cold",
            "warm_steps": ["frame_preview_warm_ms", "render_preview_warm_ms", "render_export_warm_ms"],
        },
        "mcp_schema": schema_summary,
        "metrics_ms": metrics_ms,
        "mcp_calls_count": stats["calls"],
        "mcp_failures_count": stats["failures"],
        "failure_rate": failure_rate,
    }


def run_benchmark(
    *,
    samples: int = 1,
    quick: bool = False,
    out_path: Path | None = None,
) -> dict[str, Any]:
    """Run the creator baseline benchmark and return + write the JSON report."""
    if samples < 1:
        raise ValueError("samples must be >= 1")
    width, height, fps, duration_sec = (320, 180, 15, 1.0) if quick else (640, 360, 30, 2.0)

    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S")
    bench_root = Path(os.environ.get("VIDCRAFT_BENCH_DIR") or tempfile.gettempdir()).resolve()
    bench_root.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix=f"vidcraft-creator-bench-{stamp}-", dir=bench_root))

    probe_settings = Settings(data_dir=work_dir / "probe_ws")
    ff_caps = ffmpeg_caps(probe_settings)
    hw = hardware()

    sample_results: list[dict[str, Any]] = []
    for idx in range(samples):
        sample_results.append(
            asyncio.run(
                _run_single_sample(
                    idx,
                    work_dir,
                    width=width,
                    height=height,
                    fps=fps,
                    duration_sec=duration_sec,
                )
            )
        )

    metric_keys = list(sample_results[0]["metrics_ms"].keys())
    summary_ms: dict[str, dict[str, float]] = {}
    for key in metric_keys:
        vals = [float(item["metrics_ms"][key]) for item in sample_results]
        summary_ms[key] = {
            "median_ms": round(statistics.median(vals), 2),
            "min_ms": round(min(vals), 2),
            "max_ms": round(max(vals), 2),
        }

    schema_meta = {
        k: v
        for k, v in sample_results[0]["mcp_schema"].items()
        if k != "per_tool"
    }
    rss_info = _peak_rss_mb()
    report: dict[str, Any] = {
        "benchmark": "bench_creator_baseline",
        "schema_version": 1,
        "metadata": {
            "git_commit": _git_commit(),
            "os": f"{platform.system()} {platform.release()}",
            "platform": platform.platform(),
            "python_version": sys.version.split()[0],
            "ffmpeg_version": ff_caps.get("version", "unknown"),
            "libass": bool(ff_caps.get("libass")),
            "cpu": _cpu_model(),
            "cpu_count": os.cpu_count() or 0,
            "gpu": hw.get("gpu", {"hint": "none_detected"}),
            "available_ram_mb": _available_ram_mb(),
            "client_peak_rss_mb": rss_info["client_peak_rss_mb"],
            "child_peak_rss_mb": rss_info["child_peak_rss_mb"],
            "input_media_characteristics": {
                "clip_count": 2,
                "width": width,
                "height": height,
                "fps": fps,
                "duration_sec_per_clip": duration_sec,
                "quick_mode": quick,
                "caption_script": "vi",
            },
            "cache_state": "fresh_workspace_cold_then_warm",
            "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "samples": samples,
        },
        "mcp_schema": schema_meta,
        "mcp_schema_per_tool": sample_results[0]["mcp_schema"]["per_tool"],
        "summary_ms": summary_ms,
        "mcp_calls_count_median": round(
            statistics.median([item["mcp_calls_count"] for item in sample_results]), 2
        ),
        "failure_rate_max": max(item["failure_rate"] for item in sample_results),
        "samples": sample_results,
        "work_dir": str(work_dir),
    }

    target = Path(out_path) if out_path else work_dir / "creator_baseline_report.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    report["report_path"] = str(target)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=1, help="Number of full benchmark samples")
    parser.add_argument("--quick", action="store_true", help="Use smaller 320x180 1s clips for fast runs")
    parser.add_argument("--out", type=Path, default=None, help="Output JSON report path")
    args = parser.parse_args()
    report = run_benchmark(samples=args.samples, quick=args.quick, out_path=args.out)
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()

def compare_reports(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
    *,
    metrics: list[str] | None = None,
) -> dict[str, Any]:
    """Deterministic comparison helper against a recorded P00 baseline report.

    Pure function; it never invents numbers. It compares medians from
    ``summary_ms`` when available (falling back to one-sample ``metrics_ms``),
    reports absolute/percent deltas and ``improved`` flags using the documented
    direction ``lower_is_better`` for latency metrics. Missing metrics are
    listed explicitly rather than treated as zero.
    """
    def _metric_map(report: dict[str, Any]) -> dict[str, float]:
        out: dict[str, float] = {}
        summary = report.get("summary_ms") or {}
        if isinstance(summary, dict) and summary:
            for key, row in summary.items():
                if isinstance(row, dict) and row.get("median_ms") is not None:
                    try:
                        out[str(key)] = float(row["median_ms"])
                    except (TypeError, ValueError):
                        continue
        samples = report.get("samples") or []
        if samples and isinstance(samples[0], dict):
            for key, val in (samples[0].get("metrics_ms") or {}).items():
                out.setdefault(str(key), float(val))
        return out

    base_map = _metric_map(baseline)
    cand_map = _metric_map(candidate)
    keys = metrics if metrics is not None else sorted(set(base_map) | set(cand_map))
    compared: dict[str, Any] = {}
    missing: list[str] = []
    for key in keys:
        if key not in base_map or key not in cand_map:
            missing.append(key)
            continue
        b, c = base_map[key], cand_map[key]
        delta = round(c - b, 2)
        pct = round((delta / b * 100.0), 2) if b != 0 else None
        compared[key] = {
            "baseline_ms": round(b, 2),
            "candidate_ms": round(c, 2),
            "delta_ms": delta,
            "delta_pct": pct,
            "direction": "lower_is_better",
            "improved": bool(c < b),
        }
    schema_base = (baseline.get("mcp_schema") or {})
    schema_cand = (candidate.get("mcp_schema") or {})
    schema_delta = {}
    for key in ("tool_count", "input_schema_bytes", "description_bytes", "total_payload_bytes"):
        if key in schema_base or key in schema_cand:
            bval = schema_base.get(key)
            cval = schema_cand.get(key)
            if bval is None or cval is None:
                continue
            schema_delta[key] = {
                "baseline": bval, "candidate": cval,
                "delta": (cval - bval) if isinstance(bval, (int, float)) and isinstance(cval, (int, float)) else None,
            }
    return {
        "baseline_benchmark": baseline.get("benchmark", "unknown"),
        "candidate_benchmark": candidate.get("benchmark", "unknown"),
        "baseline_metadata": {
            "git_commit": (baseline.get("metadata") or {}).get("git_commit"),
            "timestamp_utc": (baseline.get("metadata") or {}).get("timestamp_utc"),
        },
        "candidate_metadata": {
            "git_commit": (candidate.get("metadata") or {}).get("git_commit"),
            "timestamp_utc": (candidate.get("metadata") or {}).get("timestamp_utc"),
        },
        "metrics": compared,
        "missing_metrics": missing,
        "schema": schema_delta,
        "failure_rate_max": {
            "baseline": baseline.get("failure_rate_max"),
            "candidate": candidate.get("failure_rate_max"),
        },
    }

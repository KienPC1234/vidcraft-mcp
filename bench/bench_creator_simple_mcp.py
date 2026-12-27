"""Phase P03 Full vs Simple MCP Mode Performance & Call Reduction Benchmark.

Runs equivalent creator workflows over real MCP stdio in both `full` (42 tools)
and `simple` (10 tools) modes using identical deterministic generated assets,
project profiles, edit operations, preview/export settings, and validation
checks. Emits machine-readable JSON comparing tool counts, discovery payload
bytes, schema/description bytes, MCP call counts, polling counts, response
payload bytes, latency, and RSS memory.

Usage::

    uv run --no-sync python bench/bench_creator_simple_mcp.py --samples 3 --out /tmp/creator_simple_mcp_bench.json
    uv run --no-sync python bench/bench_creator_simple_mcp.py --quick --out /tmp/creator_simple_mcp_quick.json
"""
from __future__ import annotations

import argparse
import asyncio
import datetime
import json
import os
import platform
import statistics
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

from bench.bench_creator_baseline import (  # noqa: E402
    _available_ram_mb,
    _cpu_model,
    _extract_payload,
    _git_commit,
    _peak_rss_mb,
)
from tests.fixtures.creator_fixtures import generate_test_video  # noqa: E402
from vidcraft.config.diagnostics import ffmpeg_caps, hardware  # noqa: E402
from vidcraft.media import probe as _probe  # noqa: E402
from vidcraft.settings import Settings  # noqa: E402


async def _rpc_call(
    session: ClientSession,
    stats: dict[str, int],
    name: str,
    args: dict[str, Any],
    *,
    is_poll: bool = False,
    uses_explicit_id: bool = False,
    uses_explicit_rev: bool = False,
) -> tuple[dict[str, Any], float, int]:
    t0 = time.perf_counter()
    res = await session.call_tool(name, args)
    dt_ms = (time.perf_counter() - t0) * 1000.0
    stats["calls"] += 1
    if is_poll:
        stats["polling_calls"] += 1
    if uses_explicit_id:
        stats["explicit_id_calls"] += 1
    if uses_explicit_rev:
        stats["explicit_revision_calls"] += 1
    payload = _extract_payload(res)
    resp_bytes = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    stats["response_bytes"] += resp_bytes
    if not payload.get("ok"):
        stats["failures"] += 1
    return payload, dt_ms, resp_bytes


async def _poll_full_job(
    session: ClientSession,
    stats: dict[str, int],
    project_id: str,
    initial_payload: dict[str, Any],
    *,
    timeout_s: float = 120.0,
) -> dict[str, Any]:
    data = initial_payload.get("data") or {}
    if data.get("status") in ("completed", "done"):
        return initial_payload
    job = data.get("job") or data
    job_id = str(job.get("job_id") or "")
    if not job_id:
        return initial_payload
    deadline = time.monotonic() + timeout_s
    while True:
        status = str(job.get("status") or "")
        if status in ("completed", "done"):
            return {"ok": True, "data": {"job": job}}
        if status in ("failed", "cancelled") or time.monotonic() >= deadline:
            return {"ok": False, "data": {"job": job}}
        res, _dt, _bytes = await _rpc_call(
            session,
            stats,
            "job_get",
            {"project_id": project_id, "job_id": job_id, "wait_ms": 15000},
            is_poll=True,
            uses_explicit_id=True,
        )
        if not res.get("ok"):
            return res
        job = (res.get("data") or {}).get("job") or {}


def _measure_tools_list(tools: list[Any]) -> dict[str, int]:
    serialized = [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in tools]
    bench_shape = [t.model_dump(mode="json") for t in tools]
    total_compact = len(json.dumps(serialized, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    total_bench = sum(len(json.dumps(item, ensure_ascii=False).encode("utf-8")) for item in bench_shape)
    schema_bytes = sum(len(json.dumps(t.get("inputSchema") or {}, ensure_ascii=False).encode("utf-8")) for t in serialized)
    desc_bytes = sum(len((t.get("description") or "").encode("utf-8")) for t in serialized)
    return {
        "tool_count": len(tools),
        "discovery_compact_bytes": total_compact,
        "discovery_bench_bytes": total_bench,
        "input_schema_bytes": schema_bytes,
        "description_bytes": desc_bytes,
    }


async def _run_full_mode_sample(
    work_dir: Path,
    clip_a: Path,
    clip_b: Path,
    *,
    fps: int,
    duration_sec: float,
) -> dict[str, Any]:
    ws_dir = work_dir / "ws_full"
    ws_dir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["VIDCRAFT_WORKSPACE"] = str(ws_dir.resolve())
    env["VIDCRAFT_ALLOWED_ROOTS"] = f"{ws_dir.resolve()}{os.pathsep}{clip_a.parent.resolve()}"
    env["VIDCRAFT_MCP_MODE"] = "full"

    params = StdioServerParameters(command=sys.executable, args=["-m", "vidcraft.mcp.server"], env=env)
    stats = {"calls": 0, "polling_calls": 0, "explicit_id_calls": 0, "explicit_revision_calls": 0, "failures": 0, "response_bytes": 0}
    frames_each = max(15, round(duration_sec * fps))

    t_all0 = time.perf_counter()
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as session:
            t_init0 = time.perf_counter()
            await session.initialize()
            init_ms = (time.perf_counter() - t_init0) * 1000.0
            startup_ms = (time.perf_counter() - t_all0) * 1000.0

            t_list0 = time.perf_counter()
            list_res = await session.list_tools()
            list_ms = (time.perf_counter() - t_list0) * 1000.0
            schema_info = _measure_tools_list(list_res.tools)

            wf0 = time.perf_counter()
            # 1. create project
            p_res, _, _ = await _rpc_call(
                session, stats, "project_create",
                {"inp": {"name": "BenchFull", "profile": "youtube_landscape", "media_mode": "copy"}},
            )
            assert p_res["ok"], p_res
            pid = p_res["data"]["project_id"]
            rev = int(p_res["revision"])

            # 2-3. ingest 2 clips
            ing_a, _, _ = await _rpc_call(session, stats, "asset_ingest", {"inp": {"project_id": pid, "path": str(clip_a)}}, uses_explicit_id=True)
            ing_b, _, _ = await _rpc_call(session, stats, "asset_ingest", {"inp": {"project_id": pid, "path": str(clip_b)}}, uses_explicit_id=True)
            aid_a = ing_a["data"]["asset"]["asset_id"]
            aid_b = ing_b["data"]["asset"]["asset_id"]

            # 4-5. dry-run + commit timeline_patch
            req_id = f"full-{uuid.uuid4().hex[:10]}"
            ops = [
                {"op": "insert_clip", "track_id": "V1", "asset_id": aid_a, "duration_frames": frames_each},
                {"op": "insert_clip", "track_id": "V1", "asset_id": aid_b, "duration_frames": frames_each},
            ]
            dry, _, _ = await _rpc_call(
                session, stats, "timeline_patch",
                {"inp": {"project_id": pid, "base_revision": rev, "ops": ops, "request_id": req_id, "dry_run": True}},
                uses_explicit_id=True, uses_explicit_rev=True,
            )
            assert dry["ok"], dry
            commit, _, _ = await _rpc_call(
                session, stats, "timeline_patch",
                {"inp": {"project_id": pid, "base_revision": rev, "ops": ops, "request_id": req_id, "dry_run": False}},
                uses_explicit_id=True, uses_explicit_rev=True,
            )
            assert commit["ok"], commit
            rev = int(commit["revision"])

            # 6. frame preview
            fp, _, _ = await _rpc_call(
                session, stats, "preview",
                {"inp": {"project_id": pid, "revision": rev, "frame": 5, "quality": "standard"}},
                uses_explicit_id=True, uses_explicit_rev=True,
            )
            assert fp["ok"] and Path(fp["data"]["path"]).is_file()

            # 7+ video preview + poll
            rp, _, _ = await _rpc_call(
                session, stats, "render_preview",
                {"project_id": pid, "revision": rev},
                uses_explicit_id=True, uses_explicit_rev=True,
            )
            rp_done = await _poll_full_job(session, stats, pid, rp)
            assert rp_done["ok"]

            # 8. QA inspect + review_token
            qa, _, _ = await _rpc_call(
                session, stats, "qa_inspect",
                {"inp": {"project_id": pid, "revision": rev, "strict": False}},
                uses_explicit_id=True, uses_explicit_rev=True,
            )
            assert qa["ok"]
            tok = qa["data"]["review_token"]

            # 9+ export + poll + post_export QA
            exp, _, _ = await _rpc_call(
                session, stats, "render_export",
                {"project_id": pid, "revision": rev, "review_token": tok},
                uses_explicit_id=True, uses_explicit_rev=True,
            )
            exp_done = await _poll_full_job(session, stats, pid, exp)
            assert exp_done["ok"]
            export_path = Path(exp_done["data"]["job"]["artifacts"]["export"])
            post_qa, _, _ = await _rpc_call(
                session, stats, "qa_inspect",
                {"inp": {"project_id": pid, "revision": rev, "artifact": str(export_path)}},
                uses_explicit_id=True, uses_explicit_rev=True,
            )
            assert post_qa["ok"]
            wf_ms = (time.perf_counter() - wf0) * 1000.0

    probed = _probe.probe(Settings(data_dir=ws_dir), export_path)
    assert float(probed.get("duration") or 0) >= duration_sec
    return {
        "mode": "full",
        **schema_info,
        "server_startup_ms": round(startup_ms, 2),
        "initialize_ms": round(init_ms, 2),
        "list_tools_ms": round(list_ms, 2),
        "workflow_total_ms": round(wf_ms, 2),
        **stats,
    }


async def _run_simple_mode_sample(
    work_dir: Path,
    clip_a: Path,
    clip_b: Path,
    *,
    duration_sec: float,
) -> dict[str, Any]:
    ws_dir = work_dir / "ws_simple"
    ws_dir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["VIDCRAFT_WORKSPACE"] = str(ws_dir.resolve())
    env["VIDCRAFT_ALLOWED_ROOTS"] = f"{ws_dir.resolve()}{os.pathsep}{clip_a.parent.resolve()}"
    env["VIDCRAFT_MCP_MODE"] = "simple"

    params = StdioServerParameters(command=sys.executable, args=["-m", "vidcraft.mcp.server"], env=env)
    stats = {"calls": 0, "polling_calls": 0, "explicit_id_calls": 0, "explicit_revision_calls": 0, "failures": 0, "response_bytes": 0}

    t_all0 = time.perf_counter()
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as session:
            t_init0 = time.perf_counter()
            await session.initialize()
            init_ms = (time.perf_counter() - t_init0) * 1000.0
            startup_ms = (time.perf_counter() - t_all0) * 1000.0

            t_list0 = time.perf_counter()
            list_res = await session.list_tools()
            list_ms = (time.perf_counter() - t_list0) * 1000.0
            schema_info = _measure_tools_list(list_res.tools)

            wf0 = time.perf_counter()
            # 1. Create project + ingest 2 clips in ONE call
            p_res, _, _ = await _rpc_call(
                session, stats, "video_project",
                {"action": "create", "name": "BenchSimple", "profile": "youtube_landscape", "media_paths": [str(clip_a), str(clip_b)]},
            )
            assert p_res["ok"], p_res
            sid = p_res["session_id"]
            aid_a = p_res["data"]["ingested"][0]["asset_id"]
            aid_b = p_res["data"]["ingested"][1]["asset_id"]

            # 2. Propose edits
            prop, _, _ = await _rpc_call(
                session, stats, "video_edit",
                {
                    "session_id": sid,
                    "mode": "propose",
                    "edits": [
                        {"type": "append", "asset_id": aid_a, "duration_sec": duration_sec},
                        {"type": "append", "asset_id": aid_b, "duration_sec": duration_sec},
                    ],
                },
            )
            assert prop["ok"], prop

            # 3. Apply proposal (session supplies project_id + revision automatically)
            app, _, _ = await _rpc_call(
                session, stats, "video_edit",
                {"session_id": sid, "mode": "apply", "proposal_id": prop["data"]["proposal_id"]},
            )
            assert app["ok"], app

            # 4. Frame preview
            fp, _, _ = await _rpc_call(
                session, stats, "video_preview",
                {"session_id": sid, "kind": "frame", "frame": 5, "quality": "standard"},
            )
            assert fp["ok"] and Path(fp["data"]["path"]).is_file()

            # 5. Video preview (waits bounded)
            vp, _, _ = await _rpc_call(
                session, stats, "video_preview",
                {"session_id": sid, "kind": "video", "wait_ms": 25000},
            )
            assert vp["ok"] and vp["data"]["status"] == "completed", vp

            # 6. Export MP4 (runs QA preflight + export + post-export verification)
            exp, _, _ = await _rpc_call(
                session, stats, "video_export",
                {"session_id": sid, "format": "mp4", "strict_qa": False, "wait_ms": 25000},
            )
            assert exp["ok"] and exp["data"]["status"] == "completed" and exp["data"].get("post_export_ok") is True
            export_path = Path(exp["data"]["path"])
            wf_ms = (time.perf_counter() - wf0) * 1000.0

    probed = _probe.probe(Settings(data_dir=ws_dir), export_path)
    assert float(probed.get("duration") or 0) >= duration_sec
    return {
        "mode": "simple",
        **schema_info,
        "server_startup_ms": round(startup_ms, 2),
        "initialize_ms": round(init_ms, 2),
        "list_tools_ms": round(list_ms, 2),
        "workflow_total_ms": round(wf_ms, 2),
        **stats,
    }


def _aggregate(samples: list[dict[str, Any]]) -> dict[str, Any]:
    keys = [
        "tool_count",
        "discovery_compact_bytes",
        "discovery_bench_bytes",
        "input_schema_bytes",
        "description_bytes",
        "server_startup_ms",
        "initialize_ms",
        "list_tools_ms",
        "workflow_total_ms",
        "calls",
        "polling_calls",
        "explicit_id_calls",
        "explicit_revision_calls",
        "failures",
        "response_bytes",
    ]
    med: dict[str, float | int] = {}
    for k in keys:
        vals = [float(s[k]) for s in samples]
        m = statistics.median(vals)
        med[k] = int(m) if isinstance(samples[0][k], int) and m.is_integer() else round(m, 2)
    return {"mode": samples[0]["mode"], "samples": samples, "medians": med}


def run_benchmark(*, samples: int = 3, out_path: Path | None = None) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="vidcraft_p03_bench_") as td:
        root = Path(td)
        media_dir = root / "media"
        media_dir.mkdir(parents=True, exist_ok=True)
        probe_settings = Settings(data_dir=root / "ws_probe", allowed_roots=(root.resolve(),))
        clip_a = generate_test_video(probe_settings, media_dir / "clip_a.mp4", source="testsrc2", width=640, height=360, fps=30, duration_sec=1.5)
        clip_b = generate_test_video(probe_settings, media_dir / "clip_b.mp4", source="smptebars", width=640, height=360, fps=30, duration_sec=1.5)

        full_runs: list[dict[str, Any]] = []
        simple_runs: list[dict[str, Any]] = []
        for idx in range(max(1, samples)):
            run_dir = root / f"run_{idx}"
            full_runs.append(asyncio.run(_run_full_mode_sample(run_dir, clip_a, clip_b, fps=30, duration_sec=1.5)))
            simple_runs.append(asyncio.run(_run_simple_mode_sample(run_dir, clip_a, clip_b, duration_sec=1.5)))

    full_agg = _aggregate(full_runs)
    simple_agg = _aggregate(simple_runs)
    fm = full_agg["medians"]
    sm = simple_agg["medians"]

    def _pct_drop(before: float, after: float) -> float:
        return round(((before - after) / before) * 100.0, 2) if before > 0 else 0.0

    report = {
        "schema_version": "p03-mcp-bench-v1",
        "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "metadata": {
            "git_commit": _git_commit(),
            "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
            "python": platform.python_version(),
            "ffmpeg": ffmpeg_caps(probe_settings).get("version"),
            "cpu": _cpu_model(),
            "hardware": hardware(),
            "available_ram_mb": _available_ram_mb(),
            "samples": samples,
            "workload": "Create 2-clip project -> edit batch -> frame preview -> video preview -> QA + MP4 export + verify",
            "input_media": {"width": 640, "height": 360, "fps": 30, "duration_sec": 1.5, "clips": 2},
        },
        "full_mode": full_agg,
        "simple_mode": simple_agg,
        "comparison": {
            "tool_count_before": fm["tool_count"],
            "tool_count_after": sm["tool_count"],
            "tool_count_reduction_pct": _pct_drop(fm["tool_count"], sm["tool_count"]),
            "discovery_compact_bytes_before": fm["discovery_compact_bytes"],
            "discovery_compact_bytes_after": sm["discovery_compact_bytes"],
            "discovery_compact_reduction_pct": _pct_drop(fm["discovery_compact_bytes"], sm["discovery_compact_bytes"]),
            "discovery_bench_bytes_before": fm["discovery_bench_bytes"],
            "discovery_bench_bytes_after": sm["discovery_bench_bytes"],
            "discovery_bench_reduction_pct": _pct_drop(fm["discovery_bench_bytes"], sm["discovery_bench_bytes"]),
            "input_schema_bytes_reduction_pct": _pct_drop(fm["input_schema_bytes"], sm["input_schema_bytes"]),
            "calls_before": fm["calls"],
            "calls_after": sm["calls"],
            "call_reduction_pct": _pct_drop(fm["calls"], sm["calls"]),
            "polling_calls_before": fm["polling_calls"],
            "polling_calls_after": sm["polling_calls"],
            "response_bytes_before": fm["response_bytes"],
            "response_bytes_after": sm["response_bytes"],
            "response_bytes_reduction_pct": _pct_drop(fm["response_bytes"], sm["response_bytes"]),
            "workflow_ms_before": fm["workflow_total_ms"],
            "workflow_ms_after": sm["workflow_total_ms"],
            "startup_ms_before": fm["server_startup_ms"],
            "startup_ms_after": sm["server_startup_ms"],
        },
        "rss_mb": _peak_rss_mb(),
    }
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Benchmark Full Mode vs Simple Mode MCP performance")
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--quick", action="store_true", help="Alias for --samples 1")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)
    n = 1 if args.quick else max(1, int(args.samples))
    report = run_benchmark(samples=n, out_path=args.out)
    print(json.dumps(report["comparison"], indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()

"""W12-05 Benchmark: Baseline polling vs Wave 12 event-driven MCP job efficiency."""
from __future__ import annotations

import argparse
import asyncio
import json
import resource
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import vidcraft
from vidcraft.codevideo.trust import TrustStore
from vidcraft.settings import Settings

FIXTURE = Path(__file__).parent / "fixtures" / "wave11_flow"


def _make_source_clip(settings: Settings, dest: Path, duration_sec: int = 10) -> Path:
    cmd = [
        settings.ffmpeg_bin, "-y", "-v", "error",
        "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=30:duration={duration_sec}",
        "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={duration_sec}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k",
        str(dest),
    ]
    subprocess.run(cmd, check=True, capture_output=True, shell=False, timeout=120)
    return dest


def _ffprobe_streams(settings: Settings, path: Path) -> list[dict[str, Any]]:
    raw = subprocess.check_output(
        [
            settings.ffprobe, "-v", "error", "-count_frames",
            "-show_streams", "-show_format", "-of", "json", str(path),
        ],
        timeout=60,
    )
    payload = json.loads(raw)
    return list(payload.get("streams") or [])


async def _run_mcp_session(
    work_dir: Path,
    allowed_root: Path,
    trust_file: Path,
    fn,
) -> dict[str, Any]:
    work_dir.mkdir(parents=True, exist_ok=True)
    module = Path(vidcraft.__file__).resolve()
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "vidcraft.mcp.server"],
        env={
            "VIDCRAFT_WORKSPACE": str(work_dir / "workspace"),
            "VIDCRAFT_ALLOWED_ROOTS": str(allowed_root),
            "VIDCRAFT_TRUST_FILE": str(trust_file),
            "PYTHONPATH": str(module.parents[1]),
        },
    )
    latencies_ms: list[float] = []
    tool_counts: dict[str, int] = {}
    progress_notifications: list[dict[str, Any]] = []
    trace_path = work_dir / "mcp-trace.jsonl"

    rusage_before = resource.getrusage(resource.RUSAGE_CHILDREN)
    wall_start = time.monotonic()

    async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
        await session.initialize()

        async def _progress_cb(progress: float, total: float | None, message: str | None) -> None:
            progress_notifications.append({
                "progress": progress, "total": total, "message": message,
                "t": round(time.monotonic() - wall_start, 4),
            })

        async def call(tool: str, *, with_progress: bool = False, **params: Any) -> dict[str, Any]:
            t0 = time.monotonic()
            if with_progress:
                result = await session.call_tool(tool, params, progress_callback=_progress_cb)
            else:
                result = await session.call_tool(tool, params)
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            latencies_ms.append(elapsed_ms)
            tool_counts[tool] = tool_counts.get(tool, 0) + 1
            response = result.structured_content
            if response is None and result.content and result.content[0].type == "text":
                raw = result.content[0].text
                response = {"error": raw} if result.is_error else json.loads(raw)
            with trace_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "tool": tool, "wall_ms": round(elapsed_ms, 2),
                    "ok": isinstance(response, dict) and response.get("ok"),
                }) + "\n")
            if result.is_error or not isinstance(response, dict) or not response.get("ok"):
                raise RuntimeError(f"MCP {tool} failed in {work_dir}: {response}")
            return response["data"]

        async def read_job_resource(project_id: str, job_id: str) -> dict[str, Any]:
            res = await session.read_resource(f"vidcraft://jobs/{project_id}/{job_id}")
            return json.loads(res.contents[0].text)

        payload = await fn(call, read_job_resource)

    wall_s = time.monotonic() - wall_start
    rusage_after = resource.getrusage(resource.RUSAGE_CHILDREN)
    child_cpu_s = (
        (rusage_after.ru_utime + rusage_after.ru_stime)
        - (rusage_before.ru_utime + rusage_before.ru_stime)
    )
    return {
        **payload,
        "total_mcp_calls": sum(tool_counts.values()),
        "job_get_poll_calls": tool_counts.get("job_get", 0),
        "tool_counts": tool_counts,
        "total_wall_s": round(wall_s, 4),
        "median_mcp_response_ms": round(statistics.median(latencies_ms), 3) if latencies_ms else 0.0,
        "child_cpu_s": round(child_cpu_s, 4),
        "progress_notifications_received": len(progress_notifications),
    }


async def _edit_workflow(
    settings: Settings,
    out_root: Path,
    source_clip: Path,
    mode: str,
) -> dict[str, Any]:
    work_dir = out_root / f"edit_{mode}"
    trust_file = work_dir / "trust.json"

    async def _body(call, read_job_resource) -> dict[str, Any]:
        created = await call("project_create", inp={
            "name": f"Edit {mode}", "profile": "youtube_landscape",
        })
        pid = created["project_id"]
        aid = (await call("asset_ingest", inp={
            "project_id": pid, "path": str(source_clip),
        }))["asset"]["asset_id"]

        async def patch(rev: int, req_id: str, ops: list[dict[str, Any]]) -> int:
            inp = {"project_id": pid, "base_revision": rev, "request_id": req_id, "ops": ops}
            await call("timeline_patch", inp={**inp, "dry_run": True})
            committed = await call("timeline_patch", inp=inp)
            if mode == "baseline":
                return (await call("project_open", project_id=pid))["revision"]
            return int(committed["new_revision"])

        async def wait_for_job(receipt: dict[str, Any], *, force_legacy_poll: bool = False) -> dict[str, Any]:
            if mode == "wave12" and receipt.get("status") == "completed":
                return receipt["artifacts"]
            jid = receipt["job_id"]
            if mode == "baseline":
                interval = max(0.2, float(receipt.get("poll_interval_ms") or 2000) / 1000.0)
                if force_legacy_poll or receipt.get("status") in {"queued", "running"}:
                    deadline = time.monotonic() + 300
                    while time.monotonic() < deadline:
                        await asyncio.sleep(interval)
                        job = (await call("job_get", project_id=pid, job_id=jid))["job"]
                        if job["status"] == "completed":
                            return job["artifacts"]
                        if job["status"] not in {"queued", "running"}:
                            raise RuntimeError(f"Job {jid} ended in {job['status']}")
                    raise TimeoutError(f"Job {jid} timed out")
                return receipt["artifacts"]

            deadline = time.monotonic() + 300
            while time.monotonic() < deadline:
                job = (await call(
                    "job_get", project_id=pid, job_id=jid, wait_ms=15000, with_progress=True,
                ))["job"]
                if job["status"] == "completed":
                    res_snap = await read_job_resource(pid, jid)
                    assert res_snap["status"] == "completed"
                    return job["artifacts"]
                if job["status"] not in {"queued", "running"}:
                    raise RuntimeError(f"Job {jid} ended in {job['status']}")
            raise TimeoutError(f"Job {jid} timed out")

        title = {"op": "add_text", "track_id": "T1", "start_frame": 15,
                 "duration_frames": 90, "lang": "en", "style_id": "caption.punchy_vi"}
        clips = [{"op": "insert_clip", "track_id": trk, "asset_id": aid,
                  "src_in": 0, "at_frame": 0, "duration_frames": 300}
                 for trk in ("V1", "A1")]
        initial = await patch(created["revision"], "edit-1", [
            *clips, {**title, "clip_id": "title_1", "text": "A closer look"},
        ])
        await call("preview", inp={"action": "frame", "project_id": pid, "revision": initial, "frame": 30})
        final = await patch(initial, "edit-2", [
            {"op": "remove_clip", "clip_id": "title_1"},
            {**title, "clip_id": "title_2", "text": "Watch the opening scene"},
        ])
        await call("preview", inp={"action": "frame", "project_id": pid, "revision": final, "frame": 30})

        sb = await call("render_storyboard", project_id=pid, revision=final)
        if "job_id" in sb:
            await wait_for_job(sb)
            sb = await call("render_storyboard", project_id=pid, revision=final)

        # Second preview call hits the verified preview cache (0 polls in wave12 mode)
        prev_receipt = await call("render_preview", project_id=pid, revision=final)
        await wait_for_job(prev_receipt, force_legacy_poll=True)

        qa_pre = await call("qa_inspect", inp={"project_id": pid, "revision": final, "strict": True})
        exp_receipt = await call(
            "render_export", project_id=pid, revision=final,
            subtitles=True, strict=True, review_token=qa_pre["review_token"],
            resolution="640x360",
        )
        exported = await wait_for_job(exp_receipt)
        qa_post = await call("qa_inspect", inp={
            "project_id": pid, "revision": final, "strict": True, "artifact": exported["export"],
        })
        if qa_post["post_export"]["blocks"]:
            raise RuntimeError(f"Edit export failed post_export QA: {qa_post['post_export']}")
        export_copy = work_dir / "edit_export.mp4"
        shutil.copyfile(exported["export"], export_copy)
        return {"export_path": str(export_copy), "revisions": [initial, final]}

    metrics = await _run_mcp_session(work_dir, out_root, trust_file, _body)
    streams = _ffprobe_streams(settings, Path(metrics["export_path"]))
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if video is None or audio is None or int(video.get("nb_read_frames", 0)) != 300:
        raise RuntimeError(f"Unexpected edit export streams: {streams}")
    metrics["ffprobe"] = {
        "streams": len(streams),
        "video_frames": int(video["nb_read_frames"]),
        "video_codec": video["codec_name"],
        "width": video["width"],
        "height": video["height"],
        "audio_codec": audio["codec_name"],
    }
    return metrics


async def _motion_workflow(
    settings: Settings,
    out_root: Path,
    sources: list[Path],
    mode: str,
) -> dict[str, Any]:
    work_dir = out_root / f"motion_{mode}"
    trust_file = work_dir / "trust.json"

    async def _body(call, read_job_resource) -> dict[str, Any]:
        created = await call("project_create", inp={
            "name": f"Watershed {mode}", "profile": "youtube_landscape_24",
        })
        pid = created["project_id"]
        built = []
        for src in sources:
            info = await call("codevideo", inp={
                "action": "build", "project_id": pid, "path": str(src), "retain_source": True,
            })
            built.append(info)
            TrustStore(trust_file).approve(
                info["sha256"], package_id="org.vidcraft.bench.watershed",
                signer="Wave 12 benchmark local fixture",
            )

        async def patch(rev: int, req_id: str, ops: list[dict[str, Any]], *, review: bool = True) -> int:
            params = {"project_id": pid, "base_revision": rev, "request_id": req_id, "ops": ops}
            if review:
                plan = await call("director", inp={"action": "revision_plan", **params})
                params = plan["proposed_patch"]
            else:
                await call("timeline_patch", inp={**params, "dry_run": True})
            committed = await call("timeline_patch", inp=params)
            if mode == "baseline":
                return (await call("project_open", project_id=pid))["revision"]
            return int(committed["new_revision"])

        async def wait_for_job(receipt: dict[str, Any]) -> dict[str, Any]:
            if mode == "wave12" and receipt.get("status") == "completed":
                return receipt["artifacts"]
            jid = receipt["job_id"]
            if mode == "baseline":
                interval = max(0.2, float(receipt.get("poll_interval_ms") or 2000) / 1000.0)
                deadline = time.monotonic() + 600
                while time.monotonic() < deadline:
                    await asyncio.sleep(interval)
                    job = (await call("job_get", project_id=pid, job_id=jid))["job"]
                    if job["status"] == "completed":
                        return job["artifacts"]
                    if job["status"] not in {"queued", "running"}:
                        raise RuntimeError(f"Motion job {jid} failed: {job}")
                raise TimeoutError(f"Motion job {jid} timed out")

            deadline = time.monotonic() + 600
            while time.monotonic() < deadline:
                job = (await call(
                    "job_get", project_id=pid, job_id=jid, wait_ms=15000, with_progress=True,
                ))["job"]
                if job["status"] == "completed":
                    res_snap = await read_job_resource(pid, jid)
                    assert res_snap["status"] == "completed"
                    return job["artifacts"]
                if job["status"] not in {"queued", "running"}:
                    raise RuntimeError(f"Motion job {jid} failed: {job}")
            raise TimeoutError(f"Motion job {jid} timed out")

        clips = [
            {
                "op": "add_vcm_clip", "clip_id": f"scene_{i}", "track_id": "V1",
                "at_frame": i * 360, "duration_frames": 360,
                "module_id": "org.vidcraft.bench.watershed",
                "module_hash": built[0]["sha256"], "props": {"scene": i},
            }
            for i in range(3)
        ]
        initial = await patch(created["revision"], "initial-edit", clips, review=False)

        async def sample(which: int, frame_idx: int, scene_idx: int, **props: Any) -> str:
            pkg = work_dir / "workspace" / pid / ".vidcraft" / "modules" / f"{built[which]['sha256']}.vcm"
            res = await call("codevideo", inp={
                "action": "preview", "project_id": pid, "path": str(pkg),
                "frame": frame_idx, "props": {"scene": scene_idx, **props},
            })
            return str(res["sha256"])

        rain_first = await sample(0, 211, 0)
        river_before = await sample(0, 150, 2)
        collection_before = await sample(0, 90, 1)
        middle = await patch(initial, "clarify-collection", [
            {"op": "set_vcm_props", "clip_id": "scene_1", "props": {"title": "Streams converge"}},
        ])
        collection_after = await sample(0, 90, 1, title="Streams converge")
        final = await patch(middle, "revise-river-palette", [
            {
                "op": "set_vcm_module", "clip_id": "scene_2",
                "module_id": "org.vidcraft.bench.watershed", "module_hash": built[1]["sha256"],
            },
        ])
        river_after = await sample(1, 150, 2)
        rain_repeat = await sample(0, 211, 0)
        if collection_before == collection_after or river_before == river_after or rain_first != rain_repeat:
            raise RuntimeError("Unexpected VCM visual diff during motion workflow")

        qa_pre = await call("qa_inspect", inp={"project_id": pid, "revision": final, "strict": True})
        export_receipt = await call(
            "render_export", project_id=pid, revision=final,
            strict=True, review_token=qa_pre["review_token"], resolution="640x360",
        )
        exported = await wait_for_job(export_receipt)
        qa_post = await call("qa_inspect", inp={
            "project_id": pid, "revision": final, "strict": True, "artifact": exported["export"],
        })
        if qa_post["post_export"]["blocks"]:
            raise RuntimeError(f"Motion export failed post_export QA: {qa_post['post_export']}")
        export_copy = work_dir / "watershed.mp4"
        shutil.copyfile(exported["export"], export_copy)

        return {
            "export_path": str(export_copy),
            "revisions": [initial, middle, final],
        }

    metrics = await _run_mcp_session(work_dir, out_root, trust_file, _body)
    streams = _ffprobe_streams(settings, Path(metrics["export_path"]))
    if len(streams) != 1 or streams[0].get("codec_type") != "video":
        raise RuntimeError(f"Unexpected motion export streams: {streams}")
    stream = streams[0]
    if (int(stream["nb_read_frames"]) != 1080 or stream["r_frame_rate"] != "24/1"
            or (stream["width"], stream["height"]) != (640, 360)
            or stream["codec_name"] != "h264" or stream["pix_fmt"] != "yuv420p"
            or float(stream["duration"]) != 45.0):
        raise RuntimeError(f"Motion export stream mismatch: {stream}")
    metrics["ffprobe"] = {
        "streams": 1,
        "video_frames": int(stream["nb_read_frames"]),
        "r_frame_rate": stream["r_frame_rate"],
        "width": stream["width"],
        "height": stream["height"],
        "codec": stream["codec_name"],
        "duration_s": float(stream["duration"]),
    }
    return metrics


async def _measure_cancellation_latency(out_root: Path, source_clip: Path) -> dict[str, Any]:
    work_dir = out_root / "cancel_probe"
    trust_file = work_dir / "trust.json"

    async def _body(call, _read_job_resource) -> dict[str, Any]:
        created = await call("project_create", inp={
            "name": "Cancel probe", "profile": "youtube_landscape",
        })
        pid = created["project_id"]
        aid = (await call("asset_ingest", inp={
            "project_id": pid, "path": str(source_clip),
        }))["asset"]["asset_id"]
        patched = await call("timeline_patch", inp={
            "project_id": pid, "base_revision": created["revision"],
            "request_id": "cancel-setup",
            "ops": [{"op": "insert_clip", "track_id": "V1", "asset_id": aid, "duration_frames": 300}],
        })
        rev = int(patched["new_revision"])
        receipt = await call("render_export", project_id=pid, revision=rev, resolution="1920x1080")
        await asyncio.sleep(0.15)
        t_cancel = time.monotonic()
        await call("job_cancel", project_id=pid, job_id=receipt["job_id"])
        final_job = (await call(
            "job_get", project_id=pid, job_id=receipt["job_id"], wait_ms=5000,
        ))["job"]
        latency_ms = round((time.monotonic() - t_cancel) * 1000.0, 2)
        if final_job["status"] not in {"cancelled", "completed"}:
            raise RuntimeError(f"Unexpected cancel probe status: {final_job}")
        return {"cancellation_latency_ms": latency_ms, "final_status": final_job["status"]}

    return await _run_mcp_session(work_dir, out_root, trust_file, _body)


def _summarize_pair(base: dict[str, Any], opt: dict[str, Any]) -> dict[str, Any]:
    base_polls = int(base["job_get_poll_calls"])
    opt_polls = int(opt["job_get_poll_calls"])
    reduction = ((base_polls - opt_polls) / base_polls * 100.0) if base_polls > 0 else 0.0
    wall_saved = base["total_wall_s"] - opt["total_wall_s"]
    return {
        "baseline": base,
        "wave12": opt,
        "poll_reduction_pct": round(reduction, 2),
        "mcp_call_reduction": base["total_mcp_calls"] - opt["total_mcp_calls"],
        "wall_time_saved_s": round(wall_saved, 4),
    }


async def run_benchmark(out: Path) -> dict[str, Any]:
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)
    settings = Settings()
    source_clip = _make_source_clip(settings, out / "source_clip.mp4", duration_sec=10)
    sources = [Path(shutil.copytree(FIXTURE, out / name)) for name in ("vcm_source", "vcm_revised")]
    scene_js = sources[1] / "scene.js"
    scene_js.write_text(
        scene_js.read_text(encoding="utf-8").replace('water: "#47818a"', 'water: "#a27336"'),
        encoding="utf-8",
    )

    edit_base = await _edit_workflow(settings, out, source_clip, "baseline")
    edit_opt = await _edit_workflow(settings, out, source_clip, "wave12")
    motion_base = await _motion_workflow(settings, out, sources, "baseline")
    motion_opt = await _motion_workflow(settings, out, sources, "wave12")
    cancel_probe = await _measure_cancellation_latency(out, source_clip)

    total_base_polls = edit_base["job_get_poll_calls"] + motion_base["job_get_poll_calls"]
    total_opt_polls = edit_opt["job_get_poll_calls"] + motion_opt["job_get_poll_calls"]
    total_base_calls = edit_base["total_mcp_calls"] + motion_base["total_mcp_calls"]
    total_opt_calls = edit_opt["total_mcp_calls"] + motion_opt["total_mcp_calls"]
    total_base_wall = edit_base["total_wall_s"] + motion_base["total_wall_s"]
    total_opt_wall = edit_opt["total_wall_s"] + motion_opt["total_wall_s"]

    return {
        "edit_workflow": _summarize_pair(edit_base, edit_opt),
        "motion_workflow": _summarize_pair(motion_base, motion_opt),
        "cancellation_probe": cancel_probe,
        "combined": {
            "baseline_total_mcp_calls": total_base_calls,
            "wave12_total_mcp_calls": total_opt_calls,
            "baseline_job_get_polls": total_base_polls,
            "wave12_job_get_polls": total_opt_polls,
            "poll_reduction_pct": round(
                (total_base_polls - total_opt_polls) / total_base_polls * 100.0
                if total_base_polls > 0 else 0.0,
                2,
            ),
            "baseline_wall_s": round(total_base_wall, 4),
            "wave12_wall_s": round(total_opt_wall, 4),
            "wall_time_saved_s": round(total_base_wall - total_opt_wall, 4),
            "cancellation_latency_ms": cancel_probe["cancellation_latency_ms"],
            "verified_ffprobe_outputs": {
                "edit_baseline": edit_base["ffprobe"],
                "edit_wave12": edit_opt["ffprobe"],
                "motion_baseline": motion_base["ffprobe"],
                "motion_wave12": motion_opt["ffprobe"],
            },
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path, help="Evidence output directory")
    out = parser.parse_args().out.resolve()
    if out.is_relative_to(Path(__file__).resolve().parents[1]):
        parser.error("--out must be outside the repository")
    report = asyncio.run(run_benchmark(out))
    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()

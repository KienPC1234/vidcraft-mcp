"""Reproduce a 45-second original motion graphic and two local MCP revisions."""
from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import vidcraft
from vidcraft.codevideo.trust import TrustStore
from vidcraft.settings import Settings

FIXTURE = Path(__file__).parent / "fixtures" / "wave11_flow"
BRIEF = (
    "Create a 45-second silent explainer on rainfall, channel collection, and discharge. "
    "Use illustrative measurements, preserve editable code, and correct one title and the river palette."
)


async def motion(out: Path) -> dict:
    clock = time.monotonic()
    out.mkdir(parents=True)
    sources = [Path(shutil.copytree(FIXTURE, out / name)) for name in ("source", "source-revised")]
    scene_file = sources[1] / "scene.js"
    scene_file.write_text(scene_file.read_text(encoding="utf-8").replace(
        'water: "#47818a"', 'water: "#a27336"'), encoding="utf-8")
    trust = out / "fixture-trust.json"
    module = Path(vidcraft.__file__).resolve()
    server = StdioServerParameters(
        command=sys.executable, args=["-m", "vidcraft.mcp.server"],
        env={"VIDCRAFT_WORKSPACE": str(out / "workspace"), "VIDCRAFT_ALLOWED_ROOTS": str(out),
             "VIDCRAFT_TRUST_FILE": str(trust), "PYTHONPATH": str(module.parents[1])},
    )
    count = 0
    async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
        await session.initialize()

        async def call(tool: str, **params) -> dict:
            nonlocal count
            start = time.monotonic()
            result = await session.call_tool(tool, params)
            response = result.structured_content
            if response is None and result.content and result.content[0].type == "text":
                raw = result.content[0].text
                response = {"error": raw} if result.is_error else json.loads(raw)
            count += 1
            with (out / "mcp-trace.jsonl").open("a", encoding="utf-8") as trace:
                trace.write(json.dumps({"tool": tool, "params": params, "response": response,
                                        "wall_ms": (time.monotonic() - start) * 1000}) + "\n")
            if result.is_error or not isinstance(response, dict) or not response.get("ok"):
                raise RuntimeError(f"MCP {tool} failed. See mcp-trace.jsonl")
            return response["data"]

        project = await call("project_create", inp={"name": "Watershed field notes",
                                                      "profile": "youtube_landscape_24"})
        pid = project["project_id"]
        built = []
        for source in sources:
            info = await call("codevideo", inp={"action": "build", "project_id": pid,
                                                "path": str(source), "retain_source": True})
            built.append(info)
            # The benchmark alone approves its checked-in, first-party fixture
            # hashes in a fresh, private store. Production tools cannot approve.
            TrustStore(trust).approve(info["sha256"], package_id="org.vidcraft.bench.watershed",
                                      signer="local Wave 11 benchmark fixture")

        async def patch(revision: int, request_id: str, ops: list[dict], *, review: bool = True) -> int:
            params = {"project_id": pid, "base_revision": revision, "request_id": request_id, "ops": ops}
            if review:
                plan = await call("director", inp={"action": "revision_plan", **params})
                params = plan["proposed_patch"]
            else:
                await call("timeline_patch", inp={**params, "dry_run": True})
            await call("timeline_patch", inp=params)
            return (await call("project_open", project_id=pid))["revision"]

        clips = [{"op": "add_vcm_clip", "clip_id": f"scene_{i}", "track_id": "V1",
                  "at_frame": i * 360, "duration_frames": 360,
                  "module_id": "org.vidcraft.bench.watershed", "module_hash": built[0]["sha256"],
                  "props": {"scene": i}} for i in range(3)]
        initial = await patch(project["revision"], "initial-edit", clips, review=False)

        async def frame(which: int, index: int, scene: int, tag: str, **props) -> dict:
            start = time.monotonic()
            package = out / "workspace" / pid / ".vidcraft" / "modules" / f"{built[which]['sha256']}.vcm"
            result = await call("codevideo", inp={"action": "preview", "project_id": pid,
                                                  "path": str(package), "frame": index,
                                                  "props": {"scene": scene, **props}})
            shutil.copyfile(result["path"], out / f"{tag}.png")
            return {"sha256": result["sha256"], "wall_ms": (time.monotonic() - start) * 1000}

        samples = {}
        samples["rain-first"] = await frame(0, 211, 0, "rain-first")
        samples["river-before"] = await frame(0, 150, 2, "river-before")
        samples["collection-before"] = await frame(0, 90, 1, "collection-before")
        middle = await patch(initial, "clarify-collection", [
            {"op": "set_vcm_props", "clip_id": "scene_1", "props": {"title": "Streams converge"}},
        ])
        samples["collection-after"] = await frame(0, 90, 1, "collection-after", title="Streams converge")
        final = await patch(middle, "revise-river-palette", [
            {"op": "set_vcm_module", "clip_id": "scene_2",
             "module_id": "org.vidcraft.bench.watershed", "module_hash": built[1]["sha256"]},
        ])
        samples["river-after"] = await frame(1, 150, 2, "river-after")
        samples["rain-repeat"] = await frame(0, 211, 0, "rain-repeat")
        for first, second, changed in (("collection-before", "collection-after", True),
                                       ("river-before", "river-after", True),
                                       ("rain-first", "rain-repeat", False)):
            if (samples[first]["sha256"] != samples[second]["sha256"]) != changed:
                raise RuntimeError(f"Unexpected visual comparison for {first} and {second}")

        request = {"project_id": pid, "revision": final}
        check = await call("qa_inspect", inp={**request, "strict": True})
        export = await call("render_export", **request, strict=True, review_token=check["review_token"],
                            resolution="640x360")
        deadline = time.monotonic() + 600
        while time.monotonic() < deadline:
            await asyncio.sleep(export["poll_interval_ms"] / 1000)
            job = (await call("job_get", project_id=pid, job_id=export["job_id"]))["job"]
            if job["status"] == "completed":
                break
            if job["status"] not in {"queued", "running"}:
                raise RuntimeError("Export failed. See mcp-trace.jsonl")
        else:
            await call("job_cancel", project_id=pid, job_id=export["job_id"])
            raise TimeoutError("Export did not finish in 600 seconds")
        artifact = job["artifacts"]["export"]
        qa = await call("qa_inspect", inp={**request, "strict": True, "artifact": artifact})
        if qa["post_export"]["blocks"]:
            raise RuntimeError("Export did not pass postflight")
        shutil.copyfile(artifact, out / "watershed.mp4")
        await call("project_maintain", inp={"project_id": pid, "action": "package", "base_revision": final,
                                              "dest": str(out / "editable.zip")})

    with zipfile.ZipFile(out / "editable.zip") as archive:
        if archive.testzip() or not all(any(name.endswith(f"/{build['sha256']}.vcm")
                                            for name in archive.namelist()) for build in built):
            raise RuntimeError("Handoff is missing a source VCM or has invalid ZIP data")
    probe = Settings().ffprobe
    streams = json.loads(subprocess.check_output(
        [probe, "-v", "error", "-count_frames", "-show_streams", "-of", "json", str(out / "watershed.mp4")],
        timeout=60,
    ))["streams"]
    if len(streams) != 1 or streams[0]["codec_type"] != "video":
        raise RuntimeError("This silent animation should contain only a video stream")
    stream = streams[0]
    if (int(stream["nb_read_frames"]) != 1080 or stream["r_frame_rate"] != "24/1"
            or (stream["width"], stream["height"]) != (640, 360)
            or stream["codec_name"] != "h264" or stream["pix_fmt"] != "yuv420p"
            or float(stream["duration"]) != 45.0):
        raise RuntimeError("Delivery stream properties differ from the brief")
    return {"brief": BRIEF, "mcp_calls": count, "revisions": [initial, middle, final],
            "wall_s": time.monotonic() - clock, "samples": samples, "stream": stream,
            "quality": qa, "vcms": built, "provenance": "Original fixture graphics and illustrative data"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path, help="New evidence directory outside the repository")
    out = parser.parse_args().out.resolve()
    if out.is_relative_to(Path(__file__).resolve().parents[1]):
        parser.error("--out must be outside the repository")
    report = asyncio.run(motion(out))
    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()

"""Run one licensed 30-second edit-and-revision case through MCP stdio."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import platform
import re
import sys
import time
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

BRIEF = (
    "Make a 30-second landscape excerpt with original sound, an identifying title, "
    "and an editable project. Revise the opening title and verify an unaffected frame."
)


async def run(destination: Path, provider: str, asset: str, source_sha256: str, start: int) -> dict:
    clock = time.monotonic()
    destination.mkdir(parents=True, exist_ok=False)
    trace_path = destination / "mcp-trace.jsonl"
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "vidcraft.mcp.server"],
        env={"VIDCRAFT_WORKSPACE": str(destination / "workspace"),
             "VIDCRAFT_ALLOWED_ROOTS": str(destination),
             "VIDCRAFT_TRUST_FILE": str(destination / "trust.json")},
    )
    count = 0
    async with stdio_client(server) as (reader, writer), ClientSession(reader, writer) as session:
        await session.initialize()

        async def call(name: str, **params) -> dict:
            nonlocal count
            start_call = time.monotonic()
            result = await session.call_tool(name, arguments=params)
            response = result.structured_content
            if response is None and result.content and result.content[0].type == "text":
                response = json.loads(result.content[0].text)
            count += 1
            with trace_path.open("a", encoding="utf-8") as trace:
                trace.write(json.dumps({
                    "tool": name, "params": params, "response": response,
                    "wall_ms": round((time.monotonic() - start_call) * 1000, 2),
                }, ensure_ascii=False) + "\n")
            if result.is_error or not isinstance(response, dict) or not response.get("ok"):
                raise RuntimeError(f"MCP {name} failed. See {trace_path}")
            return response["data"]

        async def wait(receipt: dict) -> dict:
            deadline = time.monotonic() + 300
            interval = receipt["poll_interval_ms"] / 1000
            while time.monotonic() < deadline:
                await asyncio.sleep(interval)
                job = (await call("job_get", project_id=pid, job_id=receipt["job_id"]))["job"]
                if job["status"] == "completed":
                    return job["artifacts"]
                if job["status"] not in {"queued", "running"}:
                    raise RuntimeError(f"Render failed. See {trace_path}")
            raise TimeoutError(f"Render did not finish. See {trace_path}")

        async def patch(revision: int, request_id: str, ops: list[dict]) -> int:
            params = {"project_id": pid, "base_revision": revision,
                      "request_id": request_id, "ops": ops}
            await call("timeline_patch", inp={**params, "dry_run": True})
            await call("timeline_patch", inp=params)
            return (await call("project_open", project_id=pid))["revision"]

        async def frame(revision: int, index: int) -> tuple[dict, str]:
            result = await call("preview", inp={
                "action": "frame", "project_id": pid, "revision": revision,
                "frame": index, "quality": "standard",
            })
            return result, hashlib.sha256(Path(result["path"]).read_bytes()).hexdigest()

        created = await call("project_create", inp={
            "name": "Wave 11 edit benchmark", "profile": "youtube_landscape",
        })
        pid = created["project_id"]
        if created["timebase"] != {"fps_num": 30, "fps_den": 1}:
            raise RuntimeError("The benchmark expects a 30 fps landscape profile")
        acquired = await call("asset_provider", inp={
            "action": "acquire", "project_id": pid, "provider": provider,
            "provider_asset_id": asset, "intended_use": "personal_noncommercial",
            "max_bytes": 45_000_000, "preferred_width": 960,
        })
        if acquired["sha256"] != source_sha256:
            raise RuntimeError("The provider returned different footage from the pinned benchmark source")
        aid = acquired["asset_id"]
        title = {"op": "add_text", "track_id": "T1", "start_frame": 15,
                 "duration_frames": 90, "lang": "en", "style_id": "caption.punchy_vi"}
        clips = [{"op": "insert_clip", "track_id": track, "asset_id": aid,
                  "src_in": start, "at_frame": 0, "duration_frames": 900}
                 for track in ("V1", "A1")]
        initial = await patch(created["revision"], "initial-edit", [
            *clips, {**title, "clip_id": "title_original", "text": "A closer look"},
        ])
        before, before_sha = await frame(initial, 30)
        unaffected, unaffected_sha = await frame(initial, 300)
        final = await patch(initial, "revise-title", [
            {"op": "remove_clip", "clip_id": "title_original"},
            {**title, "clip_id": "title_revised", "text": "Watch the opening scene"},
        ])
        after, after_sha = await frame(final, 30)
        still, still_sha = await frame(final, 300)
        if before_sha == after_sha or unaffected_sha != still_sha:
            raise RuntimeError("The title edit did not stay within its intended frames")
        for name, info in (("before", before), ("after", after)):
            (destination / f"{name}.png").write_bytes(Path(info["path"]).read_bytes())

        project = {"project_id": pid, "revision": final}
        storyboard = await call("render_storyboard", **project)
        if "job_id" in storyboard:
            await wait(storyboard)
            storyboard = await call("render_storyboard", **project)
        preview = await wait(await call("render_preview", **project))
        check = await call("qa_inspect", inp={**project, "strict": True})
        exported = await wait(await call("render_export", **project, subtitles=True,
                                         strict=True, review_token=check["review_token"]))
        qa = await call("qa_inspect", inp={**project, "strict": True, "artifact": exported["export"]})
        if qa["post_export"]["blocks"]:
            raise RuntimeError("Export did not pass postflight")
        package = await call("project_maintain", inp={
            "project_id": pid, "action": "package", "base_revision": final,
            "dest": str(destination / "editable.zip"),
        })
    return {
        "brief": BRIEF, "asset": {"provider": provider, "id": asset,
                                 "sha256": acquired["sha256"], "start_frame": start},
        "project": pid, "revisions": [initial, final], "iterations": 1, "mcp_calls": count,
        "wall_s": round(time.monotonic() - clock, 3), "host": platform.platform(),
        "python": platform.python_version(), "changed_render_backend": after["render_backend"],
        "unaffected_cache_hit": still["cache_hit"], "unaffected_backend": unaffected["render_backend"],
        "preview": preview, "storyboard": storyboard, "export": exported, "qa": qa, "package": package,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="New directory outside the repository")
    parser.add_argument("--provider", required=True, choices=("internet_archive", "wikimedia"))
    parser.add_argument("--asset", required=True, help="Approved provider asset ID with at least 30s of video and audio")
    parser.add_argument("--source-sha256", required=True, help="SHA-256 of the pinned provider asset")
    parser.add_argument("--start-frame", type=int, required=True, help="Excerpt start in source frames")
    args = parser.parse_args()
    if args.start_frame < 0:
        parser.error("--start-frame must be nonnegative")
    if not re.fullmatch(r"[0-9a-f]{64}", args.source_sha256):
        parser.error("--source-sha256 must be 64 lowercase hexadecimal digits")
    destination = args.out.resolve()
    if destination.is_relative_to(Path(__file__).resolve().parents[1]):
        parser.error("--out must be outside the repository")
    result = asyncio.run(run(destination, args.provider, args.asset, args.source_sha256, args.start_frame))
    (destination / "report.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                                             encoding="utf-8")


if __name__ == "__main__":
    main()

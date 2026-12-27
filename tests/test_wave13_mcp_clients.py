"""Wave 13 W13-10 Part A: Real MCP client compatibility across stdio SDK, FastMCP Client, and raw JSON-RPC 2.0."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
from fastmcp import Client
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image

import vidcraft
from vidcraft.codevideo.trust import TrustStore
from vidcraft.mcp import server as mcp_server
from vidcraft.settings import Settings


def _make_png(dest: Path, rgb: tuple[int, int, int] = (40, 120, 210), size: tuple[int, int] = (320, 180)) -> Path:
    Image.new("RGB", size, rgb).save(dest)
    return dest


def _make_wav(dest: Path, *, duration_sec: float = 1.5, sr: int = 48000) -> Path:
    n = int(round(duration_sec * sr))
    t = np.arange(n, dtype=np.float64) / sr
    tone = 0.2 * np.sin(2.0 * np.pi * 330.0 * t)
    pcm = np.clip(np.round(tone * 32767.0), -32768, 32767).astype(np.int16)
    stereo = np.column_stack([pcm, pcm]).reshape(-1)
    with wave.open(str(dest), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(stereo.tobytes())
    return dest


def _extract_payload(res) -> dict:
    data = getattr(res, "structured_content", None)
    if data is None:
        data = getattr(res, "structuredContent", None)
    if isinstance(data, dict):
        return data
    content = getattr(res, "content", None) or []
    if content and getattr(content[0], "text", None):
        return json.loads(content[0].text)
    raise AssertionError(f"Could not extract JSON payload from tool result: {res!r}")


def _server_params(tmp_path: Path) -> StdioServerParameters:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    src_root = str(Path(vidcraft.__file__).resolve().parents[1])
    env = dict(os.environ)
    env.update({
        "VIDCRAFT_WORKSPACE": str(ws),
        "VIDCRAFT_ALLOWED_ROOTS": str(tmp_path.resolve()),
        "VIDCRAFT_TRUST_FILE": str(tmp_path / "trust.json"),
        "PYTHONPATH": src_root,
    })
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "vidcraft.mcp.server"],
        env=env,
    )


def test_mcp_sdk_stdio_client_full_lifecycle_errors_and_cancel(tmp_path: Path) -> None:
    png = _make_png(tmp_path / "plate.png")
    wav = _make_wav(tmp_path / "bed.wav", duration_sec=1.5)
    server = _server_params(tmp_path)

    async def _run() -> dict:
        progress_events: list[tuple[float, float | None, str | None]] = []

        async def _on_progress(progress: float, total: float | None, message: str | None) -> None:
            progress_events.append((progress, total, message))

        async with stdio_client(server) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                init_res = await session.initialize()
                assert init_res.server_info.name == "vidcraft"

                tools_res = await session.list_tools()
                tools = tools_res.tools
                assert len(tools) == 42
                for t in tools:
                    schema = getattr(t, "input_schema", None)
                    if schema is None:
                        schema = getattr(t, "inputSchema", None)
                    assert isinstance(schema, dict), f"Missing inputSchema on {t.name}"
                    assert schema.get("type") == "object"

                templates_res = await session.list_resource_templates()
                templates = getattr(templates_res, "resource_templates", None)
                if templates is None:
                    templates = getattr(templates_res, "resourceTemplates", [])
                template_uris = {
                    getattr(rt, "uri_template", None) or getattr(rt, "uriTemplate", "")
                    for rt in templates
                }
                assert "vidcraft://jobs/{project_id}/{job_id}" in template_uris
                assert "vidcraft://frames/{project_id}/{kind}/{filename}" in template_uris

                async def call_ok(name: str, args: dict) -> dict:
                    res = await session.call_tool(name, args)
                    payload = _extract_payload(res)
                    assert payload.get("ok") is True, payload
                    return payload

                # 1. Create project -> ingest assets -> dry_run + commit timeline_patch
                prj = await call_ok("project_create", {"inp": {"name": "SDKCompat", "profile": "youtube_landscape"}})
                pid = prj["data"]["project_id"]
                ing_img = await call_ok("asset_ingest", {"inp": {"project_id": pid, "path": str(png)}})
                ing_wav = await call_ok("asset_ingest", {"inp": {"project_id": pid, "path": str(wav)}})
                aid_img = ing_img["data"]["asset"]["asset_id"]
                aid_wav = ing_wav["data"]["asset"]["asset_id"]

                ops = [
                    {"op": "insert_clip", "track_id": "V1", "clip_id": "v1", "asset_id": aid_img, "at_frame": 0, "duration_frames": 45},
                    {"op": "insert_clip", "track_id": "A1", "clip_id": "a1", "asset_id": aid_wav, "at_frame": 0, "duration_frames": 45},
                ]
                dry = await call_ok("timeline_patch", {
                    "inp": {"project_id": pid, "base_revision": 1, "request_id": "sdk-dry", "ops": ops, "dry_run": True}
                })
                assert dry["data"]["dry_run"] is True
                assert (await call_ok("project_open", {"project_id": pid}))["data"]["revision"] == 1

                committed = await call_ok("timeline_patch", {
                    "inp": {"project_id": pid, "base_revision": 1, "request_id": "sdk-commit", "ops": ops, "dry_run": False}
                })
                rev = committed["data"]["new_revision"]
                assert rev == 2

                # 2. Preview frame: verify artifact path + URI returned without dumping inline base64
                prev_frame = await call_ok("preview", {
                    "inp": {"action": "frame", "project_id": pid, "revision": rev, "frame": 10, "inline": False}
                })
                assert Path(prev_frame["data"]["path"]).is_file()
                assert "image_base64" not in prev_frame["data"]
                frame_uri = prev_frame["data"]["image_uri"]
                assert frame_uri.startswith(f"vidcraft://frames/{pid}/timeline/")
                frame_res = await session.read_resource(frame_uri)
                assert frame_res.contents

                # 3. Export + bounded wait_ms long-poll + notifications/progress + job resource read
                qa = await call_ok("qa_inspect", {"inp": {"project_id": pid, "revision": rev}})
                exp = await call_ok("render_export", {
                    "project_id": pid,
                    "revision": rev,
                    "review_token": qa["data"]["review_token"],
                    "resolution": "320x180",
                    "preset": "ultrafast",
                })
                job_id = exp["data"]["job_id"]
                waited = await session.call_tool(
                    "job_get",
                    {"project_id": pid, "job_id": job_id, "wait_ms": 30000},
                    progress_callback=_on_progress,
                )
                waited_payload = _extract_payload(waited)
                assert waited_payload["ok"] is True
                assert waited_payload["data"]["job"]["status"] == "completed"
                assert Path(waited_payload["data"]["job"]["artifacts"]["export"]).is_file()
                assert len(progress_events) >= 1

                job_res = await session.read_resource(f"vidcraft://jobs/{pid}/{job_id}")
                job_json = json.loads(job_res.contents[0].text)
                assert job_json["job_id"] == job_id
                assert job_json["status"] == "completed"

                # 4. Structured error envelopes without crashing server
                bad_proj = _extract_payload(await session.call_tool("project_open", {"project_id": "../escape"}))
                assert bad_proj["ok"] is False
                assert bad_proj["error"]["code"] in {"SCHEMA", "POLICY"}

                bad_op = _extract_payload(await session.call_tool("timeline_patch", {
                    "inp": {"project_id": pid, "base_revision": rev, "request_id": "bad-op", "ops": [{"op": "not_a_real_op"}]}
                }))
                assert bad_op["ok"] is False
                assert bad_op["error"]["code"] == "SCHEMA"

                # Server remains healthy after structured errors
                assert (await call_ok("project_list", {}))["ok"] is True

                # 5. Live job cancellation on a longer render job
                long_patch = await call_ok("timeline_patch", {
                    "inp": {
                        "project_id": pid,
                        "base_revision": rev,
                        "request_id": "sdk-long-clip",
                        "ops": [{"op": "insert_clip", "track_id": "V1", "clip_id": "v_long", "asset_id": aid_img, "at_frame": 45, "duration_frames": 1800}],
                    }
                })
                rev3 = long_patch["data"]["new_revision"]
                slow_exp = await call_ok("render_export", {
                    "project_id": pid,
                    "revision": rev3,
                    "resolution": "1920x1080",
                    "preset": "medium",
                })
                slow_jid = slow_exp["data"]["job_id"]
                cancel_res = _extract_payload(await session.call_tool("job_cancel", {"project_id": pid, "job_id": slow_jid}))
                assert cancel_res["ok"] is True
                assert cancel_res["data"]["status"] in {"cancelling", "cancelled"}
                after_cancel = _extract_payload(await session.call_tool(
                    "job_get", {"project_id": pid, "job_id": slow_jid, "wait_ms": 15000}
                ))
                assert after_cancel["data"]["job"]["status"] == "cancelled"

                return {
                    "tool_count": len(tools),
                    "progress_count": len(progress_events),
                    "cancel_status": after_cancel["data"]["job"]["status"],
                }

    summary = asyncio.run(_run())
    assert summary["tool_count"] == 42
    assert summary["progress_count"] >= 1


def test_fastmcp_client_compat_and_raw_ndjson_jsonrpc_framing(tmp_path: Path, monkeypatch) -> None:
    ws = tmp_path / "fastmcp_ws"
    ws.mkdir(parents=True, exist_ok=True)
    s = Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))
    trust = TrustStore(tmp_path / "fastmcp_trust.json")
    monkeypatch.setattr(mcp_server, "SETTINGS", s)
    monkeypatch.setattr(mcp_server, "TRUST_STORE", trust)

    # Client 2: fastmcp.Client
    async def _run_fastmcp() -> None:
        async with Client(mcp_server.mcp) as client:
            tools = await client.list_tools()
            assert len(tools) == 42
            templates = await client.list_resource_templates()
            assert any(
                "vidcraft://jobs/" in (getattr(rt, "uri_template", None) or getattr(rt, "uriTemplate", ""))
                for rt in templates
            )

            created = _extract_payload(await client.call_tool(
                "project_create", {"inp": {"name": "FastMCPCompat", "profile": "youtube_landscape"}}
            ))
            assert created["ok"] is True
            pid = created["data"]["project_id"]

            scaffolded = _extract_payload(await client.call_tool(
                "codevideo", {"inp": {"action": "scaffold", "project_id": pid, "title": "FastMCP Card"}}
            ))
            assert scaffolded["ok"] is True
            assert Path(scaffolded["data"]["path"]).is_dir()

            bad = _extract_payload(await client.call_tool(
                "director", {"inp": {"action": "inspect_evidence", "project_id": pid, "time_range_sec": [0.0, 90.0]}}
            ))
            assert bad["ok"] is False
            assert bad["error"]["code"] == "POLICY"

    asyncio.run(_run_fastmcp())

    # Client 3: Raw JSON-RPC 2.0 NDJSON client over stdio (no MCP SDK)
    raw_ws = tmp_path / "raw_ws"
    raw_ws.mkdir(parents=True, exist_ok=True)
    src_root = str(Path(vidcraft.__file__).resolve().parents[1])
    env = dict(os.environ)
    env.update({
        "VIDCRAFT_WORKSPACE": str(raw_ws),
        "VIDCRAFT_ALLOWED_ROOTS": str(tmp_path.resolve()),
        "VIDCRAFT_TRUST_FILE": str(tmp_path / "raw_trust.json"),
        "PYTHONPATH": src_root,
    })
    proc = subprocess.Popen(
        [sys.executable, "-m", "vidcraft.mcp.server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        shell=False,
    )
    assert proc.stdin is not None and proc.stdout is not None
    try:
        def _rpc(msg: dict) -> dict | None:
            proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
            proc.stdin.flush()
            if "id" not in msg:
                return None
            while True:
                line = proc.stdout.readline()
                assert line, "Server closed stdout prematurely"
                parsed = json.loads(line.decode("utf-8"))
                if parsed.get("id") == msg["id"]:
                    return parsed

        init_resp = _rpc({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "raw-ndjson-test", "version": "1.0"},
            },
        })
        assert init_resp is not None and "result" in init_resp
        _rpc({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})

        list_resp = _rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        assert list_resp is not None and len(list_resp["result"]["tools"]) == 42

        unknown_resp = _rpc({"jsonrpc": "2.0", "id": 3, "method": "nonexistent/method", "params": {}})
        assert unknown_resp is not None and unknown_resp["error"]["code"] == -32601

        create_resp = _rpc({
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "project_create", "arguments": {"inp": {"name": "RawStdio", "profile": "youtube_landscape"}}},
        })
        assert create_resp is not None
        create_payload = json.loads(create_resp["result"]["content"][0]["text"])
        assert create_payload["ok"] is True
    finally:
        proc.stdin.close()
        rc = proc.wait(timeout=15)
        assert rc == 0, proc.stderr.read().decode("utf-8", errors="replace")

"""Minimal clean MCP stdio CLI client routed through mcp_trace_proxy.py (W13-04).

Allows an isolated autonomous LLM subagent (with bash access) to inspect tools,
call any MCP tool, read resources, or execute a persistent multi-step batch
session while every single RPC call, notification, error, retry, and job poll
is authentically recorded by mcp_trace_proxy.py.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

_PROXY_SCRIPT = Path(__file__).resolve().with_name("mcp_trace_proxy.py")


def _extract_call_result(res: Any) -> Any:
    payload = getattr(res, "structuredContent", None)
    if payload is not None:
        return payload
    content = getattr(res, "content", None) or []
    if len(content) == 1 and getattr(content[0], "type", None) == "text":
        text = str(getattr(content[0], "text", ""))
        try:
            return json.loads(text)
        except Exception:  # noqa: BLE001
            return {"text": text, "isError": bool(getattr(res, "isError", False))}
    items = []
    for item in content:
        if getattr(item, "type", None) == "text":
            items.append({"type": "text", "text": getattr(item, "text", "")})
        else:
            items.append({"type": str(getattr(item, "type", "unknown"))})
    return {"content": items, "isError": bool(getattr(res, "isError", False))}


def _build_server_params(args: argparse.Namespace) -> StdioServerParameters:
    trace_path = args.trace.resolve()
    summary_path = (
        args.summary.resolve()
        if args.summary is not None
        else trace_path.with_suffix(".summary.json")
    )
    proxy_args = [
        str(_PROXY_SCRIPT),
        "--trace",
        str(trace_path),
        "--summary",
        str(summary_path),
    ]
    if not args.reset_trace:
        proxy_args.append("--append")
    if args.server_cmd:
        proxy_args.extend(["--server-cmd", args.server_cmd])

    env = dict(os.environ)
    if args.workspace is not None:
        env["VIDCRAFT_WORKSPACE"] = str(args.workspace.resolve())
    if args.allowed_roots:
        env["VIDCRAFT_ALLOWED_ROOTS"] = args.allowed_roots
    if args.trust_file is not None:
        env["VIDCRAFT_TRUST_FILE"] = str(args.trust_file.resolve())

    return StdioServerParameters(
        command=sys.executable,
        args=proxy_args,
        env=env,
    )


async def _exec_step(session: ClientSession, step: dict[str, Any]) -> Any:
    op = str(step.get("action") or "call")
    if op == "list_tools":
        tools_resp = await session.list_tools()
        return {
            "tools": [
                {
                    "name": t.name,
                    "description": t.description,
                    "inputSchema": (
                        getattr(t, "input_schema", None)
                        if getattr(t, "input_schema", None) is not None
                        else getattr(t, "inputSchema", None)
                    ),
                }
                for t in tools_resp.tools
            ]
        }
    if op == "read_resource":
        uri = str(step["uri"])
        res = await session.read_resource(uri)
        return {
            "uri": uri,
            "contents": [
                {
                    "uri": str(getattr(c, "uri", uri)),
                    "mimeType": getattr(c, "mimeType", None),
                    "text": getattr(c, "text", None),
                }
                for c in getattr(res, "contents", [])
            ],
        }
    if op == "call":
        tool_name = str(step["tool"])
        tool_args = step.get("args") or {}
        if not isinstance(tool_args, dict):
            raise ValueError(f"Tool arguments for {tool_name} must be a JSON object")

        async def _progress_cb(
            progress: float, total: float | None, message: str | None
        ) -> None:
            _ = (progress, total, message)

        res = await session.call_tool(
            tool_name,
            tool_args,
            progress_callback=_progress_cb,
        )
        return _extract_call_result(res)
    raise ValueError(f"Unknown batch action: {op!r}")


async def _run_client(args: argparse.Namespace, steps: list[dict[str, Any]], *, single: bool) -> int:
    server = _build_server_params(args)
    async with stdio_client(server) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            if single:
                out = await _exec_step(session, steps[0])
                print(json.dumps(out, indent=2, ensure_ascii=False))
            else:
                results = []
                for idx, step in enumerate(steps):
                    res = await _exec_step(session, step)
                    results.append({"index": idx, "result": res})
                print(json.dumps({"results": results}, indent=2, ensure_ascii=False))
    return 0


async def _run_batch_stdin(args: argparse.Namespace) -> int:
    server = _build_server_params(args)
    async with stdio_client(server) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            for raw_line in sys.stdin:
                line = raw_line.strip()
                if not line:
                    continue
                step = json.loads(line)
                res = await _exec_step(session, step)
                print(json.dumps(res, ensure_ascii=False), flush=True)
    return 0


def _load_tool_args(args: argparse.Namespace) -> dict[str, Any]:
    if args.args_file is not None and args.args_json:
        raise ValueError("Pass either --args-file or --args-json, not both")
    if args.args_file is not None:
        raw = json.loads(args.args_file.read_text(encoding="utf-8"))
    elif args.args_json:
        raw = json.loads(args.args_json)
    else:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("Tool arguments must decode to a JSON object")
    return raw


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace", required=True, type=Path, help="Trace JSONL path")
    parser.add_argument("--summary", type=Path, default=None, help="Summary JSON path")
    parser.add_argument("--reset-trace", action="store_true", help="Overwrite trace instead of appending")
    parser.add_argument("--workspace", type=Path, default=None, help="Override VIDCRAFT_WORKSPACE")
    parser.add_argument("--allowed-roots", default="", help="Override VIDCRAFT_ALLOWED_ROOTS")
    parser.add_argument("--trust-file", type=Path, default=None, help="Override VIDCRAFT_TRUST_FILE")
    parser.add_argument("--server-cmd", default="", help="Override MCP server command")

    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--list-tools", action="store_true", help="List available MCP tools")
    mode.add_argument("--call", dest="tool_name", default="", help="Call an MCP tool")
    mode.add_argument("--read-resource", default="", help="Read an MCP resource URI")
    mode.add_argument("--batch-file", type=Path, default=None, help="Execute a JSON list of steps in one session")
    mode.add_argument("--batch-stdin", action="store_true", help="Read JSONL steps from stdin in one session")

    parser.add_argument("--args-json", default="", help="JSON object of arguments for --call")
    parser.add_argument("--args-file", type=Path, default=None, help="Path to JSON file of arguments for --call")

    args = parser.parse_args()
    if args.reset_trace and args.trace.exists():
        args.trace.unlink()

    if args.batch_stdin:
        rc = asyncio.run(_run_batch_stdin(args))
        raise SystemExit(rc)

    if args.batch_file is not None:
        steps = json.loads(args.batch_file.read_text(encoding="utf-8"))
        if not isinstance(steps, list):
            raise ValueError("--batch-file must contain a JSON list of step objects")
        rc = asyncio.run(_run_client(args, steps, single=False))
        raise SystemExit(rc)

    if args.list_tools:
        steps = [{"action": "list_tools"}]
    elif args.read_resource:
        steps = [{"action": "read_resource", "uri": args.read_resource}]
    else:
        tool_args = _load_tool_args(args)
        steps = [{"action": "call", "tool": args.tool_name, "args": tool_args}]

    rc = asyncio.run(_run_client(args, steps, single=True))
    raise SystemExit(rc)


if __name__ == "__main__":
    main()

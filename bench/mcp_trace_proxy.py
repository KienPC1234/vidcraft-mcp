"""Transparent MCP stdio JSON-RPC proxy and trace recorder (W13-04).

Spawns the VIDCraft MCP server over stdio, forwards JSON-RPC lines cleanly
between client stdin/stdout and the server process, monitors server + child
tree RSS via /proc/<pid>/status, and logs every request, response, notification,
poll count, latency, and error into JSONL (--trace) + JSON (--summary).
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_MAX_ARG_STR_CHARS = 4096


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sanitize_value(val: Any) -> Any:
    if isinstance(val, str):
        if len(val) > _MAX_ARG_STR_CHARS:
            return val[:_MAX_ARG_STR_CHARS] + f"...[truncated {len(val) - _MAX_ARG_STR_CHARS} chars]"
        return val
    if isinstance(val, list):
        return [_sanitize_value(v) for v in val[:50]]
    if isinstance(val, dict):
        return {str(k): _sanitize_value(v) for k, v in val.items()}
    return val


def _default_server_cmd() -> list[str]:
    uv_bin = shutil.which("uv")
    if shutil.which("vidcraft-mcp"):
        return [uv_bin, "run", "--no-sync", "vidcraft-mcp"] if uv_bin else ["vidcraft-mcp"]
    if uv_bin:
        return [uv_bin, "run", "--no-sync", "python", "-m", "vidcraft.mcp.server"]
    return [sys.executable, "-m", "vidcraft.mcp.server"]


def _descendant_pids(root_pid: int) -> list[int]:
    """Collect root_pid and all descendant PIDs from /proc."""
    proc_dir = Path("/proc")
    if not proc_dir.is_dir():
        return [root_pid]
    children_by_ppid: dict[int, list[int]] = {}
    for entry in proc_dir.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        try:
            stat_text = (entry / "stat").read_text(encoding="utf-8", errors="replace")
            rparen = stat_text.rfind(")")
            if rparen < 0:
                continue
            rest = stat_text[rparen + 2 :].split()
            if len(rest) >= 2:
                ppid = int(rest[1])
                children_by_ppid.setdefault(ppid, []).append(pid)
        except OSError:
            continue

    tree: list[int] = []
    stack = [root_pid]
    seen: set[int] = set()
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        tree.append(cur)
        stack.extend(children_by_ppid.get(cur, ()))
    return tree


def _read_pid_rss_kb(pid: int) -> tuple[int, int]:
    """Return (VmRSS_kb, VmHWM_kb) from /proc/<pid>/status."""
    status_path = Path("/proc") / str(pid) / "status"
    vm_rss = 0
    vm_hwm = 0
    try:
        for line in status_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("VmRSS:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    vm_rss = int(parts[1])
            elif line.startswith("VmHWM:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    vm_hwm = int(parts[1])
    except OSError:
        pass
    return vm_rss, vm_hwm


def _sample_tree_rss_mb(root_pid: int) -> tuple[float, float]:
    """Return (root_rss_mb, tree_rss_mb) for root_pid and descendants."""
    if sys.platform == "win32":
        # /proc is Linux-only; use the Win32 working-set probe for the root.
        try:
            from vidcraft.platforms.windows import process_rss_mb

            rss_mb = float(process_rss_mb(root_pid) or 0.0)
        except Exception:  # noqa: BLE001 - tracing must never fail a call
            rss_mb = 0.0
        return round(rss_mb, 2), round(rss_mb, 2)
    root_rss_kb, root_hwm_kb = _read_pid_rss_kb(root_pid)
    tree_rss_kb = 0
    for pid in _descendant_pids(root_pid):
        rss_kb, _ = _read_pid_rss_kb(pid)
        tree_rss_kb += rss_kb
    root_peak_kb = max(root_rss_kb, root_hwm_kb)
    return round(root_peak_kb / 1024.0, 2), round(tree_rss_kb / 1024.0, 2)


def _extract_tool_outcome(msg: dict[str, Any]) -> tuple[str, str | None, str | None]:
    """Determine response status ('ok' | 'error'), error_code, and error_message."""
    rpc_err = msg.get("error")
    if isinstance(rpc_err, dict):
        return (
            "error",
            str(rpc_err.get("code", "JSONRPC_ERROR")),
            str(rpc_err.get("message", ""))[:300],
        )
    result = msg.get("result")
    if not isinstance(result, dict):
        return "ok", None, None

    if result.get("isError") is True:
        return "error", "MCP_IS_ERROR", str(result.get("content", ""))[:300]

    payload = result.get("structuredContent")
    if payload is None:
        content = result.get("content")
        if isinstance(content, list) and content:
            first = content[0]
            if isinstance(first, dict) and first.get("type") == "text":
                try:
                    parsed = json.loads(str(first.get("text", "")))
                    if isinstance(parsed, dict):
                        payload = parsed
                except Exception:  # noqa: BLE001
                    payload = None
    if isinstance(payload, dict) and payload.get("ok") is False:
        err_obj = payload.get("error")
        if isinstance(err_obj, dict):
            return (
                "error",
                str(err_obj.get("code", "TOOL_ERROR")),
                str(err_obj.get("message", ""))[:300],
            )
        return "error", "TOOL_ERROR", "Tool returned ok=false"
    return "ok", None, None


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def summarize_trace(
    trace_path: Path,
    *,
    peak_root_rss_mb: float = 0.0,
    peak_tree_rss_mb: float = 0.0,
    prev_summary_path: Path | None = None,
) -> dict[str, Any]:
    """Aggregate summary metrics directly from trace JSONL."""
    prev_root_rss = 0.0
    prev_tree_rss = 0.0
    if prev_summary_path is not None and prev_summary_path.is_file():
        try:
            prev = json.loads(prev_summary_path.read_text(encoding="utf-8"))
            prev_root_rss = float(prev.get("peak_rss_mb", 0.0) or 0.0)
            prev_tree_rss = float(prev.get("peak_tree_rss_mb", 0.0) or 0.0)
        except Exception:  # noqa: BLE001
            pass

    total_requests = 0
    tools_list_count = 0
    tools_call_count = 0
    resources_read_count = 0
    notifications_progress_count = 0
    poll_count_job_get = 0
    error_count = 0
    tools_called: dict[str, int] = {}
    errors: list[dict[str, Any]] = []
    latencies: list[float] = []

    if trace_path.is_file():
        for raw in trace_path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except Exception:  # noqa: BLE001
                continue
            kind = ev.get("event")
            method = str(ev.get("method", ""))
            if kind == "notification":
                if method == "notifications/progress":
                    notifications_progress_count += 1
                continue
            if kind != "rpc":
                continue

            total_requests += 1
            if method == "tools/list":
                tools_list_count += 1
            elif method == "tools/call":
                tools_call_count += 1
                tname = str(ev.get("tool_name") or "")
                if tname:
                    tools_called[tname] = tools_called.get(tname, 0) + 1
                if tname == "job_get":
                    poll_count_job_get += 1
            elif method == "resources/read":
                resources_read_count += 1

            lat = ev.get("latency_ms")
            if isinstance(lat, (int, float)):
                latencies.append(float(lat))

            if ev.get("status") == "error":
                error_count += 1
                errors.append({
                    "method": method,
                    "tool_name": ev.get("tool_name"),
                    "action": ev.get("action"),
                    "error_code": ev.get("error_code"),
                    "error_message": ev.get("error_message"),
                    "ts_utc": ev.get("ts_utc"),
                })

    return {
        "updated_at": _utc_now(),
        "trace_path": str(trace_path),
        "total_requests": total_requests,
        "tools_list_count": tools_list_count,
        "tools_call_count": tools_call_count,
        "resources_read_count": resources_read_count,
        "notifications_progress_count": notifications_progress_count,
        "poll_count_job_get": poll_count_job_get,
        "error_count": error_count,
        "tools_called": tools_called,
        "errors": errors,
        "total_latency_ms": round(sum(latencies), 3),
        "max_latency_ms": round(max(latencies), 3) if latencies else 0.0,
        "peak_rss_mb": round(max(prev_root_rss, peak_root_rss_mb), 2),
        "peak_tree_rss_mb": round(max(prev_tree_rss, peak_tree_rss_mb), 2),
    }


def run_proxy(
    *,
    trace_path: Path,
    summary_path: Path | None,
    server_cmd: list[str],
    append: bool = False,
    rss_interval_ms: int = 250,
    cwd: Path | None = None,
) -> int:
    trace_path.parent.mkdir(parents=True, exist_ok=True)
    mode = "a" if append else "w"
    trace_fh = trace_path.open(mode, encoding="utf-8")

    lock = threading.Lock()
    pending: dict[str, dict[str, Any]] = {}
    stop_event = threading.Event()
    rss_peaks = {"root_mb": 0.0, "tree_mb": 0.0}

    def _write_trace_event(event: dict[str, Any]) -> None:
        with lock:
            trace_fh.write(json.dumps(event, ensure_ascii=False) + "\n")
            trace_fh.flush()

    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    proc_env = dict(os.environ)
    existing_pp = proc_env.get("PYTHONPATH", "")
    pp_parts = [p for p in existing_pp.split(os.pathsep) if p]
    if src_dir not in pp_parts:
        proc_env["PYTHONPATH"] = os.pathsep.join([src_dir, *pp_parts])

    proc = subprocess.Popen(
        server_cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=sys.stderr,
        cwd=str(cwd) if cwd is not None else None,
        env=proc_env,
        shell=False,
    )
    assert proc.stdin is not None
    assert proc.stdout is not None

    def _handle_signal(_signum: int, _frame: Any) -> None:
        stop_event.set()
        try:
            if proc.poll() is None:
                proc.terminate()
        except OSError:
            pass

    prev_sigterm = signal.signal(signal.SIGTERM, _handle_signal)
    prev_sigint = signal.signal(signal.SIGINT, _handle_signal)

    def _pump_rss() -> None:
        interval = max(0.05, rss_interval_ms / 1000.0)
        while not stop_event.is_set() and proc.poll() is None:
            root_mb, tree_mb = _sample_tree_rss_mb(proc.pid)
            with lock:
                rss_peaks["root_mb"] = max(rss_peaks["root_mb"], root_mb)
                rss_peaks["tree_mb"] = max(rss_peaks["tree_mb"], tree_mb)
            stop_event.wait(interval)

    def _pump_client_to_server() -> None:
        try:
            while not stop_event.is_set():
                line = sys.stdin.buffer.readline()
                if not line:
                    break
                stripped = line.strip()
                if stripped:
                    try:
                        msg = json.loads(stripped.decode("utf-8"))
                    except Exception:  # noqa: BLE001
                        msg = None
                    if isinstance(msg, dict) and "method" in msg and "id" in msg:
                        method = str(msg["method"])
                        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
                        tool_name = str(params.get("name", "")) if method == "tools/call" else None
                        args = params.get("arguments") if method == "tools/call" else None
                        action = None
                        if isinstance(args, dict):
                            inp = args.get("inp")
                            if isinstance(inp, dict) and "action" in inp:
                                action = str(inp["action"])
                            elif "action" in args:
                                action = str(args["action"])
                        uri = str(params.get("uri", "")) if method == "resources/read" else None
                        req_key = json.dumps(msg["id"], sort_keys=True)
                        with lock:
                            pending[req_key] = {
                                "id": msg["id"],
                                "method": method,
                                "tool_name": tool_name,
                                "action": action,
                                "uri": uri,
                                "arguments": _sanitize_value(args) if args is not None else None,
                                "t_start": time.monotonic(),
                                "ts_utc": _utc_now(),
                            }
                try:
                    proc.stdin.write(line)
                    proc.stdin.flush()
                except OSError:
                    break
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    def _pump_server_to_client() -> None:
        try:
            while True:
                line = proc.stdout.readline()
                if not line:
                    break
                stripped = line.strip()
                if stripped:
                    try:
                        msg = json.loads(stripped.decode("utf-8"))
                    except Exception:  # noqa: BLE001
                        msg = None
                    if isinstance(msg, dict):
                        if "id" in msg and "method" not in msg:
                            req_key = json.dumps(msg["id"], sort_keys=True)
                            with lock:
                                req = pending.pop(req_key, None)
                            if req is not None:
                                latency_ms = round((time.monotonic() - req["t_start"]) * 1000.0, 3)
                                status, err_code, err_msg = _extract_tool_outcome(msg)
                                event: dict[str, Any] = {
                                    "event": "rpc",
                                    "ts_utc": req["ts_utc"],
                                    "id": req["id"],
                                    "method": req["method"],
                                    "status": status,
                                    "latency_ms": latency_ms,
                                }
                                if req["tool_name"]:
                                    event["tool_name"] = req["tool_name"]
                                if req["action"]:
                                    event["action"] = req["action"]
                                if req["uri"]:
                                    event["uri"] = req["uri"]
                                if req["arguments"] is not None:
                                    event["arguments"] = req["arguments"]
                                if err_code:
                                    event["error_code"] = err_code
                                if err_msg:
                                    event["error_message"] = err_msg
                                _write_trace_event(event)
                        elif "method" in msg:
                            _write_trace_event({
                                "event": "notification",
                                "ts_utc": _utc_now(),
                                "method": str(msg["method"]),
                                "params": _sanitize_value(msg.get("params")),
                            })
                try:
                    sys.stdout.buffer.write(line)
                    sys.stdout.buffer.flush()
                except OSError:
                    break
        finally:
            stop_event.set()

    t_rss = threading.Thread(target=_pump_rss, name="mcp-proxy-rss", daemon=True)
    t_in = threading.Thread(target=_pump_client_to_server, name="mcp-proxy-in", daemon=True)
    t_out = threading.Thread(target=_pump_server_to_client, name="mcp-proxy-out", daemon=True)
    t_rss.start()
    t_out.start()
    t_in.start()

    try:
        t_in.join()
        # Wait cleanly for server to finish pending output after client EOF.
        try:
            rc = proc.wait(timeout=10.0)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                rc = proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                rc = proc.wait(timeout=5.0)
        t_out.join(timeout=5.0)
    finally:
        stop_event.set()
        t_rss.join(timeout=2.0)
        signal.signal(signal.SIGTERM, prev_sigterm)
        signal.signal(signal.SIGINT, prev_sigint)

        # Record any unanswered requests on abrupt shutdown/SIGTERM so traces are never lost.
        with lock:
            leftover = list(pending.values())
            pending.clear()
        for req in leftover:
            _write_trace_event({
                "event": "rpc",
                "ts_utc": req["ts_utc"],
                "id": req["id"],
                "method": req["method"],
                "tool_name": req["tool_name"],
                "action": req["action"],
                "uri": req["uri"],
                "status": "error",
                "error_code": "PROXY_INTERRUPTED",
                "error_message": "Proxy terminated before server response",
                "latency_ms": round((time.monotonic() - req["t_start"]) * 1000.0, 3),
            })
        trace_fh.flush()
        trace_fh.close()

        if summary_path is not None:
            summary = summarize_trace(
                trace_path,
                peak_root_rss_mb=rss_peaks["root_mb"],
                peak_tree_rss_mb=rss_peaks["tree_mb"],
                prev_summary_path=summary_path if append else None,
            )
            _atomic_write_json(summary_path, summary)
    return rc


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace", required=True, type=Path, help="Output JSONL trace file")
    parser.add_argument("--summary", type=Path, default=None, help="Output summary JSON file")
    parser.add_argument("--append", action="store_true", help="Append to existing trace and aggregate summary")
    parser.add_argument("--rss-interval-ms", type=int, default=250, help="RSS sampling interval in ms")
    parser.add_argument("--server-cmd", default="", help="Override server command string")
    parser.add_argument("--cwd", type=Path, default=None, help="Working directory for spawned server")
    args = parser.parse_args()

    cmd = shlex.split(args.server_cmd) if args.server_cmd.strip() else _default_server_cmd()
    summary = args.summary if args.summary is not None else args.trace.with_suffix(".summary.json")
    rc = run_proxy(
        trace_path=args.trace.resolve(),
        summary_path=summary.resolve(),
        server_cmd=cmd,
        append=bool(args.append),
        rss_interval_ms=max(50, int(args.rss_interval_ms)),
        cwd=args.cwd.resolve() if args.cwd is not None else None,
    )
    raise SystemExit(rc)


if __name__ == "__main__":
    main()

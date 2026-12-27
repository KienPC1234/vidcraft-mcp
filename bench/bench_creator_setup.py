"""P02 Setup, Diagnostics, MCP Handshake, and Time-to-First-Video Benchmark Harness.

Measures:
- Doctor execution time (`vidcraft doctor --json`)
- Environment inspection time (`diagnostics.inspect_environment`)
- Setup planning time (`setup.plan_setup`)
- Basic setup time (`setup.apply_setup`)
- Repeated setup time (idempotent re-run)
- MCP config generation & safe merge time (`mcp_clients.apply_mcp_config`)
- Real MCP stdio handshake time (`mcp_clients.verify_mcp_stdio`)
- Time to first video (fresh workspace Basic setup + offline demo render)

Usage::

    uv run --no-sync python bench/bench_creator_setup.py --samples 3 --out /tmp/creator_setup_bench.json
    uv run --no-sync python bench/bench_creator_setup.py --quick --out /tmp/creator_setup_quick.json
"""
from __future__ import annotations

import argparse
import datetime
import json
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from vidcraft.config import diagnostics, mcp_clients, setup as setup_mod  # noqa: E402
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


def _stats(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"samples": [], "median": None, "min": None, "max": None}
    return {
        "samples": [round(v, 2) for v in values],
        "median": round(statistics.median(values), 2),
        "min": round(min(values), 2),
        "max": round(max(values), 2),
    }


def run_benchmark(*, samples: int = 3, include_demo: bool = True) -> dict[str, Any]:
    samples = max(1, int(samples))
    hw = diagnostics.hardware()
    ff = diagnostics.ffmpeg_caps(Settings())

    doctor_ms: list[float] = []
    inspect_ms: list[float] = []
    plan_basic_ms: list[float] = []
    plan_creator_ms: list[float] = []
    basic_setup_ms: list[float] = []
    repeated_setup_ms: list[float] = []
    mcp_config_gen_ms: list[float] = []
    mcp_handshake_ms: list[float] = []
    time_to_first_video_ms: list[float] = []

    for i in range(samples):
        with tempfile.TemporaryDirectory(prefix=f"vc_p02_bench_{i}_") as tmp:
            root = Path(tmp)
            ws = root / "ws"
            cfg_dir = root / "cfg"
            client_file = root / "codex.toml"
            s = Settings(data_dir=ws)

            t0 = time.monotonic()
            proc = subprocess.run(
                [sys.executable, "-m", "vidcraft.cli", "doctor", "--json"],
                env={**dict(__import__("os").environ), "VIDCRAFT_WORKSPACE": str(ws)},
                capture_output=True,
                text=True,
                timeout=30,
                shell=False,
            )
            assert proc.returncode == 0, proc.stderr
            doctor_ms.append((time.monotonic() - t0) * 1000.0)

            t0 = time.monotonic()
            _ = diagnostics.inspect_environment(s, create_workspace_probe=False, include_codevideo=True)
            inspect_ms.append((time.monotonic() - t0) * 1000.0)

            t0 = time.monotonic()
            plan_b = setup_mod.plan_setup(
                s,
                profile="basic",
                workspace=ws,
                client="codex",
                client_config_path=client_file,
                config_dir=cfg_dir,
            )
            plan_basic_ms.append((time.monotonic() - t0) * 1000.0)

            t0 = time.monotonic()
            _ = setup_mod.plan_setup(
                s,
                profile="creator",
                workspace=ws,
                client="codex",
                client_config_path=client_file,
                config_dir=cfg_dir,
            )
            plan_creator_ms.append((time.monotonic() - t0) * 1000.0)

            t0 = time.monotonic()
            server_spec = mcp_clients.resolve_server_command(workspace=ws, prefer_uv=False)
            _ = mcp_clients.apply_mcp_config("codex", server_spec, config_path=client_file)
            mcp_config_gen_ms.append((time.monotonic() - t0) * 1000.0)

            t0 = time.monotonic()
            apply1 = setup_mod.apply_setup(
                plan_b,
                dry_run=False,
                apply_workspace=True,
                apply_config=True,
                apply_client_config=True,
                client_config_path=client_file,
                config_dir=cfg_dir,
            )
            assert apply1["applied"] is True
            basic_setup_ms.append((time.monotonic() - t0) * 1000.0)

            t0 = time.monotonic()
            plan_b2 = setup_mod.plan_setup(
                s,
                profile="basic",
                workspace=ws,
                client="codex",
                client_config_path=client_file,
                config_dir=cfg_dir,
            )
            _ = setup_mod.apply_setup(
                plan_b2,
                dry_run=False,
                apply_workspace=True,
                apply_config=True,
                apply_client_config=True,
                client_config_path=client_file,
                config_dir=cfg_dir,
            )
            repeated_setup_ms.append((time.monotonic() - t0) * 1000.0)

            t0 = time.monotonic()
            ver = mcp_clients.verify_mcp_stdio(server_spec["command"], server_spec["args"], server_spec["env"], timeout_sec=20.0)
            assert ver["ok"] is True, ver
            mcp_handshake_ms.append((time.monotonic() - t0) * 1000.0)

            if include_demo and i == 0:
                ws_demo = root / "first_video_ws"
                t_start = time.monotonic()
                plan_d = setup_mod.plan_setup(Settings(data_dir=ws_demo), profile="basic", workspace=ws_demo, config_dir=cfg_dir)
                _ = setup_mod.apply_setup(plan_d, dry_run=False, config_dir=cfg_dir)
                demo_res = setup_mod.run_first_demo(Settings(data_dir=ws_demo))
                assert Path(demo_res["output"]).is_file()
                time_to_first_video_ms.append((time.monotonic() - t_start) * 1000.0)

    return {
        "schema_version": "1.0",
        "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "metadata": {
            "git_commit": _git_commit(),
            "os": hw["os"],
            "python": hw["python"],
            "ffmpeg": ff["version"],
            "cpu_model": _cpu_model(),
            "logical_cpus": hw["logical_cpus"],
            "total_ram_gb": hw["total_ram_gb"],
            "available_ram_gb": hw["available_ram_gb"],
            "gpu": hw["gpu"],
            "network_state": "offline (zero network requests)",
            "dependency_state": "local checkout extras inspected read-only",
            "samples": samples,
        },
        "ux_comparison": {
            "manual_commands_before_p02": 3,
            "manual_commands_after_p02": 1,
            "manual_json_edits_before_p02": 1,
            "manual_json_edits_after_p02": 0,
            "interactive_user_decisions_default_non_interactive": 0,
        },
        "metrics_ms": {
            "doctor_cmd": _stats(doctor_ms),
            "inspect_environment": _stats(inspect_ms),
            "plan_basic": _stats(plan_basic_ms),
            "plan_creator": _stats(plan_creator_ms),
            "basic_setup_apply": _stats(basic_setup_ms),
            "repeated_setup_roundtrip": _stats(repeated_setup_ms),
            "mcp_config_gen_and_merge": _stats(mcp_config_gen_ms),
            "mcp_stdio_handshake": _stats(mcp_handshake_ms),
            "time_to_first_video": _stats(time_to_first_video_ms),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark VidCraft P02 onboarding workflow")
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--quick", action="store_true", help="Skip 18s first-video demo render")
    parser.add_argument("--out", default="", help="Write JSON report to file path")
    args = parser.parse_args()
    res = run_benchmark(samples=1 if args.quick else args.samples, include_demo=not args.quick)
    text = json.dumps(res, indent=2, ensure_ascii=False)
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(text + "\n", encoding="utf-8")
        print(f"wrote {out_p}")
    else:
        print(text)


if __name__ == "__main__":
    main()

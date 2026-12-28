"""P02 Installation, Onboarding, Unified Diagnostics, MCP Client Merge, and First-Run Tests."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import tomllib
from click.testing import CliRunner

import vidcraft.cli as cli_mod
from vidcraft.app.projects import create_project, open_project
from vidcraft.codevideo.trust import TrustStore
from vidcraft.config import diagnostics, manager, mcp_clients, setup as setup_mod
from vidcraft.config.secrets import SecretsStore
from vidcraft.mcp.contracts import PatchIn
from vidcraft.mcp.tools import timeline as t_timeline
from vidcraft.settings import Settings


def _isolated_env(tmp_path: Path, monkeypatch, workspace: Path | None = None) -> tuple[Path, Path]:
    cfg_root = tmp_path / "xdg_cfg"
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    ws = workspace or (tmp_path / "workspace")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg_root))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("VIDCRAFT_WORKSPACE", str(ws))
    monkeypatch.delenv("VIDCRAFT_DATA", raising=False)
    monkeypatch.setenv("NO_COLOR", "1")
    return cfg_root / "vidcraft", ws


def test_diagnostics_collect_backward_compat_and_readonly(tmp_path: Path) -> None:
    missing_ws = tmp_path / "never_created_ws"
    s = Settings(data_dir=missing_ws)

    # Read-only inspect must never create missing workspace directories
    env = diagnostics.inspect_environment(s, create_workspace_probe=False, include_codevideo=False)
    assert not missing_ws.exists()
    assert env["schema_version"] == "1.0"
    assert env["components"]["workspace"]["status"] == diagnostics.STATUS_READY

    # Legacy collect() shape preserved exactly for existing consumers/tests
    legacy = diagnostics.collect(s, bench=False)
    assert set(legacy) == {"hardware", "ffmpeg", "storage", "ai"}


def test_diagnostics_missing_binaries_libass_and_timeouts(tmp_path: Path, monkeypatch) -> None:
    ws = tmp_path / "ws"
    s_missing = Settings(data_dir=ws, ffmpeg_bin="definitely_missing_ffmpeg_bin", ffprobe_bin="definitely_missing_ffprobe_bin")
    env = diagnostics.inspect_environment(s_missing, create_workspace_probe=False, platform_override="win32", include_codevideo=False)
    assert env["ok"] is False
    codes = {i["code"] for i in env["issues"]}
    assert "FFMPEG_MISSING" in codes
    assert "FFPROBE_MISSING" in codes
    ff_issue = next(i for i in env["issues"] if i["code"] == "FFMPEG_MISSING")
    assert "BtbN" in ff_issue["recommended_action"] or "choco" in ff_issue["recommended_action"]

    # Simulate timeout on subprocess probe
    def _timeout_run(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="ffmpeg", timeout=1)

    monkeypatch.setattr(diagnostics.subprocess, "run", _timeout_run)
    ok_flag, msg = diagnostics._run(["ffmpeg", "-version"], timeout=1)
    assert ok_flag is False
    assert "timeout" in msg

    # Simulate ffmpeg without libass and CUDA runtime mismatch without touching global state
    monkeypatch.undo()
    monkeypatch.setattr(diagnostics, "ffmpeg_caps", lambda _s: {
        "available": True, "executable": "/usr/bin/ffmpeg", "version": "ffmpeg test",
        "libass": False, "encoders": {"libx264": True, "aac": True, "nvenc_h264": False, "nvenc_hevc": False},
    })
    monkeypatch.setattr(diagnostics, "ffprobe_caps", lambda _s: {"available": True, "executable": "/usr/bin/ffprobe", "version": "ffprobe test", "error": ""})
    monkeypatch.setattr(diagnostics, "hardware", lambda: {
        "os": "Linux 6.0", "platform": "linux", "arch": "x86_64", "python": "3.12.0",
        "cpu_count": 8, "logical_cpus": 8, "physical_cpus": 4, "total_ram_gb": 16.0,
        "available_ram_gb": 10.0, "gpu": {"hint": "nvidia", "hardware_present": True, "driver_present": True, "gpus": ["RTX, 8192 MiB"], "vram_total_mb": 8192},
    })
    monkeypatch.setattr(diagnostics, "ai_backends", lambda: {
        "faster_whisper": True, "open_clip": False, "torch": False, "onnxruntime": False,
        "whisper_cpp": False, "cuda": "yes", "stt_cuda": "no", "clip_cuda": "unknown",
    })
    env2 = diagnostics.inspect_environment(Settings(data_dir=ws), include_codevideo=False)
    assert env2["ok"] is True  # Basic/core still usable when libass absent or CUDA fallback is CPU
    codes2 = {i["code"] for i in env2["issues"]}
    assert "LIBASS_MISSING" in codes2
    assert "CUDA_RUNTIME_MISMATCH" in codes2
    lib_iss = next(i for i in env2["issues"] if i["code"] == "LIBASS_MISSING")
    assert "SRT" in lib_iss["available_alternative"]


def test_setup_profiles_and_hardware_recommendations(tmp_path: Path, monkeypatch) -> None:
    cfg_dir, ws = _isolated_env(tmp_path, monkeypatch)

    # Simulate host without Chromium, Node, GPU, or AI packages: Basic must still succeed
    monkeypatch.setattr(diagnostics, "python_extras_caps", lambda: {
        k: {"installed": False, "extra": k.replace("_", "-")}
        for k in ("settings", "gui", "image_large", "codevideo_render", "audio_ai", "stt", "text_ai", "vision", "interop")
    })
    monkeypatch.setattr(diagnostics, "ai_backends", lambda: {
        "faster_whisper": False, "open_clip": False, "torch": False, "onnxruntime": False,
        "whisper_cpp": False, "cuda": "unknown", "stt_cuda": "unknown", "clip_cuda": "unknown",
    })
    monkeypatch.setattr(diagnostics, "hardware", lambda: {
        "os": "Linux 6.0", "platform": "linux", "arch": "x86_64", "python": "3.12.0",
        "cpu_count": 4, "logical_cpus": 4, "physical_cpus": 4, "total_ram_gb": 8.0,
        "available_ram_gb": 5.0, "gpu": {"hint": "none_detected", "hardware_present": False, "driver_present": False, "gpus": [], "vram_total_mb": None},
    })

    plan_basic = setup_mod.plan_setup(Settings(data_dir=ws), profile="basic", config_dir=cfg_dir, home_override=tmp_path)
    assert plan_basic["ok"] is True
    assert plan_basic["dependency_plan"]["capabilities"]["core"]["feature_usable"] is True
    assert not ws.exists()

    plan_creator = setup_mod.plan_setup(Settings(data_dir=ws), profile="creator", config_dir=cfg_dir, home_override=tmp_path)
    assert plan_creator["model_recommendations"]["whisper_model"] == "tiny"
    assert plan_creator["model_recommendations"]["stt_device"] == "cpu"
    assert "stt" in plan_creator["dependency_plan"]["missing_extras"]
    assert "--extra stt" in (plan_creator["dependency_plan"]["recommended_sync_command"] or "")

    # Custom profile resolves transitive dependencies (codevideo -> browser_rendering -> core)
    plan_custom = setup_mod.plan_setup(
        Settings(data_dir=ws),
        profile="custom",
        custom_capabilities=["codevideo"],
        stt_model="small",
        config_dir=cfg_dir,
        home_override=tmp_path,
    )
    assert plan_custom["selected_capabilities"] == ["core", "browser_rendering", "codevideo"]
    assert plan_custom["model_recommendations"]["whisper_model"] == "small"


def test_setup_dry_run_json_secrets_and_unicode_spaces_workspace(tmp_path: Path, monkeypatch) -> None:
    cfg_dir, _ = _isolated_env(tmp_path, monkeypatch)
    sentinel = "sk-SENTINEL-DO-NOT-LEAK-998877"
    store = SecretsStore(cfg_dir)
    store.set("pexels", sentinel)

    unicode_ws = tmp_path / "Dự án 2026" / "Studio Space"
    runner = CliRunner()
    res = runner.invoke(cli_mod.main, [
        "setup", "--profile", "basic", "--non-interactive", "--dry-run", "--json",
        "--workspace", str(unicode_ws),
    ])
    assert res.exit_code == 0, res.output
    assert sentinel not in res.output
    data = json.loads(res.output)
    assert data["schema_version"] == "1.0"
    assert data["dry_run"] is True
    assert data["apply"]["workspace_created"] is False
    assert not unicode_ws.exists()
    assert "\x1b[" not in res.output

    # Apply setup cleanly to Unicode + spaces workspace and verify existing projects are preserved
    res_apply = runner.invoke(cli_mod.main, [
        "setup", "--profile", "basic", "--non-interactive", "--json",
        "--workspace", str(unicode_ws),
    ])
    assert res_apply.exit_code == 0, res_apply.output
    applied = json.loads(res_apply.output)
    assert applied["apply"]["workspace_created"] is True
    assert unicode_ws.is_dir()

    s_unicode = Settings(data_dir=unicode_ws)
    proj = create_project(s_unicode, "Unicode Kept Project")
    pid = proj.project_id

    # Repeated setup preserves project and reports existing_projects_count == 1
    res_repeat = runner.invoke(cli_mod.main, [
        "setup", "--profile", "basic", "--non-interactive", "--json",
        "--workspace", str(unicode_ws),
    ])
    assert res_repeat.exit_code == 0
    rep = json.loads(res_repeat.output)
    assert rep["plan"]["workspace_plan"]["existing_projects_count"] == 1
    assert (unicode_ws / pid).is_dir()

    # Invalid workspace path (file collision & null byte)
    blocker = tmp_path / "file_blocker"
    blocker.write_text("not a dir", encoding="utf-8")
    bad_plan = setup_mod.plan_setup(Settings(data_dir=tmp_path / "ws"), workspace=blocker, config_dir=cfg_dir)
    assert bad_plan["workspace_plan"]["valid"] is False
    bad_null = setup_mod.plan_setup(Settings(data_dir=tmp_path / "ws"), workspace="/tmp/bad\x00ws", config_dir=cfg_dir)
    assert bad_null["workspace_plan"]["valid"] is False


def test_setup_interactive_cancellation(tmp_path: Path, monkeypatch) -> None:
    cfg_dir, ws = _isolated_env(tmp_path, monkeypatch)
    runner = CliRunner()
    # Ctrl-C / empty EOF abort during interactive prompt
    res = runner.invoke(cli_mod.main, ["setup", "--interactive"], input="\x03")
    assert res.exit_code != 0
    assert not ws.exists()
    assert not (cfg_dir / "config.toml").exists()


def test_mcp_client_config_merge_backup_malformed_and_codex_parity(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    spec = mcp_clients.resolve_server_command(workspace=ws, allowed_roots=[tmp_path])
    assert "VIDCRAFT_ALLOWED_ROOTS" in spec["env"]

    # 1. Codex TOML preserves comments, unrelated servers, creates backup, and is idempotent
    codex_toml = tmp_path / "codex_config.toml"
    codex_toml.write_text(
        "# User personal Codex configuration\n"
        "model = \"gpt-5\"\n\n"
        "[mcp_servers.other_tool]\n"
        "command = \"npx\"\n"
        "args = [\"-y\", \"other-mcp\"]\n",
        encoding="utf-8",
    )
    res1 = mcp_clients.apply_mcp_config("codex", spec, config_path=codex_toml)
    assert res1["applied"] is True
    assert res1["backup_path"] is not None and Path(res1["backup_path"]).is_file()
    written_toml = codex_toml.read_text(encoding="utf-8")
    assert "# User personal Codex configuration" in written_toml
    parsed_toml = tomllib.loads(written_toml)
    assert parsed_toml["model"] == "gpt-5"
    assert parsed_toml["mcp_servers"]["other_tool"]["command"] == "npx"
    assert parsed_toml["mcp_servers"]["vidcraft"]["env"]["VIDCRAFT_WORKSPACE"] == str(ws)

    # Re-apply is unchanged with no second backup
    res2 = mcp_clients.apply_mcp_config("codex", spec, config_path=codex_toml)
    assert res2["applied"] is False
    assert res2["action"] == "unchanged"
    assert res2["backup_path"] is None

    # Verify native codex-cli binary recognizes the same TOML schema if installed
    codex_bin = shutil.which("codex")
    if codex_bin:
        iso_codex = tmp_path / "codex_home_check"
        iso_codex.mkdir()
        (iso_codex / "config.toml").write_text(written_toml, encoding="utf-8")
        cenv = dict(os.environ, CODEX_HOME=str(iso_codex))
        got = subprocess.run([codex_bin, "mcp", "get", "vidcraft", "--json"], capture_output=True, text=True, env=cenv, timeout=10)
        assert got.returncode == 0, got.stderr
        cdata = json.loads(got.stdout)
        assert cdata["name"] == "vidcraft"

    # 2. VS Code JSONC preserves unrelated servers and handles comments + trailing commas
    vscode_mcp = tmp_path / ".vscode" / "mcp.json"
    vscode_mcp.parent.mkdir(parents=True)
    vscode_mcp.write_text(
        "// Workspace MCP servers\n"
        "{\n"
        "  /* existing servers */\n"
        "  \"servers\": {\n"
        "    \"eslint\": { \"command\": \"eslint-mcp\", \"args\": [], },\n"
        "  },\n"
        "}\n",
        encoding="utf-8",
    )
    vres = mcp_clients.apply_mcp_config("vscode", spec, config_path=vscode_mcp)
    assert vres["applied"] is True
    vtext = vscode_mcp.read_text(encoding="utf-8")
    assert "// Workspace MCP servers" in vtext
    vdoc = json.loads("\n".join(line for line in vtext.splitlines() if not line.startswith("//")))
    assert "eslint" in vdoc["servers"]
    assert vdoc["servers"]["vidcraft"]["type"] == "stdio"

    # 3. Malformed JSON/TOML is never overwritten and returns snippet
    bad_json = tmp_path / "broken_cursor.json"
    bad_raw = "{ invalid json !!"
    bad_json.write_text(bad_raw, encoding="utf-8")
    err_res = mcp_clients.apply_mcp_config("cursor", spec, config_path=bad_json)
    assert err_res["applied"] is False
    assert err_res["action"] == "error"
    assert bad_json.read_text(encoding="utf-8") == bad_raw
    assert "\"mcpServers\"" in err_res["snippet"]

    # 4. OpenCode CLI JSON/JSONC (`mcp.servers.vidcraft`, `type: local`, array `command`, `environment`) + native validation
    oc_file = tmp_path / "opencode.json"
    oc_file.write_text(
        json.dumps({"model": "anthropic/claude-sonnet", "mcp": {"servers": {"other": {"type": "local", "command": ["echo", "hi"]}}}}, indent=2),
        encoding="utf-8",
    )
    oc_res = mcp_clients.apply_mcp_config("opencode", spec, config_path=oc_file, scope="project")
    assert oc_res["applied"] is True
    assert oc_res["cli_command"] and oc_res["cli_command"][:3] == ["opencode", "mcp", "add"]
    oc_doc = json.loads(oc_file.read_text(encoding="utf-8"))
    assert oc_doc["model"] == "anthropic/claude-sonnet"
    assert "other" in oc_doc["mcp"]["servers"]
    vc_oc = oc_doc["mcp"]["servers"]["vidcraft"]
    assert vc_oc["type"] == "local"
    assert vc_oc["command"] == [spec["command"], *spec["args"]]
    assert vc_oc["environment"]["VIDCRAFT_WORKSPACE"] == str(ws)

    # Idempotent re-apply on OpenCode config
    oc_res2 = mcp_clients.apply_mcp_config("opencode", spec, config_path=oc_file, scope="project")
    assert oc_res2["applied"] is False and oc_res2["action"] == "unchanged"

    opencode_bin = shutil.which("opencode")
    if opencode_bin:
        iso_oc = tmp_path / "opencode_iso"
        iso_oc.mkdir()
        oc_env = {
            "HOME": str(iso_oc),
            "PATH": os.environ.get("PATH", ""),
            "XDG_CONFIG_HOME": str(iso_oc / "xdg"),
            "XDG_STATE_HOME": str(iso_oc / "state"),
            "XDG_DATA_HOME": str(iso_oc / "data"),
            "XDG_CACHE_HOME": str(iso_oc / "cache"),
            "TMPDIR": str(iso_oc / "tmp"),
        }
        (iso_oc / "tmp").mkdir()
        add_cmd = [
            opencode_bin, "mcp", "add", "vidcraft",
            "--env", f"VIDCRAFT_WORKSPACE={ws}",
            "--env", f"VIDCRAFT_ALLOWED_ROOTS={tmp_path}",
            "--", spec["command"], *spec["args"],
        ]
        add_proc = subprocess.run(
            add_cmd, cwd=str(iso_oc), env=oc_env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=15, shell=False,
        )
        assert add_proc.returncode == 0, add_proc.stderr
        cli_generated = json.loads((iso_oc / "opencode.json").read_text(encoding="utf-8"))
        assert cli_generated["mcp"]["servers"]["vidcraft"] == vc_oc

    # 5. Windows/macOS path mapping checks (unit-tested platform paths)
    win_cd = mcp_clients.default_client_config_path("claude-desktop", platform_override="win32", home_override=Path("C:/Users/Alice"))
    assert "Claude" in str(win_cd) and str(win_cd).endswith("claude_desktop_config.json")
    mac_vs = mcp_clients.default_client_config_path("vscode", platform_override="darwin", home_override=Path("/Users/alice"))
    assert "Application Support/Code/User/mcp.json" in mac_vs.as_posix()


def test_setup_repair_workflow_preserves_data(tmp_path: Path, monkeypatch) -> None:
    cfg_dir, ws = _isolated_env(tmp_path, monkeypatch)
    cfg_dir.mkdir(parents=True, exist_ok=True)
    good_cfg = manager.config_path(cfg_dir)
    manager.save(manager.AppConfig(), cfg_dir)
    backup = good_cfg.with_name("config.toml.vidcraft.20260101T000000Z.bak")
    backup.write_text(good_cfg.read_text(encoding="utf-8"), encoding="utf-8")
    good_cfg.write_text("not = [valid toml", encoding="utf-8")

    # Read-only repair diagnoses without mutating
    ro = setup_mod.repair_setup(Settings(data_dir=ws), apply=False, config_dir=cfg_dir)
    assert ro["ok"] is False
    assert any(f["code"] == "CONFIG_TOML_INVALID" for f in ro["findings"])
    assert not ws.exists()

    # Apply repair creates workspace and restores valid config.toml from backup
    fixed = setup_mod.repair_setup(Settings(data_dir=ws), apply=True, config_dir=cfg_dir)
    assert fixed["ok"] is True
    assert ws.is_dir()
    assert tomllib.loads(good_cfg.read_text(encoding="utf-8"))["version"] == 1


def test_mcp_stdio_verify_real_error_and_timeout(tmp_path: Path) -> None:
    ws = tmp_path / "verify_ws"
    ws.mkdir(parents=True, exist_ok=True)
    spec = mcp_clients.resolve_server_command(workspace=ws, prefer_uv=False)

    res = mcp_clients.verify_mcp_stdio(spec["command"], spec["args"], spec["env"], timeout_sec=20.0)
    assert res["ok"] is True, res
    assert res["handshake_passed"] is True
    assert res["server_name"] == "vidcraft"
    assert res["tool_count"] >= 40
    assert res["core_tools_present"] is True
    assert res["capabilities_ok"] is True

    bad_exe = mcp_clients.verify_mcp_stdio("nonexistent_vidcraft_exe_12345", [], timeout_sec=2.0)
    assert bad_exe["ok"] is False
    assert bad_exe["error_code"] == "INVALID_EXECUTABLE"

    timed_out = mcp_clients.verify_mcp_stdio(sys.executable, ["-c", "import time; time.sleep(30)"], timeout_sec=0.6)
    assert timed_out["ok"] is False
    assert timed_out["error_code"] == "TIMEOUT"


def test_setup_to_demo_reopen_and_subsequent_edit(tmp_path: Path, monkeypatch) -> None:
    cfg_dir, ws = _isolated_env(tmp_path, monkeypatch)
    runner = CliRunner()

    res = runner.invoke(cli_mod.main, [
        "setup", "--profile", "basic", "--non-interactive", "--json",
        "--workspace", str(ws), "--demo",
    ])
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert data["ok"] is True
    demo = data["demo"]
    assert Path(demo["output"]).is_file()
    assert Path(demo["contact_sheet"]).is_file()

    # Validate output MP4 streams via ffprobe
    ffprobe_bin = shutil.which("ffprobe") or "ffprobe"
    pr = subprocess.run(
        [ffprobe_bin, "-v", "error", "-show_entries", "stream=codec_type", "-of", "json", demo["output"]],
        capture_output=True, text=True, timeout=15, check=True,
    )
    codecs = {s["codec_type"] for s in json.loads(pr.stdout)["streams"]}
    assert codecs == {"video", "audio"}

    # Reopen generated project and apply a real title edit (first-run prompt workflow)
    s_ws = Settings(data_dir=ws)
    opened = open_project(s_ws, demo["project_id"])
    assert opened["project_id"] == demo["project_id"]
    rev = int(opened["revision"])
    trust = TrustStore(tmp_path / "trust.json")
    ops = [
        {"op": "remove_clip", "clip_id": "cap_title"},
        {
            "op": "add_text",
            "track_id": "T1",
            "clip_id": "cap_title",
            "text": "My First Video",
            "start_frame": 6,
            "duration_frames": 78,
            "style_id": "caption.lower_third",
            "lang": "en",
        },
    ]
    dry = t_timeline.timeline_patch_impl(
        s_ws, trust, PatchIn(project_id=demo["project_id"], base_revision=rev, ops=ops, request_id="p02-first-edit", dry_run=True),
    )
    assert dry["ok"] is True
    committed = t_timeline.timeline_patch_impl(
        s_ws, trust, PatchIn(project_id=demo["project_id"], base_revision=rev, ops=ops, request_id="p02-first-edit", dry_run=False),
    )
    assert committed["ok"] is True and int(committed["revision"]) == rev + 1


def test_doctor_backward_compat_and_json_mode(tmp_path: Path, monkeypatch) -> None:
    _, ws = _isolated_env(tmp_path, monkeypatch)
    ws.mkdir(parents=True, exist_ok=True)
    runner = CliRunner()

    plain = runner.invoke(cli_mod.main, ["doctor"])
    assert plain.exit_code == 0, plain.output
    assert "doctor: GREEN" in plain.output
    assert "ffmpeg:" in plain.output
    assert "ffprobe:" in plain.output

    as_json = runner.invoke(cli_mod.main, ["doctor", "--json"])
    assert as_json.exit_code == 0, as_json.output
    payload = json.loads(as_json.output)
    assert payload["ok"] is True
    assert payload["overall_status"] in ("GREEN", "DEGRADED")

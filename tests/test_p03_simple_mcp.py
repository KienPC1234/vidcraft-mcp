"""Phase P03 tests: Simple MCP Mode, session lifecycle, mode selection, setup integration, and 15 workflow evals."""
from __future__ import annotations

import ast
import asyncio
import json
import os
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
import pytest
from click.testing import CliRunner
from fastmcp import Client
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image

import vidcraft
from vidcraft.cli import main as cli_main
from vidcraft.codevideo.trust import TrustStore
from vidcraft.config import mcp_clients, setup as _setup
from vidcraft.domain.errors import DomainError
from vidcraft.mcp.contracts import PatchIn
from vidcraft.mcp.mode import SIMPLE_TOOL_NAMES, resolve_mcp_mode
from vidcraft.mcp.server import create_server
from vidcraft.mcp.session import SessionManager
from vidcraft.mcp.simple_tools import SimpleToolsService
from vidcraft.mcp.tools.timeline import timeline_patch_impl
from vidcraft.media import probe as _probe
from vidcraft.settings import Settings


def _make_clip(path: Path, rgb: tuple[int, int, int] = (40, 120, 210), size: tuple[int, int] = (320, 180)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, rgb).save(path)
    return path


def _make_video_mp4(settings: Settings, dest: Path, *, duration_sec: float = 1.5, source: str = "testsrc2") -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        settings.ffmpeg_bin,
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"{source}=s=320x180:r=30:d={duration_sec}",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=440:sample_rate=48000:duration={duration_sec}",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-preset",
        "ultrafast",
        "-c:a",
        "aac",
        str(dest),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=30)
    assert proc.returncode == 0, proc.stderr
    return dest


def _make_wav(dest: Path, *, duration_sec: float = 1.5, sr: int = 48000) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    n = int(round(duration_sec * sr))
    t = np.arange(n, dtype=np.float64) / sr
    tone = 0.25 * np.sin(2.0 * np.pi * 440.0 * t)
    pcm = np.clip(np.round(tone * 32767.0), -32768, 32767).astype(np.int16)
    stereo = np.column_stack([pcm, pcm]).reshape(-1)
    with wave.open(str(dest), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(stereo.tobytes())
    return dest


def _extract_payload(res) -> dict:
    sc = getattr(res, "structured_content", None) or getattr(res, "structuredContent", None)
    if isinstance(sc, dict):
        return sc
    for item in getattr(res, "content", None) or []:
        text = getattr(item, "text", None)
        if text:
            return json.loads(text)
    raise AssertionError(f"Unparseable MCP response: {res!r}")


# ---------- TD-01 & Mode Selection ----------


def test_p03_td01_app_layer_decoupled_from_mcp() -> None:
    app_dir = Path(vidcraft.__file__).resolve().parent / "app"
    for py_file in sorted(app_dir.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("vidcraft.mcp"), (py_file, alias.name)
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert not mod.startswith("vidcraft.mcp"), (py_file, mod)


def test_p03_mode_selection_validation_and_server_surface() -> None:
    assert resolve_mcp_mode(None, {}) == "full"
    assert resolve_mcp_mode(None, {"VIDCRAFT_MCP_MODE": ""}) == "full"
    assert resolve_mcp_mode(None, {"VIDCRAFT_MCP_MODE": "simple"}) == "simple"
    assert resolve_mcp_mode("SIMPLE", {"VIDCRAFT_MCP_MODE": "full"}) == "simple"

    with pytest.raises(DomainError) as exc_info:
        resolve_mcp_mode("turbo", {})
    assert exc_info.value.payload["code"] == "SCHEMA"

    # CLI rejects invalid mode without silent fallback.
    runner = CliRunner()
    res = runner.invoke(cli_main, ["mcp", "--mode", "badmode"])
    assert res.exit_code == 2
    assert "Invalid MCP mode" in res.output

    # Simple server exposes only the 10 curated tools; Full preserves 42.
    async def _inspect() -> tuple[list[str], list[str], int]:
        full_srv = create_server("full")
        simple_srv = create_server("simple")
        async with Client(full_srv) as c_full:
            full_tools = [t.name for t in await c_full.list_tools()]
        async with Client(simple_srv) as c_simple:
            raw_tools = await c_simple.list_tools()
            simple_tools = [t.name for t in raw_tools]
            serialized = json.dumps(
                [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in raw_tools],
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        return full_tools, simple_tools, len(serialized)

    full_names, simple_names, simple_bytes = asyncio.run(_inspect())
    assert len(full_names) == 42
    assert tuple(simple_names) == SIMPLE_TOOL_NAMES
    assert "timeline_patch" not in simple_names
    assert simple_bytes <= 20 * 1024


# ---------- Session Management, Isolation, Expiration & Restart ----------


def test_p03_session_isolation_expiration_restart_and_conflicts(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    s = Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))
    trust = TrustStore(tmp_path / "trust.json")
    now = [1000.0]
    mgr = SessionManager(session_ttl_sec=60.0, proposal_ttl_sec=30.0, clock=lambda: now[0])
    svc = SimpleToolsService(get_settings=lambda: s, get_trust_store=lambda: trust, session_manager=mgr)

    png_a = _make_clip(tmp_path / "a.png", (200, 50, 50))
    png_b = _make_clip(tmp_path / "b.png", (50, 200, 50))

    # Create two isolated projects.
    p1_res = svc.video_project(action="create", name="ProjOne", media_paths=[str(png_a)])
    p2_res = svc.video_project(action="create", name="ProjTwo", media_paths=[str(png_b)])
    assert p1_res["ok"] and p2_res["ok"]
    sid1, pid1 = p1_res["session_id"], p1_res["project_id"]
    sid2, pid2 = p2_res["session_id"], p2_res["project_id"]
    aid1 = p1_res["data"]["ingested"][0]["asset_id"]
    assert pid1 != pid2 and sid1 != sid2

    # Second session opens the SAME project pid1 cleanly.
    open_s1b = svc.video_project(action="open", project_id=pid1)
    assert open_s1b["ok"]
    sid1b = open_s1b["session_id"]

    # Session 1a proposes and applies an edit -> revision becomes 2.
    prop = svc.video_edit(session_id=sid1, mode="propose", edits=[{"type": "append", "asset_id": aid1, "duration_sec": 2.0}])
    assert prop["ok"], prop
    pid_prop = prop["data"]["proposal_id"]

    # Re-proposing or applying works; first test applying on sid1.
    app = svc.video_edit(session_id=sid1, mode="apply", proposal_id=pid_prop, request_id="req-s1-1")
    assert app["ok"] and app["revision"] == 2

    # Idempotent replay on same proposal_id + request_id does not bump revision.
    replay = svc.video_edit(session_id=sid1, mode="apply", proposal_id=pid_prop, request_id="req-s1-1")
    assert replay["ok"] and replay["revision"] == 2 and replay["data"].get("idempotent_replay") is True

    # Reusing same proposal_id with a different request_id returns IDEMPOTENCY_CONFLICT.
    dup_diff = svc.video_edit(session_id=sid1, mode="apply", proposal_id=pid_prop, request_id="req-s1-other")
    assert not dup_diff["ok"] and dup_diff["error"]["code"] == "IDEMPOTENCY_CONFLICT"

    # Stale session sid1b still holds last_revision=1 and tries to edit -> CONFLICT!
    stale_apply = svc.video_edit(
        session_id=sid1b,
        mode="apply",
        edits=[{"type": "add_title", "text": "Stale", "duration_sec": 1.0}],
    )
    assert not stale_apply["ok"] and stale_apply["error"]["code"] == "CONFLICT"

    # Reopen / sync sid1b, apply an edit on pid1 (rev 3) owned by sid1b.
    open_s1b_rev2 = svc.video_project(action="open", project_id=pid1)
    sid1b_fresh = open_s1b_rev2["session_id"]
    app2 = svc.video_edit(
        session_id=sid1b_fresh,
        mode="apply",
        edits=[{"type": "add_title", "text": "Session B Edit", "duration_sec": 1.5}],
    )
    assert app2["ok"] and app2["revision"] == 3

    # Refresh sid1 to rev 3? Wait: if sid1 is still at rev 2, undo detects external mutation -> CONFLICT!
    undo_stale = svc.video_history(session_id=sid1, action="undo")
    assert not undo_stale["ok"] and undo_stale["error"]["code"] == "CONFLICT"
    # Even if sid1 reopens at rev 3 (owned by sid1b_fresh), cross-session undo refuses automatic revert!
    sid1_sync = svc.video_project(action="open", project_id=pid1)["session_id"]
    undo_cross = svc.video_history(session_id=sid1_sync, action="undo")
    assert not undo_cross["ok"] and undo_cross["error"]["code"] == "CONFLICT"
    # Session sid1b_fresh owns rev 3, so its undo succeeds cleanly (monotonic -> rev 4).
    undo_own = svc.video_history(session_id=sid1b_fresh, action="undo")
    assert undo_own["ok"] and undo_own["revision"] == 4

    # External mutation outside Simple Mode -> detected cleanly as CONFLICT.
    ext_patch = timeline_patch_impl(
        s,
        trust,
        PatchIn(
            project_id=pid1,
            base_revision=4,
            request_id="ext-1",
            ops=[{"op": "add_marker", "frame": 10, "label": "external"}],
        ),
    )
    assert ext_patch["ok"] and ext_patch["revision"] == 5
    ext_conflict = svc.video_edit(
        session_id=sid1b_fresh,
        mode="propose",
        edits=[{"type": "add_title", "text": "After Ext", "duration_sec": 1.0}],
    )
    assert not ext_conflict["ok"] and ext_conflict["error"]["code"] == "CONFLICT"

    # Session expiration (clock advances past TTL).
    now[0] += 120.0
    expired = svc.video_status(session_id=sid2)
    assert not expired["ok"] and expired["error"]["code"] == "NOT_FOUND"
    assert "expired" in expired["error"]["message"].lower()

    # Server restart loses volatile sessions, never loses disk project data -> reopen succeeds.
    mgr.clear_all()
    after_restart = svc.video_status(session_id=sid1b_fresh)
    assert not after_restart["ok"] and after_restart["error"]["code"] == "NOT_FOUND"
    reopened = svc.video_project(action="open", project_id=pid1)
    assert reopened["ok"] and reopened["revision"] == 5


# ---------- 15-Scenario Deterministic Contract/Workflow Evaluation ----------


def test_p03_15_creator_workflow_evaluations(tmp_path: Path) -> None:
    ws = tmp_path / "eval_ws"
    ws.mkdir(parents=True, exist_ok=True)
    s = Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))
    trust = TrustStore(tmp_path / "trust.json")
    mgr = SessionManager()
    svc = SimpleToolsService(get_settings=lambda: s, get_trust_store=lambda: trust, session_manager=mgr)

    clip_a = _make_video_mp4(s, tmp_path / "clip_a.mp4", duration_sec=2.0, source="testsrc2")
    clip_b = _make_video_mp4(s, tmp_path / "clip_b.mp4", duration_sec=2.0, source="smptebars")
    wav_music = _make_wav(tmp_path / "music.wav", duration_sec=3.0)
    bad_mp4 = tmp_path / "corrupt.mp4"
    bad_mp4.write_bytes(b"NOT_A_VALID_MP4_CONTAINER")

    results: list[dict] = []

    # 1. Create empty project
    r1 = svc.video_project(action="create", name="EmptyProj", profile="youtube_landscape")
    assert r1["ok"] and r1["revision"] == 1
    results.append({"scenario": 1, "calls": 1, "ok": True})

    # 2. Create project with two clips (single call)
    r2 = svc.video_project(action="create", name="TwoClips", profile="youtube_landscape", media_paths=[str(clip_a), str(clip_b)])
    assert r2["ok"] and len(r2["data"]["ingested"]) == 2
    sid = r2["session_id"]
    aid_a = r2["data"]["ingested"][0]["asset_id"]
    aid_b = r2["data"]["ingested"][1]["asset_id"]
    results.append({"scenario": 2, "calls": 1, "ok": True})

    # 3. Merge clips (propose + apply with sequential batch & $0/$1 transition in scenario 5, let's merge clean)
    r3_prop = svc.video_edit(
        session_id=sid,
        mode="propose",
        edits=[
            {"type": "append", "asset_id": aid_a, "duration_sec": 1.5, "clip_id": "v_left"},
            {"type": "append", "asset_id": aid_b, "duration_sec": 1.5, "clip_id": "v_right"},
        ],
    )
    assert r3_prop["ok"] and r3_prop["data"]["created_clip_ids"] == ["v_left", "v_right"]
    r3_app = svc.video_edit(session_id=sid, mode="apply", proposal_id=r3_prop["data"]["proposal_id"])
    assert r3_app["ok"] and r3_app["revision"] == 2
    results.append({"scenario": 3, "calls": 2, "ok": True})

    # 4. Trim clip beginning/duration (fractional precision without float drift)
    r4 = svc.video_edit(
        session_id=sid,
        mode="apply",
        edits=[{"type": "trim", "clip_id": "v_right", "duration_sec": 1.2}],
    )
    assert r4["ok"] and r4["revision"] == 3
    results.append({"scenario": 4, "calls": 1, "ok": True})

    # 5. Add transition between adjacent clips
    r5 = svc.video_edit(
        session_id=sid,
        mode="apply",
        edits=[{"type": "transition", "left_clip_id": "v_left", "right_clip_id": "v_right", "effect": "crossfade", "duration_frames": 6}],
    )
    assert r5["ok"] and r5["revision"] == 4
    results.append({"scenario": 5, "calls": 1, "ok": True})

    # 6. Add title
    r6 = svc.video_edit(
        session_id=sid,
        mode="apply",
        edits=[{"type": "add_title", "text": "VidCraft Title", "start_sec": 0.0, "duration_sec": 1.5}],
    )
    assert r6["ok"] and r6["revision"] == 5
    results.append({"scenario": 6, "calls": 1, "ok": True})

    # 7. Add Vietnamese captions
    r7 = svc.video_caption(
        session_id=sid,
        action="add",
        cues=[{"text": "Xin chào Việt Nam — thử dấu tiếng Việt", "start_sec": 0.2, "end_sec": 1.8, "lang": "vi"}],
        lang="vi",
    )
    assert r7["ok"] and r7["revision"] == 6
    cap_id = r7["data"]["created_clip_ids"][0]
    results.append({"scenario": 7, "calls": 1, "ok": True})

    # 8. Change caption text preserving clip_id
    r8 = svc.video_caption(session_id=sid, action="update", clip_id=cap_id, text="Chào mừng đến với VidCraft", lang="vi")
    assert r8["ok"] and r8["revision"] == 7
    listed = svc.video_caption(session_id=sid, action="list")
    assert any(c["clip_id"] == cap_id and "Chào mừng" in c["text"] for c in listed["data"]["captions"])
    results.append({"scenario": 8, "calls": 1, "ok": True})

    # 9. Adjust audio volume (ingest wav -> append on audio -> gain)
    ing_wav = svc.video_media(session_id=sid, action="ingest", paths=[str(wav_music)])
    assert ing_wav["ok"]
    aid_wav = ing_wav["data"]["ingested"][0]["asset_id"]
    r9 = svc.video_edit(
        session_id=sid,
        mode="apply",
        edits=[
            {"type": "append", "asset_id": aid_wav, "track": "audio", "duration_sec": 2.0, "clip_id": "a_bed"},
            {"type": "audio_gain", "clip_id": "$prev", "gain_db": -12.0},
        ],
    )
    assert r9["ok"] and r9["revision"] == 8
    results.append({"scenario": 9, "calls": 2, "ok": True})

    # 10. Frame preview
    r10 = svc.video_preview(session_id=sid, kind="frame", timestamp_sec=0.5, quality="standard")
    assert r10["ok"] and Path(r10["data"]["path"]).is_file()
    results.append({"scenario": 10, "calls": 1, "ok": True})

    # 11. Video preview (waits cleanly for render completion)
    r11 = svc.video_preview(session_id=sid, kind="video", wait_ms=25000)
    assert r11["ok"] and r11["data"]["status"] == "completed"
    assert Path(r11["data"]["path"]).is_file()
    results.append({"scenario": 11, "calls": 1, "ok": True})

    # 12. Undo last edit and verify restoration
    r12 = svc.video_history(session_id=sid, action="undo")
    assert r12["ok"] and r12["revision"] == 9
    assert r12["data"]["restored_from"] == 7
    results.append({"scenario": 12, "calls": 1, "ok": True})

    # 13. Export MP4 + verify with ffprobe
    r13 = svc.video_export(session_id=sid, format="mp4", strict_qa=False, wait_ms=25000)
    assert r13["ok"] and r13["data"]["status"] == "completed" and r13["data"].get("post_export_ok") is True
    export_mp4 = Path(r13["data"]["path"])
    assert export_mp4.is_file()
    probed = _probe.probe(s, export_mp4)
    assert float(probed.get("duration") or 0) > 1.0
    results.append({"scenario": 13, "calls": 1, "ok": True})

    # 14. Recover from invalid media ingest (P00.1 validation preserved)
    r14 = svc.video_media(session_id=sid, action="ingest", paths=[str(bad_mp4)])
    assert not r14["ok"] and r14["error"]["code"] in {"MEDIA", "SCHEMA"}
    results.append({"scenario": 14, "calls": 1, "ok": True})

    # 15. Recover from stale revision conflict
    r15_stale = svc.video_edit(session_id=sid, mode="propose", base_revision=1, edits=[{"type": "add_title", "text": "Old"}])
    assert not r15_stale["ok"] and r15_stale["error"]["code"] == "CONFLICT"
    assert r15_stale["error"]["details"]["current_revision"] == 9
    r15_ok = svc.video_edit(session_id=sid, mode="propose", base_revision=9, edits=[{"type": "add_title", "text": "Recovered"}])
    assert r15_ok["ok"]
    results.append({"scenario": 15, "calls": 2, "ok": True})

    assert len(results) == 15 and all(r["ok"] for r in results)


def test_p03_compiler_ops_rational_timing_and_captions(tmp_path: Path) -> None:
    ws = tmp_path / "ops_ws"
    ws.mkdir(parents=True, exist_ok=True)
    s = Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))
    trust = TrustStore(tmp_path / "trust.json")
    mgr = SessionManager()
    svc = SimpleToolsService(get_settings=lambda: s, get_trust_store=lambda: trust, session_manager=mgr)

    clip_a = _make_video_mp4(s, tmp_path / "a.mp4", duration_sec=2.0, source="testsrc2")
    clip_b = _make_video_mp4(s, tmp_path / "b.mp4", duration_sec=2.0, source="smptebars")
    srt = tmp_path / "vi.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,500\nXin chào từ SRT\n", encoding="utf-8")

    prj = svc.video_project(action="create", name="OpsTest", profile="youtube_landscape", media_paths=[str(clip_a), str(clip_b)])
    assert prj["ok"]
    sid = prj["session_id"]
    a1, a2 = [x["asset_id"] for x in prj["data"]["ingested"]]

    # Ambiguous seconds + frames rejected cleanly.
    ambig = svc.video_edit(
        session_id=sid,
        mode="propose",
        edits=[{"type": "append", "asset_id": a1, "duration_sec": 1.0, "duration_frames": 30}],
    )
    assert not ambig["ok"] and ambig["error"]["code"] == "SCHEMA"

    # Append, insert, motion, speed, split, reorder, remove, remove_silence, import_srt, export_srt, analyze.
    add_res = svc.video_edit(
        session_id=sid,
        mode="apply",
        edits=[
            {"type": "append", "asset_id": a1, "duration_sec": 1.5, "clip_id": "v1"},
            {"type": "append", "asset_id": a2, "duration_sec": 1.5, "clip_id": "v2"},
            {"type": "motion", "clip_id": "v1", "property": "brightness", "start_value": 0.0, "end_value": 0.05},
            {"type": "speed", "clip_id": "v2", "rate": 1.25},
        ],
    )
    assert add_res["ok"]

    reord = svc.video_edit(
        session_id=sid,
        mode="apply",
        edits=[{"type": "reorder", "track_id": "V1", "clip_ids": ["v2", "v1"]}],
    )
    assert reord["ok"]

    spl = svc.video_edit(session_id=sid, mode="apply", edits=[{"type": "split", "clip_id": "v2", "at_sec": 0.5}])
    assert spl["ok"]

    rs = svc.video_edit(session_id=sid, mode="apply", edits=[{"type": "remove_silence", "clip_id": "v1", "ranges_sec": [[0.1, 0.4]]}])
    assert rs["ok"]

    imp = svc.video_caption(session_id=sid, action="import_srt", srt_path=str(srt), lang="vi")
    assert imp["ok"]
    exp_srt = svc.video_caption(session_id=sid, action="export_srt")
    assert exp_srt["ok"] and "Xin chào từ SRT" in Path(exp_srt["data"]["path"]).read_text(encoding="utf-8")

    caps = svc.video_analyze(session_id=sid, action="capabilities")
    assert caps["ok"]
    scan = svc.video_analyze(session_id=sid, action="scan", asset_id=a1, kinds=["silence"])
    assert scan["ok"]


# ---------- Setup Integration + Real MCP Stdio Tests ----------


def test_p03_setup_integration_all_clients_and_preserve_mode(tmp_path: Path, monkeypatch) -> None:
    import copy

    original_inspect = _setup.diagnostics.inspect_environment
    probe_cache: dict[tuple, dict] = {}

    def cached_inspect(settings, **kwargs):
        key = (
            str(settings.data_dir), str(settings.ffmpeg_bin), str(settings.ffprobe_bin),
            tuple(settings.caption_fonts), kwargs.get("create_workspace_probe"),
            kwargs.get("platform_override"), kwargs.get("include_codevideo"),
        )
        if key not in probe_cache:
            probe_cache[key] = original_inspect(settings, **kwargs)
        return copy.deepcopy(probe_cache[key])

    monkeypatch.setattr(_setup.diagnostics, "inspect_environment", cached_inspect)
    home_dir = tmp_path / "home"
    ws_dir = tmp_path / "ws"
    home_dir.mkdir(parents=True, exist_ok=True)
    ws_dir.mkdir(parents=True, exist_ok=True)
    cfg_dir = tmp_path / "vidcraft_cfg"

    for client_name in mcp_clients.SUPPORTED_CLIENTS:
        cfg_file = tmp_path / f"{client_name}_cfg.toml" if client_name == "codex" else tmp_path / f"{client_name}_cfg.json"
        plan = _setup.plan_setup(
            Settings(data_dir=ws_dir),
            profile="basic",
            workspace=ws_dir,
            client=client_name,
            client_config_path=None if client_name == "generic" else cfg_file,
            config_dir=cfg_dir,
            home_override=home_dir,
            mcp_mode="simple",
        )
        assert plan["mcp_mode"] == "simple"
        assert plan["mcp_plan"]["server_spec"]["env"]["VIDCRAFT_MCP_MODE"] == "simple"
        if client_name != "generic":
            res = _setup.apply_setup(
                plan,
                dry_run=False,
                apply_client_config=True,
                client_config_path=cfg_file,
                config_dir=cfg_dir,
                home_override=home_dir,
            )
            assert not res["error"], res
            assert res["mcp_result"]["applied"] is True
            # Re-planning without passing mcp_mode must detect & preserve existing 'simple' choice.
            re_plan = _setup.plan_setup(
                Settings(data_dir=ws_dir),
                profile="basic",
                workspace=ws_dir,
                client=client_name,
                client_config_path=cfg_file,
                config_dir=cfg_dir,
                home_override=home_dir,
                mcp_mode=None,
            )
            assert re_plan["mcp_plan"]["existing_mcp_mode"] == "simple"
            assert re_plan["mcp_plan"]["action"] == "unchanged"


def test_p03_real_stdio_simple_mode_lifecycle_and_cancel(tmp_path: Path) -> None:
    ws = tmp_path / "stdio_ws"
    ws.mkdir(parents=True, exist_ok=True)
    src_root = str(Path(vidcraft.__file__).resolve().parents[1])
    img_a = _make_clip(tmp_path / "s1.png", (30, 140, 220))
    img_b = _make_clip(tmp_path / "s2.png", (220, 120, 40))

    env = dict(os.environ)
    env.update({
        "VIDCRAFT_WORKSPACE": str(ws),
        "VIDCRAFT_ALLOWED_ROOTS": str(tmp_path.resolve()),
        "VIDCRAFT_TRUST_FILE": str(tmp_path / "trust.json"),
        "VIDCRAFT_MCP_MODE": "simple",
        "PYTHONPATH": src_root,
    })
    params = StdioServerParameters(command=sys.executable, args=["-m", "vidcraft.mcp.server"], env=env)

    # First verify setup verify_mcp_stdio detects simple mode end-to-end.
    verify_res = mcp_clients.verify_mcp_stdio(
        sys.executable,
        ["-m", "vidcraft.mcp.server"],
        env_overrides=env,
        expected_mode="simple",
    )
    assert verify_res["ok"] is True, verify_res
    assert verify_res["detected_mode"] == "simple"
    assert verify_res["tool_count"] == 10

    async def _e2e() -> None:
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                init_res = await session.initialize()
                assert init_res.server_info.name == "vidcraft"

                tools_res = await session.list_tools()
                names = [t.name for t in tools_res.tools]
                assert tuple(names) == SIMPLE_TOOL_NAMES

                # 1. Create project + ingest 2 media files in one call
                prj = _extract_payload(await session.call_tool("video_project", {
                    "action": "create",
                    "name": "StdioSimple",
                    "profile": "youtube_landscape",
                    "media_paths": [str(img_a), str(img_b)],
                }))
                assert prj["ok"] is True, prj
                sid = prj["session_id"]
                a1 = prj["data"]["ingested"][0]["asset_id"]
                a2 = prj["data"]["ingested"][1]["asset_id"]

                # 2. Propose edits + Apply edits
                prop = _extract_payload(await session.call_tool("video_edit", {
                    "session_id": sid,
                    "mode": "propose",
                    "edits": [
                        {"type": "append", "asset_id": a1, "duration_sec": 1.0, "clip_id": "c1"},
                        {"type": "append", "asset_id": a2, "duration_sec": 1.0, "clip_id": "c2"},
                    ],
                }))
                assert prop["ok"] is True, prop
                applied = _extract_payload(await session.call_tool("video_edit", {
                    "session_id": sid,
                    "mode": "apply",
                    "proposal_id": prop["data"]["proposal_id"],
                }))
                assert applied["ok"] is True and applied["revision"] == 2

                # 3. Frame preview + read MCP image resource
                prev = _extract_payload(await session.call_tool("video_preview", {
                    "session_id": sid,
                    "kind": "frame",
                    "frame": 5,
                }))
                assert prev["ok"] is True, prev
                assert Path(prev["data"]["path"]).is_file()
                res_frame = await session.read_resource(prev["data"]["image_uri"])
                assert res_frame.contents

                # 4. Export MP4 in single call (preflight + render + verify)
                exp = _extract_payload(await session.call_tool("video_export", {
                    "session_id": sid,
                    "format": "mp4",
                    "strict_qa": False,
                    "wait_ms": 25000,
                }))
                assert exp["ok"] is True, exp
                assert exp["data"]["status"] == "completed"
                assert Path(exp["data"]["path"]).is_file()

                # 5. Live cancel on long render (wait_ms=0 to inspect cancellation)
                long_edit = _extract_payload(await session.call_tool("video_edit", {
                    "session_id": sid,
                    "mode": "apply",
                    "edits": [{"type": "append", "asset_id": a1, "duration_sec": 45.0, "clip_id": "c_long"}],
                }))
                assert long_edit["ok"] is True
                long_prev = _extract_payload(await session.call_tool("video_preview", {
                    "session_id": sid,
                    "kind": "video",
                    "resolution": "1920x1080",
                    "wait_ms": 0,
                }))
                assert long_prev["ok"] is True, long_prev
                jid = long_prev["data"]["job_id"]
                cancelled = _extract_payload(await session.call_tool("video_cancel", {
                    "session_id": sid,
                    "job_id": jid,
                }))
                assert cancelled["ok"] is True
                assert cancelled["data"]["status"] in {"cancelling", "cancelled"}

    asyncio.run(_e2e())

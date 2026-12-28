"""P03 export planning: one snapshot/preflight/token for Simple and Full MCP."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

from vidcraft.app import execution
from vidcraft.app.assets import get_assets_manifest, save_assets_manifest
from vidcraft.app.execution import inspect_project_qa, plan_export, verify_export_artifact
from vidcraft.app.projects import create_project
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import Clip, VcmRef
from vidcraft.mcp.session import SessionManager
from vidcraft.mcp.simple_tools import SimpleToolsService
from vidcraft.mcp.tools import render as render_tools
from vidcraft.mcp.tools.render import render_export_impl
from vidcraft.mcp.tools.timeline import job_get_impl
from vidcraft.render import preflight_strict
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision

W, H = 160, 90


def _settings(tmp_path: Path) -> Settings:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))


def _png(dest: Path, rgb: tuple[int, int, int] = (40, 120, 210)) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (W, H), rgb).save(dest)
    return dest


def _simple_project(tmp_path: Path):
    s = _settings(tmp_path)
    trust = TrustStore(tmp_path / "trust.json")
    mgr = SessionManager()
    svc = SimpleToolsService(
        get_settings=lambda: s, get_trust_store=lambda: trust, session_manager=mgr)
    png = _png(tmp_path / "plate.png")
    created = svc.video_project(
        action="create", name="Export Plan", profile="youtube_landscape",
        media_paths=[str(png)])
    assert created["ok"], created
    sid = created["session_id"]
    aid = created["data"]["ingested"][0]["asset_id"]
    edit = svc.video_edit(
        session_id=sid, mode="apply",
        edits=[{"type": "append", "asset_id": aid, "duration_sec": 1.0,
                "clip_id": "c1"}])
    assert edit["ok"], edit
    return s, trust, svc, sid, aid


def _count_planning(monkeypatch):
    counts = {"evaluate": 0, "token": 0, "inputs": 0, "loads": 0}
    orig_eval = preflight_strict.evaluate
    orig_token = execution.compute_review_token
    orig_inputs = execution.render_inputs
    orig_load = execution.load_project

    def eval_probe(*args, **kwargs):
        counts["evaluate"] += 1
        return orig_eval(*args, **kwargs)

    def token_probe(*args, **kwargs):
        counts["token"] += 1
        return orig_token(*args, **kwargs)

    def inputs_probe(*args, **kwargs):
        counts["inputs"] += 1
        return orig_inputs(*args, **kwargs)

    def load_probe(*args, **kwargs):
        counts["loads"] += 1
        return orig_load(*args, **kwargs)

    monkeypatch.setattr(preflight_strict, "evaluate", eval_probe)
    monkeypatch.setattr(execution, "compute_review_token", token_probe)
    monkeypatch.setattr(execution, "render_inputs", inputs_probe)
    monkeypatch.setattr(execution, "load_project", load_probe)
    return counts


def test_simple_export_plans_once_and_preserves_envelope(tmp_path: Path, monkeypatch) -> None:
    s, trust, svc, sid, _aid = _simple_project(tmp_path)
    counts = _count_planning(monkeypatch)

    res = svc.video_export(session_id=sid, format="mp4", strict_qa=False, wait_ms=60000)

    assert res["ok"], res
    assert counts == {"evaluate": 1, "token": 1, "inputs": 1, "loads": 3}
    data = res["data"]
    assert data["status"] == "completed"
    assert data["format"] == "mp4"
    assert Path(data["path"]).is_file()
    assert data["post_export_ok"] is True
    assert set(data["post_export"]) == {"ok", "blocks", "warns"}
    assert res["next_actions"] == ["video_history"]
    assert res["project_id"] == svc.sessions.get_session(sid).project_id
    assert res["session_id"] == sid
    assert "post_export" not in res
    json.dumps(res)


def test_simple_export_rejects_wrong_and_stale_review_token(tmp_path: Path, monkeypatch) -> None:
    s, trust, svc, sid, _aid = _simple_project(tmp_path)
    p = load_project(s, svc.sessions.get_session(sid).project_id)
    qa_out, qa_rev = inspect_project_qa(
        s, trust, project_id=p.project_id, revision=p.revision, strict=True)
    token = qa_out["review_token"]

    def fail_queue(*args, **kwargs):
        pytest.fail("an invalid review token reached the export queue")

    monkeypatch.setattr(render_tools, "queue_render", fail_queue)
    monkeypatch.setattr(render_tools, "queue_audio_export", fail_queue)

    wrong = svc.video_export(
        session_id=sid, strict_qa=True, review_token="not-the-token", wait_ms=0)
    assert not wrong["ok"]
    assert wrong["error"]["code"] == "CONFLICT"
    assert wrong["error"]["details"]["current_revision"] == qa_rev

    edit = svc.video_edit(
        session_id=sid, mode="apply",
        edits=[{"type": "add_title", "text": "Bump", "duration_sec": 0.5}])
    assert edit["ok"] and edit["revision"] == qa_rev + 1

    stale = svc.video_export(
        session_id=sid, strict_qa=True, review_token=token, wait_ms=0)
    assert not stale["ok"]
    assert stale["error"]["code"] == "CONFLICT"
    assert stale["error"]["details"]["current_revision"] == qa_rev + 1


def test_simple_export_enforces_license_and_trust_preflight(tmp_path: Path, monkeypatch) -> None:
    s, trust, svc, sid, aid = _simple_project(tmp_path)
    pid = svc.sessions.get_session(sid).project_id
    meta = get_assets_manifest(s, pid)
    meta[aid]["provenance"] = {
        "license_status": "REVIEW_REQUIRED", "intended_use": "commercial_ad"}
    save_assets_manifest(s, pid, meta)

    def fail_queue(*args, **kwargs):
        pytest.fail("a blocked export reached the queue")

    monkeypatch.setattr(render_tools, "queue_render", fail_queue)
    monkeypatch.setattr(render_tools, "queue_audio_export", fail_queue)

    blocked = svc.video_export(
        session_id=sid, strict_qa=False, commercial=True, wait_ms=0)
    assert not blocked["ok"]
    assert blocked["error"]["code"] == "PREFLIGHT"
    assert blocked["error"]["details"]["status"] == "review_required"
    assert any("LICENSE_NOT_APPROVED" in b for b in blocked["error"]["details"]["blocks"])

    project = load_project(s, pid)
    project.tracks[0].clips.append(Clip(
        id="untrusted", asset_id="", track_id="V1",
        vcm=VcmRef(module_id="org.example.untrusted", module_hash="sha256:" + "a" * 64),
        start_frame=0, duration_frames=10))
    save_revision(s, project)

    untrusted = svc.video_export(session_id=sid, strict_qa=False, wait_ms=0)
    assert not untrusted["ok"]
    assert untrusted["error"]["code"] == "PREFLIGHT"
    assert any("VCM_UNTRUSTED" in b for b in untrusted["error"]["details"]["blocks"])


def test_post_export_artifact_contains_paths_and_reports_qa(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    pid = create_project(s, "Artifact", "youtube_landscape").project_id
    inside = s.project_dir(pid) / "exports" / "missing.mp4"
    with pytest.raises(DomainError) as missing:
        verify_export_artifact(s, project_id=pid, artifact=str(inside))
    assert missing.value.payload["code"] == "NOT_FOUND"

    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"not a video")
    restricted = Settings(
        data_dir=s.data_dir, allowed_roots=((tmp_path / "ws").resolve(),))
    with pytest.raises(DomainError) as escaped:
        verify_export_artifact(restricted, project_id=pid, artifact=str(outside))
    assert escaped.value.payload["code"] == "POLICY"


def test_full_render_export_verifies_token_standalone(tmp_path: Path, monkeypatch) -> None:
    s, trust, svc, sid, _aid = _simple_project(tmp_path)
    pid = svc.sessions.get_session(sid).project_id
    plan_out = plan_export(s, trust, project_id=pid, strict=True)
    token = plan_out.review_token

    stale = render_export_impl(
        s, trust, pid, strict=True, revision=plan_out.revision,
        review_token="wrong-token")
    assert not stale["ok"]
    assert stale["error"]["code"] == "CONFLICT"
    assert stale["error"]["details"]["current_revision"] == plan_out.revision
    assert stale["error"]["suggestions"][0]["action"] == "qa_inspect"

    counts = _count_planning(monkeypatch)
    res = render_export_impl(
        s, trust, pid, strict=True, revision=plan_out.revision, review_token=token)
    assert res["ok"], res
    assert counts == {"evaluate": 1, "token": 1, "inputs": 1, "loads": 1}
    done = job_get_impl(s, pid, res["data"]["job_id"], wait_ms=60000)
    assert done["ok"], done
    assert done["data"]["job"]["status"] == "completed"

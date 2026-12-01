"""MCP `codevideo` tool: validate, describe, library — read-only envelope."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from vidcraft.codevideo.package import build_package, inspect_package
from vidcraft.codevideo.trust import TrustStore
from vidcraft.mcp import server
from vidcraft.render.browser_executor import BrowserExecutor
from vidcraft.settings import Settings

requires_browser = pytest.mark.skipif(
    not BrowserExecutor.probe()["configured"],
    reason="Playwright's managed Chromium is not configured",
)


def _manifest_data():
    return {
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": "org.vidcraft.tests.tool",
        "version": "0.1.0",
        "runtime": {"type": "browser-html", "entry": "src/index.html"},
        "canvas": {
            "width": 1280,
            "height": 720,
            "fps": {"num": 30, "den": 1},
            "duration_frames": 60,
        },
        "entrypoints": [
            {
                "id": "main",
                "role": "overlay",
                "entry": "src/index.html",
                "output_ports": [{"name": "rgba", "type": "video_frame"}],
            }
        ],
        "media_bindings": [],
        "dependencies": [],
        "assets": [],
        "capabilities": ["rgba-output"],
        "license": "Apache-2.0",
    }


def _write_source(root):
    (root / "src").mkdir(parents=True)
    (root / "manifest.json").write_text(
        json.dumps(_manifest_data()), encoding="utf-8")
    (root / "src" / "index.html").write_text(
        "<!doctype html><div id=stage></div>", encoding="utf-8")
    (root / "src" / "scene.js").write_text(
        "export function renderAt() {}", encoding="utf-8")
    return root


def _settings(tmp_path):
    return Settings(data_dir=tmp_path / "ws",
                    allowed_roots=(tmp_path.resolve(),))


def test_library_lists_project_modules(monkeypatch, tmp_path):
    s = _settings(tmp_path)
    project_id = "demo"
    modules = s.project_dir(project_id) / ".vidcraft" / "modules"
    _write_source(modules / "foo")
    monkeypatch.setattr("vidcraft.mcp.server.SETTINGS", s)

    result = server.codevideo(server.CodeVideoIn(action="library",
                                                 project_id=project_id))

    assert result["ok"] is True
    assert result["revision"] == 0
    entries = result["data"]["modules"]
    assert [entry["name"] for entry in entries] == ["foo"]
    assert entries[0]["kind"] == "source"
    assert len(entries[0]["sha256"]) == 64


def test_validate_package_returns_hash(monkeypatch, tmp_path):
    s = _settings(tmp_path)
    package = build_package(_write_source(tmp_path / "src_mod"),
                            tmp_path / "pack.vcm")
    monkeypatch.setattr("vidcraft.mcp.server.SETTINGS", s)

    result = server.codevideo(server.CodeVideoIn(action="validate",
                                                 path=str(package)))

    assert result["ok"] is True
    assert result["data"]["kind"] == "package"
    assert len(result["data"]["sha256"]) == 64
    assert result["warnings"] == []


def test_validate_without_path_is_schema_error(monkeypatch, tmp_path):
    monkeypatch.setattr("vidcraft.mcp.server.SETTINGS", _settings(tmp_path))

    result = server.codevideo(server.CodeVideoIn(action="validate", path=""))

    assert result["ok"] is False
    assert result["error"]["code"] == "SCHEMA"


def test_library_unknown_project_is_not_found(monkeypatch, tmp_path):
    monkeypatch.setattr("vidcraft.mcp.server.SETTINGS", _settings(tmp_path))

    result = server.codevideo(server.CodeVideoIn(action="library",
                                                 project_id="missing"))

    assert result["ok"] is False
    assert result["error"]["code"] == "NOT_FOUND"


def test_build_action_writes_plain_package(monkeypatch, tmp_path):
    s = _settings(tmp_path)
    source = _write_source(tmp_path / "plain_mod")
    monkeypatch.setattr("vidcraft.mcp.server.SETTINGS", s)

    result = server.codevideo(server.CodeVideoIn(action="build", path=str(source)))

    assert result["ok"] is True
    assert result["revision"] == 0
    assert result["data"]["name"] == "plain_mod.vcm"
    assert result["data"]["path_kind"] == "sibling"
    assert (tmp_path / "plain_mod.vcm").is_file()


@requires_browser
def test_preview_action_renders_trusted_package(monkeypatch, tmp_path):
    s = _settings(tmp_path)
    source = _write_source(tmp_path / "preview_mod")
    (source / "src" / "index.html").write_text(
        "<!doctype html><html><body style='margin:0;background:transparent'>"
        "<script>window.VidCraft={seek:async()=>{}};</script></body></html>",
        encoding="utf-8")
    package = build_package(source, tmp_path / "preview_mod.vcm")
    info = inspect_package(package)
    store = TrustStore(tmp_path / "trust.json")
    store.approve(info["sha256"], package_id=info["manifest"].id)
    monkeypatch.setattr("vidcraft.mcp.server.SETTINGS", s)
    monkeypatch.setattr("vidcraft.mcp.server.TRUST_STORE", store)

    result = server.codevideo(server.CodeVideoIn(
        action="preview", path=str(package), frame=0))

    assert result["ok"] is True
    assert result["revision"] == 0
    assert result["data"]["frame"] == 0
    assert result["data"]["entrypoint"] == "main"
    assert Path(result["data"]["path"]).is_file()


def test_trust_request_queues_but_never_approves(monkeypatch, tmp_path):
    store = TrustStore(tmp_path / "trust.json")
    monkeypatch.setattr("vidcraft.mcp.server.TRUST_STORE", store)
    sha = "a" * 64

    result = server.codevideo(server.CodeVideoIn(
        action="trust_request", hash=f"sha256:{sha}", package_id="org.example.card"))

    assert result["ok"] is True
    assert result["data"]["trust"] == {
        "status": "pending", "sha256": f"sha256:{sha}",
        "package_id": "org.example.card",
    }
    assert store.is_trusted(sha) is False

    status = server.codevideo(server.CodeVideoIn(action="trust_status"))
    assert status["ok"] is True
    assert status["data"]["version"] == 1
    assert status["data"]["records"] == []
    assert status["data"]["pending"][0]["sha256"] == f"sha256:{sha}"


def test_trust_request_requires_hash_and_package_id(monkeypatch, tmp_path):
    monkeypatch.setattr("vidcraft.mcp.server.TRUST_STORE",
                        TrustStore(tmp_path / "trust.json"))

    no_hash = server.codevideo(server.CodeVideoIn(
        action="trust_request", hash="", package_id="org.example.card"))
    assert no_hash["ok"] is False
    assert no_hash["error"]["code"] == "SCHEMA"

    no_package = server.codevideo(server.CodeVideoIn(
        action="trust_request", hash="a" * 64, package_id=""))
    assert no_package["ok"] is False
    assert no_package["error"]["code"] == "SCHEMA"


def test_no_agent_approval_action_exists():
    """Only request/status cross the MCP boundary; approval is a human CLI act."""
    for action in ("trust", "approve", "trust_approve"):
        with pytest.raises(ValidationError):
            server.CodeVideoIn(action=action)


def test_timeline_get_summary_includes_vcm_metadata(monkeypatch, tmp_path):
    """Agents must see module identity in the small summary, not only in full dumps."""
    from vidcraft.domain.models import Clip, Project, Track, VcmRef
    from vidcraft.storage.store import save_revision

    s = _settings(tmp_path)
    project = Project(project_id="demo", tracks=[Track(
        id="V2", type="overlay", clips=[Clip(
            id="c1", asset_id="", track_id="V2", start_frame=0,
            duration_frames=60,
            vcm=VcmRef(module_id="org.example.card", module_hash="sha256:abc",
                       entrypoint="card"),
        )],
    )])
    save_revision(s, project)
    monkeypatch.setattr("vidcraft.mcp.server.SETTINGS", s)

    result = server.timeline_get("demo")

    assert result["ok"] is True
    span = result["data"]["tracks"][0]["clip_list"][0]
    assert span["vcm"] == {
        "module_id": "org.example.card",
        "module_hash": "sha256:abc",
        "entrypoint": "card",
    }

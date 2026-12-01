"""Hash-only `.vcm` trust store: request -> human approval -> timeline gate."""
from __future__ import annotations

import json
import os
import stat

import pytest
from click.testing import CliRunner

from vidcraft.app.projects import create_project
from vidcraft.cli import main
from vidcraft.codevideo.package import build_package, inspect_package
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.errors import DomainError
from vidcraft.mcp import server
from vidcraft.settings import Settings

HASH = "a" * 64
OTHER = "b" * 64


def _manifest_data(module_id: str = "org.vidcraft.tests.trust") -> dict:
    return {
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": module_id,
        "version": "0.1.0",
        "runtime": {"type": "browser-html", "entry": "src/index.html"},
        "canvas": {
            "width": 640,
            "height": 360,
            "fps": {"num": 30, "den": 1},
            "duration_frames": 30,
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


def _write_source(root, module_id: str = "org.vidcraft.tests.trust"):
    (root / "src").mkdir(parents=True)
    (root / "manifest.json").write_text(
        json.dumps(_manifest_data(module_id)), encoding="utf-8")
    (root / "src" / "index.html").write_text(
        "<!doctype html><div id=stage></div>", encoding="utf-8")
    return root


def _package_hash(tmp_path, module_id: str = "org.vidcraft.tests.trust") -> str:
    """Build a real `.vcm`; its archive sha256 is the trust identity."""
    source = _write_source(tmp_path / "trust_src", module_id)
    archive = build_package(source, tmp_path / "trust.vcm")
    return inspect_package(archive)["sha256"]


def _settings(tmp_path) -> Settings:
    return Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))


def test_request_pending_then_approve_then_revoke(tmp_path):
    store = TrustStore(tmp_path / "trust.json")

    result = store.request("org.example.card", HASH)
    assert result == {
        "status": "pending",
        "sha256": f"sha256:{HASH}",
        "package_id": "org.example.card",
    }
    assert store.is_trusted(HASH) is False
    pending = store.status()["pending"]
    assert len(pending) == 1
    assert pending[0]["sha256"] == f"sha256:{HASH}"
    assert pending[0]["package_id"] == "org.example.card"
    assert pending[0]["source"] == "third_party"

    record = store.approve(HASH, level="local", signer="alice", package_id="")
    assert record["sha256"] == f"sha256:{HASH}"
    assert record["package_id"] == "org.example.card"  # inherited from pending
    assert record["level"] == "local"
    assert record["signer"] == "alice"  # label only, never verified
    assert record["approved_at"]
    assert store.status()["pending"] == []
    assert store.is_trusted(HASH) is True
    assert store.get(HASH) == record

    assert store.revoke(HASH) is True
    assert store.is_trusted(HASH) is False
    assert store.get(HASH) is None
    assert store.revoke(HASH) is False


def test_hash_prefix_and_case_normalized_invalid_rejected(tmp_path):
    store = TrustStore(tmp_path / "trust.json")
    store.request("org.example.card", f"sha256:{HASH.upper()}")
    # The pending key is canonical, but requesting never trusts.
    assert store.status()["pending"][0]["sha256"] == f"sha256:{HASH}"
    assert store.is_trusted(HASH) is False

    store.approve(f"sha256:{HASH}")
    assert store.is_trusted(HASH) is True
    assert store.is_trusted(f"sha256:{HASH.upper()}") is True

    for bad in ("", "sha256:", "sha256:abc", "c" * 63, "g" * 64, "../" + HASH):
        with pytest.raises(DomainError) as exc:
            store.request("org.example.card", bad)
        assert exc.value.payload["code"] == "SCHEMA"
        with pytest.raises(DomainError) as exc2:
            store.approve(bad)
        assert exc2.value.payload["code"] == "SCHEMA"
    # Gate-side reads are deliberately false/None instead of raising.
    assert store.is_trusted("not-a-hash") is False
    assert store.get("not-a-hash") is None


def test_level_validation_and_status_has_no_path(tmp_path):
    store = TrustStore(tmp_path / "trust.json")
    for bad in ("", "root", "verified"):
        with pytest.raises(DomainError) as exc:
            store.approve(HASH, level=bad)
        assert exc.value.payload["code"] == "SCHEMA"

    store.approve(HASH, level="bundled")
    status = store.status()
    assert status["version"] == 1
    assert set(status) == {"version", "records", "pending", "warnings"}
    assert status["records"][0]["level"] == "bundled"
    text = json.dumps(status)
    assert str(tmp_path) not in text
    assert "trust.json" not in text


def test_corrupt_store_is_empty_with_warning(tmp_path):
    path = tmp_path / "trust.json"
    path.write_text("{not json", encoding="utf-8")

    store = TrustStore(path)
    status = store.status()
    assert status["records"] == []
    assert status["pending"] == []
    assert status["warnings"]
    assert str(tmp_path) not in json.dumps(status)
    assert store.is_trusted(HASH) is False

    # A valid request heals the file without trusting anything.
    store.request("org.example.card", HASH)
    assert store.is_trusted(HASH) is False
    assert TrustStore(path).status()["pending"][0]["package_id"] == "org.example.card"


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits only")
def test_store_file_is_0600(tmp_path):
    path = tmp_path / "trust.json"
    store = TrustStore(path)
    store.approve(HASH)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_atomic_write_twice_leaves_valid_file(tmp_path):
    path = tmp_path / "trust.json"
    store = TrustStore(path)
    store.approve(HASH)
    store.approve(OTHER, level="local")

    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["version"] == 1
    assert set(data["records"]) == {f"sha256:{HASH}", f"sha256:{OTHER}"}
    assert not list(tmp_path.glob(".codevideo_trust-*.tmp"))


def test_cli_trust_status_untrust(tmp_path, monkeypatch):
    path = tmp_path / "trust.json"
    monkeypatch.setenv("VIDCRAFT_TRUST_FILE", str(path))
    runner = CliRunner()

    result = runner.invoke(main, [
        "codevideo", "trust", HASH, "--level", "local",
        "--package-id", "org.example.card", "--signer", "alice",
    ])
    assert result.exit_code == 0, result.output
    record = json.loads(result.output)
    assert record["sha256"] == f"sha256:{HASH}"
    assert record["level"] == "local"
    assert record["package_id"] == "org.example.card"

    status_result = runner.invoke(main, ["codevideo", "trust-status"])
    assert status_result.exit_code == 0, status_result.output
    status = json.loads(status_result.output)
    assert status["records"][0]["sha256"] == f"sha256:{HASH}"
    assert str(tmp_path) not in status_result.output

    removed = runner.invoke(main, ["codevideo", "untrust", HASH])
    assert removed.exit_code == 0, removed.output
    assert "removed" in removed.output

    missing = runner.invoke(main, ["codevideo", "untrust", HASH])
    assert missing.exit_code == 1


def test_mcp_trust_request_does_not_approve_and_timeline_gate(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    monkeypatch.setattr(server, "SETTINGS", settings)
    store = TrustStore(tmp_path / "trust.json")
    monkeypatch.setattr(server, "TRUST_STORE", store)
    package_hash = _package_hash(tmp_path)
    package_id = "org.vidcraft.tests.trust"

    requested = server.codevideo(server.CodeVideoIn(
        action="trust_request", hash=f"sha256:{package_hash}", package_id=package_id))
    assert requested["ok"] is True
    assert requested["data"]["trust"] == {
        "status": "pending",
        "sha256": f"sha256:{package_hash}",
        "package_id": package_id,
    }
    assert store.is_trusted(package_hash) is False

    status = server.codevideo(server.CodeVideoIn(action="trust_status"))
    assert status["ok"] is True
    assert status["data"]["pending"][0]["package_id"] == package_id
    assert status["data"]["records"] == []

    project = create_project(settings, "Trust Gate", "square_social")
    op = {
        "op": "add_vcm_clip",
        "track_id": "V1",
        "module_id": package_id,
        "module_hash": f"sha256:{package_hash}",
        "duration_frames": 30,
    }
    blocked = server.timeline_patch(server.PatchIn(
        project_id=project.project_id, base_revision=project.revision, ops=[op]))
    assert blocked["ok"] is False
    assert blocked["error"]["code"] == "VCM_UNTRUSTED"
    assert blocked["error"]["location"]["module_hash"] == f"sha256:{package_hash}"
    assert blocked["error"]["suggestions"]
    # Gate runs before apply_ops/save_revision: revision and timeline untouched.
    from vidcraft.storage.store import load_project

    assert load_project(settings, project.project_id).revision == project.revision
    assert load_project(settings, project.project_id).track("V1").clips == []

    store.approve(package_hash, package_id=package_id)
    committed = server.timeline_patch(server.PatchIn(
        project_id=project.project_id, base_revision=project.revision, ops=[op]))
    assert committed["ok"] is True, committed
    saved = load_project(settings, project.project_id)
    assert saved.revision == project.revision + 1
    assert saved.track("V1").clips[0].vcm.module_hash == f"sha256:{package_hash}"


def test_set_vcm_module_is_gated_too(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    monkeypatch.setattr(server, "SETTINGS", settings)
    store = TrustStore(tmp_path / "trust.json")
    monkeypatch.setattr(server, "TRUST_STORE", store)
    package_hash = _package_hash(tmp_path)
    project = create_project(settings, "Repoint Gate", "square_social")

    store.approve(HASH, package_id="org.example.first")
    first = {
        "op": "add_vcm_clip",
        "track_id": "V1",
        "module_id": "org.example.first",
        "module_hash": f"sha256:{HASH}",
        "duration_frames": 30,
    }
    created = server.timeline_patch(server.PatchIn(
        project_id=project.project_id, base_revision=project.revision, ops=[first]))
    assert created["ok"] is True, created
    current = server.timeline_get(project.project_id)["data"]
    clip_id = current["tracks"][0]["clip_list"][0]["id"]

    repoint = {
        "op": "set_vcm_module",
        "clip_id": clip_id,
        "module_id": "org.example.second",
        "module_hash": f"sha256:{package_hash}",
    }
    blocked = server.timeline_patch(server.PatchIn(
        project_id=project.project_id, base_revision=created["revision"], ops=[repoint]))
    assert blocked["ok"] is False
    assert blocked["error"]["code"] == "VCM_UNTRUSTED"

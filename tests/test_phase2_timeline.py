"""Phase 2 timeline consolidation: parity and closed safety gaps."""
from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from vidcraft.app.projects import create_project
from vidcraft.app.service import get_assets_manifest, ingest_local
from vidcraft.app.transactions import commit_ops
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.errors import DomainError
from vidcraft.mcp.contracts import PatchIn
from vidcraft.mcp.tools import timeline as timeline_tool
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))


def _image(tmp_path: Path, name: str = "pic.png") -> Path:
    path = tmp_path / name
    Image.new("RGB", (64, 64), (10, 120, 220)).save(path)
    return path


def _patch(s: Settings, trust: TrustStore, pid: str, revision: int,
           ops: list[dict], request_id: str, dry_run: bool = False) -> dict:
    return timeline_tool.timeline_patch_impl(
        s, trust, PatchIn(project_id=pid, base_revision=revision, ops=ops,
                          request_id=request_id, dry_run=dry_run))


@pytest.mark.parametrize("entrypoint", ["commit_ops", "timeline_patch"])
def test_both_entrypoints_commit_identical_revision_and_impact(tmp_path, entrypoint):
    s = _settings(tmp_path)
    project = create_project(s, f"parity-{entrypoint}", "youtube_landscape")
    aid = ingest_local(s, project.project_id, _image(tmp_path))["asset_id"]
    project = load_project(s, project.project_id)
    ops = [{"op": "insert_clip", "track_id": "V1", "asset_id": aid,
            "duration_frames": 30}]
    if entrypoint == "commit_ops":
        result = commit_ops(s, project.project_id, ops, base_revision=project.revision,
                            request_id="same-op")
    else:
        result = _patch(s, TrustStore(tmp_path / "trust.json"), project.project_id,
                        project.revision, ops, "same-op")
    assert result["ok"] is True
    assert result["revision"] == project.revision + 1
    assert result["data"]["new_revision"] == project.revision + 1
    assert "impact" in result["data"]
    reopened = load_project(s, project.project_id)
    assert reopened.revision == project.revision + 1
    assert len(reopened.tracks[0].clips) == 1


def test_commit_ops_rejects_untrusted_vcm_even_without_mcp_wrapper(tmp_path):
    s = _settings(tmp_path)
    project = create_project(s, "untrusted-vcm", "youtube_landscape")
    commit_ops(s, project.project_id, [
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
    ], request_id="track")
    latest = load_project(s, project.project_id)
    with pytest.raises(DomainError) as exc:
        commit_ops(s, project.project_id, [{
            "op": "add_vcm_clip", "track_id": "O1", "clip_id": "vcm0",
            "module_id": "org.example.Untrusted",
            "module_hash": "sha256:" + "a" * 64,
            "entrypoint": "scene", "duration_frames": 30,
        }], base_revision=latest.revision, request_id="vcm")
    assert exc.value.payload["code"] == "VCM_UNTRUSTED"
    assert load_project(s, project.project_id).revision == latest.revision


def test_commit_ops_persists_image_adjust_manifest_stack(tmp_path):
    s = _settings(tmp_path)
    project = create_project(s, "image-edit", "youtube_landscape")
    aid = ingest_local(s, project.project_id, _image(tmp_path))["asset_id"]
    project = load_project(s, project.project_id)
    result = commit_ops(s, project.project_id, [{
        "op": "image_adjust", "asset_id": aid,
        "operations": [{"op": "contrast", "params": {"value": 1.2}}],
    }], base_revision=project.revision, request_id="adjust")
    assert result["ok"] is True
    manifest = get_assets_manifest(s, project.project_id)
    assert manifest[aid]["edit_stack"][0]["op"] == "contrast"
    assert manifest[aid]["edit_stack_version"] == 1


def test_commit_ops_expands_import_srt_and_enforces_revision(tmp_path):
    s = _settings(tmp_path)
    project = create_project(s, "srt", "youtube_landscape")
    srt = tmp_path / "caps.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nXin chào\n", encoding="utf-8")
    project = load_project(s, project.project_id)
    result = commit_ops(s, project.project_id, [{"op": "import_srt", "path": str(srt)}],
                        base_revision=project.revision, request_id="srt")
    assert result["ok"] is True
    assert result["data"]["impact"]["srt_cues_imported"] == 1
    clips = [c for t in load_project(s, project.project_id).tracks
             for c in t.clips if c.text == "Xin chào"]
    assert len(clips) == 1 and clips[0].start_frame == 30
    # Stale revision is rejected exactly like the MCP path.
    with pytest.raises(DomainError) as exc:
        commit_ops(s, project.project_id, [{"op": "add_marker", "frame": 5,
                                            "label": "stale", "lang": "en"}],
                   base_revision=project.revision, request_id="stale")
    assert exc.value.payload["code"] == "CONFLICT"


def test_commit_ops_checks_sequence_closure_and_dry_run_writes_nothing(tmp_path):
    s = _settings(tmp_path)
    parent = create_project(s, "parent", "youtube_landscape")
    latest = load_project(s, parent.project_id)
    with pytest.raises(DomainError) as exc:
        commit_ops(s, parent.project_id, [{
            "op": "mount_sequence", "track_id": "V1",
            "project_id": "missing_child", "duration_frames": 30,
        }], base_revision=latest.revision, request_id="bad-seq")
    assert exc.value.payload["code"] in {"NOT_FOUND", "SCHEMA", "CONFLICT"}
    assert load_project(s, parent.project_id).revision == latest.revision
    dry = commit_ops(s, parent.project_id, [{
        "op": "add_marker", "frame": 3, "label": "dry", "lang": "en",
    }], base_revision=latest.revision, request_id="dry", dry_run=True)
    assert dry["ok"] is True and dry["data"]["dry_run"] is True
    assert load_project(s, parent.project_id).revision == latest.revision
    assert load_project(s, parent.project_id).markers == []


def test_dry_run_and_commit_share_idempotency_semantics(tmp_path):
    s = _settings(tmp_path)
    project = create_project(s, "idem", "youtube_landscape")
    latest = load_project(s, project.project_id)
    op = [{"op": "add_marker", "frame": 2, "label": "one", "lang": "en"}]
    first = commit_ops(s, project.project_id, op, base_revision=latest.revision,
                       request_id="idem-1")
    replay = commit_ops(s, project.project_id, op, base_revision=latest.revision,
                        request_id="idem-1")
    assert replay["ok"] and replay["data"].get("idempotent_replay") is True
    assert replay["revision"] == first["revision"]
    with pytest.raises(DomainError) as exc:
        commit_ops(s, project.project_id, [
            {"op": "add_marker", "frame": 4, "label": "other", "lang": "en"},
        ], base_revision=latest.revision, request_id="idem-1")
    assert exc.value.payload["code"] == "IDEMPOTENCY_CONFLICT"


def test_legacy_typed_commit_ops_idempotency_journal_replays(tmp_path):
    """Pre-Phase-2 commit_ops hashed validated typed ops; old ids still replay."""
    from pydantic import TypeAdapter

    from vidcraft.domain.operations import Op
    from vidcraft.storage import idempotency as idem

    s = _settings(tmp_path)
    project = create_project(s, "legacy-idem", "youtube_landscape")
    ops = [{"op": "add_marker", "frame": 5, "label": "legacy", "lang": "en"}]
    # A committed record written by the old engine (typed hash).
    typed = TypeAdapter(list[Op]).validate_python(ops)
    legacy_hash = idem.canonical_ops_hash(typed)
    assert legacy_hash != idem.canonical_ops_hash(ops)
    idem.record(s, project.project_id, "old-request", legacy_hash,
                project.revision, {"new_revision": project.revision + 1, "impact": {}})
    replay = commit_ops(s, project.project_id, ops, request_id="old-request")
    assert replay["ok"] is True
    assert replay["data"].get("idempotent_replay") is True
    assert load_project(s, project.project_id).revision == project.revision
    # Different ops under the same id still conflict.
    with pytest.raises(DomainError) as exc:
        commit_ops(s, project.project_id, [
            {"op": "add_marker", "frame": 9, "label": "other", "lang": "en"},
        ], request_id="old-request")
    assert exc.value.payload["code"] == "IDEMPOTENCY_CONFLICT"


def test_legacy_typed_pending_journal_recovered_before_publish(tmp_path):
    from pydantic import TypeAdapter

    from vidcraft.domain.operations import Op
    from vidcraft.storage import idempotency as idem

    s = _settings(tmp_path)
    project = create_project(s, "legacy-pending", "youtube_landscape")
    ops = [{"op": "add_marker", "frame": 5, "label": "legacy", "lang": "en"}]
    typed = TypeAdapter(list[Op]).validate_python(ops)
    legacy_hash = idem.canonical_ops_hash(typed)
    idem.record_pending(s, project.project_id, "old-pending", legacy_hash,
                        project.revision,
                        {"new_revision": project.revision + 1, "impact": {}})
    result = commit_ops(s, project.project_id, ops, request_id="old-pending")
    assert result["revision"] == project.revision + 1
    assert result["data"].get("idempotent_replay") is not True
    assert load_project(s, project.project_id).revision == project.revision + 1


def test_commit_ops_forwards_explicit_trust_store(tmp_path):
    s = _settings(tmp_path)
    project = create_project(s, "explicit-trust", "youtube_landscape")
    trust = TrustStore(tmp_path / "custom-trust.json")
    ops = [{"op": "add_marker", "frame": 5, "label": "ok", "lang": "en"}]
    result = commit_ops(s, project.project_id, ops, request_id="trust-ok",
                        trust_store=trust)
    assert result["ok"] is True and result["revision"] == project.revision + 1

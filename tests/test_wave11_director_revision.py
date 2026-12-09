"""QA-backed Director proposals reuse the actual optimistic timeline patch."""
from __future__ import annotations

from vidcraft.app.projects import create_project
from vidcraft.codevideo.trust import TrustStore
from vidcraft.mcp.contracts import DirectorIn, PatchIn
from vidcraft.mcp.tools.director import director_impl
from vidcraft.mcp.tools.timeline import timeline_patch_impl
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project


def test_director_revision_plan_uses_real_dry_run_and_can_be_applied(tmp_path):
    settings = Settings(data_dir=tmp_path / "workspace")
    settings.data_dir.mkdir()
    project = create_project(settings, "Director revision")
    store = TrustStore(tmp_path / "trust.json")
    proposal = DirectorIn(
        action="revision_plan", project_id=project.project_id, base_revision=project.revision,
        request_id="caption-edit", ops=[
            {"op": "add_text", "clip_id": "opening_caption", "track_id": "T1", "start_frame": 0,
             "duration_frames": 24, "lang": "vi", "text": "Mở đầu"},
        ],
    )
    planned = director_impl(settings, proposal, trust_store=store)
    assert planned["ok"], planned
    data = planned["data"]
    assert data["base_revision"] == project.revision
    assert data["would_be_revision"] == project.revision + 1
    assert data["creative_review"] == "pending"
    assert {finding["revision"] for finding in data["base_findings"]} <= {project.revision}
    assert {finding["revision"] for finding in data["introduced_findings"]} <= {
        data["would_be_revision"],
    }
    assert {finding["revision"] for finding in data["technical_findings"]} <= {
        project.revision,
        data["would_be_revision"],
    }
    assert "opening_caption" in data["impact"]["touched"]
    assert load_project(settings, project.project_id).revision == project.revision

    patch = PatchIn.model_validate(data["proposed_patch"])
    committed = timeline_patch_impl(settings, store, patch)
    assert committed["ok"], committed
    assert committed["revision"] == project.revision + 1
    assert timeline_patch_impl(settings, store, patch)["data"]["idempotent_replay"] is True
    conflict = director_impl(settings, proposal, trust_store=store)
    assert conflict["error"]["code"] == "CONFLICT"


def test_director_revision_plan_refuses_invalid_ops_and_unknown_hashes(tmp_path):
    settings = Settings(data_dir=tmp_path / "workspace")
    settings.data_dir.mkdir()
    project = create_project(settings, "Director validation")
    store = TrustStore(tmp_path / "trust.json")
    params = {"action": "revision_plan", "project_id": project.project_id,
              "base_revision": project.revision, "request_id": "captions"}
    invalid = director_impl(settings, DirectorIn(
        **params, ops=[{"op": "does_not_exist"}],
    ), trust_store=store)
    assert invalid["error"]["code"] == "SCHEMA"
    untrusted = director_impl(settings, DirectorIn(
        **params, ops=[{"op": "add_vcm_clip", "track_id": "V1", "module_id": "tests.vcm",
                        "module_hash": "a" * 64, "duration_frames": 24}],
    ), trust_store=store)
    assert untrusted["error"]["code"] == "VCM_UNTRUSTED"
    assert load_project(settings, project.project_id).revision == project.revision


def test_director_snapshots_imported_captions_and_assigns_stable_ids(tmp_path):
    settings = Settings(data_dir=tmp_path / "workspace", allowed_roots=(tmp_path,))
    settings.data_dir.mkdir()
    project = create_project(settings, "Director captions")
    store = TrustStore(tmp_path / "trust.json")
    srt = tmp_path / "captions.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nOriginal\n", encoding="utf-8")
    request = DirectorIn(
        action="revision_plan", project_id=project.project_id, base_revision=project.revision,
        request_id="srt-revision", ops=[{"op": "import_srt", "path": str(srt)}],
    )
    planned = director_impl(settings, request, trust_store=store)
    assert planned["ok"], planned
    patch = planned["data"]["proposed_patch"]
    assert patch["ops"][0]["text"] == "Original"
    assert "path" not in patch["ops"][0]
    assert director_impl(settings, request, trust_store=store)["data"]["proposed_patch"] == patch

    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nReplacement\n", encoding="utf-8")
    committed = timeline_patch_impl(settings, store, PatchIn.model_validate(patch))
    assert committed["ok"], committed
    assert committed["data"]["impact"]["touched"] == planned["data"]["impact"]["touched"]
    reloaded = load_project(settings, project.project_id)
    assert reloaded.track("T1").clips[0].text == "Original"
    used = director_impl(settings, request.model_copy(update={"base_revision": reloaded.revision}),
                         trust_store=store)
    assert used["error"]["code"] == "IDEMPOTENCY_CONFLICT"


def test_director_refuses_shot_referencing_missing_ingest(tmp_path):
    settings = Settings(data_dir=tmp_path / "workspace")
    settings.data_dir.mkdir()
    project = create_project(settings, "Director assets")
    denied = director_impl(settings, DirectorIn(
        action="revision_plan", project_id=project.project_id, base_revision=project.revision,
        request_id="missing-asset", ops=[
            {"op": "insert_clip", "asset_id": "unknown", "track_id": "V1", "duration_frames": 24},
        ],
    ))
    assert denied["error"]["code"] == "NOT_FOUND"

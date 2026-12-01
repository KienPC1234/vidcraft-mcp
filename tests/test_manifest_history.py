"""Timeline revert restores the revision-pinned asset manifest too.

image_adjust edit stacks (and transcript flags) live in the manifest, which
mutates outside timeline revisions. Without a manifest snapshot, adjust-then-
revert leaves a skewed project: old timeline, new stacks. These tests pin
that contract: revert restores both, and pre-feature revisions degrade
honestly (manifest kept + flag) instead of mixing eras silently.
"""
from __future__ import annotations

from PIL import Image

from vidcraft.app.assets import get_assets_manifest
from vidcraft.app.service import apply_asset_edits, ingest_local
from vidcraft.settings import Settings
from vidcraft.storage.store import (
    assets_snapshot_path,
    load_project,
    revert_project,
    save_revision,
)
from vidcraft.timeline.transaction import apply_ops


def _project_with_image(s, tmp_path, name="mhist"):
    from vidcraft.app.projects import create_project

    p = create_project(s, name, "square_social")
    img = tmp_path / "pic.png"
    Image.new("RGB", (64, 64), (10, 200, 90)).save(img)
    aid = ingest_local(s, p.project_id, img)["asset_id"]
    p = load_project(s, p.project_id)
    nxt, _ = apply_ops(p, [{"op": "insert_clip", "track_id": "V1",
                            "asset_id": aid, "duration_frames": 30}])
    nxt.revision = p.revision + 1
    save_revision(s, nxt)
    return load_project(s, p.project_id), aid


def test_revert_restores_manifest_edit_stack(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p, aid = _project_with_image(s, tmp_path)
    assert p.revision == 2
    assert get_assets_manifest(s, p.project_id)[aid].get("edit_stack", []) == []

    nxt, impact = apply_ops(p, [{"op": "image_adjust", "asset_id": aid,
                                 "operations": [{"op": "exposure",
                                                 "params": {"ev": 1.0}}]}])
    assert impact["asset_edits"], "image_adjust must stage manifest edits"
    apply_asset_edits(s, p.project_id, impact["asset_edits"])
    nxt.revision = p.revision + 1
    save_revision(s, nxt)
    assert len(get_assets_manifest(s, p.project_id)[aid]["edit_stack"]) == 1

    back, report = revert_project(s, p.project_id, 2)
    assert back.revision == 4
    assert report["restored_from"] == 2
    assert report["manifest_restored"] is True
    assert get_assets_manifest(s, p.project_id)[aid].get("edit_stack", []) == []


def test_revert_without_snapshot_keeps_manifest_honestly(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p, aid = _project_with_image(s, tmp_path)
    nxt, impact = apply_ops(p, [{"op": "image_adjust", "asset_id": aid,
                                 "operations": [{"op": "exposure",
                                                 "params": {"ev": -0.5}}]}])
    apply_asset_edits(s, p.project_id, impact["asset_edits"])
    nxt.revision = p.revision + 1
    save_revision(s, nxt)

    # simulate a revision saved before manifest versioning existed
    assets_snapshot_path(s, p.project_id, 2).unlink()
    back, report = revert_project(s, p.project_id, 2)
    assert back.revision == 4
    assert report["manifest_restored"] is False
    assert "no asset snapshot" in report["note"]
    # current manifest (with the stack) is kept, not silently mixed
    assert len(get_assets_manifest(s, p.project_id)[aid]["edit_stack"]) == 1


def test_branch_and_revert_still_hold(tmp_path):
    from vidcraft.storage.store import branch_project, list_revisions

    s = Settings(data_dir=tmp_path / "ws")
    p, _aid = _project_with_image(s, tmp_path)
    assert list_revisions(s, p.project_id) == [1, 2]
    assert branch_project(s, p.project_id, "hook_B").exists()
    back, _report = revert_project(s, p.project_id, 1)
    assert back.revision == 3
    assert list_revisions(s, p.project_id) == [1, 2, 3]

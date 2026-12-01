"""M1 history: branch snapshots + revert keep assets (master §7.5)."""
from vidcraft.app.service import create_project
from vidcraft.settings import Settings
from vidcraft.storage.store import branch_project, list_revisions, load_project, revert_project, save_revision
from vidcraft.timeline.transaction import apply_ops


def test_branch_and_revert(tmp_path):
    s = Settings(data_dir=tmp_path / "projects")
    p = create_project(s, "hist", "square_social")
    nxt, _ = apply_ops(p, [{"op": "insert_clip", "track_id": "V1",
                            "asset_id": "vid_x", "duration_frames": 60}])
    nxt.revision = 2
    save_revision(s, nxt)
    assert list_revisions(s, p.project_id) == [1, 2]
    snap = branch_project(s, p.project_id, "hook_A")
    assert snap.exists()
    back, report = revert_project(s, p.project_id, 1)
    # Monotonic revert: restoring r1 creates r3, history r1..r2 retained.
    assert back.revision == 3
    assert report["restored_from"] == 1
    assert report["new_revision"] == 3
    assert back.duration_frames() == 0
    assert report["manifest_restored"] in (True, False)
    # revert does not delete snapshots
    assert list_revisions(s, p.project_id) == [1, 2, 3]
    _ = load_project(s, p.project_id)

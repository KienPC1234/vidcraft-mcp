"""Wave B1: crash-consistent multi-file commit + durable idempotency.

Fault injection at EACH write/flush/rename/journal stage (no network).
"""
from __future__ import annotations


def _settings(tmp_path, name="ws"):
    from vidcraft.settings import Settings

    return Settings(data_dir=tmp_path / name)


def _project_with_image(s, tmp_path, name="b1"):
    from PIL import Image

    from vidcraft.app.projects import create_project
    from vidcraft.app.service import ingest_local
    from vidcraft.storage.store import load_project, save_revision
    from vidcraft.timeline.transaction import apply_ops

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


def _patch(s, pid, base, ops, request_id=""):
    from vidcraft.mcp.contracts import PatchIn
    from vidcraft.mcp.tools.timeline import timeline_patch_impl

    return timeline_patch_impl(s, _Trust(), PatchIn(
        project_id=pid, base_revision=base, ops=ops,
        request_id=request_id))


class _Trust:
    def is_trusted(self, _h):
        return True


def _op(aid):
    return {"op": "insert_clip", "track_id": "V1",
            "asset_id": aid, "duration_frames": 10}


def test_crash_after_publish_before_finalize_replays_no_double_commit(tmp_path, monkeypatch):
    """Kill between save_revision and journal finalize: retry replays r3."""
    from vidcraft.storage import idempotency as _idem
    from vidcraft.storage.store import list_revisions, load_project

    s = _settings(tmp_path)
    p, aid = _project_with_image(s, tmp_path)
    assert p.revision == 2
    rid = "req-crash-after-publish"

    # First attempt: let the commit publish, then die before finalize.
    orig_record = _idem.record

    def _die(*a, **k):
        raise RuntimeError("killed before journal finalize (injected)")

    monkeypatch.setattr(_idem, "record", _die)
    out = _patch(s, p.project_id, 2, [_op(aid)], request_id=rid)
    # Journal finalize failed -> commit stands with a warning, no silent loss.
    assert out["ok"] is True, out
    assert out["data"]["new_revision"] == 3
    assert any("journal" in w for w in out.get("warnings", [])), out
    assert load_project(s, p.project_id).revision == 3
    monkeypatch.setattr(_idem, "record", orig_record)

    # Retry with identical id+ops (fresh Settings = restart): must replay r3.
    s2 = _settings(tmp_path)
    replay = _patch(s2, p.project_id, 2, [_op(aid)], request_id=rid)
    assert replay["ok"] is True, replay
    assert replay["data"].get("idempotent_replay") is True
    assert replay["data"]["new_revision"] == 3
    assert load_project(s2, p.project_id).revision == 3
    assert list_revisions(s2, p.project_id) == [1, 2, 3]


def test_crash_between_manifest_edit_and_publish_restores_and_commits_once(tmp_path, monkeypatch):
    """Kill between apply_asset_edits and save_revision: manifest skew is
    repaired from durable staging and the retry commits exactly once."""
    from vidcraft.app.service import get_assets_manifest
    from vidcraft.storage.store import list_revisions, load_project

    s = _settings(tmp_path)
    p, aid = _project_with_image(s, tmp_path)
    rid = "req-crash-mid-commit"

    import vidcraft.storage.store as _store

    orig_save = _store.save_revision

    def _die_before_publish(_s, _proj):
        # Manifest was already mutated by apply_asset_edits; now die.
        raise RuntimeError("killed between manifest edit and publish (injected)")

    monkeypatch.setattr(_store, "save_revision", _die_before_publish)
    # image_adjust touches the manifest edit_stack (needs a real commit path).
    out = _patch(s, p.project_id, 2, [{
        "op": "image_adjust", "asset_id": aid,
        "operations": [{"op": "exposure", "params": {"ev": 1.0}}]}],
        request_id=rid)
    assert out["ok"] is False  # commit failed loudly, nothing published
    # Live manifest is ahead (skewed) OR rolled back in-memory; timeline at r2.
    assert load_project(s, p.project_id).revision == 2
    monkeypatch.setattr(_store, "save_revision", orig_save)

    # Retry (restart): recovery restores the pre-patch manifest from staging,
    # then commits exactly once as r3 with the edit stack applied once.
    s2 = _settings(tmp_path)
    retry = _patch(s2, p.project_id, 2, [{
        "op": "image_adjust", "asset_id": aid,
        "operations": [{"op": "exposure", "params": {"ev": 1.0}}]}],
        request_id=rid)
    assert retry["ok"] is True, retry
    assert retry["data"]["new_revision"] == 3
    assert load_project(s2, p.project_id).revision == 3
    assert list_revisions(s2, p.project_id) == [1, 2, 3]
    stack = get_assets_manifest(s2, p.project_id)[aid].get("edit_stack", [])
    assert len(stack) == 1, stack  # applied once, not twice


def test_conflicting_payload_same_id_is_conflict_not_double_commit(tmp_path):
    from vidcraft.storage.store import list_revisions, load_project

    s = _settings(tmp_path)
    p, aid = _project_with_image(s, tmp_path)
    rid = "req-conflict-1"
    first = _patch(s, p.project_id, 2, [_op(aid)], request_id=rid)
    assert first["ok"] is True and first["data"]["new_revision"] == 3
    second = _patch(s, p.project_id, 3,
                    [{"op": "add_marker", "frame": 5, "label": "other"}],
                    request_id=rid)
    assert second["ok"] is False
    assert second["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    assert load_project(s, p.project_id).revision == 3
    assert list_revisions(s, p.project_id) == [1, 2, 3]

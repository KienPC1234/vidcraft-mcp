"""P0 hardening: project-id gate, idempotent patch, monotonic revert, recovery."""

from __future__ import annotations

import json

import pytest

from vidcraft.app.projects import create_project
from vidcraft.settings import Settings
from vidcraft.storage.store import dot_dir, list_revisions, load_project, save_revision


def _settings(tmp_path):
    return Settings(data_dir=tmp_path / "ws")


def test_invalid_project_ids_rejected():
    import vidcraft.mcp.server as server

    s = Settings(data_dir="/tmp/vidcraft-test-ws")
    for bad in ["", "../evil", "a/b", "a\\b", ".", "..", "x" * 65,
                "has space", "semi;colon", "/abs", "con", "COM1"]:
        with pytest.raises(Exception) as ei:
            s.project_dir(bad)
        assert "POLICY" in str(ei.value) or "Invalid project_id" in str(ei.value)
    # server-level: invalid id returns POLICY envelope, never a traceback
    out = server.project_open("../evil")
    assert out["ok"] is False
    assert out["error"]["code"] == "POLICY"


def test_packaged_resources_found_from_any_cwd(tmp_path, monkeypatch):
    from vidcraft import resources as _res

    monkeypatch.chdir(tmp_path)
    assert _res.packaged_yaml("formats.yaml") is not None
    assert _res.packaged_yaml("effects.yaml") is not None
    # effect + format catalogs load without a repo checkout CWD
    from vidcraft.effects import registry as _reg

    _reg.load_catalog.cache_clear()
    assert _reg.load_catalog()
    s = _settings(tmp_path)
    p = create_project(s, "res test", "square_social")
    assert p.revision == 1


def test_timeline_patch_idempotency(tmp_path, monkeypatch):
    import vidcraft.mcp.server as server

    settings = _settings(tmp_path)
    monkeypatch.setattr(server, "SETTINGS", settings)
    p = create_project(settings, "idem", "square_social")
    op = {"op": "insert_clip", "track_id": "V1",
          "asset_id": "vid_x", "duration_frames": 30}
    first = server.timeline_patch(server.PatchIn(
        project_id=p.project_id, base_revision=1, ops=[op],
        request_id="req-123"))
    assert first["ok"] is True, first
    assert first["data"]["new_revision"] == 2

    # Replay after timeout: same id + same ops -> same result, no new revision.
    replay = server.timeline_patch(server.PatchIn(
        project_id=p.project_id, base_revision=1, ops=[op],
        request_id="req-123"))
    assert replay["ok"] is True, replay
    assert replay["data"]["idempotent_replay"] is True
    assert replay["data"]["new_revision"] == 2
    assert load_project(settings, p.project_id).revision == 2
    assert list_revisions(settings, p.project_id) == [1, 2]

    # Same id, different ops -> conflict, no write.
    other = {"op": "insert_clip", "track_id": "V1",
             "asset_id": "vid_y", "duration_frames": 10}
    conflict = server.timeline_patch(server.PatchIn(
        project_id=p.project_id, base_revision=2, ops=[other],
        request_id="req-123"))
    assert conflict["ok"] is False
    assert conflict["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    assert load_project(settings, p.project_id).revision == 2


def test_revert_is_monotonic_and_keeps_history(tmp_path):
    from vidcraft.storage.store import revert_project
    from vidcraft.timeline.transaction import apply_ops

    s = _settings(tmp_path)
    p = create_project(s, "mono", "square_social")
    cur = p
    for i in range(2):
        nxt, _ = apply_ops(cur, [{"op": "add_marker", "frame": i,
                                  "label": f"m{i}"}])
        nxt.revision = cur.revision + 1
        save_revision(s, nxt)
        cur = nxt
    assert cur.revision == 3
    back, report = revert_project(s, p.project_id, 1)
    assert back.revision == 4
    assert report["restored_from"] == 1
    assert report["new_revision"] == 4
    assert sorted(list_revisions(s, p.project_id)) == [1, 2, 3, 4]
    # A new edit after revert keeps increasing, never reuses ids.
    nxt, _ = apply_ops(back, [{"op": "add_marker", "frame": 9, "label": "m9"}])
    nxt.revision = back.revision + 1
    save_revision(s, nxt)
    assert load_project(s, p.project_id).revision == 5


def test_truncated_timeline_recovers_from_snapshot(tmp_path):
    from vidcraft.timeline.transaction import apply_ops

    s = _settings(tmp_path)
    p = create_project(s, "crash", "square_social")
    nxt, _ = apply_ops(p, [{"op": "add_marker", "frame": 3, "label": "keep"}])
    nxt.revision = 2
    save_revision(s, nxt)
    cur = dot_dir(s, p.project_id) / "timeline.json"
    cur.write_text("{truncated", encoding="utf-8")
    recovered = load_project(s, p.project_id)
    assert recovered.revision in (1, 2)
    assert recovered.project_id == p.project_id
    # current file is coherent JSON again
    json.loads(cur.read_text(encoding="utf-8"))

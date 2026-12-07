"""Regression coverage at the editor and project MCP entry points."""
from __future__ import annotations

import json
import shutil
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from vidcraft.app.assets import get_assets_manifest, ingest_local
from vidcraft.app.projects import create_project
from vidcraft.mcp import server
from vidcraft.mcp.tools.common import find_existing_preview, timeline_assets_sha
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, read_manifest, write_manifest


@pytest.fixture
def editor(tmp_path, monkeypatch):
    s = Settings(data_dir=tmp_path / "workspace")
    monkeypatch.setattr(server, "SETTINGS", s)
    p = create_project(s, "Editor")
    return s, p.project_id


def _image(settings, pid, tmp_path, name="picture", *, mode="copy"):
    path = tmp_path / f"{name}.png"
    Image.new("RGB", (64, 64), "blue").save(path)
    return ingest_local(settings, pid, path, mode=mode)["asset_id"]


def _patch(pid, base, ops, *, dry_run=False):
    result = server.timeline_patch(server.PatchIn(
        project_id=pid, base_revision=base, ops=ops, dry_run=dry_run))
    assert result["ok"], result
    return result


def test_list_uses_portable_projects_and_canonical_revision(editor, tmp_path):
    s, pid = editor
    other = Settings(data_dir=tmp_path / "other")
    copied = create_project(other, "Copied")
    shutil.copytree(other.project_dir(copied.project_id), s.project_dir("portable_copy"))
    patch = [{"op": "add_text", "track_id": "T1", "text": "A", "duration_frames": 20}]
    _patch(pid, 1, patch)
    write_manifest(s, pid, {**read_manifest(s, pid), "current_revision": 1})
    listing = server.project_list()["data"]
    assert {row["project_id"]: row["revision"] for row in listing["projects"]} == {
        "portable_copy": 1, pid: 2}
    assert "square_social" in {profile["id"] for profile in listing["profiles"]}
    opened = server.project_open("portable_copy")
    assert opened["revision"] == 1
    assert opened["data"]["timebase"] == {"fps_num": 30, "fps_den": 1}
    shutil.rmtree(s.project_dir(pid))
    assert [row["project_id"] for row in server.project_list()["data"]["projects"]] == [
        "portable_copy"]


def test_agent_pages_clips_and_looks_up_sources_at_the_same_revision(editor, tmp_path):
    s, pid = editor
    aid = _image(s, pid, tmp_path)
    edits = [{"op": "insert_clip", "asset_id": aid, "track_id": "V1",
              "start_frame": i * 15, "duration_frames": 15} for i in range(3)]
    rev = _patch(pid, 1, edits)["revision"]
    first = server.timeline_get(pid, track_id="V1", clip_limit=2)
    track = first["data"]["tracks"][0]
    assert first["revision"] == rev
    assert track["next_clip_offset"] == 2 and track["locked"] is False
    assert {item["asset_id"] for item in track["clip_list"]} == {aid}
    last = server.timeline_get(pid, track_id="V1", clip_offset=2, clip_limit=2, revision=rev)
    clip_id = last["data"]["tracks"][0]["clip_list"][0]["id"]
    assert last["data"]["tracks"][0]["next_clip_offset"] is None
    assert server.timeline_get(pid, clip_id=clip_id, revision=rev)["data"]["clip"]["asset_id"] == aid
    assert server.asset_inspect(pid, asset_ids=[aid, "missing"])["data"]["missing_asset_ids"] == [
        "missing"]
    _patch(pid, rev, [{"op": "set_lock", "track_id": "V1", "locked": True}])
    assert server.timeline_get(pid, revision=rev)["error"]["code"] == "CONFLICT"


def test_named_clips_allow_a_single_atomic_composition_patch(editor, tmp_path):
    s, pid = editor
    aid = _image(s, pid, tmp_path)
    ops = [
        {"op": "insert_clip", "track_id": "V1", "asset_id": aid, "clip_id": "opening",
         "duration_frames": 30},
        {"op": "insert_clip", "track_id": "V1", "asset_id": aid, "clip_id": "closing",
         "duration_frames": 30},
        {"op": "set_transition", "left_clip_id": "opening", "right_clip_id": "closing",
         "duration_frames": 8},
        {"op": "add_text", "clip_id": "title", "text": "Tiêu đề"},
    ]
    _patch(pid, 1, ops, dry_run=True)
    assert load_project(s, pid).duration_frames() == 0
    _patch(pid, 1, ops)
    state = server.timeline_get(pid, summary=False)["data"]
    assert state["transitions"][0]["left_clip_id"] == "opening"
    assert state["transitions"][0]["right_clip_id"] == "closing"
    duplicate = server.timeline_patch(server.PatchIn(
        project_id=pid, base_revision=2, ops=[ops[-1]]))
    assert duplicate["error"]["code"] == "CONFLICT"
    assert load_project(s, pid).revision == 2


def test_retarget_and_delivery_refuse_a_stale_revision(editor):
    s, pid = editor
    def retarget(**kwargs):
        return server.project_maintain(server.MaintainIn(
            action="retarget", project_id=pid, profile="square_social", **kwargs))

    draft = retarget(base_revision=1, dry_run=True)
    assert draft["data"]["would_be_revision"] == 2
    assert load_project(s, pid).profile_id == "short_vertical"
    _patch(pid, 1, [{"op": "add_text", "track_id": "T1", "text": "A", "duration_frames": 20}])
    assert retarget(base_revision=1)["error"]["code"] == "CONFLICT"
    assert retarget(base_revision=2)["revision"] == 3
    assert retarget(base_revision=3)["data"]["changed"] is False
    assert load_project(s, pid).duration_frames() == 20
    for result in (server.render_storyboard(pid, revision=2),
                   server.render_preview(pid, revision=2), server.render_export(pid, revision=2),
                   server.qa_inspect(server.QAInspectIn(project_id=pid, revision=2))):
        assert result["error"]["code"] == "CONFLICT"
        assert result["error"]["details"]["current_revision"] == 3


def test_revert_keeps_new_assets_but_restores_picture_edits(editor, tmp_path):
    s, pid = editor
    aid = _image(s, pid, tmp_path)
    patch = {"op": "image_adjust", "asset_id": aid,
             "operations": [{"op": "exposure", "params": {"ev": 1.0}}]}
    missing = server.timeline_patch(server.PatchIn(
        project_id=pid, base_revision=1, dry_run=True, ops=[{**patch, "asset_id": "unknown"}]))
    assert missing["error"]["code"] == "NOT_FOUND"
    _patch(pid, 1, [patch], dry_run=True)
    assert "edit_stack" not in get_assets_manifest(s, pid)[aid]
    _patch(pid, 1, [patch])
    extra = _image(s, pid, tmp_path, "later")
    stale = server.timeline_history(server.HistoryIn(
        project_id=pid, action="revert", revision=1, base_revision=1))
    assert stale["error"]["code"] == "CONFLICT"
    reverted = server.timeline_history(server.HistoryIn(
        project_id=pid, action="revert", revision=1, base_revision=2))
    assert reverted["revision"] == 3 and reverted["data"]["reverted_to"] == 1
    manifest = get_assets_manifest(s, pid)
    assert set(manifest) == {aid, extra}
    assert not manifest[aid].get("edit_stack")
    assert (s.project_dir(pid) / "source" / extra).is_file()


def test_package_reports_linked_media_and_skips_symlink_targets(editor, tmp_path):
    s, pid = editor
    aid = _image(s, pid, tmp_path, mode="link")
    root = s.project_dir(pid)
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    try:
        (root / "external.txt").symlink_to(outside)
    except OSError:
        pytest.skip("creating a symlink is unavailable on this host")
    packaged = server.project_maintain(server.MaintainIn(
        project_id=pid, action="package", dest=str(root / "handoff.zip")))
    assert packaged["ok"], packaged
    assert packaged["data"]["linked_asset_ids"] == [aid]
    with zipfile.ZipFile(packaged["data"]["package"]) as archive:
        assert ".vidcraft/timeline.json" in archive.namelist()
        assert "external.txt" not in archive.namelist()
        assert "handoff.zip" not in archive.namelist()
        assert f"source/{aid}" not in archive.namelist()


def test_storyboard_reuses_only_preview_from_current_nested_revision(editor, monkeypatch):
    s, pid = editor
    p = load_project(s, pid)
    child = create_project(s, "Child")
    meta = {"nested_media": {"kind": "image", "sha256": "sample"}}
    seq = {"projects": {child.project_id: child}, "meta": meta}
    preview = s.project_dir(pid) / "renders" / "preview_r1.mp4"
    preview.touch()
    timeline_sha, assets_sha = timeline_assets_sha(p, meta)
    preview.with_name(preview.name + ".sig.json").write_text(json.dumps({
        "key": f"preview|{pid}|r1|veryfast|30|seq:{child.project_id}@r1",
        "timeline_sha": timeline_sha, "assets_sha": assets_sha,
    }), encoding="utf-8")
    monkeypatch.setattr("vidcraft.mcp.tools.common._media_usable",
                        lambda settings, path: Path(path) == preview)
    assert find_existing_preview(s, pid, p, {}, seq) == preview
    child.revision = 2
    assert find_existing_preview(s, pid, p, {}, seq) is None

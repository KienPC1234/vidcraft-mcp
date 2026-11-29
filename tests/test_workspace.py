"""Workspace model v3.4: manifest, copy/link, relink, portable, package, registry."""
from PIL import Image

from vidcraft.app.service import (
    cleanup_project,
    create_project,
    ingest_local,
    list_projects,
    open_project,
    package_project,
    relink_project,
    slugify,
)
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, read_manifest


def _img(path, color=(200, 60, 60)):
    Image.new("RGB", (320, 200), color).save(path)


def test_slugify_vietnamese():
    assert slugify("Da Lat Travel") == "da_lat_travel"
    assert slugify("Ngày 1 ở Đà Lạt!") == "ngay_1_o_da_lat"


def test_create_manifest_registry(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p = create_project(s, "Da Lat Travel", "short_vertical")
    assert p.project_id.startswith("da_lat_travel_")
    m = read_manifest(s, p.project_id)
    assert m["name"] == "Da Lat Travel"
    assert m["media_mode"] == "copy"
    assert m["current_revision"] == 1
    assert (s.project_dir(p.project_id) / "source").is_dir()
    assert (s.project_dir(p.project_id) / "exports").is_dir()
    rows = list_projects(s)
    assert any(r["project_id"] == p.project_id for r in rows)


def test_copy_and_link_modes(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p = create_project(s, "Modes", "square_social")
    src = tmp_path / "footage"
    src.mkdir()
    _img(src / "a.png")
    _img(src / "b.png", (60, 120, 200))
    # default project mode = copy
    a = ingest_local(s, p.project_id, src / "a.png")
    assert a["media_mode"] == "copy"
    assert (s.project_dir(p.project_id) / "source" / f"{a['asset_id']}").exists()
    b = ingest_local(s, p.project_id, src / "b.png", mode="link")
    assert b["media_mode"] == "link"
    assert not (s.project_dir(p.project_id) / "source" / f"{b['asset_id']}").exists()
    st = open_project(s, p.project_id)
    assert st["missing"] == []


def test_relink_finds_moved_footage(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p = create_project(s, "Relink", "square_social", media_mode="link")
    src = tmp_path / "footage"
    src.mkdir()
    _img(src / "clip.png")
    ingest_local(s, p.project_id, src / "clip.png", mode="link")
    # footage moves to another allowed folder (cwd is allowed; use tmp subdir via env? tmp is allowed by default)
    moved = tmp_path / "moved"
    moved.mkdir()
    (src / "clip.png").rename(moved / "clip.png")
    assert open_project(s, p.project_id)["missing"] != []
    rep = relink_project(s, p.project_id)
    assert len(rep["relinked"]) == 1 and rep["still_missing"] == []
    assert open_project(s, p.project_id)["missing"] == []


def test_portable_move_between_workspaces(tmp_path):
    import shutil

    s1 = Settings(data_dir=tmp_path / "ws1")
    p = create_project(s1, "Portable", "square_social")
    src = tmp_path / "footage"
    src.mkdir()
    _img(src / "a.png")
    ingest_local(s1, p.project_id, src / "a.png")  # copy mode: self-contained
    # move whole folder to another machine (ws2)
    s2 = Settings(data_dir=tmp_path / "ws2")
    shutil.copytree(s1.project_dir(p.project_id), s2.project_dir(p.project_id))
    st = open_project(s2, p.project_id)
    assert st["missing"] == [] and st["revision"] == 1
    assert load_project(s2, p.project_id).project_id == p.project_id


def test_package_and_cleanup(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p = create_project(s, "Pack", "square_social")
    src = tmp_path / "footage"
    src.mkdir()
    _img(src / "a.png")
    ingest_local(s, p.project_id, src / "a.png")
    (s.project_dir(p.project_id) / "renders" / "cache").mkdir(parents=True, exist_ok=True)
    (s.project_dir(p.project_id) / "renders" / "cache" / "junk.mp4").write_bytes(b"x" * 1000)
    pkg = package_project(s, p.project_id)
    assert pkg["bytes"] > 0 and pkg["skipped_cache_files"] >= 1
    cl = cleanup_project(s, p.project_id)
    assert cl["removed_files"] >= 1 and cl["freed_bytes"] >= 1000

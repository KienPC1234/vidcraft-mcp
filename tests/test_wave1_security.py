"""Wave 1 security/boundary regression tests (Agent B).

Locks in the workspace, photo/package, and manifest-trust boundaries:
arbitrary zip/photo writes, unvetted relink roots, malicious manifest
``rel`` values, ingest symlink escape, and allowed-roots scoping.

Scoped ``Settings`` (``allowed_roots=(ws,)``) are used throughout so the
tests assert the boundary itself rather than the permissive dev defaults
(which still include the system temp dir for pytest staging — see
``test_allowed_roots_scoping``).
"""
import os
from pathlib import Path

import pytest
from PIL import Image

from vidcraft.app.assets import (
    _resolve_asset,
    collage_grids,
    export_edited_images,
    get_assets_manifest,
    ingest_local,
    save_assets_manifest,
)
from vidcraft.app.maintain import package_project, relink_project
from vidcraft.app.service import create_project
from vidcraft.domain.errors import DomainError
from vidcraft.settings import Settings


def _scoped(tmp_path: Path) -> Settings:
    ws = (tmp_path / "ws").resolve()
    ws.mkdir(parents=True, exist_ok=True)
    return Settings(data_dir=ws, allowed_roots=(ws,))


def _img(path: Path, color=(200, 60, 60)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (320, 200), color).save(path)
    return path


def _project_with_image(s: Settings, tmp_path: Path):
    p = create_project(s, "Sec", "square_social")
    incoming = (s.data_dir / "incoming").resolve()
    aid = ingest_local(s, p.project_id, _img(incoming / "a.png"))["asset_id"]
    return p, aid


def _code(exc: DomainError) -> str:
    return exc.payload.get("code", "")


# --- B1: package dest -------------------------------------------------------

def test_package_dest_dotdot_is_policy(tmp_path):
    s = _scoped(tmp_path)
    p = create_project(s, "Pack", "square_social")
    dest = str(s.data_dir / ".." / "evil.zip")  # resolves outside ws
    with pytest.raises(DomainError) as e:
        package_project(s, p.project_id, dest)
    assert _code(e.value) == "POLICY"
    assert not Path(dest).exists() and not (tmp_path / "evil.zip").exists()


def test_package_dest_absolute_outside_roots_is_policy(tmp_path):
    s = _scoped(tmp_path)
    p = create_project(s, "Pack", "square_social")
    outside = (tmp_path / "evil.zip").resolve()
    with pytest.raises(DomainError) as e:
        package_project(s, p.project_id, str(outside))
    assert _code(e.value) == "POLICY"
    assert not outside.exists()


def test_package_dest_inside_roots_ok_and_default_ok(tmp_path):
    s = _scoped(tmp_path)
    p = create_project(s, "Pack", "square_social")
    dest = str(s.data_dir / "exports" / "pack.zip")
    pkg = package_project(s, p.project_id, dest)
    assert Path(pkg["package"]).exists()
    default = package_project(s, p.project_id)
    assert Path(default["package"]).exists()
    assert Path(default["package"]).parent == s.data_dir


# --- B2: photo out_name / out_dir -------------------------------------------

def test_collage_out_name_traversal_is_policy(tmp_path):
    s = _scoped(tmp_path)
    p, aid = _project_with_image(s, tmp_path)
    with pytest.raises(DomainError) as e:
        collage_grids(s, p.project_id, [aid], out_name="../evil.jpg")
    assert _code(e.value) == "POLICY"
    assert not (s.data_dir / "evil.jpg").exists()


def test_collage_out_name_absolute_is_policy(tmp_path):
    s = _scoped(tmp_path)
    p, aid = _project_with_image(s, tmp_path)
    with pytest.raises(DomainError) as e:
        collage_grids(s, p.project_id, [aid],
                      out_name=str((tmp_path / "evil.jpg").resolve()))
    assert _code(e.value) == "POLICY"
    assert not (tmp_path / "evil.jpg").exists()


def test_collage_out_name_sanitized_suffix(tmp_path):
    s = _scoped(tmp_path)
    p, aid = _project_with_image(s, tmp_path)
    r = collage_grids(s, p.project_id, [aid], out_name="mypic")
    assert r["collage"].endswith("mypic.jpg")
    assert Path(r["collage"]).exists()
    r2 = collage_grids(s, p.project_id, [aid], out_name="weird.bmp")
    assert r2["collage"].endswith("weird.jpg")  # forced safe suffix


def test_export_out_dir_outside_roots_is_policy(tmp_path):
    s = _scoped(tmp_path)
    p, aid = _project_with_image(s, tmp_path)
    with pytest.raises(DomainError) as e:
        export_edited_images(s, p.project_id, [aid],
                             out_dir=str(tmp_path.resolve()))
    assert _code(e.value) == "POLICY"


def test_export_out_dir_inside_roots_ok(tmp_path):
    s = _scoped(tmp_path)
    p, aid = _project_with_image(s, tmp_path)
    r = export_edited_images(s, p.project_id, [aid],
                             out_dir=str(s.data_dir / "photos"))
    assert len(r["exported"]) == 1 and Path(r["exported"][0]["file"]).exists()


def test_export_bad_format_rejected(tmp_path):
    s = _scoped(tmp_path)
    p, aid = _project_with_image(s, tmp_path)
    with pytest.raises(DomainError) as e:
        export_edited_images(s, p.project_id, [aid], fmt="../../evil")
    assert _code(e.value) == "SCHEMA"


# --- B3: manifest rel containment --------------------------------------------

def test_resolve_asset_dotdot_rel_is_policy(tmp_path):
    s = _scoped(tmp_path)
    p = create_project(s, "Sec", "square_social")
    with pytest.raises(DomainError) as e:
        _resolve_asset(s, p.project_id, {"rel": "../../etc/passwd"})
    assert _code(e.value) == "POLICY"


def test_resolve_asset_absolute_rel_is_policy(tmp_path):
    s = _scoped(tmp_path)
    p = create_project(s, "Sec", "square_social")
    with pytest.raises(DomainError) as e:
        _resolve_asset(s, p.project_id, {"rel": "/etc/passwd"})
    assert _code(e.value) == "POLICY"


def test_resolve_asset_symlink_escape_contained(tmp_path):
    """A rel pointing at a project-internal symlink to /etc still resolves
    outside -> POLICY, never silently outside."""
    s = _scoped(tmp_path)
    p = create_project(s, "Sec", "square_social")
    link = s.project_dir(p.project_id) / "source" / "evil"
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(Path("/etc/passwd"))
    except OSError:
        pytest.skip("symlinks unavailable")
    with pytest.raises(DomainError) as e:
        _resolve_asset(s, p.project_id, {"rel": "source/evil"})
    assert _code(e.value) == "POLICY"


def test_poisoned_manifest_never_resolves_outside(tmp_path):
    s = _scoped(tmp_path)
    p, aid = _project_with_image(s, tmp_path)
    m = get_assets_manifest(s, p.project_id)
    m[aid]["rel"] = "../../etc/passwd"
    save_assets_manifest(s, p.project_id, m)
    with pytest.raises(DomainError) as e:
        export_edited_images(s, p.project_id, [aid])
    assert _code(e.value) == "POLICY"


def test_link_mode_absolute_fallback_still_works(tmp_path):
    s = _scoped(tmp_path)
    p = create_project(s, "Sec", "square_social", media_mode="link")
    incoming = (s.data_dir / "incoming").resolve()
    meta = ingest_local(s, p.project_id, _img(incoming / "b.png"),
                        mode="link")
    assert meta["rel"] == ""
    resolved = _resolve_asset(s, p.project_id, meta)
    assert resolved.exists() and resolved == Path(meta["path"])


# --- B5: search_roots vetting -------------------------------------------------

def test_relink_search_root_etc_is_policy(tmp_path):
    s = _scoped(tmp_path)
    p = create_project(s, "Sec", "square_social")
    with pytest.raises(DomainError) as e:
        relink_project(s, p.project_id, ["/etc"])
    assert _code(e.value) == "POLICY"


def test_relink_search_root_outside_ws_is_policy(tmp_path):
    s = _scoped(tmp_path)
    p = create_project(s, "Sec", "square_social")
    with pytest.raises(DomainError) as e:
        relink_project(s, p.project_id, [str(tmp_path.resolve())])
    assert _code(e.value) == "POLICY"


def test_relink_legit_root_inside_ws_ok(tmp_path):
    s = _scoped(tmp_path)
    p = create_project(s, "Sec", "square_social")
    rep = relink_project(s, p.project_id,
                         [str((s.data_dir / "incoming").resolve())])
    assert rep["relinked"] == [] and rep["still_missing"] == []


def test_relink_symlink_candidate_outside_roots_not_stored(tmp_path):
    """A same-name/same-hash decoy under an allowed root that resolves
    outside (symlink) must not become the stored link-mode path (B5)."""
    s = _scoped(tmp_path)
    p = create_project(s, "Sec", "square_social", media_mode="link")
    incoming = (s.data_dir / "incoming").resolve()
    real = _img(incoming / "real.png")
    blob = real.read_bytes()
    meta = ingest_local(s, p.project_id, real, mode="link")
    aid = meta["asset_id"]
    # identical bytes outside the roots, reachable via an in-roots symlink
    # with the same file name the relink search is hunting for.
    secret = (tmp_path / "secret.png").resolve()
    secret.write_bytes(blob)
    real.unlink()
    sub = incoming / "sub"
    sub.mkdir(parents=True, exist_ok=True)
    (sub / "real.png").symlink_to(secret)
    rep = relink_project(s, p.project_id)
    assert aid in rep["still_missing"] and aid not in rep["relinked"]
    m2 = get_assets_manifest(s, p.project_id)
    assert Path(m2[aid]["path"]) == Path(meta["path"])  # unchanged


# --- B7: ingest symlink escape -------------------------------------------------

def test_ingest_symlink_to_outside_is_policy(tmp_path):
    s = _scoped(tmp_path)
    p = create_project(s, "Sec", "square_social")
    secret = _img((tmp_path / "secret.png").resolve())
    link = (s.data_dir / "incoming" / "link.png").resolve()
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(secret)
    except OSError:
        pytest.skip("symlinks unavailable")
    with pytest.raises(DomainError) as e:
        ingest_local(s, p.project_id, link)
    assert _code(e.value) == "POLICY"


def test_ingest_symlink_inside_roots_ok(tmp_path):
    s = _scoped(tmp_path)
    p = create_project(s, "Sec", "square_social")
    real = _img((s.data_dir / "incoming" / "real.png").resolve())
    link = (s.data_dir / "incoming" / "alias.png").resolve()
    try:
        link.symlink_to(real)
    except OSError:
        pytest.skip("symlinks unavailable")
    meta = ingest_local(s, p.project_id, link)
    assert Path(meta["path"]).exists()


# --- B4: allowed-roots scoping --------------------------------------------------

def test_allowed_roots_scoping(tmp_path, monkeypatch):
    """Documented boundary (Wave 1 B4): defaults trust the workspace data
    dir + system temp (pytest stages everything under tmp). The process CWD
    is NOT auto-trusted unless VIDCRAFT_ALLOW_CWD_TMP=1 or cwd is inside
    the data dir."""
    import tempfile

    monkeypatch.delenv("VIDCRAFT_ALLOW_CWD_TMP", raising=False)
    monkeypatch.delenv("VIDCRAFT_ALLOWED_ROOTS", raising=False)
    ws = (tmp_path / "ws").resolve()
    monkeypatch.setenv("VIDCRAFT_WORKSPACE", str(ws))
    s = Settings()
    assert s.data_dir == ws
    assert ws in s.allowed_roots
    assert ws.resolve() in s.allowed_roots
    assert Path(tempfile.gettempdir()).resolve() in s.allowed_roots
    assert Path(os.getcwd()).resolve() not in s.allowed_roots

    monkeypatch.setenv("VIDCRAFT_ALLOW_CWD_TMP", "1")
    s2 = Settings()
    assert Path(os.getcwd()).resolve() in s2.allowed_roots

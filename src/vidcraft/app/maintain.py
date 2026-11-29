"""Project maintenance: relink moved footage, portable packaging, cache cleanup."""
from __future__ import annotations

import shutil
import zipfile
from pathlib import Path

from vidcraft.app.assets import _resolve_asset, get_assets_manifest, save_assets_manifest
from vidcraft.domain.errors import err
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project


def relink_project(s: Settings, project_id: str,
                   search_roots: list[str] | None = None) -> dict:
    """Find moved link-mode (or missing copy-mode) footage by filename+size."""
    try:
        load_project(s, project_id)
    except FileNotFoundError:
        raise err("NOT_FOUND", f"Project {project_id} not found", location={"project_id": project_id})
    manifest = get_assets_manifest(s, project_id)
    roots = [Path(r).expanduser() for r in (search_roots or [])]
    roots += [p for p in s.allowed_roots]
    relinked, still_missing = [], []
    for aid, info in manifest.items():
        if _resolve_asset(s, project_id, info).exists():
            continue
        target = Path(info.get("source_path", "")).name or Path(info.get("path", "")).name
        size = int(info.get("size", 0))
        found = _search_file(roots, target, size)
        if found is None:
            still_missing.append(aid)
            continue
        if info.get("media_mode") == "copy":
            dest = s.project_dir(project_id) / "source" / f"{aid}{Path(target).suffix.lower()}"
            shutil.copyfile(found, dest)
            info["path"] = str(dest)
            info["rel"] = f"source/{dest.name}"
        else:
            info["path"] = str(found.resolve())
            info["source_path"] = str(found.resolve())
        relinked.append(aid)
    if relinked:
        save_assets_manifest(s, project_id, manifest)
    return {"relinked": relinked, "still_missing": still_missing}


def _search_file(roots: list[Path], filename: str, size: int) -> Path | None:
    if not filename:
        return None
    seen = set()
    for root in roots:
        try:
            rp = root.resolve()
        except Exception:  # noqa: BLE001
            continue
        if rp in seen or not rp.exists():
            continue
        seen.add(rp)
        try:
            for cand in rp.rglob(filename):
                try:
                    if cand.is_file() and (size <= 0 or cand.stat().st_size == size):
                        return cand
                except OSError:
                    continue
        except (OSError, PermissionError):
            continue
    return None


def package_project(s: Settings, project_id: str, dest: str = "") -> dict:
    """Zip a portable project (excludes rebuildable caches)."""
    root = s.project_dir(project_id)
    if not root.exists():
        raise err("NOT_FOUND", f"Project {project_id} not found", location={"project_id": project_id})
    out = Path(dest).expanduser() if dest else root.parent / f"{project_id}.zip"
    skipped = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(root.rglob("*")):
            rel = p.relative_to(root)
            parts = set(rel.parts)
            if p.is_dir():
                continue
            if "cache" in parts or "_segments" in parts or p.suffix == ".tmp":
                skipped += 1
                continue
            z.write(p, rel.as_posix())
    return {"package": str(out), "bytes": out.stat().st_size, "skipped_cache_files": skipped}


def cleanup_project(s: Settings, project_id: str) -> dict:
    """Delete rebuildable working files. Exports and sources are kept."""
    root = s.project_dir(project_id)
    freed = 0
    removed = 0
    for cand in (root / "renders" / "cache", root / "renders" / "_segments",
                 root / "assets" / "proxies"):
        if not cand.exists():
            continue
        for p in cand.rglob("*"):
            if p.is_file():
                try:
                    freed += p.stat().st_size
                    p.unlink()
                    removed += 1
                except OSError:
                    continue
    # old-revision previews/storyboards (keep current revision)
    try:
        cur = load_project(s, project_id).revision
    except FileNotFoundError:
        cur = -1
    for p in (root / "renders").glob("*_r*.mp4"):
        try:
            rev = int(p.stem.split("_r")[1].split(".")[0].split("_")[0])
        except (IndexError, ValueError):
            continue
        if rev != cur:
            try:
                freed += p.stat().st_size
                p.unlink()
                removed += 1
            except OSError:
                continue
    return {"removed_files": removed, "freed_bytes": freed}

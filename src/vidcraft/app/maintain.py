"""Project maintenance: relink, package, cleanup, health, retarget."""
from __future__ import annotations

import shutil
import zipfile
from pathlib import Path

from vidcraft.app.assets import _resolve_asset, get_assets_manifest, save_assets_manifest
from vidcraft.domain.errors import err
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, read_manifest, write_manifest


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


def project_health(s: Settings, project_id: str) -> dict:
    """Read-only project checkup: offline assets, probe errors, dangling refs,
    missing exports, revision count. No repairs (relink/package do that)."""
    try:
        p = load_project(s, project_id)
    except FileNotFoundError:
        raise err("NOT_FOUND", f"Project {project_id} not found",
                  location={"project_id": project_id})
    manifest = get_assets_manifest(s, project_id)
    issues: list[dict] = []
    for aid, info in manifest.items():
        if not _resolve_asset(s, project_id, info).exists():
            issues.append({"severity": "block", "code": "ASSET_OFFLINE",
                           "asset_id": aid, "hint": "project_maintain(relink)"})
        elif info.get("probe_error"):
            issues.append({"severity": "warn", "code": "PROBE_PARTIAL",
                           "asset_id": aid, "detail": str(info["probe_error"])[:200]})
    known = set(manifest)
    for t in p.tracks:
        for c in t.clips:
            if c.asset_id and c.asset_id not in known and t.type != "text":
                issues.append({"severity": "block", "code": "DANGLING_REF",
                               "clip_id": c.id, "asset_id": c.asset_id})
    root = s.project_dir(project_id)
    has_export = any((root / "exports").glob("*.mp4")) if (root / "exports").exists() else False
    from vidcraft.storage.store import list_revisions

    return {"project_id": project_id, "revision": p.revision,
            "issues": issues, "issue_count": len(issues),
            "assets": len(manifest), "has_export": has_export,
            "revisions": len(list_revisions(s, project_id))}


def retarget_project(s: Settings, project_id: str, profile: str) -> dict:
    """Switch output canvas/profile. Same-FPS only (P0 scope); frame counts
    are untouched, overlays/titles keep timeline positions."""
    from vidcraft.app.projects import _formats
    from vidcraft.domain.models import Canvas
    from vidcraft.storage import registry as _reg
    from vidcraft.storage.store import save_revision

    try:
        p = load_project(s, project_id)
    except FileNotFoundError:
        raise err("NOT_FOUND", f"Project {project_id} not found",
                  location={"project_id": project_id})
    fmts = _formats()
    if profile not in fmts:
        raise err("SCHEMA", f"Unknown profile {profile}",
                  location={"profile": profile},
                  suggestions=[{"profile": k} for k in sorted(fmts)][:5])
    f = fmts[profile]
    if int(f.get("fps_num", 30)) != p.timebase.fps_num or \
            int(f.get("fps_den", 1)) != p.timebase.fps_den:
        raise err("UNSUPPORTED", "retarget across frame rates is P2 (retime policy)",
                  location={"profile": profile},
                  suggestions=[{"hint": "pick a profile with the same fps"}])
    old = (p.canvas.width, p.canvas.height)
    p.canvas = Canvas(width=int(f.get("width", 1080)), height=int(f.get("height", 1080)))
    p.profile_id = profile
    p.revision += 1
    save_revision(s, p)
    m = read_manifest(s, project_id)
    write_manifest(s, project_id, {**m, "profile_id": profile,
        "canvas": {"width": p.canvas.width, "height": p.canvas.height},
        "current_revision": p.revision})
    _reg.upsert(s, project_id, m.get("name", project_id),
                m.get("media_mode", "copy"), profile, p.revision)
    return {"project_id": project_id, "revision": p.revision,
            "canvas_from": list(old), "canvas_to": [p.canvas.width, p.canvas.height]}

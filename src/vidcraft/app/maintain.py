"""Project maintenance: relink, package, cleanup, health, retarget."""
from __future__ import annotations

import json
import zipfile
from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, cast

from vidcraft.app.assets import _resolve_asset, get_assets_manifest, save_assets_manifest
from vidcraft.app.codevideo import list_codevideo_modules
from vidcraft.domain.errors import DomainError, err, require_revision
from vidcraft.domain.models import Project
from vidcraft.platforms import replace_file
from vidcraft.settings import Settings, is_path_allowed
from vidcraft.storage.atomic import copy_file, sync_directory
from vidcraft.storage.locks import project_lock
from vidcraft.storage.store import load_project, sha256_file


def relink_project(s: Settings, project_id: str,
                   search_roots: list[str] | None = None) -> dict:
    """Find moved footage and verify it before trusting it.

    Filename+size is only a hint: when the manifest carries ``sha256`` the
    candidate must match it byte-for-byte, otherwise it is rejected and the
    search continues. Copy-mode relinks re-hash the copied file before the
    manifest is updated, so a truncated copy never becomes "current".
    """
    try:
        load_project(s, project_id)
    except FileNotFoundError:
        raise err("NOT_FOUND", f"Project {project_id} not found", location={"project_id": project_id})
    # Every caller-supplied search root is vetted: an arbitrary rglob root
    # (e.g. "/etc") must never be walked, and link-mode must never store a
    # resolved path outside the roots (Wave 1 B5).
    roots: list[Path] = []
    for r in (search_roots or []):
        try:
            rp = Path(r).expanduser().resolve()
        except Exception:  # noqa: BLE001
            raise err("POLICY", f"Search root is not a valid path: {r}",
                       location={"search_roots": r})
        if not is_path_allowed(s, rp):
            raise err("POLICY", f"Search root outside approved roots: {r}",
                       location={"search_roots": r},
                       suggestions=[{"hint": "search inside the workspace or set VIDCRAFT_ALLOWED_ROOTS"}])
        roots.append(rp)
    roots += [p for p in s.allowed_roots]
    manifest = get_assets_manifest(s, project_id)
    relinked, still_missing, hash_mismatch = [], [], []
    candidates: dict[str, Path] = {}
    for aid, info in manifest.items():
        if _resolve_asset(s, project_id, info).is_file():
            continue
        target = Path(info.get("source_path", "")).name or Path(info.get("path", "")).name
        size = int(info.get("size", 0))
        want = str(info.get("sha256", "") or "")
        found, mismatched = _search_file_verified(roots, target, size, want)
        if found is None:
            if mismatched:
                hash_mismatch.append(aid)
            still_missing.append(aid)
            continue
        # A candidate under an allowed root may still be a symlink pointing
        # outside the roots — never store such a path in link mode (B5).
        if not is_path_allowed(s, found):
            still_missing.append(aid)
            continue
        candidates[aid] = found.resolve()
    if candidates:
        with project_lock(s, project_id):
            current = get_assets_manifest(s, project_id)
            for aid, found in candidates.items():
                info = current.get(aid)
                if info is None or _resolve_asset(s, project_id, info).is_file():
                    continue
                prior = manifest[aid]
                if any(prior.get(key) != info.get(key)
                       for key in ("sha256", "path", "rel", "media_mode")):
                    still_missing.append(aid)
                    continue
                if not is_path_allowed(s, found) or not found.is_file():
                    still_missing.append(aid)
                    continue
                if info.get("media_mode") == "copy":
                    dest = _resolve_asset(s, project_id, info)
                    source = s.project_dir(project_id).resolve() / "source"
                    legacy = s.project_dir(project_id).resolve() / "assets" / "originals"
                    if dest.resolve().parent not in (source, legacy) or dest.exists():
                        still_missing.append(aid)
                        continue
                    copy_file(found, dest)
                    want = str(info.get("sha256") or "")
                    if want and sha256_file(dest) != want:
                        dest.unlink(missing_ok=True)
                        hash_mismatch.append(aid)
                        still_missing.append(aid)
                        continue
                else:
                    info["path"] = str(found)
                    info["source_path"] = str(found)
                relinked.append(aid)
            if relinked:
                save_assets_manifest(s, project_id, current)
    report: dict[str, Any] = {"relinked": relinked, "still_missing": still_missing}
    if hash_mismatch:
        report["hash_mismatch"] = sorted(set(hash_mismatch))
        report["note"] = ("candidates matched name/size but not sha256; "
                          "refusing them is deliberate (never trust a "
                          "same-name file)")
    return report


def _search_file_verified(roots: list[Path], filename: str, size: int,
                          want_sha256: str) -> tuple[Path | None, bool]:
    """Return (verified_path | None, saw_size_match_with_bad_hash)."""
    if not filename:
        return None, False
    seen: set[Path] = set()
    saw_bad_hash = False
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
                    if not cand.is_file():
                        continue
                    if size > 0 and cand.stat().st_size != size:
                        continue
                except OSError:
                    continue
                if not want_sha256:
                    return cand, saw_bad_hash
                try:
                    if sha256_file(cand) == want_sha256:
                        return cand, saw_bad_hash
                except OSError:
                    pass
                saw_bad_hash = True
        except (OSError, PermissionError):
            continue
    return None, saw_bad_hash


def _search_file(roots: list[Path], filename: str, size: int) -> Path | None:
    """Legacy name+size search (kept for callers that have no hash)."""
    found, _bad = _search_file_verified(roots, filename, size, "")
    return found


def package_project(s: Settings, project_id: str, dest: str = "", *,
                    base_revision: int | None = None) -> dict:
    """Zip a portable project (excludes rebuildable caches).

    An explicit ``dest`` is resolved and must sit inside the approved
    roots (Wave 1 B1) — otherwise ``../evil.zip`` or an absolute path
    outside the workspace would let an agent write an arbitrary zip.
    The default stays ``<workspace>/<id>.zip`` next to the project dir.
    """
    root = s.project_dir(project_id)
    if root.resolve() != s.data_dir.resolve() / project_id:
        raise err("POLICY", "Project folder resolves outside its workspace location",
                  location={"project_id": project_id})
    root = root.resolve()
    from vidcraft.app.sequences import check_project

    try:
        with project_lock(s, project_id):
            project = load_project(s, project_id)
            require_revision(project_id, project.revision, base_revision)
    except FileNotFoundError:
        raise err("NOT_FOUND", f"Project {project_id} not found",
                  location={"project_id": project_id}) from None
    if dest:
        try:
            out = Path(dest).expanduser().resolve()
        except Exception:  # noqa: BLE001
            raise err("POLICY", f"Package dest is not a valid path: {dest!r}",
                       location={"dest": dest})
        if not is_path_allowed(s, out):
            raise err("POLICY", f"Package dest outside approved roots: {dest}",
                       location={"dest": dest},
                       suggestions=[{"hint": "package inside the workspace or set VIDCRAFT_ALLOWED_ROOTS"}])
    else:
        out = root.parent / f"{project_id}.zip"
        if out.is_symlink():
            raise err("POLICY", "Package destination must not be a symlink")
    if out.suffix.lower() != ".zip":
        raise err("SCHEMA", "Package destination must end in .zip")
    out.parent.mkdir(parents=True, exist_ok=True)
    closure = check_project(s, project)
    manifests = {pid: get_assets_manifest(s, pid) for pid in closure}
    bundle = len(closure) > 1
    handoff: dict[str, Any] = {"root_project_id": project_id,
                               "layout": "workspace" if bundle else "project",
                               "projects": {}}
    skipped_cache = skipped_links = 0
    with NamedTemporaryFile(dir=out.parent, prefix=f".{out.stem}-",
                            suffix=".tmp", delete=False) as handle:
        staging = Path(handle.name)
    try:
        with zipfile.ZipFile(staging, "w", zipfile.ZIP_DEFLATED) as z:
            for pid, item in sorted(closure.items()):
                folder = s.project_dir(pid).resolve()
                if folder != s.data_dir.resolve() / pid:
                    raise err("POLICY", "Mounted project resolves outside its workspace folder")
                prefix = Path(pid) if bundle else Path()
                assets: dict[str, dict] = {}
                source_records: dict[Path, list[dict]] = {}
                for aid, meta in manifests[pid].items():
                    source = _resolve_asset(s, pid, meta)
                    is_link = meta.get("media_mode") == "link"
                    entry = {"sha256": meta.get("sha256", ""), "linked": is_link,
                             "filename": source.name, "archive_path": None}
                    assets[aid] = entry
                    if not is_link and source.is_file() and source.resolve().is_relative_to(folder):
                        source_records.setdefault(source.resolve(), []).append(entry)
                handoff["projects"][pid] = {"revision": item.revision, "assets": assets}
                for p in sorted(folder.rglob("*")):
                    rel = p.relative_to(folder)
                    if p.is_symlink() or not p.resolve().is_relative_to(folder):
                        skipped_links += 1
                        continue
                    if not p.is_file() or p == out or p == staging or rel.as_posix() == "vidcraft-handoff.json":
                        continue
                    if {"cache", "_segments", "proxies"}.intersection(rel.parts) or p.suffix == ".tmp":
                        skipped_cache += 1
                        continue
                    arc = (prefix / rel).as_posix()
                    records = source_records.get(p)
                    if records:
                        digest = sha256()
                        with z.open(arc, "w", force_zip64=True) as entry_fp, p.open("rb") as source_fp:
                            for chunk in iter(lambda: source_fp.read(1024 * 1024), b""):
                                digest.update(chunk)
                                entry_fp.write(chunk)
                        for entry in records:
                            if entry["sha256"] and entry["sha256"] != digest.hexdigest():
                                raise err("MEDIA", "Original changed since ingest",
                                          location={"project_id": pid, "filename": p.name})
                            entry.update(sha256=digest.hexdigest(), archive_path=arc)
                    else:
                        z.write(p, arc)
            z.writestr("vidcraft-handoff.json", json.dumps(handoff, ensure_ascii=False, indent=2))
        with ExitStack() as locks:
            for pid in sorted(closure):
                locks.enter_context(project_lock(s, pid))
                require_revision(pid, load_project(s, pid).revision, closure[pid].revision)
                if get_assets_manifest(s, pid) != manifests[pid]:
                    raise err("CONFLICT", "Asset library changed during packaging",
                              location={"project_id": pid},
                              suggestions=[{"action": "retry packaging"}])
            replace_file(staging, out)
            sync_directory(out.parent)
    finally:
        staging.unlink(missing_ok=True)
    return {"package": str(out), "bytes": out.stat().st_size,
            "revision": project.revision,
            "linked_asset_ids": [aid for aid, info in manifests[project_id].items()
                                 if info.get("media_mode") == "link"],
            "handoff": handoff,
            "skipped_links": skipped_links, "skipped_cache_files": skipped_cache}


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


def _module_hash_key(value: str) -> str:
    """Compare timeline hashes with package digests despite the optional prefix."""
    return value.removeprefix("sha256:").strip().lower()


def _vcm_health(s: Settings, project: Project,
                project_id: str) -> tuple[list[dict], dict]:
    """Cross-check VCM clip references against the project module directory.

    Modules are read through :func:`list_codevideo_modules` once; a broken
    module is reported inline by that listing and never hides its neighbours.
    Health itself stays readable if the listing fails: the failure becomes a
    ``VCM_HEALTH_UNAVAILABLE`` warning instead of an exception.  Disabled clips
    are not rendered, so they are counted but never block export.
    """
    empty = {"modules": 0, "valid_modules": 0, "invalid_modules": 0,
             "issues": [], "skipped_disabled_vcm_clips": 0}
    try:
        listing = list_codevideo_modules(s, project_id)
    except DomainError as exc:
        payload = exc.payload
        issue = {"severity": "warn", "code": "VCM_HEALTH_UNAVAILABLE",
                 "error": {"code": str(payload.get("code", "ERROR")),
                           "message": str(payload.get("message", ""))[:200]},
                 "hint": "codevideo(action=library)"}
        return [issue], {**empty, "issues": [issue]}
    except Exception as exc:  # noqa: BLE001 — health must never crash
        issue = {"severity": "warn", "code": "VCM_HEALTH_UNAVAILABLE",
                 "error": {"code": "INTERNAL", "message": str(exc)[:200]},
                 "hint": "codevideo(action=library)"}
        return [issue], {**empty, "issues": [issue]}

    entries = [entry for entry in listing.get("modules", [])
               if isinstance(entry, dict)]
    ok_by_id: dict[str, set[str]] = {}
    broken_by_id: dict[str, list[str]] = {}
    broken_entries: list[dict] = []
    valid_modules = 0
    invalid_modules = 0
    for entry in entries:
        name = str(entry.get("name", ""))
        if entry.get("ok") is True:
            valid_modules += 1
            module_id = str(entry.get("id", ""))
            digest = str(entry.get("sha256", ""))
            if module_id and digest:
                ok_by_id.setdefault(module_id, set()).add(digest)
            continue
        invalid_modules += 1
        error: dict[str, Any]
        if isinstance(entry.get("error"), dict):
            error = cast(dict[str, Any], entry.get("error"))
        else:
            error = {}
        code = str(error.get("code", "ERROR"))
        broken_by_id.setdefault(name, []).append(code)
        broken_entries.append({"name": name, "code": code,
                               "message": str(error.get("message", ""))[:200]})

    issues: list[dict] = []
    skipped_disabled = 0
    for track in project.tracks:
        for clip in track.clips:
            vcm = clip.vcm
            if vcm is None:
                continue
            if not clip.enabled:
                skipped_disabled += 1
                continue
            available = ok_by_id.get(vcm.module_id)
            if available is None:
                # Attribute a broken module only when its directory/package
                # name actually matches this id; an unrelated broken neighbour
                # must not be blamed for a different missing module.
                matches = [broken for broken in broken_entries
                           if broken["name"] in (vcm.module_id,
                                                 f"{vcm.module_id}.vcm")]
                if matches:
                    broken = matches[0]
                    issues.append({
                        "severity": "block", "code": "VCM_MODULE_INVALID",
                        "clip_id": clip.id, "module_id": vcm.module_id,
                        "broken": broken["name"],
                        "error": {"code": broken["code"],
                                  "message": broken["message"]},
                        "hint": "codevideo(action=build/validate) or register the module",
                    })
                else:
                    issues.append({
                        "severity": "block", "code": "VCM_MODULE_MISSING",
                        "clip_id": clip.id, "module_id": vcm.module_id,
                        "hint": "codevideo(action=build/validate) or register the module",
                    })
                continue
            if _module_hash_key(vcm.module_hash) not in {
                    _module_hash_key(digest) for digest in available}:
                issue = {
                    "severity": "block", "code": "VCM_HASH_MISMATCH",
                    "clip_id": clip.id, "module_id": vcm.module_id,
                    "expected": vcm.module_hash, "available": sorted(available),
                }
                if broken_by_id:
                    issue["broken"] = sorted(broken_by_id)
                issues.append(issue)

    return issues, {"modules": len(entries), "valid_modules": valid_modules,
                    "invalid_modules": invalid_modules, "issues": issues,
                    "skipped_disabled_vcm_clips": skipped_disabled}


def project_health(s: Settings, project_id: str) -> dict:
    """Read-only project checkup: offline assets, probe errors, dangling refs,
    VCM modules, missing exports, revision count. No repairs (relink/package do that)."""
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
    vcm_issues, codevideo = _vcm_health(s, p, project_id)
    issues.extend(vcm_issues)
    root = s.project_dir(project_id)
    has_export = any((root / "exports").glob("*.mp4")) if (root / "exports").exists() else False
    from vidcraft.storage.store import list_revisions

    return {"project_id": project_id, "revision": p.revision,
            "issues": issues, "issue_count": len(issues),
            "assets": len(manifest), "has_export": has_export,
            "revisions": len(list_revisions(s, project_id)),
            "codevideo": codevideo}


def retarget_project(s: Settings, project_id: str, profile: str, *,
                     base_revision: int | None = None, dry_run: bool = False) -> dict:
    """Switch output canvas/profile. Same-FPS only (P0 scope); frame counts
    are untouched, overlays/titles keep timeline positions."""
    from vidcraft.app.projects import _formats
    from vidcraft.domain.models import Canvas
    from vidcraft.storage.store import save_revision

    fmts = _formats()
    if profile not in fmts:
        raise err("SCHEMA", f"Unknown profile {profile}",
                  location={"profile": profile},
                  suggestions=[{"profile": k} for k in sorted(fmts)][:5])
    f = fmts[profile]
    canvas = Canvas(width=int(f.get("width", 1080)), height=int(f.get("height", 1080)))
    with project_lock(s, project_id):
        try:
            p = load_project(s, project_id)
        except FileNotFoundError:
            raise err("NOT_FOUND", f"Project {project_id} not found",
                      location={"project_id": project_id}) from None
        require_revision(project_id, p.revision, base_revision)
        if (int(f.get("fps_num", 30)), int(f.get("fps_den", 1))) != (
                p.timebase.fps_num, p.timebase.fps_den):
            raise err("UNSUPPORTED", "Retarget requires a profile with the same frame rate",
                      location={"profile": profile},
                      details={"timebase": p.timebase.model_dump()})
        changed = p.profile_id != profile or p.canvas != canvas
        target_revision = p.revision + int(changed)
        report = {"project_id": project_id, "revision": p.revision,
                  "profile_from": p.profile_id, "profile_to": profile,
                  "canvas_from": [p.canvas.width, p.canvas.height],
                  "canvas_to": [canvas.width, canvas.height],
                  "dry_run": dry_run, "changed": changed,
                  "would_be_revision": target_revision}
        if changed and not dry_run:
            p.canvas = canvas
            p.profile_id = profile
            p.revision = target_revision
            save_revision(s, p)
            report["revision"] = p.revision
        return report

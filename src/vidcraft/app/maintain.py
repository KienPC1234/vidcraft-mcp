"""Project maintenance: relink, package, cleanup, health, retarget."""
from __future__ import annotations

import json
import os
import tempfile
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
from vidcraft.storage.store import load_project, read_manifest, sha256_file

REPORT_SCHEMA_VERSION = "1.0"


def _recorded_asset_filename(info: dict[str, Any]) -> str:
    raw = str(info.get("source_path") or info.get("path") or info.get("rel") or "")
    return Path(raw).name if raw else ""


def missing_media_report(s: Settings, project_id: str, *,
                         manifest: dict[str, dict] | None = None) -> dict:
    """Structured report of manifest assets whose bytes are not on disk."""
    try:
        project = load_project(s, project_id)
    except FileNotFoundError:
        raise err("NOT_FOUND", f"Project {project_id} not found",
                  location={"project_id": project_id}) from None
    items_manifest = manifest if manifest is not None else get_assets_manifest(s, project_id)
    missing: list[dict[str, Any]] = []
    copy_missing = link_missing = 0
    for aid in sorted(items_manifest):
        info = items_manifest[aid]
        resolved = _resolve_asset(s, project_id, info)
        if resolved.is_file():
            continue
        mode = str(info.get("media_mode", "copy"))
        if mode == "link":
            link_missing += 1
        else:
            copy_missing += 1
        missing.append({
            "asset_id": aid,
            "kind": info.get("kind", "unknown"),
            "media_mode": mode,
            "filename": _recorded_asset_filename(info),
            "recorded_path": str(info.get("source_path") or info.get("path") or ""),
            "relative_path": str(info.get("rel") or ""),
            "expected_sha256": str(info.get("sha256") or ""),
            "expected_size": int(info.get("size") or 0),
            "status": "missing",
            "reason": "file_not_found",
            "relinkable": True,
            "probe_error": str(info.get("probe_error") or "")[:200],
        })
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "project_id": project_id,
        "revision": project.revision,
        "status": "ok" if not missing else "missing_media",
        "count": len(missing),
        "assets_total": len(items_manifest),
        "copy_missing": copy_missing,
        "link_missing": link_missing,
        "missing": missing,
    }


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
    relinked_details: list[dict[str, Any]] = []
    mismatch_details: list[dict[str, Any]] = []
    candidates: dict[str, Path] = {}
    for aid in sorted(manifest):
        info = manifest[aid]
        if _resolve_asset(s, project_id, info).is_file():
            continue
        target = Path(info.get("source_path", "")).name or Path(info.get("path", "")).name
        size = int(info.get("size", 0))
        want = str(info.get("sha256", "") or "")
        found, mismatched = _search_file_verified(roots, target, size, want)
        if found is None:
            if mismatched:
                hash_mismatch.append(aid)
                mismatch_details.append({
                    "asset_id": aid,
                    "filename": target,
                    "expected_sha256": want,
                    "reason": "sha256_mismatch",
                })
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
            for aid in sorted(candidates):
                found = candidates[aid]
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
                        mismatch_details.append({
                            "asset_id": aid,
                            "filename": _recorded_asset_filename(info),
                            "expected_sha256": want,
                            "reason": "sha256_mismatch_after_copy",
                        })
                        still_missing.append(aid)
                        continue
                else:
                    info["path"] = str(found)
                    info["source_path"] = str(found)
                relinked.append(aid)
                relinked_details.append({
                    "asset_id": aid,
                    "media_mode": info.get("media_mode", "copy"),
                    "resolved_path": str(_resolve_asset(s, project_id, info)),
                    "sha256": str(info.get("sha256") or ""),
                })
            if relinked:
                save_assets_manifest(s, project_id, current)
    missing_after = missing_media_report(s, project_id)
    if still_missing:
        status = "partial" if relinked else "missing"
    elif relinked:
        status = "relinked"
    else:
        status = "ok"
    report: dict[str, Any] = {
        "schema_version": REPORT_SCHEMA_VERSION,
        "project_id": project_id,
        "status": status,
        "relinked": relinked,
        "still_missing": still_missing,
        "relinked_details": relinked_details,
        "missing_media": missing_after["missing"],
        "summary": {
            "relinked": len(relinked),
            "still_missing": len(still_missing),
            "hash_mismatch": len(set(hash_mismatch)),
            "missing_after": missing_after["count"],
            "search_roots": len(roots),
        },
    }
    if hash_mismatch:
        report["hash_mismatch"] = sorted(set(hash_mismatch))
        report["hash_mismatch_details"] = sorted(
            {item["asset_id"]: item for item in mismatch_details}.values(),
            key=lambda item: item["asset_id"],
        )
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


def _open_regular_nofollow(path: Path):
    """Open a regular file without following a final-component symlink."""
    import stat as _stat

    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags)
    try:
        if not _stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("not a regular file")
    except Exception:
        os.close(fd)
        raise
    return os.fdopen(fd, "rb")


def package_project(s: Settings, project_id: str, dest: str = "", *,
                    base_revision: int | None = None,
                    include_sources: bool = False) -> dict:
    """Zip a portable project (excludes rebuildable caches).

    An explicit ``dest`` is resolved and must sit inside the approved
    roots (Wave 1 B1) — otherwise ``../evil.zip`` or an absolute path
    outside the workspace would let an agent write an arbitrary zip.
    The default stays ``<workspace>/<id>.zip`` next to the project dir.
    ``include_sources`` optionally bundles referenced external source files
    (never external directories, dependencies, credentials or model weights).
    """
    from vidcraft.app.interop import (
        package_path_exclusion,
        packaging_source_entry,
        safe_archive_filename,
        safe_archive_segment,
    )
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
    skipped_cache = skipped_links = skipped_excluded = 0
    archive_names: dict[str, str] = {"vidcraft-handoff.json".casefold(): "vidcraft-handoff.json"}
    source_plans: dict[str, dict[str, dict[str, Any]]] = {}
    for pid in sorted(closure):
        plans: dict[str, dict[str, Any]] = {}
        for aid, meta in manifests[pid].items():
            plan = packaging_source_entry(s, pid, meta,
                                          include_sources=include_sources)
            if plan is not None:
                plans[aid] = plan
        source_plans[pid] = plans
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
                linked_by_path: dict[Path, list[tuple[str, dict[str, Any]]]] = {}
                for aid, plan in source_plans[pid].items():
                    if plan.get("in_project_folder") and plan.get("resolved_path"):
                        try:
                            key = Path(str(plan["resolved_path"])).resolve()
                        except OSError:
                            continue
                        linked_by_path.setdefault(key, []).append((aid, plan))
                project_meta = read_manifest(s, pid) or {}
                protected_rels: set[str] = set()
                for section in ("variants", "snapshots"):
                    entries = project_meta.get(section)
                    if not isinstance(entries, dict):
                        continue
                    for meta in entries.values():
                        if not isinstance(meta, dict) or not meta.get("file"):
                            continue
                        raw = str(meta["file"]).replace("\\", "/")
                        rel_path = Path(raw)
                        if rel_path.is_absolute() or ".." in rel_path.parts:
                            continue
                        normalized = rel_path.as_posix()
                        protected_rels.add(normalized)
                        # A symlinked parent directory is skipped by rglob without
                        # visiting the leaf, so inspect every component explicitly.
                        cur = folder
                        for part in rel_path.parts:
                            cur = cur / part
                            if cur.is_symlink():
                                raise err(
                                    "MEDIA",
                                    "Variant/snapshot metadata references a symlink; "
                                    "package would not be portable",
                                    location={"project_id": pid, "path": normalized})
                for p in sorted(folder.rglob("*")):
                    rel = p.relative_to(folder)
                    if p.is_symlink() and rel.as_posix() in protected_rels:
                        raise err("MEDIA",
                                  "Variant/snapshot metadata references a symlink; package would not be portable",
                                  location={"project_id": pid, "path": rel.as_posix()})
                    if p.is_symlink() or not p.resolve().is_relative_to(folder):
                        skipped_links += 1
                        continue
                    if not p.is_file() or p == out or p == staging or rel.as_posix() == "vidcraft-handoff.json":
                        continue
                    exclusion = package_path_exclusion(rel)
                    if exclusion == "cache":
                        skipped_cache += 1
                        continue
                    if exclusion == "excluded":
                        skipped_excluded += 1
                        continue
                    if p.suffix == ".tmp":
                        skipped_cache += 1
                        continue
                    arc = (prefix / rel).as_posix()
                    if not all(_portable_archive_part(part) for part in arc.split("/")):
                        raise err("MEDIA",
                                  "Project path is not portable in a package archive",
                                  location={"project_id": pid, "path": rel.as_posix()})
                    folded_arc = arc.casefold()
                    other_arc = archive_names.get(folded_arc)
                    if other_arc is not None and other_arc != arc:
                        raise err("MEDIA",
                                  "Project paths collide on case-insensitive filesystems",
                                  location={"project_id": pid, "path": rel.as_posix(),
                                            "other": other_arc})
                    archive_names[folded_arc] = arc
                    p_res = p.resolve()
                    records = source_records.get(p_res)
                    linked = linked_by_path.get(p_res, [])
                    if records or linked:
                        digest = sha256()
                        with z.open(arc, "w", force_zip64=True) as entry_fp, \
                                _open_regular_nofollow(p) as source_fp:
                            for chunk in iter(lambda: source_fp.read(1024 * 1024), b""):
                                digest.update(chunk)
                                entry_fp.write(chunk)
                        actual = digest.hexdigest()
                        for entry in records or []:
                            if entry["sha256"] and entry["sha256"] != actual:
                                raise err("MEDIA", "Original changed since ingest",
                                          location={"project_id": pid, "filename": p.name})
                            entry.update(sha256=actual, archive_path=arc)
                        for linked_aid, plan in linked:
                            expected = str(plan.get("source_sha256") or "")
                            if expected and actual != expected:
                                raise err("MEDIA", "External source changed since it was linked",
                                          location={"project_id": pid, "asset_id": linked_aid,
                                                    "filename": p.name})
                            plan["_archived_arc"] = arc
                    else:
                        z.write(p, arc)
                handoff_sources: dict[str, dict[str, Any]] = {}
                for aid, plan in sorted(source_plans[pid].items()):
                    out_plan = {k: v for k, v in plan.items()
                                if k not in ("_path", "resolved_path", "_archived_arc")}
                    if plan.get("in_project_folder"):
                        archived_arc = plan.get("_archived_arc")
                        if archived_arc:
                            out_plan["included"] = True
                            out_plan["archive_path"] = str(archived_arc)
                            out_plan["reason"] = ""
                        else:
                            out_plan["included"] = False
                            out_plan["archive_path"] = None
                            out_plan["reason"] = out_plan.get("reason") or "source_not_in_archive"
                    elif plan.get("included") and isinstance(plan.get("_path"), Path):
                        sp = plan["_path"]
                        safe_aid = safe_archive_segment(aid)
                        safe_name = safe_archive_filename(sp.name)
                        arc = (prefix / "sources" / safe_aid / safe_name).as_posix()
                        if not all(_portable_archive_part(part) for part in arc.split("/")):
                            raise err("MEDIA",
                                      "External source archive path is not portable",
                                      location={"project_id": pid, "asset_id": aid})
                        folded_arc = arc.casefold()
                        other_arc = archive_names.get(folded_arc)
                        if other_arc is not None and other_arc != arc:
                            raise err("MEDIA",
                                      "External source archive path collides on "
                                      "case-insensitive filesystems",
                                      location={"project_id": pid, "asset_id": aid,
                                                "other": other_arc})
                        archive_names[folded_arc] = arc
                        expected = str(plan.get("source_sha256") or "")
                        digest = sha256()
                        with z.open(arc, "w", force_zip64=True) as entry_fp, \
                                _open_regular_nofollow(sp) as source_fp:
                            for chunk in iter(lambda: source_fp.read(1024 * 1024), b""):
                                digest.update(chunk)
                                entry_fp.write(chunk)
                        if expected and digest.hexdigest() != expected:
                            raise err("MEDIA", "External source changed since it was linked",
                                      location={"project_id": pid, "asset_id": aid,
                                                "filename": sp.name})
                        out_plan["archive_path"] = arc
                        out_plan["included"] = True
                    handoff_sources[aid] = out_plan
                    source_plans[pid][aid] = out_plan
                if handoff_sources:
                    handoff["projects"][pid]["external_sources"] = handoff_sources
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
    portable = validate_project_portable(s, project_id)
    package_check = dict(validate_package(out))
    package_check.pop("handoff", None)
    included_sources = [
        {"project_id": pid, "asset_id": aid,
         "archive_path": plan.get("archive_path"),
         "application": plan.get("application", ""),
         "source_kind": plan.get("source_kind", "")}
        for pid, plans in sorted(source_plans.items())
        for aid, plan in sorted(plans.items())
        if plan.get("included") and plan.get("archive_path")
    ]
    skipped_sources = [
        {"project_id": pid, "asset_id": aid, "reason": plan.get("reason", ""),
         "application": plan.get("application", ""),
         "source_kind": plan.get("source_kind", "")}
        for pid, plans in sorted(source_plans.items())
        for aid, plan in sorted(plans.items())
        if plan and not (plan.get("included") and plan.get("archive_path"))
    ]
    return {"package": str(out), "bytes": out.stat().st_size,
            "revision": project.revision,
            "linked_asset_ids": [aid for aid, info in manifests[project_id].items()
                                 if info.get("media_mode") == "link"],
            "handoff": handoff,
            "portable_validation": portable,
            "package_validation": package_check,
            "included_sources": included_sources,
            "skipped_sources": skipped_sources,
            "skipped_links": skipped_links, "skipped_cache_files": skipped_cache,
            "skipped_excluded_files": skipped_excluded}


def delivery_report(s: Settings, project_id: str, profile: str = "") -> dict:
    """Structured delivery/safe-zone report for a project or target profile."""
    from vidcraft.app.projects import _formats

    try:
        project = load_project(s, project_id)
    except FileNotFoundError:
        raise err("NOT_FOUND", f"Project {project_id} not found",
                  location={"project_id": project_id}) from None
    formats = _formats()
    selected_name = profile or project.profile_id
    if selected_name not in formats:
        raise err(
            "SCHEMA",
            f"Unknown profile {selected_name}",
            location={"profile": selected_name},
            suggestions=[{"profile": key} for key in sorted(formats)][:8],
        )
    profile_data = formats[selected_name] or {}
    width = int(profile_data.get("width", project.canvas.width))
    height = int(profile_data.get("height", project.canvas.height))
    fps_num = int(profile_data.get("fps_num", project.timebase.fps_num))
    fps_den = int(profile_data.get("fps_den", project.timebase.fps_den))
    raw_safe = profile_data.get("safe")
    safe: dict[str, Any] = raw_safe if isinstance(raw_safe, dict) else {}
    platform_profiles: dict[str, Any] = {}
    for name in sorted(formats):
        raw = formats[name] or {}
        if raw.get("platform") or name in (
                "tiktok_vertical", "youtube_shorts", "instagram_reels"):
            platform_profiles[name] = {
                "platform": raw.get("platform", name),
                "canvas": {"width": int(raw.get("width", 0)),
                           "height": int(raw.get("height", 0))},
                "timebase": {"fps_num": int(raw.get("fps_num", 30)),
                             "fps_den": int(raw.get("fps_den", 1))},
                "safe": raw.get("safe") or {},
                "delivery": raw.get("delivery") or {},
            }
    canvas_match = (project.canvas.width, project.canvas.height) == (width, height)
    timebase_match = (project.timebase.fps_num, project.timebase.fps_den) == (fps_num, fps_den)
    missing = missing_media_report(s, project_id)
    warnings: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = [
        {"name": "canvas", "ok": canvas_match,
         "project": [project.canvas.width, project.canvas.height],
         "profile": [width, height]},
        {"name": "timebase", "ok": timebase_match,
         "project": [project.timebase.fps_num, project.timebase.fps_den],
         "profile": [fps_num, fps_den]},
        {"name": "safe_zone_defined",
         "ok": all(key in safe for key in ("top", "bottom", "left", "right")),
         "safe_zone": safe},
        {"name": "timeline_non_empty", "ok": project.duration_frames() > 0,
         "duration_frames": project.duration_frames()},
        {"name": "media_present", "ok": missing["count"] == 0,
         "missing_count": missing["count"]},
    ]
    for track in project.tracks:
        if track.type != "text":
            continue
        for clip in track.clips:
            if not clip.enabled or not clip.text:
                continue
            lines = clip.text.split("\n")
            if len(lines) > 3 or any(len(line) > 60 for line in lines):
                warnings.append({
                    "code": "TEXT_OVERFLOW_RISK",
                    "clip_id": clip.id,
                    "track_id": track.id,
                    "message": "caption may exceed platform safe area/line length",
                })
    export_ready = bool(project.duration_frames() > 0 and missing["count"] == 0)
    if not canvas_match:
        warnings.append({
            "code": "PROFILE_CANVAS_MISMATCH",
            "message": f"project canvas {project.canvas.width}x{project.canvas.height} "
                       f"differs from {selected_name} {width}x{height}",
            "suggestion": "project_maintain(retarget) or package this profile as a variant",
        })
    status = "blocked" if not export_ready else ("warnings" if warnings else "ok")
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "project_id": project_id,
        "revision": project.revision,
        "status": status,
        "profile": selected_name,
        "platform": profile_data.get("platform", ""),
        "canvas": {"width": width, "height": height},
        "timebase": {"fps_num": fps_num, "fps_den": fps_den},
        "safe_zone": safe,
        "delivery": profile_data.get("delivery") or {},
        "platform_profiles": platform_profiles,
        "checks": checks,
        "warnings": warnings,
        "export_ready": export_ready,
        "missing_media": missing["missing"],
    }


def validate_project_portable(s: Settings, project_id: str) -> dict:
    """Read-only portability check of a project folder before/after handoff."""
    root = s.project_dir(project_id)
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = []
    try:
        resolved_root = root.resolve()
        expected = (s.data_dir.resolve() / project_id)
        root_ok = resolved_root == expected
    except Exception:  # noqa: BLE001
        root_ok = False
        resolved_root = root
    checks.append({"name": "folder_inside_workspace", "ok": root_ok})
    if not root_ok:
        errors.append({
            "code": "PROJECT_FOLDER_ESCAPE",
            "message": "project folder resolves outside its workspace location",
        })
    manifest_file = resolved_root / ".vidcraft" / "project.json"
    checks.append({"name": "manifest_present", "ok": manifest_file.is_file()})
    manifest: dict[str, Any] = {}
    if not manifest_file.is_file():
        errors.append({"code": "MANIFEST_MISSING",
                       "message": ".vidcraft/project.json is missing"})
    else:
        try:
            loaded_manifest = read_manifest(s, project_id)
            if not isinstance(loaded_manifest, dict) or not loaded_manifest:
                errors.append({"code": "MANIFEST_INVALID",
                               "message": ".vidcraft/project.json is empty or invalid"})
            else:
                manifest = loaded_manifest
        except Exception as exc:  # noqa: BLE001
            errors.append({"code": "MANIFEST_INVALID", "message": str(exc)[:200]})
    project: Project | None = None
    try:
        project = load_project(s, project_id)
        checks.append({"name": "timeline_loadable", "ok": True,
                       "revision": project.revision})
    except Exception as exc:  # noqa: BLE001
        checks.append({"name": "timeline_loadable", "ok": False})
        errors.append({"code": "TIMELINE_INVALID", "message": str(exc)[:200]})
    assets_manifest = get_assets_manifest(s, project_id)
    missing = missing_media_report(s, project_id, manifest=assets_manifest)
    for item in missing["missing"]:
        if item["media_mode"] == "link":
            warnings.append({
                "code": "LINKED_MEDIA_EXTERNAL",
                "asset_id": item["asset_id"],
                "message": "linked footage is external to the portable folder; "
                           "relink in the receiving workspace",
                "hint": "project_maintain(relink)",
            })
        else:
            errors.append({
                "code": "MISSING_COPY_ASSET",
                "asset_id": item["asset_id"],
                "message": f"portable copy-mode asset {item['asset_id']} is missing",
            })
    for aid, info in sorted(assets_manifest.items()):
        if str(info.get("media_mode", "copy")) != "copy":
            continue
        resolved = _resolve_asset(s, project_id, info)
        if resolved.is_file():
            try:
                inside = resolved.resolve().is_relative_to(resolved_root)
            except Exception:  # noqa: BLE001
                inside = False
            if not inside:
                errors.append({
                    "code": "COPY_ASSET_OUTSIDE_PROJECT",
                    "asset_id": aid,
                    "message": "copy-mode asset resolves outside the project folder",
                })
    from vidcraft.app.interop import external_source_status

    linked_status = external_source_status(s, project_id)
    for item in linked_status["items"]:
        status = str(item.get("status", ""))
        if status in ("CURRENT", "UNLINKED"):
            continue
        warnings.append({
            "code": f"EXTERNAL_{status}",
            "asset_id": item["asset_id"],
            "message": "External source/artifact needs attention; rendered artifacts stay usable when present",
            "status": status,
            "diagnostics": item.get("diagnostics", []),
        })
    if linked_status["items"]:
        checks.append({"name": "external_sources_checked", "ok": True,
                       "linked": len(linked_status["items"])})
    def _portable_member(rel: str) -> tuple[bool, bool]:
        """Return (usable, symlinked) for a manifest-referenced relative path."""
        if not rel or Path(rel).is_absolute():
            return False, False
        cur = resolved_root
        for part in Path(rel).parts:
            cur = cur / part
            if cur.is_symlink():
                return False, True
        return cur.is_file() and cur.resolve().is_relative_to(resolved_root), False

    raw_variants = manifest.get("variants")
    variants: dict[str, Any] = raw_variants if isinstance(raw_variants, dict) else {}
    for name, meta in sorted(variants.items()):
        rel = str(meta.get("file") or "") if isinstance(meta, dict) else ""
        ok, symlinked = _portable_member(rel)
        checks.append({"name": f"variant:{name}", "ok": ok})
        if not ok:
            errors.append({
                "code": "VARIANT_SYMLINK_NOT_PORTABLE" if symlinked else "VARIANT_MISSING",
                "variant": name,
                "message": (f"variant {name!r} targets a symlink that is not packaged portably"
                            if symlinked else
                            f"variant metadata for {name!r} points at a missing/invalid file"),
            })
    raw_snapshots = manifest.get("snapshots")
    snapshots: dict[str, Any] = raw_snapshots if isinstance(raw_snapshots, dict) else {}
    for name, meta in sorted(snapshots.items()):
        rel = str(meta.get("file") or "") if isinstance(meta, dict) else ""
        ok, symlinked = _portable_member(rel)
        checks.append({"name": f"snapshot:{name}", "ok": ok})
        if not ok:
            errors.append({
                "code": "SNAPSHOT_SYMLINK_NOT_PORTABLE" if symlinked else "SNAPSHOT_MISSING",
                "snapshot": name,
                "message": (f"snapshot {name!r} targets a symlink that is not packaged portably"
                            if symlinked else
                            f"snapshot metadata for {name!r} points at a missing/invalid file"),
            })
    if resolved_root.exists():
        for p in resolved_root.rglob("*"):
            if p.is_symlink():
                warnings.append({
                    "code": "SYMLINK_SKIPPED_BY_HANDOFF",
                    "path": p.relative_to(resolved_root).as_posix(),
                    "message": "symlinks are skipped when packaging a portable handoff",
                })
    status = "invalid" if errors else ("warnings" if warnings else "ok")
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "project_id": project_id,
        "revision": project.revision if project is not None else None,
        "valid": not errors,
        "status": status,
        "errors": errors,
        "warnings": warnings,
        "checks": checks,
        "missing_media": missing["missing"],
    }


_WINDOWS_RESERVED_STEMS = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})
MAX_PACKAGE_MEMBERS = 20_000
MAX_PACKAGE_UNCOMPRESSED_BYTES = 2 * 1024 ** 3


_WINDOWS_INVALID_CHARS = frozenset('<>:"|?*')


def _portable_archive_part(part: str) -> bool:
    if part in ("", ".", "..") or part.endswith((".", " ")):
        return False
    if any(ch in _WINDOWS_INVALID_CHARS or ord(ch) < 32 for ch in part):
        return False
    stem = part.split(".")[0].upper()
    return stem not in _WINDOWS_RESERVED_STEMS


def _safe_zip_member_name(info: zipfile.ZipInfo) -> tuple[str | None, str | None]:
    raw_name = info.filename
    if not raw_name or raw_name.startswith("/") or "\\" in raw_name:
        return None, "unsafe_archive_path"
    name = raw_name
    is_dir = raw_name.endswith("/")
    if is_dir:
        # Directory entries are normal in archives produced by zip(1)/OS tools.
        name = raw_name[:-1]
        if not name or name.endswith("/"):
            return None, "unsafe_archive_path"
    mode = (info.external_attr >> 16) & 0o170000
    if mode == 0o120000:
        return None, "symlink_in_archive"
    parts = name.split("/")
    if any(part in ("", ".", "..") for part in parts[:-1]):
        return None, "archive_path_traversal"
    if parts[-1] in (".", "..") or not all(_portable_archive_part(part) for part in parts):
        return None, "unsafe_archive_path"
    return name, None


def validate_package(package_path: str | Path) -> dict[str, Any]:
    """Validate a packaged handoff ZIP without extracting it."""
    path = Path(package_path).expanduser()
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    projects_report: dict[str, Any] = {}
    handoff: dict[str, Any] = {}
    if not path.is_file():
        raise err("NOT_FOUND", f"Package {path} not found", location={"path": str(path)})
    if not zipfile.is_zipfile(path):
        errors.append({"code": "PACKAGE_NOT_ZIP", "message": "file is not a readable ZIP archive"})
        return {
            "schema_version": REPORT_SCHEMA_VERSION,
            "package": str(path),
            "valid": False,
            "status": "invalid",
            "layout": "",
            "root_project_id": "",
            "project_ids": [],
            "projects": {},
            "errors": errors,
            "warnings": warnings,
            "handoff": handoff,
        }
    try:
        with zipfile.ZipFile(path, "r") as archive:
            infos = archive.infolist()
            cap_failed = False
            if len(infos) > MAX_PACKAGE_MEMBERS:
                errors.append({"code": "PACKAGE_TOO_MANY_ENTRIES",
                               "entries": len(infos), "limit": MAX_PACKAGE_MEMBERS})
                cap_failed = True
            total_uncompressed = sum(max(0, int(info.file_size)) for info in infos)
            if total_uncompressed > MAX_PACKAGE_UNCOMPRESSED_BYTES:
                errors.append({"code": "PACKAGE_TOO_LARGE",
                               "bytes": total_uncompressed,
                               "limit": MAX_PACKAGE_UNCOMPRESSED_BYTES})
                cap_failed = True
            if cap_failed:
                # Never decompress/CRC or hash members of an oversized archive.
                return {
                    "schema_version": REPORT_SCHEMA_VERSION,
                    "package": str(path),
                    "valid": False,
                    "status": "invalid",
                    "layout": "",
                    "root_project_id": "",
                    "project_ids": [],
                    "projects": {},
                    "errors": errors,
                    "warnings": warnings,
                    "handoff": handoff,
                }
            bad = archive.testzip()
            if bad is not None:
                errors.append({"code": "ZIP_CORRUPT", "member": bad,
                               "message": "ZIP CRC check failed"})
            names: dict[str, zipfile.ZipInfo] = {}
            folded_names: dict[str, str] = {}
            for info in infos:
                safe_name, problem = _safe_zip_member_name(info)
                if problem is not None:
                    errors.append({"code": "UNSAFE_ARCHIVE_ENTRY",
                                   "member": info.filename, "reason": problem})
                    continue
                assert safe_name is not None
                if safe_name in names:
                    errors.append({"code": "DUPLICATE_ARCHIVE_ENTRY",
                                   "member": safe_name})
                folded = safe_name.casefold()
                other = folded_names.get(folded)
                if other is not None and other != safe_name:
                    errors.append({"code": "ARCHIVE_CASE_COLLISION",
                                   "member": safe_name, "other": other})
                else:
                    folded_names[folded] = safe_name
                names[safe_name] = info
            if "vidcraft-handoff.json" not in names:
                errors.append({"code": "HANDOFF_MANIFEST_MISSING",
                               "message": "vidcraft-handoff.json is missing"})
            else:
                try:
                    loaded = json.loads(
                        archive.read("vidcraft-handoff.json").decode("utf-8"))
                    if isinstance(loaded, dict):
                        handoff = loaded
                    else:
                        errors.append({"code": "HANDOFF_MANIFEST_INVALID",
                                       "message": "handoff manifest is not an object"})
                except Exception as exc:  # noqa: BLE001
                    errors.append({"code": "HANDOFF_MANIFEST_INVALID",
                                   "message": str(exc)[:200]})
            layout = str(handoff.get("layout") or "")
            root_pid = str(handoff.get("root_project_id") or "")
            projects_meta = handoff.get("projects")
            if not isinstance(projects_meta, dict) or not projects_meta:
                if handoff:
                    errors.append({"code": "HANDOFF_PROJECTS_MISSING",
                                   "message": "handoff manifest has no projects"})
                projects_meta = {}
            if layout not in ("project", "workspace") and handoff:
                errors.append({"code": "HANDOFF_LAYOUT_INVALID",
                               "layout": layout,
                               "message": "layout must be project or workspace"})
            if layout == "project" and root_pid and list(projects_meta) != [root_pid] \
                    and set(projects_meta) != {root_pid}:
                warnings.append({"code": "BUNDLE_FLAG_MISMATCH",
                                 "message": "project layout contains multiple projects"})
            for pid, project_meta in sorted(projects_meta.items()):
                prefix = f"{pid}/" if layout == "workspace" else ""
                p_errors_before = len(errors)
                manifest_name = f"{prefix}.vidcraft/project.json"
                timeline_name = f"{prefix}.vidcraft/timeline.json"
                if manifest_name not in names:
                    errors.append({"code": "PROJECT_MANIFEST_MISSING",
                                   "project_id": pid, "member": manifest_name})
                else:
                    try:
                        m = json.loads(archive.read(manifest_name).decode("utf-8"))
                        if not isinstance(m, dict) or not m:
                            errors.append({"code": "PROJECT_MANIFEST_INVALID",
                                           "project_id": pid})
                    except Exception as exc:  # noqa: BLE001
                        errors.append({"code": "PROJECT_MANIFEST_INVALID",
                                       "project_id": pid, "message": str(exc)[:200]})
                if timeline_name not in names:
                    errors.append({"code": "PROJECT_TIMELINE_MISSING",
                                   "project_id": pid, "member": timeline_name})
                else:
                    try:
                        Project.model_validate(
                            json.loads(archive.read(timeline_name).decode("utf-8")))
                    except Exception as exc:  # noqa: BLE001
                        errors.append({"code": "PROJECT_TIMELINE_INVALID",
                                       "project_id": pid, "message": str(exc)[:200]})
                assets_checked = 0
                assets = project_meta.get("assets") if isinstance(project_meta, dict) else None
                if not isinstance(assets, dict):
                    errors.append({"code": "HANDOFF_ASSETS_INVALID", "project_id": pid})
                    assets = {}
                for aid, entry in sorted(assets.items()):
                    assets_checked += 1
                    if not isinstance(entry, dict):
                        errors.append({"code": "HANDOFF_ASSET_INVALID",
                                       "project_id": pid, "asset_id": aid})
                        continue
                    linked = bool(entry.get("linked"))
                    arc = entry.get("archive_path")
                    expected = str(entry.get("sha256") or "")
                    if linked:
                        if arc:
                            warnings.append({
                                "code": "LINKED_ASSET_EMBEDDED",
                                "project_id": pid, "asset_id": aid,
                                "archive_path": arc,
                            })
                        continue
                    if not arc:
                        errors.append({
                            "code": "COPY_ASSET_NOT_PACKAGED",
                            "project_id": pid, "asset_id": aid,
                            "message": "copy-mode asset is missing from the handoff archive",
                        })
                        continue
                    arc_name = str(arc)
                    if arc_name not in names:
                        errors.append({
                            "code": "COPY_ASSET_ARCHIVE_ENTRY_MISSING",
                            "project_id": pid, "asset_id": aid,
                            "archive_path": arc_name,
                        })
                        continue
                    try:
                        digest = sha256()
                        with archive.open(arc_name, "r") as handle:
                            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                                digest.update(chunk)
                        actual = digest.hexdigest()
                        if expected and actual != expected.removeprefix("sha256:").lower():
                            errors.append({
                                "code": "COPY_ASSET_HASH_MISMATCH",
                                "project_id": pid, "asset_id": aid,
                                "archive_path": arc_name,
                                "expected": expected, "actual": actual,
                            })
                    except Exception as exc:  # noqa: BLE001
                        errors.append({
                            "code": "COPY_ASSET_UNREADABLE",
                            "project_id": pid, "asset_id": aid,
                            "archive_path": arc_name, "message": str(exc)[:200],
                        })
                sources_checked = 0
                external_sources = (project_meta.get("external_sources")
                                    if isinstance(project_meta, dict) else None)
                if isinstance(external_sources, dict):
                    for aid, srec in sorted(external_sources.items()):
                        sources_checked += 1
                        if not isinstance(srec, dict):
                            errors.append({"code": "EXTERNAL_SOURCE_ENTRY_INVALID",
                                           "project_id": pid, "asset_id": aid})
                            continue
                        included = bool(srec.get("included"))
                        arc = srec.get("archive_path")
                        expected = str(srec.get("source_sha256") or "")
                        if not included:
                            if arc:
                                errors.append({
                                    "code": "EXTERNAL_SOURCE_ARCHIVE_UNEXPECTED",
                                    "project_id": pid, "asset_id": aid,
                                    "archive_path": str(arc),
                                    "message": "source is marked not included but has an archive path",
                                })
                            continue
                        if not arc:
                            errors.append({"code": "EXTERNAL_SOURCE_ARCHIVE_MISSING",
                                           "project_id": pid, "asset_id": aid})
                            continue
                        arc_name = str(arc)
                        if arc_name not in names:
                            errors.append({"code": "EXTERNAL_SOURCE_ARCHIVE_ENTRY_MISSING",
                                           "project_id": pid, "asset_id": aid,
                                           "archive_path": arc_name})
                            continue
                        try:
                            digest = sha256()
                            with archive.open(arc_name, "r") as handle:
                                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                                    digest.update(chunk)
                            actual = digest.hexdigest()
                            if expected and actual != expected.removeprefix("sha256:").lower():
                                errors.append({
                                    "code": "EXTERNAL_SOURCE_HASH_MISMATCH",
                                    "project_id": pid, "asset_id": aid,
                                    "archive_path": arc_name,
                                    "expected": expected, "actual": actual,
                                })
                        except Exception as exc:  # noqa: BLE001
                            errors.append({"code": "EXTERNAL_SOURCE_UNREADABLE",
                                           "project_id": pid, "asset_id": aid,
                                           "archive_path": arc_name,
                                           "message": str(exc)[:200]})
                elif external_sources is not None:
                    errors.append({"code": "HANDOFF_EXTERNAL_SOURCES_INVALID",
                                   "project_id": pid})
                projects_report[pid] = {
                    "revision": project_meta.get("revision") if isinstance(project_meta, dict) else None,
                    "assets_checked": assets_checked,
                    "sources_checked": sources_checked,
                    "valid": len(errors) == p_errors_before,
                    "manifest_member": manifest_name,
                    "timeline_member": timeline_name,
                }
    except zipfile.BadZipFile as exc:
        errors.append({"code": "PACKAGE_NOT_ZIP", "message": str(exc)[:200]})
    valid = not errors
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "package": str(path),
        "valid": valid,
        "status": "ok" if valid and not warnings else ("warnings" if valid else "invalid"),
        "layout": str(handoff.get("layout") or ""),
        "root_project_id": str(handoff.get("root_project_id") or ""),
        "project_ids": sorted(projects_report),
        "projects": projects_report,
        "errors": errors,
        "warnings": warnings,
        "handoff": handoff,
    }


def import_package(s: Settings, package_path: str | Path, *,
                   project_id: str | None = None) -> dict[str, Any]:
    """Validate and safely extract a handoff ZIP into a fresh workspace."""
    from vidcraft.storage.project_id import validate_project_id

    path = Path(package_path).expanduser()
    report = validate_package(path)
    if not report["valid"]:
        raise err(
            "SCHEMA",
            "Package validation failed; refusing to import",
            location={"package": str(path)},
            details={"errors": report["errors"]},
        )
    handoff = report["handoff"]
    layout = report["layout"]
    root_pid = report["root_project_id"]
    projects_meta = handoff.get("projects") if isinstance(handoff.get("projects"), dict) else {}
    if layout == "workspace":
        target_pids = sorted(projects_meta)
    elif layout == "project":
        target_pids = [project_id or root_pid]
    else:
        raise err("SCHEMA", "Package has an unknown layout", location={"layout": layout})
    if not target_pids or any(not pid for pid in target_pids):
        raise err("SCHEMA", "Package has no importable project id", location={"package": str(path)})
    for pid in target_pids:
        validate_project_id(pid)
    existing = [pid for pid in target_pids if (s.data_dir / pid).exists()]
    if existing:
        raise err(
            "CONFLICT",
            f"Import would overwrite existing project folder(s): {', '.join(existing)}",
            location={"project_ids": existing},
            suggestions=[{"action": "choose a fresh workspace or remove the existing project"}],
        )
    s.data_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".vidcraft-import-", dir=s.data_dir) as tmp:
        staging = Path(tmp)
        try:
            with zipfile.ZipFile(path, "r") as archive:
                members = archive.infolist()
                if len(members) > MAX_PACKAGE_MEMBERS:
                    raise err("POLICY", "Archive has too many entries",
                              location={"package": str(path)})
                written_bytes = 0
                for info in members:
                    if info.is_dir():
                        continue
                    safe_name, _problem = _safe_zip_member_name(info)
                    if safe_name is None:
                        raise err("POLICY", "Unsafe archive entry during import",
                                  location={"member": info.filename})
                    if layout == "project":
                        rel = Path(target_pids[0]) / safe_name
                    else:
                        if safe_name == "vidcraft-handoff.json":
                            continue
                        rel = Path(safe_name)
                    dest = (staging / rel).resolve()
                    if not dest.is_relative_to(staging.resolve()):
                        raise err("POLICY", "Archive entry escapes import root",
                                  location={"member": info.filename})
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(info, "r") as src, dest.open("wb") as out:
                        for chunk in iter(lambda: src.read(1024 * 1024), b""):
                            written_bytes += len(chunk)
                            if written_bytes > MAX_PACKAGE_UNCOMPRESSED_BYTES:
                                raise err("POLICY", "Archive expands beyond the import size limit",
                                          location={"package": str(path)})
                            out.write(chunk)
            moved: list[Path] = []
            try:
                for pid in target_pids:
                    staged_project = staging / pid
                    if not staged_project.is_dir():
                        raise err("SCHEMA", f"Imported package is missing project {pid}",
                                  location={"project_id": pid})
                    target = s.data_dir / pid
                    os.replace(staged_project, target)
                    moved.append(target)
            except Exception:
                for target in moved:
                    import shutil

                    shutil.rmtree(target, ignore_errors=True)
                raise
        except Exception:
            raise
    opened: dict[str, Any] = {}
    from vidcraft.app.projects import open_project

    try:
        for pid in target_pids:
            opened[pid] = open_project(s, pid)
    except Exception:
        for pid in target_pids:
            import shutil

            shutil.rmtree(s.data_dir / pid, ignore_errors=True)
        raise
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "imported": True,
        "workspace": str(s.data_dir),
        "layout": layout,
        "root_project_id": root_pid,
        "project_ids": target_pids,
        "opened": opened,
        "validation": {key: value for key, value in report.items() if key != "handoff"},
    }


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
    # leftover atomic staging files from interrupted replace_asset writes
    revisions = root / "source" / "revisions"
    if revisions.is_dir():
        for p in revisions.rglob(".staging_*"):
            try:
                if p.is_file():
                    freed += p.stat().st_size
                    p.unlink()
                    removed += 1
            except OSError:
                continue
        for p in revisions.rglob(".*.tmp"):
            try:
                if p.is_file():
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

    from vidcraft.app.interop import external_source_status

    missing_report = missing_media_report(s, project_id, manifest=manifest)
    delivery = delivery_report(s, project_id)
    portable = validate_project_portable(s, project_id)
    external_sources = external_source_status(s, project_id)
    return {"project_id": project_id, "revision": p.revision,
            "issues": issues, "issue_count": len(issues),
            "status": "ok" if not issues else "issues",
            "assets": len(manifest), "has_export": has_export,
            "revisions": len(list_revisions(s, project_id)),
            "missing_media": missing_report["missing"],
            "missing_media_report": missing_report,
            "delivery": delivery,
            "portable_validation": portable,
            "external_sources": external_sources,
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

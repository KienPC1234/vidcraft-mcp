"""Linked external media sources and safe rendered-artifact replacement.

Phase 5A interoperability layer built on the existing asset manifest, project
lock, revision snapshots and content-addressed render caches.  External source
projects are data references only: nothing here launches an application,
executes a script or stores shell commands.
"""
from __future__ import annotations

import copy
import re
import shutil
import uuid
from fractions import Fraction
from pathlib import Path
from typing import Any

from vidcraft.app.assets import (
    _classify_extension,
    _resolve_asset,
    get_assets_manifest,
    save_assets_manifest,
)
from vidcraft.domain.errors import DomainError, err, require_revision
from vidcraft.media.compat import (
    TECHNICAL_KEYS,
    compare_technical,
    project_compatibility,
    report_from_record,
    technical_report,
    technical_verdict,
)
from vidcraft.platforms import replace_file
from vidcraft.settings import Settings, is_path_allowed
from vidcraft.storage.atomic import copy_file, write_bytes
from vidcraft.storage.locks import project_lock
from vidcraft.storage.store import load_project, save_revision, sha256_file

REPORT_SCHEMA_VERSION = "1.0"
_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_REPLACEABLE_KINDS = frozenset({"video", "image", "audio", "model_3d"})
_SOURCE_KINDS = frozenset({
    "external_project", "model_source", "image_sequence", "audio_script",
    "workflow", "design_project", "animation_source", "other",
})
#: Local executable names probed read-only with shutil.which.  This never
#: launches a tool and unknown/MCP-only applications report ``None``.
_APP_BINARIES: dict[str, tuple[str, ...]] = {
    "blender": ("blender",),
    "sculta": ("sculta",),
    "voxcpm": ("voxcpm", "voxcpm2"),
    "voxcpm2": ("voxcpm2", "voxcpm"),
    "comfyui": ("comfy",),
    "manim": ("manim",),
    "inkscape": ("inkscape",),
}
_SOURCE_IGNORED_NAMES = frozenset({
    "node_modules", ".venv", "venv", "__pycache__", ".git", ".hg", ".svn",
    ".env", ".env.local", "credentials.json", "secrets.json", "id_rsa",
    "id_ed25519", ".npmrc", ".netrc", ".git-credentials", ".ssh", ".aws",
    ".pypirc", ".docker", "secrets", "credentials",
})
_SOURCE_IGNORED_CASEFOLD = frozenset(n.casefold() for n in _SOURCE_IGNORED_NAMES)
_WINDOWS_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})
_SOURCE_IGNORED_SUFFIXES = frozenset({".pem", ".key", ".p12", ".pfx", ".safetensors",
                                      ".ckpt", ".pt", ".pth", ".onnx"})
PACKAGE_CACHE_DIRS = frozenset({"cache", "_segments", "proxies"})
PACKAGE_EXCLUDED_DIRS = PACKAGE_CACHE_DIRS | frozenset({
    "node_modules", ".venv", "venv", "__pycache__", ".git", ".hg", ".svn",
})
MAX_PACKAGE_SOURCE_BYTES = 128 * 1024 * 1024
_SAFE_ARCHIVE_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def package_path_exclusion(path: Path, *, relative_to: Path | None = None) -> str:
    """Classify a path against shared packaging exclusions.

    Returns ``"cache"`` (rebuildable cache), ``"excluded"`` (dependency/VCS/
    secret path) or ``""`` (allowed to be archived).
    """
    checked = path
    if relative_to is not None:
        try:
            checked = path.resolve().relative_to(relative_to.resolve())
        except (ValueError, OSError):
            checked = Path(path.name)
    parts = [part.casefold() for part in checked.parts]
    if any(part in PACKAGE_CACHE_DIRS for part in parts):
        return "cache"
    if any(part in PACKAGE_EXCLUDED_DIRS for part in parts):
        return "excluded"
    if any(part in _SOURCE_IGNORED_CASEFOLD or part.startswith(".env")
           for part in parts):
        return "excluded"
    if path.suffix.lower() in _SOURCE_IGNORED_SUFFIXES:
        return "excluded"
    return ""


def _is_portable_windows_name(raw: str) -> bool:
    """Reject trailing dot/space and Windows reserved device stems."""
    if not raw or raw.endswith((".", " ")):
        return False
    stem = raw.split(".")[0].upper()
    return stem not in _WINDOWS_RESERVED_NAMES


def safe_archive_segment(value: str) -> str:
    raw = str(value or "")
    if not _SAFE_ARCHIVE_SEGMENT.match(raw) or raw in (".", "..") or not _is_portable_windows_name(raw):
        raise err("POLICY", f"Unsafe identifier for package archive path: {value!r}",
                  location={"asset_id": value},
                  suggestions=[{"hint": "re-ingest the asset with a normal manifest id"}])
    return raw


def safe_archive_filename(value: str) -> str:
    raw = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "")).strip("._") or "source.bin"
    raw = raw[:128].rstrip(". ")
    if not raw or raw.endswith("."):
        raw = "source.bin"
    stem = raw.split(".")[0].upper()
    if stem in _WINDOWS_RESERVED_NAMES:
        raw = f"_{raw}"[:128].rstrip(". ") or "source.bin"
    return raw


def path_has_symlink(raw: Path, base: Path | None) -> bool:
    """True when the raw reference (before resolve) traverses a symlink."""
    if raw.is_symlink():
        return True
    if base is not None:
        cur = base
        for part in raw.parts:
            if part in ("", "."):
                continue
            if part == "..":
                cur = cur.parent
            else:
                cur = cur / part
            if cur.is_symlink():
                return True
        return False
    cur = Path(raw.anchor or "/")
    for part in raw.parts:
        if part in ("", ".", raw.anchor):
            continue
        cur = cur / part
        if cur.is_symlink():
            return True
    return False


def _reference_is_symlink(s: Settings, project_id: str, text: str) -> bool:
    try:
        raw = Path(text).expanduser()
    except Exception:  # noqa: BLE001
        return False
    if not raw.is_absolute():
        return path_has_symlink(raw, s.project_dir(project_id).resolve())
    for root in s.allowed_roots:
        try:
            rp = Path(root).resolve()
            rel = raw.relative_to(rp)
        except (ValueError, OSError):
            continue
        if path_has_symlink(rel, rp):
            return True
    return raw.is_symlink()


def _allowed_root_scope(s: Settings, path: Path) -> Path | None:
    resolved = path.resolve()
    for root in s.allowed_roots:
        try:
            rp = Path(root).resolve()
            resolved.relative_to(rp)
            return rp
        except (ValueError, OSError):
            continue
    return None


def _validate_token(value: str, field: str) -> str:
    raw = str(value or "").strip()
    if not raw or not _TOKEN_RE.match(raw):
        raise err("SCHEMA", f"{field} must be 1..64 letters/digits/._-",
                  location={field: value})
    return raw


def _detect_application(application: str) -> bool | None:
    names = _APP_BINARIES.get(application.lower())
    if not names:
        return None
    return any(shutil.which(name) for name in names)


def _resolve_source_reference(
    s: Settings,
    project_id: str,
    raw: str,
    *,
    require_exists: bool = True,
) -> tuple[str, Path]:
    """Resolve a source reference to (stored reference, resolved absolute).

    Relative references are confined to the project folder.  Absolute
    references must be regular files inside an approved root.  The stored
    form is a portable project-relative POSIX path when possible.
    """
    text = str(raw or "").strip()
    if not text or len(text) > 1024 or "\x00" in text or any(ord(c) < 32 for c in text):
        raise err("SCHEMA", "source_reference must be a non-empty path (<=1024 chars, no control characters)",
                  location={"source_reference": raw})
    try:
        candidate = Path(text).expanduser()
    except Exception:  # noqa: BLE001
        raise err("POLICY", f"source_reference is not a valid path: {raw!r}",
                  location={"source_reference": raw}) from None
    if _reference_is_symlink(s, project_id, text):
        raise err("POLICY", "source_reference must not be or traverse a symlink",
                  location={"source_reference": raw},
                  suggestions=[{"hint": "reference the real source file path"}])
    project_root = s.project_dir(project_id).resolve()
    if not candidate.is_absolute():
        try:
            resolved = (project_root / candidate).resolve()
        except Exception:  # noqa: BLE001
            raise err("POLICY", f"source_reference is not a valid path: {raw!r}",
                      location={"source_reference": raw}) from None
        if resolved != project_root and project_root not in resolved.parents:
            raise err("POLICY", "Relative source_reference escapes the project folder",
                      location={"source_reference": raw},
                      suggestions=[{"hint": "use a path under the project folder or an absolute path inside approved roots"}])
    else:
        try:
            resolved = candidate.resolve()
        except Exception:  # noqa: BLE001
            raise err("POLICY", f"source_reference is not a valid path: {raw!r}",
                      location={"source_reference": raw}) from None
        if not is_path_allowed(s, resolved):
            raise err("POLICY", f"source_reference outside approved roots: {raw}",
                      location={"source_reference": raw},
                      suggestions=[{"hint": "place the source in the workspace or set VIDCRAFT_ALLOWED_ROOTS"}])
    if require_exists:
        if not resolved.exists():
            raise err("NOT_FOUND", f"External source not found: {raw}",
                      location={"source_reference": raw})
        if not resolved.is_file():
            raise err("UNSUPPORTED", "External source must be a file (directories are not linked)",
                      location={"source_reference": raw},
                      suggestions=[{"hint": "link one editable source file per rendered artifact"}])
    try:
        relative = resolved.relative_to(project_root).as_posix()
    except ValueError:
        relative = ""
    stored = relative or str(resolved)
    return stored, resolved


def _locate_source(s: Settings, project_id: str, reference: str) -> tuple[str, Path | None, dict | None]:
    """Locate a stored source reference. Returns (state, path, diagnostic)."""
    text = str(reference or "")
    if not text or len(text) > 1024 or "\x00" in text:
        return "RELINK_REQUIRED", None, {
            "code": "SOURCE_REFERENCE_INVALID", "severity": "warn",
            "message": "Stored source_reference is empty or invalid"}
    try:
        candidate = Path(text).expanduser()
    except Exception:  # noqa: BLE001
        return "RELINK_REQUIRED", None, {
            "code": "SOURCE_REFERENCE_INVALID", "severity": "warn",
            "message": "Stored source_reference is not a valid path"}
    if _reference_is_symlink(s, project_id, text):
        return "RELINK_REQUIRED", None, {
            "code": "SOURCE_SYMLINK_REFUSED", "severity": "warn",
            "message": "External source reference is or traverses a symlink; relink the real file"}
    project_root = s.project_dir(project_id).resolve()
    if not candidate.is_absolute():
        try:
            resolved = (project_root / candidate).resolve()
        except Exception:  # noqa: BLE001
            return "RELINK_REQUIRED", None, {
                "code": "SOURCE_REFERENCE_INVALID", "severity": "warn",
                "message": "Stored source_reference cannot be resolved"}
        if resolved != project_root and project_root not in resolved.parents:
            return "RELINK_REQUIRED", None, {
                "code": "SOURCE_REFERENCE_ESCAPES_PROJECT", "severity": "warn",
                "message": "Stored relative source_reference escapes the project folder"}
    else:
        try:
            resolved = candidate.resolve()
        except Exception:  # noqa: BLE001
            return "RELINK_REQUIRED", None, {
                "code": "SOURCE_REFERENCE_INVALID", "severity": "warn",
                "message": "Stored source_reference cannot be resolved"}
    if not is_path_allowed(s, resolved):
        return "RELINK_REQUIRED", None, {
            "code": "SOURCE_OUTSIDE_ROOTS", "severity": "warn",
            "message": "External source lies outside the currently approved roots; relink it",
            "resolved_path": str(resolved)}
    if not resolved.exists():
        return "SOURCE_MISSING", resolved, {
            "code": "SOURCE_MISSING", "severity": "warn",
            "message": "Editable external source is missing; the rendered artifact remains usable",
            "resolved_path": str(resolved)}
    if not resolved.is_file():
        return "RELINK_REQUIRED", resolved, {
            "code": "SOURCE_NOT_A_FILE", "severity": "warn",
            "message": "External source reference is no longer a regular file",
            "resolved_path": str(resolved)}
    return "OK", resolved, None


def _artifact_state(
    s: Settings,
    project_id: str,
    asset_id: str,
    info: dict[str, Any],
    *,
    verify_hash: bool,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    expected_sha = str(info.get("sha256") or "")
    expected_size = int(info.get("size") or 0)
    diagnostics: list[dict[str, Any]] = []
    try:
        path = _resolve_asset(s, project_id, info)
    except DomainError as exc:
        path = None
        diagnostics.append({"code": "ARTIFACT_PATH_INVALID", "severity": "error",
                            "message": exc.payload.get("message", "invalid asset path")})
    exists = bool(path is not None and path.is_file())
    changed = False
    actual_sha = ""
    size = 0
    hash_verified = False
    if exists and path is not None:
        try:
            size = path.stat().st_size
        except OSError:
            exists = False
    if exists and path is not None:
        if expected_size and size != expected_size:
            changed = True
        if verify_hash and expected_sha:
            actual_sha = sha256_file(path)
            hash_verified = True
            changed = bool(expected_sha and actual_sha != expected_sha)
        elif changed and expected_sha:
            actual_sha = sha256_file(path)
            hash_verified = True
            changed = actual_sha != expected_sha
    if not exists:
        diagnostics.append({"code": "ARTIFACT_MISSING", "severity": "error",
                            "message": "Rendered artifact file is missing",
                            "asset_id": asset_id})
    elif changed:
        diagnostics.append({"code": "ARTIFACT_CHANGED", "severity": "warn",
                            "message": "Rendered artifact bytes no longer match the manifest hash",
                            "asset_id": asset_id})
    return {
        "exists": exists,
        "playable": exists,
        "matches_manifest": bool(exists and not changed),
        "changed": changed,
        "hash_verified": hash_verified,
        "expected_sha256": expected_sha,
        "actual_sha256": actual_sha,
        "size": size,
        "expected_size": expected_size,
        "path": str(path) if path is not None else "",
    }, diagnostics


def _source_state(
    s: Settings,
    project_id: str,
    rec: dict[str, Any],
    *,
    verify_hash: bool,
    check_application: bool,
) -> tuple[dict[str, Any], list[dict[str, Any]], str | None]:
    reference = str(rec.get("source_reference") or "")
    expected_sha = str(rec.get("source_sha256") or "")
    expected_size = int(rec.get("source_size") or 0)
    expected_mtime = int(rec.get("source_mtime_ns") or 0)
    diagnostics: list[dict[str, Any]] = []
    state, path, diag = _locate_source(s, project_id, reference)
    if diag:
        diagnostics.append(diag)
    exists = state == "OK"
    changed = False
    actual_sha = ""
    size = 0
    hash_verified = False
    if exists and path is not None:
        stat = None
        try:
            stat = path.stat()
            size = stat.st_size
        except OSError:
            exists = False
            state = "SOURCE_MISSING"
        if exists and stat is not None:
            if expected_sha:
                metadata_changed = (bool(expected_size) and size != expected_size) or (
                    bool(expected_mtime) and stat.st_mtime_ns != expected_mtime)
                if verify_hash or (metadata_changed and size <= 8 * 1024 * 1024):
                    actual_sha = sha256_file(path)
                    hash_verified = True
                    changed = actual_sha != expected_sha
                    if changed:
                        diagnostics.append({
                            "code": "SOURCE_CHANGED", "severity": "info",
                            "message": "Editable source changed since it was linked",
                            "source_revision": rec.get("source_revision", 1)})
                elif metadata_changed:
                    changed = True
                    diagnostics.append({
                        "code": "SOURCE_CHANGED", "severity": "info",
                        "message": "Editable source metadata changed since it was linked",
                        "verification": "size_mtime"})
            elif rec.get("source_size"):
                changed = bool(expected_size and size != expected_size)
                if changed:
                    diagnostics.append({
                        "code": "SOURCE_CHANGED", "severity": "info",
                        "message": "Editable source size changed since it was linked"})
            else:
                diagnostics.append({
                    "code": "SOURCE_NOT_FINGERPRINTED", "severity": "info",
                    "message": "External source has no fingerprint; change detection is unavailable"})
    detected: bool | None = None
    if check_application:
        detected = _detect_application(str(rec.get("application") or ""))
        if detected is False:
            diagnostics.append({
                "code": "APPLICATION_NOT_DETECTED", "severity": "info",
                "message": "External application executable was not found on PATH; "
                           "rendered artifact remains usable",
                "application": rec.get("application", ""),
                "check": "local_path_only"})
    editing_available = bool(exists and (detected is not False))
    return {
        "exists": exists,
        "state": state,
        "path": str(path) if path is not None else "",
        "reference": reference,
        "kind": rec.get("source_kind", ""),
        "application": rec.get("application", ""),
        "application_detected": detected,
        "application_check": "local_path_only" if check_application else "skipped",
        "editing_available": editing_available,
        "changed": changed,
        "hash_verified": hash_verified,
        "fingerprinted": bool(expected_sha),
        "expected_sha256": expected_sha,
        "actual_sha256": actual_sha,
        "size": size,
        "expected_size": expected_size,
        "revision": int(rec.get("source_revision") or 1),
    }, diagnostics, (None if state == "OK" else state)


def _source_status_entry(
    s: Settings,
    project_id: str,
    asset_id: str,
    info: dict[str, Any],
    *,
    verify_hash: bool = False,
    check_application: bool = True,
) -> dict[str, Any]:
    rec = info.get("external_source")
    if not isinstance(rec, dict):
        try:
            playable = _resolve_asset(s, project_id, info).is_file()
        except DomainError as exc:
            playable = False
            return {
                "asset_id": asset_id, "status": "UNLINKED",
                "artifact_playable": False,
                "diagnostics": [{"code": "ARTIFACT_PATH_INVALID", "severity": "error",
                                 "message": exc.payload.get("message", "invalid asset path")}],
            }
        return {
            "asset_id": asset_id, "status": "UNLINKED",
            "artifact_playable": playable,
            "diagnostics": [],
        }
    artifact, a_diag = _artifact_state(s, project_id, asset_id, info,
                                       verify_hash=verify_hash)
    source, s_diag, source_state = _source_state(
        s, project_id, rec, verify_hash=verify_hash,
        check_application=check_application)
    diagnostics = [*a_diag, *s_diag]
    if not artifact["exists"]:
        status = "ARTIFACT_MISSING"
    elif artifact["changed"]:
        status = "ARTIFACT_CHANGED"
    elif source_state == "RELINK_REQUIRED":
        status = "RELINK_REQUIRED"
    elif source_state == "SOURCE_MISSING":
        status = "SOURCE_MISSING"
    elif source["changed"]:
        status = "SOURCE_CHANGED"
    else:
        status = "CURRENT"
    return {
        "asset_id": asset_id,
        "status": status,
        "artifact": artifact,
        "artifact_playable": bool(artifact["exists"]),
        "source": source,
        "external_source": copy.deepcopy(rec),
        "diagnostics": diagnostics,
    }


def link_external_source(
    s: Settings,
    project_id: str,
    asset_id: str,
    *,
    source_reference: str,
    application: str,
    source_kind: str = "external_project",
    source_revision: int | None = None,
    fingerprint: bool = True,
) -> dict[str, Any]:
    """Associate one editable external source file with an existing artifact.

    Re-calling with a moved/changed reference relinks it and increments the
    stored source revision.  Only metadata is written; the artifact is never
    replaced and no external application is executed.
    """
    app = _validate_token(application, "application")
    kind = _validate_token(source_kind, "source_kind")
    if kind not in _SOURCE_KINDS:
        raise err("SCHEMA", f"Unsupported source_kind: {source_kind!r}",
                  location={"source_kind": source_kind},
                  suggestions=[{"source_kind": k} for k in sorted(_SOURCE_KINDS)])
    if source_revision is not None:
        try:
            source_revision = int(source_revision)
        except (TypeError, ValueError):
            raise err("SCHEMA", "source_revision must be a non-negative integer",
                      location={"source_revision": source_revision}) from None
        if source_revision < 0:
            raise err("SCHEMA", "source_revision must be a non-negative integer",
                      location={"source_revision": source_revision})
    try:
        load_project(s, project_id)
    except FileNotFoundError:
        raise err("NOT_FOUND", f"Project {project_id} not found",
                  location={"project_id": project_id}) from None
    stored_ref, resolved = _resolve_source_reference(s, project_id, source_reference)
    digest = sha256_file(resolved) if fingerprint else ""
    stat = resolved.stat()
    with project_lock(s, project_id):
        manifest = get_assets_manifest(s, project_id)
        info = manifest.get(asset_id)
        if info is None:
            raise err("NOT_FOUND", f"Asset {asset_id} not ingested",
                      location={"asset_id": asset_id})
        if info.get("kind") not in _REPLACEABLE_KINDS:
            raise err("UNSUPPORTED",
                      "External sources can only be linked to rendered video/image/audio/model assets",
                      location={"asset_id": asset_id, "kind": info.get("kind")})
        previous = info.get("external_source")
        prev = previous if isinstance(previous, dict) else {}
        prev_rev = int(prev.get("source_revision") or 0)
        same = bool(prev) and (
            str(prev.get("application")) == app
            and str(prev.get("source_kind")) == kind
            and str(prev.get("source_reference")) == stored_ref
            and str(prev.get("source_sha256") or "") == digest
            and int(prev.get("source_size") or 0) == stat.st_size
        )
        if same:
            new_rev = prev_rev or 1
            if source_revision is not None:
                new_rev = source_revision
            rec = dict(prev)
            rec["source_revision"] = new_rev
            rec["source_mtime_ns"] = stat.st_mtime_ns
            changed = rec != prev
        else:
            new_rev = (source_revision if source_revision is not None
                       else (prev_rev + 1 if prev_rev else 1))
            rec = {
                "schema_version": 1,
                "source_kind": kind,
                "application": app,
                "source_reference": stored_ref,
                "source_sha256": digest,
                "source_size": stat.st_size,
                "source_mtime_ns": stat.st_mtime_ns,
                "source_revision": new_rev,
                "artifact_role": "rendered_artifact",
            }
            changed = rec != prev
        if changed:
            info = dict(info)
            info["external_source"] = rec
            manifest[asset_id] = info
            save_assets_manifest(s, project_id, manifest)
        entry = _source_status_entry(s, project_id, asset_id, info)
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "project_id": project_id,
        "asset_id": asset_id,
        "changed": changed,
        "external_source": rec,
        "source_status": entry,
    }


def external_source_status(
    s: Settings,
    project_id: str,
    *,
    asset_ids: list[str] | None = None,
    verify_hash: bool = False,
) -> dict[str, Any]:
    try:
        project = load_project(s, project_id)
    except FileNotFoundError:
        raise err("NOT_FOUND", f"Project {project_id} not found",
                  location={"project_id": project_id}) from None
    manifest = get_assets_manifest(s, project_id)
    selected: list[str]
    if asset_ids:
        missing = [aid for aid in asset_ids if aid not in manifest]
        if missing:
            raise err("NOT_FOUND", f"Unknown asset(s): {', '.join(missing[:5])}",
                      location={"asset_ids": missing[:5]})
        selected = list(dict.fromkeys(asset_ids))
    else:
        selected = [aid for aid, info in manifest.items()
                    if isinstance(info.get("external_source"), dict)]
    items = [
        _source_status_entry(s, project_id, aid, manifest[aid], verify_hash=verify_hash)
        for aid in selected
    ]
    summary: dict[str, int] = {}
    for item in items:
        key = str(item["status"])
        summary[key] = summary.get(key, 0) + 1
    attention = any(item["status"] not in ("CURRENT", "UNLINKED") for item in items)
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "project_id": project_id,
        "revision": project.revision,
        "assets_total": len(manifest),
        "linked_count": sum(1 for info in manifest.values()
                            if isinstance(info.get("external_source"), dict)),
        "status": "attention" if attention else "ok",
        "summary": summary,
        "items": items,
    }


def _rev_int(value: Any) -> int | None:
    """Parse an asset_revision defensively; corrupt history entries are skipped."""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def _history_list(info: dict[str, Any]) -> list[Any]:
    """Return asset_history as a list; scalar/corrupt shapes are treated as empty."""
    history = info.get("asset_history")
    return list(history) if isinstance(history, (list, tuple)) else []


def _usage_index(project, asset_id: str) -> list[dict[str, Any]]:
    usages: list[dict[str, Any]] = []
    for track in project.tracks:
        for clip in track.clips:
            if clip.asset_id == asset_id:
                usages.append({
                    "role": "source", "clip_id": clip.id, "track_id": track.id,
                    "track_type": track.type, "start_frame": clip.start_frame,
                    "duration_frames": clip.duration_frames, "src_in": clip.src_in,
                    "src_out": clip.src_out, "src_rate_num": clip.src_rate_num,
                    "src_rate_den": clip.src_rate_den, "speed": clip.speed,
                    "speed_curve": copy.deepcopy(clip.speed_curve or []),
                    "speed_interp": clip.speed_interp,
                    "effects_count": len(clip.effects or []),
                })
            if clip.matte is not None and clip.matte.asset_id == asset_id:
                usages.append({
                    "role": "matte", "clip_id": clip.id, "track_id": track.id,
                    "track_type": track.type, "start_frame": clip.start_frame,
                    "duration_frames": clip.duration_frames, "src_in": clip.matte.src_in,
                    "mode": clip.matte.mode,
                })
            if clip.vcm is not None:
                for port, bound in sorted((clip.vcm.bindings or {}).items()):
                    if bound == asset_id:
                        usages.append({
                            "role": "vcm_binding", "clip_id": clip.id,
                            "track_id": track.id, "track_type": track.type,
                            "start_frame": clip.start_frame,
                            "duration_frames": clip.duration_frames, "port": port,
                            "module_id": clip.vcm.module_id,
                        })
    return usages


def _candidate_meta(s: Settings, path: Path, kind: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate a replacement candidate and return (manifest meta, report)."""
    report = technical_report(s, path, kind)
    if kind == "video":
        if not report.get("has_video") or int(report.get("width") or 0) <= 0:
            raise err("MEDIA", f"Video file contains no valid video stream: {path.name}",
                      location={"path": str(path)})
        if not str(report.get("vcodec") or "").strip():
            raise err("MEDIA", f"Video stream has no recognized codec: {path.name}",
                      location={"path": str(path)})
    elif kind == "audio":
        if not report.get("has_audio"):
            raise err("MEDIA", f"Audio file contains no valid audio stream: {path.name}",
                      location={"path": str(path)})
        if not str(report.get("acodec") or "").strip():
            raise err("MEDIA", f"Audio stream has no recognized codec: {path.name}",
                      location={"path": str(path)})
    meta = {k: v for k, v in report.items()
            if k in TECHNICAL_KEYS or k in ("extension", "container")}
    meta["kind"] = kind
    return meta, report


def _current_report(s: Settings, project_id: str, info: dict[str, Any],
                    kind: str) -> tuple[dict[str, Any], bool]:
    """Probe the current artifact; fall back to manifest metadata if unreadable."""
    report = report_from_record(info)
    readable = False
    try:
        path = _resolve_asset(s, project_id, info)
        if path.is_file():
            report = technical_report(s, path, kind)
            readable = True
    except Exception:  # noqa: BLE001 — corrupt/missing old artifact must not block review
        pass
    return report, readable


def _resolve_replacement_path(s: Settings, raw: str) -> Path:
    text = str(raw or "").strip()
    if not text or len(text) > 1024 or "\x00" in text or any(ord(c) < 32 for c in text):
        raise err("SCHEMA", "replacement_path must be a non-empty path (<=1024 chars)",
                  location={"replacement_path": raw})
    try:
        rp = Path(text).expanduser().resolve()
    except Exception:  # noqa: BLE001
        raise err("POLICY", f"replacement_path is not a valid path: {raw!r}",
                  location={"replacement_path": raw}) from None
    if not is_path_allowed(s, rp):
        raise err("POLICY", f"Replacement outside approved roots: {raw}",
                  location={"replacement_path": raw},
                  suggestions=[{"hint": "place the replacement in the workspace or set VIDCRAFT_ALLOWED_ROOTS"}])
    if not rp.is_file():
        raise err("NOT_FOUND", f"Replacement file not found: {raw}",
                  location={"replacement_path": raw})
    size = rp.stat().st_size
    if size <= 0:
        raise err("MEDIA", f"Replacement file is empty: {rp.name}",
                  location={"replacement_path": raw})
    if size / (1024 * 1024) > s.max_file_mb:
        raise err("POLICY", f"Replacement too large ({size / (1024 * 1024):.1f}MB > {s.max_file_mb}MB)",
                  location={"replacement_path": raw})
    return rp


def _required_source_usage(project, usages: list[dict[str, Any]],
                           kind: str) -> dict[str, Any]:
    """Compute frame/second requirements for clips that consume the asset."""
    proj_rate = Fraction(project.timebase.fps_num, project.timebase.fps_den)
    max_frames = 0
    max_seconds = Fraction(0, 1)
    has_video = False
    has_audio = False
    for usage in usages:
        role = usage["role"]
        if role == "vcm_binding":
            if usage.get("track_type") in ("video", "overlay"):
                has_video = True
            elif usage.get("track_type") == "audio":
                has_audio = True
            continue
        if role not in ("source", "matte"):
            continue
        if role == "matte":
            max_frames = max(max_frames, int(usage.get("src_in") or 0) +
                             (int(usage.get("duration_frames") or 0)))
            has_video = True
            continue
        src_in = int(usage.get("src_in") or 0)
        src_out = int(usage.get("src_out") or 0)
        dur = int(usage.get("duration_frames") or 0)
        if src_out > src_in:
            need = src_out
        else:
            need = src_in + dur
        try:
            src_rate = Fraction(int(usage.get("src_rate_num") or 30),
                                int(usage.get("src_rate_den") or 1))
        except (ValueError, ZeroDivisionError):
            src_rate = proj_rate
        from vidcraft.domain.timemap import consumed_src_frames

        try:
            consumed = consumed_src_frames(
                dur, float(usage.get("speed") or 1.0), proj_rate, src_rate,
                usage.get("speed_curve"), str(usage.get("speed_interp") or "linear"))
            need = max(need, src_in + int(-(-consumed // 1)))
        except Exception:  # noqa: BLE001 — conservative fallback to stored src_out
            pass
        max_frames = max(max_frames, need)
        if src_rate > 0:
            max_seconds = max(max_seconds, Fraction(need, 1) / src_rate)
        if usage.get("track_type") in ("video", "overlay"):
            has_video = True
        else:
            has_audio = True
    return {"max_source_frames": max_frames, "max_source_seconds": float(max_seconds),
            "has_video_usage": has_video, "has_audio_usage": has_audio}


def _available_video_frames(report: dict[str, Any]) -> int:
    n = int(report.get("nb_frames_int") or 0)
    if n > 0:
        return n
    try:
        n = int(str(report.get("nb_frames") or "0"))
    except (TypeError, ValueError):
        n = 0
    if n > 0:
        return n
    fps_num, fps_den = int(report.get("fps_num") or 0), int(report.get("fps_den") or 1)
    duration = float(report.get("duration") or 0)
    if fps_num > 0 and fps_den > 0 and duration > 0:
        return int(Fraction(str(duration)) * Fraction(fps_num, fps_den))
    return 0


def _evaluate_replacement(
    project,
    old_info: dict[str, Any],
    old_report: dict[str, Any],
    new_report: dict[str, Any],
    new_kind: str,
    diffs: dict[str, Any],
    usages: list[dict[str, Any]],
) -> dict[str, Any]:
    old_kind = str(old_info.get("kind") or "")
    conflicts: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = []
    if new_kind != old_kind:
        conflicts.append({
            "code": "ASSET_KIND_MISMATCH",
            "message": f"Replacement kind {new_kind!r} does not match existing asset kind {old_kind!r}",
            "existing_kind": old_kind, "replacement_kind": new_kind})
        return {"status": "conflict", "compatible": False, "requires_review": False,
                "conflicts": conflicts, "warnings": warnings, "checks": checks,
                "technical_differences": diffs,
                "usage": _required_source_usage(project, usages, old_kind),
                "project_compatibility": project_compatibility(project, new_report)}
    tech = technical_verdict(new_report)
    if tech["verdict"] == "unsupported":
        conflicts.append({
            "code": "REPLACEMENT_UNSUPPORTED",
            "message": "Replacement media is not supported by the current media stack",
            "checks": tech["checks"]})
    checks.extend(tech["checks"])
    usage = _required_source_usage(project, usages, old_kind)
    if diffs["fps_changed"] and old_kind in ("video", "audio") and usage["has_video_usage"]:
        conflicts.append({
            "code": "FPS_MISMATCH",
            "message": "Replacement frame rate differs from the timeline clip source rate",
            "old_fps": next((d.get("old") for d in diffs["differences"] if d["field"] == "fps"), ""),
            "new_fps": next((d.get("new") for d in diffs["differences"] if d["field"] == "fps"), ""),
            "suggestion": "keep the same frame rate, or retime the clips explicitly"})
    if old_kind == "video":
        needed = int(usage["max_source_frames"])
        available = _available_video_frames(new_report)
        if needed > 0 and available <= 0:
            conflicts.append({
                "code": "ASSET_DURATION_UNVERIFIED",
                "message": "Replacement duration/frame count cannot be verified against clip usage",
                "required_source_frames": needed})
        elif needed > available:
            conflicts.append({
                "code": "ASSET_TOO_SHORT",
                "message": f"Replacement has {available} frames but existing clips need {needed}",
                "required_source_frames": needed, "available_source_frames": available,
                "shortfall_frames": needed - available,
                "suggestion": "export a longer replacement or trim/retime the affected clips explicitly"})
        elif available < int(diffs.get("frame_count_old") or 0):
            warnings.append({
                "code": "SHORTER_THAN_PREVIOUS",
                "message": "Replacement is shorter than the previous artifact but covers all clip ranges",
                "available_source_frames": available,
                "previous_source_frames": int(diffs.get("frame_count_old") or 0),
                "required_source_frames": needed})
        if diffs["frame_count_old"] and available > int(diffs["frame_count_old"]):
            checks.append({
                "code": "LONGER_SOURCE",
                "message": "Replacement has additional source frames; clip placement/ranges are unchanged",
                "available_source_frames": available,
                "previous_source_frames": int(diffs["frame_count_old"])})
        if report_audio(new_report) and not report_audio(old_report):
            warnings.append({"code": "AUDIO_ADDED", "message": "Replacement adds an audio stream"})
        if usage.get("has_audio_usage") and not report_audio(new_report):
            conflicts.append({
                "code": "AUDIO_REQUIRED_FOR_CLIP",
                "message": ("Replacement has no audio stream while audio-track clips "
                            "use this video's audio"),
                "suggestion": ("export a replacement with audio, or remove/relink the affected "
                               "audio clips explicitly")})
        elif report_audio(old_report) and not report_audio(new_report):
            warnings.append({
                "code": "AUDIO_REMOVED", "severity": "warn",
                "message": "Replacement removes the previous audio stream"})
    elif old_kind == "audio":
        needed_sec = float(usage["max_source_seconds"])
        duration = float(new_report.get("duration") or 0)
        if needed_sec > 0 and duration <= 0:
            conflicts.append({
                "code": "ASSET_DURATION_UNVERIFIED",
                "message": "Replacement audio duration cannot be verified",
                "required_seconds": round(needed_sec, 6)})
        elif needed_sec > 0 and duration + (1.0 / max(1, int(project.timebase.fps_num))) < needed_sec:
            conflicts.append({
                "code": "ASSET_TOO_SHORT",
                "message": (f"Replacement audio is {duration:.3f}s but existing clips need "
                            f"{needed_sec:.3f}s"),
                "required_seconds": round(needed_sec, 6),
                "available_seconds": round(duration, 6),
                "shortfall_seconds": round(needed_sec - duration, 6),
                "suggestion": "export a longer narration or adjust affected clips explicitly"})
        else:
            checks.append({
                "code": "AUDIO_DURATION",
                "message": "Replacement audio covers all existing clip ranges",
                "required_seconds": round(needed_sec, 6),
                "available_seconds": round(duration, 6),
                "delta_seconds": round(duration - float(old_report.get("duration") or 0), 6)})
        if diffs["audio_changed"]:
            warnings.append({"code": "AUDIO_STREAM_CHANGED",
                             "message": "Audio presence changed"})
    elif old_kind == "image":
        if diffs["fps_changed"]:
            warnings.append({"code": "IMAGE_METADATA_CHANGED",
                             "message": "Image technical metadata changed"})
    alpha_old = bool(old_report.get("has_alpha"))
    alpha_new = bool(new_report.get("has_alpha"))
    matte_alpha_use = any(
        u["role"] == "matte" and str(u.get("mode") or "") in ("alpha", "alpha_inv")
        for u in usages)
    if matte_alpha_use and not alpha_new:
        conflicts.append({
            "code": "ALPHA_REQUIRED_FOR_MATTE",
            "message": "Replacement lacks alpha while a clip uses this asset as an alpha matte"})
    elif alpha_old != alpha_new:
        warnings.append({
            "code": "ALPHA_CHANGED", "severity": "warn",
            "message": f"Alpha presence changed ({alpha_old} -> {alpha_new})"})
    if diffs["resolution_changed"]:
        warnings.append({
            "code": "RESOLUTION_CHANGED",
            "message": "Replacement resolution differs; existing transform/fit settings are preserved",
            "old": [old_report.get("width"), old_report.get("height")],
            "new": [new_report.get("width"), new_report.get("height")]})
    if diffs["aspect_changed"]:
        warnings.append({
            "code": "ASPECT_RATIO_CHANGED", "severity": "warn",
            "message": "Replacement aspect ratio differs; framing may change"})
    if diffs["color_changed"]:
        warnings.append({
            "code": "COLOR_METADATA_CHANGED", "severity": "warn",
            "message": "Color metadata changed; review tone/range handling"})
    if bool(new_report.get("vfr_suspect")) and not bool(old_report.get("vfr_suspect")):
        warnings.append({
            "code": "VARIABLE_FRAME_RATE", "severity": "warn",
            "message": "Replacement reports variable frame rate"})
    if old_info.get("edit_stack"):
        warnings.append({
            "code": "IMAGE_EDIT_STACK_PRESERVED",
            "message": "Existing image edit stack is preserved and applied to the replacement"})
    if not usages:
        checks.append({"code": "UNUSED_ASSET",
                       "message": "Asset is not referenced by any timeline clip"})
    review_codes = {
        "ASPECT_RATIO_CHANGED", "ALPHA_CHANGED", "AUDIO_REMOVED",
        "VARIABLE_FRAME_RATE", "COLOR_METADATA_CHANGED",
    }
    requires_review = any(w.get("code") in review_codes for w in warnings)
    if tech["verdict"] == "requires_review":
        requires_review = True
    if conflicts:
        status = "conflict"
    elif requires_review:
        status = "review_required"
    elif warnings:
        status = "compatible_with_warnings"
    else:
        status = "compatible"
    return {
        "status": status,
        "compatible": not conflicts,
        "requires_review": requires_review,
        "conflicts": conflicts,
        "warnings": warnings,
        "checks": checks,
        "technical_differences": diffs,
        "usage": usage,
        "project_compatibility": project_compatibility(project, new_report),
    }


def report_audio(report: dict[str, Any]) -> bool:
    return bool(report.get("has_audio"))


def _wave_path(s: Settings, project_id: str, asset_id: str) -> str:
    return str(s.project_dir(project_id) / "renders" / "waves" / f"{asset_id}.png")


def _regenerate_derivatives(s: Settings, project_id: str, asset_id: str,
                            info: dict[str, Any], path: Path) -> tuple[list[str], list[dict[str, Any]]]:
    """Rebuild derived thumbs/waves; remove stale files when rebuild fails."""
    from vidcraft.media.proxy import make_thumb, make_waveform

    root = s.project_dir(project_id)
    touched: list[str] = []
    failed: list[dict[str, Any]] = []
    thumb = root / "renders" / "thumbs" / f"{asset_id}.jpg"
    if info.get("kind") in ("video", "image") and path.is_file():
        try:
            ok = bool(make_thumb(s, path, thumb))
        except Exception:  # noqa: BLE001 — best effort derived cache
            ok = False
        if ok and thumb.is_file():
            touched.append(str(thumb))
        else:
            thumb.unlink(missing_ok=True)
            failed.append({"derivative": "thumbnail", "path": str(thumb),
                           "reason": "regeneration_failed"})
    wave = root / "renders" / "waves" / f"{asset_id}.png"
    if path.is_file() and (info.get("kind") == "audio" or info.get("has_audio")):
        try:
            ok = bool(make_waveform(s, path, wave))
        except Exception:  # noqa: BLE001
            ok = False
        if ok and wave.is_file():
            info["waves"] = str(wave)
            touched.append(str(wave))
        else:
            wave.unlink(missing_ok=True)
            info.pop("waves", None)
            failed.append({"derivative": "waveform", "path": str(wave),
                           "reason": "regeneration_failed"})
    else:
        wave.unlink(missing_ok=True)
        info.pop("waves", None)
    return touched, failed


def _replace_with_snapshot(
    s: Settings,
    project_id: str,
    asset_id: str,
    manifest: dict[str, dict],
    project,
    new_info: dict[str, Any],
    *,
    new_copy: Path | None = None,
) -> None:
    """Write a manifest entry + revision snapshot atomically under the lock."""
    from vidcraft.storage.store import dot_dir

    # save_assets_manifest() always writes .vidcraft/assets.json (even when a
    # legacy meta/assets.json still exists for reads), so roll back that file.
    live = dot_dir(s, project_id) / "assets.json"
    backup = live.read_bytes() if live.exists() else None
    project.revision += 1
    try:
        manifest[asset_id] = new_info
        save_assets_manifest(s, project_id, manifest)
        save_revision(s, project)
    except BaseException:
        if backup is None:
            live.unlink(missing_ok=True)
        else:
            write_bytes(live, backup)
        if new_copy is not None:
            new_copy.unlink(missing_ok=True)
        raise


def _refresh_file_stat(info: dict[str, Any], path: Path) -> None:
    """Replace stale ingest stat identity after replace/revert with the final artifact stat."""
    try:
        st = Path(path).stat()
    except OSError:
        return
    info["file_mtime_ns"] = int(st.st_mtime_ns)
    info["file_ctime_ns"] = int(st.st_ctime_ns)
    info["file_dev"] = int(getattr(st, "st_dev", 0))
    info["file_ino"] = int(getattr(st, "st_ino", 0))


def _asset_change_report(
    *,
    project,
    project_id: str,
    asset_id: str,
    info: dict[str, Any],
    old_report: dict[str, Any],
    old_readable: bool,
    new_report: dict[str, Any],
    diffs: dict[str, Any],
    compat: dict[str, Any],
    usages: list[dict[str, Any]],
    new_rev: int,
    dry_run: bool,
    allow_review_required: bool,
    sha_changed: bool = True,
    old_sha: str = "",
    new_sha: str = "",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Shared replace/revert report shape (dry-run and commit)."""
    would_apply = bool(compat["conflicts"] == [] and
                       (not compat["requires_review"] or allow_review_required))
    report: dict[str, Any] = {
        "schema_version": REPORT_SCHEMA_VERSION,
        "project_id": project_id, "asset_id": asset_id,
        "dry_run": dry_run, "changed": True, "status": compat["status"],
        "compatible": compat["compatible"],
        "would_apply": would_apply,
        "requires_review": compat["requires_review"],
        "requires_review_opt_in": bool(compat["requires_review"] and allow_review_required),
        "revision": project.revision,
        "would_be_revision": project.revision + 1,
        "asset_revision": new_rev,
        "usages": usages,
        "clips_preserved": len({u["clip_id"] for u in usages}),
        "technical": {"old": old_report, "old_artifact_readable": old_readable,
                      "candidate": new_report,
                      "differences": list(diffs.get("differences") or [])},
        "compatibility": compat,
        "cache_invalidation": {
            "content_addressed": True,
            "sha_changed": sha_changed,
            "old_sha256": old_sha,
            "new_sha256": new_sha,
            "note": "Render/preview cache keys include asset sha256; derived thumbs/waves regenerated",
        },
        "source_link_preserved": isinstance(info.get("external_source"), dict),
    }
    if extra:
        report.update(extra)
    return report


def _assert_asset_change_allowed(
    compat: dict[str, Any],
    report: dict[str, Any],
    *,
    asset_id: str,
    action: str,
    allow_review_required: bool,
) -> None:
    """Raise the structured conflict before any mutation for hard blocks/review."""
    if compat["conflicts"]:
        first = compat["conflicts"][0]
        raise err("CONFLICT", first["message"],
                  location={"asset_id": asset_id},
                  details={"reason": first["code"],
                           "conflicts": compat["conflicts"], "report": report},
                  suggestions=([{"hint": first["suggestion"]}] if first.get("suggestion") else None))
    if compat["requires_review"] and not allow_review_required:
        raise err("CONFLICT",
                  f"{action} changes technical properties and needs explicit review",
                  location={"asset_id": asset_id},
                  details={"reason": "REVIEW_REQUIRED",
                           "warnings": compat["warnings"], "report": report},
                  suggestions=[{"hint": f"re-run {action} with allow_review_required=true after review"}])


def replace_asset(
    s: Settings,
    project_id: str,
    asset_id: str,
    replacement_path: str,
    *,
    dry_run: bool = False,
    base_revision: int | None = None,
    allow_review_required: bool = False,
) -> dict[str, Any]:
    """Safely replace a rendered artifact while preserving timeline edits."""
    candidate_path = _resolve_replacement_path(s, replacement_path)
    with project_lock(s, project_id):
        try:
            project = load_project(s, project_id)
        except FileNotFoundError:
            raise err("NOT_FOUND", f"Project {project_id} not found",
                      location={"project_id": project_id}) from None
        require_revision(project_id, project.revision, base_revision)
        manifest = get_assets_manifest(s, project_id)
        info = manifest.get(asset_id)
        if info is None:
            raise err("NOT_FOUND", f"Asset {asset_id} not ingested",
                      location={"asset_id": asset_id})
        old_kind = str(info.get("kind") or "")
        if old_kind not in _REPLACEABLE_KINDS:
            raise err("UNSUPPORTED",
                      "replace_asset supports video, image, audio and model_3d artifacts",
                      location={"asset_id": asset_id, "kind": old_kind})
        ext = candidate_path.suffix.lower()
        try:
            candidate_kind = _classify_extension(ext, candidate_path)
        except DomainError:
            candidate_kind = "unsupported"
        old_report, old_readable = _current_report(s, project_id, info, old_kind)
        old_rev = int(info.get("asset_revision") or 1)
        history = [h for h in _history_list(info)
                   if isinstance(h, dict) and _rev_int(h.get("asset_revision")) is not None]
        snapshot = copy.deepcopy(info)
        snapshot.pop("asset_history", None)
        snapshot.setdefault("asset_revision", old_rev)
        all_revs = [old_rev] + [_rev_int(h.get("asset_revision")) or 0 for h in history]
        new_rev = max(all_revs) + 1
        usages = _usage_index(project, asset_id)
        if candidate_kind != old_kind:
            diffs = compare_technical(old_report, {"kind": candidate_kind})
            compat = _evaluate_replacement(project, info, old_report,
                                           {"kind": candidate_kind}, candidate_kind,
                                           diffs, usages)
            report = _asset_change_report(
                project=project, project_id=project_id, asset_id=asset_id, info=info,
                old_report=old_report, old_readable=old_readable,
                new_report={"kind": candidate_kind}, diffs=diffs, compat=compat,
                usages=usages, new_rev=new_rev, dry_run=dry_run,
                allow_review_required=allow_review_required, sha_changed=False,
                old_sha=str(info.get("sha256") or ""), new_sha="")
            if dry_run:
                return report
            _assert_asset_change_allowed(
                compat, report, asset_id=asset_id, action="replace_asset",
                allow_review_required=allow_review_required)
        digest_before = sha256_file(candidate_path)
        meta, new_report = _candidate_meta(s, candidate_path, old_kind)
        digest_after = sha256_file(candidate_path)
        if digest_before != digest_after:
            raise err("CONFLICT",
                      "Replacement file changed between hashing and validation",
                      location={"asset_id": asset_id, "path": str(candidate_path)},
                      details={"reason": "REPLACEMENT_CHANGED_DURING_VALIDATION"})
        digest = digest_after
        if digest == str(info.get("sha256") or ""):
            artifact_ok = False
            try:
                current_path = _resolve_asset(s, project_id, info)
                artifact_ok = current_path.is_file() and sha256_file(current_path) == digest
            except Exception:  # noqa: BLE001 — missing/unreadable artifact needs repair
                artifact_ok = False
            if artifact_ok:
                status = _source_status_entry(s, project_id, asset_id, info)
                return {
                    "schema_version": REPORT_SCHEMA_VERSION,
                    "project_id": project_id, "asset_id": asset_id,
                    "dry_run": dry_run, "changed": False, "status": "CURRENT",
                    "compatible": True, "would_apply": False, "requires_review": False,
                    "requires_review_opt_in": False,
                    "revision": project.revision, "would_be_revision": project.revision,
                    "asset_revision": old_rev, "usages": usages,
                    "clips_preserved": len({u["clip_id"] for u in usages}),
                    "technical": {"old": old_report, "old_artifact_readable": old_readable,
                                  "candidate": new_report, "differences": []},
                    "compatibility": {"status": "compatible", "compatible": True,
                                      "requires_review": False, "conflicts": [],
                                      "warnings": [], "checks": [],
                                      "usage": _required_source_usage(project, usages, old_kind),
                                      "project_compatibility": project_compatibility(project, new_report)},
                    "cache_invalidation": {"content_addressed": True, "sha_changed": False},
                    "source_link_preserved": isinstance(info.get("external_source"), dict),
                    "note": "Replacement bytes are identical to the current artifact; no revision created",
                    "source_status": status,
                }
            repair_reason = "ARTIFACT_MISSING_OR_CORRUPT"
        else:
            repair_reason = ""
        diffs = compare_technical(old_report, new_report)
        compat = _evaluate_replacement(project, info, old_report, new_report,
                                       old_kind, diffs, usages)
        extra = {"repair": True, "repair_reason": repair_reason} if repair_reason else None
        report = _asset_change_report(
            project=project, project_id=project_id, asset_id=asset_id, info=info,
            old_report=old_report, old_readable=old_readable, new_report=new_report,
            diffs=diffs, compat=compat, usages=usages, new_rev=new_rev,
            dry_run=dry_run, allow_review_required=allow_review_required,
            sha_changed=(digest != str(info.get("sha256") or "")),
            old_sha=str(info.get("sha256") or ""), new_sha=digest, extra=extra)
        if repair_reason:
            report["note"] = ("Current artifact is missing or corrupt; identical replacement "
                              "bytes repair it as a new revision")
        if dry_run:
            return report
        _assert_asset_change_allowed(
            compat, report, asset_id=asset_id, action="replace_asset",
            allow_review_required=allow_review_required)
        root = s.project_dir(project_id)
        new_copy: Path | None = None
        if info.get("media_mode") == "copy":
            rel = f"source/revisions/{asset_id}/r{new_rev}_{digest[:8]}{ext}"
            dest = root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            staging = dest.parent / f".staging_{new_rev}_{uuid.uuid4().hex[:8]}{ext}"
            try:
                copy_file(candidate_path, staging)
                if sha256_file(staging) != digest:
                    raise err("CONFLICT", "Replacement changed while it was being copied",
                              location={"asset_id": asset_id, "path": str(candidate_path)})
                replace_file(staging, dest)
            finally:
                staging.unlink(missing_ok=True)
            new_copy = dest
            new_path, new_rel = str(dest), rel
            new_size = dest.stat().st_size
        else:
            if sha256_file(candidate_path) != digest:
                raise err("CONFLICT", "Replacement file changed during validation",
                          location={"asset_id": asset_id, "path": str(candidate_path)})
            new_path, new_rel = str(candidate_path), ""
            new_size = candidate_path.stat().st_size
        new_info: dict[str, Any] = {k: copy.deepcopy(v) for k, v in info.items()
                                   if k not in TECHNICAL_KEYS}
        for gone in ("waves", "probe_error", "probe_error_code", "capability",
                     "source_sequence"):
            new_info.pop(gone, None)
        if str(new_info.get("origin") or "") == "local_sequence":
            new_info["origin"] = ("local_copy" if info.get("media_mode") == "copy"
                                  else "local_link")
        new_info.update(meta)
        new_info.update({
            "asset_id": asset_id,
            "kind": old_kind,
            "path": new_path,
            "rel": new_rel,
            "source_path": str(candidate_path),
            "sha256": digest,
            "size": new_size,
            "status": "ready",
            "ready": True,
            "asset_revision": new_rev,
            "asset_history": history + [snapshot],
        })
        _refresh_file_stat(new_info, Path(new_path))
        if new_info.get("kind") == "audio" or new_info.get("has_audio"):
            new_info["waves"] = _wave_path(s, project_id, asset_id)
        else:
            new_info.pop("waves", None)
        _replace_with_snapshot(s, project_id, asset_id, manifest, project,
                               new_info, new_copy=new_copy)
        derived, failed = _regenerate_derivatives(s, project_id, asset_id, new_info,
                                                  Path(new_path))
        if any(f.get("derivative") == "waveform" for f in failed):
            try:
                save_assets_manifest(s, project_id, manifest)
            except Exception:  # noqa: BLE001 — derivative metadata is best effort
                pass
        report["revision"] = project.revision
        report["asset_revision"] = new_rev
        report["cache_invalidation"]["derived_touched"] = derived
        if failed:
            report["cache_invalidation"]["derived_failed"] = failed
        report["status"] = ("compatible_with_warnings"
                            if compat["warnings"] else "compatible")
        report["compatibility"]["status"] = report["status"]
        return report


def revert_asset(
    s: Settings,
    project_id: str,
    asset_id: str,
    *,
    asset_revision: int | None = None,
    dry_run: bool = False,
    base_revision: int | None = None,
    allow_review_required: bool = False,
) -> dict[str, Any]:
    """Restore an earlier artifact version as a NEW revision (never reuses ids).

    The restored bytes are validated against CURRENT timeline usages with the
    same compatibility rules as ``replace_asset`` before any mutation happens.
    """
    with project_lock(s, project_id):
        try:
            project = load_project(s, project_id)
        except FileNotFoundError:
            raise err("NOT_FOUND", f"Project {project_id} not found",
                      location={"project_id": project_id}) from None
        require_revision(project_id, project.revision, base_revision)
        manifest = get_assets_manifest(s, project_id)
        info = manifest.get(asset_id)
        if info is None:
            raise err("NOT_FOUND", f"Asset {asset_id} not ingested",
                      location={"asset_id": asset_id})
        history = _history_list(info)
        if not history:
            raise err("NOT_FOUND", f"Asset {asset_id} has no previous artifact version",
                      location={"asset_id": asset_id},
                      suggestions=[{"hint": "replace the asset first to create revision history"}])
        current_rev = int(info.get("asset_revision") or 1)
        target = None
        if asset_revision is None:
            target = next(
                (h for h in reversed(history)
                 if isinstance(h, dict) and _rev_int(h.get("asset_revision")) is not None),
                None)
        else:
            wanted = _rev_int(asset_revision)
            if wanted is not None:
                for item in reversed(history):
                    if isinstance(item, dict) and _rev_int(item.get("asset_revision")) == wanted:
                        target = item
                        break
        if not isinstance(target, dict):
            available = sorted({
                rev for h in history if isinstance(h, dict)
                for rev in [_rev_int(h.get("asset_revision"))] if rev is not None})
            raise err("NOT_FOUND",
                      f"Asset revision {asset_revision} not found in history",
                      location={"asset_id": asset_id, "asset_revision": asset_revision},
                      details={"available_revisions": available})
        restored = copy.deepcopy(target)
        restored.pop("asset_history", None)
        restored_kind = str(restored.get("kind") or "")
        restored_path = _resolve_asset(s, project_id, restored)
        if not is_path_allowed(s, restored_path):
            raise err("POLICY",
                      "Restored artifact lies outside the currently approved roots",
                      location={"asset_id": asset_id,
                                "asset_revision": target.get("asset_revision")},
                      suggestions=[{"hint": "relink the asset inside the workspace first"}])
        if not restored_path.is_file():
            raise err("CONFLICT",
                      f"Bytes for asset revision {target.get('asset_revision')} are missing; cannot revert",
                      location={"asset_id": asset_id, "asset_revision": target.get("asset_revision")},
                      details={"reason": "ASSET_REVISION_FILE_MISSING",
                               "path": str(restored_path)})
        expected_sha = str(restored.get("sha256") or "")
        if expected_sha and sha256_file(restored_path) != expected_sha:
            raise err("CONFLICT",
                      f"Bytes for asset revision {target.get('asset_revision')} changed on disk",
                      location={"asset_id": asset_id, "asset_revision": target.get("asset_revision")},
                      details={"reason": "ASSET_REVISION_HASH_MISMATCH",
                               "path": str(restored_path)})
        usages = _usage_index(project, asset_id)
        valid_history = [h for h in history if isinstance(h, dict)]
        all_revs = [current_rev] + [
            rev for h in valid_history for rev in [_rev_int(h.get("asset_revision"))] if rev]
        new_rev = max(all_revs) + 1
        snapshot = copy.deepcopy(info)
        snapshot.pop("asset_history", None)
        snapshot.setdefault("asset_revision", current_rev)
        new_history = [copy.deepcopy(h) for h in history] + [snapshot]
        legacy = {
            "restored_from": int(target.get("asset_revision") or 0),
            "previous_asset_revision": current_rev,
            "new_asset_revision": new_rev,
            "sha256": expected_sha,
            "kind": restored_kind,
            "usages_preserved": usages,
        }
        current_sha = str(info.get("sha256") or "")
        same_sha = bool(expected_sha and expected_sha == current_sha)
        repair_reason = ""
        if same_sha:
            artifact_ok = False
            try:
                current_path = _resolve_asset(s, project_id, info)
                artifact_ok = current_path.is_file() and sha256_file(current_path) == expected_sha
            except Exception:  # noqa: BLE001 — missing/unreadable current artifact
                artifact_ok = False
            if not artifact_ok:
                repair_reason = "ARTIFACT_MISSING_OR_CORRUPT"
        old_kind = str(info.get("kind") or "")
        old_report, old_readable = _current_report(s, project_id, info, old_kind)
        try:
            restored_report = technical_report(s, restored_path, restored_kind)
        except DomainError as exc:
            if same_sha and not repair_reason:
                restored_report = report_from_record(restored)
            else:
                raise err("CONFLICT",
                          f"Bytes for asset revision {target.get('asset_revision')} cannot be probed",
                          location={"asset_id": asset_id,
                                    "asset_revision": target.get("asset_revision")},
                          details={"reason": "ASSET_REVISION_UNREADABLE",
                                   "path": str(restored_path),
                                   "probe_error": exc.payload.get("message", "")}) from None
        if expected_sha:
            try:
                unchanged = sha256_file(restored_path) == expected_sha
            except OSError:
                unchanged = False
            if not unchanged:
                raise err("CONFLICT",
                          f"Bytes for asset revision {target.get('asset_revision')} changed during validation",
                          location={"asset_id": asset_id,
                                    "asset_revision": target.get("asset_revision")},
                          details={"reason": "ASSET_REVISION_HASH_MISMATCH",
                                   "path": str(restored_path)})
        diffs = compare_technical(old_report, restored_report)
        compat = _evaluate_replacement(project, info, old_report, restored_report,
                                       restored_kind, diffs, usages)
        extra: dict[str, Any] = dict(legacy)
        if repair_reason:
            extra.update({"repair": True, "repair_reason": repair_reason})
        elif same_sha:
            simple_compat = {
                "status": "compatible", "compatible": True,
                "requires_review": False, "conflicts": [], "warnings": [], "checks": [],
                "technical_differences": diffs,
                "usage": _required_source_usage(project, usages, old_kind),
                "project_compatibility": project_compatibility(project, restored_report),
            }
            report = _asset_change_report(
                project=project, project_id=project_id, asset_id=asset_id, info=info,
                old_report=old_report, old_readable=old_readable,
                new_report=restored_report, diffs=diffs, compat=simple_compat,
                usages=usages, new_rev=current_rev, dry_run=dry_run,
                allow_review_required=allow_review_required, sha_changed=False,
                old_sha=current_sha, new_sha=expected_sha, extra=extra)
            report.update({
                "changed": False, "status": "CURRENT", "compatible": True,
                "would_apply": False, "requires_review": False,
                "requires_review_opt_in": False,
                "revision": project.revision, "would_be_revision": project.revision,
                "asset_revision": current_rev,
                "cache_invalidation": {"content_addressed": True, "sha_changed": False},
                "note": "Restored revision bytes are identical to the current artifact; no revision created",
                **legacy, "new_asset_revision": current_rev,
            })
            report["compatibility"] = simple_compat
            return report
        report = _asset_change_report(
            project=project, project_id=project_id, asset_id=asset_id, info=info,
            old_report=old_report, old_readable=old_readable,
            new_report=restored_report, diffs=diffs, compat=compat, usages=usages,
            new_rev=new_rev, dry_run=dry_run,
            allow_review_required=allow_review_required,
            sha_changed=(expected_sha != current_sha),
            old_sha=current_sha, new_sha=expected_sha, extra=extra)
        if repair_reason:
            report["note"] = ("Current artifact is missing or corrupt; reverting with "
                              "identical bytes repairs it as a new revision")
        if dry_run:
            return report
        _assert_asset_change_allowed(
            compat, report, asset_id=asset_id, action="revert_asset",
            allow_review_required=allow_review_required)
        if expected_sha:
            try:
                unchanged = sha256_file(restored_path) == expected_sha
            except OSError:
                unchanged = False
            if not unchanged:
                raise err("CONFLICT",
                          f"Bytes for asset revision {target.get('asset_revision')} changed before commit",
                          location={"asset_id": asset_id,
                                    "asset_revision": target.get("asset_revision")},
                          details={"reason": "ASSET_REVISION_HASH_MISMATCH",
                                   "path": str(restored_path)})
        new_info: dict[str, Any] = copy.deepcopy(restored)
        for keep in ("asset_id", "media_mode", "provenance",
                     "external_source", "edit_stack", "edit_stack_version"):
            if keep in info:
                new_info[keep] = copy.deepcopy(info[keep])
            elif keep in ("edit_stack", "edit_stack_version"):
                new_info.pop(keep, None)
        new_info["asset_revision"] = new_rev
        new_info["asset_history"] = new_history
        new_info["status"] = "ready"
        new_info["ready"] = True
        _refresh_file_stat(new_info, restored_path)
        if new_info.get("kind") == "audio" or new_info.get("has_audio"):
            new_info["waves"] = _wave_path(s, project_id, asset_id)
        else:
            new_info.pop("waves", None)
        _replace_with_snapshot(s, project_id, asset_id, manifest, project, new_info)
        derived, failed = _regenerate_derivatives(s, project_id, asset_id, new_info,
                                                  restored_path)
        if any(f.get("derivative") == "waveform" for f in failed):
            try:
                save_assets_manifest(s, project_id, manifest)
            except Exception:  # noqa: BLE001 — derivative metadata is best effort
                pass
        report["revision"] = project.revision
        report["status"] = ("compatible_with_warnings"
                            if compat["warnings"] else "compatible")
        report["compatibility"]["status"] = report["status"]
        report["cache_invalidation"]["derived_touched"] = derived
        if failed:
            report["cache_invalidation"]["derived_failed"] = failed
        return report


def packaging_source_entry(
    s: Settings,
    project_id: str,
    info: dict[str, Any],
    *,
    include_sources: bool,
) -> dict[str, Any] | None:
    """Describe optional external-source inclusion for a package handoff."""
    rec = info.get("external_source")
    if not isinstance(rec, dict):
        return None
    entry: dict[str, Any] = {
        "source_kind": rec.get("source_kind", ""),
        "application": rec.get("application", ""),
        "source_reference": rec.get("source_reference", ""),
        "source_sha256": rec.get("source_sha256", ""),
        "source_revision": int(rec.get("source_revision") or 1),
        "included": False,
        "archive_path": None,
        "reason": "",
    }
    state, path, _diag = _locate_source(s, project_id, str(rec.get("source_reference") or ""))
    if state != "OK" or path is None:
        entry["reason"] = state.lower()
        return entry
    entry["resolved_path"] = str(path)
    project_root = s.project_dir(project_id).resolve()
    in_project = project_root in path.resolve().parents
    scope = _allowed_root_scope(s, path)
    exclusion = package_path_exclusion(path, relative_to=scope) if scope else (
        package_path_exclusion(Path(path.name)))
    if exclusion:
        entry["reason"] = ("ignored_dependency_or_secret_path" if exclusion == "excluded"
                           else "project_cache_file")
        return entry
    if in_project:
        entry["in_project_folder"] = True
        entry["included"] = True  # confirmed against actual archive walk
        try:
            entry["size"] = path.stat().st_size
        except OSError:
            entry["size"] = None
        return entry
    if not include_sources:
        entry["reason"] = "source_inclusion_not_requested"
        return entry
    try:
        size = path.stat().st_size
    except OSError:
        entry["reason"] = "source_missing"
        return entry
    if size > MAX_PACKAGE_SOURCE_BYTES:
        entry["reason"] = "source_exceeds_size_cap"
        entry["size"] = size
        return entry
    entry["included"] = True
    entry["_path"] = path
    entry["size"] = size
    return entry


def asset_compatibility(
    s: Settings,
    project_id: str,
    *,
    asset_id: str = "",
    replacement_path: str = "",
    verify_hash: bool = False,
) -> dict[str, Any]:
    """Report technical + project compatibility for an asset or candidate file."""
    try:
        project = load_project(s, project_id)
    except FileNotFoundError:
        raise err("NOT_FOUND", f"Project {project_id} not found",
                  location={"project_id": project_id}) from None
    manifest = get_assets_manifest(s, project_id)
    if asset_id and asset_id not in manifest:
        raise err("NOT_FOUND", f"Asset {asset_id} not ingested",
                  location={"asset_id": asset_id})
    if replacement_path:
        if asset_id:
            return replace_asset(s, project_id, asset_id, replacement_path, dry_run=True)
        candidate = _resolve_replacement_path(s, replacement_path)
        kind = _classify_extension(candidate.suffix.lower(), candidate)
        if kind not in _REPLACEABLE_KINDS:
            raise err("UNSUPPORTED",
                      "Compatibility checks support video, image, audio and model_3d files",
                      location={"path": str(candidate), "kind": kind})
        _meta, report = _candidate_meta(s, candidate, kind)
        return {
            "schema_version": REPORT_SCHEMA_VERSION,
            "project_id": project_id,
            "revision": project.revision,
            "path": str(candidate),
            "technical": report,
            "project_compatibility": project_compatibility(project, report),
        }
    if not asset_id:
        raise err("SCHEMA", "asset_id or replacement_path is required",
                  location={"asset_id": asset_id, "replacement_path": replacement_path})
    info = manifest[asset_id]
    kind = str(info.get("kind") or "")
    entry = _source_status_entry(s, project_id, asset_id, info, verify_hash=verify_hash)
    report = report_from_record(info)
    source = "manifest_record"
    path: Path | None = None
    try:
        path = _resolve_asset(s, project_id, info)
    except DomainError:
        path = None
    if path is not None and path.is_file():
        try:
            report = technical_report(s, path, kind)
            source = "file_probe"
        except DomainError:
            report = report_from_record(info)
            source = "manifest_record"
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "project_id": project_id,
        "revision": project.revision,
        "asset_id": asset_id,
        "kind": kind,
        "source": source,
        "technical": report,
        "technical_verdict": technical_verdict(report),
        "project_compatibility": project_compatibility(project, report),
        "artifact_status": entry["status"],
        "diagnostics": entry.get("diagnostics", []),
    }

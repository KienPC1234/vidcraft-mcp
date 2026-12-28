"""Project storage: workspace layout v2 (manifest + .vidcraft), legacy v1 readable.

Layout v2 (workspace/{project_id}/):
  .vidcraft/project.json      # manifest: name, profile, media_mode, current_revision
  .vidcraft/timeline.json     # canonical edit state
  .vidcraft/timeline.vN.json  # revision snapshots
  .vidcraft/assets.json       # asset manifest (relative paths for portable copy-mode)
  .vidcraft/branches/         # named snapshots
  .vidcraft/jobs.json         # job handles
  source/                     # copy-mode originals (portable, relative refs)
  assets/originals/           # v1 legacy (read fallback)
  renders/                    # working files: previews, storyboards, segment cache
  exports/                    # final deliverables
  README.md

v1 (workspace/{project_id}/timeline.json at root) is read for backward-compat
and migrated forward on next save. SQLite registry holds an index only.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from vidcraft.domain.models import Project
from vidcraft.settings import Settings
from vidcraft.storage.atomic import copy_file as _atomic_copy
from vidcraft.storage.atomic import write_text as _atomic_write_text

MANIFEST_VERSION = 2


def project_path(s: Settings, project_id: str) -> Path:
    return s.project_dir(project_id)


def dot_dir(s: Settings, project_id: str) -> Path:
    return s.project_dir(project_id) / ".vidcraft"


def timeline_path(s: Settings, project_id: str) -> Path:
    """New location first, v1 root file as fallback for reads."""
    new = dot_dir(s, project_id) / "timeline.json"
    if new.exists():
        return new
    return s.project_dir(project_id) / "timeline.json"


def manifest_path(s: Settings, project_id: str) -> Path:
    return dot_dir(s, project_id) / "project.json"


def assets_manifest_path(s: Settings, project_id: str) -> Path:
    new = dot_dir(s, project_id) / "assets.json"
    if new.exists():
        return new
    return s.project_dir(project_id) / "meta" / "assets.json"


def read_manifest(s: Settings, project_id: str) -> dict[str, Any]:
    p = manifest_path(s, project_id)
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def write_manifest(s: Settings, project_id: str, manifest: dict[str, Any]) -> Path:
    manifest = {"schema_version": MANIFEST_VERSION, **manifest, "project_id": project_id}
    p = manifest_path(s, project_id)
    write_json(p, manifest)
    return p


def sync_manifest_revision(s: Settings, project: Project, extra: dict[str, Any] | None = None) -> None:
    """Keep manifest.current_revision in step with timeline. Never fails a save."""
    try:
        m = read_manifest(s, project.project_id) or {}
        m.update({
            "name": m.get("name", project.project_id),
            "profile_id": project.profile_id,
            "canvas": {"width": project.canvas.width, "height": project.canvas.height},
            "timebase": {"fps_num": project.timebase.fps_num, "fps_den": project.timebase.fps_den},
            "timeline": ".vidcraft/timeline.json",
            "asset_manifest": ".vidcraft/assets.json",
            "current_revision": project.revision,
        })
        # Additive P04 metadata: only written when present so legacy
        # manifests with e.g. a string ``brand_kit`` remain untouched.
        for key in ("template_id", "template_version", "template_instance_id",
                    "template_aspect"):
            val = getattr(project, key, "")
            if val:
                m[key] = val
        tparams = getattr(project, "template_params", None) or {}
        if tparams:
            m["template_params"] = dict(tparams)
        if getattr(project, "template_id", ""):
            m["template"] = {
                "id": project.template_id,
                "version": project.template_version,
                "instance_id": project.template_instance_id,
                "aspect": project.template_aspect,
            }
        bkit = getattr(project, "brand_kit", None) or {}
        if bkit:
            if isinstance(bkit, dict):
                m["brand_kit"] = dict(bkit)
            else:
                m["brand_kit"] = bkit
        if extra:
            m.update(extra)
        write_manifest(s, project.project_id, m)
    except Exception:  # noqa: BLE001
        pass


def assets_snapshot_path(s: Settings, project_id: str, revision: int) -> Path:
    """Revision-pinned copy of the asset manifest (edit stacks included)."""
    return dot_dir(s, project_id) / f"assets.v{revision}.json"


# ------------------------------------------------------------------ P10
# Strictly additive variant/snapshot metadata. Legacy manifests simply omit
# these optional top-level keys and keep loading unchanged; all reads default
# to an empty mapping instead of mutating or migrating legacy files.

def safe_artifact_name(name: str, *, max_len: int = 40) -> str:
    """Portable case-insensitive artifact stem (letters/digits/-/_)."""
    safe = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in name)[:max_len]
    if not safe or safe.strip("_-") == "":
        return ""
    return safe


def variants_dir(s: Settings, project_id: str) -> Path:
    return dot_dir(s, project_id) / "variants"


def variant_history_dir(s: Settings, project_id: str) -> Path:
    return variants_dir(s, project_id) / "history"


def snapshots_dir(s: Settings, project_id: str) -> Path:
    return dot_dir(s, project_id) / "snapshots"


def manifest_section(s: Settings, project_id: str, key: str) -> dict[str, Any]:
    """Optional manifest metadata mapping (never creates files)."""
    data = read_manifest(s, project_id)
    value = data.get(key) if isinstance(data, dict) else None
    if not isinstance(value, dict):
        return {}
    return {str(k): v for k, v in value.items() if isinstance(v, dict)}


def update_manifest_section(s: Settings, project_id: str, key: str,
                            name: str, meta: dict[str, Any] | None) -> None:
    """Additive update of one optional metadata entry in project.json.

    Preserves every existing manifest key (including unknown legacy keys).
    ``meta=None`` removes the entry; the empty section is removed as well.
    """
    m = read_manifest(s, project_id) or {}
    section = m.get(key)
    entries: dict[str, Any] = dict(section) if isinstance(section, dict) else {}
    if meta is None:
        entries.pop(name, None)
        if entries:
            m[key] = entries
        else:
            m.pop(key, None)
    else:
        entries[name] = dict(meta)
        m[key] = entries
    write_manifest(s, project_id, m)


def save_revision(s: Settings, project: Project) -> Path:
    """Durably persist one revision (crash-safe, atomic publish).

    Pin the asset manifest before exposing the revision. The atomic live
    timeline write commits the edit. The portable manifest mirrors that
    revision for discovery and can lag if its update fails.
    """
    from vidcraft.storage.project_id import validate_project_id

    validate_project_id(project.project_id)
    dot = dot_dir(s, project_id=project.project_id)
    dot.mkdir(parents=True, exist_ok=True)
    payload = project.model_dump_json(indent=2)
    snap = dot / f"timeline.v{project.revision}.json"
    live = assets_manifest_path(s, project.project_id)
    asset_snapshot = assets_snapshot_path(s, project.project_id, project.revision)
    cur = dot / "timeline.json"
    prev_snap = snap.read_bytes() if snap.exists() else None
    prev_asset_snap = asset_snapshot.read_bytes() if asset_snapshot.exists() else None
    try:
        _guard_orphan_snapshot(snap, payload)
        if live.exists():
            _atomic_copy(live, asset_snapshot)
        else:
            write_json(asset_snapshot, {})
        _atomic_write_text(snap, payload)
        _atomic_write_text(cur, payload)
    except BaseException:
        # A failed commit must not leave revision-pinned snapshots that look
        # committed (list_revisions/revert would otherwise see a phantom N).
        from vidcraft.storage.atomic import write_bytes as _atomic_write_bytes

        for path, previous in ((snap, prev_snap), (asset_snapshot, prev_asset_snap)):
            try:
                if previous is None:
                    path.unlink(missing_ok=True)
                else:
                    _atomic_write_bytes(path, previous)
            except OSError:
                pass
        raise
    sync_manifest_revision(s, project)
    return cur


def load_project(s: Settings, project_id: str, *, recover: bool = True) -> Project:
    from vidcraft.domain.errors import err
    from vidcraft.storage.project_id import validate_project_id

    validate_project_id(project_id)
    root = s.project_dir(project_id)
    resolved = root.resolve()
    cur = timeline_path(s, project_id)
    if (resolved != s.data_dir.resolve() / project_id
            or not dot_dir(s, project_id).resolve().is_relative_to(resolved)
            or not cur.resolve().is_relative_to(resolved)):
        raise err("POLICY", "Project state resolves outside its workspace folder",
                  location={"project_id": project_id})
    if not cur.exists():
        raise FileNotFoundError(project_id)
    try:
        proj = Project.model_validate(json.loads(cur.read_text(encoding="utf-8")))
    except Exception:
        if not recover:
            raise
        # Crash recovery: a torn write to the live timeline must not brick
        # the project. Fall back to the newest decodable snapshot, republish
        # it as current, and continue.
        recovered = _recover_truncated_timeline(s, project_id)
        if recovered is None:
            raise
        proj = recovered
    if proj.project_id != project_id:
        # tolerate folder renames (portable projects): trust folder, keep content
        proj.project_id = project_id
    return proj


def list_revisions(s: Settings, project_id: str) -> list[int]:
    roots = [dot_dir(s, project_id), s.project_dir(project_id)]
    revs = set()
    for root in roots:
        if not root.exists():
            continue
        for p in root.glob("timeline.v*.json"):
            try:
                revs.add(int(p.stem.split(".v")[1]))
            except (IndexError, ValueError):
                continue
    return sorted(revs)


def _snapshot_source(s: Settings, project_id: str, revision: int) -> Path | None:
    for root in (dot_dir(s, project_id), s.project_dir(project_id)):
        cand = root / f"timeline.v{revision}.json"
        if cand.exists():
            return cand
    return None


def load_revision_snapshot(s: Settings, project_id: str, revision: int) -> Project:
    """Load one immutable revision snapshot (or current timeline when matching).

    Read-only helper used by Studio history/diff/frame comparison.
    """
    from vidcraft.domain.errors import err
    from vidcraft.storage.project_id import validate_project_id

    validate_project_id(project_id)
    current = load_project(s, project_id)
    if int(revision) == int(current.revision):
        return current
    snap = _snapshot_source(s, project_id, int(revision))
    if snap is None:
        raise err("NOT_FOUND", f"Revision {revision} snapshot not found",
                  location={"project_id": project_id, "revision": int(revision)},
                  suggestions=[{"action": "list revisions"}])
    try:
        proj = Project.model_validate(json.loads(snap.read_text(encoding="utf-8")))
    except Exception as exc:  # noqa: BLE001
        raise err("MEDIA", f"Revision {revision} snapshot is unreadable",
                  location={"project_id": project_id, "revision": int(revision)}) from exc
    proj.project_id = project_id
    return proj


def branch_project(s: Settings, project_id: str, name: str,
                   base_revision: int | None = None) -> Path:
    """Snapshot current revision as a named branch (M1: file copy, no merge).

    Holds ``project_lock`` so a concurrent patch/revert cannot publish a
    new ``timeline.json`` between our read and copy (lost-update / torn
    branch snapshot).
    """
    from vidcraft.storage.locks import project_lock
    from vidcraft.domain.errors import err, require_revision

    with project_lock(s, project_id):
        p = load_project(s, project_id)
        require_revision(project_id, p.revision, base_revision)
        safe = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in name)[:40]
        if not safe or safe.strip("_-") == "":
            raise err("SCHEMA", "Branch needs a name with a letter or number")
        dest = dot_dir(s, project_id) / "branches"
        # Use a platform-independent identity for names in portable folders.
        out = dest / f"branch-{safe.casefold()}.json"
        existing = next((path for path in dest.glob("*.json")
                         if path.stem.casefold() in {safe.casefold(), out.stem}), None)
        if existing is not None:
            if existing.read_text(encoding="utf-8") == p.model_dump_json(indent=2):
                return existing
            raise err("CONFLICT", "Branch name already identifies a different snapshot",
                      location={"branch": name},
                      suggestions=[{"action": "choose another branch name"}])
        return _atomic_write_text(out, p.model_dump_json(indent=2))


def revert_project(s: Settings, project_id: str, revision: int,
                   base_revision: int | None = None) -> tuple[Project, dict]:
    """Revert by creating a NEW monotonically increasing revision.

    The requested snapshot is copied forward as ``current_revision + 1`` with
    its revision-pinned asset edits, so ``r1 -> r2 -> r3 -> revert(r1)``
    becomes ``r4`` (history ``r1..r3`` retained, no snapshot id is ever
    reused or overwritten). Returns ``(project, report)`` where report
    carries ``restored_from``/``new_revision`` plus the legacy
    ``manifest_restored`` flag. Footage files are never touched.

    Holds ``project_lock`` for the whole read-modify-commit so a
    concurrent ``timeline_patch`` cannot interleave a new revision between
    our ``load_project`` and ``save_revision`` (lost update / duplicate
    revision ids).
    """
    from vidcraft.storage.locks import project_lock
    from vidcraft.storage.project_id import validate_project_id

    validate_project_id(project_id)
    with project_lock(s, project_id):
        return _revert_project_locked(s, project_id, revision, base_revision)


def _revert_project_locked(s: Settings, project_id: str, revision: int,
                           base_revision: int | None = None) -> tuple[Project, dict]:
    from vidcraft.domain.errors import err, require_revision

    cur_proj = load_project(s, project_id)
    require_revision(project_id, cur_proj.revision, base_revision)
    if revision > cur_proj.revision:
        raise err("NOT_FOUND", f"Revision {revision} is not committed",
                  location={"project_id": project_id, "revision": revision})
    snap = _snapshot_source(s, project_id, revision)
    if snap is None:
        raise err("NOT_FOUND", f"Revision {revision} not found",
                   location={"project_id": project_id, "revision": revision})
    try:
        restored = Project.model_validate(json.loads(snap.read_text(encoding="utf-8")))
    except Exception as exc:  # noqa: BLE001 — corrupt historical snapshot
        raise err("MEDIA", f"Revision {revision} timeline snapshot is unreadable",
                  location={"project_id": project_id, "revision": revision}) from exc
    restored.project_id = project_id
    new_revision = cur_proj.revision + 1
    restored.revision = new_revision
    report: dict[str, Any] = {"manifest_restored": False, "note": "",
                              "restored_from": revision, "new_revision": new_revision,
                              "previous_revision": cur_proj.revision}
    manifest_snap = assets_snapshot_path(s, project_id, revision)
    live = dot_dir(s, project_id) / "assets.json"
    backup = live.read_bytes() if live.exists() else None
    if manifest_snap.exists():
        try:
            previous = json.loads(manifest_snap.read_text(encoding="utf-8"))
            if not isinstance(previous, dict) or not all(
                    isinstance(v, dict) for v in previous.values()):
                raise ValueError("expected an object of asset records")
        except Exception as exc:  # noqa: BLE001 — corrupt asset snapshot
            raise err("MEDIA", f"Revision {revision} asset snapshot is unreadable",
                      location={"project_id": project_id, "revision": revision}) from exc
        source = assets_manifest_path(s, project_id)
        try:
            assets = json.loads(source.read_text(encoding="utf-8")) if source.exists() else {}
        except Exception as exc:  # noqa: BLE001
            raise err("MEDIA", "Current asset manifest is unreadable",
                      location={"project_id": project_id}) from exc
        if not isinstance(assets, dict) or not all(
                isinstance(v, dict) for v in assets.values()):
            raise err("MEDIA", "Current asset manifest is unreadable",
                      location={"project_id": project_id})
        # Paths, provider rights, new ingests and attachments belong to the
        # current workspace. Only the editable image state follows history.
        edit_fields = ("edit_stack", "edit_stack_version")
        for aid, info in assets.items():
            past = previous.get(aid, {})
            for key in edit_fields:
                info.pop(key, None)
                if key in past:
                    info[key] = past[key]
        for aid, info in previous.items():
            assets.setdefault(aid, info)
        write_json(live, assets)
        report["manifest_restored"] = True
        report["note"] = "Revisioned image edits restored; current asset inventory preserved"
    else:
        report["note"] = (f"no asset snapshot for r{revision} "
                          "(saved before manifest versioning); current "
                          "manifest kept")
    try:
        save_revision(s, restored)
    except BaseException:
        if report["manifest_restored"]:
            if backup is None:
                live.unlink(missing_ok=True)
            else:
                from vidcraft.storage.atomic import write_bytes

                write_bytes(live, backup)
        raise
    # Record provenance in the manifest without touching the timeline.
    try:
        m = read_manifest(s, project_id) or {}
        m["last_revert"] = {"restored_from": revision,
                            "previous_revision": cur_proj.revision,
                            "new_revision": new_revision}
        write_manifest(s, project_id, m)
    except Exception:  # noqa: BLE001 — provenance is advisory only
        pass
    return restored, report


def _guard_orphan_snapshot(snap: Path, payload: str) -> None:
    """Never silently clobber a pre-existing snapshot id (A8a).

    A crash between the snapshot write and the live ``timeline.json``
    publish leaves ``timeline.vN`` ahead of live ``r(N-1)``. The next
    commit for revision N would then overwrite that orphan and destroy
    evidence. If the existing content is semantically identical this is a
    harmless retry and we proceed; otherwise the orphan is quarantined aside
    (bytes preserved, ``.orphan-*`` suffix so ``list_revisions`` ignores
    it) with a stderr warning, and the fresh snapshot is written.

    Comparison is canonical JSON first (parsed dicts), falling back to raw
    bytes: whitespace or key-order differences from an older writer must not
    be misclassified as corruption (Windows false-orphan fix).
    """
    if not snap.exists():
        return
    try:
        existing = snap.read_bytes()
    except OSError:
        return
    if existing == payload.encode("utf-8"):
        return
    try:
        if json.loads(existing.decode("utf-8")) == json.loads(payload):
            return
    except Exception:  # noqa: BLE001 — non-JSON existing stays byte-compared
        pass
    import os as _os
    import uuid as _uuid

    quarantine = snap.with_name(f"{snap.name}.orphan-{_os.getpid()}-{_uuid.uuid4().hex[:8]}.json")
    try:
        _atomic_copy(snap, quarantine)
    except Exception:  # noqa: BLE001 — quarantining is best effort; still must not clobber
        pass
    import sys as _sys

    print(f"warn: orphan snapshot {snap.name} differs from the new commit; "
          f"quarantined aside, writing fresh snapshot", file=_sys.stderr)


def _recover_truncated_timeline(s: Settings, project_id: str) -> Project | None:
    """Restore the live timeline from the newest decodable snapshot."""
    revs = sorted(list_revisions(s, project_id), reverse=True)
    for rev in revs:
        snap = _snapshot_source(s, project_id, rev)
        if snap is None:
            continue
        try:
            proj = Project.model_validate(json.loads(snap.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001 — try the next older snapshot
            continue
        try:
            cur = dot_dir(s, project_id) / "timeline.json"
            _atomic_copy(snap, cur)
        except Exception:  # noqa: BLE001
            pass
        if proj.project_id != project_id:
            proj.project_id = project_id
        return proj
    return None


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def write_json(p: Path, obj: dict[str, Any]) -> None:
    """Atomically publish a JSON dict: unique tmp + fsync + os.replace.

    Uses a pid+uuid tmp name (never a fixed ``.tmp`` sibling) so
    concurrent writers to the same path cannot clobber each other's
    staging file and readers never see torn JSON.
    """
    text = json.dumps(obj, indent=2, ensure_ascii=False)
    _atomic_write_text(p, text)

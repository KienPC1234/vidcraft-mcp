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
import shutil
from pathlib import Path
from typing import Any

from vidcraft.domain.models import Project
from vidcraft.settings import Settings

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
        return json.loads(p.read_text(encoding="utf-8"))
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
        if extra:
            m.update(extra)
        write_manifest(s, project.project_id, m)
    except Exception:  # noqa: BLE001
        pass


def assets_snapshot_path(s: Settings, project_id: str, revision: int) -> Path:
    """Revision-pinned copy of the asset manifest (edit stacks included)."""
    return dot_dir(s, project_id) / f"assets.v{revision}.json"


def save_revision(s: Settings, project: Project) -> Path:
    dot = dot_dir(s, project_id=project.project_id)
    dot.mkdir(parents=True, exist_ok=True)
    cur = dot / "timeline.json"
    snap = dot / f"timeline.v{project.revision}.json"
    cur.write_text(project.model_dump_json(indent=2), encoding="utf-8")
    shutil.copyfile(cur, snap)
    # The asset manifest mutates outside timeline revisions (image_adjust
    # edit stacks, transcript flags, ingests). Snapshot it with the revision
    # so revert restores timeline AND manifest together — otherwise an
    # image_adjust followed by revert leaves a skewed project.
    try:
        live = assets_manifest_path(s, project.project_id)
        if live.exists():
            shutil.copyfile(live, assets_snapshot_path(s, project.project_id,
                                                       project.revision))
    except Exception:  # noqa: BLE001 — a missed snapshot must not fail a save
        pass
    sync_manifest_revision(s, project)
    return cur


def load_project(s: Settings, project_id: str) -> Project:
    cur = timeline_path(s, project_id)
    if not cur.exists():
        raise FileNotFoundError(project_id)
    proj = Project.model_validate(json.loads(cur.read_text(encoding="utf-8")))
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


def branch_project(s: Settings, project_id: str, name: str) -> Path:
    """Snapshot current revision as a named branch (M1: file copy, no merge)."""
    cur = timeline_path(s, project_id)
    if not cur.exists():
        raise FileNotFoundError(project_id)
    safe = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in name)[:40] or "branch"
    dest = dot_dir(s, project_id) / "branches"
    dest.mkdir(parents=True, exist_ok=True)
    out = dest / f"{safe}.json"
    shutil.copyfile(cur, out)
    return out


def revert_project(s: Settings, project_id: str, revision: int) -> tuple[Project, dict]:
    """Revert timeline.json to a prior snapshot, plus its asset manifest.

    Returns (project, report) where report has manifest_restored bool.
    Revisions saved before manifest snapshots existed keep the current
    manifest (report says so); footage files are never touched either way.
    """
    snap = _snapshot_source(s, project_id, revision)
    if snap is None:
        from vidcraft.domain.errors import err as _err

        raise _err("NOT_FOUND", f"Revision {revision} not found",
                   location={"project_id": project_id, "revision": revision})
    cur = dot_dir(s, project_id) / "timeline.json"
    cur.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(snap, cur)
    # Restore the revision-pinned asset manifest when it exists. Newer
    # ingests vanish from the manifest (their files stay on disk and can be
    # re-ingested); without a snapshot the current manifest is kept and the
    # report says so instead of silently mixing eras.
    manifest_snap = assets_snapshot_path(s, project_id, revision)
    report: dict[str, Any] = {"manifest_restored": False, "note": ""}
    if manifest_snap.exists():
        try:
            live = dot_dir(s, project_id) / "assets.json"
            shutil.copyfile(manifest_snap, live)
            report["manifest_restored"] = True
        except Exception as e:  # noqa: BLE001 — timeline revert already done
            report["note"] = f"manifest snapshot unreadable: {e}"[:200]
    else:
        report["note"] = (f"no asset snapshot for r{revision} "
                          "(saved before manifest versioning); current "
                          "manifest kept")
    return load_project(s, project_id), report


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def write_json(p: Path, obj: dict[str, Any]) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)  # atomic on same fs

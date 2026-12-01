"""Workspace project registry (SQLite). Index only — .vidcraft/project.json is truth.

stdlib sqlite3, no new dependency. Safe to delete: rebuilt by scanning workspace.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from vidcraft.settings import Settings

_SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
  project_id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  path TEXT NOT NULL,
  media_mode TEXT NOT NULL DEFAULT 'copy',
  profile_id TEXT NOT NULL DEFAULT '',
  revision INTEGER NOT NULL DEFAULT 1,
  updated_at TEXT NOT NULL
);
"""


def _connect(s: Settings) -> sqlite3.Connection:
    s.data_dir.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(s.registry_path))
    con.execute(_SCHEMA)
    con.commit()
    return con


def upsert(s: Settings, project_id: str, name: str, media_mode: str = "copy",
           profile_id: str = "", revision: int = 1) -> None:
    try:
        con = _connect(s)
        con.execute(
            "INSERT INTO projects(project_id,name,path,media_mode,profile_id,revision,updated_at)"
            " VALUES(?,?,?,?,?,?,?) ON CONFLICT(project_id) DO UPDATE SET"
            " name=excluded.name, path=excluded.path, media_mode=excluded.media_mode,"
            " profile_id=excluded.profile_id, revision=excluded.revision,"
            " updated_at=excluded.updated_at",
            (project_id, name, str(s.project_dir(project_id)), media_mode, profile_id,
             revision, datetime.now(timezone.utc).isoformat()),
        )
        con.commit()
        con.close()
    except Exception:  # noqa: BLE001 — registry must never break project ops
        pass


def list_all(s: Settings) -> list[dict[str, Any]]:
    try:
        con = _connect(s)
        rows = con.execute(
            "SELECT project_id,name,path,media_mode,profile_id,revision,updated_at"
            " FROM projects ORDER BY updated_at DESC").fetchall()
        con.close()
        return [dict(zip(("project_id", "name", "path", "media_mode",
                           "profile_id", "revision", "updated_at"), r)) for r in rows]
    except Exception:  # noqa: BLE001
        return []


def remove(s: Settings, project_id: str) -> None:
    try:
        con = _connect(s)
        con.execute("DELETE FROM projects WHERE project_id=?", (project_id,))
        con.commit()
        con.close()
    except Exception:  # noqa: BLE001
        pass


def rebuild_from_workspace(s: Settings) -> int:
    """Rescan workspace folders for .vidcraft manifests. Returns projects found.

    Legacy v1 folders (timeline.json at root, no manifest) are adopted:
    a manifest is synthesized so open/list/relink work uniformly.
    """
    from vidcraft.storage.store import read_manifest, sync_manifest_revision

    count = 0
    if not s.data_dir.exists():
        return 0
    for child in sorted(s.data_dir.iterdir()):
        if not child.is_dir() or child.name.startswith((".", "cache")) or child.suffix:
            continue
        from vidcraft.storage.project_id import is_valid_project_id

        if not is_valid_project_id(child.name):
            continue
        try:
            m = read_manifest(s, child.name)
        except Exception:  # noqa: BLE001 — invalid/unreadable manifest: skip
            continue
        if not m and (child / "timeline.json").exists():
            try:
                from vidcraft.storage.store import load_project as _load
                proj = _load(s, child.name)
                sync_manifest_revision(s, proj, {"name": child.name, "media_mode": "copy"})
                m = read_manifest(s, child.name)
            except Exception:  # noqa: BLE001
                continue
        if m:
            upsert(s, child.name, m.get("name", child.name),
                   m.get("media_mode", "copy"), m.get("profile_id", ""),
                   int(m.get("current_revision", 1)))
            count += 1
    return count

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


def scan_workspace(s: Settings) -> list[dict[str, Any]]:
    """Discover portable and legacy projects independently of SQLite."""
    from vidcraft.domain.errors import DomainError
    from vidcraft.storage.project_id import is_valid_project_id
    from vidcraft.storage.store import load_project, read_manifest, timeline_path

    rows: list[dict[str, Any]] = []
    if not s.data_dir.exists():
        return rows
    for child in s.data_dir.iterdir():
        if not is_valid_project_id(child.name) or child.is_symlink() or not child.is_dir():
            continue
        try:
            timeline = timeline_path(s, child.name)
            if not timeline.is_file() or not timeline.resolve().is_relative_to(child.resolve()):
                continue
            p = load_project(s, child.name, recover=False)
            m = read_manifest(s, child.name)
            updated = datetime.fromtimestamp(timeline.stat().st_mtime, timezone.utc)
        except (DomainError, OSError, ValueError):
            continue
        rows.append({"project_id": child.name, "name": m.get("name", child.name),
                     "path": str(child), "media_mode": m.get("media_mode", "copy"),
                     "profile_id": p.profile_id, "revision": p.revision,
                     "updated_at": updated.isoformat()})
    return sorted(rows, key=lambda row: (row["updated_at"], row["project_id"]), reverse=True)


def rebuild_from_workspace(s: Settings) -> int:
    rows = scan_workspace(s)
    found = {row["project_id"] for row in rows}
    for old in list_all(s):
        if old["project_id"] not in found:
            remove(s, old["project_id"])
    for row in rows:
        upsert(s, row["project_id"], row["name"], row["media_mode"],
               row["profile_id"], row["revision"])
    return len(rows)

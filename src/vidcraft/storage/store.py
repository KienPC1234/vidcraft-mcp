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
    """Durably persist one revision (crash-safe, atomic publish).

    Order: snapshot the new revision first (immutable), then publish the
    live ``timeline.json`` atomically, then snapshot the live asset manifest
    and update ``project.json``. Every file publish is an atomic
    tmp-write + fsync + ``os.replace`` + directory fsync, so a crash can
    leave a stale revision but never a truncated ``timeline.json``.
    Manifest errors are no longer swallowed here: a timeline commit without
    a matching manifest pointer is reported to the caller.
    """
    from vidcraft.storage.project_id import validate_project_id

    validate_project_id(project.project_id)
    dot = dot_dir(s, project_id=project.project_id)
    dot.mkdir(parents=True, exist_ok=True)
    payload = project.model_dump_json(indent=2)
    snap = dot / f"timeline.v{project.revision}.json"
    _guard_orphan_snapshot(snap, payload)
    _atomic_write_text(snap, payload)
    cur = dot / "timeline.json"
    _atomic_write_text(cur, payload)
    # The asset manifest mutates outside timeline revisions (image_adjust
    # edit stacks, transcript flags, ingests). Snapshot it with the revision
    # so revert restores timeline AND manifest together — otherwise an
    # image_adjust followed by revert leaves a skewed project.
    try:
        live = assets_manifest_path(s, project.project_id)
        if live.exists():
            _atomic_copy(live, assets_snapshot_path(s, project.project_id,
                                                    project.revision))
    except Exception as exc:  # noqa: BLE001 — a missed snapshot must not fail a save
        import sys as _sys

        print(f"warn: asset snapshot r{project.revision} skipped: {exc}",
              file=_sys.stderr)
    # Manifest pointer must follow the durable timeline; surface failures.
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
    write_manifest(s, project.project_id, m)
    return cur


def load_project(s: Settings, project_id: str) -> Project:
    from vidcraft.storage.project_id import validate_project_id

    validate_project_id(project_id)
    cur = timeline_path(s, project_id)
    if not cur.exists():
        raise FileNotFoundError(project_id)
    try:
        proj = Project.model_validate(json.loads(cur.read_text(encoding="utf-8")))
    except Exception:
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


def branch_project(s: Settings, project_id: str, name: str) -> Path:
    """Snapshot current revision as a named branch (M1: file copy, no merge).

    Holds ``project_lock`` so a concurrent patch/revert cannot publish a
    new ``timeline.json`` between our read and copy (lost-update / torn
    branch snapshot).
    """
    from vidcraft.storage.locks import project_lock

    with project_lock(s, project_id):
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
    """Revert by creating a NEW monotonically increasing revision.

    The requested snapshot is copied forward as ``current_revision + 1`` with
    its revision-pinned asset manifest, so ``r1 -> r2 -> r3 -> revert(r1)``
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
        return _revert_project_locked(s, project_id, revision)


def _revert_project_locked(s: Settings, project_id: str, revision: int) -> tuple[Project, dict]:
    snap = _snapshot_source(s, project_id, revision)
    if snap is None:
        from vidcraft.domain.errors import err as _err

        raise _err("NOT_FOUND", f"Revision {revision} not found",
                   location={"project_id": project_id, "revision": revision})
    cur_proj = load_project(s, project_id)
    restored = Project.model_validate(json.loads(snap.read_text(encoding="utf-8")))
    restored.project_id = project_id
    new_revision = cur_proj.revision + 1
    restored.revision = new_revision
    # Restore the revision-pinned asset manifest to live BEFORE snapshotting
    # the new revision, so save_revision pins the restored manifest at r_new.
    report: dict[str, Any] = {"manifest_restored": False, "note": "",
                              "restored_from": revision, "new_revision": new_revision,
                              "previous_revision": cur_proj.revision}
    manifest_snap = assets_snapshot_path(s, project_id, revision)
    if manifest_snap.exists():
        try:
            live = dot_dir(s, project_id) / "assets.json"
            _atomic_copy(manifest_snap, live)
            report["manifest_restored"] = True
        except Exception as e:  # noqa: BLE001 — timeline revert still proceeds
            report["note"] = f"manifest snapshot unreadable: {e}"[:200]
    else:
        report["note"] = (f"no asset snapshot for r{revision} "
                          "(saved before manifest versioning); current "
                          "manifest kept")
    save_revision(s, restored)
    # Record provenance in the manifest without touching the timeline.
    try:
        m = read_manifest(s, project_id) or {}
        m["last_revert"] = {"restored_from": revision,
                            "previous_revision": cur_proj.revision,
                            "new_revision": new_revision}
        write_manifest(s, project_id, m)
    except Exception:  # noqa: BLE001 — provenance is advisory only
        pass
    return load_project(s, project_id), report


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


def _fsync_dir(d: Path) -> None:
    try:
        import os as _os

        fd = _os.open(str(d), _os.O_RDONLY)
        try:
            _os.fsync(fd)
        finally:
            _os.close(fd)
    except Exception:  # noqa: BLE001 — best effort (Windows, tmpfs)
        pass


def _replace_atomic(tmp: Path, dest: Path, *, tries: int = 400) -> None:
    """``os.replace`` with bounded retry for Windows sharing violations.

    On Windows a concurrent reader holding the destination open makes
    ``os.replace`` raise ``PermissionError`` (WinError 5 / EACCES). Readers
    use plain ``read_bytes`` (no lock), and hosted CI runners additionally
    scan new files (Defender/indexer holds well beyond ten seconds were
    observed in the Windows logs: 11/200 writes still failed with a ~5 s
    budget, 2/200 with ~19 s), so the budget must cover tens of seconds of
    blockage: up to ~75 s worst case, then the error surfaces to the caller
    — never swallowed, never retried forever. Only ``PermissionError`` /
    ``EACCES`` is retried; anything else raises immediately.
    """
    import errno as _errno
    import os as _os
    import time as _time

    last: OSError | None = None
    for attempt in range(tries):
        try:
            _os.replace(tmp, dest)
            return
        except PermissionError as exc:
            last = exc
        except OSError as exc:
            if exc.errno not in (_errno.EACCES,):
                raise
            last = exc
        _time.sleep(min(0.005 * (attempt + 1), 0.2))
    assert last is not None
    raise last


def _atomic_write_text(p: Path, text: str) -> Path:
    """Atomically publish text: tmp-write + fsync + os.replace + dir fsync."""
    import os as _os
    import uuid as _uuid

    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{_os.getpid()}.{_uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        with tmp.open("r+b") as fh:
            fh.flush()
            try:
                _os.fsync(fh.fileno())
            except Exception:  # noqa: BLE001
                pass
        _replace_atomic(tmp, p)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    _fsync_dir(p.parent)
    return p


def _atomic_copy(src: Path, dst: Path) -> Path:
    """Atomic file copy (tmp + replace + fsync), same-filesystem safe."""
    import os as _os
    import uuid as _uuid

    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.{_os.getpid()}.{_uuid.uuid4().hex[:8]}.tmp")
    try:
        shutil.copyfile(src, tmp)
        with tmp.open("r+b") as fh:
            fh.flush()
            try:
                _os.fsync(fh.fileno())
            except Exception:  # noqa: BLE001
                pass
        _replace_atomic(tmp, dst)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    _fsync_dir(dst.parent)
    return dst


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

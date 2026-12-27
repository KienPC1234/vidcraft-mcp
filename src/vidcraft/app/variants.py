"""Advanced versioning and handoff (Phase P10).

Adds independent non-destructive project variants, named snapshots,
deterministic structured timeline diffs, visual A/B frame diffs, and
selective cross-variant application (captions-only sync preserves audio
tracks exactly). Conflicts are refused with a ``CONFLICT`` DomainError;
nothing is auto-merged.

Storage is strictly additive: variants/snapshots live under ``.vidcraft/``
and only optional ``variants`` / ``snapshots`` entries are added to
``.vidcraft/project.json``. Legacy Wave 1-13 manifests/timelines load
unchanged.
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from vidcraft.domain.errors import err, require_revision
from vidcraft.domain.models import Project, Track
from vidcraft.settings import Settings
from vidcraft.storage.locks import project_lock
from vidcraft.storage.store import (
    load_project,
    manifest_section,
    read_manifest,
    safe_artifact_name,
    save_revision,
    snapshots_dir,
    update_manifest_section,
    variant_history_dir,
    variants_dir,
    write_json,
)
from vidcraft.timeline.invariants import validate_project
from vidcraft.timeline.transaction import apply_ops

VARIANT_SCHEMA_VERSION = 1
SNAPSHOT_SCHEMA_VERSION = 1
REPORT_SCHEMA_VERSION = "1.0"
SUPPORTED_SYNC_SCOPES = ("captions", "markers", "audio", "all")


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _fingerprint(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _as_project(value: Project | dict[str, Any]) -> Project:
    if isinstance(value, Project):
        return value
    return Project.model_validate(value)


def _jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def _validate_artifact_name(kind: str, name: str) -> str:
    safe = safe_artifact_name(name)
    if not safe:
        raise err(
            "SCHEMA",
            f"{kind.capitalize()} needs a name with a letter or number",
            location={"name": name},
            suggestions=[{"action": "use letters, numbers, '-' or '_' (max 40 chars)"}],
        )
    return safe


def _project_path(s: Settings, project_id: str, relative: str) -> Path:
    root = s.project_dir(project_id).resolve()
    candidate = (root / relative).resolve()
    if not candidate.is_relative_to(root):
        raise err(
            "POLICY",
            "Project metadata resolves outside its workspace folder",
            location={"project_id": project_id, "file": relative},
        )
    return candidate


def _find_casefold(mapping: dict[str, Any], name: str) -> str | None:
    folded = name.casefold()
    for key in sorted(mapping):
        if key.casefold() == folded:
            return key
    return None


def _variant_state_file(s: Settings, project_id: str, name: str) -> tuple[str, Path, dict[str, Any]]:
    variants = manifest_section(s, project_id, "variants")
    canonical = _find_casefold(variants, name)
    if canonical is None:
        raise err(
            "NOT_FOUND",
            f"Variant {name!r} not found",
            location={"project_id": project_id, "variant": name},
            suggestions=[{"action": "list_variants"}],
        )
    meta = variants[canonical]
    rel = str(meta.get("file") or "")
    if not rel:
        raise err(
            "SCHEMA",
            f"Variant {name!r} metadata has no file",
            location={"project_id": project_id, "variant": canonical},
        )
    path = _project_path(s, project_id, rel)
    if not path.is_file():
        raise err(
            "NOT_FOUND",
            f"Variant file for {name!r} is missing",
            location={"project_id": project_id, "variant": canonical, "file": rel},
        )
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise err(
            "SCHEMA",
            f"Variant {name!r} file is not valid JSON: {exc}",
            location={"project_id": project_id, "variant": canonical},
        ) from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("project"), dict):
        raise err(
            "SCHEMA",
            f"Variant {name!r} file has no project payload",
            location={"project_id": project_id, "variant": canonical},
        )
    return canonical, path, payload


def _public_variant_meta(meta: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in meta.items() if k != "file"}


# ---------------------------------------------------------------- variants

def create_variant(
    s: Settings,
    project_id: str,
    name: str,
    *,
    from_variant: str | None = None,
    base_revision: int | None = None,
) -> dict[str, Any]:
    """Create an independent non-destructive variant from main or another variant."""
    _validate_artifact_name("variant", name)
    with project_lock(s, project_id):
        variants = manifest_section(s, project_id, "variants")
        existing = _find_casefold(variants, name)
        if existing is not None:
            raise err(
                "CONFLICT",
                f"Variant {name!r} already exists",
                location={"project_id": project_id, "variant": existing},
                suggestions=[{"action": "choose another variant name"}],
            )
        if from_variant:
            _, _, payload = _variant_state_file(s, project_id, from_variant)
            source = Project.model_validate(payload["project"])
            require_revision(f"{project_id}:{from_variant}", source.revision, base_revision)
            base_label = str(payload.get("name") or from_variant)
        else:
            source = load_project(s, project_id)
            require_revision(project_id, source.revision, base_revision)
            base_label = "main"
        safe = _validate_artifact_name("variant", name)
        rel = f".vidcraft/variants/{safe.casefold()}.json"
        target = _project_path(s, project_id, rel)
        if target.exists():
            raise err(
                "CONFLICT",
                f"Variant file already exists for {name!r}",
                location={"project_id": project_id, "variant": name},
            )
        project = source.model_copy(deep=True)
        project.project_id = project_id
        project.revision = 1
        base_project = source.model_copy(deep=True)
        payload = {
            "variant_schema_version": VARIANT_SCHEMA_VERSION,
            "name": name,
            "project_id": project_id,
            "base_variant": base_label,
            "base_revision": source.revision,
            "base_project": base_project.model_dump(mode="json"),
            "project": project.model_dump(mode="json"),
        }
        variants_dir(s, project_id).mkdir(parents=True, exist_ok=True)
        variant_history_dir(s, project_id).mkdir(parents=True, exist_ok=True)
        write_json(target, payload)
        write_json(variant_history_dir(s, project_id) / f"{safe.casefold()}.v1.json",
                   project.model_dump(mode="json"))
        meta = {
            "name": name,
            "file": rel,
            "variant_schema_version": VARIANT_SCHEMA_VERSION,
            "revision": 1,
            "base_variant": base_label,
            "base_revision": source.revision,
        }
        update_manifest_section(s, project_id, "variants", name, meta)
        return {**meta, "project_id": project_id, "created": True}


def list_variants(s: Settings, project_id: str) -> list[dict[str, Any]]:
    entries = manifest_section(s, project_id, "variants")
    out: list[dict[str, Any]] = []
    for name in sorted(entries):
        meta = entries[name]
        out.append({
            "name": name,
            "revision": int(meta.get("revision", 1) or 1),
            "base_variant": meta.get("base_variant", "main"),
            "base_revision": meta.get("base_revision"),
            "file": meta.get("file", ""),
            "exists": bool(meta.get("file"))
            and _project_path(s, project_id, str(meta["file"])).is_file(),
        })
    return out


def get_variant(s: Settings, project_id: str, name: str) -> Project:
    _, _, payload = _variant_state_file(s, project_id, name)
    project = Project.model_validate(payload["project"])
    project.project_id = project_id
    return project


def _save_variant_locked(
    s: Settings,
    project_id: str,
    canonical_name: str,
    path: Path,
    payload: dict[str, Any],
    project: Project,
) -> dict[str, Any]:
    project.project_id = project_id
    payload = dict(payload)
    payload["project"] = project.model_dump(mode="json")
    write_json(path, payload)
    safe = safe_artifact_name(canonical_name)
    history = variant_history_dir(s, project_id) / f"{safe.casefold()}.v{project.revision}.json"
    write_json(history, project.model_dump(mode="json"))
    existing = manifest_section(s, project_id, "variants").get(canonical_name, {})
    rel = str(existing.get("file") or f".vidcraft/variants/{safe.casefold()}.json")
    meta = {
        **existing,
        "name": canonical_name,
        "file": rel,
        "variant_schema_version": VARIANT_SCHEMA_VERSION,
        "revision": project.revision,
        "base_variant": payload.get("base_variant", existing.get("base_variant", "main")),
        "base_revision": int(payload.get("base_revision", existing.get("base_revision", 1)) or 1),
    }
    update_manifest_section(s, project_id, "variants", canonical_name, meta)
    return meta


def variant_patch(
    s: Settings,
    project_id: str,
    name: str,
    ops: list[dict[str, Any]],
    *,
    base_revision: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Apply typed timeline ops to one variant without touching main or peers."""
    with project_lock(s, project_id):
        canonical, path, payload = _variant_state_file(s, project_id, name)
        current = Project.model_validate(payload["project"])
        current.project_id = project_id
        require_revision(f"{project_id}:{canonical}", current.revision, base_revision)
        nxt, impact = apply_ops(current, ops)
        nxt.project_id = project_id
        diff = timeline_diff(current, nxt)
        would_be = current.revision + 1
        report: dict[str, Any] = {
            "schema_version": REPORT_SCHEMA_VERSION,
            "project_id": project_id,
            "variant": canonical,
            "dry_run": dry_run,
            "revision": current.revision,
            "would_be_revision": would_be,
            "changed": diff["summary"]["has_changes"],
            "impact": impact,
            "diff": diff,
        }
        if dry_run:
            report["applied"] = False
            return report
        nxt.revision = would_be
        _save_variant_locked(s, project_id, canonical, path, payload, nxt)
        report.update({"applied": True, "revision": would_be})
        return report


def revert_variant(
    s: Settings,
    project_id: str,
    name: str,
    revision: int,
    *,
    base_revision: int | None = None,
) -> dict[str, Any]:
    """Restore a variant to a prior variant revision as a new monotonic revision."""
    with project_lock(s, project_id):
        canonical, path, payload = _variant_state_file(s, project_id, name)
        current = Project.model_validate(payload["project"])
        current.project_id = project_id
        require_revision(f"{project_id}:{canonical}", current.revision, base_revision)
        if revision < 1 or revision > current.revision:
            raise err(
                "NOT_FOUND",
                f"Variant revision {revision} is not committed",
                location={"project_id": project_id, "variant": canonical, "revision": revision},
            )
        safe = safe_artifact_name(canonical)
        history = variant_history_dir(s, project_id) / f"{safe.casefold()}.v{revision}.json"
        if not history.is_file():
            raise err(
                "NOT_FOUND",
                f"Variant revision {revision} not found",
                location={"project_id": project_id, "variant": canonical, "revision": revision},
            )
        try:
            restored = Project.model_validate(json.loads(history.read_text(encoding="utf-8")))
        except Exception as exc:  # noqa: BLE001
            raise err(
                "SCHEMA",
                f"Variant revision {revision} is not valid: {exc}",
                location={"project_id": project_id, "variant": canonical, "revision": revision},
            ) from exc
        restored.project_id = project_id
        new_revision = current.revision + 1
        restored.revision = new_revision
        _save_variant_locked(s, project_id, canonical, path, payload, restored)
        return {
            "schema_version": REPORT_SCHEMA_VERSION,
            "project_id": project_id,
            "variant": canonical,
            "restored_from": revision,
            "previous_revision": current.revision,
            "new_revision": new_revision,
            "assets_untouched": True,
        }


# --------------------------------------------------------------- snapshots

def create_snapshot(
    s: Settings,
    project_id: str,
    name: str,
    *,
    label: str = "",
    variant: str | None = None,
    base_revision: int | None = None,
) -> dict[str, Any]:
    """Store an immutable named snapshot of main or a variant."""
    _validate_artifact_name("snapshot", name)
    with project_lock(s, project_id):
        snapshots = manifest_section(s, project_id, "snapshots")
        existing = _find_casefold(snapshots, name)
        if variant:
            canonical_variant, _, payload = _variant_state_file(s, project_id, variant)
            source_project = Project.model_validate(payload["project"])
            source_project.project_id = project_id
            require_revision(f"{project_id}:{canonical_variant}",
                             source_project.revision, base_revision)
            source = f"variant:{canonical_variant}"
        else:
            source_project = load_project(s, project_id)
            require_revision(project_id, source_project.revision, base_revision)
            source = "main"
        safe = _validate_artifact_name("snapshot", name)
        payload = {
            "snapshot_schema_version": SNAPSHOT_SCHEMA_VERSION,
            "name": name,
            "project_id": project_id,
            "source": source,
            "source_revision": source_project.revision,
            "label": label,
            "project": source_project.model_dump(mode="json"),
        }
        if existing is not None:
            old_meta = snapshots[existing]
            old_path = _project_path(s, project_id, str(old_meta.get("file") or ""))
            try:
                old_payload = json.loads(old_path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                old_payload = None
            if old_payload == payload:
                return {**old_meta, "project_id": project_id, "created": False,
                        "snapshot": old_meta.get("file", "")}
            raise err(
                "CONFLICT",
                f"Snapshot name {name!r} already identifies different content",
                location={"project_id": project_id, "snapshot": existing},
                suggestions=[{"action": "choose another snapshot name"}],
            )
        rel = f".vidcraft/snapshots/{safe.casefold()}.json"
        target = _project_path(s, project_id, rel)
        if target.exists():
            raise err(
                "CONFLICT",
                f"Snapshot file already exists for {name!r}",
                location={"project_id": project_id, "snapshot": name},
            )
        snapshots_dir(s, project_id).mkdir(parents=True, exist_ok=True)
        write_json(target, payload)
        meta = {
            "name": name,
            "file": rel,
            "snapshot_schema_version": SNAPSHOT_SCHEMA_VERSION,
            "source": source,
            "source_revision": source_project.revision,
            "label": label,
        }
        update_manifest_section(s, project_id, "snapshots", name, meta)
        return {**meta, "project_id": project_id, "created": True, "snapshot": rel}


def list_snapshots(s: Settings, project_id: str) -> list[dict[str, Any]]:
    entries = manifest_section(s, project_id, "snapshots")
    out: list[dict[str, Any]] = []
    for name in sorted(entries):
        meta = entries[name]
        out.append({
            "name": name,
            "source": meta.get("source", "main"),
            "source_revision": meta.get("source_revision"),
            "label": meta.get("label", ""),
            "file": meta.get("file", ""),
            "exists": bool(meta.get("file"))
            and _project_path(s, project_id, str(meta["file"])).is_file(),
        })
    return out


def restore_snapshot(
    s: Settings,
    project_id: str,
    name: str,
    *,
    target_variant: str | None = None,
    base_revision: int | None = None,
) -> dict[str, Any]:
    """Restore a named snapshot into main or a variant as a new revision."""
    with project_lock(s, project_id):
        snapshots = manifest_section(s, project_id, "snapshots")
        canonical = _find_casefold(snapshots, name)
        if canonical is None:
            raise err(
                "NOT_FOUND",
                f"Snapshot {name!r} not found",
                location={"project_id": project_id, "snapshot": name},
                suggestions=[{"action": "list_snapshots"}],
            )
        meta = snapshots[canonical]
        rel = str(meta.get("file") or "")
        path = _project_path(s, project_id, rel)
        if not path.is_file():
            raise err(
                "NOT_FOUND",
                f"Snapshot file for {name!r} is missing",
                location={"project_id": project_id, "snapshot": canonical, "file": rel},
            )
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            restored = Project.model_validate(payload["project"])
        except Exception as exc:  # noqa: BLE001
            raise err(
                "SCHEMA",
                f"Snapshot {name!r} is not valid: {exc}",
                location={"project_id": project_id, "snapshot": canonical},
            ) from exc
        restored.project_id = project_id
        source = str(payload.get("source", meta.get("source", "main")))
        if target_variant:
            vname, vpath, vpayload = _variant_state_file(s, project_id, target_variant)
            current = Project.model_validate(vpayload["project"])
            current.project_id = project_id
            require_revision(f"{project_id}:{vname}", current.revision, base_revision)
            previous = current.revision
            restored.revision = previous + 1
            _save_variant_locked(s, project_id, vname, vpath, vpayload, restored)
            return {
                "schema_version": REPORT_SCHEMA_VERSION,
                "project_id": project_id,
                "snapshot": canonical,
                "target": f"variant:{vname}",
                "source": source,
                "restored_from_revision": payload.get("source_revision"),
                "previous_revision": previous,
                "new_revision": restored.revision,
                "assets_untouched": True,
            }
        current_main = load_project(s, project_id)
        require_revision(project_id, current_main.revision, base_revision)
        previous = current_main.revision
        restored.revision = previous + 1
        save_revision(s, restored)
        return {
            "schema_version": REPORT_SCHEMA_VERSION,
            "project_id": project_id,
            "snapshot": canonical,
            "target": "main",
            "source": source,
            "restored_from_revision": payload.get("source_revision"),
            "previous_revision": previous,
            "new_revision": restored.revision,
            "assets_untouched": True,
        }


# -------------------------------------------------------------------- diffs

def timeline_diff(base: Project | dict[str, Any],
                  target: Project | dict[str, Any]) -> dict[str, Any]:
    """Deterministic structured diff between two timelines.

    Project identity/revision numbers are reported separately and never make
    identical timelines differ. All collections are emitted sorted by stable
    ids so repeated calls produce byte-identical JSON.
    """
    a = _as_project(base)
    b = _as_project(target)
    meta_fields = (
        "schema_version", "profile_id", "canvas", "timebase", "policy_id",
        "audio_duck", "audio_loudness",
    )
    meta_changes: list[dict[str, Any]] = []
    for field in meta_fields:
        before = _jsonable(getattr(a, field))
        after = _jsonable(getattr(b, field))
        if before != after:
            meta_changes.append({"field": field, "before": before, "after": after})

    a_tracks = {t.id: t for t in a.tracks}
    b_tracks = {t.id: t for t in b.tracks}
    tracks_added = sorted(set(b_tracks) - set(a_tracks))
    tracks_removed = sorted(set(a_tracks) - set(b_tracks))
    tracks_modified: list[dict[str, Any]] = []
    for tid in sorted(set(a_tracks) & set(b_tracks)):
        at, bt = a_tracks[tid], b_tracks[tid]
        changes = []
        for field in ("type", "muted", "locked"):
            av, bv = getattr(at, field), getattr(bt, field)
            if av != bv:
                changes.append({"field": field, "before": av, "after": bv})
        a_order = [c.id for c in at.clips]
        b_order = [c.id for c in bt.clips]
        if a_order != b_order:
            changes.append({"field": "clip_order", "before": a_order, "after": b_order})
        if changes:
            tracks_modified.append({"track_id": tid, "changes": changes})
    track_order_before = [t.id for t in a.tracks]
    track_order_after = [t.id for t in b.tracks]
    track_order_changed = track_order_before != track_order_after

    a_clips = {c.id: (t.id, c) for t in a.tracks for c in t.clips}
    b_clips = {c.id: (t.id, c) for t in b.tracks for c in t.clips}
    clips_added: list[dict[str, Any]] = []
    clips_removed: list[dict[str, Any]] = []
    clips_modified: list[dict[str, Any]] = []
    for cid in sorted(set(a_clips) | set(b_clips)):
        if cid not in a_clips:
            tid, clip = b_clips[cid]
            clips_added.append({
                "clip_id": cid, "track_id": tid,
                "start_frame": clip.start_frame,
                "duration_frames": clip.duration_frames,
                "text": clip.text,
            })
            continue
        if cid not in b_clips:
            tid, clip = a_clips[cid]
            clips_removed.append({
                "clip_id": cid, "track_id": tid,
                "start_frame": clip.start_frame,
                "duration_frames": clip.duration_frames,
                "text": clip.text,
            })
            continue
        a_tid, a_clip = a_clips[cid]
        b_tid, b_clip = b_clips[cid]
        a_dump = a_clip.model_dump(mode="json")
        b_dump = b_clip.model_dump(mode="json")
        if a_dump != b_dump or a_tid != b_tid:
            changes = []
            for field in sorted(set(a_dump) | set(b_dump)):
                if a_dump.get(field) != b_dump.get(field):
                    changes.append({
                        "field": field,
                        "before": _jsonable(a_dump.get(field)),
                        "after": _jsonable(b_dump.get(field)),
                    })
            entry: dict[str, Any] = {
                "clip_id": cid, "track_id": b_tid,
                "previous_track_id": a_tid,
                "changes": changes,
            }
            clips_modified.append(entry)

    def _transition_map(p: Project) -> dict[str, dict[str, Any]]:
        return {
            f"{tr.left_clip_id}->{tr.right_clip_id}": tr.model_dump(mode="json")
            for tr in p.transitions
        }

    a_trans, b_trans = _transition_map(a), _transition_map(b)
    transitions_added = [dict({"key": key, **b_trans[key]}) for key in sorted(set(b_trans) - set(a_trans))]
    transitions_removed = [dict({"key": key, **a_trans[key]}) for key in sorted(set(a_trans) - set(b_trans))]
    transitions_modified = [
        {"key": key, "changes": [
            {"field": field,
             "before": _jsonable(a_trans[key].get(field)),
             "after": _jsonable(b_trans[key].get(field))}
            for field in sorted(set(a_trans[key]) | set(b_trans[key]))
            if a_trans[key].get(field) != b_trans[key].get(field)
        ]}
        for key in sorted(set(a_trans) & set(b_trans))
        if a_trans[key] != b_trans[key]
    ]

    def _list_delta(before: list[Any], after: list[Any]) -> dict[str, Any]:
        before_c = Counter(_canonical(item) for item in before)
        after_c = Counter(_canonical(item) for item in after)
        added = sorted((after_c - before_c).elements())
        removed = sorted((before_c - after_c).elements())
        return {
            "changed": bool(added or removed),
            "added": [_jsonable(json.loads(item)) for item in added],
            "removed": [_jsonable(json.loads(item)) for item in removed],
        }

    markers = _list_delta(list(a.markers), list(b.markers))
    multicam = _list_delta(list(a.multicam_groups), list(b.multicam_groups))

    changed_sections = []
    if meta_changes:
        changed_sections.append("project")
    if tracks_added or tracks_removed or tracks_modified or track_order_changed:
        changed_sections.append("tracks")
    if clips_added or clips_removed or clips_modified:
        changed_sections.append("clips")
    if transitions_added or transitions_removed or transitions_modified:
        changed_sections.append("transitions")
    if markers["changed"]:
        changed_sections.append("markers")
    if multicam["changed"]:
        changed_sections.append("multicam_groups")
    summary = {
        "has_changes": bool(changed_sections),
        "changed_sections": changed_sections,
        "project_fields_changed": [item["field"] for item in meta_changes],
        "tracks_added": len(tracks_added),
        "tracks_removed": len(tracks_removed),
        "tracks_modified": len(tracks_modified),
        "clips_added": len(clips_added),
        "clips_removed": len(clips_removed),
        "clips_modified": len(clips_modified),
        "transitions_added": len(transitions_added),
        "transitions_removed": len(transitions_removed),
        "transitions_modified": len(transitions_modified),
        "markers_changed": markers["changed"],
    }
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "base_revision": a.revision,
        "target_revision": b.revision,
        "base_fingerprint": _fingerprint(_project_fingerprint_payload(a)),
        "target_fingerprint": _fingerprint(_project_fingerprint_payload(b)),
        "project": {"changes": meta_changes},
        "tracks": {
            "added": tracks_added,
            "removed": tracks_removed,
            "modified": tracks_modified,
            "order_before": track_order_before,
            "order_after": track_order_after,
            "order_changed": track_order_changed,
        },
        "clips": {
            "added": clips_added,
            "removed": clips_removed,
            "modified": clips_modified,
        },
        "transitions": {
            "added": transitions_added,
            "removed": transitions_removed,
            "modified": transitions_modified,
        },
        "markers": markers,
        "multicam_groups": multicam,
        "summary": summary,
    }


def _project_fingerprint_payload(project: Project) -> dict[str, Any]:
    data = project.model_dump(mode="json")
    data.pop("revision", None)
    data.pop("project_id", None)
    return data


def diff_variants(s: Settings, project_id: str, source_variant: str = "main",
                  target_variant: str = "main") -> dict[str, Any]:
    """Diff ``main`` or two named variants; deterministic and read-only."""
    source = load_project(s, project_id) if source_variant == "main" else get_variant(s, project_id, source_variant)
    target = load_project(s, project_id) if target_variant == "main" else get_variant(s, project_id, target_variant)
    report = timeline_diff(source, target)
    report["source"] = source_variant
    report["target"] = target_variant
    return report


def _scope_state(project: Project, scope: str) -> Any:
    if scope == "captions":
        tracks = []
        for track in sorted((t for t in project.tracks if t.type == "text"), key=lambda t: t.id):
            clips = sorted(
                (c.model_dump(mode="json") for c in track.clips),
                key=lambda item: (int(item.get("start_frame", 0)), str(item.get("id", ""))),
            )
            tracks.append({
                "id": track.id, "type": track.type,
                "muted": track.muted, "locked": track.locked,
                "clips": clips,
            })
        return {"text_tracks": tracks}
    if scope == "markers":
        return {"markers": sorted((_canonical(m) for m in project.markers))}
    if scope == "audio":
        tracks = []
        for track in sorted((t for t in project.tracks if t.type == "audio"), key=lambda t: t.id):
            tracks.append(track.model_dump(mode="json"))
        return {"audio_tracks": tracks}
    if scope == "all":
        return _project_fingerprint_payload(project)
    raise err(
        "SCHEMA",
        f"Unknown sync scope {scope!r}",
        location={"scope": scope},
        suggestions=[{"scope": list(SUPPORTED_SYNC_SCOPES)}],
    )


def _apply_scope(target: Project, source: Project, scope: str) -> Project:
    if scope == "all":
        data = source.model_dump(mode="json")
        data["project_id"] = target.project_id
        data["revision"] = target.revision
        return Project.model_validate(data)
    updated = target.model_copy(deep=True)
    if scope == "captions":
        source_tracks = {t.id: t for t in source.tracks if t.type == "text"}
        old_text_clip_ids = {
            c.id for t in updated.tracks if t.type == "text" for c in t.clips
        }
        new_tracks: list[Track] = []
        used: set[str] = set()
        for track in updated.tracks:
            if track.type != "text":
                new_tracks.append(track)
                continue
            replacement = source_tracks.get(track.id)
            if replacement is not None:
                new_tracks.append(replacement.model_copy(deep=True))
                used.add(track.id)
        for track in source.tracks:
            if track.type == "text" and track.id not in used:
                new_tracks.append(track.model_copy(deep=True))
        updated.tracks = new_tracks
        new_text_clip_ids = {
            c.id for t in updated.tracks if t.type == "text" for c in t.clips
        }
        removed_ids = old_text_clip_ids - new_text_clip_ids
        if removed_ids:
            updated.transitions = [
                tr for tr in updated.transitions
                if tr.left_clip_id not in removed_ids and tr.right_clip_id not in removed_ids
            ]
    elif scope == "markers":
        updated.markers = [dict(m) for m in source.markers]
    elif scope == "audio":
        source_tracks = {t.id: t for t in source.tracks if t.type == "audio"}
        new_tracks = []
        used = set()
        for track in updated.tracks:
            if track.type != "audio":
                new_tracks.append(track)
                continue
            replacement = source_tracks.get(track.id)
            if replacement is not None:
                new_tracks.append(replacement.model_copy(deep=True))
                used.add(track.id)
        for track in source.tracks:
            if track.type == "audio" and track.id not in used:
                new_tracks.append(track.model_copy(deep=True))
        updated.tracks = new_tracks
    else:
        raise err("SCHEMA", f"Unknown sync scope {scope!r}", location={"scope": scope})
    validate_project(updated)
    return updated


def selective_sync(
    s: Settings,
    project_id: str,
    source_variant: str,
    target_variant: str,
    *,
    scope: str = "captions",
    dry_run: bool = False,
    base_revision: int | None = None,
) -> dict[str, Any]:
    """Copy one change scope from source to target variant, refusing conflicts.

    ``captions`` replaces only text tracks on the target; audio, video,
    project policies, and all other tracks are preserved byte-for-byte in the
    timeline model. If the target has local edits in that scope that differ
    from both its base snapshot and the source, a ``CONFLICT`` is raised
    instead of silently merging.
    """
    if scope not in SUPPORTED_SYNC_SCOPES:
        raise err(
            "SCHEMA",
            f"Unknown sync scope {scope!r}",
            location={"scope": scope},
            suggestions=[{"scope": list(SUPPORTED_SYNC_SCOPES)}],
        )
    with project_lock(s, project_id):
        source_name, _, source_payload = _variant_state_file(s, project_id, source_variant)
        target_name, target_path, target_payload = _variant_state_file(s, project_id, target_variant)
        source_project = Project.model_validate(source_payload["project"])
        target_project = Project.model_validate(target_payload["project"])
        source_project.project_id = project_id
        target_project.project_id = project_id
        require_revision(f"{project_id}:{target_name}",
                         target_project.revision, base_revision)
        base_raw = target_payload.get("base_project")
        if not isinstance(base_raw, dict):
            base_project = target_project
        else:
            base_project = Project.model_validate(base_raw)

        source_state = _canonical(_scope_state(source_project, scope))
        target_state = _canonical(_scope_state(target_project, scope))
        base_state = _canonical(_scope_state(base_project, scope))

        audio_before = _canonical([
            t.model_dump(mode="json") for t in target_project.tracks if t.type == "audio"
        ])
        base_report: dict[str, Any] = {
            "schema_version": REPORT_SCHEMA_VERSION,
            "project_id": project_id,
            "source_variant": source_name,
            "target_variant": target_name,
            "scope": scope,
            "dry_run": dry_run,
        }
        if source_state == target_state:
            return {
                **base_report,
                "status": "no_changes",
                "changed": False,
                "target_revision": target_project.revision,
                "previous_revision": target_project.revision,
                "audio_tracks_untouched": True,
            }
        if target_state != base_state and target_state != source_state:
            raise err(
                "CONFLICT",
                f"Variant {target_name!r} has conflicting {scope} changes; refusing auto-merge",
                location={
                    "project_id": project_id,
                    "source_variant": source_name,
                    "target_variant": target_name,
                    "scope": scope,
                },
                details={
                    "source_changed_since_base": source_state != base_state,
                    "target_changed_since_base": True,
                    "scope": scope,
                },
                suggestions=[{
                    "action": "revert the target scope to its base or discard one side; "
                              "conflicts are never auto-merged",
                }],
            )
        updated = _apply_scope(target_project, source_project, scope)
        updated.project_id = project_id
        diff = timeline_diff(target_project, updated)
        audio_after = _canonical([
            t.model_dump(mode="json") for t in updated.tracks if t.type == "audio"
        ])
        preserved_tracks = sorted(
            t.id for t in target_project.tracks if t.type != "text" or scope != "captions"
        ) if scope == "captions" else sorted(
            t.id for t in target_project.tracks if t.type != "audio" or scope != "audio"
        )
        updated_tracks = sorted(
            {c["clip_id"] for c in diff["clips"]["added"] + diff["clips"]["removed"] + diff["clips"]["modified"]}
        )
        report = {
            **base_report,
            "changed": diff["summary"]["has_changes"],
            "audio_tracks_untouched": audio_before == audio_after,
            "preserved_tracks": preserved_tracks,
            "touched_clip_ids": updated_tracks,
            "diff": diff,
        }
        if dry_run:
            return {
                **report,
                "status": "dry_run",
                "applied": False,
                "target_revision": target_project.revision,
                "previous_revision": target_project.revision,
                "would_be_revision": target_project.revision + 1,
            }
        previous = target_project.revision
        updated.revision = previous + 1
        _save_variant_locked(s, project_id, target_name, target_path, target_payload, updated)
        return {
            **report,
            "status": "applied",
            "applied": True,
            "previous_revision": previous,
            "target_revision": updated.revision,
        }


def apply_selective_sync(
    s: Settings,
    project_id: str,
    source_variant: str,
    target_variant: str,
    *,
    scope: str = "captions",
    dry_run: bool = False,
    base_revision: int | None = None,
) -> dict[str, Any]:
    """Backward-friendly alias for :func:`selective_sync`."""
    return selective_sync(
        s, project_id, source_variant, target_variant,
        scope=scope, dry_run=dry_run, base_revision=base_revision,
    )


def merge_variants(
    s: Settings,
    project_id: str,
    source_variant: str,
    target_variant: str,
    *,
    dry_run: bool = False,
    base_revision: int | None = None,
) -> dict[str, Any]:
    """Whole-timeline fast-forward sync that refuses any divergent target edits."""
    return selective_sync(
        s, project_id, source_variant, target_variant,
        scope="all", dry_run=dry_run, base_revision=base_revision,
    )


# ------------------------------------------------------------ visual A/B diff

def visual_frame_diff(
    frame_a: str | Path,
    frame_b: str | Path,
    *,
    threshold: int = 0,
) -> dict[str, Any]:
    """Deterministic pixel diff between two RGB frames (A/B comparison helper)."""
    if threshold < 0 or threshold > 255:
        raise err("SCHEMA", "threshold must be 0..255", location={"threshold": threshold})
    path_a = Path(frame_a).expanduser()
    path_b = Path(frame_b).expanduser()
    for label, path in (("frame_a", path_a), ("frame_b", path_b)):
        if not path.is_file():
            raise err(
                "NOT_FOUND",
                f"{label} image not found: {path}",
                location={label: str(path)},
            )
    try:
        with Image.open(path_a) as im_a, Image.open(path_b) as im_b:
            rgb_a = im_a.convert("RGB")
            rgb_b = im_b.convert("RGB")
            if rgb_a.size != rgb_b.size:
                raise err(
                    "SCHEMA",
                    "Frames have different dimensions",
                    location={"frame_a": str(path_a), "frame_b": str(path_b)},
                    details={"frame_a_size": list(rgb_a.size),
                             "frame_b_size": list(rgb_b.size)},
                )
            arr_a = np.asarray(rgb_a, dtype=np.int16)
            arr_b = np.asarray(rgb_b, dtype=np.int16)
    except OSError as exc:
        raise err(
            "MEDIA",
            f"Frame could not be decoded: {exc}",
            location={"frame_a": str(path_a), "frame_b": str(path_b)},
        ) from exc
    absdiff = np.abs(arr_a - arr_b)
    max_channel = absdiff.max(axis=2)
    changed_mask = max_channel > threshold
    changed_pixels = int(changed_mask.sum())
    height, width = int(changed_mask.shape[0]), int(changed_mask.shape[1])
    total = width * height
    bbox: list[int] | None = None
    if changed_pixels:
        ys, xs = np.where(changed_mask)
        xs_list = [int(v) for v in xs]
        ys_list = [int(v) for v in ys]
        bbox = [min(xs_list), min(ys_list), max(xs_list) + 1, max(ys_list) + 1]
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "width": width,
        "height": height,
        "threshold": int(threshold),
        "identical": changed_pixels == 0,
        "mean_abs_diff": round(float(absdiff.mean()), 6),
        "max_abs_diff": int(absdiff.max()),
        "changed_pixels": changed_pixels,
        "total_pixels": total,
        "changed_pixel_ratio": round(changed_pixels / total, 6) if total else 0.0,
        "bbox": bbox,
        "fingerprint_a": hashlib.sha256(arr_a.astype(np.uint8).tobytes()).hexdigest(),
        "fingerprint_b": hashlib.sha256(arr_b.astype(np.uint8).tobytes()).hexdigest(),
    }


frame_diff = visual_frame_diff


def read_variant_manifest(s: Settings, project_id: str) -> dict[str, Any]:
    """Raw optional manifest metadata for diagnostics/tests."""
    manifest = read_manifest(s, project_id)
    return {
        "variants": manifest.get("variants", {}),
        "snapshots": manifest.get("snapshots", {}),
    }

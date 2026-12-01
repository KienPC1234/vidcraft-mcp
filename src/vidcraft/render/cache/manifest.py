"""Segment manifests: bind a plan fingerprint to per-segment content keys.

A manifest is a plain JSON-ready dict::

    {"version": 1,
     "plan_fingerprint": <cache_keys.plan_fingerprint(plan)>,
     "delivery_signature": <delivery dict or None>,
     "chunk_frames": <int>,
     "segments": [{"id", "start_frame", "end_frame", "key", "node_ids"}],
     "manifest_key": <cache_keys.manifest_key(segments)>}

``build_segment_manifest`` is pure (no I/O).  ``verify_manifest`` is
read-only: it calls ``CacheStore.get`` per segment key and reports which
segments are reusable.  ``is_usable`` is the single promotion gate: only a
fully verified manifest may skip rendering.
"""
from __future__ import annotations

from typing import Any

from vidcraft.render import planner
from vidcraft.render.cache_keys import manifest_key, plan_fingerprint
from vidcraft.render.cache_store import CacheStore
from vidcraft.render.ir_v2 import RenderPlanV2

MANIFEST_VERSION = 1


def build_segment_manifest(plan: RenderPlanV2, chunk_frames: int = 120,
                           delivery: dict[str, Any] | None = None,
                           ) -> dict[str, Any]:
    """Return the segment manifest for ``plan`` (no I/O).

    Every segment carries its content key (``planner.segment_key``: the
    segment's nodes plus their transitive upstream producers, hashed with
    the plan fingerprint).  ``manifest_key`` commits to the whole segment
    list; any node/param/timing edit re-keys exactly the affected segments.
    """
    segments = planner.plan_segments(plan, chunk_frames)
    entries = [{
        "id": segment.id,
        "start_frame": segment.start_frame,
        "end_frame": segment.end_frame,
        "key": planner.segment_key(plan, segment),
        "node_ids": list(segment.node_ids),
    } for segment in segments]
    return {
        "version": MANIFEST_VERSION,
        "plan_fingerprint": plan_fingerprint(plan),
        "delivery_signature": dict(delivery) if delivery else None,
        "chunk_frames": chunk_frames,
        "segments": entries,
        "manifest_key": manifest_key(entries),
    }


def verify_manifest(manifest: dict[str, Any],
                    store: CacheStore) -> dict[str, Any]:
    """Verify every segment key against ``store`` (reads only, no writes).

    A segment counts as cached **only** when ``store.get`` validates its
    ``meta.json``.  Anything else — a missing directory, a key mismatch, an
    unreadable meta, or an interrupted ``put`` whose temporary directory was
    never published — lands in ``missing``/``invalid`` and must re-render.
    Partial or interrupted payloads are never presented as usable.
    """
    entries = manifest.get("segments") or []
    expected = manifest.get("manifest_key")
    intact = expected is None or manifest_key(entries) == expected
    cached: list[str] = []
    missing: list[str] = []
    invalid: list[str] = []
    reusable: set[str] = set()
    invalidated: set[str] = set()
    for entry in entries:
        key = entry.get("key", "")
        node_ids = list(entry.get("node_ids") or [])
        if store.get(key) is not None:
            cached.append(entry.get("id", ""))
            reusable.update(node_ids)
            continue
        invalidated.update(node_ids)
        try:
            exists = store.key_path(key).exists()
        except Exception:  # noqa: BLE001 — unhashable key shape: invalid
            exists = False
        if exists:
            invalid.append(entry.get("id", ""))
        else:
            missing.append(entry.get("id", ""))
    return {
        "manifest_intact": intact,
        "complete": intact and not missing and not invalid,
        "cached": sorted(cached),
        "missing": sorted(missing),
        "invalid": sorted(invalid),
        "reusable_nodes": len(reusable),
        "invalidated_nodes": len(invalidated),
        "reusable": sorted(reusable),
        "invalidated": sorted(invalidated),
    }


def is_usable(manifest: dict[str, Any], store: CacheStore) -> bool:
    """Return True only when the manifest is intact and every segment hits."""
    return bool(verify_manifest(manifest, store)["complete"])

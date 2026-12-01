"""Segment-manifest cache helpers (master plan v3.6 §28, §41).

This package answers one question the :class:`CacheStore` cannot: *is the
cached render for this exact plan still complete and trustworthy?*  A
manifest binds a plan fingerprint to one content key per segment
(``planner.segment_key``); verification re-validates every key through
``CacheStore.get`` before any byte is reused.

Reuse rules (never violated)
----------------------------
* Only entries whose ``meta.json`` validates through ``CacheStore.get``
  count as cached.  A missing directory, a key mismatch, an unreadable
  ``meta.json`` or an interrupted ``put`` (temporary directory, never
  published) all verify as **not cached** — the segment re-renders.
* Different content must use a different key.  Publishing under an existing
  key is an idempotent overwrite of the *same* bytes, never a merge.
* ``project_revision`` alone never invalidates: the manifest commits to the
  plan fingerprint (graph content), so a marker-only edit reuses every
  segment while any node/param/timing edit re-keys exactly the segments
  whose transitive closure changed.
"""
from vidcraft.render.cache.manifest import (
    build_segment_manifest,
    is_usable,
    verify_manifest,
)

__all__ = ["build_segment_manifest", "is_usable", "verify_manifest"]

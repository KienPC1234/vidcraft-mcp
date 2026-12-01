"""Pure segment planner over ``RenderPlanV2`` (master plan v3.6 §28, §41).

Nothing in this module renders, writes files, or submits jobs.  It answers
three questions without I/O:

* how long is the plan in integer project frames (:func:`plan_duration`);
* which fixed-size chunks cover that duration, and which nodes overlap each
  chunk (:func:`plan_segments`);
* what cache key and hit/miss report does that produce
  (:func:`segment_key`, :func:`cache_report`, :func:`plan_cost`).

Spans are half-open ``[start, end)`` in project frames.  A node is part of
every chunk its span overlaps, so a long source appears in several segments
and is reused only where the cached key matches.  Zero-duration nodes are
attached to the chunk containing their ``start_frame`` (the last chunk if the
start sits exactly on the plan duration) so they are never silently dropped.

``segment_key`` builds a *subplan* from the segment's nodes plus their
transitive upstream producers and hashes that with
:func:`cache_keys.plan_fingerprint`.  Changing a node in the segment or one of
its dependencies changes the key; editing an unrelated node elsewhere in the
plan does not invalidate this segment.  The subplan keeps the plan's width,
height, timebase, schema version and revision, and sorts nodes by id so node
order in an unrelated part of the graph cannot create a false hit.  No
absolute path, clock or environment value enters a key.
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from vidcraft.domain.errors import err
from vidcraft.render.cache_keys import hash_key, plan_fingerprint
from vidcraft.render.cache_store import CacheStore
from vidcraft.render.ir_v2 import RenderPlanV2


class Segment(BaseModel):
    """One half-open timeline chunk and the plan nodes overlapping it."""

    id: str
    start_frame: int
    end_frame: int
    node_ids: list[str]


def plan_duration(plan: RenderPlanV2) -> int:
    """Return the plan end frame: ``max(start + duration)``, minimum 1.

    A plan with no nodes has zero duration.  A plan whose nodes all have zero
    duration still spans one frame; the planner never emits an empty segment
    list for a non-empty plan.
    """
    if not plan.nodes:
        return 0
    end = max(node.start_frame + node.duration_frames for node in plan.nodes)
    return max(end, 1)


def _chunk_index(frame: int, chunk_frames: int, duration: int) -> int:
    """Chunk index containing ``frame``; boundary starts clamp to the last one."""
    bounded = min(max(frame, 0), max(duration - 1, 0))
    return bounded // chunk_frames


def plan_segments(plan: RenderPlanV2, chunk_frames: int = 120) -> list[Segment]:
    """Split ``[0, plan_duration(plan))`` into half-open chunks.

    ``chunk_frames`` must be a positive integer.  The final chunk is partial
    when the duration is not a multiple of the chunk size.  Node ids are
    sorted and de-duplicated per segment for determinism.
    """
    if isinstance(chunk_frames, bool) or not isinstance(chunk_frames, int) \
            or chunk_frames <= 0:
        raise err(
            "SCHEMA",
            "chunk_frames must be a positive integer",
            location={"chunk_frames": chunk_frames},
            suggestions=[{"hint": "pass e.g. 120 frames per segment"}],
        )

    duration = plan_duration(plan)
    segments: list[Segment] = []
    for start in range(0, duration, chunk_frames):
        end = min(start + chunk_frames, duration)
        node_ids: set[str] = set()
        for node in plan.nodes:
            if node.duration_frames == 0:
                index = _chunk_index(node.start_frame, chunk_frames, duration)
                belongs = index == start // chunk_frames
            else:
                node_end = node.start_frame + node.duration_frames
                belongs = node.start_frame < end and start < node_end
            if belongs:
                node_ids.add(node.id)
        segments.append(Segment(
            id=f"seg_{start}_{end}",
            start_frame=start,
            end_frame=end,
            node_ids=sorted(node_ids),
        ))
    return segments


def _segment_subplan(plan: RenderPlanV2, segment: Segment) -> RenderPlanV2:
    """Return the segment's nodes plus every transitively reachable producer.

    The frame span alone is not enough: a node inside the chunk can consume a
    source that starts earlier (or lives entirely outside the chunk).  The
    closure follows ``node.inputs`` values that exist in this plan, ignores
    dangling references, and is cycle-safe.  Nodes are sorted by id so node
    order in the original plan never changes the key.
    """
    by_id = {node.id: node for node in plan.nodes}
    selected: set[str] = set()
    stack = [node_id for node_id in segment.node_ids if node_id in by_id]
    while stack:
        node_id = stack.pop()
        if node_id in selected:
            continue
        selected.add(node_id)
        for source in by_id[node_id].inputs.values():
            if source in by_id and source not in selected:
                stack.append(source)
    return RenderPlanV2(
        schema_version=plan.schema_version,
        project_revision=plan.project_revision,
        width=plan.width,
        height=plan.height,
        timebase=plan.timebase,
        nodes=[by_id[node_id] for node_id in sorted(selected)],
        outputs=[],
        diagnostics=[],
    )


def segment_key(plan: RenderPlanV2, segment: Segment) -> str:
    """Return the content address of the segment's relevant subplan.

    Only nodes in ``segment.node_ids`` and their transitive upstream
    producers are hashed.  Editing an unrelated node elsewhere in the plan no
    longer invalidates this segment; editing a node in the segment or one of
    its dependencies does.  The whole-plan width, height, timebase and schema
    version still participate, as does the segment's frame span.
    """
    subplan = _segment_subplan(plan, segment)
    return hash_key(
        "segment",
        plan_fingerprint(subplan),
        segment.start_frame,
        segment.end_frame,
        sorted(segment.node_ids),
    )


def cache_report(plan: RenderPlanV2, store: CacheStore,
                 chunk_frames: int = 120) -> dict[str, Any]:
    """Report segment cache hits/misses without writing anything.

    A segment counts as cached only when ``store.get`` validates its
    ``meta.json``.  ``reusable_nodes`` / ``invalidated_nodes`` are the sizes of
    the union of node ids in cached / missing segments; a node spanning both
    a hit and a miss is counted in both, because only part of its work is
    reusable.
    """
    segments = plan_segments(plan, chunk_frames)
    cached_ids: list[str] = []
    missing_ids: list[str] = []
    reusable: set[str] = set()
    invalidated: set[str] = set()
    for segment in segments:
        if store.get(segment_key(plan, segment)) is not None:
            cached_ids.append(segment.id)
            reusable.update(segment.node_ids)
        else:
            missing_ids.append(segment.id)
            invalidated.update(segment.node_ids)
    return {
        "segments": len(segments),
        "cached_segments": len(cached_ids),
        "missing_segments": len(missing_ids),
        "cached": cached_ids,
        "missing": missing_ids,
        "reusable_nodes": len(reusable),
        "invalidated_nodes": len(invalidated),
    }


def plan_cost(plan: RenderPlanV2, segments: list[Segment]) -> dict[str, int]:
    """Return coarse planning cost counts; no timing or byte estimate."""
    return {
        "node_count": len(plan.nodes),
        "segment_count": len(segments),
        "frame_count": sum(node.duration_frames for node in plan.nodes),
        "max_segment_nodes": max(
            (len(segment.node_ids) for segment in segments),
            default=0,
        ),
    }

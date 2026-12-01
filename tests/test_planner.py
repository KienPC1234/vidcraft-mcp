"""Segment planner tests (master plan v3.6 §28, §41)."""
from __future__ import annotations

import pytest

from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import Timebase
from vidcraft.render.cache_store import CacheStore
from vidcraft.render.ir_v2 import IRNodeV2, RenderPlanV2
from vidcraft.render.planner import (
    Segment,
    cache_report,
    plan_cost,
    plan_duration,
    plan_segments,
    segment_key,
)


def _node(node_id: str, start: int, duration: int,
          params: dict | None = None) -> IRNodeV2:
    return IRNodeV2(
        id=node_id,
        kind="color_source",
        start_frame=start,
        duration_frames=duration,
        params=params or {},
    )


def _plan(nodes: list[IRNodeV2]) -> RenderPlanV2:
    return RenderPlanV2(
        project_revision=1,
        width=1920,
        height=1080,
        timebase=Timebase(fps_num=30, fps_den=1),
        nodes=nodes,
        outputs=[],
    )


# ---------------------------------------------------------------- duration
def test_plan_duration_empty_zero_and_zero_duration_nodes():
    assert plan_duration(_plan([])) == 0
    assert plan_duration(_plan([_node("a", 0, 0)])) == 1
    assert plan_duration(_plan([_node("a", 100, 0)])) == 100
    assert plan_duration(_plan([_node("a", 0, 100), _node("b", 100, 50)])) == 150


# ---------------------------------------------------------------- segments
def test_chunk_boundaries_and_last_partial_chunk():
    plan = _plan([_node("a", 0, 300)])
    segments = plan_segments(plan, chunk_frames=120)

    assert [s.id for s in segments] == [
        "seg_0_120", "seg_120_240", "seg_240_300",
    ]
    assert [(s.start_frame, s.end_frame) for s in segments] == [
        (0, 120), (120, 240), (240, 300),
    ]
    assert all(s.node_ids == ["a"] for s in segments)


def test_overlap_and_zero_duration_node_assignment():
    plan = _plan([
        _node("a", 0, 100),
        _node("b", 100, 40),
        _node("c", 250, 10),
        _node("z50", 50, 0),
        _node("z120", 120, 0),
        _node("z260", 260, 0),  # exactly at duration; clamps to last segment
    ])
    segments = plan_segments(plan, chunk_frames=120)

    assert [s.id for s in segments] == ["seg_0_120", "seg_120_240", "seg_240_260"]
    assert segments[0].node_ids == ["a", "b", "z50"]
    assert segments[1].node_ids == ["b", "z120"]
    assert segments[2].node_ids == ["c", "z260"]


def test_plan_segments_validates_chunk_frames():
    plan = _plan([_node("a", 0, 10)])
    for bad in (0, -1, 1.5, True):
        with pytest.raises(DomainError) as caught:
            plan_segments(plan, chunk_frames=bad)
        assert caught.value.payload["code"] == "SCHEMA"


def test_empty_plan_has_no_segments():
    assert plan_segments(_plan([])) == []


# --------------------------------------------------------------------- keys
def test_segment_key_is_deterministic():
    plan = _plan([_node("a", 0, 120), _node("b", 120, 120)])
    segment = plan_segments(plan)[0]
    assert segment_key(plan, segment) == segment_key(plan, segment)
    assert len(segment_key(plan, segment)) == 64


def test_segment_key_changes_when_a_node_param_changes():
    first = _plan([_node("a", 0, 120, {"color": "red"})])
    second = _plan([_node("a", 0, 120, {"color": "blue"})])
    first_segment = plan_segments(first)[0]
    second_segment = plan_segments(second)[0]

    assert segment_key(first, first_segment) != segment_key(second, second_segment)


def test_segment_key_only_invalidates_the_affected_chunk():
    first = _plan([
        _node("a", 0, 120, {"color": "red"}),
        _node("b", 120, 120, {"color": "red"}),
    ])
    second = _plan([
        _node("a", 0, 120, {"color": "red"}),
        _node("b", 120, 120, {"color": "blue"}),
    ])
    first_segments = plan_segments(first)
    second_segments = plan_segments(second)

    # Node b is outside chunk 0's closure: its edit must not invalidate chunk 0.
    assert segment_key(first, first_segments[0]) == \
        segment_key(second, second_segments[0])
    assert segment_key(first, first_segments[1]) != \
        segment_key(second, second_segments[1])


def test_segment_key_follows_dependency_edge_outside_chunk_span():
    def dependency_plan(color: str) -> RenderPlanV2:
        source = IRNodeV2(
            id="a", kind="color_source", start_frame=0, duration_frames=120,
            params={"color": color},
        )
        consumer = IRNodeV2(
            id="b", kind="transform2d", start_frame=120, duration_frames=120,
            inputs={"frame": "a"},
        )
        return _plan([consumer, source])  # reversed order, sorted in subplan

    first = dependency_plan("red")
    second = dependency_plan("blue")
    first_segments = plan_segments(first)
    second_segments = plan_segments(second)

    assert first_segments[1].node_ids == ["b"]  # source span is chunk 0 only
    # b consumes a, so a's edit must invalidate chunk 1 as well.
    assert segment_key(first, first_segments[1]) != \
        segment_key(second, second_segments[1])


def test_segment_key_ignores_node_order_inside_segment():
    plan = _plan([_node("a", 0, 120), _node("b", 0, 120)])
    segment = plan_segments(plan)[0]
    reordered = Segment(
        id=segment.id,
        start_frame=segment.start_frame,
        end_frame=segment.end_frame,
        node_ids=["b", "a"],
    )
    assert segment_key(plan, segment) == segment_key(plan, reordered)


# ------------------------------------------------------------------ report
def test_cache_report_hits_misses_and_modified_plan(tmp_path):
    store = CacheStore(tmp_path / "render")
    plan = _plan([_node("a", 0, 120), _node("b", 120, 120)])
    segments = plan_segments(plan)

    report = cache_report(plan, store)
    assert report == {
        "segments": 2,
        "cached_segments": 0,
        "missing_segments": 2,
        "cached": [],
        "missing": ["seg_0_120", "seg_120_240"],
        "reusable_nodes": 0,
        "invalidated_nodes": 2,
    }
    assert store.stats()["entries"] == 0  # report never writes

    store.put(segment_key(plan, segments[0]), {"seg.bin": b"a"})
    report = cache_report(plan, store)
    assert report["cached_segments"] == 1
    assert report["missing_segments"] == 1
    assert report["cached"] == ["seg_0_120"]
    assert report["missing"] == ["seg_120_240"]
    assert report["reusable_nodes"] == 1
    assert report["invalidated_nodes"] == 1

    store.put(segment_key(plan, segments[1]), {"seg.bin": b"b"})
    report = cache_report(plan, store)
    assert report["cached_segments"] == 2
    assert report["missing_segments"] == 0
    assert report["reusable_nodes"] == 2
    assert report["invalidated_nodes"] == 0

    # A changed parameter only invalidates the segment whose closure contains
    # it; the disjoint chunk stays a hit.
    modified = _plan([
        _node("a", 0, 120, {"color": "green"}),
        _node("b", 120, 120),
    ])
    report = cache_report(modified, store)
    assert report["cached_segments"] == 1
    assert report["missing_segments"] == 1
    assert report["cached"] == ["seg_120_240"]
    assert report["missing"] == ["seg_0_120"]
    assert report["reusable_nodes"] == 1
    assert report["invalidated_nodes"] == 1
    assert store.stats()["entries"] == 2  # still no writes

    # Changing a node inside the second segment invalidates it too: no false
    # hit for a modified plan.
    modified_both = _plan([
        _node("a", 0, 120, {"color": "green"}),
        _node("b", 120, 120, {"color": "green"}),
    ])
    report = cache_report(modified_both, store)
    assert report["cached_segments"] == 0
    assert report["missing_segments"] == 2
    assert report["reusable_nodes"] == 0
    assert report["invalidated_nodes"] == 2
    assert store.stats()["entries"] == 2


def test_cache_report_empty_plan(tmp_path):
    store = CacheStore(tmp_path / "render")
    assert cache_report(_plan([]), store) == {
        "segments": 0,
        "cached_segments": 0,
        "missing_segments": 0,
        "cached": [],
        "missing": [],
        "reusable_nodes": 0,
        "invalidated_nodes": 0,
    }
    assert not (tmp_path / "render").exists()


# -------------------------------------------------------------------- cost
def test_plan_cost_counts_nodes_frames_and_max_segment_width():
    plan = _plan([
        _node("a", 0, 100),
        _node("b", 100, 40),
        _node("c", 250, 10),
    ])
    segments = plan_segments(plan, chunk_frames=120)

    assert plan_cost(plan, segments) == {
        "node_count": 3,
        "segment_count": 3,
        "frame_count": 150,
        "max_segment_nodes": 2,
    }

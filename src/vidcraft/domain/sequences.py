"""Nested-sequence helpers. Pure math + graph checks, no I/O.

Mounts are references, never copies: a mount clip is a pure window
[src_in, src_in + need) into the mounted project's timeline. Parent timing
always wins; nested frames map to parent frames with one rounding per
boundary (Fraction exact, int only at the edge).
"""
from __future__ import annotations

from fractions import Fraction

MAX_SEQUENCE_DEPTH = 4


def collect_refs(project) -> set[str]:
    """All sequence ids mounted anywhere in a project."""
    out: set[str] = set()
    for t in project.tracks:
        for c in t.clips:
            sid = getattr(c, "sequence_id", "") or ""
            if sid:
                out.add(sid)
    return out


def validate_closure(root_id: str, projects: dict) -> None:
    """Strict gate: every ref resolves, no cycles, depth within budget.

    `projects` maps id -> Project and must contain root_id plus every
    transitively referenced project. Raises DomainError on any violation.
    """
    from vidcraft.domain.errors import err as _err

    if root_id not in projects:
        raise _err("NOT_FOUND", f"Sequence project {root_id} not loaded",
                    location={"project_id": root_id})
    # missing refs
    for pid, p in projects.items():
        for ref in collect_refs(p):
            if ref not in projects:
                raise _err("NOT_FOUND", f"Sequence {ref} mounted by {pid} not found",
                            location={"project_id": pid, "sequence_id": ref},
                            suggestions=[{"hint": "mount an existing project id"}])
    # cycle: DFS from root over mount edges
    color: dict[str, int] = {}

    def visit(pid: str, stack: list[str]) -> None:
        color[pid] = 1
        stack.append(pid)
        for ref in collect_refs(projects[pid]):
            if color.get(ref) == 1:
                loop = " -> ".join(stack + [ref])
                raise _err("SCHEMA", f"Sequence cycle: {loop}",
                            location={"project_id": pid, "sequence_id": ref},
                            suggestions=[{"hint": "unmount one side of the loop"}])
            if color.get(ref) is None:
                visit(ref, stack)
        stack.pop()
        color[pid] = 2

    visit(root_id, [])
    # depth: longest mount chain from root
    memo: dict[str, int] = {}

    def depth(pid: str) -> int:
        if pid in memo:
            return memo[pid]
        refs = collect_refs(projects[pid])
        d = 0 if not refs else 1 + max(depth(r) for r in refs)
        memo[pid] = d
        return d

    if depth(root_id) > MAX_SEQUENCE_DEPTH:
        raise _err("SCHEMA",
                    f"Sequence nesting deeper than {MAX_SEQUENCE_DEPTH}",
                    location={"project_id": root_id},
                    suggestions=[{"hint": "flatten one level before mounting"}])


def parent_span_of_nested(parent_start: int, nested_start: int,
                          parent_fps: Fraction, nested_fps: Fraction) -> Fraction:
    """Parent frame (fractional) where nested frame 0 lands."""
    return Fraction(parent_start) - Fraction(nested_start) * parent_fps / nested_fps


def nested_to_parent(nested_frame: int, zero: Fraction,
                     parent_fps: Fraction, nested_fps: Fraction) -> int:
    """One rounding per boundary: nested frame -> parent frame (int)."""
    return int(round(zero + Fraction(nested_frame) * parent_fps / nested_fps))

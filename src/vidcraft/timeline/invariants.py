"""Timeline invariants: overlap + final project validation (no mutation)."""
from __future__ import annotations

from vidcraft.domain import errors as E
from vidcraft.domain.models import Project, Track


def group_of(project: Project) -> dict[str, str]:
    """clip_id -> multicam group id (angles of one take may overlap)."""
    out: dict[str, str] = {}
    for g in project.multicam_groups or []:
        for cid in g.get("clip_ids", []) or []:
            out[cid] = g.get("id", "")
    return out


def check_no_overlap(track: Track, group_of_map: dict[str, str] | None = None) -> None:
    if track.type in ("audio", "text", "overlay"):
        return  # mixed (audio), stacked (overlay) or concurrent (captions) by design
    group_of_map = group_of_map or {}
    spans = sorted(
        [(c.start_frame, c.start_frame + c.duration_frames, c.id) for c in track.clips if c.enabled],
    )
    for (s1, e1, i1), (s2, e2, i2) in zip(spans, spans[1:]):
        same_group = group_of_map.get(i1) and group_of_map.get(i1) == group_of_map.get(i2)
        if s2 < e1 and not same_group:
            raise E.err(
                "OVERLAP",
                f"Clips overlap on track {track.id}",
                message_vi=f"Clip chồng lấn trên track {track.id}",
                location={"track_id": track.id, "clip_id": i1},
                details={"span_a": [s1, e1], "span_b": [s2, e2]},
                suggestions=[{"op": "move_clip", "hint": "move second clip to end frame"}],
            )


def validate_project(nxt: Project) -> None:
    """Final per-patch checks: overlap, empty clips, video source rule."""
    groups = group_of(nxt)
    for t in nxt.tracks:
        check_no_overlap(t, groups)
        for c in t.clips:
            if c.duration_frames <= 0:
                raise E.err("SCHEMA", "Clip has no duration", location={"clip_id": c.id})
            has_asset = bool(c.asset_id)
            has_seq = bool(getattr(c, "sequence_id", "") or "")
            has_vcm = getattr(c, "vcm", None) is not None
            if has_vcm and (has_asset or has_seq):
                raise E.err(
                    "SCHEMA",
                    "VCM clips cannot also carry asset_id / sequence_id "
                    "(exactly one source per clip)",
                    location={"clip_id": c.id},
                    suggestions=[{"hint": "set asset_id/sequence_id to empty, or "
                                          "drop the vcm reference"}],
                )
            if t.type == "video" and not has_vcm and has_asset == has_seq:
                raise E.err("SCHEMA", "Video clips need exactly one of asset_id / sequence_id",
                            location={"clip_id": c.id})
            if has_seq and t.type != "video":
                raise E.err("SCHEMA", "Sequence mounts live on video tracks only",
                            location={"clip_id": c.id, "track_id": t.id})

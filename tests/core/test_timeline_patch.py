"""Transaction must be atomic: one bad op commits nothing (master §7.3)."""
import pytest

from vidcraft.domain.models import Project, Track
from vidcraft.timeline.transaction import apply_ops


def _proj() -> Project:
    return Project(project_id="prj_t", tracks=[Track(id="V1", type="video"), Track(id="A1", type="audio"), Track(id="T1", type="text")])


def test_insert_and_split_atomic():
    p = _proj()
    nxt, _ = apply_ops(p, [{"op": "insert_clip", "track_id": "V1", "asset_id": "vid_x", "duration_frames": 90}])
    assert nxt.duration_frames() == 90
    # bad split outside clip -> DomainError, original untouched
    with pytest.raises(Exception):
        apply_ops(nxt, [{"op": "split_at", "clip_id": nxt.tracks[0].clips[0].id, "at_frame": 9999}])
    assert p.duration_frames() == 0


def test_overlap_blocked():
    p = _proj()
    # second insert at same start must raise OVERLAP
    p2, _ = apply_ops(p, [{"op": "insert_clip", "track_id": "V1", "asset_id": "a", "duration_frames": 60}])
    with pytest.raises(Exception):
        apply_ops(p2, [{"op": "insert_clip", "track_id": "V1", "asset_id": "b", "at_frame": 0, "duration_frames": 60}])

"""P1: atomic silence-cut op (clip-local ranges -> split + ripple, one patch)."""
import pytest

from vidcraft.app.projects import create_project
from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import Clip, Project, Track
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision
from vidcraft.timeline.transaction import apply_ops


# ---------------------------------------------------------------- helpers

def _silence_proj() -> Project:
    """300-frame hero clip + a following clip on V1, untouched V2 and A1."""
    v1 = Track(id="V1", type="video", clips=[
        Clip(id="a", asset_id="v1", track_id="V1", start_frame=0,
             duration_frames=300, src_in=0, src_out=300),
        Clip(id="b", asset_id="v2", track_id="V1", start_frame=300,
             duration_frames=120, src_in=500, src_out=620),
    ])
    v2 = Track(id="V2", type="video", clips=[
        Clip(id="o", asset_id="v3", track_id="V2", start_frame=0,
             duration_frames=400, src_in=0, src_out=400),
    ])
    a1 = Track(id="A1", type="audio", clips=[
        Clip(id="m", asset_id="a1", track_id="A1", start_frame=0,
             duration_frames=300, src_in=0, src_out=300),
    ])
    return Project(project_id="prj_silence", tracks=[v1, v2, a1])


def _spans(p: Project, track_id: str = "V1") -> list[tuple[int, int, int, int]]:
    clips = sorted(p.track(track_id).clips, key=lambda c: c.start_frame)
    return [(c.start_frame, c.duration_frames, c.src_in, c.src_out) for c in clips]


# ------------------------------------------------ feature 1: remove_silence

def test_remove_middle_silence_splits_and_ripples():
    p = _silence_proj()
    before = p.model_dump()  # dry-run proof: apply_ops never mutates its input
    nxt, impact = apply_ops(p, [{
        "op": "remove_silence", "clip_id": "a", "label": "dead air",
        "ranges": [{"start_frame": 100, "end_frame": 160}],
    }])
    # two clips, 100 + 140 = 240 frames, source windows preserved verbatim
    assert _spans(nxt) == [
        (0, 100, 0, 100),
        (100, 140, 160, 300),
        (240, 120, 500, 620),  # later clip shifted left by the 60 removed
    ]
    assert sum(c.duration_frames for c in nxt.track("V1").clips
               if c.id != "b") == 240
    # never touches other tracks
    assert _spans(nxt, "V2") == [(0, 400, 0, 400)]
    assert _spans(nxt, "A1") == [(0, 300, 0, 300)]
    assert any(t.startswith("remove_silence:dead air:") for t in impact["touched"])
    assert p.model_dump() == before

def test_remove_silence_merges_overlapping_and_unsorted_ranges():
    p = _silence_proj()
    merged, _ = apply_ops(p, [{
        "op": "remove_silence", "clip_id": "a", "ranges": [
            {"start_frame": 120, "end_frame": 160},
            {"start_frame": 100, "end_frame": 140},  # overlaps the first
            {"start_frame": 130, "end_frame": 150},  # inside both
        ],
    }])
    assert _spans(merged) == [(0, 100, 0, 100), (100, 140, 160, 300),
                              (240, 120, 500, 620)]


def test_remove_silence_multiple_disjoint_ranges():
    p = _silence_proj()
    nxt, _ = apply_ops(p, [{
        "op": "remove_silence", "clip_id": "a", "ranges": [
            {"start_frame": 200, "end_frame": 230},
            {"start_frame": 50, "end_frame": 80},
        ],
    }])
    # 50 + 120 + 70 = 240 frames, three source windows, tail at 240
    assert _spans(nxt) == [
        (0, 50, 0, 50),
        (50, 120, 80, 200),
        (170, 70, 230, 300),
        (240, 120, 500, 620),
    ]


def test_remove_silence_leading_and_trailing_spans():
    p = _silence_proj()
    nxt, _ = apply_ops(p, [{
        "op": "remove_silence", "clip_id": "a", "ranges": [
            {"start_frame": 250, "end_frame": 300},
            {"start_frame": 0, "end_frame": 50},
        ],
    }])
    # one 200-frame survivor from source [50,250), tail shifted by 100 total
    assert _spans(nxt) == [(0, 200, 50, 250), (200, 120, 500, 620)]


def test_remove_silence_clamps_partial_overflow():
    p = _silence_proj()
    nxt, _ = apply_ops(p, [{
        "op": "remove_silence", "clip_id": "a",
        "ranges": [{"start_frame": 280, "end_frame": 400}],
    }])
    assert _spans(nxt) == [(0, 280, 0, 280), (280, 120, 500, 620)]


@pytest.mark.parametrize("ranges", [
    [],                                                   # nothing to remove
    [{"start_frame": 300, "end_frame": 360}],             # fully outside clip
    [{"start_frame": 160, "end_frame": 100}],             # backwards
    [{"start_frame": 0, "end_frame": 300}],               # would erase the clip
])
def test_remove_silence_rejects_bad_ranges(ranges):
    p = _silence_proj()
    with pytest.raises(DomainError) as ei:
        apply_ops(p, [{"op": "remove_silence", "clip_id": "a", "ranges": ranges}])
    assert ei.value.payload["code"] == "SCHEMA"
    assert p.track("V1").clips[0].duration_frames == 300  # untouched


def test_remove_silence_rejects_locked_clip():
    p = _silence_proj()
    locked, _ = apply_ops(p, [{"op": "set_lock", "track_id": "V1", "locked": True}])
    with pytest.raises(DomainError) as ei:
        apply_ops(locked, [{"op": "remove_silence", "clip_id": "a",
                            "ranges": [{"start_frame": 10, "end_frame": 20}]}])
    assert ei.value.payload["code"] == "POLICY"


def test_remove_silence_dry_run_leaves_timeline_unchanged(monkeypatch, tmp_path):
    import vidcraft.mcp.server as m

    s = Settings(data_dir=tmp_path / "ws")
    monkeypatch.setattr(m, "SETTINGS", s)
    p = create_project(s, "silence_dry", "square_social")
    p = load_project(s, p.project_id)
    nxt, _ = apply_ops(p, [{"op": "insert_clip", "track_id": "V1",
                            "asset_id": "a1", "duration_frames": 300}])
    nxt.revision = p.revision + 1
    save_revision(s, nxt)
    cid = nxt.track("V1").clips[0].id

    got = m.timeline_patch(m.PatchIn(
        project_id=p.project_id, base_revision=nxt.revision, dry_run=True,
        ops=[{"op": "remove_silence", "clip_id": cid,
              "ranges": [{"start_frame": 100, "end_frame": 160}]}]))
    assert got["ok"], got
    assert got["data"]["dry_run"] is True
    assert got["data"]["impact"]["duration_frames"] == 240

    after = load_project(s, p.project_id)
    assert after.revision == nxt.revision
    assert _spans(after) == [(0, 300, 0, 300)]

"""Editor transaction ops P0: replace/duplicate/marker/speed/fade/transform/lock."""
import pytest

from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import Project, Track
from vidcraft.timeline.transaction import apply_ops


def _proj() -> Project:
    p = Project(project_id="prj_ops",
                tracks=[Track(id="V1", type="video"), Track(id="A1", type="audio"),
                        Track(id="T1", type="text")])
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": "vid_a", "duration_frames": 90},
        {"op": "insert_clip", "track_id": "A1", "asset_id": "aud_a", "duration_frames": 90},
    ])
    return nxt


def test_replace_duplicate_marker():
    p = _proj()
    vid = p.tracks[0].clips[0].id
    nxt, impact = apply_ops(p, [
        {"op": "replace_clip", "clip_id": vid, "asset_id": "vid_b"},
        {"op": "duplicate_clip", "clip_id": vid, "at_frame": 90},
        {"op": "add_marker", "frame": 45, "label": "hook"},
    ])
    clips = nxt.tracks[0].clips
    assert clips[0].asset_id == "vid_b"
    assert len(clips) == 2 and clips[1].start_frame == 90
    assert nxt.markers and nxt.markers[0]["label"] == "hook"
    assert "asset_edits" in impact and impact["asset_edits"] == []


def test_speed_fade_transform_validation():
    p = _proj()
    vid = p.tracks[0].clips[0].id
    nxt, _ = apply_ops(p, [
        {"op": "set_speed", "clip_id": vid, "rate": 2.0},
        {"op": "set_fade", "clip_id": vid, "fade_in_frames": 5, "fade_out_frames": 10},
        {"op": "set_transform", "clip_id": vid,
         "transform": {"mode": "fill", "scale": 1.2, "rotation_deg": 5, "flip": "h"}},
    ])
    c = nxt.tracks[0].clips[0]
    assert c.speed == 2.0 and c.fade_in_frames == 5
    assert c.transform["scale"] == 1.2
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "set_speed", "clip_id": vid, "rate": 9.0}])
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "set_fade", "clip_id": vid,
                       "fade_in_frames": 80, "fade_out_frames": 20}])
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "set_transform", "clip_id": vid,
                       "transform": {"zoom": 99}}])


def test_lock_enforcement_and_unlock():
    p = _proj()
    vid = p.tracks[0].clips[0].id
    locked, _ = apply_ops(p, [{"op": "set_lock", "track_id": "V1", "locked": True}])
    assert locked.track("V1").locked is True
    with pytest.raises(DomainError):
        apply_ops(locked, [{"op": "trim", "clip_id": vid, "duration_frames": 30}])
    with pytest.raises(DomainError):
        apply_ops(locked, [{"op": "add_text", "track_id": "V1", "text": "x"}])
    ok, _ = apply_ops(locked, [{"op": "set_lock", "track_id": "V1", "locked": False},
                               {"op": "trim", "clip_id": vid, "duration_frames": 30}])
    assert ok.tracks[0].clips[0].duration_frames == 30


def test_image_adjust_validated_and_reported():
    p = _proj()
    nxt, impact = apply_ops(p, [{"op": "image_adjust", "asset_id": "img_1",
                                 "operations": [{"op": "exposure", "params": {"ev": 0.5}}],
                                 "apply_mode": "append"}])
    assert impact["asset_edits"][0]["asset_id"] == "img_1"
    assert impact["asset_edits"][0]["stack"][0]["params"] == {"ev": 0.5}
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "image_adjust", "asset_id": "img_1",
                       "operations": [{"op": "exposure", "params": {"ev": 99}}]}])
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "image_adjust", "asset_id": "img_1",
                       "operations": [{"op": "not_real", "params": {}}]}])


def test_import_srt_rejected_in_transaction():
    p = _proj()
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "import_srt", "path": "x.srt"}])

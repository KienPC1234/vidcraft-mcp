"""P1 editing ops: ripple/slip/slide/roll, EQ, ducking, loudness, motion."""
import pytest

from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import Project, Track
from vidcraft.timeline.transaction import apply_ops


def _proj() -> Project:
    p = Project(project_id="prj_p1",
                tracks=[Track(id="V1", type="video"), Track(id="A1", type="audio")])
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": "v1", "duration_frames": 60},
        {"op": "insert_clip", "track_id": "V1", "asset_id": "v2", "duration_frames": 60},
        {"op": "insert_clip", "track_id": "V1", "asset_id": "v3", "duration_frames": 60},
        {"op": "insert_clip", "track_id": "A1", "asset_id": "a1", "duration_frames": 90},
    ])
    return nxt


def _ids(p):
    return [c.id for c in p.tracks[0].clips]


def test_ripple_delete_closes_gap():
    p = _proj()
    mid = _ids(p)[1]
    nxt, _ = apply_ops(p, [{"op": "ripple_delete", "clip_id": mid}])
    clips = nxt.tracks[0].clips
    assert [c.start_frame for c in clips] == [0, 60]
    assert nxt.duration_frames() == 120


def test_slip_shifts_source_window():
    p = _proj()
    cid = _ids(p)[0]
    nxt, _ = apply_ops(p, [{"op": "slip", "clip_id": cid, "delta_frames": 10}])
    c = nxt.tracks[0].clips[0]
    assert (c.src_in, c.src_out) == (10, 70) and c.duration_frames == 60
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "slip", "clip_id": cid, "delta_frames": -1}])


def test_slide_preserves_span():
    p = _proj()
    ids = _ids(p)
    nxt, _ = apply_ops(p, [{"op": "slide", "clip_id": ids[1], "delta_frames": 20}])
    spans = [(c.start_frame, c.duration_frames) for c in nxt.tracks[0].clips]
    assert spans == [(0, 60), (80, 60), (140, 40)]
    assert nxt.duration_frames() == 180  # total span unchanged
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "slide", "clip_id": ids[1], "delta_frames": 200}])


def test_roll_moves_shared_edit():
    p = _proj()
    ids = _ids(p)
    nxt, _ = apply_ops(p, [{"op": "roll", "left_clip_id": ids[0],
                            "right_clip_id": ids[1], "delta_frames": 10}])
    a, b = nxt.tracks[0].clips[0], nxt.tracks[0].clips[1]
    assert (a.duration_frames, b.start_frame, b.duration_frames, b.src_in) == (70, 70, 50, 10)
    assert nxt.duration_frames() == 180  # total unchanged
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "roll", "left_clip_id": ids[0],
                        "right_clip_id": ids[2], "delta_frames": 5}])  # not adjacent


def test_set_eq_ranges():
    p = _proj()
    cid = p.tracks[1].clips[0].id
    nxt, _ = apply_ops(p, [{"op": "set_eq", "clip_id": cid, "low_db": 3.0,
                            "hp_hz": 80, "lp_hz": 12000}])
    assert nxt.tracks[1].clips[0].eq["low"] == 3.0
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "set_eq", "clip_id": cid, "mid_db": 99}])
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "set_eq", "clip_id": cid, "hp_hz": 500, "lp_hz": 100}])


def test_set_ducking_and_loudness_validation():
    p = _proj()
    nxt, _ = apply_ops(p, [{"op": "set_ducking", "voice_track": "A1",
                            "music_tracks": ["A2"], "threshold_db": -20,
                            "ratio": 4.0, "attack_ms": 20, "release_ms": 400}])
    assert nxt.audio_duck["ratio"] == 4.0
    nxt2, _ = apply_ops(nxt, [{"op": "set_ducking", "music_tracks": []}])
    assert nxt2.audio_duck == {}
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "set_ducking", "voice_track": "A1",
                        "music_tracks": ["A2"], "ratio": 99}])
    n3, _ = apply_ops(p, [{"op": "set_loudness", "target_lufs": -16.0, "true_peak": -1.0}])
    assert n3.audio_loudness == {"target_lufs": -16.0, "true_peak": -1.0, "mode": "single"}
    n4, _ = apply_ops(n3, [{"op": "set_loudness", "enabled": False}])
    assert n4.audio_loudness == {}
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "set_loudness", "target_lufs": -3.0, "true_peak": -1.0}])


def test_motion_add_clear_validation():
    p = _proj()
    cid = _ids(p)[0]
    keys = [{"frame": 0, "value": 1.0, "interp": "linear"},
            {"frame": 60, "value": 1.5, "interp": "smooth"}]
    nxt, _ = apply_ops(p, [{"op": "motion_add", "clip_id": cid,
                            "property": "scale", "keyframes": keys}])
    assert len(nxt.tracks[0].clips[0].motion["scale"]) == 2
    with pytest.raises(DomainError):  # opacity restricted to 0/1 endpoints
        apply_ops(p, [{"op": "motion_add", "clip_id": cid, "property": "opacity",
                       "keyframes": [{"frame": 0, "value": 0.5}]}])
    ok, _ = apply_ops(p, [{"op": "motion_add", "clip_id": cid, "property": "opacity",
                           "keyframes": [{"frame": 0, "value": 0.0},
                                         {"frame": 60, "value": 1.0}]}])
    assert ok.tracks[0].clips[0].motion["opacity"][1]["value"] == 1.0
    with pytest.raises(DomainError):  # duplicate frames after append
        apply_ops(ok, [{"op": "motion_add", "clip_id": cid, "property": "opacity",
                        "keyframes": [{"frame": 30, "value": 0.0},
                                      {"frame": 30, "value": 1.0}]}])
    cleared, _ = apply_ops(ok, [{"op": "motion_clear", "clip_id": cid, "property": "scale"}])
    assert "scale" not in cleared.tracks[0].clips[0].motion
    assert "opacity" in cleared.tracks[0].clips[0].motion


def test_add_track_and_locked_track_guard():
    p = _proj()
    nxt, _ = apply_ops(p, [{"op": "add_track", "track_id": "V2", "type": "overlay"}])
    assert nxt.track("V2").type == "overlay"
    with pytest.raises(DomainError):
        apply_ops(nxt, [{"op": "add_track", "track_id": "V2", "type": "overlay"}])
    with pytest.raises(DomainError):
        apply_ops(nxt, [{"op": "add_track", "track_id": "X1", "type": "nope"}])
    locked, _ = apply_ops(nxt, [{"op": "set_lock", "track_id": "V2", "locked": True}])
    with pytest.raises(DomainError):
        apply_ops(locked, [{"op": "insert_clip", "track_id": "V2",
                            "asset_id": "x", "duration_frames": 10}])


def test_set_channels_and_eq_extended_validation():
    p = _proj()
    cid = p.tracks[1].clips[0].id
    nxt, _ = apply_ops(p, [{"op": "set_channels", "clip_id": cid, "layout": "mono"}])
    assert nxt.tracks[1].clips[0].audio_layout == "mono"
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "set_channels", "clip_id": cid, "layout": "5.1"}])
    nxt, _ = apply_ops(p, [{"op": "set_eq", "clip_id": cid, "denoise": 0.5,
                            "comp_ratio": 4.0, "comp_threshold_db": -18.0}])
    assert nxt.tracks[1].clips[0].eq["denoise"] == 0.5
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "set_eq", "clip_id": cid, "denoise": 2.0}])
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "set_eq", "clip_id": cid, "comp_ratio": 99}])


def test_caption_words_validation():
    p = _proj()
    nxt, _ = apply_ops(p, [{"op": "add_text", "track_id": "T1", "text": "Hi",
                            "start_frame": 0, "duration_frames": 60}])
    tcid = nxt.tracks[2].clips[0].id
    ok, _ = apply_ops(nxt, [{"op": "caption_words", "clip_id": tcid, "words": [
        {"text": "Hi", "start_ms": 0, "end_ms": 500},
        {"text": "there", "start_ms": 500, "end_ms": 1500}]}])
    assert len(ok.tracks[2].clips[0].words) == 2
    with pytest.raises(DomainError):  # overlapping words
        apply_ops(nxt, [{"op": "caption_words", "clip_id": tcid, "words": [
            {"text": "a", "start_ms": 0, "end_ms": 600},
            {"text": "b", "start_ms": 500, "end_ms": 900}]}])
    with pytest.raises(DomainError):  # wrong track kind
        apply_ops(nxt, [{"op": "caption_words",
                         "clip_id": nxt.tracks[0].clips[0].id, "words": [
            {"text": "a", "start_ms": 0, "end_ms": 100}]}])
    with pytest.raises(DomainError):  # empty text
        apply_ops(nxt, [{"op": "caption_words", "clip_id": tcid, "words": [
            {"text": " ", "start_ms": 0, "end_ms": 100}]}])

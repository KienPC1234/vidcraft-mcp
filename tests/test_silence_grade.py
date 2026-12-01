"""P1: atomic silence-cut op + keyframed brightness/contrast/saturation grade.

Feature 1 is a pure transaction op (split_at + ripple_delete machinery), so it
is covered by timeline tests plus one server-level dry-run proof. Feature 2 has
a pure validation/build test and one deliberately tiny 160x120 1s render.
"""
import subprocess
from pathlib import Path

import cv2
import pytest

from vidcraft.app.projects import create_project
from vidcraft.app.service import asset_paths, ingest_local
from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import Canvas, Clip, Project, Track
from vidcraft.render import ffmpeg_backend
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


# ------------------------------ feature 2: keyframed brightness/contrast/sat

def test_grade_motion_bounds_and_audio_rejection():
    p = _silence_proj()
    ok, _ = apply_ops(p, [
        {"op": "motion_add", "clip_id": "a", "property": "brightness",
         "keyframes": [{"frame": 0, "value": 0.0},
                       {"frame": 300, "value": -0.5, "interp": "smooth"}]},
        {"op": "motion_add", "clip_id": "a", "property": "contrast",
         "keyframes": [{"frame": 0, "value": 1.0}, {"frame": 300, "value": 2.0}]},
        {"op": "motion_add", "clip_id": "a", "property": "saturation",
         "keyframes": [{"frame": 0, "value": 0.0}, {"frame": 300, "value": 2.0}]},
    ])
    motion = ok.track("V1").clips[0].motion
    assert motion["brightness"][1] == {"frame": 300, "value": -0.5, "interp": "smooth"}
    assert motion["contrast"][1]["value"] == 2.0
    assert motion["saturation"][0]["value"] == 0.0

    for prop, value in (("brightness", 1.5), ("brightness", -1.5),
                        ("contrast", -0.1), ("contrast", 2.5),
                        ("saturation", -0.1), ("saturation", 2.5)):
        with pytest.raises(DomainError) as ei:
            apply_ops(p, [{"op": "motion_add", "clip_id": "a", "property": prop,
                           "keyframes": [{"frame": 0, "value": value}]}])
        assert ei.value.payload["code"] == "SCHEMA"

    # existing properties keep their old behavior
    still, _ = apply_ops(p, [{"op": "motion_add", "clip_id": "a", "property": "scale",
                              "keyframes": [{"frame": 0, "value": 1.0},
                                            {"frame": 300, "value": 1.4}]}])
    assert still.track("V1").clips[0].motion["scale"][1]["value"] == 1.4

    # audio clips take gain envelopes, never a picture grade
    with pytest.raises(DomainError) as ei:
        apply_ops(p, [{"op": "motion_add", "clip_id": "m", "property": "brightness",
                       "keyframes": [{"frame": 0, "value": 0.0}]}])
    assert "video" in ei.value.payload["message"]


def test_grade_render_adds_nothing_without_keyframes():
    import ffmpeg as _ff

    stream = _ff.input("whatever.mp4").video
    assert ffmpeg_backend._apply_video_grade(stream, {}, 30.0) is stream
    assert ffmpeg_backend._apply_video_grade(
        stream, {"opacity": [{"frame": 0, "value": 0.0}]}, 30.0) is stream


def _gray_video(s: Settings, path, dur: float = 1.0) -> str:
    r = subprocess.run([s.ffmpeg_bin, "-hide_banner", "-v", "error",
                        "-f", "lavfi", "-i",
                        f"color=c=gray:s=160x120:r=30:d={dur}",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)],
                       capture_output=True, text=True, timeout=60, shell=False)
    assert r.returncode == 0, r.stderr[:300]
    return str(path)


def _mean_luma(path, at_sec: float) -> float:
    cap = cv2.VideoCapture(str(path))
    assert cap.isOpened()
    cap.set(cv2.CAP_PROP_POS_MSEC, at_sec * 1000)
    ok, frame = cap.read()
    cap.release()
    assert ok and frame is not None
    return float(frame.mean())


def test_keyframed_brightness_ramp_renders_darker(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p = create_project(s, "grade", "square_social")
    aid = ingest_local(s, p.project_id,
                       Path(_gray_video(s, tmp_path / "gray.mp4")))["asset_id"]
    p = load_project(s, p.project_id)
    nxt, _ = apply_ops(p, [{"op": "insert_clip", "track_id": "V1",
                            "asset_id": aid, "duration_frames": 30}])
    cid = nxt.track("V1").clips[0].id
    nxt2, _ = apply_ops(nxt, [{
        "op": "motion_add", "clip_id": cid, "property": "brightness",
        "keyframes": [{"frame": 0, "value": 0.0},
                      {"frame": 30, "value": -0.5}]}])
    nxt2.canvas = Canvas(width=160, height=120)  # tiny render, same 1s/30f
    nxt2.revision = p.revision + 1
    save_revision(s, nxt2)
    out = s.project_dir(p.project_id) / "renders" / "grade.mp4"
    ffmpeg_backend.render_project(s, nxt2, asset_paths(s, p.project_id), out,
                                  crf=30, preset="veryfast")

    first, last = _mean_luma(out, 0.05), _mean_luma(out, 0.9)
    assert first > 100  # gray source stays gray at keyframe 0
    assert last < first - 40  # ramp reaches visibly darker by the tail

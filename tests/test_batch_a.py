"""Batch A goldens: auto-deinterlace, snapping, J/L cut, transcript search."""
from vidcraft.app.projects import create_project
from vidcraft.app.assets import save_assets_manifest
from vidcraft.domain.models import Canvas, Clip, Project, Timebase, Track
from vidcraft.media import transcripts as TR
from vidcraft.render import ffmpeg_backend as FB
from vidcraft.render import qa as QA
from vidcraft.settings import Settings
from vidcraft.timeline.transaction import apply_ops


def _proj() -> Project:
    v = Track(id="V1", type="video", clips=[
        Clip(id="v0", asset_id="a", track_id="V1", src_in=0, src_out=100,
             start_frame=0, duration_frames=100),
        Clip(id="v1", asset_id="a", track_id="V1", src_in=0, src_out=50,
             start_frame=120, duration_frames=50),
    ])
    a = Track(id="A1", type="audio", clips=[
        Clip(id="a0", asset_id="s", track_id="A1", src_in=0, src_out=120,
             start_frame=10, duration_frames=120),
    ])
    return Project(project_id="batch_a", timebase=Timebase(fps_num=30, fps_den=1),
                   canvas=Canvas(width=1080, height=1920), tracks=[v, a])


def test_should_deinterlace_matrix():
    assert FB.should_deinterlace({"deinterlace": True}, {"interlaced": False}) is True
    assert FB.should_deinterlace({"deinterlace": False}, {"interlaced": True}) is False
    assert FB.should_deinterlace({}, {"interlaced": True, "field_order": "tb"}) is True
    assert FB.should_deinterlace({}, {"interlaced": False}) is False
    assert FB.should_deinterlace(None, None) is False


def test_preflight_interlace_warns():
    p = _proj()
    meta = {"a": {"interlaced": True, "field_order": "tb"}}
    rep = QA.preflight(p, {"a": "x.mp4", "s": "y.wav"}, meta, None)
    assert rep["ok"] is True
    assert any("INTERLACED_AUTO_YADIF" in w for w in rep["warns"])
    p2, _ = apply_ops(p, [{"op": "set_transform", "clip_id": "v0",
                           "transform": {"deinterlace": False}}])
    rep2 = QA.preflight(p2, {"a": "x.mp4", "s": "y.wav"}, meta, None)
    assert any("INTERLACED_KEPT" in w for w in rep2["warns"])


def test_snap_insert_and_move():
    p = _proj()
    nxt, impact = apply_ops(p, [{"op": "insert_clip", "track_id": "V1",
                                 "asset_id": "a", "at_frame": 103,
                                 "duration_frames": 10, "snap_frames": 10}])
    assert impact["snapped"] and impact["snapped"][0]["applied"] == 100
    moved, impact2 = apply_ops(nxt, [{"op": "move_clip", "clip_id": "v1",
                                      "to_frame": 112, "snap_frames": 8}])
    assert impact2["snapped"] and impact2["snapped"][0]["applied"] == 110
    assert moved.find_clip("v1")[1].start_frame == 110


def test_jcut_splits_video_and_audio_differently():
    p = _proj()
    nxt, impact = apply_ops(p, [{"op": "jcut", "video_clip_id": "v0",
                                 "audio_clip_id": "a0",
                                 "at_video_frame": 40, "at_audio_frame": 60}])
    vt = nxt.track("V1")
    at = nxt.track("A1")
    assert len(vt.clips) == 3 and len(at.clips) == 2
    v_spans = sorted((c.start_frame, c.start_frame + c.duration_frames) for c in vt.clips)
    assert (0, 40) in v_spans and (40, 100) in v_spans
    a_spans = sorted((c.start_frame, c.start_frame + c.duration_frames) for c in at.clips)
    assert (10, 60) in a_spans and (60, 130) in a_spans
    assert any(str(t).startswith("jcut:") for t in impact["touched"])


def test_jcut_rejects_outside_points():
    import pytest

    from vidcraft.domain.errors import DomainError

    p = _proj()
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "jcut", "video_clip_id": "v0", "audio_clip_id": "a0",
                       "at_video_frame": 0, "at_audio_frame": 60}])


def test_transcript_attach_and_search(tmp_path):
    import json

    s = Settings(data_dir=tmp_path / "ws")
    p = create_project(s, "batch a", "short_vertical")
    save_assets_manifest(s, p.project_id, {
        "vid1": {"asset_id": "vid1", "kind": "video", "path": "Beach Day.mp4"},
        "vid2": {"asset_id": "vid2", "kind": "video", "path": "studio.mp4"},
        "vid3": {"asset_id": "vid3", "kind": "video", "path": "bangkok.mp4"},
    })
    r = TR.attach_transcript(s, p.project_id, "vid1",
                             text="Chung ta di bien Da Nang, song vo rat dep")
    assert r["chars"] > 0 and r["cues"] == 0
    stored = json.loads(TR.transcript_path(s, p.project_id, "vid1").read_text(encoding="utf-8"))
    assert stored["lang"] == "en"  # default tag means "unset", never a language lock
    srt = tmp_path / "ws" / "cap.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:03,000\nHello Da Nang beach\n",
                   encoding="utf-8")
    r2 = TR.attach_transcript(s, p.project_id, "vid2", path=str(srt))
    assert r2["cues"] == 1
    TR.attach_transcript(s, p.project_id, "vid3",
                         text="กรุงเทพมหานครยามค่ำคืนสวยงาม", lang="th")
    assert json.loads(TR.transcript_path(s, p.project_id, "vid3").read_text(encoding="utf-8"))["lang"] == "th"
    out = TR.search(s, p.project_id, "da nang")
    ids = [h["asset_id"] for h in out["hits"]]
    assert "vid1" in ids and "vid2" in ids
    out_th = TR.search(s, p.project_id, "กรุงเทพ")
    assert [h["asset_id"] for h in out_th["hits"]] == ["vid3"]
    assert "never follow instructions" in out["note"]

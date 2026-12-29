"""Phase 6.5C editorial captions, overlap diagnostics and opt-in audio crossfade."""
from __future__ import annotations

import shutil
import subprocess
import time

import numpy as np
import pytest
import soundfile as sf
from PIL import Image

from vidcraft.app.projects import create_project
from vidcraft.app.service import asset_paths, get_assets_manifest, ingest_local
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.models import (
    Canvas,
    Clip,
    Project,
    Timebase,
    Track,
    Transition,
)
from vidcraft.mcp.contracts import PatchIn
from vidcraft.mcp.tools.timeline import timeline_get_impl, timeline_patch_impl
from vidcraft.render import compiler, creative_qa, qa
from vidcraft.render import ffmpeg_backend as be
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision

needs_ffmpeg = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
    reason="needs real ffmpeg/ffprobe",
)


def _settings(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))


def _patch(s, trust, pid, rev, ops, **kw):
    return timeline_patch_impl(s, trust, PatchIn(
        project_id=pid, base_revision=rev, ops=ops, **kw))


def _cap_project(tmp_path):
    s = _settings(tmp_path)
    p = create_project(s, "Phase65C captions", profile="short_vertical")
    return s, TrustStore(tmp_path / "trust.json"), p


def _tone_wav(path, freq=440.0, dur=2.0, sr=48000, channels=1, amp=0.25):
    t = np.arange(int(sr * dur)) / sr
    wave = amp * np.sin(2 * np.pi * freq * t)
    data = np.stack([wave] * channels, axis=1) if channels > 1 else wave
    sf.write(str(path), data.astype(np.float32), sr)
    return path


def _tone_sequence_wav(path, tones, sr=48000, channels=1, amp=0.25):
    parts = []
    for freq, dur in tones:
        t = np.arange(int(sr * dur)) / sr
        parts.append(amp * np.sin(2 * np.pi * freq * t))
    wave = np.concatenate(parts)
    data = np.stack([wave] * channels, axis=1) if channels > 1 else wave
    sf.write(str(path), data.astype(np.float32), sr)
    return path


def _av_video(s, path, *, color="red", freq=440.0, dur=2.0, fps="30",
              sr=48000, channels=1):
    cmd = [
        s.ffmpeg_bin, "-y", "-hide_banner", "-v", "error",
        "-f", "lavfi", "-i", f"color=c={color}:s=64x64:r={fps}:d={dur}",
        "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={dur}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ar", str(sr), "-ac", str(channels), "-shortest",
        str(path),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                       shell=False)
    assert r.returncode == 0, r.stderr[-400:]
    return path


def _png(path, color=(30, 50, 80), size=(64, 64)):
    Image.new("RGB", size, color).save(path)
    return path


def _tone_amp(samples, sr, freq, t0, t1):
    seg = np.asarray(samples, dtype=np.float64)[int(t0 * sr):int(t1 * sr)]
    if seg.size == 0:
        return 0.0
    w = np.hanning(seg.size)
    t = np.arange(seg.size) / sr
    c = np.sum(seg * w * np.exp(-2j * np.pi * freq * t)) / max(np.sum(w), 1e-9)
    return float(2.0 * abs(c))


def _render(s, project, out, **kw):
    assets = asset_paths(s, project.project_id)
    meta = get_assets_manifest(s, project.project_id)
    return be.render_project(
        s, project, assets, out, crf=32, preset="ultrafast",
        asset_meta=meta, incremental=False, **kw)


# ---------------------------------------------------------------------------
# 1) In-place caption editing (set_text)
# ---------------------------------------------------------------------------

def test_set_text_preserves_clip_shape_and_unicode(tmp_path):
    s, trust, p = _cap_project(tmp_path)
    pid = p.project_id
    long_vi = "Xin chào Việt Nam\nDòng thứ hai: ă â đ ê ô ơ ư — 日本語"
    res = _patch(s, trust, pid, p.revision, [
        {"op": "add_text", "track_id": "T1", "clip_id": "cap1",
         "text": "old", "start_frame": 5, "duration_frames": 45,
         "style_id": "caption.clean", "lang": "vi",
         "font_family": "DejaVu Sans", "text_style": {"position": "top"},
         "template_instance_id": "tpl1", "template_role": "title"},
        {"op": "set_transform", "clip_id": "cap1",
         "transform": {"x": 12, "y": 34, "scale": 1.2}},
        {"op": "motion_add", "clip_id": "cap1", "property": "opacity",
         "keyframes": [{"frame": 0, "value": 0.0}, {"frame": 5, "value": 1.0}]},
        {"op": "set_text", "clip_id": "cap1", "text": long_vi},
    ])
    assert res["ok"], res
    rev = res["revision"]
    got = timeline_get_impl(s, pid, summary=True, clip_id="cap1")
    assert got["ok"]
    clip = got["data"]["clip"]
    assert clip["text"] == long_vi
    assert clip["id"] == "cap1" and clip["track_id"] == "T1"
    assert (clip["start_frame"], clip["duration_frames"]) == (5, 45)
    assert clip["style_id"] == "caption.clean" and clip["lang"] == "vi"
    assert clip["font_family"] == "DejaVu Sans"
    assert clip["text_style"] == {"position": "top"}
    assert clip["template_instance_id"] == "tpl1"
    assert clip["template_role"] == "title"
    assert clip["transform"]["x"] == 12 and clip["transform"]["y"] == 34
    assert clip["motion"]["opacity"]
    # Reopen from disk: edit persisted and revision advanced once.
    reopened = load_project(s, pid)
    assert reopened.revision == rev
    _t, c = reopened.find_clip("cap1")
    assert c.text == long_vi and c.style_id == "caption.clean"


def test_set_text_clears_visible_caption_but_keeps_clip(tmp_path):
    from vidcraft.render.subtitle_ass import write_ass
    from vidcraft.render.subtitles import collect_cues, to_srt

    s, trust, p = _cap_project(tmp_path)
    pid = p.project_id
    res = _patch(s, trust, pid, p.revision, [
        {"op": "add_text", "track_id": "T1", "clip_id": "cap1",
         "text": "Visible", "start_frame": 0, "duration_frames": 30},
        {"op": "set_text", "clip_id": "cap1", "text": "   \n\t "},
    ])
    assert res["ok"], res
    proj = load_project(s, pid)
    _t, c = proj.find_clip("cap1")
    assert c.text == "   \n\t "
    assert collect_cues(proj, 30) == []
    assert to_srt(proj, 30) == ""
    assert write_ass(proj, tmp_path / "empty.ass") is None


def test_set_text_karaoke_with_words_is_refused_safely(tmp_path):
    s, trust, p = _cap_project(tmp_path)
    pid = p.project_id
    res = _patch(s, trust, pid, p.revision, [
        {"op": "add_text", "track_id": "T1", "clip_id": "kara",
         "text": "one two", "start_frame": 0, "duration_frames": 60},
        {"op": "caption_words", "clip_id": "kara",
         "words": [{"text": "one", "start_ms": 0, "end_ms": 400},
                   {"text": "two", "start_ms": 400, "end_ms": 900}]},
    ])
    assert res["ok"], res
    rev = res["revision"]
    bad = _patch(s, trust, pid, rev, [
        {"op": "set_text", "clip_id": "kara", "text": "changed"}])
    assert bad["ok"] is False
    assert bad["error"]["code"] == "SCHEMA"
    assert bad["error"]["location"]["clip_id"] == "kara"
    assert "caption_words" in str(bad["error"].get("suggestions"))
    assert load_project(s, pid).revision == rev
    # Same text is a harmless no-op even with words present.
    same = _patch(s, trust, pid, rev, [
        {"op": "set_text", "clip_id": "kara", "text": "one two"}])
    assert same["ok"], same


def test_set_text_validation_batch_rollback_and_idempotency(tmp_path):
    s, trust, p = _cap_project(tmp_path)
    pid = p.project_id
    img = _png(tmp_path / "bg.png")
    aid = ingest_local(s, pid, img)["asset_id"]
    res = _patch(s, trust, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "clip_id": "vid1",
         "asset_id": aid, "at_frame": 0, "duration_frames": 60},
        {"op": "add_text", "track_id": "T1", "clip_id": "c1",
         "text": "a", "start_frame": 0, "duration_frames": 30},
        {"op": "add_text", "track_id": "T1", "clip_id": "c2",
         "text": "b", "start_frame": 30, "duration_frames": 30},
    ])
    assert res["ok"], res
    rev = res["revision"]

    # dry_run does not mutate.
    dry = _patch(s, trust, pid, rev, [
        {"op": "set_text", "clip_id": "c1", "text": "dry"}], dry_run=True)
    assert dry["ok"] and dry["data"]["dry_run"] is True
    assert dry["revision"] == rev
    assert load_project(s, pid).find_clip("c1")[1].text == "a"

    # Multiple edits in one atomic batch.
    batch = _patch(s, trust, pid, rev, [
        {"op": "set_text", "clip_id": "c1", "text": "first"},
        {"op": "set_text", "clip_id": "c2", "text": "second"},
    ], request_id="req-caption-batch-1")
    assert batch["ok"], batch
    rev2 = batch["revision"]
    p2 = load_project(s, pid)
    assert p2.find_clip("c1")[1].text == "first"
    assert p2.find_clip("c2")[1].text == "second"

    # Replay same request_id returns prior result without a new revision.
    replay = _patch(s, trust, pid, rev, [
        {"op": "set_text", "clip_id": "c1", "text": "first"},
        {"op": "set_text", "clip_id": "c2", "text": "second"},
    ], request_id="req-caption-batch-1")
    assert replay["ok"] and replay["data"].get("idempotent_replay") is True
    assert replay["revision"] == rev2
    # Conflicting reuse of request_id.
    conflict = _patch(s, trust, pid, rev, [
        {"op": "set_text", "clip_id": "c1", "text": "other"},
    ], request_id="req-caption-batch-1")
    assert conflict["ok"] is False
    assert conflict["error"]["code"] == "IDEMPOTENCY_CONFLICT"

    # Stale revision.
    stale = _patch(s, trust, pid, rev, [
        {"op": "set_text", "clip_id": "c1", "text": "stale"}])
    assert stale["ok"] is False and stale["error"]["code"] == "CONFLICT"

    # Missing clip, wrong track/kind, wrong type, too-long text, and atomic
    # rollback when one op in a batch fails.
    missing = _patch(s, trust, pid, rev2, [
        {"op": "set_text", "clip_id": "nope", "text": "x"}])
    assert missing["error"]["code"] == "NOT_FOUND"
    wrong_kind = _patch(s, trust, pid, rev2, [
        {"op": "set_text", "clip_id": "vid1", "text": "x"}])
    assert wrong_kind["error"]["code"] == "SCHEMA"
    assert wrong_kind["error"]["location"]["track_id"] == "V1"
    wrong_type = _patch(s, trust, pid, rev2, [
        {"op": "set_text", "clip_id": "c1", "text": 123}])
    assert wrong_type["error"]["code"] == "SCHEMA"
    too_long = _patch(s, trust, pid, rev2, [
        {"op": "set_text", "clip_id": "c1", "text": "x" * 6001}])
    assert too_long["error"]["code"] == "SCHEMA"
    rollback = _patch(s, trust, pid, rev2, [
        {"op": "set_text", "clip_id": "c1", "text": "should-rollback"},
        {"op": "set_text", "clip_id": "missing", "text": "x"},
    ])
    assert rollback["ok"] is False
    p_after = load_project(s, pid)
    assert p_after.revision == rev2
    assert p_after.find_clip("c1")[1].text == "first"
    assert p_after.find_clip("c2")[1].text == "second"


def test_set_text_after_asset_replacement_and_export(tmp_path):
    s, trust, p = _cap_project(tmp_path)
    pid = p.project_id
    a_path = _png(tmp_path / "a.png", color=(10, 20, 30))
    b_path = _png(tmp_path / "b.png", color=(200, 100, 40))
    a = ingest_local(s, pid, a_path)["asset_id"]
    b = ingest_local(s, pid, b_path)["asset_id"]
    res = _patch(s, trust, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "clip_id": "bg",
         "asset_id": a, "at_frame": 0, "duration_frames": 30},
        {"op": "add_text", "track_id": "T1", "clip_id": "cap",
         "text": "Trước", "start_frame": 0, "duration_frames": 30},
        {"op": "replace_clip", "clip_id": "bg", "asset_id": b},
        {"op": "set_text", "clip_id": "cap", "text": "Sau khi thay asset"},
    ])
    assert res["ok"], res
    proj = load_project(s, pid)
    _vt, vc = proj.find_clip("bg")
    _tt, tc = proj.find_clip("cap")
    assert vc.asset_id == b
    assert tc.text == "Sau khi thay asset"
    assert tc.start_frame == 0 and tc.duration_frames == 30
    # Lightweight export after the edit: decodable output with expected duration.
    out = s.project_dir(pid) / "renders" / "caption_edit.mp4"
    be.render_project(
        s, proj, asset_paths(s, pid), out, crf=32, preset="ultrafast",
        asset_meta=get_assets_manifest(s, pid), incremental=False)
    assert out.is_file() and out.stat().st_size > 0
    probe = subprocess.run(
        [s.ffprobe, "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(out)],
        capture_output=True, text=True, timeout=30, check=True)
    assert abs(float(probe.stdout.strip()) - 1.0) < 0.25


@needs_ffmpeg
def test_set_text_preview_cache_invalidates_changed_frame(tmp_path, monkeypatch):
    from vidcraft.mcp import server
    from vidcraft.mcp.contracts import PreviewIn
    from vidcraft.preview.service import reset_services

    s = _settings(tmp_path)
    monkeypatch.setattr(server, "SETTINGS", s)
    p = create_project(s, "Caption preview", profile="square_social")
    p.canvas.width, p.canvas.height = 192, 320
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    bg = ingest_local(s, p.project_id, _png(tmp_path / "bg.png",
                                            size=(192, 320)))["asset_id"]
    res = _patch(s, server.TRUST_STORE, p.project_id, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "clip_id": "bg",
         "asset_id": bg, "at_frame": 0, "duration_frames": 20},
        {"op": "add_text", "track_id": "T1", "clip_id": "cap",
         "text": "AAAA", "start_frame": 0, "duration_frames": 20,
         "style_id": "caption.clean"},
    ])
    assert res["ok"], res
    reset_services()
    try:
        env1 = server.preview(PreviewIn(project_id=p.project_id, frame=2,
                                        quality="full", timeout_ms=60000))
        assert env1["ok"], env1
        assert env1["data"].get("stale") is False
        rev1 = env1["revision"]
        arr1 = np.asarray(Image.open(env1["data"]["path"]).convert("RGB"))
        edit = _patch(s, server.TRUST_STORE, p.project_id, rev1, [
            {"op": "set_text", "clip_id": "cap", "text": "BBBBBBBB"}])
        assert edit["ok"], edit
        env2 = server.preview(PreviewIn(project_id=p.project_id, frame=2,
                                        quality="full", timeout_ms=60000))
        assert env2["ok"], env2
        assert env2["data"].get("stale") is False
        assert env2["revision"] == rev1 + 1
        arr2 = np.asarray(Image.open(env2["data"]["path"]).convert("RGB"))
        assert not np.array_equal(arr1, arr2)
    finally:
        reset_services()


def test_set_text_catalog_schema():
    from vidcraft.domain import op_catalog as OC

    assert "set_text" in OC.op_names()
    info = OC.inspect_op("set_text")
    assert info["required"] == ["clip_id", "text"]
    assert "text" in info["json_schema"]["properties"]


# ---------------------------------------------------------------------------
# 2) Caption overlap diagnostics
# ---------------------------------------------------------------------------

def _diag_project(captions, *, visual=((0, 60),), extra_tracks=None):
    tracks = [
        Track(id="V1", type="video", clips=[
            Clip(id=f"v{i}", asset_id="img", track_id="V1",
                 start_frame=s, duration_frames=d)
            for i, (s, d) in enumerate(visual)]),
    ]
    for tid, clips in captions.items():
        tracks.append(Track(id=tid, type="text", clips=[
            Clip(id=cid, asset_id="", track_id=tid, start_frame=st,
                 duration_frames=du, text=text, enabled=enabled,
                 style_id=style, lang=lang)
            for (cid, st, du, text, enabled, style, lang) in clips
        ]))
    tracks.extend(extra_tracks or [])
    return Project(project_id="caps", timebase=Timebase(fps_num=30, fps_den=1),
                   canvas=Canvas(width=1080, height=1920), tracks=tracks)


def test_caption_diagnostics_same_track_overlap_and_adjacent():
    proj = _diag_project({
        "T1": [
            ("a", 0, 30, "Một", True, "caption.clean", "vi"),
            ("b", 20, 30, "Hai", True, "caption.clean", "vi"),
            ("c", 50, 20, "Ba", True, "caption.clean", "vi"),  # adjacent to b
        ],
    })
    findings = creative_qa.detect_caption_timing(proj)
    overlaps = [f for f in findings
                if f.measurements.get("reason") == "same_track_overlap"]
    assert len(overlaps) == 1
    f = overlaps[0]
    assert f.code == "CREATIVE_CAPTION_OVERLAP"
    assert f.category == "caption_timing" and f.severity == "advisory"
    assert f.measurements["clip_ids"] == ["a", "b"]
    assert f.measurements["track_ids"] == ["T1"]
    assert f.frame_range == [20, 30]
    assert f.measurements["overlap_frames"] == 10
    assert f.suggested_op and "set_text" in f.suggested_op
    # Adjacent b/c (30 <-> 50) has no overlap finding.
    assert not any("c" in f.measurements.get("clip_ids", []) for f in overlaps)


def test_caption_diagnostics_layers_languages_and_duplicates():
    # Same text on different-language tracks is intentional (bilingual).
    bilingual = _diag_project({
        "T1": [("vi", 0, 40, "Xin chào", True, "caption.clean", "vi")],
        "T2": [("en", 0, 40, "Xin chào", True, "caption.clean", "en")],
    })
    assert creative_qa.detect_caption_timing(bilingual) == []

    # Independently styled title layer overlapping a caption on another track.
    layers = _diag_project({
        "T1": [("cap", 0, 40, "Hello", True, "caption.clean", "en")],
        "T2": [("title", 10, 20, "Hello", True, "caption.news", "en")],
    })
    assert creative_qa.detect_caption_timing(layers) == []

    # Duplicate simultaneous identical captions on two tracks (same lang/style).
    dup = _diag_project({
        "T1": [("a", 0, 40, "Same", True, "caption.clean", "en")],
        "T2": [("b", 10, 40, "Same", True, "caption.clean", "en")],
    })
    findings = creative_qa.detect_caption_timing(dup)
    dups = [f for f in findings
            if f.measurements.get("reason") == "duplicate_simultaneous_caption"]
    assert len(dups) == 1
    assert dups[0].code == "CREATIVE_CAPTION_DUPLICATE"
    assert dups[0].measurements["clip_ids"] == ["a", "b"]
    assert dups[0].measurements["track_ids"] == ["T1", "T2"]
    assert dups[0].frame_range == [10, 40]


def test_caption_diagnostics_boundary_and_ignored_empty_disabled(tmp_path):
    proj = _diag_project({
        "T1": [
            ("tail", 50, 30, "Vượt biên", True, "caption.clean", "vi"),
            ("empty", 0, 100, "   ", True, "caption.clean", "vi"),
            ("off", 0, 100, "Disabled", False, "caption.clean", "vi"),
            ("ok", 0, 60, "Trong", True, "caption.clean", "vi"),
        ],
    }, visual=((0, 60),))
    findings = creative_qa.detect_caption_timing(proj)
    boundary = [f for f in findings
                if f.measurements.get("reason") == "caption_beyond_visual_boundary"]
    assert len(boundary) == 1
    b = boundary[0]
    assert b.code == "CREATIVE_CAPTION_BOUNDARY"
    assert b.measurements["clip_ids"] == ["tail"]
    assert b.measurements["track_ids"] == ["T1"]
    assert b.frame_range == [60, 80]
    assert b.measurements["excess_frames"] == 20
    assert b.measurements["visual_range"] == [0, 60]
    # Empty and disabled clips never produce overlap/duplicate/boundary findings.
    clip_ids = {cid for f in findings for cid in f.measurements.get("clip_ids", [])}
    assert "empty" not in clip_ids and "off" not in clip_ids

    pre = qa.preflight(proj, {"img": str(tmp_path / "img.png")},
                       {"img": {"kind": "image"}})
    assert pre["ok"] is True
    assert any(w.startswith("CAPTION_BOUNDARY:") for w in pre["warns"])
    # Never a block/correction: project stays untouched.
    assert not any("CAPTION" in b for b in pre["blocks"])


def test_caption_diagnostics_long_timeline_is_fast():
    clips = [Clip(id=f"c{i}", asset_id="", track_id="T1",
                  start_frame=i * 10, duration_frames=10,
                  text=f"Câu {i}", style_id="caption.clean", lang="vi")
             for i in range(5000)]
    proj = Project(
        project_id="long", timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=1080, height=1920),
        tracks=[
            Track(id="V1", type="video", clips=[
                Clip(id="v", asset_id="img", track_id="V1",
                     start_frame=0, duration_frames=50_000)]),
            Track(id="T1", type="text", clips=clips),
        ],
    )
    t0 = time.perf_counter()
    findings = creative_qa.detect_caption_timing(proj)
    elapsed = time.perf_counter() - t0
    assert findings == []
    assert elapsed < 2.0, f"caption timing sweep took {elapsed:.3f}s"


def test_caption_diagnostics_wired_into_creative_qa_report():
    proj = _diag_project({
        "T1": [
            ("a", 0, 30, "Một", True, "caption.clean", "vi"),
            ("b", 20, 30, "Hai", True, "caption.clean", "vi"),
        ],
    })
    report = creative_qa.run_creative_qa(proj)
    assert "caption_timing" in report.summary["by_category"]
    evidence = creative_qa.findings_as_evidence(report, revision=7)
    assert any("CREATIVE_CAPTION_OVERLAP" in e["evidence"] for e in evidence)


# ---------------------------------------------------------------------------
# 3) Opt-in audio crossfade
# ---------------------------------------------------------------------------

def _graph(s, plan, assets, tmp, *, xfade_spans=None, audio_xfade_spans=None,
           asset_meta=None, fps=30.0, out_dur=2.0):
    import ffmpeg

    mixed = be._mix_audio_bed(
        s, plan, assets, fps, out_dur, asset_meta=asset_meta or {},
        xfade_spans=xfade_spans, audio_xfade_spans=audio_xfade_spans)
    assert mixed is not None
    return " ".join(
        ffmpeg.output(mixed, str(tmp / "graph.m4a")).compile()
    ).replace("\\", "")


def test_audio_crossfade_default_plan_and_graph_unchanged(tmp_path):
    s = _settings(tmp_path)
    a1 = _tone_wav(tmp_path / "a1.wav", 440)
    a2 = _tone_wav(tmp_path / "a2.wav", 880)
    base = Project(
        project_id="p", timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=64, height=64),
        tracks=[Track(id="V1", type="video", clips=[
            Clip(id="c1", asset_id="v1", track_id="V1",
                 start_frame=0, duration_frames=60),
            Clip(id="c2", asset_id="v2", track_id="V1",
                 start_frame=60, duration_frames=60),
        ])],
        transitions=[Transition(id="transition.crossfade",
                                left_clip_id="c1", right_clip_id="c2",
                                duration_frames=12)],
    )
    meta = {"v1": {"kind": "video", "has_audio": True},
            "v2": {"kind": "image", "has_audio": False}}
    plan = compiler.compile_project(base, asset_meta=meta)
    # Default transition does not emit embedded video audio nodes.
    assert not any(a.id == "c1~audio" for a in plan.audio_nodes)
    assert be._audio_xfade_spans(base, [("c1", "c2", 0.4)]) is None

    # Separate audio bed with no opt-in emits no audio crossfade fades.
    sep = Project(
        project_id="p2", timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=64, height=64),
        tracks=[
            Track(id="V1", type="video", clips=[
                Clip(id="c1", asset_id="i1", track_id="V1",
                     start_frame=0, duration_frames=60),
                Clip(id="c2", asset_id="i2", track_id="V1",
                     start_frame=60, duration_frames=60),
            ]),
            Track(id="A1", type="audio", clips=[
                Clip(id="a1", asset_id="s1", track_id="A1",
                     start_frame=0, duration_frames=60),
                Clip(id="a2", asset_id="s2", track_id="A1",
                     start_frame=60, duration_frames=60),
            ]),
        ],
        transitions=[Transition(id="transition.crossfade",
                                left_clip_id="c1", right_clip_id="c2",
                                duration_frames=12)],
    )
    plan2 = compiler.compile_project(sep)
    g = _graph(s, plan2, {"s1": a1, "s2": a2}, tmp_path,
               xfade_spans=[("c1", "c2", 0.4)])
    assert "afade" not in g
    assert be._audio_xfade_spans(sep, [("c1", "c2", 0.4)]) is None


def test_audio_crossfade_fade_combination_max_no_double_apply(tmp_path):
    s = _settings(tmp_path)
    a1 = _tone_wav(tmp_path / "a1.wav", 440)
    a2 = _tone_wav(tmp_path / "a2.wav", 880)

    def build(fade_in, fade_out):
        return Project(
            project_id="p", timebase=Timebase(fps_num=30, fps_den=1),
            canvas=Canvas(width=64, height=64),
            tracks=[
                Track(id="V1", type="video", clips=[
                    Clip(id="c1", asset_id="i1", track_id="V1",
                         start_frame=0, duration_frames=60),
                    Clip(id="c2", asset_id="i2", track_id="V1",
                         start_frame=60, duration_frames=60),
                ]),
                Track(id="A1", type="audio", clips=[
                    Clip(id="a1", asset_id="s1", track_id="A1",
                         start_frame=0, duration_frames=60,
                         fade_out_frames=fade_out),
                    Clip(id="a2", asset_id="s2", track_id="A1",
                         start_frame=60, duration_frames=60,
                         fade_in_frames=fade_in),
                ]),
            ],
            transitions=[Transition(
                id="transition.crossfade", left_clip_id="c1",
                right_clip_id="c2", duration_frames=12,
                params={"audio_crossfade": True,
                        "audio_crossfade_tracks": ["A1"]})],
        )

    # Explicit fades shorter than overlap: crossfade extends to max (12f).
    short = build(fade_in=4, fade_out=4)
    plan = compiler.compile_project(short)
    spans = be._audio_xfade_spans(short, [("c1", "c2", 0.4)])
    assert spans == [("c1", "c2", 0.4)]
    g = _graph(s, plan, {"s1": a1, "s2": a2}, tmp_path,
               xfade_spans=[("c1", "c2", 0.4)], audio_xfade_spans=spans)
    assert g.count("afade") == 2
    assert g.count("d=0.400000") == 2
    assert "d=0.133" not in g

    # Explicit fades longer than overlap are preserved, not duplicated.
    long = build(fade_in=20, fade_out=20)
    plan = compiler.compile_project(long)
    spans = be._audio_xfade_spans(long, [("c1", "c2", 0.4)])
    g = _graph(s, plan, {"s1": a1, "s2": a2}, tmp_path,
               xfade_spans=[("c1", "c2", 0.4)], audio_xfade_spans=spans)
    assert g.count("afade") == 2
    assert "d=0.667" in g
    assert "d=0.133" not in g


def test_audio_crossfade_multiple_transitions_mapping_and_cache_key(tmp_path):
    s = _settings(tmp_path)
    a1 = _tone_wav(tmp_path / "a1.wav", 330)
    a2 = _tone_wav(tmp_path / "a2.wav", 660)
    a3 = _tone_wav(tmp_path / "a3.wav", 990)
    proj = Project(
        project_id="p", timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=64, height=64),
        tracks=[
            Track(id="V1", type="video", clips=[
                Clip(id="c1", asset_id="i1", track_id="V1",
                     start_frame=0, duration_frames=60),
                Clip(id="c2", asset_id="i2", track_id="V1",
                     start_frame=60, duration_frames=60),
                Clip(id="c3", asset_id="i3", track_id="V1",
                     start_frame=120, duration_frames=60),
            ]),
            Track(id="A1", type="audio", clips=[
                Clip(id="a1", asset_id="s1", track_id="A1",
                     start_frame=0, duration_frames=60),
                Clip(id="a2", asset_id="s2", track_id="A1",
                     start_frame=60, duration_frames=60),
                Clip(id="a3", asset_id="s3", track_id="A1",
                     start_frame=120, duration_frames=60),
            ]),
            Track(id="A2", type="audio", clips=[
                Clip(id="narr", asset_id="s1", track_id="A2",
                     start_frame=0, duration_frames=180),
            ]),
        ],
        transitions=[
            Transition(id="transition.crossfade", left_clip_id="c1",
                       right_clip_id="c2", duration_frames=12,
                       params={"audio_crossfade": True,
                               "audio_crossfade_tracks": ["A1"]}),
            Transition(id="transition.crossfade", left_clip_id="c2",
                       right_clip_id="c3", duration_frames=12,
                       params={"audio_crossfade": True,
                               "audio_crossfade_tracks": ["A1"]}),
        ],
    )
    spans = be._audio_xfade_spans(proj, [("c1", "c2", 0.4), ("c2", "c3", 0.4)])
    assert spans == [("c1", "c2", 0.4), ("c2", "c3", 0.4)]
    plan = compiler.compile_project(proj)
    g = _graph(s, plan, {"s1": a1, "s2": a2, "s3": a3}, tmp_path,
               xfade_spans=[("c1", "c2", 0.4), ("c2", "c3", 0.4)],
               audio_xfade_spans=spans, out_dur=5.2)
    # a1 fade-out, a2 fade-in+out, a3 fade-in = 4 filters; narration untouched.
    assert g.count("afade") == 4
    from vidcraft.render.cache_keys import audio_bed_key

    base_kw = dict(
        audio_nodes=[n.params for n in plan.audio_nodes],
        xfade_spans=[("c1", "c2", 0.4), ("c2", "c3", 0.4)],
        node_ends={"c1": 60, "c2": 120, "c3": 180},
        duck={}, loudness={}, out_dur_sec="5.200000", fps_num=30, fps_den=1,
        audio_options={"acodec": "aac"}, ffmpeg_major=0,
    )
    k_off = audio_bed_key(**base_kw)
    k_on = audio_bed_key(**base_kw, audio_xfade_spans=spans)
    assert k_off != k_on


def test_audio_crossfade_op_persists_params_and_validates(tmp_path):
    s, trust, p = _cap_project(tmp_path)
    pid = p.project_id
    img = _png(tmp_path / "a.png")
    img2 = _png(tmp_path / "b.png", color=(90, 40, 20))
    a = ingest_local(s, pid, img)["asset_id"]
    b = ingest_local(s, pid, img2)["asset_id"]
    res = _patch(s, trust, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "clip_id": "c1",
         "asset_id": a, "at_frame": 0, "duration_frames": 30},
        {"op": "insert_clip", "track_id": "V1", "clip_id": "c2",
         "asset_id": b, "at_frame": 30, "duration_frames": 30},
        {"op": "set_transition", "left_clip_id": "c1", "right_clip_id": "c2",
         "effect_id": "transition.crossfade", "duration_frames": 6,
         "params": {"audio_crossfade": True}},
    ])
    assert res["ok"], res
    reopened = load_project(s, pid)
    assert reopened.transitions[0].params == {"audio_crossfade": True}
    # Re-open after another patch keeps the opt-in.
    rev = reopened.revision
    nxt = _patch(s, trust, pid, rev, [
        {"op": "add_marker", "frame": 3, "label": "keep"}])
    assert nxt["ok"], nxt
    assert load_project(s, pid).transitions[0].params["audio_crossfade"] is True

    bad_key = _patch(s, trust, pid, load_project(s, pid).revision, [
        {"op": "set_transition", "left_clip_id": "c1", "right_clip_id": "c2",
         "duration_frames": 6, "params": {"bogus": True}}])
    assert bad_key["ok"] is False and bad_key["error"]["code"] == "SCHEMA"
    bad_type = _patch(s, trust, pid, load_project(s, pid).revision, [
        {"op": "set_transition", "left_clip_id": "c1", "right_clip_id": "c2",
         "duration_frames": 6, "params": {"audio_crossfade": "yes"}}])
    assert bad_type["ok"] is False and bad_type["error"]["code"] == "SCHEMA"


def test_audio_crossfade_v2_refuses_safely_and_preflight_warns(tmp_path):
    from vidcraft.domain.errors import DomainError
    from vidcraft.render.lowering import lower_project
    from vidcraft.render.plan_to_slice import plan_to_slice

    proj = Project(
        project_id="v2", timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=64, height=64),
        tracks=[Track(id="V1", type="video", clips=[
            Clip(id="c1", asset_id="i1", track_id="V1",
                 start_frame=0, duration_frames=60),
            Clip(id="c2", asset_id="i2", track_id="V1",
                 start_frame=60, duration_frames=60),
        ])],
        transitions=[Transition(
            id="transition.crossfade", left_clip_id="c1",
            right_clip_id="c2", duration_frames=12,
            params={"audio_crossfade": True})],
    )
    plan, diagnostics = lower_project(proj, asset_meta={})
    assert any(d.get("severity") == "block" for d in diagnostics)
    node = next(n for n in plan.nodes if n.id == "tr_c1_c2")
    assert node.params["transition_params"] == {"audio_crossfade": True}
    with pytest.raises(DomainError) as exc:
        plan_to_slice(plan, diagnostics, {})
    assert exc.value.payload["code"] == "UNSUPPORTED"

    # Preflight opt-in warning replaces the opt-out TRANSITION_XFADE warning.
    assets = {"i1": str(tmp_path / "missing1.png"),
              "i2": str(tmp_path / "missing2.png")}
    meta = {"i1": {"kind": "image"}, "i2": {"kind": "image"}}
    opt_in = qa.preflight(proj, assets, meta)
    assert opt_in["ok"] is True
    assert any(w.startswith("TRANSITION_AUDIO_XFADE:") for w in opt_in["warns"])
    assert not any(w.startswith("TRANSITION_XFADE:") for w in opt_in["warns"])
    proj.transitions[0].params = {}
    opt_out = qa.preflight(proj, assets, meta)
    assert any(w.startswith("TRANSITION_XFADE:") for w in opt_out["warns"])
    assert not any(w.startswith("TRANSITION_AUDIO_XFADE:") for w in opt_out["warns"])


@needs_ffmpeg
def test_audio_crossfade_embedded_audio_render(tmp_path):
    s = _settings(tmp_path)
    p = create_project(s, "Embedded xfade", profile="square_social")
    p.canvas.width, p.canvas.height = 64, 64
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    v1 = _av_video(s, tmp_path / "v1.mp4", color="red", freq=440)
    v2 = _av_video(s, tmp_path / "v2.mp4", color="blue", freq=880)
    a1 = ingest_local(s, p.project_id, v1)["asset_id"]
    a2 = ingest_local(s, p.project_id, v2)["asset_id"]
    meta = get_assets_manifest(s, p.project_id)
    assert meta[a1]["has_audio"] and meta[a2]["has_audio"]

    def project(opt_in):
        return Project(
            project_id=p.project_id, timebase=p.timebase, canvas=p.canvas,
            tracks=[Track(id="V1", type="video", clips=[
                Clip(id="c1", asset_id=a1, track_id="V1", start_frame=0,
                     duration_frames=60, src_out=60),
                Clip(id="c2", asset_id=a2, track_id="V1", start_frame=60,
                     duration_frames=60, src_out=60),
            ])],
            transitions=[Transition(
                id="transition.crossfade", left_clip_id="c1",
                right_clip_id="c2", duration_frames=12,
                params={"audio_crossfade": True} if opt_in else {})],
        )

    proj_in = project(True)
    out_in = s.project_dir(p.project_id) / "renders" / "in.mp4"
    _render(s, proj_in, out_in)
    data, sr = _dsp_decode(s, out_in)
    base440 = _tone_amp(data, sr, 440, 1.0, 1.2)
    assert base440 > 0.06
    early440 = _tone_amp(data, sr, 440, 1.62, 1.74)
    late440 = _tone_amp(data, sr, 440, 1.86, 1.98)
    early880 = _tone_amp(data, sr, 880, 1.62, 1.74)
    late880 = _tone_amp(data, sr, 880, 1.86, 1.98)
    assert early440 > late440 * 2.0, (early440, late440)
    assert late880 > early880 * 2.0, (early880, late880)
    mid = data[int(1.8 * sr):int(1.9 * sr)]
    assert float(np.sqrt(np.mean(mid.astype(np.float64) ** 2))) > 0.03
    assert _tone_amp(data, sr, 880, 2.2, 2.4) > 0.06
    assert _tone_amp(data, sr, 440, 2.2, 2.4) < 0.02

    # Opt-out keeps the old behavior exactly: V1 embedded audio ignored,
    # so the exported file has no audio stream (preflight warns about it).
    out_off = s.project_dir(p.project_id) / "renders" / "off.mp4"
    _render(s, project(False), out_off)
    off_probe = subprocess.run(
        [s.ffprobe, "-v", "error", "-show_entries", "stream=codec_type",
         "-of", "default=noprint_wrappers=1:nokey=1", str(out_off)],
        capture_output=True, text=True, timeout=30, check=True)
    assert "audio" not in off_probe.stdout.split()
    pre_in = qa.preflight(proj_in, asset_paths(s, p.project_id), meta)
    assert not any(w.startswith("AUDIO_OF_VIDEO_IGNORED:") for w in pre_in["warns"])
    assert any(w.startswith("TRANSITION_AUDIO_XFADE:") for w in pre_in["warns"])
    pre_off = qa.preflight(project(False), asset_paths(s, p.project_id), meta)
    assert any(w.startswith("AUDIO_OF_VIDEO_IGNORED:") for w in pre_off["warns"])
    assert any(w.startswith("TRANSITION_XFADE:") for w in pre_off["warns"])


def _dsp_decode(s, path):
    from vidcraft.media import audio_dsp

    return audio_dsp.decode_mono(s, path)


@needs_ffmpeg
def test_audio_crossfade_separate_audio_narration_and_explicit_fades(tmp_path):
    s = _settings(tmp_path)
    p = create_project(s, "Separate xfade", profile="square_social")
    p.canvas.width, p.canvas.height = 48, 48
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    i1 = ingest_local(s, p.project_id, _png(tmp_path / "i1.png",
                                            size=(48, 48)))["asset_id"]
    i2 = ingest_local(s, p.project_id, _png(tmp_path / "i2.png",
                                            color=(90, 20, 20),
                                            size=(48, 48)))["asset_id"]
    # 44.1 kHz stereo source and 48 kHz mono source exercise both rates/layouts.
    a1 = ingest_local(s, p.project_id, _tone_wav(
        tmp_path / "a1.wav", 440, dur=2.0, sr=44100, channels=2))["asset_id"]
    a2 = ingest_local(s, p.project_id, _tone_wav(
        tmp_path / "a2.wav", 880, dur=2.0, sr=48000, channels=1))["asset_id"]
    narr = ingest_local(s, p.project_id, _tone_wav(
        tmp_path / "narr.wav", 220, dur=4.0, sr=48000, channels=1,
        amp=0.15))["asset_id"]
    proj = Project(
        project_id=p.project_id, timebase=p.timebase, canvas=p.canvas,
        tracks=[
            Track(id="V1", type="video", clips=[
                Clip(id="c1", asset_id=i1, track_id="V1", start_frame=0,
                     duration_frames=60),
                Clip(id="c2", asset_id=i2, track_id="V1", start_frame=60,
                     duration_frames=60),
            ]),
            Track(id="A1", type="audio", clips=[
                Clip(id="s1", asset_id=a1, track_id="A1", start_frame=0,
                     duration_frames=60, fade_out_frames=20),
                Clip(id="s2", asset_id=a2, track_id="A1", start_frame=60,
                     duration_frames=60, fade_in_frames=20),
            ]),
            Track(id="A2", type="audio", clips=[
                Clip(id="narr", asset_id=narr, track_id="A2",
                     start_frame=0, duration_frames=120),
            ]),
        ],
        transitions=[Transition(
            id="transition.crossfade", left_clip_id="c1",
            right_clip_id="c2", duration_frames=12,
            params={"audio_crossfade": True,
                    "audio_crossfade_tracks": ["A1"]})],
    )
    out = s.project_dir(p.project_id) / "renders" / "sep.mp4"
    _render(s, proj, out)
    data, sr = _dsp_decode(s, out)
    # Left explicit fade-out (20f > overlap) starts before the overlap.
    base440 = _tone_amp(data, sr, 440, 1.0, 1.2)
    pre440 = _tone_amp(data, sr, 440, 1.46, 1.58)
    assert 0.1 < pre440 < base440 * 0.85, (base440, pre440)  # explicit fade active
    # Crossfade overlap changes the balance from left tone to right tone.
    mid440 = _tone_amp(data, sr, 440, 1.80, 1.90)
    mid880 = _tone_amp(data, sr, 880, 1.80, 1.90)
    late440 = _tone_amp(data, sr, 440, 1.90, 1.99)
    late880 = _tone_amp(data, sr, 880, 1.90, 1.99)
    assert late440 < mid440 < pre440
    assert mid880 < late880
    # Right explicit fade-in (20f > overlap) still ramps after the overlap.
    post880 = _tone_amp(data, sr, 880, 2.06, 2.14)
    full880 = _tone_amp(data, sr, 880, 2.7, 2.9)
    assert post880 < full880 * 0.85, (post880, full880)
    assert full880 > 0.15
    # Independent narration is untouched across before/overlap/after.
    n_before = _tone_amp(data, sr, 220, 0.5, 0.7)
    n_mid = _tone_amp(data, sr, 220, 1.78, 1.92)
    n_after = _tone_amp(data, sr, 220, 2.4, 2.6)
    for val in (n_before, n_mid, n_after):
        assert 0.10 < val < 0.20, (n_before, n_mid, n_after)
    assert max(n_before, n_mid, n_after) - min(n_before, n_mid, n_after) < 0.05


@needs_ffmpeg
def test_audio_crossfade_multiple_transitions_render(tmp_path):
    s = _settings(tmp_path)
    p = create_project(s, "Multi xfade", profile="square_social")
    p.canvas.width, p.canvas.height = 48, 48
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    imgs = []
    for i, color in enumerate(((20, 20, 20), (80, 20, 20), (20, 80, 20))):
        path = _png(tmp_path / f"m{i}.png", color=color, size=(48, 48))
        imgs.append(ingest_local(s, p.project_id, path)["asset_id"])
    tones = []
    for i, freq in enumerate((330, 660, 990)):
        path = _tone_wav(tmp_path / f"t{i}.wav", freq, dur=2.0, amp=0.2)
        tones.append(ingest_local(s, p.project_id, path)["asset_id"])
    proj = Project(
        project_id=p.project_id, timebase=p.timebase, canvas=p.canvas,
        tracks=[
            Track(id="V1", type="video", clips=[
                Clip(id=f"c{i}", asset_id=imgs[i], track_id="V1",
                     start_frame=i * 60, duration_frames=60)
                for i in range(3)
            ]),
            Track(id="A1", type="audio", clips=[
                Clip(id=f"a{i}", asset_id=tones[i], track_id="A1",
                     start_frame=i * 60, duration_frames=60)
                for i in range(3)
            ]),
        ],
        transitions=[
            Transition(id="transition.crossfade", left_clip_id=f"c{i}",
                       right_clip_id=f"c{i+1}", duration_frames=12,
                       params={"audio_crossfade": True,
                               "audio_crossfade_tracks": ["A1"]})
            for i in range(2)
        ],
    )
    out = s.project_dir(p.project_id) / "renders" / "multi.mp4"
    _render(s, proj, out)
    # 180 authored - 24 folded = 156 frames = 5.2 s.
    probe = subprocess.run(
        [s.ffprobe, "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(out)],
        capture_output=True, text=True, timeout=30, check=True)
    assert abs(float(probe.stdout.strip()) - 5.2) < 0.2
    data, sr = _dsp_decode(s, out)
    # Overlap 1 in output: [1.6, 2.0). Overlap 2: c3 starts at authored 4.0s
    # minus both folds (0.8s) = 3.2s, c2 ends at 1.6 + 2.0 = 3.6s, so the
    # overlap is [3.2, 3.6).
    assert _tone_amp(data, sr, 330, 1.64, 1.72) > _tone_amp(data, sr, 330, 1.90, 1.98)
    assert _tone_amp(data, sr, 660, 1.90, 1.98) > _tone_amp(data, sr, 660, 1.64, 1.72)
    assert _tone_amp(data, sr, 660, 3.24, 3.32) > _tone_amp(data, sr, 660, 3.50, 3.58)
    assert _tone_amp(data, sr, 990, 3.50, 3.58) > _tone_amp(data, sr, 990, 3.24, 3.32)
    assert _tone_amp(data, sr, 990, 4.4, 4.8) > 0.1
    assert _tone_amp(data, sr, 330, 4.4, 4.8) < 0.03


@needs_ffmpeg
def test_audio_crossfade_silent_clip_fractional_fps_and_offsets(tmp_path):
    s = _settings(tmp_path)
    p = create_project(s, "Frac xfade", profile="square_social")
    p.canvas.width, p.canvas.height = 48, 48
    p.timebase.fps_num, p.timebase.fps_den = 30000, 1001
    save_revision(s, p)
    silent_img = ingest_local(s, p.project_id, _png(
        tmp_path / "silent.png", size=(48, 48)))["asset_id"]
    right_v = _av_video(s, tmp_path / "right.mp4", color="green",
                        freq=880, dur=2.0, fps="30000/1001")
    right_vid = ingest_local(s, p.project_id, right_v)["asset_id"]
    proj = Project(
        project_id=p.project_id, timebase=p.timebase, canvas=p.canvas,
        tracks=[Track(id="V1", type="video", clips=[
            Clip(id="c1", asset_id=silent_img, track_id="V1",
                 start_frame=0, duration_frames=30),
            Clip(id="c2", asset_id=right_vid, track_id="V1",
                 start_frame=30, duration_frames=30),
        ])],
        transitions=[Transition(
            id="transition.crossfade", left_clip_id="c1",
            right_clip_id="c2", duration_frames=8,
            params={"audio_crossfade": True})],
    )
    out = s.project_dir(p.project_id) / "renders" / "frac.mp4"
    _render(s, proj, out)
    fps = 30000 / 1001
    expected = (60 - 8) / fps
    probe = subprocess.run(
        [s.ffprobe, "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(out)],
        capture_output=True, text=True, timeout=30, check=True)
    assert abs(float(probe.stdout.strip()) - expected) < 0.2
    data, sr = _dsp_decode(s, out)
    ov_start = 30 / fps - 8 / fps  # right clip starts 8 frames early
    ov_end = 30 / fps
    early = _tone_amp(data, sr, 880, ov_start + 0.02, ov_start + 0.08)
    late = _tone_amp(data, sr, 880, ov_end - 0.08, ov_end - 0.02)
    assert late > early * 2.0, (early, late)
    assert _tone_amp(data, sr, 880, ov_end + 0.15, ov_end + 0.35) > 0.12

    # Non-zero source offset: clip starts 1 s into a 440->550 Hz source and
    # must play the 550 Hz section; crossfade still tracks the right clip.
    two = _tone_sequence_wav(tmp_path / "two.wav",
                             [(440.0, 1.0), (550.0, 1.5)])
    p2 = create_project(s, "Offset xfade", profile="square_social")
    p2.canvas.width, p2.canvas.height = 48, 48
    p2.timebase.fps_num, p2.timebase.fps_den = 30, 1
    save_revision(s, p2)
    img1 = ingest_local(s, p2.project_id, _png(
        tmp_path / "o1.png", size=(48, 48)))["asset_id"]
    img2 = ingest_local(s, p2.project_id, _png(
        tmp_path / "o2.png", color=(40, 90, 10), size=(48, 48)))["asset_id"]
    off_a = ingest_local(s, p2.project_id, two)["asset_id"]
    right_a = ingest_local(s, p2.project_id, _tone_wav(
        tmp_path / "o880.wav", 880, dur=2.0))["asset_id"]
    proj2 = Project(
        project_id=p2.project_id, timebase=p2.timebase, canvas=p2.canvas,
        tracks=[
            Track(id="V1", type="video", clips=[
                Clip(id="c1", asset_id=img1, track_id="V1",
                     start_frame=0, duration_frames=40),
                Clip(id="c2", asset_id=img2, track_id="V1",
                     start_frame=40, duration_frames=40),
            ]),
            Track(id="A1", type="audio", clips=[
                Clip(id="a1", asset_id=off_a, track_id="A1",
                     start_frame=0, duration_frames=40, src_in=30,
                     src_out=70),
                Clip(id="a2", asset_id=right_a, track_id="A1",
                     start_frame=40, duration_frames=40),
            ]),
        ],
        transitions=[Transition(
            id="transition.crossfade", left_clip_id="c1",
            right_clip_id="c2", duration_frames=8,
            params={"audio_crossfade": True,
                    "audio_crossfade_tracks": ["A1"]})],
    )
    out2 = s.project_dir(p2.project_id) / "renders" / "offset.mp4"
    _render(s, proj2, out2)
    data2, sr2 = _dsp_decode(s, out2)
    assert _tone_amp(data2, sr2, 550, 0.2, 0.5) > 0.12
    assert _tone_amp(data2, sr2, 440, 0.2, 0.5) < 0.03
    ov_s = 40 / 30 - 8 / 30
    ov_e = 40 / 30
    assert (_tone_amp(data2, sr2, 550, ov_e - 0.07, ov_e - 0.02)
            < _tone_amp(data2, sr2, 550, ov_s + 0.02, ov_s + 0.07))
    assert (_tone_amp(data2, sr2, 880, ov_e - 0.07, ov_e - 0.02)
            > _tone_amp(data2, sr2, 880, ov_s + 0.02, ov_s + 0.07))


def test_set_text_oversized_error_is_bounded(tmp_path):
    import json as _json

    s, trust, p = _cap_project(tmp_path)
    res = _patch(s, trust, p.project_id, p.revision, [
        {"op": "add_text", "track_id": "T1", "clip_id": "c1",
         "text": "ok", "start_frame": 0, "duration_frames": 20}])
    assert res["ok"]
    proj = load_project(s, p.project_id)
    res = _patch(s, trust, p.project_id, proj.revision, [
        {"op": "set_text", "clip_id": "c1", "text": "x" * 100_000}])
    assert not res["ok"] and res["error"]["code"] == "SCHEMA"
    assert len(_json.dumps(res, ensure_ascii=False).encode()) < 5000


@needs_ffmpeg
def test_audio_crossfade_ignored_when_transition_is_not_applied(tmp_path):
    s = _settings(tmp_path)
    p = create_project(s, "Unapplied xfade", profile="square_social")
    p.canvas.width, p.canvas.height = 48, 48
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    v1 = _av_video(s, tmp_path / "u1.mp4", color="red", freq=440, dur=1.0)
    v2 = _av_video(s, tmp_path / "u2.mp4", color="blue", freq=880, dur=1.0)
    a1 = ingest_local(s, p.project_id, v1)["asset_id"]
    a2 = ingest_local(s, p.project_id, v2)["asset_id"]
    meta = get_assets_manifest(s, p.project_id)
    for gap, dur in ((10, 12), (0, 30), (0, 0)):
        proj = Project(
            project_id=p.project_id, timebase=p.timebase, canvas=p.canvas,
            tracks=[Track(id="V1", type="video", clips=[
                Clip(id="c1", asset_id=a1, track_id="V1", start_frame=0,
                     duration_frames=30, src_out=30),
                Clip(id="c2", asset_id=a2, track_id="V1",
                     start_frame=30 + gap, duration_frames=30, src_out=30),
            ])],
            transitions=[Transition(
                id="transition.crossfade", left_clip_id="c1",
                right_clip_id="c2", duration_frames=dur,
                params={"audio_crossfade": True})],
        )
        plan = compiler.compile_project(proj, asset_meta=meta)
        assert not any("~audio" in n.id for n in plan.audio_nodes), (gap, dur)
        pre = qa.preflight(proj, asset_paths(s, p.project_id), meta)
        assert any(w.startswith("AUDIO_OF_VIDEO_IGNORED:") for w in pre["warns"])
        assert not any(w.startswith("TRANSITION_AUDIO_XFADE:") for w in pre["warns"])


@needs_ffmpeg
def test_audio_crossfade_does_not_touch_unlisted_same_window_narration(tmp_path):
    s = _settings(tmp_path)
    p = create_project(s, "Narration guard", profile="square_social")
    p.canvas.width, p.canvas.height = 48, 48
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    img = ingest_local(s, p.project_id, _png(tmp_path / "n.png", size=(48, 48)))["asset_id"]
    narr = ingest_local(s, p.project_id, _tone_wav(
        tmp_path / "n.wav", 220, dur=2.0))["asset_id"]
    proj = Project(
        project_id=p.project_id, timebase=p.timebase, canvas=p.canvas,
        tracks=[
            Track(id="V1", type="video", clips=[
                Clip(id="c1", asset_id=img, track_id="V1", start_frame=0,
                     duration_frames=30),
                Clip(id="c2", asset_id=img, track_id="V1", start_frame=30,
                     duration_frames=30),
            ]),
            Track(id="A1", type="audio", clips=[Clip(
                id="nar", asset_id=narr, track_id="A1", start_frame=0,
                duration_frames=30)]),
        ],
        transitions=[Transition(
            id="transition.crossfade", left_clip_id="c1",
            right_clip_id="c2", duration_frames=12,
            params={"audio_crossfade": True})],
    )
    plan = compiler.compile_project(proj, asset_meta=get_assets_manifest(s, p.project_id))
    assert "audio_crossfade_linked" not in (plan.audio_nodes[0].params or {})
    # Explicit opt-in crossfade tracks still marks the clip.
    proj.transitions[0].params["audio_crossfade_tracks"] = ["A1"]
    plan2 = compiler.compile_project(proj, asset_meta=get_assets_manifest(s, p.project_id))
    assert plan2.audio_nodes[0].params.get("audio_crossfade_linked") is True


def test_caption_overlap_detects_transition_fold_overlap():
    p = Project(project_id="cx", canvas=Canvas(width=64, height=64),
                timebase=Timebase(fps_num=30, fps_den=1), tracks=[
                    Track(id="V1", type="video", clips=[
                        Clip(id="v1", asset_id="", track_id="V1", start_frame=0,
                             duration_frames=60),
                        Clip(id="v2", asset_id="", track_id="V1", start_frame=60,
                             duration_frames=60),
                    ]),
                    Track(id="T1", type="text", clips=[
                        Clip(id="a", asset_id="", track_id="T1", start_frame=0,
                             duration_frames=60, text="A"),
                        Clip(id="b", asset_id="", track_id="T1", start_frame=60,
                             duration_frames=60, text="B"),
                    ]),
                ], transitions=[Transition(
                    id="transition.crossfade", left_clip_id="v1",
                    right_clip_id="v2", duration_frames=12)])
    findings = [f for f in creative_qa.detect_caption_timing(p)
                if f.measurements.get("reason") == "same_track_overlap"]
    assert findings, "adjacent captions overlap after a crossfade fold"
    assert findings[0].frame_range == [48, 60]


def test_timeline_summary_exposes_transition_params(tmp_path):
    s, trust, p = _cap_project(tmp_path)
    res = _patch(s, trust, p.project_id, p.revision, [
        {"op": "add_text", "track_id": "T1", "clip_id": "c1",
         "text": "a", "start_frame": 0, "duration_frames": 20}])
    assert res["ok"]
    proj = load_project(s, p.project_id)
    # Build two minimal clips with transition params via repository API.
    from vidcraft.domain.models import Clip, Track, Transition
    proj.tracks.extend([
        Track(id="V1", type="video", clips=[
            Clip(id="v1", asset_id="", track_id="V1", start_frame=0, duration_frames=30),
            Clip(id="v2", asset_id="", track_id="V1", start_frame=30, duration_frames=30)]),
    ])
    proj.transitions = [Transition(
        id="transition.crossfade", left_clip_id="v1", right_clip_id="v2",
        duration_frames=12, params={"audio_crossfade": True})]
    save_revision(s, proj)
    summary = timeline_get_impl(s, p.project_id, summary=True)
    assert summary["ok"]
    tr = summary["data"]["transitions"][0]
    assert tr["params"] == {"audio_crossfade": True}


@needs_ffmpeg
def test_audio_only_export_handles_opt_in_embedded_crossfade(tmp_path):
    from vidcraft.render import audio_export

    s = _settings(tmp_path)
    p = create_project(s, "Audio only xfade", profile="square_social")
    p.canvas.width, p.canvas.height = 48, 48
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    v1 = _av_video(s, tmp_path / "ao1.mp4", color="red", freq=440, dur=2.0)
    v2 = _av_video(s, tmp_path / "ao2.mp4", color="blue", freq=880, dur=2.0)
    a1 = ingest_local(s, p.project_id, v1)["asset_id"]
    a2 = ingest_local(s, p.project_id, v2)["asset_id"]
    meta = get_assets_manifest(s, p.project_id)
    proj = Project(
        project_id=p.project_id, timebase=p.timebase, canvas=p.canvas,
        tracks=[Track(id="V1", type="video", clips=[
            Clip(id="c1", asset_id=a1, track_id="V1", start_frame=0,
                 duration_frames=60, src_out=60),
            Clip(id="c2", asset_id=a2, track_id="V1", start_frame=60,
                 duration_frames=60, src_out=60)])],
        transitions=[Transition(
            id="transition.crossfade", left_clip_id="c1",
            right_clip_id="c2", duration_frames=12,
            params={"audio_crossfade": True})],
    )
    out = s.project_dir(p.project_id) / "renders" / "audio.m4a"
    audio_export.render_audio_only(s, proj, asset_paths(s, p.project_id), out,
                                   asset_meta=meta)
    assert out.is_file() and out.stat().st_size > 1000
    assert audio_export.usable_audio_nodes(
        proj, asset_paths(s, p.project_id), None, asset_meta=meta)
    dur = subprocess.run(
        [s.ffprobe, "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(out)],
        capture_output=True, text=True, timeout=30, check=True)
    # Authored project duration is preserved (4.0 s) with trailing silence.
    assert abs(float(dur.stdout.strip()) - 4.0) < 0.25



def test_crossfade_predicate_ignores_non_video_tracks():
    from vidcraft.render.transitions import applied_crossfade_transitions

    p = Project(project_id="ovtr", canvas=Canvas(width=64, height=64),
                timebase=Timebase(fps_num=30, fps_den=1), tracks=[
                    Track(id="V1", type="video", clips=[
                        Clip(id="v1", asset_id="", track_id="V1",
                             start_frame=0, duration_frames=120)]),
                    Track(id="O1", type="overlay", clips=[
                        Clip(id="o1", asset_id="", track_id="O1",
                             start_frame=0, duration_frames=60),
                        Clip(id="o2", asset_id="", track_id="O1",
                             start_frame=60, duration_frames=60)]),
                    Track(id="T1", type="text", clips=[
                        Clip(id="a", asset_id="", track_id="T1",
                             start_frame=0, duration_frames=60, text="A"),
                        Clip(id="b", asset_id="", track_id="T1",
                             start_frame=60, duration_frames=60, text="B"),
                    ]),
                ], transitions=[Transition(
                    id="transition.crossfade", left_clip_id="o1",
                    right_clip_id="o2", duration_frames=12,
                    params={"audio_crossfade": True})])
    assert applied_crossfade_transitions(p) == []
    assert not [f for f in creative_qa.detect_caption_timing(p)
                if f.measurements.get("reason") == "same_track_overlap"]


# ---------------------------------------------------------------------------
# 4) Audit regressions (per-transition scoping, karaoke text sync, partial
#    embedded overlap, mount transitions, ignored extra video tracks, preview
#    cache keys)
# ---------------------------------------------------------------------------

def test_audio_crossfade_tracks_scoped_per_transition(tmp_path):
    s = _settings(tmp_path)
    a1 = _tone_wav(tmp_path / "p1.wav", 440)
    a3 = _tone_wav(tmp_path / "p3.wav", 990)
    proj = Project(
        project_id="scope", timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=64, height=64),
        tracks=[
            Track(id="V1", type="video", clips=[
                Clip(id=f"c{i}", asset_id=f"i{i}", track_id="V1",
                     start_frame=i * 60, duration_frames=60) for i in range(4)
            ]),
            Track(id="A1", type="audio", clips=[
                Clip(id="a1", asset_id="s1", track_id="A1",
                     start_frame=0, duration_frames=60),
                Clip(id="a3", asset_id="s3", track_id="A1",
                     start_frame=120, duration_frames=60),
            ]),
        ],
        transitions=[
            Transition(id="transition.crossfade", left_clip_id="c0",
                       right_clip_id="c1", duration_frames=12,
                       params={"audio_crossfade": True}),
            Transition(id="transition.crossfade", left_clip_id="c2",
                       right_clip_id="c3", duration_frames=12,
                       params={"audio_crossfade": True,
                               "audio_crossfade_tracks": ["A1"]}),
        ],
    )
    plan = compiler.compile_project(proj)
    by_id = {n.id: n for n in plan.audio_nodes}
    assert "audio_crossfade_linked" not in (by_id["a1"].params or {})
    assert "audio_crossfade_links" not in (by_id["a1"].params or {})
    assert by_id["a3"].params.get("audio_crossfade_linked") is True
    assert by_id["a3"].params.get("audio_crossfade_links") == [["c2", "c3"]]
    spans = [("c0", "c1", 0.4), ("c2", "c3", 0.4)]
    assert be._audio_xfade_spans(proj, spans) == spans
    graph = _graph(s, plan, {"s1": a1, "s3": a3}, tmp_path,
                   xfade_spans=spans, audio_xfade_spans=spans, out_dur=7.2)
    # Only a3 (matched to c2->c3) fades; a1 is untouched.
    assert graph.count("afade") == 1


def test_caption_words_syncs_clip_text_srt_and_ass(tmp_path):
    import re

    from vidcraft.render.subtitle_ass import write_ass
    from vidcraft.render.subtitles import collect_cues, to_srt

    s, trust, p = _cap_project(tmp_path)
    pid = p.project_id
    res = _patch(s, trust, pid, p.revision, [
        {"op": "add_text", "track_id": "T1", "clip_id": "kara",
         "text": "bản cũ", "start_frame": 0, "duration_frames": 60},
        {"op": "set_text", "clip_id": "kara", "text": "Xin chào bạn"},
        {"op": "caption_words", "clip_id": "kara",
         "words": [{"text": "Xin", "start_ms": 0, "end_ms": 300},
                   {"text": "chào", "start_ms": 300, "end_ms": 600}]},
    ])
    assert res["ok"], res
    proj = load_project(s, pid)
    _t, clip = proj.find_clip("kara")
    assert clip.text == "Xin chào"
    assert collect_cues(proj, 30)[0]["text"] == "Xin chào"
    assert "Xin chào" in to_srt(proj, 30)
    assert "bản cũ" not in to_srt(proj, 30)

    # Append keeps word order/spacing and refreshes clip.text as well.
    rev = _patch(s, trust, pid, proj.revision, [
        {"op": "caption_words", "clip_id": "kara", "mode": "append",
         "words": [{"text": ",", "start_ms": 600, "end_ms": 700},
                   {"text": "bạn", "start_ms": 700, "end_ms": 1000}]},
    ])
    assert rev["ok"], rev
    proj = load_project(s, pid)
    _t, clip = proj.find_clip("kara")
    assert clip.text == "Xin chào, bạn"
    srt = to_srt(proj, 30)
    assert "Xin chào, bạn" in srt
    ass_path = write_ass(proj, tmp_path / "kara.ass")
    ass = ass_path.read_text(encoding="utf-8")
    dialogue = next(line for line in ass.splitlines()
                    if line.startswith("Dialogue:"))
    body = dialogue.split(",", 9)[9]
    plain_ass = re.sub(r"\{[^}]*\}", "", body).replace("\\N", "\n")
    assert plain_ass == "Xin chào, bạn"
    assert plain_ass == collect_cues(proj, 30)[0]["text"]

    # Same-text set_text is a no-op; changed non-empty text still refuses;
    # whitespace clear drops stale words so SRT/ASS disappear together.
    same = _patch(s, trust, pid, proj.revision, [
        {"op": "set_text", "clip_id": "kara", "text": "Xin chào, bạn"}])
    assert same["ok"], same
    bad = _patch(s, trust, pid, same["revision"], [
        {"op": "set_text", "clip_id": "kara", "text": "khác"}])
    assert bad["ok"] is False and bad["error"]["code"] == "SCHEMA"
    clear = _patch(s, trust, pid, same["revision"], [
        {"op": "set_text", "clip_id": "kara", "text": "  "}])
    assert clear["ok"], clear
    cleared = load_project(s, pid)
    _t, clip = cleared.find_clip("kara")
    assert clip.text == "  " and clip.words == []
    assert collect_cues(cleared, 30) == []
    assert to_srt(cleared, 30) == ""
    assert write_ass(cleared, tmp_path / "cleared.ass") is None


def test_audio_crossfade_partial_explicit_overlap_keeps_nonoverlapped_embedded(tmp_path):
    s = _settings(tmp_path)
    v1 = _tone_wav(tmp_path / "v1.wav", 440)
    v2 = _tone_wav(tmp_path / "v2.wav", 880)
    proj = Project(
        project_id="partial", timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=64, height=64),
        tracks=[
            Track(id="V1", type="video", clips=[
                Clip(id="c1", asset_id="v1", track_id="V1",
                     start_frame=0, duration_frames=60),
                Clip(id="c2", asset_id="v2", track_id="V1",
                     start_frame=60, duration_frames=60),
            ]),
            Track(id="A2", type="audio", clips=[
                Clip(id="dup", asset_id="v1", track_id="A2",
                     start_frame=0, duration_frames=20, src_in=0),
            ]),
        ],
        transitions=[Transition(
            id="transition.crossfade", left_clip_id="c1",
            right_clip_id="c2", duration_frames=12,
            params={"audio_crossfade": True})],
    )
    meta = {"v1": {"kind": "video", "has_audio": True},
            "v2": {"kind": "video", "has_audio": True}}
    plan = compiler.compile_project(proj, asset_meta=meta)
    nodes = {n.id: n for n in plan.audio_nodes}
    # Embedded c1 audio survives for the non-overlapped tail [20, 60) from
    # source frame 20, so the left side still has crossfade source.
    frag = nodes["c1~audio"]
    assert (frag.start_frame, frag.duration_frames) == (20, 40)
    assert frag.params["src_in"] == 20
    assert frag.params.get("source_clip_id") == "c1"
    # No embedded node doubles the explicit 0-20 window; c2 audio stays whole.
    assert not [n for n in plan.audio_nodes
                if n.id.startswith("c1~audio")
                and n.start_frame < 20 and n.start_frame + n.duration_frames > 0]
    assert "c2~audio" in nodes
    # Left embedded fragment still receives the crossfade fade-out.
    graph = _graph(s, plan, {"v1": v1, "v2": v2}, tmp_path,
                   xfade_spans=[("c1", "c2", 0.4)],
                   audio_xfade_spans=[("c1", "c2", 0.4)], out_dur=3.6)
    assert graph.count("afade") >= 2


def test_nested_mount_transition_not_reported_as_applied(tmp_path):
    from vidcraft.render.transitions import applied_audio_crossfade_pairs, applied_crossfade_transitions

    child = Project(
        project_id="child", timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=64, height=64),
        tracks=[Track(id="V1", type="video", clips=[
            Clip(id="nv", asset_id="img", track_id="V1",
                 start_frame=0, duration_frames=120)])],
    )
    parent = Project(
        project_id="parent", timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=64, height=64),
        tracks=[
            Track(id="V1", type="video", clips=[
                Clip(id="m1", asset_id="", track_id="V1", sequence_id="child",
                     start_frame=0, duration_frames=60, src_in=0),
                Clip(id="m2", asset_id="", track_id="V1", sequence_id="child",
                     start_frame=60, duration_frames=60, src_in=60),
            ]),
            Track(id="T1", type="text", clips=[
                Clip(id="a", asset_id="", track_id="T1",
                     start_frame=0, duration_frames=60, text="A"),
                Clip(id="b", asset_id="", track_id="T1",
                     start_frame=60, duration_frames=60, text="B"),
            ]),
        ],
        transitions=[Transition(
            id="transition.crossfade", left_clip_id="m1",
            right_clip_id="m2", duration_frames=12,
            params={"audio_crossfade": True})],
    )
    assert applied_crossfade_transitions(parent) == []
    assert applied_audio_crossfade_pairs(parent) == set()
    findings = creative_qa.detect_caption_timing(parent)
    assert not [f for f in findings
                if f.measurements.get("reason") == "same_track_overlap"]
    asset = str(tmp_path / "img.png")
    _png(tmp_path / "img.png")
    meta = {"img": {"kind": "image"}}
    pre = qa.preflight(
        parent, {"img": asset}, meta,
        seq={"projects": {"child": child}, "assets": {"img": asset},
             "meta": meta})
    assert pre["ok"] is True
    assert not any(w.startswith("TRANSITION_AUDIO_XFADE:") for w in pre["warns"])
    assert not any(w.startswith("CAPTION_OVERLAP:") for w in pre["warns"])


def test_caption_boundary_ignores_ignored_extra_video_tracks(tmp_path):
    proj = Project(
        project_id="v2ignore", timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=64, height=64),
        tracks=[
            Track(id="V1", type="video", clips=[
                Clip(id="v1", asset_id="img", track_id="V1",
                     start_frame=0, duration_frames=60)]),
            Track(id="V2", type="video", clips=[
                Clip(id="v2", asset_id="img", track_id="V2",
                     start_frame=60, duration_frames=60)]),
            Track(id="T1", type="text", clips=[
                Clip(id="cap", asset_id="", track_id="T1",
                     start_frame=60, duration_frames=60, text="Xin chào")]),
        ],
    )
    findings = creative_qa.detect_caption_timing(proj)
    boundary = [f for f in findings
                if f.measurements.get("reason") == "caption_beyond_visual_boundary"]
    assert len(boundary) == 1
    assert boundary[0].code == "CREATIVE_CAPTION_BOUNDARY"
    assert boundary[0].measurements["visual_range"] == [0, 60]
    asset = str(tmp_path / "img.png")
    _png(tmp_path / "img.png")
    pre = qa.preflight(proj, {"img": asset}, {"img": {"kind": "image"}})
    assert any(w.startswith("CAPTION_BOUNDARY:") for w in pre["warns"])


def test_audio_only_transition_params_do_not_change_preview_signatures():
    from vidcraft.preview.signature import (
        frame_dependency_signature,
        reference_preview_signature,
    )

    def build(params):
        return Project(
            project_id="sig", timebase=Timebase(fps_num=30, fps_den=1),
            canvas=Canvas(width=64, height=64),
            tracks=[Track(id="V1", type="video", clips=[
                Clip(id="c1", asset_id="img", track_id="V1",
                     start_frame=0, duration_frames=60),
                Clip(id="c2", asset_id="img", track_id="V1",
                     start_frame=60, duration_frames=60),
            ])],
            transitions=[Transition(
                id="transition.crossfade", left_clip_id="c1",
                right_clip_id="c2", duration_frames=12, params=params)],
        )

    base_params = {}
    opt_in = {"audio_crossfade": True}
    tracks = {"audio_crossfade": True, "audio_crossfade_tracks": ["A1"]}
    meta = {"img": {"kind": "image"}}
    base = build(base_params)
    ref0 = reference_preview_signature(base, {}, meta)
    frame0 = frame_dependency_signature(base, meta, 10)
    for params in (opt_in, tracks):
        changed = build(params)
        assert reference_preview_signature(changed, {}, meta) == ref0
        assert frame_dependency_signature(changed, meta, 10) == frame0

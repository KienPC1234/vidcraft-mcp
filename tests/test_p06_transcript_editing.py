"""Phase P06 tests: text-based editing, rational mapping, cleanup and translation."""
from __future__ import annotations

import sys
from fractions import Fraction
from pathlib import Path

from vidcraft.app import transcript_edit as te
from vidcraft.app.assets import ingest_local
from vidcraft.app.projects import create_project
from vidcraft.app.transactions import commit_ops
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.models import Clip, Project, Timebase, Track
from vidcraft.mcp.contracts import HistoryIn, PatchIn
from vidcraft.mcp.session import SessionManager
from vidcraft.mcp.simple_tools import SimpleToolsService
from vidcraft.mcp.tools.timeline import timeline_history_impl, timeline_patch_impl
from vidcraft.media import transcripts as TR
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project
from vidcraft.timeline.transaction import apply_ops

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.fixtures.creator_fixtures import (  # noqa: E402
    generate_audio_with_silence,
    generate_test_video,
)


def _settings(tmp_path: Path) -> Settings:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))


def _video_project(tmp_path: Path, duration_sec: float = 3.0, name: str = "P06"):
    s = _settings(tmp_path)
    trust = TrustStore(tmp_path / "trust.json")
    video = generate_test_video(
        s, tmp_path / "base.mp4", width=320, height=180,
        duration_sec=duration_sec, tone_hz=440,
    )
    p = create_project(s, name, "youtube_landscape")
    aid = ingest_local(s, p.project_id, video)["asset_id"]
    p = load_project(s, p.project_id)
    return s, trust, p, aid


def _setup_timeline(s: Settings, pid: str, aid: str, *, duration_frames: int,
                    captions: list[dict] | None = None) -> tuple[int, list[str]]:
    ops: list[dict] = [
        {"op": "insert_clip", "track_id": "V1", "asset_id": aid,
         "clip_id": "v1", "duration_frames": duration_frames, "src_in": 0},
        {"op": "insert_clip", "track_id": "A1", "asset_id": aid,
         "clip_id": "a1", "duration_frames": duration_frames, "src_in": 0},
    ]
    for idx, cue in enumerate(captions or [], start=1):
        ops.append({
            "op": "add_text", "track_id": "T1", "clip_id": f"cap{idx}",
            "text": cue["text"], "start_frame": cue["start_frame"],
            "duration_frames": cue["duration_frames"],
            "lang": cue.get("lang", "vi"),
        })
        if cue.get("words"):
            ops.append({"op": "caption_words", "clip_id": f"cap{idx}",
                        "words": cue["words"], "mode": "replace"})
    res = commit_ops(s, pid, ops, request_id="setup")
    assert res["ok"], res
    return int(res["revision"]), [c.get("clip_id", "") for c in ops if c.get("op") == "add_text"]


# ---------------------------------------------------------------------------
# Rational mapper: trimmed / split / speed-adjusted clips
# ---------------------------------------------------------------------------


def test_p06_rational_mapper_trimmed_split_speed_clips() -> None:
    p = Project(
        project_id="map_case",
        timebase=Timebase(fps_num=30, fps_den=1),
        tracks=[
            Track(id="V1", type="video", clips=[
                # Trimmed clip: src [30, 90) at 30 fps -> timeline [0, 60)
                Clip(id="trim", asset_id="a", track_id="V1", start_frame=0,
                     duration_frames=60, src_in=30, src_out=90,
                     src_rate_num=30, src_rate_den=1, speed=1.0),
                # Split continuation with speed=2: src [200, 320) -> 60 out frames
                Clip(id="fast", asset_id="a", track_id="V1", start_frame=60,
                     duration_frames=60, src_in=200, src_out=320,
                     src_rate_num=30, src_rate_den=1, speed=2.0),
            ]),
            Track(id="A1", type="audio", clips=[
                Clip(id="aud", asset_id="a", track_id="A1", start_frame=0,
                     duration_frames=120, src_in=0, src_out=120),
            ]),
        ],
    )
    mapper = te.TranscriptTimelineMapper(p, "V1")
    # 2000ms = source frame 60 -> trimmed clip offset 30 -> timeline 30.
    assert mapper.source_ms_to_timeline_exact(2000) == Fraction(30, 1)
    # 3000ms is the trimmed clip's tail boundary.
    assert mapper.source_ms_to_timeline_exact(3000) == Fraction(60, 1)
    # 8000ms = source frame 240 -> fast clip rel (240-200)*30/(2*30) = 20 -> 80.
    assert mapper.source_ms_to_timeline_exact(8000) == Fraction(80, 1)
    spans = mapper.map_source_interval(7500, 8500)
    assert len(spans) == 1 and spans[0].clip_id == "fast"
    assert spans[0].start_exact == Fraction(145, 2)  # 72.5
    assert spans[0].end_exact == Fraction(175, 2)    # 87.5
    frames = mapper.map_source_interval_to_frames(7500, 8500)
    assert frames == [{"start_frame": 72, "end_frame": 88, "clip_id": "fast"}]
    # Interval crossing trimmed clip + split continuation returns two spans.
    crossing = mapper.map_source_interval(2000, 8000)
    assert [s.clip_id for s in crossing] == ["trim", "fast"]
    assert crossing[0].start_exact == 30 and crossing[0].end_exact == 60
    assert crossing[1].start_exact == 60 and crossing[1].end_exact == 80
    # Reverse mapping timeline <=> source.
    assert mapper.timeline_frame_to_source_ms(80) == Fraction(8000, 1)
    assert te.source_ms_to_timeline_frame(p, "V1", 8000) == Fraction(80, 1)
    # 29.97 timebase rational math stays exact (no float accumulation).
    p_ntsc = p.model_copy(update={
        "timebase": Timebase(fps_num=30000, fps_den=1001),
    })
    mapper_ntsc = te.TranscriptTimelineMapper(p_ntsc, "V1")
    exact = mapper_ntsc.source_ms_to_timeline_exact(2000)
    assert exact is not None and exact > 0


def test_p06_compiled_transcript_cut_uses_split_and_ripple_and_retimes_captions() -> None:
    p = Project(
        project_id="cut_case",
        timebase=Timebase(fps_num=30, fps_den=1),
        tracks=[
            Track(id="V1", type="video", clips=[
                Clip(id="v", asset_id="a", track_id="V1", start_frame=0,
                     duration_frames=90, src_in=0, src_out=90,
                     src_rate_num=30, src_rate_den=1),
            ]),
            Track(id="A1", type="audio", clips=[
                Clip(id="aud", asset_id="a", track_id="A1", start_frame=0,
                     duration_frames=90, src_in=0, src_out=90,
                     src_rate_num=30, src_rate_den=1),
            ]),
            Track(id="T1", type="text", clips=[
                Clip(id="cap", asset_id="", track_id="T1", start_frame=0,
                     duration_frames=90, text="Xin chào từng từ",
                     lang="vi",
                     words=[
                         {"text": "Xin", "start_ms": 0, "end_ms": 500},
                         {"text": "chào", "start_ms": 500, "end_ms": 1000},
                         {"text": "từng", "start_ms": 1000, "end_ms": 1600},
                         {"text": "từ", "start_ms": 1600, "end_ms": 2200},
                     ]),
            ]),
        ],
    )
    plan = te.compile_delete_by_transcript(p, ranges_ms=[{"start_ms": 500, "end_ms": 1500}])
    op_names = [op["op"] for op in plan["ops"]]
    assert "split_at" in op_names and "ripple_delete" in op_names
    assert "caption_words" in op_names
    nxt, _ = apply_ops(p, [dict(op) for op in plan["ops"]])
    # 30 frames removed from all synchronized tracks.
    assert sum(c.duration_frames for c in nxt.track("V1").clips) == 60
    assert sum(c.duration_frames for c in nxt.track("A1").clips) == 60
    assert sum(c.duration_frames for c in nxt.track("T1").clips) == 60
    # No source content from the deleted middle survives on video/audio.
    v_windows = sorted((c.src_in, c.src_out, c.duration_frames)
                       for c in nxt.track("V1").clips)
    assert v_windows == [(0, 15, 15), (45, 90, 45)]
    cap_words = [w for c in nxt.track("T1").clips for w in (c.words or [])]
    assert all(not (500 <= w["start_ms"] < 1500) for w in cap_words)
    # Every remaining caption word stays inside its clip's duration.
    for clip in nxt.track("T1").clips:
        max_ms = clip.duration_frames * 1000 / 30
        for word in clip.words or []:
            assert 0 <= word["start_ms"] <= word["end_ms"] <= max_ms + 1


# ---------------------------------------------------------------------------
# Detectors + confidence gating (VI + English)
# ---------------------------------------------------------------------------


def test_p06_filler_and_repeat_detectors_confidence_gating() -> None:
    cues = [
        {
            "start_ms": 0, "end_ms": 1200, "text": "Um, this is a real sentence.", "lang": "en",
            "words": [
                {"text": "Um", "start_ms": 0, "end_ms": 250, "confidence": 0.96},
                {"text": "this", "start_ms": 250, "end_ms": 500, "confidence": 0.95},
                {"text": "is", "start_ms": 500, "end_ms": 750, "confidence": 0.95},
                {"text": "real", "start_ms": 750, "end_ms": 1000, "confidence": 0.95},
                {"text": "sentence", "start_ms": 1000, "end_ms": 1200, "confidence": 0.95},
            ],
        },
        {
            "start_ms": 1300, "end_ms": 2500, "text": "Hôm nay chúng ta nói về ừ và like.", "lang": "vi",
            "words": [
                {"text": "Hôm", "start_ms": 1300, "end_ms": 1450, "confidence": 0.94},
                {"text": "nay", "start_ms": 1450, "end_ms": 1600, "confidence": 0.94},
                {"text": "chúng", "start_ms": 1600, "end_ms": 1750, "confidence": 0.94},
                {"text": "ta", "start_ms": 1750, "end_ms": 1900, "confidence": 0.94},
                {"text": "nói", "start_ms": 1900, "end_ms": 2050, "confidence": 0.94},
                {"text": "về", "start_ms": 2050, "end_ms": 2200, "confidence": 0.94},
                {"text": "ừ", "start_ms": 2200, "end_ms": 2300, "confidence": 0.94},
                {"text": "và", "start_ms": 2300, "end_ms": 2350, "confidence": 0.94},
                {"text": "like", "start_ms": 2350, "end_ms": 2500, "confidence": 0.94},
            ],
        },
        {
            "start_ms": 2600, "end_ms": 3400, "text": "Low confidence um sample.", "lang": "en",
            "avg_logprob": -0.95,
            "words": [
                {"text": "Low", "start_ms": 2600, "end_ms": 2800, "confidence": 0.3},
                {"text": "um", "start_ms": 2800, "end_ms": 2950, "confidence": 0.2},
            ],
        },
        {
            "start_ms": 3500, "end_ms": 4700,
            "text": "The quick brown fox jumps over the fence.", "lang": "en",
        },
        {
            "start_ms": 4800, "end_ms": 6000,
            "text": "The quick brown fox jumps over the fence.", "lang": "en",
        },
        {
            "start_ms": 6500, "end_ms": 7100, "text": "Thank you.", "lang": "en",
        },
        {
            "start_ms": 7200, "end_ms": 7800, "text": "Thank you.", "lang": "en",
        },
    ]
    fillers = te.detect_fillers(cues, min_confidence=0.75)
    high_um = [f for f in fillers if f["normalized"] == "um" and f["confidence"] >= 0.75]
    assert high_um and high_um[0]["start_ms"] == 0 and high_um[0]["auto_delete"] is True
    assert any(f["normalized"] == "ừ" and f["confidence"] >= 0.75 for f in fillers)
    weak_like = [f for f in fillers if f["normalized"] == "like"]
    assert weak_like and weak_like[0]["review_required"] is True
    assert weak_like[0]["auto_delete"] is False
    low_um = [f for f in fillers if f["cue_index"] == 2 and f["normalized"] == "um"]
    assert low_um and low_um[0]["review_required"] is True and low_um[0]["auto_delete"] is False

    repeats = te.detect_repeated_sentences(cues, min_confidence=0.75)
    long_repeat = [r for r in repeats if "quick brown fox" in r["normalized"]]
    assert long_repeat and long_repeat[0]["confidence"] >= 0.75
    assert long_repeat[0]["auto_delete"] is True
    short_repeat = [r for r in repeats if r["normalized"] == "thank you"]
    assert short_repeat and short_repeat[0]["review_required"] is True
    assert short_repeat[0]["auto_delete"] is False

    report = te.detect_cleanup_candidates(cues, min_confidence=0.75)
    assert report["accepted"] and report["review_required"]
    assert all(c["confidence"] >= 0.75 for c in report["accepted"])
    assert all(c["confidence"] < 0.75 for c in report["review_required"])

    # Compiler with gated candidates deletes only high-confidence spans.
    p = Project(
        project_id="gate",
        timebase=Timebase(fps_num=30, fps_den=1),
        tracks=[Track(id="V1", type="video", clips=[
            Clip(id="v", asset_id="a", track_id="V1", start_frame=0,
                 duration_frames=240, src_in=0, src_out=240,
                 src_rate_num=30, src_rate_den=1)])],
        )
    plan = te.compile_delete_by_transcript(
        p, cues=cues, candidates=report["candidates"], min_confidence=0.75,
    )
    # 0..250ms high-confidence "Um" selected; low-confidence items not cut.
    cut_frames = plan["cuts"]
    assert any(a <= 8 and b >= 7 for a, b in cut_frames)
    assert plan["skipped_review"]
    assert all(float(s["confidence"]) < 0.75 for s in plan["skipped_review"])
    selected_starts = {float(s["start_ms"]) for s in plan["selected"]}
    assert 0.0 in selected_starts and 2200.0 in selected_starts
    assert 2350.0 not in selected_starts  # weak "like" preserved for review
    assert 2800.0 not in selected_starts  # low-confidence "um" preserved


def test_p06_low_confidence_cleanup_is_noop_and_preserves_segments(tmp_path: Path) -> None:
    s, _trust, p, aid = _video_project(tmp_path, duration_sec=2.0, name="P06Gate")
    rev, _ = _setup_timeline(s, p.project_id, aid, duration_frames=60)
    cues = [{
        "start_ms": 0, "end_ms": 1000, "text": "Um, definitely keep this.",
        "lang": "en", "avg_logprob": -1.0,
        "words": [
            {"text": "Um", "start_ms": 0, "end_ms": 200, "confidence": 0.1},
            {"text": "keep", "start_ms": 200, "end_ms": 1000, "confidence": 0.1},
        ],
    }]
    TR.attach_transcript(s, p.project_id, aid, lang="en", cues=cues)
    res = te.delete_by_transcript(
        s, p.project_id, asset_id=aid, cleanup="fillers", min_confidence=0.75,
    )
    assert res["ok"] and res["data"]["no_op"] is True
    assert res["revision"] == rev
    assert res["data"]["skipped_review"]
    after = load_project(s, p.project_id)
    assert after.revision == rev and after.duration_frames() == 60


# ---------------------------------------------------------------------------
# Immutable raw transcript, editable view, dry-run/commit/idempotency/undo
# ---------------------------------------------------------------------------


def test_p06_raw_transcript_immutable_and_dryrun_commit_idempotency_undo(tmp_path: Path) -> None:
    s, trust, p, aid = _video_project(tmp_path, duration_sec=3.0, name="P06Flow")
    pid = p.project_id
    cues = [
        {"start_ms": 0, "end_ms": 1000, "text": "Xin chào Đà Lạt.", "lang": "vi",
         "words": [{"text": "Xin", "start_ms": 0, "end_ms": 400},
                   {"text": "chào", "start_ms": 400, "end_ms": 800},
                   {"text": "Đà", "start_ms": 800, "end_ms": 900},
                   {"text": "Lạt.", "start_ms": 900, "end_ms": 1000}]},
        {"start_ms": 1000, "end_ms": 2000, "text": "Um, keep only the best part.", "lang": "en",
         "words": [{"text": "Um", "start_ms": 1000, "end_ms": 1200, "confidence": 0.97},
                   {"text": "keep", "start_ms": 1200, "end_ms": 1400, "confidence": 0.95},
                   {"text": "only", "start_ms": 1400, "end_ms": 1600, "confidence": 0.95},
                   {"text": "the", "start_ms": 1600, "end_ms": 1750, "confidence": 0.95},
                   {"text": "best", "start_ms": 1750, "end_ms": 1900, "confidence": 0.95},
                   {"text": "part.", "start_ms": 1900, "end_ms": 2000, "confidence": 0.95}]},
        {"start_ms": 2000, "end_ms": 3000, "text": "Phụ đề tiếng Việt chuẩn.", "lang": "vi"},
    ]
    attached = TR.attach_transcript(s, pid, aid, lang="vi", cues=cues)
    raw_path = TR.raw_transcript_path(s, pid, aid)
    editable_path = TR.editable_transcript_path(s, pid, aid)
    raw_bytes = raw_path.read_bytes()
    raw_transcript_bytes = TR.transcript_path(s, pid, aid).read_bytes()
    assert attached["raw_sha256"]
    rev0, _ = _setup_timeline(
        s, pid, aid, duration_frames=90,
        captions=[
            {"text": "Xin chào Đà Lạt.", "start_frame": 0, "duration_frames": 30,
             "lang": "vi"},
            {"text": "Um keep only the best part.", "start_frame": 30,
             "duration_frames": 30, "lang": "en",
             "words": [{"text": "Um", "start_ms": 0, "end_ms": 200},
                       {"text": "keep", "start_ms": 200, "end_ms": 1000}]},
            {"text": "Phụ đề tiếng Việt chuẩn.", "start_frame": 60,
             "duration_frames": 30, "lang": "vi"},
        ],
    )
    before = load_project(s, pid)
    timeline_before = before.model_dump()

    # Dry-run: no revision bump, no timeline/editable transcript mutation.
    dry = te.delete_by_transcript(
        s, pid, asset_id=aid, ranges_ms=[{"start_ms": 1000, "end_ms": 1200}],
        dry_run=True,
    )
    assert dry["ok"] and dry["data"]["dry_run"] is True
    assert dry["revision"] == rev0
    assert dry["data"]["op_count"] > 0
    ops = dry["data"]["ops"]
    assert any(op["op"] == "split_at" for op in ops)
    assert any(op["op"] == "ripple_delete" for op in ops)
    assert load_project(s, pid).model_dump() == timeline_before
    assert not editable_path.exists()
    assert raw_path.read_bytes() == raw_bytes

    # Commit: synced cut across V1/A1/T1, raw transcript unchanged.
    committed = te.delete_by_transcript(
        s, pid, asset_id=aid, ranges_ms=[{"start_ms": 1000, "end_ms": 1200}],
        request_id="p06-cut-1",
    )
    assert committed["ok"] and committed["revision"] == rev0 + 1
    assert committed["data"]["raw_transcript_preserved"] is True
    after = load_project(s, pid)
    assert sum(c.duration_frames for c in after.track("V1").clips) == 84
    assert sum(c.duration_frames for c in after.track("A1").clips) == 84
    assert sum(c.duration_frames for c in after.track("T1").clips) == 84
    assert raw_path.read_bytes() == raw_bytes
    assert TR.transcript_path(s, pid, aid).read_bytes() == raw_transcript_bytes
    view = TR.load_editable_transcript(s, pid, aid)
    assert view["view_revision"] == 1 and view["editable"] is True
    assert len(view["cues"]) == 3
    assert all("Um" not in c["text"] for c in view["cues"])
    assert any("keep only the best part." in c["text"] for c in view["cues"])
    assert view["raw_sha256"] == attached["raw_sha256"]

    # Idempotent replay returns same result and no extra revision.
    replay = te.delete_by_transcript(
        s, pid, asset_id=aid, ranges_ms=[{"start_ms": 1000, "end_ms": 1200}],
        request_id="p06-cut-1",
    )
    assert replay["ok"] and replay["revision"] == committed["revision"]
    assert replay["data"].get("idempotent_replay") is True
    conflict = te.delete_by_transcript(
        s, pid, asset_id=aid, ranges_ms=[{"start_ms": 2000, "end_ms": 2200}],
        request_id="p06-cut-1",
    )
    assert not conflict["ok"] and conflict["error"]["code"] == "IDEMPOTENCY_CONFLICT"

    # Undo via timeline_history restores full timeline; raw transcript intact.
    undone = timeline_history_impl(
        s, HistoryIn(project_id=pid, action="revert", revision=rev0,
                     base_revision=committed["revision"]),
    )
    assert undone["ok"]
    restored = load_project(s, pid)
    assert sum(c.duration_frames for c in restored.track("V1").clips) == 90
    assert sum(c.duration_frames for c in restored.track("A1").clips) == 90
    assert sum(c.duration_frames for c in restored.track("T1").clips) == 90
    assert raw_path.read_bytes() == raw_bytes
    reset = TR.reset_editable_transcript(s, pid, aid)
    assert reset["restored_from_raw"] is True
    assert reset["raw_sha256"] == attached["raw_sha256"]
    assert not editable_path.exists()
    _ = trust


# ---------------------------------------------------------------------------
# Translation workflow preserves timing
# ---------------------------------------------------------------------------


def test_p06_translation_attach_and_caption_timing_preservation(tmp_path: Path) -> None:
    s, trust, p, aid = _video_project(tmp_path, duration_sec=3.0, name="P06Trans")
    pid = p.project_id
    TR.attach_transcript(s, pid, aid, lang="vi", cues=[
        {"start_ms": 0, "end_ms": 1200, "text": "Xin chào", "lang": "vi"},
        {"start_ms": 1200, "end_ms": 2600, "text": "Tạm biệt", "lang": "vi"},
    ])
    raw_bytes = TR.raw_transcript_path(s, pid, aid).read_bytes()
    # Text-only translated transcript cues inherit exact source timing.
    tr = te.attach_translated_transcript(
        s, pid, aid, [{"text": "Hello"}, {"text": "Goodbye"}], "en",
    )
    assert tr["ok"] and tr["data"]["timing_preserved"] == 2
    loaded = TR.load_translated_transcript(s, pid, aid, "en")
    assert [(c["start_ms"], c["end_ms"], c["text"]) for c in loaded["cues"]] == [
        (0, 1200, "Hello"), (1200, 2600, "Goodbye"),
    ]
    assert TR.raw_transcript_path(s, pid, aid).read_bytes() == raw_bytes

    # Build captions on T1 then translate to T2 preserving exact frames.
    _setup_timeline(
        s, pid, aid, duration_frames=90,
        captions=[
            {"text": "Xin chào", "start_frame": 5, "duration_frames": 30, "lang": "vi"},
            {"text": "Tạm biệt", "start_frame": 40, "duration_frames": 35, "lang": "vi"},
        ],
    )
    project = load_project(s, pid)
    src_clips = sorted(project.track("T1").clips, key=lambda c: c.start_frame)
    assert [(c.start_frame, c.duration_frames) for c in src_clips] == [(5, 30), (40, 35)]

    dry = te.translate_captions(
        s, pid, [{"text": "Hello"}, {"text": "Goodbye"}], lang="en",
        source_track_id="T1", target_track_id="T2", dry_run=True,
    )
    assert dry["ok"] and dry["data"]["dry_run"] is True
    assert "T2" not in {t.id for t in load_project(s, pid).tracks}

    applied = te.translate_captions(
        s, pid, [{"text": "Hello"}, {"text": "Goodbye"}], lang="en",
        source_track_id="T1", target_track_id="T2", request_id="tr-1",
    )
    assert applied["ok"] and applied["data"]["timing_preserved_count"] == 2
    after = load_project(s, pid)
    t2 = after.track("T2")
    assert [(c.start_frame, c.duration_frames) for c in sorted(t2.clips, key=lambda c: c.start_frame)] == [
        (5, 30), (40, 35),
    ]
    assert all(c.lang == "en" for c in t2.clips)
    # Update translation in place keeps timing and replaces previous text.
    updated = te.translate_captions(
        s, pid, [{"text": "Hi"}, {"text": "Bye"}], lang="en",
        source_track_id="T1", target_track_id="T2", request_id="tr-2",
    )
    assert updated["ok"]
    after2 = load_project(s, pid)
    t2_new = sorted(after2.track("T2").clips, key=lambda c: c.start_frame)
    assert [c.text for c in t2_new] == ["Hi", "Bye"]
    assert [(c.start_frame, c.duration_frames) for c in t2_new] == [(5, 30), (40, 35)]
    _ = trust


# ---------------------------------------------------------------------------
# Enhanced silence cleanup (padding + breath protection)
# ---------------------------------------------------------------------------


def test_p06_enhanced_silence_ranges_padding_breath_and_service(tmp_path: Path) -> None:
    plan = te.build_enhanced_silence_ranges(
        [{"start": 0.8, "end": 1.8}],
        fps_num=30, fps_den=1, padding_ms=100, min_silence_ms=250,
    )
    # 0.8s+0.1s=0.9s -> frame 27; 1.8s-0.1s=1.7s -> frame 51.
    assert plan["ranges"] == [{"start_frame": 27, "end_frame": 51}]
    # Short spans after padding are preserved (no removal).
    tiny = te.build_enhanced_silence_ranges(
        [{"start": 1.0, "end": 1.2}], padding_ms=100, min_silence_ms=250,
    )
    assert tiny["ranges"] == []

    protected = te.build_enhanced_silence_ranges(
        [{"start_ms": 1000, "end_ms": 3000}],
        fps_num=30, fps_den=1, padding_ms=0, min_silence_ms=100,
        breath_ranges=[{"start_ms": 1800, "end_ms": 2200}],
    )
    # Breath window splits the removal range into two spans.
    assert len(protected["ranges"]) == 2
    assert protected["ranges"][0] == {"start_frame": 30, "end_frame": 54}
    assert protected["ranges"][1] == {"start_frame": 66, "end_frame": 90}

    s = _settings(tmp_path)
    audio = generate_audio_with_silence(tmp_path / "speech_gaps.wav")
    p = create_project(s, "P06Silence", "youtube_landscape")
    aid = ingest_local(s, p.project_id, audio)["asset_id"]
    p = load_project(s, p.project_id)
    res = commit_ops(s, p.project_id, [{
        "op": "insert_clip", "track_id": "A1", "asset_id": aid,
        "clip_id": "a1", "duration_frames": 90, "src_in": 0,
    }], request_id="sil-setup")
    rev = int(res["revision"])
    dry = te.enhanced_silence_cleanup(
        s, p.project_id, "a1", padding_ms=100, min_silence_ms=250,
        protect_breaths=False, dry_run=True,
    )
    assert dry["ok"] and dry["data"]["dry_run"] is True
    assert dry["data"]["cleanup"]["ranges"]
    assert load_project(s, p.project_id).track("A1").clips[0].duration_frames == 90
    applied = te.enhanced_silence_cleanup(
        s, p.project_id, "a1", padding_ms=100, min_silence_ms=250,
        protect_breaths=False, request_id="sil-1",
    )
    assert applied["ok"] and applied["revision"] == rev + 1
    remaining = sum(c.duration_frames for c in load_project(s, p.project_id).track("A1").clips)
    assert 60 < remaining < 90  # silence removed with natural-pause padding preserved
    assert any(op["op"] == "remove_silence" for op in applied["data"]["ops"])


# ---------------------------------------------------------------------------
# Simple MCP wiring (10-tool schema preserved) + synced cleanup
# ---------------------------------------------------------------------------


def test_p06_simple_mode_transcript_edit_and_caption_translate(tmp_path: Path) -> None:
    s, trust, p, aid = _video_project(tmp_path, duration_sec=2.0, name="P06Simple")
    pid = p.project_id
    cues = [
        {"start_ms": 0, "end_ms": 900, "text": "Um, welcome to the show.", "lang": "en",
         "words": [{"text": "Um", "start_ms": 0, "end_ms": 250, "confidence": 0.97},
                   {"text": "welcome", "start_ms": 250, "end_ms": 500, "confidence": 0.95},
                   {"text": "to", "start_ms": 500, "end_ms": 600, "confidence": 0.95},
                   {"text": "the", "start_ms": 600, "end_ms": 700, "confidence": 0.95},
                   {"text": "show.", "start_ms": 700, "end_ms": 900, "confidence": 0.95}]},
        {"start_ms": 900, "end_ms": 1800, "text": "Here is the real content.", "lang": "en"},
    ]
    TR.attach_transcript(s, pid, aid, lang="en", cues=cues)
    _setup_timeline(
        s, pid, aid, duration_frames=60,
        captions=[
            {"text": "Um welcome", "start_frame": 0, "duration_frames": 30, "lang": "en"},
            {"text": "Real content", "start_frame": 30, "duration_frames": 30, "lang": "en"},
        ],
    )
    mgr = SessionManager()
    svc = SimpleToolsService(get_settings=lambda: s, get_trust_store=lambda: trust,
                             session_manager=mgr)
    opened = svc.video_project(action="open", project_id=pid)
    assert opened["ok"]
    sid = opened["session_id"]

    prop = svc.video_edit(
        session_id=sid, mode="propose",
        edits=[{"type": "transcript", "asset_id": aid, "cleanup": "fillers"}],
    )
    assert prop["ok"], prop
    applied = svc.video_edit(session_id=sid, mode="apply",
                             proposal_id=prop["data"]["proposal_id"])
    assert applied["ok"], applied
    after = load_project(s, pid)
    # 250ms "Um" cut = ~8 frames from V1/A1/T1 in sync.
    assert sum(c.duration_frames for c in after.track("V1").clips) < 60
    assert sum(c.duration_frames for c in after.track("V1").clips) == sum(
        c.duration_frames for c in after.track("A1").clips)
    assert sum(c.duration_frames for c in after.track("T1").clips) == sum(
        c.duration_frames for c in after.track("V1").clips)

    # Translate existing caption cues preserving timing to T2 via video_caption.
    tr = svc.video_caption(session_id=sid, action="translate", lang="vi",
                           cues=[{"text": "Chào mừng"}, {"text": "Nội dung"}])
    assert tr["ok"], tr
    after_tr = load_project(s, pid)
    t1 = sorted(after_tr.track("T1").clips, key=lambda c: c.start_frame)
    t2 = sorted(after_tr.track("T2").clips, key=lambda c: c.start_frame)
    assert len(t2) == len(t1) == 2 and all(c.lang == "vi" for c in t2)
    assert [(c.start_frame, c.duration_frames) for c in t2] == [
        (c.start_frame, c.duration_frames) for c in t1
    ]

    # Full timeline_patch contract still preserves dry_run/base_revision.
    patch_dry = timeline_patch_impl(s, trust, PatchIn(
        project_id=pid, base_revision=after_tr.revision,
        ops=[{"op": "add_marker", "frame": 3, "label": "p06"}],
        dry_run=True,
    ))
    assert patch_dry["ok"] and patch_dry["data"]["dry_run"] is True
    assert load_project(s, pid).revision == after_tr.revision

"""Phase P07 tests: Podcast-to-Shorts, smooth reframe, variants and resumable jobs."""
from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path

from vidcraft.app import podcast_shorts as ps
from vidcraft.app.assets import ingest_local
from vidcraft.app.projects import create_project
from vidcraft.app.transactions import commit_ops
from vidcraft.codevideo.trust import TrustStore
from vidcraft.media import detect as DET
from vidcraft.media import probe as _probe
from vidcraft.media import transcripts as TR
from vidcraft.settings import Settings
from vidcraft.storage.jobs import wait_job
from vidcraft.storage.store import assets_manifest_path, load_project, timeline_path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.fixtures.creator_fixtures import generate_test_video  # noqa: E402


def _settings(tmp_path: Path) -> Settings:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))


def _wait_terminal(s: Settings, pid: str, job_id: str, timeout: float = 90.0) -> dict:
    deadline = time.monotonic() + timeout
    job = wait_job(s, pid, job_id, wait_ms=1000)
    while job.get("status") in ("queued", "running") and time.monotonic() < deadline:
        job = wait_job(s, pid, job_id, wait_ms=1000)
    return job


# ---------------------------------------------------------------------------
# Sentence boundaries, topics, scoring, duplicate suppression
# ---------------------------------------------------------------------------


def test_p07_sentence_boundary_clamping_and_complete_sentences() -> None:
    cues = [
        {"start_ms": 0, "end_ms": 5000, "text": "First sentence starts here.", "lang": "en"},
        {"start_ms": 5000, "end_ms": 10000, "text": "Second sentence continues the topic.", "lang": "en"},
        {"start_ms": 10000, "end_ms": 15000, "text": "Why do creators quit early?", "lang": "en"},
        {"start_ms": 15000, "end_ms": 20000, "text": "Consistency wins every single time.", "lang": "en"},
    ]
    sentences = ps.extract_sentences(cues)
    assert len(sentences) == 4
    # Mid-sentence start/end snap outward to complete sentence boundaries.
    snapped = ps.snap_to_sentence_boundary(sentences, 12000, 18000)
    assert snapped["start_ms"] == 10000.0 and snapped["end_ms"] == 20000.0
    assert snapped["sentence_bounded"] is True
    assert snapped["text"] == (
        "Why do creators quit early? Consistency wins every single time."
    )
    # Maximum duration clamps by dropping whole trailing sentences only.
    clamped = ps.snap_to_sentence_boundary(sentences, 12000, 18000,
                                            max_duration_ms=7000)
    assert clamped["end_ms"] - clamped["start_ms"] <= 7000
    assert clamped["start_ms"] == 10000.0 and clamped["end_ms"] == 15000.0
    # Out-of-range request clamps to first/last sentence without inventing text.
    wide = ps.snap_to_sentence_boundary(sentences, -500, 99999)
    assert wide["start_ms"] == 0.0 and wide["end_ms"] == 20000.0
    # Multi-sentence cue splits into timed sentence units on punctuation.
    split = ps.extract_sentences([
        {"start_ms": 0, "end_ms": 4000, "text": "One. Two! Three?", "lang": "en"},
    ])
    assert [s["text"] for s in split] == ["One.", "Two!", "Three?"]
    assert split[0]["start_ms"] == 0 and split[-1]["end_ms"] == 4000


def test_p07_candidate_scoring_explanations_dedup_and_no_viral_claims() -> None:
    cues = [
        {"start_ms": 0, "end_ms": 10000,
         "text": "How do you build a daily podcast habit fast?", "lang": "en"},
        {"start_ms": 10000, "end_ms": 20000,
         "text": "Record one short episode every single morning before coffee.", "lang": "en"},
        {"start_ms": 20000, "end_ms": 30000,
         "text": "How do you build a daily podcast habit fast?", "lang": "en"},
        {"start_ms": 30000, "end_ms": 40000,
         "text": "Why do most creators quit after week two?", "lang": "en"},
        {"start_ms": 40000, "end_ms": 50000,
         "text": "Review your hook every day and keep improving the cut.", "lang": "en"},
    ]
    plan = ps.extract_short_candidates(
        cues, max_candidates=5, target_duration_ms=20000,
        min_duration_ms=5000, max_duration_ms=60000, overlap_ratio=0.2,
    )
    assert plan["candidates"]
    for cand in plan["candidates"]:
        assert 0.0 <= cand["score"] <= 1.0
        assert cand["score_kind"] == "structural_hook_signal"
        assert cand["viral_guarantee"] is False
        assert cand["reason"] and "viral" not in cand["reason"].lower()
        assert "guarantee" not in cand["reason"].lower()
        assert cand["signals"]["duration_fit"] >= 0
        hook = cand["hook"]
        assert hook["text"] and hook["style"] in {
            "question", "number", "direct_address", "opener_phrase", "statement",
        }
        assert hook["start_ms"] == cand["start_ms"]
        assert cand["requires_review"] is True
        assert cand["sentence_indices"][0] == cand["start_sentence"]
    # No two selected candidates overlap beyond the configured ratio.
    for a, b in zip(plan["candidates"], plan["candidates"][1:]):
        overlap = max(0.0, min(a["end_ms"], b["end_ms"]) - max(a["start_ms"], b["start_ms"]))
        assert overlap / max(1.0, min(a["duration_ms"], b["duration_ms"])) <= 0.2 + 1e-9
    # The repeated question is suppressed as duplicate/overlap, with reason.
    assert plan["suppressed"], plan
    assert all(item.get("suppressed_reason") for item in plan["suppressed"])
    assert any(
        "duplicate" in item["suppressed_reason"] or "overlap" in item["suppressed_reason"]
        for item in plan["suppressed"]
    )
    top = plan["candidates"][0]
    assert top["hook"]["is_question"] or top["hook"]["has_number"] or top["hook"]["opener"]


# ---------------------------------------------------------------------------
# Reframe: smoothing, active speaker, lost subject, scene change, split, manual
# ---------------------------------------------------------------------------


def test_p07_reframe_smoothing_bounds_and_editability() -> None:
    track = {
        "id": "trk_0",
        "boxes": [
            {"t": 0.0, "box": [0.30, 0.20, 0.20, 0.40], "conf": 0.9},
            {"t": 0.5, "box": [0.36, 0.20, 0.20, 0.40], "conf": 0.9},
            {"t": 1.0, "box": [0.28, 0.20, 0.20, 0.40], "conf": 0.9},
            {"t": 1.5, "box": [0.36, 0.20, 0.20, 0.40], "conf": 0.9},
            {"t": 2.0, "box": [0.30, 0.20, 0.20, 0.40], "conf": 0.9},
        ],
    }
    raw = ps.generate_reframe_keyframes(
        clip_id="v1", duration_frames=60, canvas_width=1080, canvas_height=1920,
        source_width=1920, source_height=1080, tracks=[track], smoothing_window=1,
    )
    smooth = ps.generate_reframe_keyframes(
        clip_id="v1", duration_frames=60, canvas_width=1080, canvas_height=1920,
        source_width=1920, source_height=1080, tracks=[track], smoothing_window=3,
    )
    assert raw["strategy"] == "yolo_tracks"
    assert smooth["strategy"] == "yolo_tracks"
    assert smooth["ops"] and all(op["op"] == "motion_add" for op in smooth["ops"])
    assert {op["property"] for op in smooth["ops"]} == {"x", "y"}
    xk = smooth["x_keys"]
    assert xk[0]["frame"] == 0 and xk[-1]["frame"] == 59
    assert len({k["frame"] for k in xk}) == len(xk)
    assert all(k["interp"] == "smooth" for k in xk + smooth["y_keys"])

    def _roughness(keys: list[dict]) -> float:
        vals = [float(k["value"]) for k in keys]
        return sum(abs(b - a) for a, b in zip(vals, vals[1:]))

    assert _roughness(xk) <= _roughness(raw["x_keys"]) + 1e-6
    pan_x = smooth["crop_geometry"]["pan_x"] / 2.0
    assert all(abs(float(k["value"])) <= pan_x + 1e-3 for k in xk)


def test_p07_reframe_active_speaker_lost_scene_split_manual_and_fallbacks() -> None:
    tracks = [
        {"id": "a", "boxes": [{"t": t, "box": [0.05, 0.2, 0.2, 0.4], "conf": 0.9}
                              for t in (0.0, 0.5, 1.0, 1.5, 2.0)]},
        {"id": "b", "boxes": [{"t": t, "box": [0.75, 0.2, 0.2, 0.4], "conf": 0.9}
                              for t in (0.0, 0.5, 1.0, 1.5, 2.0)]},
    ]
    # Active-speaker preference follows speaker switches.
    active = ps.generate_reframe_keyframes(
        clip_id="v", duration_frames=60, canvas_width=1080, canvas_height=1920,
        source_width=1920, source_height=1080, tracks=tracks,
        speaker_activity=[
            {"start_sec": 0.0, "end_sec": 1.0, "track_id": "a"},
            {"start_sec": 1.0, "end_sec": 3.0, "track_id": "b"},
        ],
        smoothing_window=1,
    )
    assert active["strategy"] == "active_speaker"
    xvals = [float(k["value"]) for k in active["x_keys"]]
    assert xvals[0] < 0 and xvals[-1] > 0

    # Split-screen fallback when two speakers are simultaneously visible far apart.
    split = ps.generate_reframe_keyframes(
        clip_id="v", duration_frames=60, canvas_width=1080, canvas_height=1920,
        source_width=1920, source_height=1080, tracks=tracks, smoothing_window=1,
    )
    assert split["strategy"] == "split_screen" and split["mode"] == "split_screen"
    assert split["split_screen"]["enabled"] is True
    regions = split["split_screen"]["regions"]
    assert len(regions) == 2
    left = next(r for r in regions if r["side"] == "left")
    right = next(r for r in regions if r["side"] == "right")
    assert left["mean_cx"] < right["mean_cx"]

    # Lost-subject hold then smooth decay toward center (never a snap jump).
    lost = ps.generate_reframe_keyframes(
        clip_id="v", duration_frames=120, canvas_width=1080, canvas_height=1920,
        source_width=1920, source_height=1080,
        tracks=[{"id": "solo", "boxes": [{"t": 0.0, "box": [0.05, 0.2, 0.2, 0.4], "conf": 0.9}]}],
        lost_subject_hold_frames=6, lost_subject_frames=30, smoothing_window=1,
    )
    assert lost["lost_subject"]["lost_samples"] > 0
    assert lost["lost_subject"]["method"] == "hold_then_decay_to_center"
    lx = [float(k["value"]) for k in lost["x_keys"]]
    assert abs(lx[-1]) < abs(lx[0])
    assert abs(lx[-1]) <= 1e-6  # decayed to center after loss window

    # Scene-change reset picks new framing without stale smoothing bleed.
    scene = ps.generate_reframe_keyframes(
        clip_id="v", duration_frames=120, canvas_width=1080, canvas_height=1920,
        source_width=1920, source_height=1080,
        tracks=[{"id": "cam", "boxes": [
            {"t": 0.0, "box": [0.05, 0.2, 0.2, 0.4], "conf": 0.9},
            {"t": 1.0, "box": [0.05, 0.2, 0.2, 0.4], "conf": 0.9},
            {"t": 2.5, "box": [0.75, 0.2, 0.2, 0.4], "conf": 0.9},
            {"t": 3.5, "box": [0.75, 0.2, 0.2, 0.4], "conf": 0.9},
        ]}],
        scene_cuts_sec=[2.0], smoothing_window=1,
    )
    assert 2.0 in scene["scene_changes"]
    sx = [float(k["value"]) for k in scene["x_keys"]]
    assert sx[0] < 0 and sx[-1] > 0

    # Manual framing override replaces auto keyframes as-is.
    manual = ps.generate_reframe_keyframes(
        clip_id="v", duration_frames=60,
        manual_override={
            "x_keys": [{"frame": 0, "value": 10}, {"frame": 59, "value": 50}],
            "y_keys": [{"frame": 0, "value": -5}, {"frame": 59, "value": -25}],
        },
    )
    assert manual["strategy"] == "manual_override"
    assert manual["manual_override_applied"] is True
    assert [k["value"] for k in manual["x_keys"]] == [10.0, 50.0]
    assert [k["value"] for k in manual["y_keys"]] == [-5.0, -25.0]

    # Classical camera fallback when YOLO is absent.
    classical = ps.generate_reframe_keyframes(
        clip_id="v", duration_frames=60, canvas_width=1080, canvas_height=1920,
        source_width=1920, source_height=1080,
        classical_tracking={
            "x_keys": [{"frame": 0, "value": -20}, {"frame": 59, "value": 20}],
            "y_keys": [{"frame": 0, "value": 0}, {"frame": 59, "value": 0}],
        },
    )
    assert classical["strategy"] == "classical_tracking"
    assert [k["value"] for k in classical["x_keys"]] == [-20.0, 20.0]

    # Center-weighted fallback when no tracking exists at all.
    center = ps.generate_reframe_keyframes(
        clip_id="v", duration_frames=60, canvas_width=1080, canvas_height=1920,
        source_width=1920, source_height=1080,
    )
    assert center["strategy"] == "center_weighted_fallback"
    assert center["ops"] and all(
        float(k["value"]) == 0.0 for k in center["x_keys"] + center["y_keys"]
    )


def test_p07_detect_reframe_windows_hardening() -> None:
    track = {
        "boxes": [
            {"t": 0.0, "box": [0.2, 0.2, 0.2, 0.4], "conf": 0.9},
            {"t": 0.5, "box": [float("nan"), 0.2, 0.2, 0.4], "conf": 0.8},
            {"t": 1.0, "box": [0.3, 0.2, 0.2, 0.4], "conf": 0.9},
            {"t": 1.5, "box": [0.2, 0.2, 0.2, 0.4], "conf": 0.9},
            {"t": 2.0, "box": [2.0, -1.0, 0.2, 0.4], "conf": 0.9},
        ],
    }
    wins = DET.reframe_windows(track, aspect=9.0 / 16.0, margin=0.15)
    assert len(wins) == 4  # malformed NaN box skipped, out-of-range box clamped
    for win in wins:
        assert 0.0 <= win["x"] <= 1.0 - win["w"] + 1e-9
        assert 0.0 <= win["y"] <= 1.0 - win["h"] + 1e-9
        assert abs(win["w"] / win["h"] - 9.0 / 16.0) < 0.02
    jitter = {
        "boxes": [
            {"t": 0.0, "box": [0.20, 0.2, 0.2, 0.4]},
            {"t": 0.5, "box": [0.30, 0.2, 0.2, 0.4]},
            {"t": 1.0, "box": [0.20, 0.2, 0.2, 0.4]},
        ],
    }
    raw = DET.reframe_windows(jitter)
    smoothed = DET.reframe_windows(jitter, smooth=True, window=3)
    assert len(raw) == len(smoothed) == 3
    assert max(w["x"] for w in smoothed) - min(w["x"] for w in smoothed) <= (
        max(w["x"] for w in raw) - min(w["x"] for w in raw) + 1e-9
    )


# ---------------------------------------------------------------------------
# Resumable batch job state + atomic artifacts
# ---------------------------------------------------------------------------


def test_p07_resumable_batch_job_state_no_partial_done(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    base_video = generate_test_video(
        s, tmp_path / "one_sec.mp4", width=160, height=120,
        duration_sec=1.0, tone_hz=None,
    )
    original = create_project(s, "ResumeHost", "square_social")
    oid = original.project_id
    variant_ids: list[str] = []
    for i in (1, 2):
        child = create_project(s, f"Resume Short {i}", "square_social")
        aid = ingest_local(s, child.project_id, base_video, mode="link")["asset_id"]
        res = commit_ops(s, child.project_id, [{
            "op": "insert_clip", "track_id": "V1", "asset_id": aid,
            "clip_id": f"v{i}", "duration_frames": 30, "src_in": 0,
        }], request_id=f"setup-{i}")
        assert res["ok"]
        variant_ids.append(child.project_id)
    state = ps.create_batch_state(
        s, oid,
        [{"project_id": variant_ids[0], "name": "short1"},
         {"project_id": variant_ids[1], "name": "short2"}],
        batch_id="resume_batch",
    )
    assert len(state["items"]) == 2
    assert len(ps.next_pending_items(state, "preview")) == 2

    calls: list[Path] = []
    fail_second = {"flag": True}

    def fake_preview(project, assets, out_path: Path, stage: str) -> None:
        calls.append(out_path)
        if len(calls) == 2 and fail_second["flag"]:
            # Simulate a mid-item failure after a partial temp was created.
            out_path.write_bytes(b"partial-not-a-video")
            raise RuntimeError("synthetic frame failure")
        shutil.copyfile(base_video, out_path)

    started = ps.start_short_batch(
        s, oid, "resume_batch", stage="preview", render_fn=fake_preview,
    )
    assert started["ok"]
    job1 = _wait_terminal(s, oid, started["data"]["job"]["job_id"])
    assert job1["status"] == "failed"
    mid_state = ps.load_batch_state(s, oid, "resume_batch")
    assert mid_state["items"][0]["preview_status"] == "completed"
    assert Path(mid_state["items"][0]["preview_path"]).is_file()
    assert mid_state["items"][1]["preview_status"] == "failed"
    assert mid_state["items"][1]["preview_path"] == ""
    assert mid_state["items"][1]["error"] is not None
    assert len(ps.next_pending_items(mid_state, "preview")) == 1
    # No partial files remain presented as done or left behind.
    for vid in variant_ids:
        renders = s.project_dir(vid) / "renders"
        assert not list(renders.glob("*.part.mp4"))

    fail_second["flag"] = False
    calls_before_resume = len(calls)
    resumed = ps.resume_short_batch(
        s, oid, "resume_batch", stage="preview", render_fn=fake_preview,
    )
    assert resumed["ok"]
    job2 = _wait_terminal(s, oid, resumed["data"]["job"]["job_id"])
    assert job2["status"] == "completed", job2
    # Completed item 1 was skipped; only item 2 rendered on resume.
    assert len(calls) - calls_before_resume == 1
    final_state = ps.load_batch_state(s, oid, "resume_batch")
    assert final_state["status"] == "completed"
    for item in final_state["items"]:
        assert item["preview_status"] == "completed"
        assert Path(item["preview_path"]).is_file()
        info = _probe.probe(s, Path(item["preview_path"]))
        assert info["has_video"] and float(info["duration"]) > 0


# ---------------------------------------------------------------------------
# Integration + flagship workflow E2E
# ---------------------------------------------------------------------------


def test_p07_synthetic_multiscene_multisubject_variants_and_batch_export(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    trust = TrustStore(tmp_path / "trust.json")
    source_video = generate_test_video(
        s, tmp_path / "podcast_6s.mp4", width=640, height=360,
        duration_sec=6.0, tone_hz=440,
    )
    original = create_project(s, "Podcast Source", "youtube_landscape")
    oid = original.project_id
    aid = ingest_local(s, oid, source_video)["asset_id"]
    setup = commit_ops(s, oid, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": aid,
         "clip_id": "orig_v1", "duration_frames": 180, "src_in": 0},
        {"op": "insert_clip", "track_id": "A1", "asset_id": aid,
         "clip_id": "orig_a1", "duration_frames": 180, "src_in": 0},
        {"op": "add_text", "track_id": "T1", "clip_id": "orig_cap",
         "text": "Bản gốc", "start_frame": 0, "duration_frames": 60, "lang": "vi"},
    ], request_id="orig-setup")
    assert setup["ok"]
    cues = [
        {"start_ms": 0, "end_ms": 1500,
         "text": "Bí quyết xây dựng thói quen mỗi ngày là gì?", "lang": "vi"},
        {"start_ms": 1500, "end_ms": 3000,
         "text": "Hãy ghi lại một tập ngắn mỗi buổi sáng.", "lang": "vi"},
        {"start_ms": 3000, "end_ms": 4500,
         "text": "Tại sao khán giả rời đi sau vài giây đầu?", "lang": "vi"},
        {"start_ms": 4500, "end_ms": 6000,
         "text": "Hãy xem lại phần mở đầu và cải thiện mỗi ngày.", "lang": "vi"},
    ]
    TR.attach_transcript(s, oid, aid, lang="vi", cues=cues)
    plan = ps.extract_short_candidates(
        cues, max_candidates=3, target_duration_ms=3000,
        min_duration_ms=1200, max_duration_ms=3500, pause_ms=400,
    )
    assert len(plan["candidates"]) >= 2, plan
    original_before = load_project(s, oid)
    timeline_before = timeline_path(s, oid).read_bytes()
    assets_before = assets_manifest_path(s, oid).read_bytes()

    reframe_opts = {
        "tracks": [
            {"id": "spk_a", "boxes": [
                {"t": 0.0, "box": [0.05, 0.2, 0.2, 0.4], "conf": 0.9},
                {"t": 1.0, "box": [0.08, 0.2, 0.2, 0.4], "conf": 0.9},
                {"t": 2.0, "box": [0.06, 0.2, 0.2, 0.4], "conf": 0.9},
                {"t": 3.0, "box": [0.08, 0.2, 0.2, 0.4], "conf": 0.9},
            ]},
            {"id": "spk_b", "boxes": [
                {"t": 0.0, "box": [0.75, 0.2, 0.2, 0.4], "conf": 0.9},
                {"t": 1.0, "box": [0.78, 0.2, 0.2, 0.4], "conf": 0.9},
                {"t": 2.0, "box": [0.76, 0.2, 0.2, 0.4], "conf": 0.9},
                {"t": 3.0, "box": [0.78, 0.2, 0.2, 0.4], "conf": 0.9},
            ]},
        ],
        "speaker_activity": [
            {"start_sec": 0.0, "end_sec": 1.0, "track_id": "spk_a"},
            {"start_sec": 1.0, "end_sec": 3.5, "track_id": "spk_b"},
        ],
        "scene_cuts_sec": [1.5],
        "smoothing_window": 3,
    }
    translations = {
        "en": [
            "What is the secret to building a daily habit?",
            "Record one short episode every morning.",
            "Why do viewers leave in the first few seconds?",
            "Review your opening and improve every day.",
        ],
    }
    created = ps.create_short_variants(
        s, oid, plan["candidates"][:2], transcript_cues=cues,
        asset_id=aid, translations=translations, reframe_options=reframe_opts,
    )
    assert created["count"] >= 2
    assert created["original_modified"] is False
    # Original project untouched: revision, timeline and assets manifest bytes.
    after_create = load_project(s, oid)
    assert after_create.revision == original_before.revision
    assert timeline_path(s, oid).read_bytes() == timeline_before
    assert assets_manifest_path(s, oid).read_bytes() == assets_before

    variant_projects = []
    for variant in created["variants"]:
        child = load_project(s, variant["project_id"])
        variant_projects.append(child)
        assert child.profile_id == "short_vertical"
        assert (child.canvas.width, child.canvas.height) == (1080, 1920)
        v1_clips = child.track("V1").clips
        assert len(v1_clips) == 1 and v1_clips[0].duration_frames > 0
        motion = v1_clips[0].motion
        assert "x" in motion and "y" in motion
        assert len(motion["x"]) >= 2 and len(motion["y"]) >= 2
        assert [k["frame"] for k in motion["x"]] == sorted(
            {k["frame"] for k in motion["x"]}
        )
        assert all(k["interp"] == "smooth" for k in motion["x"] + motion["y"])
        assert -8192 <= min(k["value"] for k in motion["x"]) <= 8192
        text_tracks = [t for t in child.tracks if t.type == "text"]
        caption_clips = [c for t in text_tracks for c in t.clips if c.text]
        assert caption_clips
        langs = {c.lang for c in caption_clips}
        assert "vi" in langs and "en" in langs
        assert any(any(ord(ch) > 127 for ch in c.text) for c in caption_clips)
        assert len(child.track("A1").clips) == 1

    # Batch export orchestration with ffprobe verification.
    batch = ps.create_batch_state(s, oid, created["variants"], batch_id="e2e_batch")
    assert len(batch["items"]) == 2
    started = ps.start_short_batch(
        s, oid, "e2e_batch", stage="export", crf=32, preset="ultrafast",
    )
    assert started["ok"]
    job = _wait_terminal(s, oid, started["data"]["job"]["job_id"], timeout=120.0)
    assert job["status"] == "completed", job
    state = ps.load_batch_state(s, oid, "e2e_batch")
    assert state["status"] == "completed"
    for item in state["items"]:
        out = Path(item["export_path"])
        assert item["export_status"] == "completed" and out.is_file()
        probed = _probe.probe(s, out)
        assert probed["has_video"] and probed["has_audio"]
        assert int(probed["width"]) == 1080 and int(probed["height"]) == 1920
        assert float(probed["duration"]) > 0.5
    # Original project remains untouched after batch export metadata job.
    after_export = load_project(s, oid)
    assert after_export.revision == original_before.revision
    assert timeline_path(s, oid).read_bytes() == timeline_before
    assert assets_manifest_path(s, oid).read_bytes() == assets_before
    _ = trust

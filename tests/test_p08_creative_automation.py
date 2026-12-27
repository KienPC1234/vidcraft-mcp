"""Phase P08: Creative Automation (Flagship Workflows B and C)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import numpy as np  # noqa: E402
import pytest  # noqa: E402
import soundfile as sf  # noqa: E402
from PIL import Image  # noqa: E402
from pydantic import TypeAdapter  # noqa: E402

from tests.fixtures.creator_fixtures import (  # noqa: E402
    generate_audio_tone,
    generate_audio_with_silence,
    generate_test_video,
)
from vidcraft.app import creative_auto as ca  # noqa: E402
from vidcraft.app.assets import asset_paths, get_assets_manifest, ingest_local, save_assets_manifest  # noqa: E402
from vidcraft.app.projects import create_project  # noqa: E402
from vidcraft.codevideo.trust import TrustStore  # noqa: E402
from vidcraft.domain.errors import DomainError  # noqa: E402
from vidcraft.domain.operations import Op  # noqa: E402
from vidcraft.mcp.contracts import DirectorIn, PatchIn  # noqa: E402
from vidcraft.mcp.tools.director import director_impl  # noqa: E402
from vidcraft.mcp.tools.render import qa_inspect_impl  # noqa: E402
from vidcraft.mcp.tools import render as render_tool  # noqa: E402
from vidcraft.mcp.tools import timeline as timeline_tool  # noqa: E402
from vidcraft.render import scan  # noqa: E402
from vidcraft.settings import Settings  # noqa: E402
from vidcraft.storage.store import load_project, save_revision  # noqa: E402
from vidcraft.timeline.transaction import apply_ops  # noqa: E402


def _settings(tmp_path: Path) -> Settings:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))


def _click_wav(path: Path, *, bpm: float = 120.0, seconds: float = 2.2, sr: int = 48000) -> Path:
    period = 60.0 / bpm
    n = int(seconds * sr)
    x = np.zeros(n, dtype=np.float32)
    burst = (np.sin(2 * np.pi * 1000.0 * np.arange(480) / sr)
             * np.exp(-np.arange(480) / 90.0)).astype(np.float32)
    t = 0.0
    while t < seconds - 0.05:
        i = int(t * sr)
        m = min(480, n - i)
        x[i:i + m] = np.maximum(x[i:i + m], burst[:m])
        t += period
    stereo = np.stack([x, x], axis=1)
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), stereo, sr, subtype="PCM_16")
    return path


def _wait_job(settings: Settings, project_id: str, initial_res: dict) -> dict:
    assert initial_res.get("ok"), initial_res
    data = initial_res.get("data") or {}
    if data.get("cache_hit") and "job_id" not in data and "job" not in data:
        return initial_res
    job_id = data.get("job_id") or (data.get("job") or {}).get("job_id")
    assert job_id, initial_res
    while True:
        res = timeline_tool.job_get_impl(settings, project_id, str(job_id), wait_ms=15000)
        assert res.get("ok"), res
        job = (res.get("data") or {}).get("job") or {}
        if job.get("status") in ("completed", "done"):
            return res
        assert job.get("status") not in ("failed", "cancelled"), job


def _ffprobe(settings: Settings, path: Path) -> dict:
    proc = subprocess.run(
        [settings.ffprobe_bin, "-v", "error",
         "-show_entries", "format=duration:stream=codec_type,codec_name,width,height,nb_frames",
         "-of", "json", str(path)],
        capture_output=True, text=True, timeout=30, shell=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _patch(settings: Settings, trust: TrustStore, pid: str, base_rev: int,
           ops: list[dict], req: str) -> dict:
    dry = timeline_tool.timeline_patch_impl(
        settings, trust,
        PatchIn(project_id=pid, base_revision=base_rev, ops=ops,
                request_id=req, dry_run=True),
    )
    assert dry["ok"], dry
    res = timeline_tool.timeline_patch_impl(
        settings, trust,
        PatchIn(project_id=pid, base_revision=base_rev, ops=ops,
                request_id=req, dry_run=False),
    )
    assert res["ok"], res
    return res


# ---------------------------------------------------------------------------
# Unit tests: beat snapping, ducking, approval gate, presets, timing
# ---------------------------------------------------------------------------


def test_p08_beat_alignment_snaps_to_integer_frames(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    click = _click_wav(tmp_path / "clicks.wav", bpm=120.0, seconds=2.2)
    beats = scan.scan_media(s, click, ["beats"])["findings"]["beats"]
    assert 112 <= float(beats["bpm"]) <= 126
    frames = ca.beat_frames(beats, 30, 1)
    assert frames and all(isinstance(f, int) for f in frames)
    scanned_snap = ca.snap_frame_to_beat(29, beats, 30, 1, mode="nearest")
    assert scanned_snap["frame"] in frames
    assert abs(scanned_snap["frame"] - 30) <= 3
    assert isinstance(scanned_snap["frame"], int)

    exact_beats = {"bpm": 120.0, "beats": [{"t": 0.0}, {"t": 0.5}, {"t": 1.0}]}
    snap = ca.snap_frame_to_beat(14, exact_beats, 30, 1, mode="nearest")
    assert snap["frame"] == 15 and snap["snapped"] is True and snap["shift_frames"] == 1
    # rational 30000/1001: 1.0s -> frame 30 (one boundary rounding)
    assert ca.beat_frames({"beats": [{"t": 1.0}]}, 30000, 1001) == [30]
    before = ca.snap_frame_to_beat(29, {"beats": [{"t": 0.5}, {"t": 1.0}]}, 30, 1,
                                   mode="before")
    assert before["frame"] == 15
    after = ca.snap_frame_to_beat(16, {"beats": [{"t": 0.5}, {"t": 1.0}]}, 30, 1,
                                  mode="after")
    assert after["frame"] == 30
    limited = ca.snap_frame_to_beat(10, {"beats": [{"t": 1.0}]}, 30, 1,
                                    max_shift_frames=3)
    assert limited["frame"] == 10 and limited["snapped"] is False

    aligned = ca.align_cuts_to_beats([0, 14, 31], exact_beats, 30, 1)
    assert aligned["cuts"][0] == 0
    assert aligned["cuts"] == sorted(aligned["cuts"])
    assert all(isinstance(c, int) for c in aligned["cuts"])
    assert aligned["details"][1]["shift_frames"] == aligned["cuts"][1] - 14
    # dense beat grid never collapses shots to zero/negative length
    dense = ca.align_cuts_to_beats([0, 1, 2], {"beats": [{"t": 0.0}, {"t": 0.0}]}, 30, 1,
                                   max_shift_frames=0, min_gap_frames=2)
    assert dense["cuts"] == [0, 2, 4]
    shots = ca.plan_beat_sync_shots(90, exact_beats, 30, 1, max_shot_frames=30)
    assert shots["boundaries"][0] == 0 and shots["boundaries"][-1] == 90
    assert all(s["duration_frames"] > 0 for s in shots["shots"])


def test_p08_ducking_envelope_generation_and_speech_ranges(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    plan = ca.compile_ducking_plan(
        voice_track="A1", music_tracks=["A2", "A3"],
        speech_ranges_sec=[(0.5, 1.5)], total_frames=90,
        fps_num=30, fps_den=1, attack_ms=100.0, release_ms=100.0,
    )
    op = plan["op"]
    assert op["op"] == "set_ducking"
    assert op["voice_track"] == "A1" and op["music_tracks"] == ["A2", "A3"]
    assert op["threshold_db"] == -20.0 and op["ratio"] == 8.0
    env = plan["envelope"]
    assert env["envelope"][0]["gain_db"] == 0.0
    assert ca.gain_at_frame(env, 0) == 0.0
    # speech starts at frame 15; after 3 attack frames gain holds at -12 dB
    assert ca.gain_at_frame(env, 12) == 0.0
    assert -12.0 <= ca.gain_at_frame(env, 20) <= -9.0
    assert ca.gain_at_frame(env, 30) == -12.0
    assert ca.gain_at_frame(env, 44) == -12.0
    # release ramps back to 0 dB after speech ends at frame 45
    assert -12.0 <= ca.gain_at_frame(env, 45) < 0.0
    assert ca.gain_at_frame(env, 60) == 0.0
    assert ca.gain_at_frame(env, 89) == 0.0

    transcript = {
        "cues": [
            {"start_ms": 0, "end_ms": 800, "text": "one"},
            {"start_ms": 700, "end_ms": 1600, "text": "two"},
            {"start_ms": 1800, "end_ms": 3000, "text": "three"},
        ]
    }
    ranges = ca.speech_ranges_from_transcript(transcript)
    assert ranges == [(0.0, 1.6), (1.8, 3.0)]

    wav = generate_audio_with_silence(tmp_path / "speech_gaps.wav")
    audio_ranges = ca.speech_ranges_from_audio(s, wav, min_silence_sec=0.25)
    assert len(audio_ranges) == 2
    assert audio_ranges[0][0] <= 0.05 and 0.7 <= audio_ranges[0][1] <= 0.9
    assert 1.7 <= audio_ranges[1][0] <= 1.9 and audio_ranges[1][1] >= 2.9


def test_p08_motion_presets_offline_deterministic_and_preserve_timing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = _settings(tmp_path)
    logo_path = tmp_path / "logo.png"
    Image.new("RGBA", (64, 64), (255, 80, 40, 255)).save(logo_path)
    p = create_project(s, "p08-presets", "youtube_landscape")
    p.canvas.width, p.canvas.height = 320, 180
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    pid = p.project_id
    img_a = tmp_path / "a.png"
    img_b = tmp_path / "b.png"
    Image.new("RGB", (320, 180), (40, 90, 140)).save(img_a)
    Image.new("RGB", (320, 180), (140, 90, 40)).save(img_b)
    aid_a = ingest_local(s, pid, img_a)["asset_id"]
    aid_b = ingest_local(s, pid, img_b)["asset_id"]
    logo_aid = ingest_local(s, pid, logo_path)["asset_id"]
    trust = TrustStore(tmp_path / "trust.json")
    _patch(s, trust, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "clip_id": "v1", "asset_id": aid_a,
         "at_frame": 0, "duration_frames": 20},
        {"op": "insert_clip", "track_id": "V1", "clip_id": "v2", "asset_id": aid_b,
         "at_frame": 20, "duration_frames": 20},
    ], "base-timing")
    base = load_project(s, pid)
    before_v1 = [(c.id, c.start_frame, c.duration_frames) for c in base.track("V1").clips]
    adapter = TypeAdapter(list[Op])

    # No Chromium available: all preset rendering must still work offline.
    monkeypatch.setattr("vidcraft.codevideo.runtime.probe_render",
                        lambda: {"configured": False, "reason": "forced-offline-test"})
    for preset in ca.MOTION_PRESETS:
        params = {
            "start_frame": 5, "duration_frames": 12, "title": "Hello",
            "subtitle": "World", "label": "Brand", "text": "Hello World",
            "values": [2.0, 5.0, 3.0, 7.0], "progress": 0.6,
            "lang": "vi",
        }
        if preset == "logo_animation":
            params["logo_asset_id"] = logo_aid
        comp = ca.compile_motion_preset(preset, params, project=base)
        assert comp["editable"] is True
        assert comp["offline_fallback"]["requires_chromium"] is False
        assert comp["vcm_enhancement"]["optional"] is True
        assert comp["components"] and comp["ops"]
        adapter.validate_python(comp["ops"])
        # Every generated op compiles into standard editable clips and does
        # not shift existing V1 clips.
        nxt, _impact = apply_ops(base, adapter.validate_python(comp["ops"]))
        after_v1 = [(c.id, c.start_frame, c.duration_frames) for c in nxt.track("V1").clips]
        assert after_v1 == before_v1
        for op in comp["ops"]:
            if op["op"] == "insert_clip":
                assert op.get("at_frame") is not None
            if op["op"] == "add_text":
                assert op.get("start_frame") is not None
            assert op["op"] not in ("ripple_delete", "remove_silence", "move_clip")

        img1 = ca.render_preset_frame(preset, 6, width=320, height=180,
                                      duration_frames=12, params=params)
        img2 = ca.render_preset_frame(preset, 6, width=320, height=180,
                                      duration_frames=12, params=params)
        assert img1.size == (320, 180)
        assert img1.tobytes() == img2.tobytes()  # deterministic PNG pixels
        assert img1.tobytes() != Image.new("RGBA", (320, 180), (0, 0, 0, 0)).tobytes()

        out = tmp_path / f"preset_{preset}.mp4"
        res = ca.render_preset_offline(
            s, preset, out, width=160, height=90, fps_num=30, fps_den=1,
            duration_frames=4, params=params,
        )
        assert res["render_backend"] == "pillow+ffmpeg"
        assert res["renderer_telemetry"]["requires_chromium"] is False
        assert out.is_file() and out.stat().st_size > 500
        info = _ffprobe(s, out)
        v = next(st for st in info["streams"] if st["codec_type"] == "video")
        assert int(v["width"]) == 160 and int(v["height"]) == 90
        assert v["codec_name"] == "h264"
        assert abs(float(info["format"]["duration"]) - 4 / 30.0) < 0.15

    # logo animation with an ingested logo asset produces an overlay clip
    comp_logo = ca.compile_motion_preset(
        "logo_animation",
        {"start_frame": 2, "duration_frames": 10, "title": "Brand",
         "logo_asset_id": logo_aid},
        project=base,
    )
    assert any(op["op"] == "insert_clip" and op["track_id"] == "O1"
               for op in comp_logo["ops"])
    nxt_logo, _ = apply_ops(base, TypeAdapter(list[Op]).validate_python(comp_logo["ops"]))
    assert nxt_logo.track("O1").clips[0].start_frame == 2
    assert nxt_logo.track("O1").clips[0].duration_frames == 10


def test_p08_external_asset_approval_gate_blocks_downloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = _settings(tmp_path)
    p = create_project(s, "p08-gate", "youtube_landscape")
    pid = p.project_id
    external = {
        "provider": "production_library",
        "provider_asset_id": "clicker",
        "title": "Clicker sound",
        "media_type": "audio",
        "asset_role": "sound_effect",
        "license_status": "ALLOWED",
        "license_id": "CC0-1.0",
        "acquisition_eligible": True,
        "download_options": [],
    }
    local = {"asset_id": "asset_local", "title": "City skyline footage",
             "tags": ["city", "skyline"], "source": "local", "external": False}
    matched = ca.match_broll("city skyline", [external, local])
    assert matched["matches"][0]["asset_id"] == "asset_local"
    ext_only = ca.match_broll("clicker sound", [external])
    ext_match = ext_only["matches"][0]
    assert ext_match["external"] is True
    assert ext_match["requires_approval"] is True
    assert ext_match["eligible_for_timeline"] is False
    approved_view = ca.match_broll(
        "clicker", [external], approved_external_ids={"production_library:clicker"},
    )
    assert approved_view["matches"][0]["eligible_for_timeline"] is True
    assert approved_view["matches"][0]["requires_approval"] is False
    # Approval does NOT download during matching; no service call happened.

    called = {"acquire": 0, "fetch": 0}
    from vidcraft.providers import service as asset_service

    def _boom(*args, **kwargs):
        called["fetch"] += 1
        raise AssertionError("network/fetch must not run before approval")

    monkeypatch.setattr(asset_service, "safe_fetch", _boom)
    with pytest.raises(DomainError) as exc:
        ca.acquire_external_asset(s, pid, external, approved=False)
    assert exc.value.payload["code"] == "POLICY"
    assert called["fetch"] == 0

    denied = {**external, "license_status": "DENIED"}
    with pytest.raises(DomainError) as exc2:
        ca.acquire_external_asset(s, pid, denied, approved=True)
    assert exc2.value.payload["code"] == "POLICY"
    assert called["fetch"] == 0

    review = {**external, "license_status": "REVIEW_REQUIRED"}
    with pytest.raises(DomainError) as exc3:
        ca.acquire_external_asset(s, pid, review, approved=True,
                                  allow_review_required=False)
    assert exc3.value.payload["code"] == "POLICY"
    assert called["fetch"] == 0

    # SFX suggestions: external stays approval-gated; placement refuses it.
    sfx_ext = {**external, "tags": ["click", "ui", "sfx"]}
    sug = ca.suggest_sfx([{"label": "cut", "frame": 10}], [sfx_ext])
    assert sug["events"][0]["suggestions"][0]["requires_approval"] is True
    with pytest.raises(DomainError) as exc4:
        ca.plan_sfx_placement(
            [{"label": "cut", "frame": 10}], [sfx_ext],
            track_id="A2", existing_track_ids=["V1", "A1", "T1"],
            asset_overrides={"0": sfx_ext},
        )
    assert exc4.value.payload["code"] == "POLICY"

    # Local SFX placement uses explicit frame/track (no append/shift).
    local_sfx = {"asset_id": "asset_sfx", "title": "Whoosh transition",
                 "tags": ["whoosh", "transition"], "kind": "audio",
                 "source": "local", "external": False}
    placed = ca.plan_sfx_placement(
        [{"label": "transition", "frame": 29}], [local_sfx],
        track_id="A2", existing_track_ids=["V1", "A1", "T1"],
        beats={"beats": [{"t": 1.0}]}, fps_num=30, fps_den=1,
    )
    assert placed["placed"][0]["asset_id"] == "asset_sfx"
    assert placed["placed"][0]["at_frame"] == 30
    assert placed["ops"][0] == {"op": "add_track", "track_id": "A2", "type": "audio"}
    assert placed["ops"][1]["op"] == "insert_clip"
    assert placed["ops"][1]["at_frame"] == 30
    assert placed["timing_preserved"] is True


# ---------------------------------------------------------------------------
# Flagship E2E tests (real fixtures + ffprobe)
# ---------------------------------------------------------------------------


def test_p08_flagship_workflow_b_raw_footage_to_finished_video(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    trust = TrustStore(tmp_path / "trust.json")
    media = tmp_path / "media"
    clip_a = generate_test_video(s, media / "city_skyline.mp4", source="testsrc2",
                                 width=320, height=180, fps=30, duration_sec=2.0,
                                 tone_hz=440)
    clip_b = generate_test_video(s, media / "mountain_lake.mp4", source="smptebars",
                                 width=320, height=180, fps=30, duration_sec=2.0,
                                 tone_hz=554)
    speech = generate_audio_with_silence(media / "speech_gaps.wav")
    music = _click_wav(media / "music_click.wav", bpm=120.0, seconds=2.0)
    sfx = generate_audio_tone(media / "sfx_whoosh.wav", duration_sec=1.0, freq_hz=880)

    p = create_project(s, "p08-workflow-b", "youtube_landscape")
    p.canvas.width, p.canvas.height = 320, 180
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    pid = p.project_id
    aid_a = ingest_local(s, pid, clip_a)["asset_id"]
    aid_b = ingest_local(s, pid, clip_b)["asset_id"]
    aid_speech = ingest_local(s, pid, speech)["asset_id"]
    aid_music = ingest_local(s, pid, music)["asset_id"]
    aid_sfx = ingest_local(s, pid, sfx)["asset_id"]

    manifest = get_assets_manifest(s, pid)
    manifest[aid_a].update({"title": "City skyline", "tags": ["city", "skyline", "urban"]})
    manifest[aid_b].update({"title": "Mountain lake", "tags": ["mountain", "lake", "nature"]})
    manifest[aid_sfx].update({"title": "Whoosh transition", "tags": ["whoosh", "transition"]})
    save_assets_manifest(s, pid, manifest)

    # 1. B-roll matching from local metadata (offline first).
    matched = ca.match_broll("mountain lake", settings=s, project_id=pid, tags=["nature"])
    assert matched["matches"][0]["asset_id"] == aid_b
    assert matched["external_count"] == 0

    # 2. Beat grid from the music asset + frame-aligned cut.
    music_path = asset_paths(s, pid)[aid_music]
    beats = scan.scan_media(s, Path(music_path), ["beats"])["findings"]["beats"]
    aligned = ca.align_cuts_to_beats([0, 29], beats, 30, 1)
    second_shot_at = int(aligned["cuts"][1])
    assert 27 <= second_shot_at <= 33

    # 3. Timeline base patch (explicit frames).
    _patch(s, trust, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "clip_id": "shot_a", "asset_id": aid_a,
         "at_frame": 0, "duration_frames": second_shot_at},
        {"op": "insert_clip", "track_id": "V1", "clip_id": "shot_b", "asset_id": aid_b,
         "at_frame": second_shot_at, "duration_frames": 60 - second_shot_at},
        {"op": "insert_clip", "track_id": "A1", "clip_id": "voice", "asset_id": aid_speech,
         "at_frame": 0, "duration_frames": 60},
        {"op": "add_track", "track_id": "A2", "type": "audio"},
        {"op": "insert_clip", "track_id": "A2", "clip_id": "music", "asset_id": aid_music,
         "at_frame": 0, "duration_frames": 60},
        {"op": "set_gain", "clip_id": "music", "gain_db": -6.0},
    ], "p08-b-base")
    base_rev = load_project(s, pid).revision

    # 4. Speech-aware ducking via existing set_ducking + envelope.
    speech_path = asset_paths(s, pid)[aid_speech]
    speech_ranges = ca.speech_ranges_from_audio(s, Path(speech_path), min_silence_sec=0.25)
    duck_plan = ca.compile_ducking_plan(
        voice_track="A1", music_tracks=["A2"],
        speech_ranges_sec=speech_ranges, total_frames=60,
        fps_num=30, fps_den=1,
    )
    assert duck_plan["op"]["op"] == "set_ducking"
    assert duck_plan["envelope"]["envelope"]

    # 5. SFX cue placement on a new track (snapped to beat 30).
    sfx_lib = [{
        "asset_id": aid_sfx, "title": "Whoosh transition",
        "tags": ["whoosh", "transition"], "kind": "audio",
        "source": "local", "external": False,
    }]
    sfx_plan = ca.plan_sfx_placement(
        [{"label": "transition", "frame": 29}], sfx_lib,
        track_id="A3", existing_track_ids=["V1", "A1", "A2", "T1"],
        beats=beats, fps_num=30, fps_den=1, duration_frames=10,
    )
    expected_sfx_frame = ca.snap_frame_to_beat(29, beats, 30, 1)["frame"]
    assert sfx_plan["placed"][0]["at_frame"] == expected_sfx_frame
    assert abs(expected_sfx_frame - 30) <= 3
    assert sfx_plan["ops"][0] == {"op": "add_track", "track_id": "A3", "type": "audio"}

    # 6. Editable motion preset compiled together with ducking/SFX.
    preset = ca.compile_motion_preset(
        "lower_third",
        {"start_frame": 4, "duration_frames": 24, "title": "Đà Lạt",
         "subtitle": "City to Mountain", "lang": "vi"},
        project=load_project(s, pid),
    )
    v1_before = [(c.id, c.start_frame, c.duration_frames)
                 for c in load_project(s, pid).track("V1").clips]
    ops = [*duck_plan["ops"], *sfx_plan["ops"], *preset["ops"]]
    _patch(s, trust, pid, base_rev, ops, "p08-b-graphics")
    after = load_project(s, pid)
    v1_after = [(c.id, c.start_frame, c.duration_frames) for c in after.track("V1").clips]
    assert v1_after == v1_before
    text_clip = next(c for t in after.tracks if t.type == "text" for c in t.clips
                     if c.text.startswith("Đà Lạt"))
    assert text_clip.motion and text_clip.start_frame == 4 and text_clip.duration_frames == 24

    # 7. Technical QA + export + ffprobe (finished video).
    qa = qa_inspect_impl(s, trust, type("Q", (), {
        "project_id": pid, "artifact": "", "profile": "final", "revision": None,
        "scopes": False, "strict": False, "allow_fallbacks": [],
        "commercial": None,
    })())
    assert qa["ok"], qa
    export = render_tool.render_export_impl(s, trust, pid, strict=False)
    done = _wait_job(s, pid, export)
    export_path = Path(done["data"]["job"]["artifacts"]["export"])
    assert export_path.is_file() and export_path.stat().st_size > 1000
    info = _ffprobe(s, export_path)
    v = next(st for st in info["streams"] if st["codec_type"] == "video")
    assert int(v["width"]) == 320 and int(v["height"]) == 180
    assert abs(float(info["format"]["duration"]) - 2.0) < 0.25
    assert any(st["codec_type"] == "audio" for st in info["streams"])


def test_p08_flagship_workflow_c_prompt_to_motion_graphics(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    trust = TrustStore(tmp_path / "trust.json")
    media = tmp_path / "media"
    base_clip = generate_test_video(s, media / "base.mp4", source="testsrc2",
                                    width=320, height=180, fps=30, duration_sec=1.0,
                                    tone_hz=None)
    p = create_project(s, "p08-workflow-c", "youtube_landscape")
    p.canvas.width, p.canvas.height = 320, 180
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    pid = p.project_id
    aid_base = ingest_local(s, pid, base_clip)["asset_id"]
    _patch(s, trust, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "clip_id": "bg", "asset_id": aid_base,
         "at_frame": 0, "duration_frames": 30},
    ], "p08-c-base")
    rev = load_project(s, pid).revision

    # Prompt -> motion preset via existing director tool action.
    compiled = director_impl(
        s,
        DirectorIn(
            action="creative_auto",
            project_id=pid,
            base_revision=rev,
            brief={
                "action": "motion_preset",
                "preset": "animated_chart",
                "start_frame": 0,
                "duration_frames": 15,
                "title": "Q4 Growth",
                "values": [10, 25, 18, 40],
                "subtitle": "Reach",
            },
        ),
        trust_store=trust,
    )
    assert compiled["ok"], compiled
    data = compiled["data"]
    assert data["editable"] is True
    assert data["offline_fallback"]["requires_chromium"] is False
    assert data["components"] and data["ops"]
    _patch(s, trust, pid, rev, data["ops"], "p08-c-preset")

    proj = load_project(s, pid)
    text_clip = next(c for t in proj.tracks if t.type == "text" for c in t.clips)
    assert "Q4 Growth" in text_clip.text
    assert text_clip.motion
    assert text_clip.start_frame == 0 and text_clip.duration_frames == 15

    # Element remains editable through standard timeline ops (trim + motion).
    edit_rev = proj.revision
    _patch(s, trust, pid, edit_rev, [
        {"op": "trim", "clip_id": text_clip.id, "duration_frames": 12},
        {"op": "motion_add", "clip_id": text_clip.id, "property": "opacity",
         "mode": "replace",
         "keyframes": [{"frame": 0, "value": 1.0, "interp": "linear"},
                       {"frame": 12, "value": 0.0, "interp": "linear"}]},
    ], "p08-c-edit")
    edited = load_project(s, pid)
    edited_clip = next(c for t in edited.tracks if t.type == "text" for c in t.clips)
    assert edited_clip.duration_frames == 12
    assert edited_clip.motion["opacity"][0]["value"] == 1.0

    # Offline preset render via creative_auto action (no Chromium needed).
    out_mp4 = tmp_path / "motion_graphics.mp4"
    rendered = director_impl(
        s,
        DirectorIn(
            action="creative_auto",
            project_id=pid,
            brief={
                "action": "render_preset",
                "preset": "animated_chart",
                "out_path": str(out_mp4),
                "width": 320,
                "height": 180,
                "fps_num": 30,
                "fps_den": 1,
                "duration_frames": 8,
                "title": "Q4 Growth",
                "values": [10, 25, 18, 40],
            },
        ),
        trust_store=trust,
    )
    assert rendered["ok"], rendered
    assert rendered["data"]["renderer_telemetry"]["requires_chromium"] is False
    info = _ffprobe(s, out_mp4)
    v = next(st for st in info["streams"] if st["codec_type"] == "video")
    assert int(v["width"]) == 320 and int(v["height"]) == 180
    assert abs(float(info["format"]["duration"]) - 8 / 30.0) < 0.15

    # Exported timeline containing the edited editable element also probes.
    export = render_tool.render_export_impl(s, trust, pid, strict=False)
    done = _wait_job(s, pid, export)
    export_path = Path(done["data"]["job"]["artifacts"]["export"])
    assert export_path.is_file() and export_path.stat().st_size > 1000
    exp_info = _ffprobe(s, export_path)
    assert abs(float(exp_info["format"]["duration"]) - 1.0) < 0.25

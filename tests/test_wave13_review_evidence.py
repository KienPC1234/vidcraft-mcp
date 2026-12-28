"""Wave 13 W13-07 & W13-04: Multimodal review evidence + MCP trace proxy & rubric verification."""
from __future__ import annotations

import json
import pytest
import math
import subprocess
import time
import sys
import wave
from pathlib import Path

import numpy as np
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from bench.eval_wave13_rubric import (  # noqa: E402
    CreativeReviewRubric,
    build_evaluation_report,
)
from bench.mcp_trace_proxy import summarize_trace  # noqa: E402
from vidcraft.app.assets import get_assets_manifest, ingest_local, save_assets_manifest  # noqa: E402
from vidcraft.app.projects import create_project  # noqa: E402
from vidcraft.app.review_evidence import (  # noqa: E402
    ReviewEvidenceBundle,
    _read_pcm16_metrics,
    collect_review_evidence,
)
from vidcraft.codevideo.trust import TrustStore  # noqa: E402
from vidcraft.mcp.contracts import DirectorIn, MaintainIn, PatchIn  # noqa: E402
from vidcraft.mcp.tools.director import director_impl  # noqa: E402
from vidcraft.mcp.tools.project import project_maintain_impl  # noqa: E402
from vidcraft.mcp.tools.render import render_export_impl  # noqa: E402
from vidcraft.mcp.tools.timeline import job_get_impl, timeline_patch_impl  # noqa: E402
from vidcraft.settings import Settings  # noqa: E402
from vidcraft.storage.store import save_revision  # noqa: E402

W, H = 320, 180
FPS_NUM, FPS_DEN = 30, 1


def _settings(tmp_path: Path) -> Settings:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))


def _make_solid_mp4(
    settings: Settings,
    dest: Path,
    color: str,
    *,
    duration_sec: float = 2.0,
    tone_hz: int = 440,
    with_audio: bool = True,
) -> Path:
    cmd = [
        settings.ffmpeg_bin, "-y", "-v", "error",
        "-f", "lavfi", "-i", f"color=c={color}:size={W}x{H}:rate={FPS_NUM}:duration={duration_sec}",
    ]
    if with_audio:
        cmd.extend([
            "-f", "lavfi", "-i", f"sine=frequency={tone_hz}:sample_rate=48000:duration={duration_sec}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
            "-c:a", "aac", "-shortest",
        ])
    else:
        cmd.extend(["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast"])
    cmd.append(str(dest))
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, shell=False)
    assert proc.returncode == 0, proc.stderr[-400:]
    return dest


def _make_wav_with_tone_and_silence(
    dest: Path,
    *,
    tone_sec: float = 1.0,
    silence_sec: float = 1.5,
    amplitude: float = 0.25,
    sr: int = 48000,
) -> Path:
    n_tone = int(round(tone_sec * sr))
    n_sil = int(round(silence_sec * sr))
    t = np.arange(n_tone, dtype=np.float64) / sr
    tone = amplitude * np.sin(2.0 * math.pi * 440.0 * t)
    sil = np.zeros(n_sil, dtype=np.float64)
    mono = np.concatenate([tone, sil])
    pcm = np.clip(np.round(mono * 32767.0), -32768, 32767).astype(np.int16)
    stereo = np.column_stack([pcm, pcm]).reshape(-1)
    with wave.open(str(dest), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(stereo.tobytes())
    return dest


def _make_png(dest: Path, rgb: tuple[int, int, int], size: tuple[int, int] = (W, H)) -> Path:
    Image.new("RGB", size, rgb).save(dest)
    return dest


def test_review_evidence_visual_keyframes_pixel_diff_and_audio_metrics(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    trust = TrustStore(tmp_path / "trust.json")
    proj = create_project(s, "w13-evidence", "youtube_landscape")
    proj.canvas.width, proj.canvas.height = W, H
    save_revision(s, proj)
    pid = proj.project_id

    vid1 = ingest_local(s, pid, _make_solid_mp4(s, tmp_path / "shot1.mp4", "blue", duration_sec=2.0, with_audio=False))["asset_id"]
    vid2 = ingest_local(s, pid, _make_solid_mp4(s, tmp_path / "shot2.mp4", "green", duration_sec=2.0, with_audio=False))["asset_id"]
    ov_a = ingest_local(s, pid, _make_png(tmp_path / "ov_red.png", (200, 30, 30), size=(80, 40)))["asset_id"]
    ov_b = ingest_local(s, pid, _make_png(tmp_path / "ov_yellow.png", (230, 220, 40), size=(80, 40)))["asset_id"]
    wav_clip = ingest_local(s, pid, _make_wav_with_tone_and_silence(tmp_path / "bed.wav", tone_sec=1.0, silence_sec=2.0, amplitude=0.35))["asset_id"]

    manifest = get_assets_manifest(s, pid)
    for aid in (vid1, vid2, ov_a, ov_b, wav_clip):
        manifest[aid]["license_status"] = "ALLOWED"
    save_assets_manifest(s, pid, manifest)

    # Revision 2: two shots + overlay on shot2 + audio bed + caption during silence.
    p2 = timeline_patch_impl(
        s,
        trust,
        PatchIn(
            project_id=pid,
            base_revision=1,
            request_id="setup-r2",
            ops=[
                {"op": "insert_clip", "track_id": "V1", "clip_id": "c1", "asset_id": vid1, "at_frame": 0, "duration_frames": 45},
                {"op": "insert_clip", "track_id": "V1", "clip_id": "c2", "asset_id": vid2, "at_frame": 45, "duration_frames": 45},
                {"op": "add_track", "track_id": "O1", "type": "overlay"},
                {"op": "insert_clip", "track_id": "O1", "clip_id": "badge", "asset_id": ov_a, "at_frame": 50, "duration_frames": 30, "transform": {"x": 20, "y": 20, "scale": 1.0, "mode": "fit"}},
                {"op": "insert_clip", "track_id": "A1", "clip_id": "a1", "asset_id": wav_clip, "at_frame": 0, "duration_frames": 90},
                {"op": "add_text", "track_id": "T1", "clip_id": "cap1", "text": "Silent tail caption", "start_frame": 45, "duration_frames": 45},
            ],
        ),
    )
    assert p2["ok"], p2

    # Revision 3: edit only the overlay on c2 (replace ov_a -> ov_b). Shot 1 (frame 10) stays untouched.
    p3 = timeline_patch_impl(
        s,
        trust,
        PatchIn(
            project_id=pid,
            base_revision=2,
            request_id="edit-overlay-r3",
            ops=[
                {"op": "replace_clip", "clip_id": "badge", "asset_id": ov_b},
            ],
        ),
    )
    assert p3["ok"], p3

    # 1) Auto keyframe selection (bounded <= 8 frames) without previous_revision.
    auto_bundle = collect_review_evidence(
        s,
        trust,
        project_id=pid,
        revision=3,
        include_visual=True,
        include_audio=True,
    )
    assert isinstance(auto_bundle, ReviewEvidenceBundle)
    assert 1 <= len(auto_bundle.visual_samples) <= 8
    assert auto_bundle.visual_samples[0].frame_index == 0
    assert auto_bundle.visual_samples[-1].frame_index == auto_bundle.rendered_duration_frames - 1

    # 2) Explicit sample_frames comparing revision 3 vs previous_revision 2.
    diff_bundle = collect_review_evidence(
        s,
        trust,
        project_id=pid,
        revision=3,
        previous_revision=2,
        sample_frames=[10, 60],
        time_range_sec=(0.0, 2.5),
        include_visual=True,
        include_audio=True,
    )
    assert diff_bundle.region_diff is not None
    assert "O1" in diff_bundle.region_diff["changed_tracks"]
    assert "V1" in diff_bundle.region_diff["unchanged_tracks"]
    assert len(diff_bundle.visual_samples) == 2

    untouched_sample, edited_sample = diff_bundle.visual_samples
    assert untouched_sample.frame_index == 10
    assert untouched_sample.render_backend
    assert Path(untouched_sample.artifact_path).is_file()
    assert untouched_sample.mean_luma is not None
    assert untouched_sample.diff is not None
    assert untouched_sample.diff.mae_rgb == 0.0
    assert untouched_sample.diff.changed_ratio == 0.0
    assert untouched_sample.diff.changed_bbox is None
    assert Path(untouched_sample.diff.before_artifact).is_file()
    assert Path(untouched_sample.diff.after_artifact).is_file()

    assert edited_sample.frame_index == 60
    assert "c2" in edited_sample.active_clip_ids
    assert "badge" in edited_sample.active_clip_ids
    assert "cap1" in edited_sample.active_caption_ids
    assert edited_sample.diff is not None
    assert edited_sample.diff.mae_rgb > 0.0
    assert edited_sample.diff.changed_ratio > 0.0
    assert edited_sample.diff.changed_bbox is not None
    assert len(edited_sample.diff.changed_bbox) == 4

    # 3) Audio metrics: PCM16 WAV in review_evidence/, silence detection, 1s RMS envelope, caption during silence.
    audio = diff_bundle.audio
    assert audio is not None and audio.present is True
    wav_art = Path(audio.artifact_path)
    assert wav_art.is_file()
    assert wav_art.resolve().is_relative_to((s.project_dir(pid) / "renders" / "review_evidence").resolve())
    assert audio.sample_rate == 48000
    assert audio.channels == 2
    assert audio.rms_dbfs is not None and audio.peak_dbfs is not None
    assert audio.clipping_samples == 0
    assert len(audio.rms_envelope_1s_dbfs) >= 2
    assert len(audio.silence_intervals) >= 1
    assert any(cov.clip_id == "cap1" and cov.status == "during_silence" for cov in audio.caption_coverage)
    assert audio.transcript_status["all_present"] is False
    assert any(f.category == "caption_sync" and f.needs_human_review for f in diff_bundle.findings)

    # 4) Bounded 60s slice enforcement via MCP envelope.
    over_cap = director_impl(
        s,
        DirectorIn(
            action="inspect_evidence",
            project_id=pid,
            revision=3,
            include_visual=False,
            include_audio=True,
            time_range_sec=[0.0, 61.0],
        ),
        trust_store=trust,
    )
    assert not over_cap["ok"]
    assert over_cap["error"]["code"] == "POLICY"

    neg_bounds = director_impl(
        s,
        DirectorIn(
            action="inspect_evidence",
            project_id=pid,
            revision=3,
            include_visual=False,
            include_audio=True,
            time_range_sec=[-1.0, 2.0],
        ),
        trust_store=trust,
    )
    assert not neg_bounds["ok"]
    assert neg_bounds["error"]["code"] == "SCHEMA"


def test_mcp_inspect_evidence_defect_fix_and_post_edit_qa_loop(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    trust = TrustStore(tmp_path / "trust.json")
    proj = create_project(s, "w13-fix-loop", "youtube_landscape")
    proj.canvas.width, proj.canvas.height = W, H
    save_revision(s, proj)
    pid = proj.project_id

    vid = ingest_local(s, pid, _make_solid_mp4(s, tmp_path / "v.mp4", "navy", duration_sec=2.0, with_audio=False))["asset_id"]
    # Loud audio near 0 dBFS so +12 dB gain causes clipping.
    wav = ingest_local(s, pid, _make_wav_with_tone_and_silence(tmp_path / "loud.wav", tone_sec=2.0, silence_sec=0.0, amplitude=0.8))["asset_id"]

    manifest = get_assets_manifest(s, pid)
    manifest[vid]["license_status"] = "ALLOWED"
    manifest[wav]["license_status"] = "ALLOWED"
    save_assets_manifest(s, pid, manifest)

    # Revision 2 introduces two defects: +12 dB audio clipping AND caption extending past audio end.
    r2 = timeline_patch_impl(
        s,
        trust,
        PatchIn(
            project_id=pid,
            base_revision=1,
            request_id="r2-defects",
            ops=[
                {"op": "insert_clip", "track_id": "V1", "clip_id": "v1", "asset_id": vid, "at_frame": 0, "duration_frames": 60},
                {"op": "insert_clip", "track_id": "A1", "clip_id": "a1", "asset_id": wav, "at_frame": 0, "duration_frames": 45, "gain_db": 12.0},
                {"op": "add_text", "track_id": "T1", "clip_id": "cap1", "text": "Too long caption", "start_frame": 0, "duration_frames": 60},
            ],
        ),
    )
    assert r2["ok"], r2

    # Verify _read_pcm16_metrics counts |x| >= 0.999 samples accurately on a clipped WAV.
    clipped_wav = _make_wav_with_tone_and_silence(tmp_path / "clipped.wav", tone_sec=0.5, silence_sec=0.0, amplitude=1.25)
    _, _, _, _, clipped_peak, clipped_cnt, _, _ = _read_pcm16_metrics(clipped_wav, slice_start_sec=0.0)
    assert clipped_cnt > 0
    assert clipped_peak >= -0.1

    inspected = director_impl(
        s,
        DirectorIn(
            action="inspect_evidence",
            project_id=pid,
            revision=2,
            sample_frames=[0, 30],
            include_visual=True,
            include_audio=True,
        ),
        trust_store=trust,
    )
    assert inspected["ok"], inspected
    findings = inspected["data"]["findings"]
    assert inspected["data"]["audio"]["peak_dbfs"] >= -1.2
    assert any(f["category"] == "audio" and ("limiter ceiling" in f["evidence"].lower() or "clipping" in f["evidence"].lower()) for f in findings)
    assert any(f["category"] == "caption_sync" and "past audio end" in f["evidence"].lower() for f in findings)

    # Fix both defects via timeline_patch: lower gain_db to -6.0 and trim caption to 45 frames.
    r3 = timeline_patch_impl(
        s,
        trust,
        PatchIn(
            project_id=pid,
            base_revision=2,
            request_id="r3-fix-defects",
            ops=[
                {"op": "set_gain", "clip_id": "a1", "gain_db": -6.0},
                {"op": "trim", "clip_id": "cap1", "duration_frames": 45},
            ],
        ),
    )
    assert r3["ok"], r3

    re_inspected = director_impl(
        s,
        DirectorIn(
            action="inspect_evidence",
            project_id=pid,
            revision=3,
            previous_revision=2,
            sample_frames=[0, 30],
            include_visual=True,
            include_audio=True,
        ),
        trust_store=trust,
    )
    assert re_inspected["ok"], re_inspected
    assert re_inspected["data"]["audio"]["clipping_samples"] == 0
    assert not any(
        f["category"] in {"audio", "caption_sync"} and f["severity"] in {"block", "warn"}
        for f in re_inspected["data"]["findings"]
    )

    qa = director_impl(
        s,
        DirectorIn(action="post_edit_qa", project_id=pid, revision=3, previous_revision=2, sample_frames=[0, 30]),
        trust_store=trust,
    )
    assert qa["ok"], qa
    assert qa["data"]["ready_for_export"] is True


def test_mcp_trace_proxy_call_client_and_eval_rubric_smoke(tmp_path: Path) -> None:
    ws = tmp_path / "proxy_ws"
    ws.mkdir(parents=True, exist_ok=True)
    trust_file = tmp_path / "trust.json"
    trace_path = tmp_path / "mcp_trace.jsonl"
    summary_path = tmp_path / "mcp_summary.json"
    client_script = REPO_ROOT / "bench" / "mcp_call_client.py"

    def _run_cli(*extra_args: str) -> dict:
        cmd = [
            sys.executable,
            str(client_script),
            "--trace", str(trace_path),
            "--summary", str(summary_path),
            "--workspace", str(ws),
            "--allowed-roots", str(tmp_path.resolve()),
            "--trust-file", str(trust_file),
            *extra_args,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, cwd=str(REPO_ROOT), timeout=60, shell=False)
        assert proc.returncode == 0, f"rc={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}"
        return json.loads(proc.stdout)

    # 1. --list-tools through proxy
    tools_out = _run_cli("--reset-trace", "--list-tools")
    tool_names = {t["name"] for t in tools_out["tools"]}
    assert "director" in tool_names
    assert "timeline_patch" in tool_names

    # 2. --call project_create through proxy
    created = _run_cli("--call", "project_create", "--args-json", json.dumps({"inp": {"name": "proxy-smoke", "profile": "youtube_landscape"}}))
    assert created["ok"], created
    pid = created["data"]["project_id"]

    # 3. Deliberately trigger a SCHEMA error via --call director(inspect_evidence) with >60s slice -> recorded cleanly!
    bad = _run_cli(
        "--call", "director",
        "--args-json", json.dumps({
            "inp": {
                "action": "inspect_evidence",
                "project_id": pid,
                "time_range_sec": [0.0, 90.0],
                "include_visual": False,
            }
        }),
    )
    assert not bad["ok"]
    assert bad["error"]["code"] == "POLICY"

    # Verify authentic trace & summary contents.
    assert trace_path.is_file()
    assert summary_path.is_file()
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert summary["tools_list_count"] >= 1
    assert summary["tools_call_count"] == 2
    assert summary["error_count"] == 1
    assert summary["tools_called"] == {"project_create": 1, "director": 1}
    assert summary["peak_rss_mb"] > 0.0
    assert summarize_trace(trace_path)["tools_call_count"] == 2

    # Build a real minimal project export + ZIP and verify eval_wave13_rubric.py end-to-end.
    s = Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))
    trust = TrustStore(trust_file)
    still = ingest_local(s, pid, _make_png(tmp_path / "still.png", (40, 120, 200)))["asset_id"]
    patch = timeline_patch_impl(
        s,
        trust,
        PatchIn(
            project_id=pid,
            base_revision=1,
            request_id="add-still",
            ops=[{"op": "insert_clip", "track_id": "V1", "clip_id": "s1", "asset_id": still, "at_frame": 0, "duration_frames": 30}],
        ),
    )
    assert patch["ok"], patch
    exp = render_export_impl(s, trust, pid, revision=2, resolution="640x360", preset="ultrafast")
    assert exp["ok"], exp
    if exp["data"].get("status") == "completed":
        job = exp["data"]
    else:
        job_id = exp["data"]["job_id"]
        deadline = time.monotonic() + 180
        job = {}
        try:
            while time.monotonic() < deadline:
                remaining_ms = int(max(1, min(15000, (deadline - time.monotonic()) * 1000)))
                st = job_get_impl(s, pid, job_id, wait_ms=remaining_ms)
                assert st["ok"], st
                job = st["data"]["job"]
                if job["status"] in {"completed", "failed", "cancelled"}:
                    break
            else:
                pytest.fail(f"export job timed out; last job={job}")
        finally:
            if job.get("status") not in {"completed", "failed", "cancelled"}:
                from vidcraft.mcp.tools.timeline import job_cancel_impl

                job_cancel_impl(s, pid, job_id)
    assert job["status"] == "completed", job
    export_path = Path(job["artifacts"]["export"])

    zip_path = tmp_path / "pkg.zip"
    pkg = project_maintain_impl(s, MaintainIn(project_id=pid, action="package", base_revision=2, dest=str(zip_path)))
    assert pkg["ok"], pkg

    report = build_evaluation_report(
        s,
        project_id=pid,
        export_path=export_path,
        zip_path=zip_path,
        revision=2,
        expected_frames=30,
        expect_audio=False,
        trace_path=trace_path,
        summary_path=summary_path,
        trust_store=trust,
    )
    assert report.technical_facts.technical_ok is True
    assert report.technical_facts.ffprobe["video_frames"] == 30
    assert report.technical_facts.zip_reopen["reopen_ok"] is True
    assert report.technical_facts.mcp_trace is not None
    assert report.technical_facts.mcp_trace["tools_call_count"] == 2
    assert isinstance(report.creative_review, CreativeReviewRubric)
    assert report.creative_review.human_listening_completed is False
    assert report.creative_review.overall_verdict == "pending"

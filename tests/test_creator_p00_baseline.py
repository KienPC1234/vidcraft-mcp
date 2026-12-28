"""Phase P00 baseline tests: deterministic fixtures, E2E workflow, failure cases, and benchmark."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from vidcraft.codevideo.trust import TrustStore
from vidcraft.mcp.contracts import (
    AssetIngestIn,
    PatchIn,
    PreviewIn,
    ProjectCreateIn,
    QAInspectIn,
)
from vidcraft.mcp.tools import preview as t_preview
from vidcraft.mcp.tools import project as t_project
from vidcraft.mcp.tools import render as t_render
from vidcraft.mcp.tools import timeline as t_timeline
from vidcraft.media import probe as _probe
from vidcraft.render.captions import parse_srt, parse_vtt
from vidcraft.settings import Settings

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from bench.bench_creator_baseline import run_benchmark  # noqa: E402
from tests.fixtures.creator_fixtures import (  # noqa: E402
    create_missing_asset_scenario,
    create_sample_creator_project,
    generate_creator_fixture_pack,
)


def _wait_job(settings: Settings, project_id: str, initial_res: dict) -> dict:
    assert initial_res.get("ok"), initial_res
    data = initial_res.get("data") or {}
    if data.get("cache_hit") and "job_id" not in data and "job" not in data:
        return initial_res
    job_id = data.get("job_id") or (data.get("job") or {}).get("job_id")
    assert job_id, initial_res
    while True:
        res = t_timeline.job_get_impl(settings, project_id, str(job_id), wait_ms=15000)
        assert res.get("ok"), res
        job = (res.get("data") or {}).get("job") or {}
        if job.get("status") in ("completed", "done"):
            return res
        assert job.get("status") not in ("failed", "cancelled"), job


def _ffprobe_json(settings: Settings, path: Path) -> dict:
    proc = subprocess.run(
        [
            settings.ffprobe_bin,
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type,codec_name,width,height",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        shell=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_p00_deterministic_fixtures(tmp_path: Path) -> None:
    s = Settings(data_dir=tmp_path / "ws")
    pack = generate_creator_fixture_pack(s, tmp_path / "fixtures")

    for p in (
        pack.clip_a,
        pack.clip_b,
        pack.frame_marker_video,
        pack.audio_tone,
        pack.audio_with_silence,
        pack.caption_srt_vi,
        pack.caption_vtt_vi,
        pack.transcript_json,
        pack.video_vertical_9x16,
        pack.video_landscape_16x9,
        pack.video_square_1x1,
        pack.unicode_image,
        pack.unicode_video,
        pack.invalid_corrupt_mp4,
        pack.invalid_empty_mp4,
    ):
        assert p.exists(), f"missing fixture {p}"

    assert _probe.probe(s, pack.clip_a)["width"] == 640
    assert _probe.probe(s, pack.video_vertical_9x16)["width"] == 360
    assert _probe.probe(s, pack.video_vertical_9x16)["height"] == 640
    assert _probe.probe(s, pack.video_landscape_16x9)["width"] == 640
    assert _probe.probe(s, pack.video_square_1x1)["width"] == 360
    assert abs(float(_probe.probe(s, pack.audio_with_silence)["duration"]) - 3.0) < 0.1

    srt_cues, srt_skipped = parse_srt(pack.caption_srt_vi.read_text(encoding="utf-8"))
    vtt_cues, vtt_skipped = parse_vtt(pack.caption_vtt_vi.read_text(encoding="utf-8"))
    assert srt_skipped == 0 and len(srt_cues) == 2
    assert vtt_skipped == 0 and len(vtt_cues) == 2
    assert "Đà Lạt" in srt_cues[0]["text"]
    assert "tiếng Việt" in vtt_cues[1]["text"]

    sample = create_sample_creator_project(tmp_path / "sample_ws", pack)
    opened = t_project.project_open_impl(sample["settings"], sample["project_id"])
    assert opened["ok"] is True
    assert opened["data"]["revision"] == sample["revision"]
    assert opened["data"]["missing"] == []


def test_p00_baseline_e2e_workflow_and_persistence(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    fix_dir = tmp_path / "fixtures"
    s = Settings(data_dir=ws, allowed_roots=(ws.resolve(), fix_dir.resolve()))
    store = TrustStore(tmp_path / "trust.json")
    pack = generate_creator_fixture_pack(s, fix_dir)

    # 1. Create project
    created = t_project.project_create_impl(
        s, ProjectCreateIn(name="P00 E2E Baseline", profile="youtube_landscape", media_mode="copy"),
    )
    assert created["ok"], created
    project_id = created["data"]["project_id"]
    rev = int(created["data"]["revision"])

    # 2. Ingest two generated clips
    ing_a = t_project.asset_ingest_impl(s, AssetIngestIn(project_id=project_id, path=str(pack.clip_a)))
    ing_b = t_project.asset_ingest_impl(s, AssetIngestIn(project_id=project_id, path=str(pack.clip_b)))
    assert ing_a["ok"] and ing_b["ok"]
    aid_a = ing_a["data"]["asset"]["asset_id"]
    aid_b = ing_b["data"]["asset"]["asset_id"]

    # 3-5. Apply timeline edits (dry-run then commit)
    ops = [
        {"op": "insert_clip", "track_id": "V1", "asset_id": aid_a, "duration_frames": 30},
        {"op": "insert_clip", "track_id": "V1", "asset_id": aid_b, "duration_frames": 30},
        {
            "op": "add_text",
            "track_id": "T1",
            "text": "Ngày 1 ở Đà Lạt",
            "start_frame": 0,
            "duration_frames": 45,
            "style_id": "caption.punchy_vi",
            "lang": "vi",
        },
    ]
    dry = t_timeline.timeline_patch_impl(
        s, store, PatchIn(project_id=project_id, base_revision=rev, ops=ops, request_id="e2e-1", dry_run=True),
    )
    assert dry["ok"] and dry["data"]["dry_run"] is True
    assert dry["revision"] == rev

    committed = t_timeline.timeline_patch_impl(
        s, store, PatchIn(project_id=project_id, base_revision=rev, ops=ops, request_id="e2e-1", dry_run=False),
    )
    assert committed["ok"], committed
    rev = int(committed["revision"])
    assert rev == 2

    # 6-7. Generate and verify preview (frame + motion preview)
    frame_res = t_preview.preview_impl(
        s, store, PreviewIn(project_id=project_id, revision=rev, frame=5, quality="standard", debug=True),
    )
    assert frame_res["ok"], frame_res
    frame_path = Path(frame_res["data"]["path"])
    assert frame_path.is_file() and frame_path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")

    prev_sub = t_render.render_preview_impl(s, store, project_id, revision=rev)
    prev_done = _wait_job(s, project_id, prev_sub)
    prev_mp4 = Path(prev_done["data"]["job"]["artifacts"]["preview"])
    assert prev_mp4.is_file() and prev_mp4.stat().st_size > 1000

    # 8-9. QA + Export + verify output with ffprobe
    qa_res = t_render.qa_inspect_impl(
        s, store, QAInspectIn(project_id=project_id, revision=rev, strict=True),
    )
    assert qa_res["ok"], qa_res
    assert (qa_res["data"].get("preflight") or {}).get("ok") is True, qa_res["data"].get("preflight")
    token = qa_res["data"]["review_token"]
    export_sub = t_render.render_export_impl(
        s, store, project_id, revision=rev, strict=True, review_token=token, subtitles=True, preset="veryfast",
    )
    export_done = _wait_job(s, project_id, export_sub)
    export_artifacts = export_done["data"]["job"]["artifacts"]
    export_mp4 = Path(export_artifacts["export"])
    assert export_mp4.is_file() and export_mp4.stat().st_size > 1000
    assert Path(export_artifacts["subtitles"]).is_file()

    probe_data = _ffprobe_json(s, export_mp4)
    duration = float(probe_data["format"]["duration"])
    assert abs(duration - 2.0) < 0.25
    v_streams = [st for st in probe_data["streams"] if st.get("codec_type") == "video"]
    assert len(v_streams) == 1
    assert v_streams[0]["width"] == 1920 and v_streams[0]["height"] == 1080

    # 10-11. Reopen project and verify timeline persistence
    reopened = t_project.project_open_impl(s, project_id)
    assert reopened["ok"] and reopened["data"]["revision"] == rev
    assert reopened["data"]["duration_frames"] == 60
    tl = t_timeline.timeline_get_impl(s, project_id, summary=False)
    assert tl["ok"], tl
    v1 = next(t for t in tl["data"]["tracks"] if t["id"] == "V1")
    t1 = next(t for t in tl["data"]["tracks"] if t["id"] == "T1")
    assert len(v1["clips"]) == 2
    assert len(t1["clips"]) == 1 and "Đà Lạt" in t1["clips"][0]["text"]


def test_p00_failure_workflows_preserve_integrity(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    fix_dir = tmp_path / "fixtures"
    s = Settings(data_dir=ws, allowed_roots=(ws.resolve(), fix_dir.resolve()))
    store = TrustStore(tmp_path / "trust.json")
    pack = generate_creator_fixture_pack(s, fix_dir)

    # Failure 1: Missing media detected cleanly and blocks render
    missing_ctx = create_missing_asset_scenario(tmp_path / "missing_case", pack)
    ms = missing_ctx["settings"]
    mpid = missing_ctx["project_id"]
    opened_missing = t_project.project_open_impl(ms, mpid)
    assert opened_missing["ok"] is True
    assert missing_ctx["missing_asset_id"] in opened_missing["data"]["missing"]
    blocked_export = t_render.render_export_impl(ms, store, mpid, revision=missing_ctx["revision"])
    assert blocked_export["ok"] is False
    assert blocked_export["error"]["code"] == "PREFLIGHT"

    # Failure 2 & 3: Stale revision (CONFLICT) and Invalid op (SCHEMA) keep revision unchanged
    sample = create_sample_creator_project(tmp_path / "sample_case", pack)
    ss = sample["settings"]
    spid = sample["project_id"]
    current_rev = sample["revision"]

    stale_res = t_timeline.timeline_patch_impl(
        ss,
        store,
        PatchIn(
            project_id=spid,
            base_revision=1,
            ops=[{"op": "add_marker", "frame": 0, "label": "stale"}],
            request_id="stale-1",
            dry_run=False,
        ),
    )
    assert stale_res["ok"] is False
    assert stale_res["error"]["code"] == "CONFLICT"

    invalid_res = t_timeline.timeline_patch_impl(
        ss,
        store,
        PatchIn(
            project_id=spid,
            base_revision=current_rev,
            ops=[{"op": "nonexistent_op_xyz"}],
            request_id="invalid-1",
            dry_run=False,
        ),
    )
    assert invalid_res["ok"] is False
    assert invalid_res["error"]["code"] == "SCHEMA"

    # Failure 4: Corrupt media ingest rejected cleanly with MEDIA error and zero junk copy
    corrupt_ingest = t_project.asset_ingest_impl(
        ss, AssetIngestIn(project_id=spid, path=str(pack.invalid_corrupt_mp4)),
    )
    assert corrupt_ingest["ok"] is False
    assert corrupt_ingest["error"]["code"] == "MEDIA"

    missing_file_ingest = t_project.asset_ingest_impl(
        ss, AssetIngestIn(project_id=spid, path=str(fix_dir / "does_not_exist.mp4")),
    )
    assert missing_file_ingest["ok"] is False
    assert missing_file_ingest["error"]["code"] == "NOT_FOUND"

    # Verify timeline revision and clips remain intact after all failures
    after = t_project.project_open_impl(ss, spid)
    assert after["ok"] is True
    assert after["data"]["revision"] == current_rev


def test_p00_creator_benchmark_harness_quick(tmp_path: Path) -> None:
    report_path = tmp_path / "creator_bench_quick.json"
    run_benchmark(samples=1, quick=True, out_path=report_path)
    assert report_path.is_file()
    loaded = json.loads(report_path.read_text(encoding="utf-8"))

    assert loaded["benchmark"] == "bench_creator_baseline"
    for field in (
        "git_commit",
        "os",
        "python_version",
        "ffmpeg_version",
        "cpu",
        "gpu",
        "input_media_characteristics",
        "cache_state",
        "timestamp_utc",
        "samples",
    ):
        assert field in loaded["metadata"]

    assert loaded["mcp_schema"]["tool_count"] >= 1
    assert loaded["mcp_schema"]["total_payload_bytes"] > 0
    assert loaded["failure_rate_max"] == 0.0
    for key in (
        "server_startup_ms",
        "mcp_tool_discovery_ms",
        "project_create_ms",
        "asset_ingest_ms",
        "timeline_dry_run_ms",
        "timeline_commit_ms",
        "frame_preview_cold_ms",
        "frame_preview_warm_ms",
        "render_preview_cold_ms",
        "render_preview_warm_ms",
        "render_export_cold_ms",
        "render_export_warm_ms",
        "caption_edit_to_preview_ms",
    ):
        assert loaded["summary_ms"][key]["median_ms"] >= 0.0

"""Phase P09: Creative QA separation, cache invalidation, telemetry and perf."""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from bench.bench_creator_baseline import compare_reports  # noqa: E402
from tests.fixtures.creator_fixtures import generate_audio_tone, generate_test_video  # noqa: E402
from vidcraft.app.assets import get_assets_manifest, ingest_local  # noqa: E402
from vidcraft.app.projects import create_project  # noqa: E402
from vidcraft.app.review_evidence import (  # noqa: E402
    EvidenceFinding,
    run_project_creative_qa,
)
from vidcraft.codevideo.trust import TrustStore  # noqa: E402
from vidcraft.domain.models import (  # noqa: E402
    Canvas,
    Clip,
    MatteRef,
    Project,
    Timebase,
    Track,
    Transition,
)
from vidcraft.mcp.contracts import DirectorIn, PatchIn, PreviewIn, RenderCompileIn  # noqa: E402
from vidcraft.mcp.tools import preview as preview_tool  # noqa: E402
from vidcraft.mcp.tools import render as render_tool  # noqa: E402
from vidcraft.mcp.tools import timeline as timeline_tool  # noqa: E402
from vidcraft.mcp.tools.director import director_impl  # noqa: E402
from vidcraft.preview.signature import (  # noqa: E402
    frame_dependency_signature,
    project_content_signature,
    reference_preview_signature,
)
from vidcraft.render import creative_qa, ffmpeg_backend  # noqa: E402
from vidcraft.render.cache_keys import (  # noqa: E402
    audio_bed_key,
    brand_kit_key,
    creative_preset_key,
    font_attachment_key,
    incremental_chunk_key,
    matte_key,
    nested_sequence_key,
    plan_fingerprint,
    template_key,
)
from vidcraft.render.lowering import lower_project  # noqa: E402
from vidcraft.settings import Settings  # noqa: E402
from vidcraft.storage import jobs as job_mgr  # noqa: E402
from vidcraft.storage.jobs import Cancelled  # noqa: E402
from vidcraft.storage.store import load_project, save_revision  # noqa: E402


def _settings(tmp_path: Path) -> Settings:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))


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


def _project_with_base() -> Project:
    return Project(
        project_id="prj_p09",
        revision=4,
        profile_id="youtube_landscape",
        timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=1920, height=1080),
        tracks=[
            Track(id="V1", type="video", clips=[
                Clip(id="v1", asset_id="asset_v", track_id="V1",
                     start_frame=0, duration_frames=30, src_in=0, src_out=30),
            ]),
            Track(id="O1", type="overlay", clips=[
                Clip(id="ov", asset_id="asset_ov", track_id="O1",
                     start_frame=0, duration_frames=30, src_in=0, src_out=30),
            ]),
            Track(id="T1", type="text", clips=[
                Clip(id="cap", asset_id="", track_id="T1",
                     start_frame=0, duration_frames=30,
                     text="Hello world", style_id="caption.lower_third",
                     font_family="Inter"),
            ]),
        ],
    )


# ---------------------------------------------------------------------------
# P09 cache invalidation matrix
# ---------------------------------------------------------------------------


def test_p09_cache_invalidation_matrix_additive_keys() -> None:
    proj = _project_with_base()
    meta = {
        "asset_v": {"sha256": "v1", "kind": "video", "width": 1920, "height": 1080},
        "asset_ov": {"sha256": "ov1", "kind": "video", "width": 800, "height": 400},
        "font_1": {"sha256": "font1", "kind": "font", "font_family": "Inter"},
        "matte_1": {"sha256": "matte1", "kind": "video", "width": 1920, "height": 1080},
    }
    seq_child = Project(
        project_id="child", revision=2,
        timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=1920, height=1080),
        tracks=[Track(id="V1", type="video", clips=[
            Clip(id="c1", asset_id="asset_v", track_id="V1",
                 start_frame=0, duration_frames=30, src_in=0, src_out=30),
        ])],
    )
    base_sig = frame_dependency_signature(proj, meta, 5, sequences={"child": seq_child})
    base_proj_sig = project_content_signature(proj, meta, sequences={"child": seq_child})
    # timeline edit invalidates
    edited = proj.model_copy(deep=True)
    edited.track("T1").clips[0].text = "Changed"
    assert frame_dependency_signature(edited, meta, 5,
                                      sequences={"child": seq_child}) != base_sig
    assert project_content_signature(edited, meta,
                                     sequences={"child": seq_child}) != base_proj_sig
    # font attachment mutation (bytes or family) invalidates
    font_meta = {**meta, "font_1": {**meta["font_1"], "sha256": "font2"}}
    assert frame_dependency_signature(proj, font_meta, 5,
                                      sequences={"child": seq_child}) != base_sig
    font_family_meta = {**meta, "font_1": {**meta["font_1"], "font_family": "Other"}}
    assert frame_dependency_signature(proj, font_family_meta, 5,
                                      sequences={"child": seq_child}) != base_sig
    assert font_attachment_key(clip_id="cap", font_family="Inter",
                               font_hashes=[meta["font_1"]],
                               caption_fonts=["DejaVu Sans"]) != \
        font_attachment_key(clip_id="cap", font_family="Inter",
                            font_hashes=[font_meta["font_1"]],
                            caption_fonts=["DejaVu Sans"])
    assert font_attachment_key(clip_id="cap", font_family="Inter",
                               font_hashes=[meta["font_1"]],
                               caption_fonts=["DejaVu Sans"]) == \
        font_attachment_key(clip_id="cap", font_family="Inter",
                            font_hashes=[meta["font_1"]],
                            caption_fonts=["DejaVu Sans"])
    # matte attachment/bytes/params invalidates
    matted = proj.model_copy(deep=True)
    matted.track("O1").clips[0].matte = MatteRef(asset_id="matte_1", mode="alpha",
                                                 feather_px=4.0)
    matte_sig = frame_dependency_signature(matted, meta, 5,
                                           sequences={"child": seq_child})
    assert matte_sig != base_sig
    matte_meta = {**meta, "matte_1": {**meta["matte_1"], "sha256": "matte2"}}
    assert frame_dependency_signature(matted, matte_meta, 5,
                                      sequences={"child": seq_child}) != matte_sig
    assert matte_key(asset_hash="matte1", mode="alpha", src_in=0,
                     feather_px=4.0) != matte_key(asset_hash="matte2", mode="alpha",
                                                  src_in=0, feather_px=4.0)
    assert matte_key(asset_hash="matte1", mode="alpha", src_in=0,
                     feather_px=4.0) != matte_key(asset_hash="matte1", mode="luma",
                                                  src_in=0, feather_px=4.0)
    # nested sequence edit invalidates parent frame and spec signatures
    child_edited = seq_child.model_copy(deep=True)
    child_edited.track("V1").clips[0].duration_frames = 25
    assert frame_dependency_signature(proj, meta, 5,
                                      sequences={"child": child_edited}) != base_sig
    assert project_content_signature(proj, meta,
                                     sequences={"child": child_edited}) != base_proj_sig
    assert nested_sequence_key(sequences=[seq_child.model_dump(mode="json")],
                               asset_hashes={"asset_v": "v1"}) != \
        nested_sequence_key(sequences=[child_edited.model_dump(mode="json")],
                            asset_hashes={"asset_v": "v1"})
    # brand-kit / template mutations invalidate timeline signatures + keys
    branded = proj.model_copy(update={"brand_kit": "kit_a", "template_id": "tpl_a"})
    rebranded = proj.model_copy(update={"brand_kit": "kit_b", "template_id": "tpl_a"})
    retemplated = proj.model_copy(update={"brand_kit": "kit_a", "template_id": "tpl_b"})
    brand_sig = frame_dependency_signature(branded, meta, 5,
                                           sequences={"child": seq_child})
    assert frame_dependency_signature(rebranded, meta, 5,
                                      sequences={"child": seq_child}) != brand_sig
    assert frame_dependency_signature(retemplated, meta, 5,
                                      sequences={"child": seq_child}) != brand_sig
    assert brand_kit_key({"palette": ["#111111"]}) != brand_kit_key({"palette": ["#222222"]})
    assert template_key("tpl_a", {"title": "A"}) != template_key("tpl_a", {"title": "B"})
    assert template_key("tpl_a", {"title": "A"}) != template_key("tpl_b", {"title": "A"})
    # reference preview stamps include asset/font/matte/nested identity
    ref_assets = {"asset_v": Path("/tmp/a.mp4"), "font_1": Path("/tmp/f.ttf")}
    ref_base = reference_preview_signature(branded, ref_assets, meta,
                                           sequences={"child": seq_child})
    assert reference_preview_signature(rebranded, ref_assets, meta,
                                       sequences={"child": seq_child}) != ref_base
    assert reference_preview_signature(branded, ref_assets, font_meta,
                                       sequences={"child": seq_child}) != ref_base
    # incremental chunk key covers fonts/captions/matte overlays; audio bed covers duck/loudness
    chunk_kwargs = dict(
        duration_frames=30, start_frame=None,
        base_slices=[{"sha256": "seg1", "a": 0, "b": 30}],
        overlays=[{"id": "ov", "matte_sha256": "matte1"}],
        captions=[{"id": "cap", "text": "Hello", "font_family": "Inter"}],
        font_hashes=[{"id": "font_1", "sha256": "font1"}],
        caption_fonts=["DejaVu Sans"], adjustments=[],
        canvas={"w": 1920, "h": 1080}, video_options={"crf": 18},
    )
    chunk_a = incremental_chunk_key(**chunk_kwargs)
    chunk_font = incremental_chunk_key(**{**chunk_kwargs,
                                         "font_hashes": [{"id": "font_1", "sha256": "font2"}]})
    chunk_matte = incremental_chunk_key(**{**chunk_kwargs,
                                           "overlays": [{"id": "ov", "matte_sha256": "matte2"}]})
    chunk_cap = incremental_chunk_key(**{**chunk_kwargs,
                                         "captions": [{"id": "cap", "text": "Changed"}]})
    assert len({chunk_a, chunk_font, chunk_matte, chunk_cap}) == 4
    bed_kwargs = dict(
        audio_nodes=[{"id": "a1", "params": {"gain_db": 0.0}}],
        xfade_spans=[], node_ends={"v1": 30}, duck=None, loudness=None,
        out_dur_sec="1.000000", fps_num=30, fps_den=1,
        audio_options={"acodec": "aac"}, ffmpeg_major=8,
    )
    bed_a = audio_bed_key(**bed_kwargs)
    bed_duck = audio_bed_key(**{**bed_kwargs,
                                "duck": {"voice_track": "A1", "music_tracks": ["A2"]}})
    bed_gain = audio_bed_key(**{**bed_kwargs,
                                "audio_nodes": [{"id": "a1", "params": {"gain_db": -6.0}}]})
    assert len({bed_a, bed_duck, bed_gain}) == 3
    # plan fingerprint changes on timeline edits as well
    plan_a, _ = lower_project(proj, asset_meta=meta)
    plan_b, _ = lower_project(edited, asset_meta=meta)
    assert plan_fingerprint(plan_a) != plan_fingerprint(plan_b)
    # creative preset key changes on any render input
    cp_a = creative_preset_key("animated_title", {"title": "A"}, width=320, height=180)
    assert cp_a != creative_preset_key("animated_title", {"title": "B"},
                                       width=320, height=180)
    assert cp_a != creative_preset_key("animated_title", {"title": "A"},
                                       width=640, height=360)


# ---------------------------------------------------------------------------
# P09 Creative QA detectors + separation
# ---------------------------------------------------------------------------


def test_p09_creative_qa_detectors_are_deterministic_and_advisory() -> None:
    proj = _project_with_base()
    proj.track("V1").clips.append(
        Clip(id="v2", asset_id="asset_v", track_id="V1",
             start_frame=30, duration_frames=5, src_in=0, src_out=5))
    proj.track("T1").clips[0].text = "X" * 80
    proj.track("T1").clips[0].style_id = "caption.punchy_vi"
    # Add two audio buses to exercise balance fallback as well as supplied metrics.
    proj.tracks.append(Track(id="A1", type="audio", clips=[
        Clip(id="a1", asset_id="asset_a1", track_id="A1", start_frame=0,
             duration_frames=35, gain_db=0.0),
    ]))
    proj.tracks.append(Track(id="A2", type="audio", clips=[
        Clip(id="a2", asset_id="asset_a2", track_id="A2", start_frame=0,
             duration_frames=35, gain_db=8.0),
    ]))
    proj.transitions.append(Transition(id="transition.crossfade", left_clip_id="v1",
                                       right_clip_id="v2", duration_frames=4))
    report_a = creative_qa.run_creative_qa(
        proj,
        background_samples=[{"frame": 5, "rgb": [245, 245, 245]}],
        face_boxes=[{"frame": 10, "bbox": [100, 500, 500, 900]}],
        element_boxes=[{"target_id": "explicit_box", "frame_range": [0, 30],
                        "bbox": [0, 0, 300, 300]},
                       {"target_id": "face_blocker", "frame_range": [0, 30],
                        "bbox": [100, 500, 500, 900]}],
        audio_metrics={"clipped_samples": 3, "peak_dbfs": 0.2,
                       "voice_rms_dbfs": -16.0, "music_rms_dbfs": -8.0,
                       "measurement_source": "supplied_audio_metrics"},
    )
    report_b = creative_qa.run_creative_qa(
        proj,
        background_samples=[{"frame": 5, "rgb": [245, 245, 245]}],
        face_boxes=[{"frame": 10, "bbox": [100, 500, 500, 900]}],
        element_boxes=[{"target_id": "explicit_box", "frame_range": [0, 30],
                        "bbox": [0, 0, 300, 300]},
                       {"target_id": "face_blocker", "frame_range": [0, 30],
                        "bbox": [100, 500, 500, 900]}],
        audio_metrics={"clipped_samples": 3, "peak_dbfs": 0.2,
                       "voice_rms_dbfs": -16.0, "music_rms_dbfs": -8.0,
                       "measurement_source": "supplied_audio_metrics"},
    )
    assert report_a.model_dump() == report_b.model_dump()  # deterministic
    by_cat = {}
    for f in report_a.findings:
        by_cat.setdefault(f.category, []).append(f)
        assert f.severity in ("advisory", "warn")
        assert f.frame is not None and f.timestamp_sec is not None
        assert f.evidence and f.measurements
        assert f.advisory_only is True
    assert "block" not in report_a.summary["by_severity"]
    assert "fail" not in report_a.summary["by_severity"]
    forbidden = {"block", "fail", "error"}
    assert not (set(report_a.summary["by_severity"]) & forbidden)
    assert report_a.technical_qa_separate is True
    assert report_a.auto_edit_performed is False
    assert {"caption_overflow", "caption_readability", "safe_zone",
            "face_obstruction", "shot_pacing", "transition_density",
            "audio_clipping", "audio_balance"} <= set(by_cat)
    assert by_cat["caption_overflow"][0].measurements["max_line_width_px"] > \
        by_cat["caption_overflow"][0].measurements["safe_width_px"]
    assert by_cat["caption_readability"][0].measurements["contrast_ratio"] < 4.5
    assert by_cat["face_obstruction"][0].measurements["overlap_ratio"] > 0.25
    assert by_cat["safe_zone"][0].measurements["total_outside_px"] > 0
    assert any(f.code == "CREATIVE_SHORT_SHOT" for f in by_cat["shot_pacing"])
    assert by_cat["audio_clipping"][0].severity == "warn"
    assert by_cat["audio_balance"][0].severity == "warn"

    # contrast math sanity + clean case produces no contrast finding
    assert creative_qa.contrast_ratio((255, 255, 255), (0, 0, 0)) >= 20.9
    assert creative_qa.contrast_ratio((255, 255, 255), (255, 255, 255)) == 1.0
    clean_proj = Project(
        project_id="clean", revision=1,
        timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=1920, height=1080),
        profile_id="youtube_landscape",
        tracks=[
            Track(id="V1", type="video", clips=[
                Clip(id="v1", asset_id="a", track_id="V1",
                     start_frame=0, duration_frames=60),
            ]),
            Track(id="T1", type="text", clips=[
                Clip(id="cap", asset_id="", track_id="T1",
                     start_frame=0, duration_frames=30,
                     text="OK", style_id="caption.lower_third"),
            ]),
        ],
    )
    clean = creative_qa.run_creative_qa(
        clean_proj,
        background_samples=[{"frame": 5, "rgb": [0, 0, 0]}],
        audio_metrics={"clipped_samples": 0, "peak_dbfs": -3.0,
                       "voice_rms_dbfs": -18.0, "music_rms_dbfs": -20.0},
    )
    cats = {f.category for f in clean.findings}
    assert "caption_readability" not in cats
    assert "audio_clipping" not in cats
    assert "audio_balance" not in cats
    assert "face_obstruction" not in cats  # no face boxes supplied -> no invented finding


def test_p09_creative_qa_separate_from_technical_qa_and_unified_evidence() -> None:
    proj = _project_with_base()
    proj.track("T1").clips[0].text = "Y" * 90
    report = creative_qa.run_creative_qa(
        proj,
        audio_metrics={"clipped_samples": 1, "peak_dbfs": 0.1},
    )
    assert report.findings
    assert report.summary["blocking"] == 0
    assert all(f.severity in ("advisory", "warn") for f in report.findings)
    evidence = creative_qa.findings_as_evidence(report)
    assert evidence and all(item["category"] == "creative" for item in evidence)
    assert {item["severity"] for item in evidence} <= {"warn", "info"}
    # compatible with existing inspect_evidence finding schema
    validated = [EvidenceFinding.model_validate(item) for item in evidence]
    assert all(f.category == "creative" and f.severity in ("warn", "info")
               for f in validated)

    # Technical preflight report is unchanged/separate and not mixed with creative findings.
    from vidcraft.render import qa as technical_qa

    pre = technical_qa.preflight(proj, {}, {})
    assert "blocks" in pre and "warns" in pre
    assert not any("CREATIVE_" in str(msg) for msg in pre.get("warns", []))
    # director action exposes creative QA without adding an MCP tool
    tmp = Path(tempfile.mkdtemp())
    s = _settings(tmp)
    created = create_project(s, "p09-director-qa", "youtube_landscape")
    res = director_impl(
        s,
        DirectorIn(action="creative_qa", project_id=created.project_id,
                   brief={"audio_metrics": {"clipped_samples": 0, "peak_dbfs": 0.3}}),
    )
    assert res["ok"], res
    assert res["data"]["technical_qa_separate"] is True
    assert res["data"]["summary"]["blocking"] == 0
    assert res["data"]["evidence_findings"]


# ---------------------------------------------------------------------------
# Stale cache E2E, cancellation cleanup, parity + telemetry + benchmark helper
# ---------------------------------------------------------------------------


def test_p09_stale_cache_never_served_after_edits(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    trust = TrustStore(tmp_path / "trust.json")
    img_path = tmp_path / "bg.png"
    Image.new("RGB", (320, 180), (30, 90, 150)).save(img_path)
    p = create_project(s, "p09-stale-cache", "youtube_landscape")
    p.canvas.width, p.canvas.height = 320, 180
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    pid = p.project_id
    aid = ingest_local(s, pid, img_path)["asset_id"]
    _patch(s, trust, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "clip_id": "bg", "asset_id": aid,
         "at_frame": 0, "duration_frames": 30},
        {"op": "add_text", "track_id": "T1", "clip_id": "cap", "text": "Hello",
         "start_frame": 0, "duration_frames": 30, "style_id": "caption.lower_third"},
    ], "p09-base")
    rev = load_project(s, pid).revision
    first = preview_tool.preview_impl(
        s, trust, PreviewIn(project_id=pid, revision=rev, frame=5, quality="standard"),
    )
    assert first["ok"], first
    assert first["data"]["cache_hit"] is False
    first_path = Path(first["data"]["path"])
    first_bytes = first_path.read_bytes()
    second = preview_tool.preview_impl(
        s, trust, PreviewIn(project_id=pid, revision=rev, frame=5, quality="standard"),
    )
    assert second["ok"] and second["data"]["cache_hit"] is True
    assert Path(second["data"]["path"]).read_bytes() == first_bytes

    # Edit the caption text: same frame must miss cache and change pixels.
    edit = _patch(s, trust, pid, rev, [
        {"op": "remove_clip", "clip_id": "cap"},
        {"op": "add_text", "track_id": "T1", "clip_id": "cap2", "text": "Changed title",
         "start_frame": 0, "duration_frames": 30, "style_id": "caption.lower_third"},
    ], "p09-edit-cap")
    new_rev = int(edit["revision"])
    third = preview_tool.preview_impl(
        s, trust, PreviewIn(project_id=pid, revision=new_rev, frame=5, quality="standard"),
    )
    assert third["ok"], third
    assert third["data"]["cache_hit"] is False
    assert third["data"]["renderer_telemetry"]["cache_hit"] is False
    third_bytes = Path(third["data"]["path"]).read_bytes()
    assert third_bytes != first_bytes

    # Brand-kit mutation also invalidates the cached frame even without a clip edit.
    proj = load_project(s, pid)
    proj.brand_kit = "kit_red"
    proj.revision += 1
    save_revision(s, proj)
    kit_rev = load_project(s, pid).revision
    fourth = preview_tool.preview_impl(
        s, trust, PreviewIn(project_id=pid, revision=kit_rev, frame=5, quality="standard"),
    )
    assert fourth["ok"] and fourth["data"]["cache_hit"] is False

    # Technical QA + Creative QA still work on the edited revision.
    qa = render_tool.qa_inspect_impl(s, trust, type("Q", (), {
        "project_id": pid, "artifact": "", "profile": "final", "revision": None,
        "scopes": False, "strict": False, "allow_fallbacks": [],
        "commercial": None,
    })())
    assert qa["ok"], qa
    creative = run_project_creative_qa(s, pid, revision=kit_rev, payload={})
    assert creative["technical_qa_separate"] is True
    assert creative["summary"]["blocking"] == 0


def test_p09_renderer_telemetry_and_v1_v2_parity_small_golden_fixture(
    tmp_path: Path,
) -> None:
    s = _settings(tmp_path)
    trust = TrustStore(tmp_path / "trust.json")
    media = tmp_path / "media"
    clip = generate_test_video(
        s, media / "golden_solid.mp4", source="color=c=0x2c5f2d",
        width=320, height=180, fps=30, duration_sec=1.0, tone_hz=None,
    )
    p = create_project(s, "p09-parity", "youtube_landscape")
    p.canvas.width, p.canvas.height = 320, 180
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    pid = p.project_id
    aid = ingest_local(s, pid, clip)["asset_id"]
    _patch(s, trust, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "clip_id": "bg", "asset_id": aid,
         "at_frame": 0, "duration_frames": 30},
        {"op": "add_text", "track_id": "T1", "clip_id": "title", "text": "Golden",
         "start_frame": 0, "duration_frames": 30, "style_id": "caption.lower_third"},
    ], "p09-parity-base")
    rev = load_project(s, pid).revision

    # Compile/plan output includes explicit renderer telemetry.
    compiled = render_tool.render_compile_impl(
        s, RenderCompileIn(project_id=pid, profile="preview", dry_run=True),
    )
    assert compiled["ok"], compiled
    tel = compiled["data"]["renderer_telemetry"]
    assert tel["plan_renderer"] == "v2-ir"
    assert tel["export_renderer"] == "v1-ffmpeg-reference"
    assert tel["preview_renderer_policy"] == "v2-when-supported-v1-fallback"
    assert "fallback_reason" in tel

    # v2 fast preview frame + telemetry.
    v2 = preview_tool.preview_impl(
        s, trust, PreviewIn(project_id=pid, revision=rev, frame=5,
                            quality="full", allow_v1_fallback=False),
    )
    assert v2["ok"], v2
    assert v2["data"]["render_backend"].startswith("v2")
    t2 = v2["data"]["renderer_telemetry"]
    assert t2["path"] == "v2" and t2["fallback_reason"] == ""
    assert t2["renderer"] == v2["data"]["render_backend"]

    # Export through v1 reference backend and compare frame MAE on golden fixture.
    proj = load_project(s, pid)
    meta = get_assets_manifest(s, pid)
    from vidcraft.app.assets import asset_paths
    paths = asset_paths(s, pid)
    assets = {aid: Path(path) for aid, path in paths.items()}
    export_path = tmp_path / "golden_export.mp4"
    ffmpeg_backend.render_project(
        s, proj, assets, export_path, crf=18, preset="ultrafast", asset_meta=meta,
    )
    preview_img = np.asarray(Image.open(v2["data"]["path"]).convert("RGB"), dtype=np.int16)
    cap = cv2.VideoCapture(str(export_path))
    try:
        assert cap.set(cv2.CAP_PROP_POS_FRAMES, 5)
        ok, bgr = cap.read()
        assert ok and bgr is not None
        export_img = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB).astype(np.int16)
    finally:
        cap.release()
    assert export_img.shape == preview_img.shape
    mae = round(float(np.abs(preview_img - export_img).mean()), 3)
    # Honest bound on solid-color + ASS caption parity; no invented exactness claim.
    assert mae < 12.0, mae

    # v1 fallback telemetry: add motion keyframes (v2 lowering refuses) and verify reason.
    _patch(s, trust, pid, rev, [
        {"op": "motion_add", "clip_id": "bg", "property": "x",
         "keyframes": [{"frame": 0, "value": 0.0, "interp": "linear"},
                       {"frame": 10, "value": 10.0, "interp": "linear"}]},
    ], "p09-force-v1")
    fallback_rev = load_project(s, pid).revision
    v1 = preview_tool.preview_impl(
        s, trust, PreviewIn(project_id=pid, revision=fallback_rev, frame=5,
                            quality="draft", allow_v1_fallback=True),
    )
    assert v1["ok"], v1
    assert v1["data"]["render_backend"] == "v1-preview"
    t1 = v1["data"]["renderer_telemetry"]
    assert t1["path"] == "v1"
    assert t1["fallback_reason"]
    assert t1["v2_refusal_code"]

    # Preview render job artifacts carry renderer telemetry additively.
    prev = render_tool.render_preview_impl(s, trust, pid, revision=fallback_rev)
    assert prev["data"]["renderer_telemetry"]["export_renderer"] == "v1-ffmpeg-reference"
    done = _wait_job(s, pid, prev)
    job = done["data"]["job"]
    art_tel = job.get("artifacts", {}).get("renderer_telemetry") or {}
    assert art_tel.get("export_renderer") == "v1-ffmpeg-reference"
    assert "incremental_used" in art_tel


def test_p09_cancel_and_cleanup_no_leaked_child_or_temp_artifacts(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    trust = TrustStore(tmp_path / "trust.json")
    img_a = tmp_path / "a.png"
    img_b = tmp_path / "b.png"
    Image.new("RGB", (320, 180), (80, 30, 30)).save(img_a)
    Image.new("RGB", (320, 180), (30, 30, 80)).save(img_b)
    p = create_project(s, "p09-cancel", "youtube_landscape")
    p.canvas.width, p.canvas.height = 320, 180
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    pid = p.project_id
    aid_a = ingest_local(s, pid, img_a)["asset_id"]
    aid_b = ingest_local(s, pid, img_b)["asset_id"]
    _patch(s, trust, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "clip_id": "a", "asset_id": aid_a,
         "at_frame": 0, "duration_frames": 30},
        {"op": "insert_clip", "track_id": "V1", "clip_id": "b", "asset_id": aid_b,
         "at_frame": 30, "duration_frames": 30},
    ], "p09-cancel-base")
    proj = load_project(s, pid)
    meta = get_assets_manifest(s, pid)
    from vidcraft.app.assets import asset_paths
    assets = {aid: Path(path) for aid, path in asset_paths(s, pid).items()}
    exports = s.project_dir(pid) / "exports"
    exports.mkdir(parents=True, exist_ok=True)
    out = exports / "cancel_direct.mp4"

    # Direct render cancellation when the first child process starts: no
    # partial output, no temp sibling, child killed/reaped, record not complete.
    state = {"hit": False, "proc": None}

    def _on_proc(proc) -> None:
        if proc is not None:
            state["proc"] = proc
            state["hit"] = True

    with pytest.raises(Cancelled):
        ffmpeg_backend.render_project(
            s, proj, assets, out, crf=28, preset="ultrafast", asset_meta=meta,
            on_proc=_on_proc, cancel=lambda: bool(state["hit"]),
        )
    assert not out.exists()
    assert state["proc"] is not None and state["proc"].poll() is not None
    leftovers = [f.name for f in exports.iterdir() if ".tmp-" in f.name or f.name.endswith(".tmp")]
    assert leftovers == []

    # Background job cancellation cleans ctx.on_abort artifacts and records cancelled.
    marker = exports / "worker_temp_cleanup.txt"
    marker.write_text("temp", encoding="utf-8")
    started = {"progress": False}

    def _worker(ctx: job_mgr.JobContext) -> dict:
        ctx.on_abort(lambda: marker.unlink(missing_ok=True))
        ctx.progress("work", 1, 2)
        started["progress"] = True
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and not ctx.cancelled:
            ctx.check()
            time.sleep(0.01)
        ctx.check()
        return {"unexpected": True}

    rec = job_mgr.submit(s, pid, "test.cancel", proj.revision,
                         f"p09-cancel-{time.time_ns()}", 1.0, _worker)
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        snap = job_mgr.get_job(s, pid, rec["job_id"])
        if started["progress"] or snap["status"] in ("completed", "cancelled", "failed"):
            break
        time.sleep(0.01)
    assert started["progress"]
    job_mgr.cancel_job(s, pid, rec["job_id"])
    term = job_mgr.wait_job(s, pid, rec["job_id"], wait_ms=10_000)
    assert term["status"] == "cancelled", term
    assert not marker.exists()
    # No tracked child processes remain for this cancelled job.
    assert rec["job_id"] not in job_mgr._MANAGER._procs


def test_p09_benchmark_comparison_helper_against_p00_baseline() -> None:
    baseline = {
        "benchmark": "bench_creator_baseline",
        "metadata": {"git_commit": "p00", "timestamp_utc": "2026-01-01T00:00:00Z"},
        "mcp_schema": {"tool_count": 42, "total_payload_bytes": 64017},
        "summary_ms": {
            "frame_preview_cold_ms": {"median_ms": 476.20},
            "frame_preview_warm_ms": {"median_ms": 12.63},
            "render_export_cold_ms": {"median_ms": 3661.52},
        },
        "failure_rate_max": 0.0,
    }
    candidate = {
        "benchmark": "bench_creator_baseline",
        "metadata": {"git_commit": "p09", "timestamp_utc": "2026-06-01T00:00:00Z"},
        "mcp_schema": {"tool_count": 42, "total_payload_bytes": 64017},
        "summary_ms": {
            "frame_preview_cold_ms": {"median_ms": 450.0},
            "frame_preview_warm_ms": {"median_ms": 10.0},
            "render_export_cold_ms": {"median_ms": 3900.0},
        },
        "failure_rate_max": 0.0,
    }
    diff = compare_reports(baseline, candidate)
    m = diff["metrics"]
    assert m["frame_preview_cold_ms"]["delta_ms"] == -26.2
    assert m["frame_preview_cold_ms"]["improved"] is True
    assert m["render_export_cold_ms"]["improved"] is False
    assert m["frame_preview_warm_ms"]["direction"] == "lower_is_better"
    assert diff["schema"]["tool_count"]["delta"] == 0
    # Missing metrics are reported explicitly, never invented as zero.
    partial = compare_reports(
        baseline,
        {"benchmark": "bench_creator_baseline",
         "summary_ms": {"frame_preview_cold_ms": {"median_ms": 500.0}}},
    )
    assert partial["metrics"]["frame_preview_cold_ms"]["delta_ms"] == 23.8
    assert "render_export_cold_ms" in partial["missing_metrics"]

def test_p09_audio_parity_clean_vs_incremental_small_fixture(tmp_path: Path) -> None:
    """Small V1 clean vs incremental audio-bed parity (real FFmpeg, no browser)."""
    from vidcraft.app.assets import asset_paths
    from vidcraft.media import audio_dsp

    s = _settings(tmp_path)
    media = tmp_path / "media"
    media.mkdir()
    img_a = media / "a.png"
    img_b = media / "b.png"
    Image.new("RGB", (320, 180), (90, 40, 30)).save(img_a)
    Image.new("RGB", (320, 180), (30, 40, 90)).save(img_b)
    tone = generate_audio_tone(media / "tone.wav", duration_sec=2.0, freq_hz=440.0)
    p = create_project(s, "p09-audio-parity", "youtube_landscape")
    p.canvas.width, p.canvas.height = 320, 180
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    pid = p.project_id
    aid_a = ingest_local(s, pid, img_a)["asset_id"]
    aid_b = ingest_local(s, pid, img_b)["asset_id"]
    aid_a1 = ingest_local(s, pid, tone)["asset_id"]
    trust = TrustStore(tmp_path / "trust.json")
    _patch(s, trust, pid, p.revision, [
        {"op": "insert_clip", "track_id": "V1", "clip_id": "v0", "asset_id": aid_a,
         "at_frame": 0, "duration_frames": 30},
        {"op": "insert_clip", "track_id": "V1", "clip_id": "v1", "asset_id": aid_b,
         "at_frame": 30, "duration_frames": 30},
        {"op": "insert_clip", "track_id": "A1", "clip_id": "a0", "asset_id": aid_a1,
         "at_frame": 0, "duration_frames": 60},
    ], "p09-audio-parity")
    proj = load_project(s, pid)
    meta = get_assets_manifest(s, pid)
    assets = {aid: Path(path) for aid, path in asset_paths(s, pid).items()}
    clean = tmp_path / "clean.mp4"
    inc = tmp_path / "inc.mp4"
    ffmpeg_backend.render_project(
        s, proj, assets, clean, crf=24, preset="ultrafast", asset_meta=meta,
        incremental=False,
    )
    rec: dict = {}
    ffmpeg_backend.render_project(
        s, proj, assets, inc, crf=24, preset="ultrafast", asset_meta=meta,
        incremental=True, record=rec,
    )
    assert rec["incremental"]["used"] is True
    clean_pcm, sr = audio_dsp.decode_mono(s, clean, sr=48000)
    inc_pcm, _ = audio_dsp.decode_mono(s, inc, sr=48000)
    n = min(len(clean_pcm), len(inc_pcm))
    assert sr == 48000 and n > 48000
    mae = float(np.abs(clean_pcm[:n] - inc_pcm[:n]).mean())
    rms = float(np.sqrt(np.mean(clean_pcm[:n].astype(np.float64) ** 2)))
    assert rms > 0.05
    assert mae < 0.02, mae


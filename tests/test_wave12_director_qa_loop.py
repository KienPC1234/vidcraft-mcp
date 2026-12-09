"""Wave 12 W12-09: Director projected post-edit preflight, post_edit_qa, creative review, and E2E QA loop."""
from __future__ import annotations

import json
import subprocess
import zipfile
from pathlib import Path

from PIL import Image
from pydantic import ValidationError
import pytest

from vidcraft.app.assets import get_assets_manifest, ingest_local, save_assets_manifest
from vidcraft.app.director_revision import CreativeReviewIn, load_creative_reviews
from vidcraft.app.projects import create_project
from vidcraft.codevideo.build import build_module
from vidcraft.codevideo.runtime import probe_render
from vidcraft.codevideo.trust import TrustStore
from vidcraft.mcp.contracts import (
    DirectorIn,
    EditPlanIn,
    MaintainIn,
    PatchIn,
    PreviewIn,
)
from vidcraft.mcp.tools.director import director_impl
from vidcraft.mcp.tools.edit_plan import edit_plan_impl
from vidcraft.mcp.tools.preview import preview_impl
from vidcraft.mcp.tools.project import project_maintain_impl
from vidcraft.mcp.tools.render import render_export_impl
from vidcraft.mcp.tools.timeline import job_get_impl, timeline_get_impl, timeline_patch_impl
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision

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
    duration_sec: float = 1.5,
    tone_hz: int = 440,
) -> Path:
    cmd = [
        settings.ffmpeg_bin, "-y", "-v", "error",
        "-f", "lavfi", "-i", f"color=c={color}:size={W}x{H}:rate={FPS_NUM}:duration={duration_sec}",
        "-f", "lavfi", "-i", f"sine=frequency={tone_hz}:sample_rate=48000:duration={duration_sec}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
        "-c:a", "aac", "-shortest",
        str(dest),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, shell=False)
    assert proc.returncode == 0, proc.stderr[-500:]
    return dest


def _make_png(dest: Path, color: tuple[int, int, int]) -> Path:
    Image.new("RGB", (W, H), color).save(dest)
    return dest


def _build_badge_vcm(settings: Settings, src_dir: Path, project_id: str, trust: TrustStore) -> tuple[str, str]:
    (src_dir / "src").mkdir(parents=True, exist_ok=True)
    module_id = "org.vidcraft.tests.w12_director_badge"
    (src_dir / "manifest.json").write_text(json.dumps({
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": module_id,
        "version": "1.0.0",
        "runtime": {
            "type": "browser-html",
            "entry": "index.html",
            "seek_api": "window.VidCraft.seek",
            "deterministic": True,
            "offline": True,
        },
        "canvas": {
            "width": W,
            "height": H,
            "fps": {"num": FPS_NUM, "den": FPS_DEN},
            "duration_frames": 90,
            "alpha_mode": "straight",
            "background": "transparent",
        },
        "entrypoints": [{
            "id": "overlay",
            "role": "overlay",
            "entry": "index.html",
            "input_ports": [{"name": "badgeText", "type": "text", "required": False}],
            "output_ports": [{"name": "rgba", "type": "video_frame"}],
        }],
        "license": "Apache-2.0",
    }), encoding="utf-8")
    (src_dir / "index.html").write_text(
        """<!doctype html>
<html>
<head><meta charset="utf-8">
<style>
html, body { margin: 0; width: 100%; height: 100%; background: transparent; overflow: hidden; }
#badge {
  position: absolute; top: 12px; right: 12px;
  padding: 8px 14px; border-radius: 6px;
  font: bold 20px sans-serif; color: #ffffff;
}
</style>
</head>
<body>
<div id="badge">INIT</div>
<script>
window.VidCraft = {
    seek: function(_frame) {
    var el = document.getElementById("badge");
    var p = window.__VCM_PROPS__ || {};
    var text = p.badgeText ? String(p.badgeText) : "INIT";
    el.textContent = text;
    el.style.background = text === "REV2" ? "#00aa44" : "#cc2222";
  }
};
</script>
</body>
</html>""",
        encoding="utf-8",
    )
    built = build_module(settings, src_dir, project_id=project_id, retain_source=True)
    trust.approve(built["sha256"], level="local", package_id=module_id)
    return module_id, f"sha256:{built['sha256']}"


def test_revision_plan_catches_projected_post_edit_defects_before_commit(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    trust = TrustStore(tmp_path / "trust.json")
    proj = create_project(s, "projected-qa", "youtube_landscape")
    proj.canvas.width, proj.canvas.height = W, H
    save_revision(s, proj)
    pid = proj.project_id

    still = ingest_local(s, pid, _make_png(tmp_path / "still.png", (30, 80, 140)))["asset_id"]
    short_cmd = [
        s.ffmpeg_bin, "-y", "-v", "error",
        "-f", "lavfi", "-i", f"color=c=green:size={W}x{H}:rate={FPS_NUM}:duration=1.0",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
        str(tmp_path / "short.mp4"),
    ]
    assert subprocess.run(short_cmd, capture_output=True, text=True, timeout=60, shell=False).returncode == 0
    short_vid = ingest_local(s, pid, tmp_path / "short.mp4")["asset_id"]
    manifest = get_assets_manifest(s, pid)
    manifest[still]["license_status"] = "ALLOWED"
    manifest[short_vid]["license_status"] = "ALLOWED"
    save_assets_manifest(s, pid, manifest)

    # Commit clean baseline at revision 2 (30f still).
    commit = timeline_patch_impl(
        s,
        trust,
        PatchIn(
            project_id=pid,
            base_revision=1,
            request_id="baseline-still",
            ops=[{
                "op": "insert_clip",
                "track_id": "V1",
                "clip_id": "base_still",
                "asset_id": still,
                "at_frame": 0,
                "duration_frames": 30,
            }],
        ),
    )
    assert commit["ok"], commit

    # Propose adding a clip whose duration (90f) exceeds the 30f video handle.
    planned = director_impl(
        s,
        DirectorIn(
            action="revision_plan",
            project_id=pid,
            base_revision=2,
            request_id="bad-handle-proposal",
            ops=[{
                "op": "insert_clip",
                "track_id": "V1",
                "clip_id": "too_long_clip",
                "asset_id": short_vid,
                "at_frame": 30,
                "duration_frames": 90,
            }],
        ),
        trust_store=trust,
    )
    assert planned["ok"], planned
    data = planned["data"]
    # Disk project must remain untouched at revision 2.
    assert load_project(s, pid).revision == 2
    assert data["assessment_scope"] == "base_and_projected_revision"
    assert data["impact_is_provisional"] is False
    assert data["post_edit_preflight"]["ok"] is False

    introduced = data["introduced_findings"]
    assert len(introduced) >= 1
    handle_finding = next(f for f in introduced if f["code"] == "SOURCE_HANDLE_SHORT")
    assert handle_finding["severity"] == "block"
    assert handle_finding["revision"] == 3
    assert handle_finding["time_range"] == [30, 120]
    assert handle_finding["affected_layer"] == "V1/too_long_clip"
    assert handle_finding["revalidation_required"] is True
    assert handle_finding["suggested_correction"]
    assert any(f["code"] == "SOURCE_HANDLE_SHORT" for f in data["technical_findings"])

    # Now propose a valid 24f insert; no defects introduced.
    clean = director_impl(
        s,
        DirectorIn(
            action="revision_plan",
            project_id=pid,
            base_revision=2,
            request_id="clean-handle-proposal",
            ops=[{
                "op": "insert_clip",
                "track_id": "V1",
                "clip_id": "good_clip",
                "asset_id": short_vid,
                "at_frame": 30,
                "duration_frames": 24,
            }],
        ),
        trust_store=trust,
    )
    assert clean["ok"], clean
    assert clean["data"]["post_edit_preflight"]["ok"] is True
    assert clean["data"]["introduced_findings"] == []

    # Propose image_adjust polygon masked_tone on still -> MASK_POLYGON_VIDEO_IGNORED caught
    # in projected post_edit_preflight without mutating disk assets.json!
    assets_file = s.project_dir(pid) / ".vidcraft" / "assets.json"
    assets_before = assets_file.read_text(encoding="utf-8")
    poly_plan = director_impl(
        s,
        DirectorIn(
            action="revision_plan",
            project_id=pid,
            base_revision=2,
            request_id="polygon-mask-proposal",
            ops=[{
                "op": "image_adjust",
                "asset_id": still,
                "operations": [{
                    "op": "masked_tone",
                    "params": {
                        "shape": "polygon",
                        "points": [[0.1, 0.1], [0.9, 0.1], [0.5, 0.9]],
                        "effect": "darken",
                        "value": 0.5,
                        "feather_px": 10,
                    },
                }],
                "apply_mode": "append",
            }],
        ),
        trust_store=trust,
    )
    assert poly_plan["ok"], poly_plan
    assert assets_file.read_text(encoding="utf-8") == assets_before
    assert load_project(s, pid).revision == 2
    assert poly_plan["data"]["post_edit_preflight"]["ok"] is False
    poly_finding = next(
        f for f in poly_plan["data"]["introduced_findings"]
        if f["code"] == "MASK_POLYGON_VIDEO_IGNORED"
    )
    assert poly_finding["severity"] == "block"
    assert poly_finding["revision"] == 3
    assert poly_finding["affected_layer"] == "V1/base_still"
    assert poly_finding["time_range"] == [0, 30]


def test_post_edit_qa_region_diff_track_order_audio_policies_and_outside_artifact_policy(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    trust = TrustStore(tmp_path / "trust.json")
    proj = create_project(s, "region-diff-policy", "youtube_landscape")
    pid = proj.project_id

    img_a = ingest_local(s, pid, _make_png(tmp_path / "a.png", (10, 20, 30)))["asset_id"]
    img_b = ingest_local(s, pid, _make_png(tmp_path / "b.png", (40, 50, 60)))["asset_id"]
    vid_a = ingest_local(
        s, pid, _make_solid_mp4(s, tmp_path / "audio_a.mp4", "red", duration_sec=1.0, tone_hz=440),
    )["asset_id"]
    manifest = get_assets_manifest(s, pid)
    for aid in (img_a, img_b, vid_a):
        manifest[aid]["license_status"] = "ALLOWED"
    save_assets_manifest(s, pid, manifest)

    # r1 -> r2: baseline tracks V1, A1, O1, O2 with clips
    c2 = timeline_patch_impl(
        s,
        trust,
        PatchIn(
            project_id=pid,
            base_revision=1,
            request_id="setup-tracks",
            ops=[
                {"op": "insert_clip", "track_id": "V1", "clip_id": "v_base", "asset_id": img_a, "at_frame": 0, "duration_frames": 30},
                {"op": "insert_clip", "track_id": "A1", "clip_id": "a_voice", "asset_id": vid_a, "at_frame": 0, "duration_frames": 30},
                {"op": "add_track", "track_id": "O1", "type": "overlay"},
                {"op": "add_track", "track_id": "O2", "type": "overlay"},
                {"op": "insert_clip", "track_id": "O1", "clip_id": "ov1", "asset_id": img_a, "at_frame": 0, "duration_frames": 15},
                {"op": "insert_clip", "track_id": "O2", "clip_id": "ov2", "asset_id": img_b, "at_frame": 15, "duration_frames": 15},
            ],
        ),
    )
    assert c2["ok"], c2

    # r2 -> r3: move_track O2 before O1, plus set_ducking and set_loudness
    c3 = timeline_patch_impl(
        s,
        trust,
        PatchIn(
            project_id=pid,
            base_revision=2,
            request_id="reorder-and-audio-policy",
            ops=[
                {"op": "move_track", "track_id": "O2", "before_track_id": "O1"},
                {"op": "set_ducking", "voice_track": "A1", "music_tracks": ["A1"], "threshold_db": -18.0},
                {"op": "set_loudness", "target_lufs": -16.0, "true_peak": -1.5, "mode": "single"},
            ],
        ),
    )
    assert c3["ok"], c3

    qa = director_impl(
        s,
        DirectorIn(action="post_edit_qa", project_id=pid, revision=3, previous_revision=2),
        trust_store=trust,
    )
    assert qa["ok"], qa
    diff = qa["data"]["region_diff"]
    assert diff["track_order_changed"] is True
    assert set(diff["project_policies_changed"]) == {"audio_duck", "audio_loudness"}
    assert {"O1", "O2", "A1"}.issubset(set(diff["changed_tracks"]))
    assert "V1" in diff["unchanged_tracks"]
    assert diff["changed_ranges"] == [[0, 30]]

    # Outside-root artifact must fail with POLICY.
    outside = Path("/etc/passwd")
    denied = director_impl(
        s,
        DirectorIn(action="post_edit_qa", project_id=pid, revision=3, artifact=str(outside)),
        trust_store=trust,
    )
    assert not denied["ok"]
    assert denied["error"]["code"] == "POLICY"


def test_revision_plan_conflict_and_request_id_idempotency(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    trust = TrustStore(tmp_path / "trust.json")
    proj = create_project(s, "idem-conflict", "youtube_landscape")
    pid = proj.project_id
    still = ingest_local(s, pid, _make_png(tmp_path / "s.png", (90, 90, 90)))["asset_id"]

    req = DirectorIn(
        action="revision_plan",
        project_id=pid,
        base_revision=1,
        request_id="req-idem-1",
        ops=[{
            "op": "insert_clip",
            "track_id": "V1",
            "clip_id": "clip_1",
            "asset_id": still,
            "at_frame": 0,
            "duration_frames": 30,
        }],
    )
    first = director_impl(s, req, trust_store=trust)
    second = director_impl(s, req, trust_store=trust)
    assert first["ok"] and second["ok"]
    assert first["data"]["proposed_patch"] == second["data"]["proposed_patch"]
    assert load_project(s, pid).revision == 1

    committed = timeline_patch_impl(s, trust, PatchIn.model_validate(first["data"]["proposed_patch"]))
    assert committed["ok"], committed
    assert committed["revision"] == 2

    # Stale base_revision returns CONFLICT.
    stale = director_impl(s, req, trust_store=trust)
    assert not stale["ok"]
    assert stale["error"]["code"] == "CONFLICT"

    # Reusing already-committed request_id on current revision returns IDEMPOTENCY_CONFLICT.
    reused = director_impl(
        s,
        req.model_copy(update={"base_revision": 2}),
        trust_store=trust,
    )
    assert not reused["ok"]
    assert reused["error"]["code"] == "IDEMPOTENCY_CONFLICT"


def test_attach_creative_review_persists_and_never_overrides_technical_qa(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    trust = TrustStore(tmp_path / "trust.json")
    proj = create_project(s, "creative-sep", "youtube_landscape")
    pid = proj.project_id

    # CreativeReviewIn schema enforcement (extra=forbid, non-blank reviewer, <=16 frame_refs).
    with pytest.raises(ValidationError):
        CreativeReviewIn(reviewer="   ", verdict="approved")
    with pytest.raises(ValidationError):
        CreativeReviewIn(reviewer="alice", verdict="approved", unexpected="nope")  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        CreativeReviewIn(reviewer="alice", verdict="comment", frame_refs=[f"f{i}" for i in range(17)])
    with pytest.raises(ValidationError):
        CreativeReviewIn(reviewer="alice", verdict="comment", notes="x" * 2001)
    with pytest.raises(ValidationError):
        CreativeReviewIn(reviewer="alice", verdict="comment", frame_refs=["x" * 257])
    with pytest.raises(ValidationError):
        CreativeReviewIn(reviewer="alice", verdict="comment", frame_refs=[""])

    bad_call = director_impl(
        s,
        DirectorIn(
            action="attach_creative_review",
            project_id=pid,
            creative_review={"reviewer": "alice", "verdict": "approved", "bogus": 1},
        ),
        trust_store=trust,
    )
    assert not bad_call["ok"]
    assert bad_call["error"]["code"] == "SCHEMA"

    # Empty project fails deterministic technical preflight (EMPTY_PROJECT/EMPTY_TIMELINE).
    # Attaching a subjective "approved" creative review must persist, yet ready_for_export stays False.
    attached = director_impl(
        s,
        DirectorIn(
            action="attach_creative_review",
            project_id=pid,
            revision=1,
            creative_review={
                "reviewer": "lead-director",
                "verdict": "approved",
                "composition": "good",
                "pacing": "good",
                "typography": "clean",
                "relevance": "high",
                "pronunciation": "clear",
                "notes": "Looks great subjectively",
                "frame_refs": ["vidcraft://frames/sample/f0.png"],
            },
        ),
        trust_store=trust,
    )
    assert attached["ok"], attached
    reviews_file = s.project_dir(pid) / "meta" / "creative_reviews.json"
    assert reviews_file.is_file()
    stored = json.loads(reviews_file.read_text(encoding="utf-8"))
    assert len(stored["reviews"]) == 1
    assert stored["reviews"][0]["kind"] == "subjective_creative_review"
    assert stored["reviews"][0]["revision"] == 1
    assert stored["reviews"][0]["created_at"]

    qa = director_impl(
        s,
        DirectorIn(action="post_edit_qa", project_id=pid, revision=1),
        trust_store=trust,
    )
    assert qa["ok"], qa
    assert len(qa["data"]["creative_reviews"]) == 1
    assert qa["data"]["creative_reviews"][0]["verdict"] == "approved"
    assert qa["data"]["preflight"]["ok"] is False
    assert qa["data"]["ready_for_export"] is False
    assert qa["data"]["review_token"] is None

    # Verify bounded persistence (last 100 entries).
    for idx in range(105):
        res = director_impl(
            s,
            DirectorIn(
                action="attach_creative_review",
                project_id=pid,
                creative_review={"reviewer": f"rev-{idx}", "verdict": "comment", "notes": f"n-{idx}"},
            ),
            trust_store=trust,
        )
        assert res["ok"], res
    bounded = json.loads(reviews_file.read_text(encoding="utf-8"))["reviews"]
    assert len(bounded) == 100
    assert bounded[0]["reviewer"] == "rev-5"
    assert bounded[-1]["reviewer"] == "rev-104"


def test_full_director_two_revision_post_edit_qa_loop(tmp_path: Path) -> None:
    """Full MCP loop:
    BRIEF -> APPLY -> PREVIEW -> POST_EDIT_QA -> REVISE #1 -> RE-PREVIEW -> POST_EDIT_QA
    -> REVISE #2 (VCM/caption tweak) -> RE-PREVIEW -> POST_EDIT_QA -> ATTACH_CREATIVE_REVIEW
    -> EXPORT (validated review_token + ffprobe) -> ZIP HANDOFF & RESTORE.
    """
    if not probe_render().get("configured"):
        pytest.skip("managed Chromium browser required for VCM overlay E2E")

    s = _settings(tmp_path)
    trust = TrustStore(tmp_path / "trust.json")
    proj = create_project(s, "w12-qa-loop", "youtube_landscape")
    proj.canvas.width, proj.canvas.height = W, H
    proj.timebase.fps_num, proj.timebase.fps_den = FPS_NUM, FPS_DEN
    save_revision(s, proj)
    pid = proj.project_id

    shot_a = ingest_local(
        s, pid, _make_solid_mp4(s, tmp_path / "shot_a.mp4", "red", duration_sec=1.5, tone_hz=440),
    )["asset_id"]
    shot_b = ingest_local(
        s, pid, _make_solid_mp4(s, tmp_path / "shot_b.mp4", "blue", duration_sec=1.5, tone_hz=880),
    )["asset_id"]
    manifest = get_assets_manifest(s, pid)
    manifest[shot_a]["license_status"] = "ALLOWED"
    manifest[shot_b]["license_status"] = "ALLOWED"
    save_assets_manifest(s, pid, manifest)

    vcm_id, vcm_hash = _build_badge_vcm(s, tmp_path / "badge_vcm", pid, trust)

    # 1. BRIEF (edit_plan compile)
    brief = {
        "goal": "Two-shot commercial-ready demo with targeted caption & VCM badge",
        "lang": "en",
        "target_duration_frames": 60,
        "aspect": "16:9",
        "footage": [
            {"asset_id": shot_a, "label": "shot_a"},
            {"asset_id": shot_b, "label": "shot_b"},
        ],
        "captions": [
            {"text": "Intro Beat", "start_frame": 0, "duration_frames": 30, "lang": "en"},
            {"text": "Feature Callout", "start_frame": 30, "duration_frames": 30, "lang": "en"},
        ],
    }
    compiled = edit_plan_impl(EditPlanIn(action="compile", brief=brief, asset_ids=list(manifest)))
    assert compiled["ok"], compiled
    layout_ops = compiled["data"]["edl"]["layout_ops"]

    # Identify caption 1 id deterministically and inject an unresolved font + VCM overlay on [30, 60).
    t1_ops = [op for op in layout_ops if op.get("op") == "add_text"]
    assert len(t1_ops) == 2
    t1_ops[0]["clip_id"] = "cap_0"
    t1_ops[1]["clip_id"] = "cap_1"

    initial_ops = [
        *layout_ops,
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {
            "op": "add_vcm_clip",
            "clip_id": "vcm_badge",
            "track_id": "O1",
            "module_id": vcm_id,
            "module_hash": vcm_hash,
            "entrypoint": "overlay",
            "at_frame": 30,
            "duration_frames": 30,
            "props": {"badgeText": "V1"},
        },
        # Intentional recoverable technical defect on region [30, 60): unresolved caption font.
        {"op": "set_caption_font", "clip_id": "cap_1", "family": "NonExistentFont_W12"},
    ]

    # 2. APPLY -> rev 2
    applied = timeline_patch_impl(
        s,
        trust,
        PatchIn(project_id=pid, base_revision=1, request_id="apply-initial", ops=initial_ops),
    )
    assert applied["ok"], applied
    assert applied["revision"] == 2

    # 3. PREVIEW baseline at rev 2 (unrelated frame 10 in [0, 30), target frame 45 in [30, 60))
    prev_r2_f10 = preview_impl(
        s, trust, PreviewIn(project_id=pid, revision=2, frame=10, quality="standard", debug=True),
    )
    assert prev_r2_f10["ok"], prev_r2_f10

    # 4. POST_EDIT_QA at rev 2 -> catches FONT_CLIP_UNRESOLVED on T1/cap_1 [30, 60)
    qa_r2 = director_impl(
        s,
        DirectorIn(action="post_edit_qa", project_id=pid, revision=2, sample_frames=[10, 45]),
        trust_store=trust,
    )
    assert qa_r2["ok"], qa_r2
    assert qa_r2["data"]["ready_for_export"] is False
    assert qa_r2["data"]["review_token"] is None
    assert qa_r2["data"]["preflight"]["ok"] is False
    font_finding = next(f for f in qa_r2["data"]["technical_findings"] if f["code"] == "FONT_CLIP_UNRESOLVED")
    assert font_finding["severity"] == "block"
    assert font_finding["time_range"] == [30, 60]
    assert font_finding["affected_layer"] == "T1/cap_1"
    r2_samples = {sample["frame"]: sample for sample in qa_r2["data"]["preview_samples"]}
    assert len(r2_samples) == 2
    assert all(not sample["stale"] and sample["sha256"] for sample in r2_samples.values())
    r2_f10_sha = r2_samples[10]["sha256"]
    r2_f45_sha = r2_samples[45]["sha256"]

    # Out-of-range sample_frames fails cleanly with SCHEMA.
    bad_sample = director_impl(
        s,
        DirectorIn(action="post_edit_qa", project_id=pid, revision=2, sample_frames=[999]),
        trust_store=trust,
    )
    assert not bad_sample["ok"]
    assert bad_sample["error"]["code"] == "SCHEMA"

    # 5. REVISE #1 (via revision_plan + timeline_patch): fix cap_1 font -> rev 3
    rev1_plan = director_impl(
        s,
        DirectorIn(
            action="revision_plan",
            project_id=pid,
            base_revision=2,
            request_id="revise-1-fix-font",
            ops=[{"op": "set_caption_font", "clip_id": "cap_1", "family": ""}],
        ),
        trust_store=trust,
    )
    assert rev1_plan["ok"], rev1_plan
    assert rev1_plan["data"]["post_edit_preflight"]["ok"] is True
    assert any(f["code"] == "FONT_CLIP_UNRESOLVED" for f in rev1_plan["data"]["resolved_findings"])
    assert rev1_plan["data"]["introduced_findings"] == []

    rev1_commit = timeline_patch_impl(
        s, trust, PatchIn.model_validate(rev1_plan["data"]["proposed_patch"]),
    )
    assert rev1_commit["ok"], rev1_commit
    assert rev1_commit["revision"] == 3

    # 6. RE-PREVIEW + POST_EDIT_QA at rev 3 (diff against rev 2)
    reprev_r3_f45 = preview_impl(
        s, trust, PreviewIn(project_id=pid, revision=3, frame=45, quality="standard", debug=True),
    )
    assert reprev_r3_f45["ok"], reprev_r3_f45
    qa_r3 = director_impl(
        s,
        DirectorIn(
            action="post_edit_qa",
            project_id=pid,
            revision=3,
            previous_revision=2,
            sample_frames=[10, 45],
        ),
        trust_store=trust,
    )
    assert qa_r3["ok"], qa_r3
    assert qa_r3["data"]["ready_for_export"] is True
    rev3_token = qa_r3["data"]["review_token"]
    assert rev3_token
    diff_r3 = qa_r3["data"]["region_diff"]
    assert diff_r3["changed_ranges"] == [[30, 60]]
    assert [c["clip_id"] for c in diff_r3["changed_clips"]] == ["cap_1"]
    assert "cap_0" in [c["clip_id"] for c in diff_r3["unchanged_clips"]]
    assert "vcm_badge" in [c["clip_id"] for c in diff_r3["unchanged_clips"]]
    r3_samples = {sample["frame"]: sample for sample in qa_r3["data"]["preview_samples"]}
    # Frame 10 (unrelated region [0, 30)) remains byte-identical across rev 2 -> rev 3.
    assert r3_samples[10]["sha256"] == r2_f10_sha
    r3_f45_sha = r3_samples[45]["sha256"]

    # 7. REVISE #2 (VCM badge props tweak on [30, 60)): V1 -> REV2 -> rev 4
    rev2_plan = director_impl(
        s,
        DirectorIn(
            action="revision_plan",
            project_id=pid,
            base_revision=3,
            request_id="revise-2-vcm-badge",
            ops=[{"op": "set_vcm_props", "clip_id": "vcm_badge", "props": {"badgeText": "REV2"}}],
        ),
        trust_store=trust,
    )
    assert rev2_plan["ok"], rev2_plan
    assert rev2_plan["data"]["post_edit_preflight"]["ok"] is True

    rev2_commit = timeline_patch_impl(
        s, trust, PatchIn.model_validate(rev2_plan["data"]["proposed_patch"]),
    )
    assert rev2_commit["ok"], rev2_commit
    assert rev2_commit["revision"] == 4

    # 8. RE-PREVIEW + POST_EDIT_QA at rev 4 (diff against rev 3)
    reprev_r4_f45 = preview_impl(
        s, trust, PreviewIn(project_id=pid, revision=4, frame=45, quality="standard", debug=True),
    )
    assert reprev_r4_f45["ok"], reprev_r4_f45
    qa_r4 = director_impl(
        s,
        DirectorIn(
            action="post_edit_qa",
            project_id=pid,
            revision=4,
            previous_revision=3,
            sample_frames=[10, 45],
        ),
        trust_store=trust,
    )
    assert qa_r4["ok"], qa_r4
    assert qa_r4["data"]["ready_for_export"] is True
    rev4_token = qa_r4["data"]["review_token"]
    assert rev4_token and rev4_token != rev3_token
    diff_r4 = qa_r4["data"]["region_diff"]
    assert diff_r4["changed_ranges"] == [[30, 60]]
    assert [c["clip_id"] for c in diff_r4["changed_clips"]] == ["vcm_badge"]
    assert "cap_0" in [c["clip_id"] for c in diff_r4["unchanged_clips"]]
    r4_samples = {sample["frame"]: sample for sample in qa_r4["data"]["preview_samples"]}
    # Unrelated region [0, 30) STILL byte-identical!
    assert r4_samples[10]["sha256"] == r2_f10_sha
    # Intended region [30, 60) visibly updated in Chromium VCM render!
    assert r4_samples[45]["sha256"] != r3_f45_sha
    assert r4_samples[45]["sha256"] != r2_f45_sha

    # Stale rev3_token must be rejected for rev 4 export.
    stale_export = render_export_impl(
        s, trust, pid, strict=True, revision=4, review_token=rev3_token, resolution="320x180",
    )
    assert not stale_export["ok"]
    assert stale_export["error"]["code"] == "CONFLICT"

    # 9. ATTACH_CREATIVE_REVIEW at rev 4
    review_res = director_impl(
        s,
        DirectorIn(
            action="attach_creative_review",
            project_id=pid,
            revision=4,
            creative_review={
                "reviewer": "director-agent",
                "verdict": "approved",
                "composition": "clean upper-right badge placement",
                "pacing": "2s two-shot cut",
                "typography": "legible lower-third captions",
                "relevance": "matches product brief",
                "notes": "Approved after two QA-verified revisions",
                "frame_refs": [r4_samples[10]["image_uri"], r4_samples[45]["image_uri"]],
            },
        ),
        trust_store=trust,
    )
    assert review_res["ok"], review_res

    qa_final_pre = director_impl(
        s,
        DirectorIn(action="post_edit_qa", project_id=pid, revision=4),
        trust_store=trust,
    )
    assert qa_final_pre["ok"], qa_final_pre
    assert qa_final_pre["data"]["ready_for_export"] is True
    assert len(qa_final_pre["data"]["creative_reviews"]) == 1
    assert qa_final_pre["data"]["creative_reviews"][0]["verdict"] == "approved"

    # 10. EXPORT with validated review_token + ffprobe + post_export QA
    exported = render_export_impl(
        s,
        trust,
        pid,
        strict=True,
        revision=4,
        review_token=rev4_token,
        resolution="320x180",
    )
    assert exported["ok"], exported
    done = job_get_impl(s, pid, exported["data"]["job_id"], wait_ms=60000)
    assert done["ok"], done
    job = done["data"]["job"]
    assert job["status"] == "completed", job
    export_path = Path(job["artifacts"]["export"])
    assert export_path.is_file()

    probe = json.loads(
        subprocess.run(
            [
                s.ffprobe_bin, "-v", "error", "-show_format", "-show_streams",
                "-count_frames", "-of", "json", str(export_path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
            shell=False,
            check=True,
        ).stdout
    )
    vstream = next(st for st in probe["streams"] if st["codec_type"] == "video")
    assert int(vstream["width"]) == W
    assert int(vstream["height"]) == H
    assert int(vstream["nb_read_frames"]) == 60

    qa_post_export = director_impl(
        s,
        DirectorIn(action="post_edit_qa", project_id=pid, revision=4, artifact=str(export_path)),
        trust_store=trust,
    )
    assert qa_post_export["ok"], qa_post_export
    assert qa_post_export["data"]["post_export"]["ok"] is True
    assert qa_post_export["data"]["post_export"]["blocks"] == []
    assert qa_post_export["data"]["ready_for_export"] is True

    # 11. ZIP HANDOFF & RESTORE
    zip_dest = tmp_path / "w12_director_handoff.zip"
    pkg = project_maintain_impl(
        s,
        MaintainIn(project_id=pid, action="package", base_revision=4, dest=str(zip_dest)),
    )
    assert pkg["ok"], pkg
    assert zip_dest.is_file()

    restored_ws = tmp_path / "restored_ws"
    restored_ws.mkdir()
    restored_settings = Settings(data_dir=restored_ws, allowed_roots=(tmp_path.resolve(),))
    with zipfile.ZipFile(zip_dest) as zf:
        assert zf.testzip() is None
        names = set(zf.namelist())
        assert "vidcraft-handoff.json" in names
        assert "meta/creative_reviews.json" in names
        handoff = json.loads(zf.read("vidcraft-handoff.json"))
        assert handoff["root_project_id"] == pid
        assert handoff["projects"][pid]["revision"] == 4
        extract_root = (
            restored_settings.project_dir(pid)
            if handoff["layout"] == "project"
            else restored_settings.data_dir
        )
        extract_root.mkdir(parents=True, exist_ok=True)
        zf.extractall(extract_root)

    restored_project = load_project(restored_settings, pid)
    assert restored_project.revision == 4
    restored_timeline = timeline_get_impl(restored_settings, pid, summary=True)
    assert restored_timeline["ok"], restored_timeline
    restored_reviews = load_creative_reviews(restored_settings, pid, revision=4)
    assert len(restored_reviews) == 1
    assert restored_reviews[0]["verdict"] == "approved"
    restored_qa = director_impl(
        restored_settings,
        DirectorIn(action="post_edit_qa", project_id=pid, revision=4),
        trust_store=trust,
    )
    assert restored_qa["ok"], restored_qa
    assert restored_qa["data"]["ready_for_export"] is True

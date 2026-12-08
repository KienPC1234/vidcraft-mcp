"""Wave 9H: strict preflight turns named silent-loss warnings into blocks."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from vidcraft.app.assets import get_assets_manifest, ingest_local
from vidcraft.app.projects import create_project
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.models import Clip, EffectInstance, Transition
from vidcraft.mcp.contracts import QAInspectIn
from vidcraft.mcp.tools import render as _t_render
from vidcraft.render import qa as QA
from vidcraft.render.preflight_strict import (
    StrictPreflightPolicy,
    evaluate,
)
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision

W, H = 160, 90


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))


def _png(s: Settings, dest: Path, color: str) -> Path:
    cmd = [s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi", "-i",
           f"color=c={color}:size={W}x{H}:rate=30:duration=1",
           "-frames:v", "1", str(dest)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60,
                          shell=False)
    assert proc.returncode == 0, proc.stderr[-300:]
    return dest


def _project_with_two_clips(s: Settings, tmp_path: Path):
    p = create_project(s, "strict", "youtube_landscape")
    p.canvas.width, p.canvas.height = W, H
    save_revision(s, p)
    a = ingest_local(s, p.project_id, _png(s, tmp_path / "a.png", "red"))
    b = ingest_local(s, p.project_id, _png(s, tmp_path / "b.png", "blue"))
    p = load_project(s, p.project_id)
    p.tracks[0].clips.extend([
        Clip(id="a", asset_id=a["asset_id"], track_id="V1", start_frame=0,
             duration_frames=20, src_out=20),
        Clip(id="b", asset_id=b["asset_id"], track_id="V1", start_frame=20,
             duration_frames=20, src_out=20),
    ])
    save_revision(s, p)
    p = load_project(s, p.project_id)
    assets = {aid: s.project_dir(p.project_id) / "source" / aid
              for aid in (a["asset_id"], b["asset_id"])}
    return p, assets, get_assets_manifest(s, p.project_id)


def test_noop_effect_is_warning_legacy_but_block_strict(tmp_path):
    s = _settings(tmp_path)
    p, assets, meta = _project_with_two_clips(s, tmp_path)
    p.tracks[0].clips[0].effects.append(EffectInstance(id="look.not_real"))
    save_revision(s, p)
    p = load_project(s, p.project_id)

    legacy = QA.preflight(p, {k: str(v) for k, v in assets.items()}, meta, s)
    assert legacy["ok"] is True
    assert any("EFFECT_NOT_RENDERED" in w for w in legacy["warns"])

    strict = evaluate(p, {k: str(v) for k, v in assets.items()}, meta, s)
    assert strict["ok"] is False
    assert "EFFECT_NOT_RENDERED" in strict["codes"]
    assert any("no-op" in b for b in strict["blocks"])

    allowed = evaluate(
        p, {k: str(v) for k, v in assets.items()}, meta, s,
        policy=StrictPreflightPolicy(allow_fallbacks=["EFFECT_NOT_RENDERED"]))
    assert allowed["ok"] is True
    assert any("EFFECT_NOT_RENDERED" in w for w in allowed["warns"])
    assert allowed["codes"] == []


def test_hard_cut_transition_blocks_strict(tmp_path):
    s = _settings(tmp_path)
    p, assets, meta = _project_with_two_clips(s, tmp_path)
    p.transitions.append(Transition(id="transition.not_real",
                                    left_clip_id="a", right_clip_id="b",
                                    duration_frames=5))
    save_revision(s, p)
    p = load_project(s, p.project_id)
    strict = evaluate(p, {k: str(v) for k, v in assets.items()}, meta, s)
    assert strict["ok"] is False
    assert "TRANSITION_NOT_RENDERED_AS_NAMED" in strict["codes"]


def test_license_policy_blocks_denied_and_commercial_review(tmp_path):
    s = _settings(tmp_path)
    p, assets, meta = _project_with_two_clips(s, tmp_path)
    aid = p.tracks[0].clips[0].asset_id
    meta[aid]["provenance"] = {"license_status": "DENIED"}
    strict = evaluate(p, {k: str(v) for k, v in assets.items()}, meta, s)
    assert strict["ok"] is False
    assert any("LICENSE_DENIED" in b for b in strict["blocks"])

    meta[aid]["provenance"] = {"license_status": "REVIEW_REQUIRED"}
    personal = evaluate(p, {k: str(v) for k, v in assets.items()}, meta, s)
    assert personal["ok"] is True
    assert any("LICENSE_UNVERIFIED" in w for w in personal["warns"])

    commercial = evaluate(
        p, {k: str(v) for k, v in assets.items()}, meta, s,
        policy=StrictPreflightPolicy(commercial=True))
    assert commercial["ok"] is False
    assert any("LICENSE_NOT_APPROVED" in b for b in commercial["blocks"])


def test_strict_export_refuses_before_queueing(tmp_path):
    s = _settings(tmp_path)
    p, assets, meta = _project_with_two_clips(s, tmp_path)
    p.tracks[0].clips[0].effects.append(EffectInstance(id="look.not_real"))
    save_revision(s, p)
    p = load_project(s, p.project_id)
    trust = TrustStore(tmp_path / "trust.json")
    res = _t_render.render_export_impl(s, trust, p.project_id, strict=True)
    assert res.get("ok") is False
    assert res["error"]["code"] == "PREFLIGHT"
    assert "EFFECT_NOT_RENDERED" in res["error"]["message"]
    # No job was queued for this revision.
    import json
    jobs = s.project_dir(p.project_id) / "meta" / "jobs.json"
    if jobs.exists():
        data = json.loads(jobs.read_text(encoding="utf-8"))
        assert not any(j.get("revision") == p.revision
                       for j in data.values())


def test_commercial_intended_use_blocks_review_required(tmp_path):
    s = _settings(tmp_path)
    p, assets, meta = _project_with_two_clips(s, tmp_path)
    aid = p.tracks[0].clips[0].asset_id
    meta[aid]["provenance"] = {
        "license_status": "REVIEW_REQUIRED",
        "intended_use": "commercial_ad",
    }
    report = evaluate(p, {k: str(v) for k, v in assets.items()}, meta, s)
    assert report["ok"] is False
    assert any("LICENSE_NOT_APPROVED" in b for b in report["blocks"])


@pytest.mark.parametrize("intent", ["personal_noncommercial", "non-commercial", "non commercial"])
def test_noncommercial_provenance_warns_without_block(tmp_path, intent):
    s = _settings(tmp_path)
    p, assets, meta = _project_with_two_clips(s, tmp_path)
    aid = p.tracks[0].clips[0].asset_id
    meta[aid]["provenance"] = {"license_status": "REVIEW_REQUIRED", "intended_use": intent}
    report = evaluate(p, assets, meta, s)
    assert report["ok"]
    assert any(f"LICENSE_UNVERIFIED: {aid}" in warning for warning in report["warns"])


@pytest.mark.parametrize("audio_only", [False, True])
def test_ordinary_export_checks_license_before_queueing(tmp_path, monkeypatch, audio_only):
    from vidcraft.app.assets import save_assets_manifest

    s = _settings(tmp_path)
    p, _, meta = _project_with_two_clips(s, tmp_path)
    aid = p.tracks[0].clips[0].asset_id
    meta[aid]["provenance"] = {
        "license_status": "REVIEW_REQUIRED", "intended_use": "commercial_ad"}
    save_assets_manifest(s, p.project_id, meta)
    trust = TrustStore(tmp_path / "trust.json")

    def unexpected_queue(*args, **kwargs):
        pytest.fail("An unapproved asset reached the render queue")

    monkeypatch.setattr(_t_render, "queue_render", unexpected_queue)
    monkeypatch.setattr(_t_render, "queue_audio_export", unexpected_queue)
    result = _t_render.render_export_impl(
        s, trust, p.project_id, audio_only=audio_only, commercial=False)
    assert result["error"]["code"] == "PREFLIGHT"
    assert f"LICENSE_NOT_APPROVED: {aid}" in result["error"]["message"]
    qa = _t_render.qa_inspect_impl(s, trust, QAInspectIn(project_id=p.project_id))
    assert not qa["data"]["preflight"]["ok"]


def test_legacy_cc_nc_license_is_blocked(tmp_path):
    s = _settings(tmp_path)
    p, assets, meta = _project_with_two_clips(s, tmp_path)
    aid = p.tracks[0].clips[0].asset_id
    meta[aid]["provenance"] = {"license_status": "ALLOWED", "license_id": "CC-BY",
                              "license_url": "https://creativecommons.org/licenses/by-nc/4.0/"}
    report = evaluate(p, assets, meta, s, strict=False)
    assert not report["ok"]
    assert any(f"LICENSE_DENIED: {aid}" in block for block in report["blocks"])


def test_nested_denied_asset_blocks_parent(tmp_path):
    from vidcraft.domain.models import Clip, Project, Track

    s = _settings(tmp_path)
    parent = Project(project_id="parent", tracks=[Track(
        id="V1", type="video", clips=[Clip(
            id="mount", asset_id="", track_id="V1", sequence_id="child",
            start_frame=0, duration_frames=10)])])
    child = Project(project_id="child", tracks=[Track(
        id="V1", type="video", clips=[Clip(
            id="nested", asset_id="nested", track_id="V1",
            start_frame=0, duration_frames=10)])])
    seq = {
        "projects": {"child": child},
        "assets": {},
        "meta": {"nested": {"provenance": {"license_status": "DENIED"}}},
    }
    report = evaluate(parent, {}, {}, s, seq=seq, strict=False)
    assert any("LICENSE_DENIED" in b for b in report["blocks"])


def test_hard_cut_and_lut_warning_codes_are_strict_blocks(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    p, assets, meta = _project_with_two_clips(s, tmp_path)

    def fake_preflight(*args, **kwargs):
        return {
            "ok": True,
            "blocks": [],
            "warns": [
                "TRANSITION_HANDLE_SHORT_AS_CUT: transition would cut",
                "LUT_INVALID: look.lut cannot be parsed",
                "FONT_UNVERIFIED: no fc-list",
            ],
        }

    monkeypatch.setattr("vidcraft.render.qa.preflight", fake_preflight)
    report = evaluate(p, {k: str(v) for k, v in assets.items()}, meta, s)
    assert report["ok"] is False
    assert set(report["codes"]) == {
        "TRANSITION_HANDLE_SHORT_AS_CUT", "LUT_INVALID", "FONT_UNVERIFIED"}


def test_strict_export_mcp_commercial_override(tmp_path):
    from vidcraft.app.assets import save_assets_manifest

    s = _settings(tmp_path)
    p, assets, meta = _project_with_two_clips(s, tmp_path)
    aid = p.tracks[0].clips[0].asset_id
    meta[aid]["provenance"] = {"license_status": "REVIEW_REQUIRED"}
    save_assets_manifest(s, p.project_id, meta)
    trust = TrustStore(tmp_path / "trust.json")
    res = _t_render.render_export_impl(
        s, trust, p.project_id, strict=True, commercial=True)
    assert res.get("ok") is False
    assert res["error"]["code"] == "PREFLIGHT"
    assert "LICENSE_NOT_APPROVED" in res["error"]["message"]


def test_preview_fallback_surfaces_preflight_warning(tmp_path):
    from vidcraft.app.assets import get_assets_manifest
    from vidcraft.domain.models import EffectInstance
    from vidcraft.preview.cache import PreviewFrameCache
    from vidcraft.preview.evaluator import render_project_frame
    from vidcraft.storage.store import load_project, save_revision

    s = _settings(tmp_path)
    p, assets, meta = _project_with_two_clips(s, tmp_path)
    p = load_project(s, p.project_id)
    p.tracks[0].clips[0].effects.append(EffectInstance(id="look.not_real"))
    p.tracks[0].clips[0].text = ""  # keep it a video clip
    save_revision(s, p)
    p = load_project(s, p.project_id)
    meta = get_assets_manifest(s, p.project_id)
    assets = {aid: s.project_dir(p.project_id) / "source" / aid for aid in meta}
    result = render_project_frame(
        s, p, assets, meta, 0, quality="draft",
        cache=PreviewFrameCache(s, root=tmp_path / "cache"),
        trust_store=TrustStore(tmp_path / "trust.json"))
    assert result.render_backend == "v1-preview"
    assert any("EFFECT_NOT_RENDERED" in w for w in result.warnings)


def test_qa_inspect_strict_surface(tmp_path):
    s = _settings(tmp_path)
    p, assets, meta = _project_with_two_clips(s, tmp_path)
    p.tracks[0].clips[0].effects.append(EffectInstance(id="look.not_real"))
    save_revision(s, p)
    trust = TrustStore(tmp_path / "trust.json")
    res = _t_render.qa_inspect_impl(
        s, trust, QAInspectIn(project_id=p.project_id, strict=True))
    assert res.get("ok"), res
    assert res["data"]["strict"] is True
    assert res["data"]["preflight"]["ok"] is False
    assert "EFFECT_NOT_RENDERED" in res["data"]["preflight"]["codes"]

"""P1-05: typed op boundaries reject unknown/invalid fields with field paths."""

from __future__ import annotations

import types

import pytest

from vidcraft.app.projects import create_project
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project
from vidcraft.timeline.transaction import apply_ops


def _settings(tmp_path):
    return Settings(data_dir=tmp_path / "ws")


def _project_with_clip(s):
    p = create_project(s, "typed", "square_social")
    nxt, _ = apply_ops(p, [{"op": "insert_clip", "track_id": "V1",
                            "asset_id": "vid_x", "duration_frames": 60}])
    nxt.revision = 2
    from vidcraft.storage.store import save_revision

    save_revision(s, nxt)
    cur = load_project(s, p.project_id)
    clip_id = cur.track("V1").clips[0].id
    return cur, clip_id


def test_set_effect_unknown_param_rejected_with_field_path(tmp_path):
    s = _settings(tmp_path)
    p, clip_id = _project_with_clip(s)
    with pytest.raises(Exception) as ei:
        apply_ops(p, [{"op": "set_effect", "clip_id": clip_id,
                       "effect_id": "transition.crossfade",
                       "params": {"duration_frames": 12, "bogus": 1}}])
    assert "bogus" in str(ei.value)
    assert "params" in str(ei.value)


def test_set_effect_param_out_of_range_rejected(tmp_path):
    s = _settings(tmp_path)
    p, clip_id = _project_with_clip(s)
    with pytest.raises(Exception) as ei:
        apply_ops(p, [{"op": "set_effect", "clip_id": clip_id,
                       "effect_id": "transition.crossfade",
                       "params": {"duration_frames": 999}}])
    assert "duration_frames" in str(ei.value)


def test_set_effect_valid_params_pass(tmp_path):
    s = _settings(tmp_path)
    p, clip_id = _project_with_clip(s)
    nxt, _ = apply_ops(p, [{"op": "set_effect", "clip_id": clip_id,
                            "effect_id": "transition.crossfade",
                            "params": {"duration_frames": 12}}])
    assert nxt.track("V1").clips[0].effects[0].params["duration_frames"] == 12


def test_motion_keyframe_unknown_key_rejected(tmp_path):
    s = _settings(tmp_path)
    p, clip_id = _project_with_clip(s)
    with pytest.raises(Exception) as ei:
        apply_ops(p, [{"op": "motion_add", "clip_id": clip_id,
                       "property": "x",
                       "keyframes": [{"frame": 0, "value": 1.0, "fram": 0}]}])
    assert "keyframes[0]" in str(ei.value) or (
        getattr(ei.value, "payload", {}).get("location", {}).get("field") == "keyframes[0]")


def test_motion_keyframe_bad_interp_rejected(tmp_path):
    s = _settings(tmp_path)
    p, clip_id = _project_with_clip(s)
    with pytest.raises(Exception) as ei:
        apply_ops(p, [{"op": "motion_add", "clip_id": clip_id,
                       "property": "x",
                       "keyframes": [{"frame": 0, "value": 1.0, "interp": "bounce"}]}])
    assert "interp" in str(ei.value) or (
        getattr(ei.value, "payload", {}).get("location", {}).get("field") == "keyframes[0]")


def test_vcm_binding_wrong_type_rejected(tmp_path):
    from vidcraft.domain.models import VcmRef

    s = _settings(tmp_path)
    p, clip_id = _project_with_clip(s)
    cur = load_project(s, p.project_id)
    _t, c = cur.find_clip(clip_id)
    c.vcm = VcmRef(module_id="org.example.m", module_hash="h" * 64,
                   entrypoint="scene")
    op = types.SimpleNamespace(op="set_vcm_binding", clip_id=clip_id,
                               port="video_slot", asset_id=123)
    with pytest.raises(Exception) as ei:
        apply_ops(cur, [op])
    assert "asset_id" in str(ei.value) or "bindings" in str(ei.value)


def test_media_binding_unbind_shape_ok():
    from vidcraft.domain.models import MediaBinding

    assert MediaBinding.model_validate({"port": "p", "asset_id": ""}).asset_id == ""
    with pytest.raises(Exception):
        MediaBinding.model_validate({"port": "", "asset_id": "a"})

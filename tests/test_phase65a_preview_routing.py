"""Phase 6.5A preview routing: audio-only features must not force V1."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from vidcraft.app.assets import ingest_local
from vidcraft.app.projects import create_project
from vidcraft.codevideo.trust import TrustStore
from vidcraft.mcp import server
from vidcraft.mcp.contracts import PatchIn, PreviewIn
from vidcraft.mcp.tools.timeline import timeline_patch_impl
from vidcraft.preview.service import reset_services
from vidcraft.settings import Settings
from vidcraft.storage.store import save_revision

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _fixture(tmp_path, monkeypatch):
    if not HAS_FFMPEG:
        pytest.skip("FFmpeg required")
    s = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))
    monkeypatch.setattr(server, "SETTINGS", s)
    reset_services()
    p = create_project(s, "Phase65 routing", profile="short_vertical")
    p.canvas.width, p.canvas.height = 192, 108
    p.timebase.fps_num, p.timebase.fps_den = 30, 1
    save_revision(s, p)
    media = tmp_path / "media"
    media.mkdir()
    for i, color in enumerate(("red", "blue")):
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", f"color=c={color}:s=192x108:r=30:d=2",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-shortest", str(media / f"v{i}.mp4"),
        ], check=True)
    Image.new("RGBA", (48, 27), (250, 200, 40, 255)).save(media / "ov.png")
    v = [ingest_local(s, p.project_id, media / f"v{i}.mp4")["asset_id"]
         for i in range(2)]
    ov = ingest_local(s, p.project_id, media / "ov.png")["asset_id"]
    trust = TrustStore(tmp_path / "trust.json")
    res = timeline_patch_impl(s, trust, PatchIn(
        project_id=p.project_id, base_revision=p.revision, ops=[
            {"op": "add_track", "track_id": "O1", "type": "overlay"},
            {"op": "insert_clip", "track_id": "V1", "clip_id": "a",
             "asset_id": v[0], "at_frame": 0, "duration_frames": 30},
            {"op": "insert_clip", "track_id": "V1", "clip_id": "b",
             "asset_id": v[1], "at_frame": 30, "duration_frames": 30},
            {"op": "set_transition", "left_clip_id": "a",
             "right_clip_id": "b", "duration_frames": 10,
             "params": {"audio_crossfade": True,
                        "audio_crossfade_tracks": ["A1"]}},
            {"op": "insert_clip", "track_id": "O1", "clip_id": "lo",
             "asset_id": ov, "at_frame": 10, "duration_frames": 40},
            {"op": "set_transform", "clip_id": "lo",
             "transform": {"x": 20, "y": 20, "scale": 0.5}},
            {"op": "add_text", "track_id": "T1", "clip_id": "cap",
             "text": "Xin chào Việt Nam", "start_frame": 5,
             "duration_frames": 45, "lang": "vi"},
            {"op": "set_fade", "clip_id": "a", "fade_in_frames": 5,
             "fade_out_frames": 8},
            {"op": "set_gain", "clip_id": "b", "gain_db": -6.0},
            {"op": "set_eq", "clip_id": "a", "low_db": 2.0,
             "mid_db": 0.0, "high_db": -1.0},
            {"op": "set_loudness", "target_lufs": -16.0},
        ]))
    assert res["ok"], res
    return s, p, trust


def _preview(pid, frame, **kw):
    env = server.preview(PreviewIn(project_id=pid, frame=frame,
                                   quality="standard", timeout_ms=120000, **kw))
    assert env["ok"], env
    return env["data"]


def test_audio_only_features_route_to_v2_since_frame_preview_is_silent(tmp_path, monkeypatch):
    try:
        s, p, _trust = _fixture(tmp_path, monkeypatch)
        data = _preview(p.project_id, 20)
        assert data["render_backend"] == "v2-slice", data
        assert data["telemetry"]["path"] == "v2"
        assert data["telemetry"]["fallback_reason"] == ""
        warm = _preview(p.project_id, 20)
        assert warm["cache_hit"] is True
    finally:
        reset_services()


def test_audio_only_edit_reuses_visual_frame_and_keeps_pixels(tmp_path, monkeypatch):
    try:
        s, p, trust = _fixture(tmp_path, monkeypatch)
        first = _preview(p.project_id, 20)
        before = Path(first["path"]).read_bytes()
        from vidcraft.storage.store import load_project

        current = load_project(s, p.project_id)
        patch = timeline_patch_impl(s, trust, PatchIn(
            project_id=p.project_id, base_revision=current.revision, ops=[
                {"op": "set_gain", "clip_id": "a", "gain_db": -12.0},
                {"op": "set_fade", "clip_id": "a", "fade_in_frames": 0,
                 "fade_out_frames": 0},
            ]))
        assert patch["ok"], patch
        after = _preview(p.project_id, 20)
        assert after["render_backend"] == "v2-slice"
        assert after["cache_hit"] is True
        assert Path(after["path"]).read_bytes() == before
    finally:
        reset_services()


def test_direct_overlay_window_end_is_exclusive(tmp_path, monkeypatch):
    """V2 direct overlay must end on the same exclusive frame as V1."""
    try:
        s, p, trust = _fixture(tmp_path, monkeypatch)
        arr = np.asarray(Image.open(_preview(p.project_id, 40)["path"]).convert("RGB"))
        yellow = (arr[..., 0] > 200) & (arr[..., 1] > 150) & (arr[..., 2] < 120)
        assert int(yellow.sum()) == 0
    finally:
        reset_services()


def test_v2_slice_with_stripped_audio_matches_v1_reference_around_crossfade(tmp_path, monkeypatch):
    """Visual output of the audio-stripped V2 path matches the V1 full render."""
    try:
        s, p, _trust = _fixture(tmp_path, monkeypatch)
        # Build a second minimal project without captions/overlay so the V1
        # reference encode and V2 direct compose can be compared pixel-wise.
        from vidcraft.app.assets import asset_paths, get_assets_manifest
        from vidcraft.render import ffmpeg_backend
        from vidcraft.storage.store import load_project

        p2 = create_project(s, "Phase65 parity", profile="short_vertical")
        p2.canvas.width, p2.canvas.height = 192, 108
        p2.timebase.fps_num, p2.timebase.fps_den = 30, 1
        save_revision(s, p2)
        media = tmp_path / "media"
        v = [ingest_local(s, p2.project_id, media / f"v{i}.mp4")["asset_id"]
             for i in range(2)]
        trust = TrustStore(tmp_path / "trust2.json")
        res = timeline_patch_impl(s, trust, PatchIn(
            project_id=p2.project_id, base_revision=p2.revision, ops=[
                {"op": "insert_clip", "track_id": "V1", "clip_id": "a",
                 "asset_id": v[0], "at_frame": 0, "duration_frames": 30},
                {"op": "insert_clip", "track_id": "V1", "clip_id": "b",
                 "asset_id": v[1], "at_frame": 30, "duration_frames": 30},
                {"op": "set_transition", "left_clip_id": "a",
                 "right_clip_id": "b", "duration_frames": 10},
                {"op": "set_fade", "clip_id": "a", "fade_in_frames": 5},
            ]))
        assert res["ok"], res
        reset_services()
        proj = load_project(s, p2.project_id)
        assets = asset_paths(s, p2.project_id)
        meta = get_assets_manifest(s, p2.project_id)
        out = tmp_path / "ref.mp4"
        ffmpeg_backend.render_project(s, proj, assets, out, crf=30,
                                      preset="veryfast", asset_meta=meta,
                                      include_audio=False)
        for frame in (0, 9, 19, 20, 24, 25, 29, 30, 40, 49):
            data = _preview(p2.project_id, frame)
            assert data["render_backend"] == "v2-slice", data
            a = np.asarray(Image.open(data["path"]).convert("RGB"), dtype=np.int16)
            png = tmp_path / f"ref_{frame}.png"
            ffmpeg_backend.extract_numbered_frame(s, out, frame, png)
            b = np.asarray(Image.open(png).convert("RGB"), dtype=np.int16)
            assert int(np.abs(a - b).max()) <= 2, frame
    finally:
        reset_services()


def test_audio_transition_params_do_not_invalidate_visual_frame_signature(tmp_path, monkeypatch):
    from vidcraft.preview.signature import frame_dependency_signature
    from vidcraft.storage.store import load_project

    try:
        s, p, trust = _fixture(tmp_path, monkeypatch)
        from vidcraft.preview.signature import frame_dependency_signature
        from vidcraft.storage.store import load_project
        from vidcraft.app.assets import asset_paths, get_assets_manifest

        current = load_project(s, p.project_id)
        meta = get_assets_manifest(s, p.project_id)
        assets = asset_paths(s, p.project_id)
        base_sig = frame_dependency_signature(current, meta, 20, assets=assets)
        changed = current.model_copy(deep=True)
        for tr in changed.transitions:
            tr.params = {"audio_crossfade": True,
                         "audio_crossfade_tracks": ["A1"]}
        sig = frame_dependency_signature(changed, meta, 20, assets=assets)
        assert sig == base_sig
    finally:
        reset_services()


def _transition_project(project_id: str):
    from vidcraft.domain.models import Canvas, Clip, Project, Timebase, Track, Transition

    return Project(
        project_id=project_id,
        timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=192, height=108),
        tracks=[
            Track(id="V1", type="video", clips=[
                Clip(id=f"{project_id}_a", asset_id=f"{project_id}_v0",
                     track_id="V1", start_frame=0, duration_frames=15),
                Clip(id=f"{project_id}_b", asset_id=f"{project_id}_v1",
                     track_id="V1", start_frame=15, duration_frames=15),
            ]),
            Track(id="A1", type="audio", clips=[
                Clip(id=f"{project_id}_aud", asset_id=f"{project_id}_audio",
                     track_id="A1", start_frame=0, duration_frames=30),
            ]),
        ],
        transitions=[Transition(
            left_clip_id=f"{project_id}_a",
            right_clip_id=f"{project_id}_b",
            duration_frames=5,
        )],
    )


def test_audio_transition_params_ignored_by_all_preview_signatures():
    from vidcraft.preview.signature import (
        frame_dependency_signature,
        reference_preview_signature,
    )

    parent = _transition_project("p")
    child = _transition_project("c")
    sequences = {"c": child}
    assets_p = {}
    meta = {}
    base_frame = frame_dependency_signature(parent, meta, 2,
                                            sequences=sequences,
                                            assets=assets_p)
    base_ref = reference_preview_signature(parent, assets_p, meta,
                                           sequences=sequences)
    audio_params = {"audio_crossfade": True,
                    "audio_crossfade_tracks": ["A1"]}

    parent_changed = parent.model_copy(deep=True)
    parent_changed.transitions[0].params = dict(audio_params)
    assert frame_dependency_signature(parent_changed, meta, 2,
                                      sequences=sequences,
                                      assets=assets_p) == base_frame
    assert reference_preview_signature(parent_changed, assets_p, meta,
                                       sequences=sequences) == base_ref

    child_changed = child.model_copy(deep=True)
    child_changed.transitions[0].params = dict(audio_params)
    changed_sequences = {"c": child_changed}
    assert frame_dependency_signature(parent, meta, 2,
                                      sequences=changed_sequences,
                                      assets=assets_p) == base_frame
    assert reference_preview_signature(parent, assets_p, meta,
                                       sequences=changed_sequences) == base_ref

    # Non-audio transition params still participate in all signatures.
    visual_parent = parent.model_copy(deep=True)
    visual_parent.transitions[0].params = {"easing": "linear"}
    assert frame_dependency_signature(visual_parent, meta, 2,
                                      sequences=sequences,
                                      assets=assets_p) != base_frame
    assert reference_preview_signature(visual_parent, assets_p, meta,
                                       sequences=sequences) != base_ref


def test_reference_signature_ignores_audio_only_asset_bytes_and_manifest(tmp_path):
    from vidcraft.preview.signature import (
        frame_dependency_signature,
        reference_preview_signature,
    )

    project = _transition_project("p")
    meta = {
        "p_v0": {"kind": "video", "sha256": "v0sha", "width": 192, "height": 108},
        "p_v1": {"kind": "video", "sha256": "v1sha", "width": 192, "height": 108},
        "p_audio": {"kind": "audio", "sha256": "audsha"},
    }
    video0 = tmp_path / "v0.mp4"
    video1 = tmp_path / "v1.mp4"
    audio = tmp_path / "aud.wav"
    video0.write_bytes(b"video0")
    video1.write_bytes(b"video1")
    audio.write_bytes(b"audio-before")
    assets = {"p_v0": video0, "p_v1": video1, "p_audio": audio}

    ref_base = reference_preview_signature(project, assets, meta)
    frame_base = frame_dependency_signature(project, meta, 2, assets=assets)
    audio_changed_meta = {
        **meta,
        "p_audio": {**meta["p_audio"], "sha256": "audsha-replaced"},
    }
    audio.write_bytes(b"audio-after-replaced")
    assert reference_preview_signature(project, assets, audio_changed_meta) == ref_base
    assert frame_dependency_signature(project, audio_changed_meta, 2,
                                      assets=assets) == frame_base
    # Visual asset replacements still invalidate the reference signature.
    visual_meta = {
        **meta,
        "p_v1": {**meta["p_v1"], "sha256": "v1sha-replaced"},
    }
    assert reference_preview_signature(project, assets, visual_meta) != ref_base


def test_project_content_signature_ignores_audio_only_edits():
    from vidcraft.preview.signature import project_content_signature

    parent = _transition_project("p")
    child = _transition_project("c")
    meta = {}
    assets = {}
    base = project_content_signature(parent, meta, assets,
                                     sequences={"c": child})

    edited = parent.model_copy(deep=True)
    edited.revision += 1
    edited.tracks[1].clips[0].gain_db = -9.0
    edited.tracks[1].clips[0].fade_in_frames = 12
    edited.audio_duck = {"voice_track": "A1", "music_tracks": ["A1"]}
    edited.audio_loudness = {"target_lufs": -16.0}
    edited.transitions[0].params = {"audio_crossfade": True,
                                    "audio_crossfade_tracks": ["A1"]}
    child_edited = child.model_copy(deep=True)
    child_edited.revision += 1
    child_edited.tracks[1].clips[0].gain_db = -12.0
    child_edited.transitions[0].params = {"audio_crossfade": True}
    assert project_content_signature(
        edited, meta, assets, sequences={"c": child_edited}) == base

    visual = parent.model_copy(deep=True)
    visual.tracks[0].clips[0].duration_frames = 12
    assert project_content_signature(
        visual, meta, assets, sequences={"c": child}) != base


def test_audio_longer_than_video_routes_v1_and_matches_last_frame(tmp_path, monkeypatch):
    """Audio extending past video must fall back to V1's repeated last frame."""
    try:
        if not HAS_FFMPEG:
            pytest.skip("FFmpeg required")
        from vidcraft.app.assets import asset_paths, get_assets_manifest
        from vidcraft.render import ffmpeg_backend
        from vidcraft.storage.store import load_project

        s = Settings(data_dir=tmp_path / "ws",
                     allowed_roots=(tmp_path.resolve(),))
        monkeypatch.setattr(server, "SETTINGS", s)
        reset_services()
        p = create_project(s, "Phase65 audio tail", profile="short_vertical")
        p.canvas.width, p.canvas.height = 192, 108
        p.timebase.fps_num, p.timebase.fps_den = 30, 1
        save_revision(s, p)
        media = tmp_path / "media"
        media.mkdir()
        for i, color in enumerate(("red", "blue")):
            subprocess.run([
                "ffmpeg", "-y", "-v", "error",
                "-f", "lavfi",
                "-i", f"color=c={color}:s=192x108:r=30:d=2",
                "-c:v", "libx264", "-pix_fmt", "yuv420p",
                str(media / f"v{i}.mp4"),
            ], check=True)
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
            "-c:a", "pcm_s16le", str(media / "aud.wav"),
        ], check=True)
        v = [ingest_local(s, p.project_id, media / f"v{i}.mp4")["asset_id"]
             for i in range(2)]
        aud = ingest_local(s, p.project_id, media / "aud.wav")["asset_id"]
        trust = TrustStore(tmp_path / "trust.json")
        res = timeline_patch_impl(s, trust, PatchIn(
            project_id=p.project_id, base_revision=p.revision, ops=[
                {"op": "insert_clip", "track_id": "V1", "clip_id": "a",
                 "asset_id": v[0], "at_frame": 0, "duration_frames": 30},
                {"op": "insert_clip", "track_id": "V1", "clip_id": "b",
                 "asset_id": v[1], "at_frame": 30, "duration_frames": 30},
                {"op": "insert_clip", "track_id": "A1", "clip_id": "narr",
                 "asset_id": aud, "at_frame": 0, "duration_frames": 90},
                {"op": "set_gain", "clip_id": "narr", "gain_db": -4.0},
                {"op": "set_loudness", "target_lufs": -16.0},
            ]))
        assert res["ok"], res
        reset_services()

        previews = {}
        for frame in (70, 89):
            data = _preview(p.project_id, frame)
            assert data["render_backend"] == "v1-preview", data
            previews[frame] = np.asarray(
                Image.open(data["path"]).convert("RGB"), dtype=np.int16)
            assert float(previews[frame].mean()) > 40.0, frame

        project = load_project(s, p.project_id)
        assets = asset_paths(s, p.project_id)
        meta = get_assets_manifest(s, p.project_id)
        out = tmp_path / "v1_ref.mp4"
        ffmpeg_backend.render_project(
            s, project, assets, out, crf=30, preset="veryfast",
            asset_meta=meta, include_audio=False)
        for frame in (70, 89):
            png = tmp_path / f"v1_{frame}.png"
            ffmpeg_backend.extract_numbered_frame(s, out, frame, png)
            ref = np.asarray(Image.open(png).convert("RGB"), dtype=np.int16)
            assert int(np.abs(previews[frame] - ref).max()) <= 2, frame
    finally:
        reset_services()


@pytest.mark.parametrize(("fps_num", "fps_den"), [(30, 1), (30000, 1001)])
def test_v2_ass_caption_half_open_boundary_at_30_and_ntsc(
        tmp_path, monkeypatch, fps_num, fps_den):
    """Single-frame ASS burn must end a caption on the same frame as V1."""
    try:
        if not HAS_FFMPEG:
            pytest.skip("FFmpeg required")
        s = Settings(data_dir=tmp_path / "ws",
                     allowed_roots=(tmp_path.resolve(),))
        monkeypatch.setattr(server, "SETTINGS", s)
        reset_services()
        p = create_project(s, "Phase65 ass boundary", profile="short_vertical")
        p.canvas.width, p.canvas.height = 192, 108
        p.timebase.fps_num, p.timebase.fps_den = fps_num, fps_den
        save_revision(s, p)
        media = tmp_path / "media"
        media.mkdir()
        subprocess.run([
            "ffmpeg", "-y", "-v", "error", "-f", "lavfi",
            "-i", f"color=c=blue:s=192x108:r={fps_num}/{fps_den}:d=2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            str(media / "v.mp4"),
        ], check=True)
        vid = ingest_local(s, p.project_id, media / "v.mp4")["asset_id"]
        trust = TrustStore(tmp_path / "trust.json")
        res = timeline_patch_impl(s, trust, PatchIn(
            project_id=p.project_id, base_revision=p.revision, ops=[
                {"op": "insert_clip", "track_id": "V1", "clip_id": "v",
                 "asset_id": vid, "at_frame": 0, "duration_frames": 40},
                {"op": "add_text", "track_id": "T1", "clip_id": "cap",
                 "text": "Xin chào Việt Nam", "start_frame": 0,
                 "duration_frames": 30, "lang": "vi"},
            ]))
        assert res["ok"], res
        reset_services()

        for frame, expect_caption in ((29, True), (30, False)):
            data = _preview(p.project_id, frame)
            assert data["render_backend"] == "v2-slice", data
            arr = np.asarray(
                Image.open(data["path"]).convert("RGB"), dtype=np.int16)
            bright = ((arr[..., 0] > 150) & (arr[..., 1] > 150)
                      & (arr[..., 2] > 150))
            if expect_caption:
                assert int(bright.sum()) > 100, (fps_num, fps_den, frame)
            else:
                assert int(bright.sum()) == 0, (fps_num, fps_den, frame)
    finally:
        reset_services()

"""Wave 12 W12-08: Narration-driven animation cues, bounded VCM props, and E2E verification."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import time
import wave
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image
from pydantic import ValidationError

from vidcraft.app.assets import ingest_local, register_font_family
from vidcraft.app.narration import (
    AlignedWordIn,
    NarrationCueSpec,
    NarrationSlot,
    _project_to_vcm_local,
    plan_narration,
)
from vidcraft.app.projects import create_project
from vidcraft.codevideo.package import build_package, inspect_package
from vidcraft.codevideo.runtime import probe_render
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import Clip, VcmRef
from vidcraft.mcp.contracts import DirectorIn, PatchIn, QAInspectIn
from vidcraft.mcp.tools.director import director_impl
from vidcraft.mcp.tools.render import qa_inspect_impl, render_export_impl
from vidcraft.mcp.tools.timeline import job_get_impl, timeline_patch_impl
from vidcraft.media import align
from vidcraft.render import subtitle_ass
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision
from vidcraft.timeline.transaction import apply_ops

WHISPER_PY = Path("/home/kien/miniconda3/envs/whisper/bin/python")
HUB_CACHE = Path("/home/kien/.cache/huggingface/hub")
HAS_BROWSER = bool(probe_render().get("configured"))
HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
HAS_ESPEAK = shutil.which("espeak-ng") is not None
HAS_REAL_WHISPER = WHISPER_PY.is_file() and HUB_CACHE.is_dir()

MODULE_ID = "org.vidcraft.tests.narration_cue_overlay"
ENTRYPOINT = "overlay"
WIDTH, HEIGHT = 320, 180


CUE_OVERLAY_HTML = """<!doctype html>
<html>
<head>
<meta charset="utf-8">
<style>
  html, body {
    margin: 0;
    padding: 0;
    width: 100%;
    height: 100%;
    background: transparent;
    overflow: hidden;
  }
  #cue-box {
    position: absolute;
    top: 8px;
    left: 8px;
    width: 64px;
    height: 36px;
    background: #00ff00;
    opacity: 0;
  }
</style>
</head>
<body>
<div id="cue-box"></div>
<script>
  window.VidCraft = {
    seek: async (frame) => {
      const props = window.__VCM_PROPS__ || {};
      const cues = Array.isArray(props.narration_cues) ? props.narration_cues : [];
      const active = cues.some((cue) =>
        cue && cue.cue_id === "reveal_target" &&
        frame >= cue.local_start_frame && frame < cue.local_end_frame
      );
      document.getElementById("cue-box").style.opacity = active ? "1" : "0";
    }
  };
</script>
</body>
</html>
"""


def _write_pcm(path: Path, samples: int, freq: int, rate: int = 22050) -> Path:
    pcm = (np.sin(2 * np.pi * freq * np.arange(samples) / rate) * 10_000).astype("<i2")
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        audio.writeframes(pcm.tobytes())
    return path


def _ingest(settings: Settings, pid: str, path: Path) -> tuple[str, str]:
    data = ingest_local(settings, pid, path, mode="copy")
    assert data["asset_id"]
    return data["asset_id"], hashlib.sha256(path.read_bytes()).hexdigest()


def _install_vcm_module(
    settings: Settings,
    pid: str,
    tmp_path: Path,
    *,
    fps_num: int = 30,
    fps_den: int = 1,
    duration_frames: int = 180,
) -> tuple[str, TrustStore]:
    src = tmp_path / f"vcm_src_{fps_num}_{fps_den}"
    src.mkdir(parents=True, exist_ok=True)
    manifest = {
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": MODULE_ID,
        "version": "1.0.0",
        "runtime": {
            "type": "browser-html",
            "entry": "index.html",
            "seek_api": "window.VidCraft.seek",
            "deterministic": True,
            "offline": True,
        },
        "canvas": {
            "width": WIDTH,
            "height": HEIGHT,
            "fps": {"num": fps_num, "den": fps_den},
            "duration_frames": duration_frames,
            "alpha_mode": "straight",
            "background": "transparent",
        },
        "entrypoints": [{
            "id": ENTRYPOINT,
            "role": "overlay",
            "entry": "index.html",
            "input_ports": [],
            "output_ports": [{"name": "rgba", "type": "video_frame"}],
        }],
        "media_bindings": [],
        "dependencies": [],
        "assets": [],
        "capabilities": ["rgba-output", "deterministic-seek"],
        "license": "Apache-2.0",
    }
    (src / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    (src / "index.html").write_text(CUE_OVERLAY_HTML, encoding="utf-8")
    modules_dir = settings.project_dir(pid) / ".vidcraft" / "modules"
    modules_dir.mkdir(parents=True, exist_ok=True)
    package = modules_dir / "cue_overlay.vcm"
    build_package(src, package)
    sha = inspect_package(package)["sha256"]
    store = TrustStore(tmp_path / "trust.json")
    store.approve(sha, level="local", package_id=MODULE_ID)
    return sha, store


def _base_project(tmp_path: Path, *, fps_num: int = 30, fps_den: int = 1) -> tuple[Settings, str, TrustStore]:
    settings = Settings(data_dir=tmp_path / "workspace", allowed_roots=(tmp_path.resolve(),))
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    project = create_project(settings, "Narration Animation", "youtube_landscape")
    project.canvas.width, project.canvas.height = WIDTH, HEIGHT
    project.timebase.fps_num, project.timebase.fps_den = fps_num, fps_den
    save_revision(settings, project)
    trust = TrustStore(tmp_path / "trust.json")
    return settings, project.project_id, trust


def _apply_director(settings: Settings, trust: TrustStore, proposal: dict) -> int:
    assert proposal["ok"], proposal
    patch = PatchIn.model_validate(proposal["data"]["proposed_patch"])
    res = timeline_patch_impl(settings, trust, patch)
    assert res["ok"], res
    return int(res["revision"])


def _export_mp4(settings: Settings, pid: str, trust: TrustStore, revision: int) -> Path:
    qa = qa_inspect_impl(settings, trust, QAInspectIn(project_id=pid, revision=revision, strict=True))
    assert qa["ok"] and qa["data"]["preflight"]["ok"], qa
    exported = render_export_impl(
        settings, trust, pid, strict=True, resolution=f"{WIDTH}x{HEIGHT}", preset="veryfast",
    )
    assert exported["ok"], exported
    data = exported["data"]
    job_id = data["job_id"]
    deadline = time.monotonic() + 180
    last_job: dict | None = None
    try:
        while time.monotonic() < deadline:
            remaining_ms = int(max(1, min(15000, (deadline - time.monotonic()) * 1000)))
            info = job_get_impl(settings, pid, job_id, wait_ms=remaining_ms)
            assert info["ok"], info
            job = info["data"]["job"]
            last_job = job
            if job["status"] == "completed":
                return Path(job["artifacts"]["export"])
            assert job["status"] in {"queued", "running"}, job
        pytest.fail(f"MP4 export timed out; last job={last_job}")
    finally:
        if last_job is None or last_job.get("status") in {"queued", "running"}:
            # A failed/timed-out test must not leave the process-global
            # single-worker job queue blocked for every later test in the shard.
            from vidcraft.mcp.tools.timeline import job_cancel_impl

            job_cancel_impl(settings, pid, job_id)


def _extract_frame_bgr(mp4_path: Path, frame_idx: int) -> np.ndarray:
    cap = cv2.VideoCapture(str(mp4_path))
    try:
        assert cap.isOpened(), f"Failed to open {mp4_path}"
        cap.set(cv2.CAP_PROP_POS_FRAMES, frame_idx)
        ok, frame = cap.read()
        assert ok, f"Failed to decode frame {frame_idx} from {mp4_path}"
        return frame
    finally:
        cap.release()


def _cue_box_is_green(frame_bgr: np.ndarray) -> bool:
    patch = frame_bgr[14:36, 14:58]
    mean_b, mean_g, mean_r = patch.mean(axis=(0, 1))
    return bool(mean_g > 180 and mean_r < 80 and mean_b < 80)


def _decode_audio_f32(ffmpeg_bin: str, mp4_path: Path) -> np.ndarray:
    proc = subprocess.run(
        [ffmpeg_bin, "-v", "error", "-i", str(mp4_path), "-vn", "-ac", "1", "-ar", "48000", "-f", "f32le", "-"],
        capture_output=True, timeout=30, shell=False, check=False,
    )
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    return np.frombuffer(proc.stdout, dtype="<f4")


# ---------------------------------------------------------------------------
# Unit tests
# ---------------------------------------------------------------------------


def test_animation_cues_without_word_timings_fails_cleanly(tmp_path):
    settings, pid, trust = _base_project(tmp_path)
    img = tmp_path / "bg.png"
    Image.new("RGB", (WIDTH, HEIGHT), "navy").save(img)
    bg_asset, _ = _ingest(settings, pid, img)
    wav_asset = _ingest(settings, pid, _write_pcm(tmp_path / "voice.wav", 22050, 440))
    rev = load_project(settings, pid).revision
    assert timeline_patch_impl(settings, trust, PatchIn(
        project_id=pid,
        base_revision=rev,
        request_id="add-scene",
        ops=[{"op": "insert_clip", "track_id": "V1", "clip_id": "scene0",
              "asset_id": bg_asset, "at_frame": 0, "duration_frames": 90}],
    ))["ok"]
    rev = load_project(settings, pid).revision

    slot = NarrationSlot(
        scene_clip_id="scene0",
        start_frame=0,
        end_frame=90,
        audio_track_id="A1",
        caption_track_id="T1",
        audio_clip_id="voice0",
        caption_clip_id="sub0",
        asset_id=wav_asset[0],
        asset_sha256=wav_asset[1],
        script="Hello world",
        lang="en",
        animation_cues=[NarrationCueSpec(cue_id="c1", trigger_kind="term", match_text="Hello")],
    )
    with pytest.raises(DomainError) as exc:
        plan_narration(settings, pid, rev, slot)
    assert exc.value.payload["code"] == "SCHEMA"
    assert "never fabricated" in exc.value.payload["message"]

    resp = director_impl(settings, DirectorIn(
        action="narration_plan",
        project_id=pid,
        base_revision=rev,
        request_id="cue-no-words",
        narration=slot,
    ), trust_store=trust)
    assert resp["ok"] is False
    assert resp["error"]["code"] == "SCHEMA"


def test_align_with_backend_without_whisper_raises_needs_extra(tmp_path, monkeypatch):
    monkeypatch.delenv("VIDCRAFT_WHISPER_PYTHON", raising=False)
    monkeypatch.setattr(align, "_has_in_process_faster_whisper", lambda: False)

    settings, pid, trust = _base_project(tmp_path)
    img = tmp_path / "bg.png"
    Image.new("RGB", (WIDTH, HEIGHT), "navy").save(img)
    bg_asset, _ = _ingest(settings, pid, img)
    wav_asset = _ingest(settings, pid, _write_pcm(tmp_path / "voice.wav", 22050, 440))
    rev = load_project(settings, pid).revision
    assert timeline_patch_impl(settings, trust, PatchIn(
        project_id=pid,
        base_revision=rev,
        request_id="add-scene",
        ops=[{"op": "insert_clip", "track_id": "V1", "clip_id": "scene0",
              "asset_id": bg_asset, "at_frame": 0, "duration_frames": 90}],
    ))["ok"]
    rev = load_project(settings, pid).revision

    slot = NarrationSlot(
        scene_clip_id="scene0",
        start_frame=0,
        end_frame=90,
        audio_track_id="A1",
        caption_track_id="T1",
        audio_clip_id="voice0",
        caption_clip_id="sub0",
        asset_id=wav_asset[0],
        asset_sha256=wav_asset[1],
        script="Hello world",
        lang="en",
        align_with_backend=True,
    )
    with pytest.raises(DomainError) as exc:
        plan_narration(settings, pid, rev, slot)
    assert exc.value.payload["code"] == "NEEDS_EXTRA"


def test_overflow_conflict_details_and_preserves_unrelated_scenes(tmp_path):
    settings, pid, trust = _base_project(tmp_path, fps_num=30, fps_den=1)
    img0 = tmp_path / "bg0.png"
    img1 = tmp_path / "bg1.png"
    Image.new("RGB", (WIDTH, HEIGHT), "navy").save(img0)
    Image.new("RGB", (WIDTH, HEIGHT), "maroon").save(img1)
    a0, _ = _ingest(settings, pid, img0)
    a1, _ = _ingest(settings, pid, img1)
    # 2.0s WAV = 60 frames at 30fps; slot is only 20 frames (10..30).
    wav_asset = _ingest(settings, pid, _write_pcm(tmp_path / "long.wav", 44100, 440))
    rev = load_project(settings, pid).revision
    assert timeline_patch_impl(settings, trust, PatchIn(
        project_id=pid,
        base_revision=rev,
        request_id="two-scenes",
        ops=[
            {"op": "insert_clip", "track_id": "V1", "clip_id": "scene0", "asset_id": a0, "at_frame": 0, "duration_frames": 50},
            {"op": "insert_clip", "track_id": "V1", "clip_id": "scene1", "asset_id": a1, "at_frame": 50, "duration_frames": 80},
        ],
    ))["ok"]
    before = load_project(settings, pid)

    slot = NarrationSlot(
        scene_clip_id="scene0",
        start_frame=10,
        end_frame=30,
        audio_track_id="A1",
        caption_track_id="T1",
        audio_clip_id="voice0",
        caption_clip_id="sub0",
        asset_id=wav_asset[0],
        asset_sha256=wav_asset[1],
        script="Too long for slot.",
        lang="en",
    )
    resp = director_impl(settings, DirectorIn(
        action="narration_plan",
        project_id=pid,
        base_revision=before.revision,
        request_id="overflow-test",
        narration=slot,
    ), trust_store=trust)
    assert resp["ok"] is False
    err_obj = resp["error"]
    assert err_obj["code"] == "CONFLICT"
    details = err_obj["details"]
    assert details["required_frames"] == 60
    assert details["actual_duration_frames"] == 60
    assert details["available_frames"] == 20
    assert details["available_duration_frames"] == 20
    assert details["overflow_frames"] == 40
    assert details["requires_approval"] is True
    assert details["actual_seconds"] == pytest.approx(2.0, abs=1e-3)
    assert details["available_seconds"] == pytest.approx(20 / 30, abs=1e-3)
    actions = {s["action"]: s for s in err_obj["suggestions"]}
    assert actions["extend_scene_slot"]["required_end_frame"] == 70
    assert "shorten_or_regenerate_narration" in actions
    assert "split_across_scenes" in actions

    after = load_project(settings, pid)
    assert after == before


def test_vcm_props_over_512_kib_rejected_with_schema(tmp_path):
    settings, pid, _trust = _base_project(tmp_path)
    project = load_project(settings, pid)
    oversized = {"blob": "x" * (512 * 1024 + 64)}

    with pytest.raises(DomainError) as exc_add:
        apply_ops(project, [{
            "op": "add_vcm_clip",
            "track_id": "V1",
            "module_id": MODULE_ID,
            "module_hash": "a" * 64,
            "entrypoint": ENTRYPOINT,
            "duration_frames": 60,
            "props": oversized,
        }])
    assert exc_add.value.payload["code"] == "SCHEMA"
    assert "512 KiB" in exc_add.value.payload["message"]

    with_vcm, _ = apply_ops(project, [{
        "op": "add_vcm_clip",
        "track_id": "V1",
        "clip_id": "vcm0",
        "module_id": MODULE_ID,
        "module_hash": "a" * 64,
        "entrypoint": ENTRYPOINT,
        "duration_frames": 60,
        "props": {"first": "y" * (300 * 1024)},
    }])

    with pytest.raises(DomainError) as exc_set:
        apply_ops(with_vcm, [{
            "op": "set_vcm_props",
            "clip_id": "vcm0",
            "props": oversized,
            "mode": "replace",
        }])
    assert exc_set.value.payload["code"] == "SCHEMA"
    assert "512 KiB" in exc_set.value.payload["message"]

    # Incremental merge that crosses 512 KiB must also be rejected
    with pytest.raises(DomainError) as exc_merge:
        apply_ops(with_vcm, [{
            "op": "set_vcm_props",
            "clip_id": "vcm0",
            "props": {"second": "z" * (300 * 1024)},
            "mode": "merge",
        }])
    assert exc_merge.value.payload["code"] == "SCHEMA"
    assert "512 KiB" in exc_merge.value.payload["message"]

    # Non-finite floats (NaN / Infinity) must be rejected with SCHEMA
    for bad_val in (float("nan"), float("inf")):
        with pytest.raises(DomainError) as exc_nan:
            apply_ops(with_vcm, [{
                "op": "set_vcm_props",
                "clip_id": "vcm0",
                "props": {"bad": bad_val},
                "mode": "merge",
            }])
        assert exc_nan.value.payload["code"] == "SCHEMA"
        with pytest.raises(DomainError) as exc_add_nan:
            apply_ops(project, [{
                "op": "add_vcm_clip",
                "track_id": "V1",
                "module_id": MODULE_ID,
                "module_hash": "a" * 64,
                "entrypoint": ENTRYPOINT,
                "duration_frames": 60,
                "props": {"bad": bad_val},
            }])
        assert exc_add_nan.value.payload["code"] == "SCHEMA"


def test_clip_local_vcm_frame_projection_math_rational_and_offset(tmp_path):
    # Project at 30/1 fps, VCM package at 24/1 fps, VCM starts at frame 10 with src_in=5,
    # narration slot starts at frame 40 (so slot.start_frame > vcm.start_frame and src_in > 0).
    settings, pid, _ = _base_project(tmp_path, fps_num=30, fps_den=1)
    sha, trust = _install_vcm_module(settings, pid, tmp_path, fps_num=24, fps_den=1, duration_frames=200)
    project = load_project(settings, pid)
    project.tracks[0].clips = []  # V1 empty
    project.track("V1").clips.append(
        Clip(
            id="scene_vcm",
            asset_id="",
            track_id="V1",
            start_frame=10,
            duration_frames=120,
            src_in=5,
            src_out=125,
            vcm=VcmRef(module_id=MODULE_ID, module_hash=sha, entrypoint=ENTRYPOINT),
        )
    )
    save_revision(settings, project)
    rev = project.revision

    # 2.5s WAV = 75 frames at 30fps, slot [40, 125) inside V1 clip [10, 130)
    wav_asset = _ingest(settings, pid, _write_pcm(tmp_path / "voice.wav", int(2.5 * 22050), 440))
    word_timings = [
        AlignedWordIn(text="Hệ", start_ms=500, end_ms=1000, lang="vi", confidence=0.95),
        AlignedWordIn(text="thống", start_ms=1000, end_ms=1500, lang="vi", confidence=0.92),
        AlignedWordIn(text="Kubernetes.", start_ms=1500, end_ms=2000, lang="en", confidence=0.90),
    ]
    cues = [
        NarrationCueSpec(
            cue_id="term_k8s",
            trigger_kind="term",
            match_text="kubernetes",
            lead_frames=-2,
            hold_frames=12,
            payload={"step": 2},
        ),
        NarrationCueSpec(
            cue_id="sent_0",
            trigger_kind="sentence",
            occurrence=0,
            lead_frames=0,
            hold_frames=4,
        ),
        NarrationCueSpec(
            cue_id="word_0",
            trigger_kind="word_index",
            word_index=0,
            lead_frames=0,
            hold_frames=1,
        ),
    ]
    slot = NarrationSlot(
        scene_clip_id="scene_vcm",
        start_frame=40,
        end_frame=125,
        audio_track_id="A1",
        caption_track_id="T1",
        audio_clip_id="voice0",
        caption_clip_id="sub0",
        asset_id=wav_asset[0],
        asset_sha256=wav_asset[1],
        script="Hệ thống Kubernetes.",
        lang="vi",
        word_timings=word_timings,
        alignment_backend="supplied-test",
        animation_cues=cues,
    )
    resp = director_impl(settings, DirectorIn(
        action="narration_plan",
        project_id=pid,
        base_revision=rev,
        request_id="proj-math",
        narration=slot,
    ), trust_store=trust)
    assert resp["ok"], resp

    narration = resp["data"]["narration"]
    assert narration["timing"]["timing_confidence"] == "forced_alignment_and_pcm"
    assert narration["timing"]["alignment_backend"] == "supplied-test"
    ops = resp["data"]["proposed_patch"]["ops"]
    op_names = [op["op"] for op in ops]
    assert "caption_words" in op_names
    assert "set_vcm_props" in op_names

    set_vcm = next(op for op in ops if op["op"] == "set_vcm_props")
    assert set_vcm["clip_id"] == "scene_vcm"
    assert set_vcm["mode"] == "merge"
    props = set_vcm["props"]
    assert props["narration_revision_key"] == wav_asset[1][:16]

    # Check exact rational projection for "Kubernetes." (1500ms..2000ms at slot.start_frame=40):
    # proj_start = 40 + floor(1500/1000 * 30) = 40 + 45 = 85
    # proj_end   = 40 + ceil(2000/1000 * 30)  = 40 + 60 = 100
    # local_start = floor((85 - 10 + 5) * 24 / 30) + lead(-2) = floor(80 * 4/5) - 2 = 64 - 2 = 62
    # local_end   = ceil((100 - 10 + 5) * 24 / 30) + hold(12) = ceil(95 * 4/5) + 12 = 76 + 12 = 88
    cue_map = {c["cue_id"]: c for c in props["narration_cues"]}
    k8s = cue_map["term_k8s"]
    assert (k8s["proj_start_frame"], k8s["proj_end_frame"]) == (85, 100)
    assert (k8s["local_start_frame"], k8s["local_end_frame"]) == (62, 88)
    assert k8s["payload"] == {"step": 2}

    # Sentence 0 spans words 0..2 (500ms..2000ms -> proj 55..100):
    # local_start = floor((55 - 10 + 5) * 24 / 30) = 40
    # local_end   = ceil((100 - 10 + 5) * 24 / 30) + 4 = 76 + 4 = 80
    sent0 = cue_map["sent_0"]
    assert (sent0["proj_start_frame"], sent0["proj_end_frame"]) == (55, 100)
    assert (sent0["local_start_frame"], sent0["local_end_frame"]) == (40, 80)

    # Word 0 spans 500ms..1000ms -> proj 55..70:
    # local_start = 40, local_end = floor/ceil((70-10+5)*24/30) + 1 = 52 + 1 = 53
    w0_cue = cue_map["word_0"]
    assert (w0_cue["proj_start_frame"], w0_cue["proj_end_frame"]) == (55, 70)
    assert (w0_cue["local_start_frame"], w0_cue["local_end_frame"]) == (40, 53)

    # Reject word timings extending past measured PCM duration
    bad_slot = slot.model_copy(update={
        "word_timings": [AlignedWordIn(text="Late", start_ms=2600, end_ms=2900)],
        "animation_cues": [],
    })
    with pytest.raises(DomainError) as exc_late:
        plan_narration(settings, pid, rev, bad_slot)
    assert exc_late.value.payload["code"] == "SCHEMA"

    # Reject Pydantic invalid word / cue models
    with pytest.raises(ValidationError):
        AlignedWordIn(text="bad", start_ms=100, end_ms=100)
    with pytest.raises(ValidationError):
        NarrationCueSpec(cue_id="bad_term", trigger_kind="term", match_text="   ")
    with pytest.raises(ValidationError):
        NarrationCueSpec(cue_id="bad_idx", trigger_kind="word_index", word_index=None)


def test_vcm_projection_clipping_and_replace_clears_stale_cues(tmp_path):
    # 1. Pre-clip, post-clip, raw_end <= 0, and non-overshooting 24/1 vs 30/1 end projection
    vcm_clip = Clip(
        id="vcm_win",
        asset_id="",
        track_id="V1",
        start_frame=20,
        duration_frames=60,  # active project window [20, 80)
        src_in=10,
        src_out=70,
        vcm=VcmRef(
            module_id=MODULE_ID,
            module_hash="a" * 64,
            entrypoint=ENTRYPOINT,
            local_offset_frames=5,
        ),
    )
    proj_fps = Fraction(30, 1)
    comp_fps = Fraction(24, 1)
    comp_dur = 120

    # Finished before vcm_clip.start_frame -> (0, 0) even with src_in=10 and local_offset_frames=5
    assert _project_to_vcm_local(0, 20, vcm_clip, comp_fps, proj_fps, comp_dur) == (0, 0)
    # Starts at/after vcm_clip.start_frame + duration_frames -> (comp_dur, comp_dur)
    assert _project_to_vcm_local(80, 95, vcm_clip, comp_fps, proj_fps, comp_dur) == (comp_dur, comp_dur)
    # raw_end <= 0 due to negative offset -> (0, 0)
    neg_off_clip = vcm_clip.model_copy(update={
        "src_in": 0,
        "vcm": vcm_clip.vcm.model_copy(update={"local_offset_frames": -5}),
    })
    assert _project_to_vcm_local(20, 22, neg_off_clip, comp_fps, proj_fps, comp_dur, hold_frames=0) == (0, 0)
    # Half-open end at 24/1 vs 30/1: project frames [20, 22) both map to local frame 0, so end must be 1 (not 2)
    zero_off_clip = vcm_clip.model_copy(update={
        "src_in": 0,
        "vcm": vcm_clip.vcm.model_copy(update={"local_offset_frames": 0}),
    })
    assert _project_to_vcm_local(20, 22, zero_off_clip, comp_fps, proj_fps, comp_dur) == (0, 1)

    # 2. Replace mode without word_timings clears stale narration_* props on VCM clip
    settings, pid, trust = _base_project(tmp_path, fps_num=30, fps_den=1)
    sha, trust = _install_vcm_module(settings, pid, tmp_path, fps_num=30, fps_den=1, duration_frames=120)
    bg_path = tmp_path / "bg.png"
    Image.new("RGB", (WIDTH, HEIGHT), "navy").save(bg_path)
    bg_asset, _ = _ingest(settings, pid, bg_path)
    wav1 = _ingest(settings, pid, _write_pcm(tmp_path / "w1.wav", 22050, 440))
    wav2 = _ingest(settings, pid, _write_pcm(tmp_path / "w2.wav", 22050, 660))

    rev = load_project(settings, pid).revision
    setup = timeline_patch_impl(settings, trust, PatchIn(
        project_id=pid,
        base_revision=rev,
        request_id="setup-vcm-replace",
        ops=[
            {"op": "add_track", "track_id": "V2", "type": "overlay"},
            {"op": "insert_clip", "track_id": "V1", "clip_id": "scene0", "asset_id": bg_asset, "at_frame": 0, "duration_frames": 90},
            {
                "op": "add_vcm_clip",
                "track_id": "V2",
                "clip_id": "vcm0",
                "module_id": MODULE_ID,
                "module_hash": sha,
                "entrypoint": ENTRYPOINT,
                "at_frame": 0,
                "duration_frames": 90,
                "props": {},
            },
        ],
    ))
    assert setup["ok"], setup
    rev = int(setup["revision"])

    aligned_slot = NarrationSlot(
        scene_clip_id="scene0",
        start_frame=5,
        end_frame=85,
        audio_track_id="A1",
        caption_track_id="T1",
        audio_clip_id="voice0",
        caption_clip_id="sub0",
        asset_id=wav1[0],
        asset_sha256=wav1[1],
        script="Hello world",
        lang="en",
        target_vcm_clip_id="vcm0",
        word_timings=[
            AlignedWordIn(text="Hello", start_ms=100, end_ms=450, lang="en"),
            AlignedWordIn(text="world", start_ms=450, end_ms=900, lang="en"),
        ],
        animation_cues=[NarrationCueSpec(cue_id="c1", trigger_kind="term", match_text="hello")],
    )
    prop1 = director_impl(settings, DirectorIn(
        action="narration_plan",
        project_id=pid,
        base_revision=rev,
        request_id="install-aligned",
        narration=aligned_slot,
    ), trust_store=trust)
    rev1 = _apply_director(settings, trust, prop1)
    assert load_project(settings, pid).find_clip("vcm0")[1].vcm.props["narration_cues"]

    unaligned_replace = NarrationSlot(
        scene_clip_id="scene0",
        start_frame=5,
        end_frame=85,
        audio_track_id="A1",
        caption_track_id="T1",
        audio_clip_id="voice0",
        caption_clip_id="sub0",
        asset_id=wav2[0],
        asset_sha256=wav2[1],
        script="Plain replacement",
        lang="en",
        previous_audio_asset_id=wav1[0],
        target_vcm_clip_id="vcm0",
    )
    prop2 = director_impl(settings, DirectorIn(
        action="narration_plan",
        project_id=pid,
        base_revision=rev1,
        request_id="replace-unaligned",
        narration=unaligned_replace,
    ), trust_store=trust)
    rev2 = _apply_director(settings, trust, prop2)
    cleared_props = load_project(settings, pid).find_clip("vcm0")[1].vcm.props
    assert cleared_props["narration_cues"] == []
    assert cleared_props["narration_words"] == []
    assert "narration_revision_key" not in cleared_props
    assert rev2 == rev1 + 1


# ---------------------------------------------------------------------------
# Real End-to-End Test: TTS -> Whisper Alignment -> Narration Plan -> MP4 Export
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    not (HAS_BROWSER and HAS_FFMPEG),
    reason="Requires managed Chromium (Playwright) and FFmpeg/ffprobe for E2E VCM + MP4 export",
)
def test_e2e_narration_term_revision_shifts_karaoke_and_vcm_cue_without_touching_scene0(
    tmp_path, staged_caption_font, monkeypatch,
):
    from vidcraft.ai.tts import TtsRequest, TtsSpan, synthesize_speech

    if HAS_REAL_WHISPER:
        monkeypatch.setenv("VIDCRAFT_WHISPER_PYTHON", str(WHISPER_PY))
        monkeypatch.setenv("VIDCRAFT_WHISPER_HUB_CACHE", str(HUB_CACHE))

    font_path, font_family = staged_caption_font
    settings, pid, _ = _base_project(tmp_path, fps_num=30, fps_den=1)
    settings = replace(settings, caption_fonts=(font_family,), whisper_model="tiny")
    font_asset, _ = _ingest(settings, pid, font_path)
    register_font_family(settings, pid, [font_asset], font_family)

    sha, trust = _install_vcm_module(settings, pid, tmp_path, fps_num=30, fps_den=1, duration_frames=180)

    # Create background stills for scene_0 (0..120) and scene_1 (120..300)
    bg0_path = tmp_path / "bg0.png"
    bg1_path = tmp_path / "bg1.png"
    Image.new("RGB", (WIDTH, HEIGHT), (16, 24, 48)).save(bg0_path)
    Image.new("RGB", (WIDTH, HEIGHT), (24, 16, 36)).save(bg1_path)
    bg0_asset, _ = _ingest(settings, pid, bg0_path)
    bg1_asset, _ = _ingest(settings, pid, bg1_path)
    scene0_audio_asset, _ = _ingest(settings, pid, _write_pcm(tmp_path / "scene0_tone.wav", 44100, 440))

    rev = load_project(settings, pid).revision
    setup_res = timeline_patch_impl(settings, trust, PatchIn(
        project_id=pid,
        base_revision=rev,
        request_id="setup-two-scenes",
        ops=[
            {"op": "add_track", "track_id": "V2", "type": "overlay"},
            {"op": "insert_clip", "track_id": "V1", "clip_id": "scene0", "asset_id": bg0_asset, "at_frame": 0, "duration_frames": 120},
            {"op": "insert_clip", "track_id": "V1", "clip_id": "scene1", "asset_id": bg1_asset, "at_frame": 120, "duration_frames": 180},
            {"op": "insert_clip", "track_id": "A1", "clip_id": "audio0", "asset_id": scene0_audio_asset, "at_frame": 15, "duration_frames": 60},
            {
                "op": "add_vcm_clip",
                "track_id": "V2",
                "clip_id": "vcm1",
                "module_id": MODULE_ID,
                "module_hash": sha,
                "entrypoint": ENTRYPOINT,
                "at_frame": 120,
                "duration_frames": 180,
                "props": {},
            },
        ],
    ))
    assert setup_res["ok"], setup_res
    rev = int(setup_res["revision"])

    # Speech #1: target term "Camera" is at the BEGINNING of the sentence.
    script_1 = "Camera moves fast into the bright city."
    # Speech #2: target term "Camera" is shifted LATER in the sentence.
    script_2 = "In the bright city our Camera moves fast."

    wav1_path = tmp_path / "speech1.wav"
    wav2_path = tmp_path / "speech2.wav"
    if HAS_ESPEAK:
        synthesize_speech(TtsRequest(voice_id="en-US", spans=(TtsSpan(lang="en-US", text=script_1),), rate=1.0),
                          wav1_path, backend="espeak-ng")
        synthesize_speech(TtsRequest(voice_id="en-US", spans=(TtsSpan(lang="en-US", text=script_2),), rate=1.0),
                          wav2_path, backend="espeak-ng")
    else:
        _write_pcm(wav1_path, int(3.0 * 22050), 520)
        _write_pcm(wav2_path, int(3.2 * 22050), 740)

    wav1_asset = _ingest(settings, pid, wav1_path)
    wav2_asset = _ingest(settings, pid, wav2_path)

    cue_spec = [NarrationCueSpec(
        cue_id="reveal_target",
        trigger_kind="term",
        match_text="camera",
        lead_frames=0,
        hold_frames=10,
        payload={"highlight": "camera_callout"},
    )]

    use_backend = HAS_ESPEAK and HAS_REAL_WHISPER
    fallback_words_1 = [
        AlignedWordIn(text="Camera", start_ms=100, end_ms=500, lang="en"),
        AlignedWordIn(text="moves", start_ms=500, end_ms=850, lang="en"),
        AlignedWordIn(text="fast", start_ms=850, end_ms=1200, lang="en"),
        AlignedWordIn(text="into", start_ms=1200, end_ms=1550, lang="en"),
        AlignedWordIn(text="the", start_ms=1550, end_ms=1750, lang="en"),
        AlignedWordIn(text="bright", start_ms=1750, end_ms=2150, lang="en"),
        AlignedWordIn(text="city.", start_ms=2150, end_ms=2600, lang="en"),
    ]
    fallback_words_2 = [
        AlignedWordIn(text="In", start_ms=100, end_ms=300, lang="en"),
        AlignedWordIn(text="the", start_ms=300, end_ms=500, lang="en"),
        AlignedWordIn(text="bright", start_ms=500, end_ms=900, lang="en"),
        AlignedWordIn(text="city", start_ms=900, end_ms=1350, lang="en"),
        AlignedWordIn(text="our", start_ms=1350, end_ms=1600, lang="en"),
        AlignedWordIn(text="Camera", start_ms=1600, end_ms=2100, lang="en"),
        AlignedWordIn(text="moves", start_ms=2100, end_ms=2450, lang="en"),
        AlignedWordIn(text="fast.", start_ms=2450, end_ms=2850, lang="en"),
    ]

    slot_1 = NarrationSlot(
        scene_clip_id="scene1",
        start_frame=125,
        end_frame=295,
        audio_track_id="A1",
        caption_track_id="T1",
        audio_clip_id="voice1",
        caption_clip_id="sub1",
        asset_id=wav1_asset[0],
        asset_sha256=wav1_asset[1],
        script=script_1,
        lang="en",
        caption_style_id="caption.lower_third",
        target_vcm_clip_id="vcm1",
        animation_cues=cue_spec,
        align_with_backend=use_backend,
        word_timings=None if use_backend else fallback_words_1,
    )
    prop_1 = director_impl(settings, DirectorIn(
        action="narration_plan",
        project_id=pid,
        base_revision=rev,
        request_id="narration-1",
        narration=slot_1,
    ), trust_store=trust)
    rev_1 = _apply_director(settings, trust, prop_1)

    proj_1 = load_project(settings, pid)
    cue_1 = proj_1.find_clip("vcm1")[1].vcm.props["narration_cues"][0]
    ass_1 = tmp_path / "subs_1.ass"
    assert subtitle_ass.write_ass(proj_1, ass_1, fonts=[font_family]) == ass_1
    ass_1_text = ass_1.read_text(encoding="utf-8")
    assert "Camera" in ass_1_text and "\\kf" in ass_1_text

    mp4_1 = _export_mp4(settings, pid, trust, rev_1)

    # Revise the narration in scene_1: replace with script_2 where "Camera" appears later.
    slot_2 = NarrationSlot(
        scene_clip_id="scene1",
        start_frame=125,
        end_frame=295,
        audio_track_id="A1",
        caption_track_id="T1",
        audio_clip_id="voice1",
        caption_clip_id="sub1",
        asset_id=wav2_asset[0],
        asset_sha256=wav2_asset[1],
        script=script_2,
        lang="en",
        previous_audio_asset_id=wav1_asset[0],
        caption_style_id="caption.lower_third",
        target_vcm_clip_id="vcm1",
        animation_cues=cue_spec,
        align_with_backend=use_backend,
        word_timings=None if use_backend else fallback_words_2,
    )
    prop_2 = director_impl(settings, DirectorIn(
        action="narration_plan",
        project_id=pid,
        base_revision=rev_1,
        request_id="narration-2",
        narration=slot_2,
    ), trust_store=trust)
    rev_2 = _apply_director(settings, trust, prop_2)

    proj_2 = load_project(settings, pid)
    cue_2 = proj_2.find_clip("vcm1")[1].vcm.props["narration_cues"][0]

    # 1. Audio WAV asset & SHA changed in scene_1, while scene_0 stays untouched
    assert wav1_asset[1] != wav2_asset[1]
    assert proj_2.find_clip("voice1")[1].asset_id == wav2_asset[0]
    assert proj_2.find_clip("scene0")[1] == proj_1.find_clip("scene0")[1]
    assert proj_2.find_clip("audio0")[1] == proj_1.find_clip("audio0")[1]
    assert proj_2.find_clip("vcm1")[1].vcm.props["narration_revision_key"] == wav2_asset[1][:16]

    # 2. Subtitles (subs.ass & CaptionWords) updated to the new script & shifted term timestamp
    sub1_words = proj_1.find_clip("sub1")[1].words
    sub2_words = proj_2.find_clip("sub1")[1].words
    cam1 = next(w for w in sub1_words if "camera" in w["text"].casefold())
    cam2 = next(w for w in sub2_words if "camera" in w["text"].casefold())
    assert cam2["start_ms"] > cam1["start_ms"] + 400
    assert cue_2["local_start_frame"] > cue_1["local_start_frame"] + 10
    assert cue_2["proj_start_frame"] > cue_1["proj_start_frame"] + 10

    ass_2 = tmp_path / "subs_2.ass"
    assert subtitle_ass.write_ass(proj_2, ass_2, fonts=[font_family]) == ass_2
    ass_2_text = ass_2.read_text(encoding="utf-8")
    assert ass_2_text != ass_1_text
    assert "our" in ass_2_text and "Camera" in ass_2_text

    mp4_2 = _export_mp4(settings, pid, trust, rev_2)

    # 3. Rendered MP4 verification:
    #    - Cue box in scene_1 shifts from cue_1's frame window to cue_2's frame window!
    early_active_proj = cue_1["proj_start_frame"] + 1
    late_active_proj = cue_2["proj_start_frame"] + 1
    assert early_active_proj < cue_2["proj_start_frame"]
    assert late_active_proj >= cue_1["proj_end_frame"]

    f1_early = _extract_frame_bgr(mp4_1, early_active_proj)
    f2_early = _extract_frame_bgr(mp4_2, early_active_proj)
    f1_late = _extract_frame_bgr(mp4_1, late_active_proj)
    f2_late = _extract_frame_bgr(mp4_2, late_active_proj)

    assert _cue_box_is_green(f1_early), "MP4 #1 must show green cue box at cue_1 onset"
    assert not _cue_box_is_green(f2_early), "MP4 #2 must NOT show green cue box at old cue_1 onset"
    assert not _cue_box_is_green(f1_late), "MP4 #1 must NOT show green cue box at new cue_2 onset"
    assert _cue_box_is_green(f2_late), "MP4 #2 must show green cue box at new cue_2 onset"

    #    - Scene_0 frames (unrelated region [0..120)) remain 100% identical
    for s0_frame in (10, 45, 100):
        b0 = _extract_frame_bgr(mp4_1, s0_frame)
        a0 = _extract_frame_bgr(mp4_2, s0_frame)
        assert np.array_equal(b0, a0), f"Unrelated scene_0 frame {s0_frame} changed after scene_1 edit"

    #    - Scene_0 audio samples [0..120 frames = 0..4s] remain identical, while scene_1 audio changed
    aud_1 = _decode_audio_f32(settings.ffmpeg_bin, mp4_1)
    aud_2 = _decode_audio_f32(settings.ffmpeg_bin, mp4_2)
    s0_end_sample = int(round(115 / 30 * 48000))
    assert np.allclose(aud_1[:s0_end_sample], aud_2[:s0_end_sample], atol=1e-4)
    s1_start_sample = int(round(125 / 30 * 48000))
    s1_end_sample = int(round(250 / 30 * 48000))
    assert not np.allclose(aud_1[s1_start_sample:s1_end_sample], aud_2[s1_start_sample:s1_end_sample], atol=1e-2)

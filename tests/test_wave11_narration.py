"""Verify fixed narration slots through the actual Director and render paths."""
from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import time
import wave
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from pydantic import ValidationError

from vidcraft.app.assets import ingest_local, register_font_family
from vidcraft.app.narration import NarrationSlot
from vidcraft.app.projects import create_project
from vidcraft.codevideo.trust import TrustStore
from vidcraft.mcp.contracts import DirectorIn, PatchIn, PreviewIn, QAInspectIn
from vidcraft.mcp.tools.director import director_impl
from vidcraft.mcp.tools.preview import preview_impl
from vidcraft.mcp.tools.render import qa_inspect_impl, render_export_impl
from vidcraft.mcp.tools.timeline import job_get_impl, timeline_patch_impl
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision

FPS = Fraction(30000, 1001)
WIDTH, HEIGHT = 320, 180
SHOT = 80
SCRIPT = "Học machine learning."
VI_PART = "Học "
EN_PART = "machine learning"
CUT = len(VI_PART + EN_PART)


def _pcm(tmp: Path, name: str, samples: int, freq: int, rate: int = 22050) -> Path:
    path = tmp / f"{name}.wav"
    pcm = (np.sin(2 * np.pi * freq * np.arange(samples) / rate) * 10_000).astype("<i2")
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        audio.writeframes(pcm.tobytes())
    return path


def _ingest(settings, pid, path):
    data = ingest_local(settings, pid, path, mode="copy")
    assert data["asset_id"]
    return data["asset_id"], hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def setup(tmp_path):
    settings = Settings(data_dir=tmp_path / "workspace", allowed_roots=(tmp_path.resolve(),))
    settings.data_dir.mkdir()
    project = create_project(settings, "Narration slots", "youtube_landscape")
    project.canvas.width, project.canvas.height = WIDTH, HEIGHT
    project.timebase.fps_num, project.timebase.fps_den = FPS.numerator, FPS.denominator
    save_revision(settings, project)
    trust = TrustStore(tmp_path / "trust.json")
    pid = project.project_id
    ops = []
    for idx, color in enumerate(("navy", "maroon")):
        path = tmp_path / f"{color}.png"
        Image.new("RGB", (WIDTH, HEIGHT), color).save(path)
        asset, _ = _ingest(settings, pid, path)
        ops.append({"op": "insert_clip", "track_id": "V1", "clip_id": f"scene{idx}",
                    "asset_id": asset, "at_frame": idx * SHOT, "duration_frames": SHOT})
    assert timeline_patch_impl(settings, trust, PatchIn(
        project_id=pid, base_revision=project.revision, request_id="two-scenes", ops=ops,
    ))["ok"]
    return settings, pid, trust


def _proposal(settings, pid, trust, revision, req_id, asset, *, idx=0, **override):
    start = SHOT * idx + 4
    raw = {
        "scene_clip_id": f"scene{idx}", "start_frame": start, "end_frame": SHOT * (idx + 1) - 4,
        "audio_track_id": "A1", "caption_track_id": "T1", "audio_clip_id": f"voice{idx}",
        "caption_clip_id": f"subtitle{idx}", "asset_id": asset[0], "asset_sha256": asset[1],
        "script": SCRIPT, "lang": "vi",
        "language_spans": [
            {"start_char": 0, "end_char": len(VI_PART), "lang": "vi"},
            {"start_char": len(VI_PART), "end_char": CUT, "lang": "en"},
            {"start_char": CUT, "end_char": len(SCRIPT), "lang": "vi"},
        ],
    }
    return director_impl(settings, DirectorIn(
        action="narration_plan", project_id=pid, base_revision=revision, request_id=req_id,
        narration=NarrationSlot.model_validate({**raw, **override}),
    ), trust_store=trust)


def _apply(settings, trust, proposal):
    assert proposal["ok"], proposal
    patch = PatchIn.model_validate(proposal["data"]["proposed_patch"])
    result = timeline_patch_impl(settings, trust, patch)
    assert result["ok"], result
    return result["revision"]


def test_narration_exact_rational_plan_and_scene_bounds(setup, tmp_path):
    settings, pid, trust = setup
    revision = load_project(settings, pid).revision
    source = _ingest(settings, pid, _pcm(tmp_path, "speech", 12_345, 440))
    planned = _proposal(settings, pid, trust, revision, "draft-narration", source)
    assert planned["ok"], planned
    plan = planned["data"]["narration"]
    timing = plan["timing"]
    source_seconds = Fraction(12_345, 22_050)
    assert timing["duration_frames"] == math.ceil(source_seconds * FPS)
    slack = Fraction(timing["caption_end_slack_num"], timing["caption_end_slack_den"])
    assert slack == Fraction(timing["duration_frames"], 1) / FPS - source_seconds
    assert 0 <= slack < 1 / FPS
    assert timing["word_timing"] is None
    assert plan["slot"]["script"] == SCRIPT
    assert plan["slot"]["language_spans"][1]["lang"] == "en"
    assert not load_project(settings, pid).track("A1").clips

    rejected = _proposal(settings, pid, trust, revision, "short-slot", source, end_frame=10)
    assert rejected["error"]["code"] == "CONFLICT"
    assert rejected["error"]["details"]["required_frames"] == timing["duration_frames"]
    outside = _proposal(settings, pid, trust, revision, "outside", source, end_frame=SHOT + 1)
    assert outside["error"]["code"] == "CONFLICT"
    malformed = {**plan["slot"], "language_spans": [{"start_char": 1, "end_char": 4, "lang": "vi"}]}
    with pytest.raises(ValidationError, match="cover the original script"):
        NarrationSlot.model_validate(malformed)
    for codepoint, diagnostic in (("\u0085", "nonblank text"), ("\ud800", "valid string")):
        forbidden = {**plan["slot"], "script": "original" + codepoint, "language_spans": []}
        with pytest.raises(ValidationError, match=diagnostic):
            NarrationSlot.model_validate(forbidden)


def test_narration_exact_hash_and_truncated_pcm(setup, tmp_path):
    from vidcraft.app.assets import asset_paths

    settings, pid, trust = setup
    revision = load_project(settings, pid).revision
    source = _ingest(settings, pid, _pcm(tmp_path, "speech", 18_000, 440))
    unknown = _proposal(settings, pid, trust, revision, "wrong-hash", (source[0], "a" * 64))
    assert unknown["error"]["code"] == "CONFLICT"
    copied = asset_paths(settings, pid)[source[0]]
    copied.write_bytes(copied.read_bytes() + b"x")
    tampered = _proposal(settings, pid, trust, revision, "tampered-hash", source)
    assert tampered["error"]["code"] == "CONFLICT"

    clipped = _pcm(tmp_path, "clipped-wave", 18_000, 440)
    clipped.write_bytes(clipped.read_bytes()[:-128])
    malformed = _proposal(settings, pid, trust, revision, "truncated", _ingest(settings, pid, clipped))
    assert malformed["error"]["code"] == "MEDIA"
    assert load_project(settings, pid).revision == revision


def test_narration_refuses_growth_beyond_the_verified_file_snapshot(setup, tmp_path, monkeypatch):
    from vidcraft.app.assets import asset_paths

    settings, pid, trust = setup
    revision = load_project(settings, pid).revision
    source = _ingest(settings, pid, _pcm(tmp_path, "speech-growing", 16_000, 440))
    copied = asset_paths(settings, pid)[source[0]]
    identity = copied.stat()
    real_fstat = os.fstat
    appended = False

    def growing_fstat(fd):
        nonlocal appended
        probe = real_fstat(fd)
        if not appended and os.path.samestat(probe, identity):
            appended = True
            with copied.open("ab") as writer:
                writer.write(b"unexpected trailing bytes")
        return probe

    monkeypatch.setattr(os, "fstat", growing_fstat)
    rejected = _proposal(settings, pid, trust, revision, "growing-source", source)
    assert appended
    assert rejected["error"]["code"] == "CONFLICT"
    assert "changed during verification" in rejected["error"]["message"]


def test_narration_preserves_anchor_neighbors_and_refuses_mismatched_peer(setup, tmp_path):
    settings, pid, trust = setup
    revision = load_project(settings, pid).revision
    first = _ingest(settings, pid, _pcm(tmp_path, "first", 12_345, 440))
    second = _ingest(settings, pid, _pcm(tmp_path, "second", 17_502, 680))
    installed = _apply(settings, trust, _proposal(settings, pid, trust, revision, "install", first))

    overlapping = _proposal(settings, pid, trust, installed, "overlap", second,
                            audio_clip_id="different-audio", caption_clip_id="different-caption")
    assert overlapping["error"]["code"] == "CONFLICT"
    mismatched = _proposal(settings, pid, trust, installed, "mismatch", second,
                           previous_audio_asset_id=second[0])
    assert mismatched["error"]["code"] == "CONFLICT"
    stale = _proposal(settings, pid, trust, revision, "stale", second, previous_audio_asset_id=first[0])
    assert stale["error"]["code"] == "CONFLICT"

    styled = timeline_patch_impl(settings, trust, PatchIn(
        project_id=pid, base_revision=installed, request_id="existing-audio-gain-and-caption-font", ops=[
            {"op": "set_gain", "clip_id": "voice0", "gain_db": -2},
            {"op": "set_caption_font", "clip_id": "subtitle0", "family": "Arial"},
        ],
    ))
    assert styled["ok"], styled
    updated = _apply(settings, trust, _proposal(settings, pid, trust, styled["revision"], "revision", second,
                                               previous_audio_asset_id=first[0]))
    current = load_project(settings, pid)
    assert current.revision == updated
    audio = current.find_clip("voice0")[1]
    caption = current.find_clip("subtitle0")[1]
    assert (audio.asset_id, audio.gain_db, audio.src_in) == (second[0], -2, 0)
    assert (caption.text, caption.lang, caption.font_family, caption.words) == (SCRIPT, "vi", "Arial", [])
    assert audio.start_frame == caption.start_frame == 4
    assert audio.duration_frames == caption.duration_frames


def _run(argv: list[str]) -> bytes:
    result = subprocess.run(argv, capture_output=True, timeout=30, shell=False)
    assert result.returncode == 0, result.stderr.decode(errors="replace")[-800:]
    return result.stdout


def _export(settings, pid, trust, revision):
    qa = qa_inspect_impl(settings, trust, QAInspectIn(project_id=pid, revision=revision, strict=True))
    assert qa["ok"] and qa["data"]["preflight"]["ok"], qa
    exported = render_export_impl(settings, trust, pid, strict=True,
                                  resolution=f"{WIDTH}x{HEIGHT}", preset="veryfast")
    assert exported["ok"], exported
    data = exported["data"]
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        info = job_get_impl(settings, pid, data["job_id"])
        assert info["ok"], info
        job = info["data"]["job"]
        if job["status"] == "completed":
            return Path(job["artifacts"]["export"])
        assert job["status"] in {"queued", "running"}, job
        time.sleep(data["poll_interval_ms"] / 1000)
    pytest.fail("narration MP4 export timed out")


def _window(samples: np.ndarray, t0: Fraction, t1: Fraction) -> np.ndarray:
    return samples[round(t0 * 48000):round(t1 * 48000)]


def _frequency(samples: np.ndarray) -> float:
    mag = np.abs(np.fft.rfft(samples * np.hanning(len(samples))))
    return float(np.argmax(mag) * 48000 / len(samples))


@pytest.mark.skipif(not all(shutil.which(binary) for binary in ("ffmpeg", "ffprobe")),
                    reason="requires FFmpeg and FFprobe")
def test_real_preview_and_delivery_after_localized_narration_revision(setup, tmp_path, staged_caption_font):
    settings, pid, trust = setup
    font, family = staged_caption_font
    settings = replace(settings, caption_fonts=(family,))
    font_asset, _ = _ingest(settings, pid, font)
    register_font_family(settings, pid, [font_asset], family)
    revision = load_project(settings, pid).revision
    initial = _ingest(settings, pid, _pcm(tmp_path, "initial-voice", 11_500, 440))
    revised = _ingest(settings, pid, _pcm(tmp_path, "revision-voice", 20_100, 680))
    adjacent = _ingest(settings, pid, _pcm(tmp_path, "adjacent-voice", 12_500, 880))
    revision = _apply(settings, trust, _proposal(settings, pid, trust, revision, "initial-voice", initial))
    revision = _apply(settings, trust, _proposal(settings, pid, trust, revision, "adjacent-voice", adjacent, idx=1))

    def frame(rev, n):
        response = preview_impl(settings, trust, PreviewIn(project_id=pid, revision=rev, frame=n,
                                                            quality="full", inline=False))
        assert response["ok"], response
        return Path(response["data"]["path"]).read_bytes()

    before, untouched_before = frame(revision, 25), frame(revision, SHOT + 10)
    video_before = _export(settings, pid, trust, revision)
    project_before = load_project(settings, pid)
    revision = _apply(settings, trust, _proposal(settings, pid, trust, revision, "replace-voice", revised,
                                               previous_audio_asset_id=initial[0], script="Hiểu machine learning.",
                                               language_spans=[]))
    project_after = load_project(settings, pid)
    for clip in ("scene0", "scene1", "voice1", "subtitle1"):
        assert project_after.find_clip(clip)[1] == project_before.find_clip(clip)[1]
    after = frame(revision, 25)
    assert hashlib.sha256(before).digest() != hashlib.sha256(after).digest()
    assert frame(revision, SHOT + 10) == untouched_before
    (tmp_path / "before-revision.png").write_bytes(before)
    (tmp_path / "after-revision.png").write_bytes(after)
    video_after = _export(settings, pid, trust, revision)

    audio = []
    for path in (video_before, video_after):
        streams = json.loads(_run([settings.ffprobe_bin, "-v", "error", "-show_entries",
                                   "stream=codec_type,nb_frames,avg_frame_rate", "-of", "json", str(path)]))["streams"]
        picture = next(stream for stream in streams if stream["codec_type"] == "video")
        assert Fraction(picture["avg_frame_rate"]) == FPS
        assert int(picture["nb_frames"]) == 2 * SHOT
        samples = np.frombuffer(_run([settings.ffmpeg_bin, "-v", "error", "-i", str(path), "-vn",
                                      "-ac", "1", "-ar", "48000", "-f", "f32le", "-"]), dtype="<f4")
        assert abs(len(samples) - round(2 * SHOT / FPS * 48000)) <= 1024
        # Detect the start of the tone below the intentional limiter edge
        # fade. A full-amplitude gate also measures the rise of that fade.
        first_audible = int(np.flatnonzero(np.abs(samples) > .008)[0])
        assert abs(first_audible / 48000 - float(4 / FPS)) < .008
        audio.append(samples)
    assert [_frequency(_window(src, Fraction(1, 4), Fraction(9, 20))) for src in audio] == [440, 680]
    unchanged = [_window(src, 89 / FPS, 96 / FPS) for src in audio]
    assert all(abs(_frequency(window) - 880) < 7 for window in unchanged)
    assert np.corrcoef(*unchanged)[0, 1] > .99
    initial_expired, revision_active = [_window(src, 26 / FPS, 29 / FPS) for src in audio]
    assert np.sqrt(np.mean(initial_expired ** 2)) < .005
    assert np.sqrt(np.mean(revision_active ** 2)) > .08


@pytest.mark.skipif(not shutil.which("espeak-ng"), reason="optional eSpeak NG comparison voice")
def test_local_tts_narration_keeps_original_multilingual_caption(setup, tmp_path):
    from vidcraft.ai.tts import PronunciationOverride, TtsRequest, TtsSpan, synthesize_speech

    settings, pid, trust = setup
    spans = (TtsSpan(text=VI_PART, lang="vi"), TtsSpan(text=EN_PART, lang="en"), TtsSpan(text=".", lang="vi"))
    term = PronunciationOverride(id="term-phonetic", term="machine", reading="machinery", lang="en", approved=True)
    request = TtsRequest(voice_id="vi", spans=spans, lexicon=(term,), rate=1.4)
    result = synthesize_speech(request, tmp_path / "speech-vi-en.wav", backend="espeak-ng")
    asset = _ingest(settings, pid, result.path)
    assert asset[1] == result.sha256 and result.pronunciation_overrides
    base = load_project(settings, pid).revision
    plan = _proposal(settings, pid, trust, base, "tts-lexicon", asset)
    revision = _apply(settings, trust, plan)
    assert plan["data"]["narration"]["timing"]["samples"] == result.samples
    caption = load_project(settings, pid).find_clip("subtitle0")[1]
    assert caption.text == SCRIPT and "machinery" not in caption.text and revision == base + 1

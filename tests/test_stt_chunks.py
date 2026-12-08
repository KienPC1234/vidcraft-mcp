from __future__ import annotations

import os
import shutil
import subprocess
import sys
import types
import threading
import time
import wave

import pytest

from vidcraft.ai.options import SttOptions, SttSourceRange
from vidcraft.app.assets import ingest_local
from vidcraft.app.projects import create_project
from vidcraft.domain.errors import DomainError
from vidcraft.mcp.contracts import TranscriptTranscribeIn
from vidcraft.mcp.tools.media import transcript_transcribe_impl
from vidcraft.media import stt, stt_chunks, transcripts
from vidcraft.settings import Settings
from vidcraft.storage.jobs import Cancelled, JobContext, get_job


def _audio_project(tmp_path, wav):
    settings = Settings(data_dir=tmp_path / "workspace")
    if not shutil.which(settings.ffmpeg_bin) or not shutil.which(settings.ffprobe_bin):
        pytest.skip("pinned FFmpeg and ffprobe required")
    project = create_project(settings, "Speech transcript chunks", "square_social")
    asset = ingest_local(settings, project.project_id, wav)
    return settings, project.project_id, asset["asset_id"]


def _wav(path, rate, samples):
    with wave.open(str(path), "wb") as writer:
        writer.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        writer.writeframes(samples)


@pytest.fixture
def chunk_project(tmp_path, monkeypatch):
    path = tmp_path / "long.wav"
    _wav(path, 16000, b"\0" * (2 * 16000 * 117))
    settings, project, asset = _audio_project(tmp_path, path)
    model = tmp_path / "checkpoint"
    model.mkdir()
    monkeypatch.setattr(stt_chunks, "_model_identity",
                        lambda *args: (model, {}, "pinned-model", ("fixture",)))
    return settings, project, asset


def test_chunked_resumes_after_cancel_and_preserves_absolute_seam(chunk_project, monkeypatch):
    settings, project_id, asset = chunk_project
    windows = []

    def decode(settings, source, opts, window, ctx, *, report_progress):
        windows.append((window.start_ms, window.end_ms))
        assert window.duration_ms <= 60000
        if window.start_ms == 0:
            cues = [{"start_ms": 55100, "end_ms": 56200, "text": "duplicate at seam"}]
        elif window.start_ms == 54000:
            cues = [{"start_ms": 55400, "end_ms": 57300, "text": "duplicate at seam",
                     "words": [{"start_ms": 55440, "end_ms": 55500, "text": "duplicate"}]}]
        else:
            cues = [{"start_ms": 115000, "end_ms": 116000, "text": "last chunk"}]
        return {"cues": cues, "detected": "en", "language_probability": 0.95}

    monkeypatch.setattr(stt_chunks, "_decode_stt", decode)
    cancel = threading.Event()
    progress = JobContext("fixture", cancel, lambda stage, done, total: cancel.set() if done == 1 else None,
                          lambda process: None)
    with pytest.raises(Cancelled):
        stt.transcribe(settings, project_id, asset, engine="faster-whisper", chunked=True, ctx=progress)
    assert windows == [(0, 58000)]
    assert not transcripts.transcript_path(settings, project_id, asset).exists()

    got = stt.transcribe(settings, project_id, asset, engine="faster-whisper", chunked=True)
    assert windows == [(0, 58000), (54000, 114000), (110000, 117000)]
    assert got["chunks_reused"] == 1
    assert [cue["start_ms"] for cue in got["cues"]] == [55400, 115000]
    assert got["cues"][0]["words"][0]["start_ms"] == 55440
    assert got["cues"][0]["review_flags"] == ["chunk_boundary"]
    job = transcripts.apply_machine_transcript(settings, project_id, asset, got)
    assert job["attached"] and job["chunks_reused"] == 1
    page = transcripts.read_page(settings, project_id, asset, 0, 1)
    assert page["next_offset"] == 1
    assert page["cues"][0]["review_flags"] == ["chunk_boundary"]
    assert page["provenance"]["chunks"][0]["language_probability"] == 0.95


def test_shifted_matching_midpoints_do_not_erase_speech_at_seam():
    rows = stt_chunks._tag_window_cues(
        (stt_chunks._Cue(start_ms=55400, end_ms=56800, text="seam"),), 0, 56000, 117000, "en", 0)
    rows.extend(stt_chunks._tag_window_cues(
        (stt_chunks._Cue(start_ms=55300, end_ms=56500, text="seam"),), 56000, 112000, 117000, "en", 1))
    joined = stt_chunks._reconcile(rows)
    assert len(joined) == 1
    assert joined[0]["text"] == "seam"
    assert joined[0]["review_flags"] == ["chunk_boundary"]


def test_chunked_refuses_unverified_source_and_unpinned_modes(chunk_project, monkeypatch):
    settings, project_id, asset = chunk_project
    monkeypatch.setattr(stt_chunks, "_digest", lambda *args: "not-ingested-digest")
    with pytest.raises(DomainError) as invalid:
        stt.transcribe(settings, project_id, asset, engine="faster-whisper", chunked=True)
    assert invalid.value.payload["code"] == "CONFLICT"
    with pytest.raises(DomainError) as invalid:
        stt.transcribe(settings, project_id, asset, engine="faster-whisper", device="cuda", chunked=True)
    assert invalid.value.payload["code"] == "UNSUPPORTED"
    refused = transcript_transcribe_impl(settings, TranscriptTranscribeIn(
        project_id=project_id, asset_id=asset, chunked=True,
        source_range=SttSourceRange(start_ms=0, end_ms=1000),
    ))
    assert refused["error"]["code"] == "SCHEMA"


def test_chunked_cache_changes_with_language_policy_and_model(chunk_project, monkeypatch):
    settings, project_id, asset = chunk_project
    monkeypatch.setattr(stt_chunks, "_decode_stt", lambda *args, **kwargs: {"cues": []})
    opts = dict(engine="faster-whisper", chunked=True)
    assert stt.transcribe(settings, project_id, asset, **opts)["chunks_reused"] == 0
    assert stt.transcribe(settings, project_id, asset, **opts)["chunks_reused"] == 3
    assert stt.transcribe(settings, project_id, asset, language="vi", **opts)["chunks_reused"] == 0
    monkeypatch.setattr(stt_chunks, "_model_identity",
                        lambda *args: (settings.data_dir, {}, "changed-model", ("fixture",)))
    assert stt.transcribe(settings, project_id, asset, **opts)["chunks_reused"] == 0


def test_checkpoint_identity_hashes_model_contents_not_timestamps(tmp_path, monkeypatch):
    sdk = types.ModuleType("faster_whisper.utils")
    sdk.available_models = lambda: ["tiny"]
    monkeypatch.setitem(sys.modules, "faster_whisper.utils", sdk)
    monkeypatch.setattr(stt_chunks, "version", lambda name: "fixture")
    model = tmp_path / "model"
    model.mkdir()
    for name in ("model.bin", "tokenizer.json", "config.json", "vocabulary.txt"):
        (model / name).write_bytes(b"one")
    settings = Settings(data_dir=tmp_path / "workspace")
    options = SttOptions(model=str(model))
    with pytest.raises(DomainError) as unregistered:
        stt_chunks._model_identity(settings, options, False, None)
    assert unregistered.value.payload["code"] == "POLICY"
    _, _, first, _ = stt_chunks._model_identity(settings, options, True, None)
    weights = model / "model.bin"
    stat = weights.stat()
    weights.write_bytes(b"two")
    os.utime(weights, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    _, _, second, _ = stt_chunks._model_identity(settings, options, True, None)
    assert first != second


def test_corrupt_chunk_is_not_published_as_valid(chunk_project, monkeypatch):
    settings, project_id, asset = chunk_project
    monkeypatch.setattr(stt_chunks, "_decode_stt", lambda *args, **kwargs: {"cues": []})
    req = dict(engine="faster-whisper", chunked=True)
    stt.transcribe(settings, project_id, asset, **req)
    for checkpoint in settings.project_dir(project_id).glob("renders/cache/stt/*/000.json"):
        checkpoint.write_text('{"unexpected": true}', encoding="utf-8")
    with pytest.raises(DomainError) as invalid:
        stt.transcribe(settings, project_id, asset, **req)
    assert invalid.value.payload["code"] == "POLICY"
    assert not transcripts.transcript_path(settings, project_id, asset).exists()


@pytest.mark.skipif(os.environ.get("VIDCRAFT_TEST_STT_CHUNKS") != "1",
                    reason="requires explicit opt-in with a cached Whisper Tiny and local eSpeak NG")
def test_real_whisper_chunks_resume_and_attach_through_mcp(tmp_path):
    voice = tmp_path / "sentence.wav"
    binary = shutil.which("espeak-ng")
    assert binary is not None
    subprocess.run([binary, "-v", "en-us", "-w", str(voice), "Machine learning predicts customer churn."],
                   check=True, timeout=10)
    with wave.open(str(voice), "rb") as reader:
        rate = reader.getframerate()
        phrase = reader.readframes(reader.getnframes())
    offsets = (3, 55, 73, 113)
    samples = bytearray(2 * rate * 117)
    for second in offsets:
        start = second * rate * 2
        samples[start:start + len(phrase)] = phrase
    source = tmp_path / "long-speech.wav"
    _wav(source, rate, samples)
    settings, project_id, asset_id = _audio_project(tmp_path, source)

    event = threading.Event()

    def checkpoint(stage, done, total):
        if stage == "transcribing_chunks" and done == 1:
            event.set()

    ctx = JobContext("will-cancel", event, checkpoint, lambda process: None)
    with pytest.raises(Cancelled):
        stt.transcribe(settings, project_id, asset_id, model="tiny", engine="faster-whisper",
                       chunked=True, device="cpu", language="en", ctx=ctx)
    assert not transcripts.transcript_path(settings, project_id, asset_id).exists()

    queued = transcript_transcribe_impl(settings, TranscriptTranscribeIn(
        project_id=project_id, asset_id=asset_id, engine="faster-whisper", model="tiny",
        chunked=True, device="cpu", language="en",
    ))
    assert queued["ok"], queued
    job = queued["data"]
    deadline = time.monotonic() + 120
    while job["status"] in ("queued", "running") and time.monotonic() < deadline:
        time.sleep(job["poll_interval_ms"] / 1000)
        job = get_job(settings, project_id, job["job_id"])
    assert job["status"] == "completed", job
    result = job["artifacts"]
    assert result["chunks_reused"] == 1
    assert result["attached"] is True and result["requires_review"] is True
    assert result["words"] > 0
    page = transcripts.read_page(settings, project_id, asset_id, 0, 20)
    assert any(112000 <= cue["start_ms"] < 115000 for cue in page["cues"])
    assert any(2000 <= cue["start_ms"] < 5000 for cue in page["cues"])
    assert all(a["end_ms"] <= b["start_ms"] for a, b in zip(page["cues"], page["cues"][1:]))
    assert all(cue["end_ms"] - cue["start_ms"] < 6000 for cue in page["cues"])

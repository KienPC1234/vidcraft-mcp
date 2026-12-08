from __future__ import annotations

import shutil
import subprocess
import time
import wave

import pytest
from pydantic import ValidationError

from vidcraft.ai.options import SttSourceRange
from vidcraft.app.projects import create_project
from vidcraft.app.service import ingest_local
from vidcraft.domain.errors import DomainError
from vidcraft.media import stt, transcripts
from vidcraft.mcp.contracts import TranscriptTranscribeIn
from vidcraft.mcp.tools.media import transcript_transcribe_impl
from vidcraft.settings import Settings
from vidcraft.storage.jobs import get_job


@pytest.fixture()
def delayed_audio(tmp_path):
    settings = Settings(data_dir=tmp_path / "workspace")
    if not shutil.which(settings.ffmpeg_bin) or not shutil.which(settings.ffprobe_bin):
        pytest.skip("pinned FFmpeg and ffprobe required for generated media fixture")
    source = tmp_path / "delay.mkv"
    subprocess.run([
        settings.ffmpeg_bin, "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=size=64x64:rate=25:duration=3",
        "-itsoffset", "1", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:duration=1",
        "-map", "0:v", "-map", "1:a", "-c:v", "ffv1", "-c:a", "pcm_s16le", str(source),
    ], check=True, timeout=15)
    project = create_project(settings, "STT source range", "square_social")
    asset_id = ingest_local(settings, project.project_id, source)["asset_id"]
    return settings, project.project_id, asset_id


@pytest.mark.parametrize("start,end", [(1000, 1000), (1000, 0), (0, 60_001), (-1, 1000), (0.1, 1000)])
def test_range_requires_bounded_integer_source_milliseconds(start, end):
    with pytest.raises(ValidationError, match="start_ms|end_ms|source_range"):
        SttSourceRange(start_ms=start, end_ms=end)


def test_background_range_preserves_source_timing_and_existing_transcript(delayed_audio, monkeypatch):
    from vidcraft.ai.builtins import FasterWhisperStt

    settings, project_id, asset_id = delayed_audio
    transcripts.attach_transcript(settings, project_id, asset_id, text="Human-reviewed transcript")
    transcript = transcripts.transcript_path(settings, project_id, asset_id)
    original = transcript.read_bytes()

    def run_stt(self, settings, wav, opts):
        with wave.open(wav, "rb") as decoded:
            assert decoded.getframerate() == 16000
            assert decoded.getnframes() == 16000
            assert decoded.readframes(8000) == b"\0" * 16000
            assert any(decoded.readframes(160))
        return {"cues": [
            {"start_ms": 520, "end_ms": 1200, "text": "xin chào", "lang": "vi",
             "words": [{"start_ms": 520, "end_ms": 700, "text": "xin"},
                       {"start_ms": 800, "end_ms": 1030, "text": "chào"}]},
            {"start_ms": 1100, "end_ms": 1200, "text": "out of range"},
        ], "detected": "vi", "model": "timing-fixture"}

    monkeypatch.setattr(FasterWhisperStt, "available", lambda self: True)
    monkeypatch.setattr(FasterWhisperStt, "transcribe", run_stt)
    options = TranscriptTranscribeIn(
        project_id=project_id, asset_id=asset_id, engine="faster-whisper",
        max_sec=1.0, source_range=SttSourceRange(start_ms=500, end_ms=1500),
    )
    queued = transcript_transcribe_impl(settings, options)
    assert queued["ok"], queued
    job = queued["data"]
    for _ in range(10):
        time.sleep(job["poll_interval_ms"] / 1000)
        job = get_job(settings, project_id, job["job_id"])
        if job["status"] not in ("queued", "running"):
            break
    assert job["status"] == "completed", job
    result = job["artifacts"]
    assert result["source_range"] == {"start_ms": 500, "end_ms": 1500}
    assert result["language"] == "vi"
    assert result["attached"] is False
    assert result["requires_review"] is True
    assert result["cues"] == [{
        "start_ms": 1020, "end_ms": 1500, "text": "xin chào", "lang": "vi",
        "words": [{"start_ms": 1020, "end_ms": 1200, "text": "xin"},
                  {"start_ms": 1300, "end_ms": 1500, "text": "chào"}],
    }]
    refused = transcript_transcribe_impl(settings, options.model_copy(update={"replace_existing": True}))
    assert refused["error"]["code"] == "SCHEMA"
    with pytest.raises(DomainError) as exc:
        transcripts.apply_machine_transcript(settings, project_id, asset_id, result, replace_existing=True)
    assert exc.value.payload["code"] == "SCHEMA"
    assert transcript.read_bytes() == original


def test_window_past_available_audio_returns_no_cues(delayed_audio, monkeypatch):
    from vidcraft.ai.builtins import FasterWhisperStt

    def unexpected(*args):
        pytest.fail("the engine was invoked on an empty audio window")

    monkeypatch.setattr(FasterWhisperStt, "available", lambda self: True)
    monkeypatch.setattr(FasterWhisperStt, "transcribe", unexpected)
    settings, project_id, asset_id = delayed_audio
    result = stt.transcribe(
        settings, project_id, asset_id, engine="faster-whisper",
        source_range=SttSourceRange(start_ms=2100, end_ms=2900),
    )
    assert result["cues"] == []
    assert result["attached"] is False
    assert result["requires_review"] is False
    assert not transcripts.transcript_path(settings, project_id, asset_id).exists()


def test_window_past_asset_end_is_a_typed_error(delayed_audio):
    settings, project_id, asset_id = delayed_audio
    with pytest.raises(DomainError) as exc:
        stt.transcribe(
            settings, project_id, asset_id, engine="faster-whisper",
            source_range=SttSourceRange(start_ms=1020, end_ms=3001),
        )
    assert exc.value.payload["code"] == "SCHEMA"

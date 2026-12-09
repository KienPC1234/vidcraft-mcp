from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import threading
import time
import wave
from pathlib import Path

import pytest
from fastmcp.exceptions import ValidationError as ToolValidationError
from pydantic import ValidationError

from vidcraft.app import speech
from vidcraft.app.projects import create_project
from vidcraft.domain.errors import err
from vidcraft.mcp.contracts import AssetIngestIn, SpeechSynthesizeIn
from vidcraft.mcp.tools.project import asset_ingest_impl
from vidcraft.mcp.tools.speech import speech_synthesize_impl
from vidcraft.settings import Settings
from vidcraft.storage import jobs


@pytest.fixture
def project(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path / "workspace", allowed_roots=(tmp_path,))
    monkeypatch.setattr(jobs, "_MANAGER", jobs._Manager())
    item = create_project(settings, "Narration", "youtube_landscape")
    yield settings, item.project_id, item.revision
    jobs._MANAGER._pool.shutdown(wait=True)


def _params(project_id, *, backend="espeak-ng", private_text="Machine learning và dữ liệu."):
    return SpeechSynthesizeIn(project_id=project_id, backend=backend, request={
        "voice_id": "vi", "spans": [{"lang": "vi", "text": private_text}],
    })


def _job(settings, project_id, accepted):
    assert accepted["ok"], accepted
    assert "dedupe_key" not in accepted["data"]
    job_id = accepted["data"]["job_id"]
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        record = jobs.get_job(settings, project_id, job_id)
        if record["status"] not in {"queued", "running"}:
            return record
        time.sleep(0.025)
    pytest.fail("Speech job did not finish")


def _artifacts(settings, project_id) -> list[Path]:
    root = settings.project_dir(project_id) / "renders" / "speech"
    return list(root.iterdir()) if root.exists() else []


@pytest.mark.skipif(shutil.which("espeak-ng") is None, reason="requires local eSpeak NG")
def test_real_speech_job_wav_ingest_and_pinned_profile(project):
    settings, pid, revision = project
    secret = "Machine learning và cụm riêng tư."
    result = _job(settings, pid, speech_synthesize_impl(settings, _params(pid, private_text=secret)))
    assert result["status"] == "completed", result
    assert result["revision"] == revision
    art = result["artifacts"]
    speech_path = Path(art["speech"])
    assert _artifacts(settings, pid) == [speech_path]
    assert hashlib.sha256(speech_path.read_bytes()).hexdigest() == art["sha256"]
    with wave.open(str(speech_path), "rb") as audio:
        assert audio.getnframes() == art["samples"] > 0
        assert audio.getframerate() == art["sample_rate"] == 22050
        assert audio.getnchannels() == art["channels"] == 1
    assert art["spans"] == [{"lang": "vi"}]
    assert art["license"] and art["model_source_url"]
    ingested = asset_ingest_impl(settings, AssetIngestIn(project_id=pid, path=str(speech_path)))
    assert ingested["ok"], ingested
    assert ingested["data"]["asset"]["kind"] == "audio"
    spec = SpeechSynthesizeIn(project_id=pid, profile={
        "id": "lesson", "revision": 1, "backend": "espeak-ng", "voice_id": "vi",
        "model": art["model"], "model_version": art["model_version"],
        "sample_rate": art["sample_rate"], "locales": ["vi"],
    }, script={"spans": [{"lang": "vi", "text": secret}]})
    pinned = _job(settings, pid, speech_synthesize_impl(settings, spec))
    assert pinned["status"] == "completed", pinned
    assert pinned["artifacts"]["sha256"] == art["sha256"]
    assert pinned["artifacts"]["profile"]["id"] == "lesson"
    assert len(pinned["artifacts"]["profile"]["sha256"]) == 64
    encoded = (settings.project_dir(pid) / "meta" / "jobs.json").read_text(encoding="utf-8")
    assert secret not in encoded


@pytest.mark.skipif(shutil.which("espeak-ng") is None, reason="requires local eSpeak NG")
@pytest.mark.parametrize("boundary", ["after_inference", "after_rename"])
def test_cancel_real_speech_at_publication_boundary(project, monkeypatch, boundary):
    settings, pid, _ = project
    waiting = threading.Event()
    release = threading.Event()

    def wait_for_cancel():
        waiting.set()
        assert release.wait(10)

    if boundary == "after_inference":
        original = speech.synthesize_speech

        def hold_inference(*args, **kwargs):
            result = original(*args, **kwargs)
            wait_for_cancel()
            return result

        monkeypatch.setattr(speech, "synthesize_speech", hold_inference)
    else:
        monkeypatch.setattr(speech, "sync_directory", lambda root: wait_for_cancel())

    inp = _params(pid)
    result = speech_synthesize_impl(settings, inp)
    assert result["ok"], result
    job_id = result["data"]["job_id"]
    try:
        assert waiting.wait(10)
        duplicate = speech_synthesize_impl(settings, inp)
        assert duplicate["data"]["job_id"] == job_id
        wavs = list((settings.project_dir(pid) / "renders" / "speech").glob("*.wav"))
        assert len(wavs) == int(boundary == "after_rename")
        assert jobs.cancel_job(settings, pid, job_id)["cancelled"]
    finally:
        release.set()
    finished = _job(settings, pid, result)
    assert finished["status"] == "cancelled", finished
    assert finished["error"]["code"] == "CANCELLED"
    assert finished["artifacts"] == {}
    assert _artifacts(settings, pid) == []


def test_speech_job_redacts_backend_details_and_preserves_failure(project, monkeypatch):
    settings, pid, _ = project

    def fails(*args, **kwargs):
        raise err("POLICY", "backend private transcript details", location={"path": "private path"})

    monkeypatch.setattr(speech, "synthesize_speech", fails)
    failed = _job(settings, pid, speech_synthesize_impl(settings, _params(pid)))
    assert failed["status"] == "failed"
    assert failed["error"]["code"] == "POLICY"
    assert "private" not in json.dumps(failed)
    assert failed["artifacts"] == {}
    assert _artifacts(settings, pid) == []


def test_speech_contract_rejects_output_paths_and_mixed_forms(project):
    settings, pid, _ = project
    inp = _params(pid)
    with pytest.raises(ValidationError):
        SpeechSynthesizeIn.model_validate({**inp.model_dump(), "path": "elsewhere.wav"})
    with pytest.raises(ValidationError):
        SpeechSynthesizeIn.model_validate({**inp.model_dump(), "script": {"spans": inp.request.spans}})
    missing = speech_synthesize_impl(settings, _params("not_a_project"))
    assert missing["error"]["code"] == "NOT_FOUND"


def test_speech_output_directory_cannot_redirect_outside_project(project, tmp_path):
    settings, pid, _ = project
    redirected = tmp_path / "outside"
    redirected.mkdir()
    destination = settings.project_dir(pid) / "renders" / "speech"
    try:
        destination.symlink_to(redirected, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks unavailable")
    refused = speech_synthesize_impl(settings, _params(pid))
    assert refused["error"]["code"] == "POLICY"
    assert list(redirected.iterdir()) == []


def test_speech_argument_validation_redacts_values_at_mcp_boundary():
    from vidcraft.mcp.server import mcp

    args = {"inp": {"project_id": "test", "request": {"voice_id": "vi", "spans": [
        {"lang": "invalid!tag", "text": "private narration"},
    ]}}}
    with pytest.raises(ToolValidationError) as exc:
        asyncio.run(mcp.call_tool("speech_synthesize", args))
    assert "Speech arguments did not match" in str(exc.value)
    assert "private narration" not in str(exc.value)


@pytest.mark.skipif(shutil.which("espeak-ng") is None, reason="requires local eSpeak NG")
def test_failed_job_metadata_publication_removes_the_wav(project, monkeypatch):
    settings, pid, _ = project
    manager = jobs._MANAGER
    original = manager._save

    def fail_completion(settings, project_id):
        records = (record for record in manager._jobs.values() if record["project_id"] == project_id)
        if any(record["status"] == "completed" for record in records):
            raise OSError("metadata write failed")
        return original(settings, project_id)

    monkeypatch.setattr(manager, "_save", fail_completion)
    failed = _job(settings, pid, speech_synthesize_impl(settings, _params(pid)))
    assert failed["status"] == "failed"
    assert failed["artifacts"] == {}
    assert _artifacts(settings, pid) == []

"""Queue local narration and publish a verified WAV within the project."""
from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from uuid import uuid4

from vidcraft.ai.registry import registry
from vidcraft.ai.tts import (
    TtsRequest,
    VoiceProfile,
    VoiceProfileScript,
    synthesize_speech,
    synthesize_with_profile,
)
from vidcraft.domain.errors import DomainError, err
from vidcraft.settings import Settings, is_path_allowed
from vidcraft.storage.atomic import sync_directory
from vidcraft.storage.jobs import JobContext, submit
from vidcraft.storage.store import load_project

_ERRORS = {
    "SCHEMA": "Speech settings or pronunciation overrides exceed the synthesis contract",
    "NEEDS_EXTRA": "The requested speech backend is unavailable. Inspect ai_status for installed backends",
    "NEEDS_MODEL": "The requested speech model is unavailable on this host",
    "NEEDS_BINARY": "The configured speech runtime binary is unavailable",
    "CONFLICT": "The installed speech model, version or sample rate differs from the profile",
    "UNSUPPORTED": "The speech backend does not support the requested voice, languages or synthesis settings",
    "POLICY": "Speech synthesis refused the local model or configuration",
    "INTERRUPTED": "The speech backend timed out",
}


def _output_directory(settings: Settings, project_id: str) -> Path:
    project = settings.project_dir(project_id)
    destination = settings.data_dir.resolve() / project.name / "renders" / "speech"
    if destination.resolve() != destination or not is_path_allowed(settings, destination):
        raise err("POLICY", "Speech output requires a canonical directory within the project workspace")
    return destination


def _remove_artifact(artifact: Path) -> None:
    if artifact.resolve() == artifact:
        artifact.unlink(missing_ok=True)


def _render(
    settings: Settings, project_id: str, request: TtsRequest, backend: str,
    profile: VoiceProfile | None, ctx: JobContext,
) -> dict:
    root = _output_directory(settings, project_id)
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    artifact = root / f"speech-{uuid4().hex}.wav"
    ctx.on_abort(lambda: _remove_artifact(artifact))
    ctx.progress("synthesizing_speech", 0, 1)
    ctx.check()
    with tempfile.TemporaryDirectory(prefix=".speech-", dir=root) as temp:
        staged = Path(temp) / "speech.wav"
        try:
            if profile is None:
                result = synthesize_speech(
                    request, staged, backend=backend,
                    on_proc=ctx.on_proc, cancel=lambda: ctx.cancelled,
                )
            else:
                result = synthesize_with_profile(
                    profile, VoiceProfileScript(spans=request.spans), staged,
                    on_proc=ctx.on_proc, cancel=lambda: ctx.cancelled,
                )
        except DomainError as exc:
            ctx.check()
            code = exc.payload["code"]
            if code in _ERRORS:
                raise err(code, _ERRORS[code]) from None
            raise err("MEDIA", "Speech synthesis failed or returned an invalid WAV") from None
        except Exception as exc:
            ctx.check()
            raise err("MEDIA", "Speech synthesis failed or returned an invalid WAV") from exc
        ctx.check()
        # Validate the destination again after running the local backend.
        _output_directory(settings, project_id)
        os.replace(staged, artifact)
        sync_directory(root)

    backend_info = registry.get("tts", result.backend)
    if backend_info is None:
        raise err("MEDIA", "Speech backend metadata is unavailable")
    capabilities = backend_info.handler.capabilities
    metadata = result.model_dump(mode="json", exclude_none=True, exclude={
        "path": True, "spans": {"__all__": {"text"}},
    })
    return {
        **metadata, "speech": str(artifact), "license": capabilities.license,
        "model_source_url": capabilities.source_url,
    }


def queue_speech(
    settings: Settings, project_id: str, request: TtsRequest, *, backend: str = "auto",
    profile: VoiceProfile | None = None,
) -> dict:
    """Submit synthesis to the existing single worker without persisting script text."""
    _output_directory(settings, project_id)
    try:
        revision = load_project(settings, project_id).revision
    except FileNotFoundError:
        raise err("NOT_FOUND", "Project does not exist in this workspace") from None
    fingerprint = hashlib.sha256()
    fingerprint.update(backend.encode("ascii"))
    fingerprint.update(request.model_dump_json().encode())
    if profile is not None:
        fingerprint.update(profile.model_dump_json().encode())
    key = f"speech:{settings.data_dir.resolve()}:{project_id}:{revision}:{fingerprint.hexdigest()}"
    estimate = max(5.0, sum(len(span.text) for span in request.spans) / 10)
    record = submit(
        settings, project_id, "analysis.speech", revision, key, estimate,
        lambda ctx: _render(settings, project_id, request, backend, profile, ctx),
    )
    record.pop("dedupe_key", None)
    return record

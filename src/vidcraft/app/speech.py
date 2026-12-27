"""Queue local narration and publish a verified WAV within the project."""
from __future__ import annotations

import hashlib
import os
import tempfile
import unicodedata
from pathlib import Path
from uuid import uuid4

from vidcraft.ai.base import TtsBackend
from vidcraft.ai.registry import registry, resolve
from vidcraft.ai.tts import (
    TtsCapabilities,
    TtsRequest,
    TtsResult,
    TtsSpan,
    VoiceProfile,
    VoiceProfileScript,
    VoiceProfileUse,
    prepare_speech,
    synthesize_speech,
    synthesize_with_profile,
)
from vidcraft.ai.tts_vieneu import (
    _CODEC_REVISION,
    _MODEL_REVISION,
    TtsDiskCache,
    _join_spans,
    compute_lexicon_digest,
    compute_tts_cache_key,
    record_tts_cache_event,
    tts_cache_enabled,
)
from vidcraft.domain.errors import DomainError, err
from vidcraft.settings import Settings, is_path_allowed
from vidcraft.storage.atomic import copy_file, sync_directory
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


def _tts_cache_dir(settings: Settings) -> Path:
    return settings.shared_cache_dir / "tts_cache"


def _cache_key_parts(
    backend_id: str,
    capabilities: TtsCapabilities,
    request: TtsRequest,
    spans: tuple[TtsSpan, ...],
    sample_rate: int,
) -> tuple[str, str, str, str]:
    if backend_id == "vieneu-turbo":
        model_rev = _MODEL_REVISION
        codec_rev = _CODEC_REVISION
        normalized_text = unicodedata.normalize("NFC", _join_spans(spans))
    else:
        model_rev = capabilities.model
        codec_rev = ""
        normalized_text = unicodedata.normalize(
            "NFC",
            "\n".join(f"{span.lang}:{span.text}" for span in spans),
        )
    lexicon_digest = compute_lexicon_digest(
        request.lexicon,
        rate=request.rate,
        span_langs=tuple(span.lang for span in spans),
    )
    key = compute_tts_cache_key(
        backend_id=backend_id,
        model_revision=model_rev,
        codec_revision=codec_rev,
        voice_id=request.voice_id,
        normalized_text=normalized_text,
        sample_rate=sample_rate,
        lexicon_digest=lexicon_digest,
    )
    return key, model_rev, codec_rev, lexicon_digest


def _try_cache_hit(
    settings: Settings,
    request: TtsRequest,
    backend: str,
    profile: VoiceProfile | None,
    staged: Path,
) -> TtsResult | None:
    try:
        selected = resolve("tts", backend)
    except Exception:  # noqa: BLE001 — defer backend errors to synthesize_* path
        return None
    handler = selected.handler
    if not isinstance(handler, TtsBackend):
        return None
    capabilities = handler.capabilities
    if profile is not None:
        if (
            profile.model != capabilities.model
            or not set(profile.locales).issubset(capabilities.locales)
            or profile.sample_rate not in capabilities.sample_rates
            or any(span.lang not in profile.locales for span in request.spans)
        ):
            return None
    if request.voice_id not in {voice.id for voice in capabilities.voices}:
        return None
    if any(span.lang not in capabilities.locales for span in request.spans):
        return None
    if len({span.lang for span in request.spans}) > 1 and capabilities.code_switching == "none":
        return None
    if selected.name == "vieneu-turbo" and request.rate != 1.0:
        return None

    spans, overrides = prepare_speech(request)
    sample_rate = profile.sample_rate if profile is not None else capabilities.sample_rates[0]
    key, _, _, _ = _cache_key_parts(selected.name, capabilities, request, spans, sample_rate)
    entry = TtsDiskCache(_tts_cache_dir(settings)).get(key, expected_sample_rate=sample_rate)
    if entry is None:
        return None
    if profile is not None and entry.model_version != profile.model_version:
        return None

    copy_file(entry.wav_path, staged)
    warnings: tuple[str, ...] = ("comparison_voice",) if capabilities.quality == "comparison" else ()
    if capabilities.quality == "experimental":
        warnings += ("experimental_voice",)
    if len({span.lang for span in request.spans}) > 1 and capabilities.quality != "production":
        warnings += ("voice_continuity_unverified",)
    used_profile = None if profile is None else VoiceProfileUse(
        id=profile.id,
        revision=profile.revision,
        sha256=hashlib.sha256(profile.model_dump_json().encode("utf-8")).hexdigest(),
        model_license=capabilities.license,
        model_source_url=capabilities.source_url,
    )
    if selected.name == "vieneu-turbo":
        record_tts_cache_event(hit=True)
    return TtsResult(
        path=staged,
        sha256=entry.sha256,
        samples=entry.samples,
        sample_rate=entry.sample_rate,
        channels=entry.channels,
        backend=selected.name,
        model=capabilities.model,
        model_version=entry.model_version,
        voice_id=request.voice_id,
        rate=request.rate,
        spans=request.spans,
        pronunciation_overrides=overrides,
        quality_warnings=warnings,
        profile=used_profile,
    )


def _store_cache_entry(
    settings: Settings,
    request: TtsRequest,
    capabilities: TtsCapabilities,
    result: TtsResult,
    staged: Path,
) -> None:
    spans, _ = prepare_speech(request)
    key, model_rev, codec_rev, lexicon_digest = _cache_key_parts(
        result.backend, capabilities, request, spans, result.sample_rate,
    )
    TtsDiskCache(_tts_cache_dir(settings)).put(
        key,
        staged,
        backend=result.backend,
        model=result.model,
        model_version=result.model_version,
        model_revision=model_rev,
        codec_revision=codec_rev,
        voice_id=request.voice_id,
        sample_rate=result.sample_rate,
        lexicon_digest=lexicon_digest,
    )
    if result.backend == "vieneu-turbo":
        record_tts_cache_event(hit=False)


def _render(
    settings: Settings, project_id: str, request: TtsRequest, backend: str,
    profile: VoiceProfile | None, ctx: JobContext, *, use_cache: bool = True,
) -> dict:
    root = _output_directory(settings, project_id)
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    artifact = root / f"speech-{uuid4().hex}.wav"
    ctx.on_abort(lambda: _remove_artifact(artifact))
    ctx.progress("synthesizing_speech", 0, 1)
    ctx.check()
    cache_enabled = use_cache and tts_cache_enabled()
    cache_hit = False
    with tempfile.TemporaryDirectory(prefix=".speech-", dir=root) as temp:
        staged = Path(temp) / "speech.wav"
        result = _try_cache_hit(settings, request, backend, profile, staged) if cache_enabled else None
        if result is not None:
            cache_hit = True
        else:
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
        backend_info = registry.get("tts", result.backend)
        if backend_info is None:
            raise err("MEDIA", "Speech backend metadata is unavailable")
        capabilities = backend_info.handler.capabilities
        if cache_enabled and not cache_hit:
            _store_cache_entry(settings, request, capabilities, result, staged)
        # Validate the destination again after running the local backend.
        _output_directory(settings, project_id)
        os.replace(staged, artifact)
        sync_directory(root)

    metadata = result.model_dump(mode="json", exclude_none=True, exclude={
        "path": True, "spans": {"__all__": {"text"}},
    })
    return {
        **metadata, "speech": str(artifact), "license": capabilities.license,
        "model_source_url": capabilities.source_url, "cache_hit": cache_hit,
    }


def queue_speech(
    settings: Settings, project_id: str, request: TtsRequest, *, backend: str = "auto",
    profile: VoiceProfile | None = None, use_cache: bool = True,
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
    if not use_cache:
        fingerprint.update(b":no-cache")
    key = f"speech:{settings.data_dir.resolve()}:{project_id}:{revision}:{fingerprint.hexdigest()}"
    estimate = max(5.0, sum(len(span.text) for span in request.spans) / 10)
    record = submit(
        settings, project_id, "analysis.speech", revision, key, estimate,
        lambda ctx: _render(settings, project_id, request, backend, profile, ctx, use_cache=use_cache),
    )
    record.pop("dedupe_key", None)
    return record

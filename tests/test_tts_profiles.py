from __future__ import annotations

import json
import shutil

import pytest
from click.testing import CliRunner
from pydantic import ValidationError

from vidcraft.ai.tts import (
    TtsRequest,
    VoiceProfile,
    VoiceProfileScript,
    synthesize_speech,
    synthesize_with_profile,
)
from vidcraft.ai.tts_espeak import EspeakNgTts
from vidcraft.cli import main
from vidcraft.domain.errors import DomainError


def _metadata(model_version="1.52.0", **changes):
    return {
        "id": "educational",
        "backend": "espeak-ng",
        "model": "espeak-ng-formant",
        "model_version": model_version,
        "voice_id": "vi",
        "sample_rate": 22050,
        "locales": ("vi", "en"),
        **changes,
    }


def _script():
    return VoiceProfileScript(spans=(
        {"lang": "vi", "text": "Hôm nay chúng ta học "},
        {"lang": "en", "text": "machine learning."},
    ))


def test_profile_refuses_arbitrary_reference_and_auto_selection():
    for changes in (
        {"reference_audio": "/outside/reference.wav"},
        {"authorization": {"unverified": True}},
        {"backend": "auto"},
        {"locales": ("en", "EN")},
    ):
        with pytest.raises(ValidationError):
            VoiceProfile.model_validate(_metadata(**changes))


def test_profile_language_scope_applies_before_synthesis(tmp_path, monkeypatch):
    monkeypatch.setattr(EspeakNgTts, "available", lambda self: True)
    monkeypatch.setattr(EspeakNgTts, "synthesize", lambda *args: pytest.fail("unexpected synthesis"))
    profile = VoiceProfile.model_validate(_metadata(locales=("vi",)))
    with pytest.raises(DomainError) as exc:
        synthesize_with_profile(profile, _script(), tmp_path / "result.wav")
    assert exc.value.payload["code"] == "UNSUPPORTED"


def test_pinned_version_mismatch_preserves_previous_wav(tmp_path, monkeypatch):
    monkeypatch.setattr(EspeakNgTts, "available", lambda self: True)
    monkeypatch.setattr(EspeakNgTts, "synthesize", lambda *args: "1.52.1")
    old = tmp_path / "result.wav"
    old.write_bytes(b"existing")
    profile = VoiceProfile.model_validate(_metadata())
    with pytest.raises(DomainError) as exc:
        synthesize_with_profile(profile, _script(), old)
    assert exc.value.payload["code"] == "CONFLICT"
    assert old.read_bytes() == b"existing"


@pytest.mark.skipif(shutil.which("espeak-ng") is None, reason="requires a local eSpeak NG installation")
def test_real_preset_profile_reuse_and_revision(tmp_path):
    parsed = _script()
    result = synthesize_speech(TtsRequest(voice_id="vi", spans=parsed.spans),
                               tmp_path / "baseline.wav", backend="espeak-ng")
    base = VoiceProfile.model_validate(_metadata(result.model_version))
    profile_path = tmp_path / "profile.json"
    profile_path.write_text(base.model_dump_json(), encoding="utf-8")
    profile = VoiceProfile.model_validate_json(profile_path.read_bytes())
    first = synthesize_with_profile(profile, parsed, tmp_path / "first" / "narration.wav")
    second = synthesize_with_profile(profile, parsed, tmp_path / "second" / "narration.wav")
    assert first.profile is not None and first.profile == second.profile
    assert first.profile.model_source_url == EspeakNgTts.capabilities.source_url
    assert first.profile.model_license == EspeakNgTts.capabilities.license
    assert first.sha256 == second.sha256 == result.sha256

    update = VoiceProfile.model_validate(_metadata(result.model_version, revision=2, lexicon=[{
        "id": "term", "term": "machine learning", "reading": "machine training",
        "lang": "en", "approved": True, "version": 2,
    }]))
    revised = synthesize_with_profile(update, parsed, second.path)
    assert revised.profile is not None and revised.profile.revision == 2
    assert revised.sha256 != second.sha256
    assert revised.profile.sha256 != first.profile.sha256
    assert revised.spans == first.spans == parsed.spans
    assert revised.pronunciation_overrides[0].id == "term"

    script_path = tmp_path / "script.json"
    script_path.write_text(parsed.model_dump_json(), encoding="utf-8")
    cli_output = tmp_path / "cli.wav"
    run = CliRunner().invoke(main, ["speech", "synthesize", str(script_path),
                                     str(cli_output), "--profile", str(profile_path)])
    assert run.exit_code == 0, run.output
    metadata = json.loads(run.output)
    assert metadata["profile"]["id"] == profile.id
    assert metadata["spans"] == [{"lang": "vi"}, {"lang": "en"}]
    assert cli_output.read_bytes() == first.path.read_bytes()

from __future__ import annotations

import hashlib
import shutil
import wave
from pathlib import Path

import pytest

from vidcraft.ai import PronunciationOverride, Registry, TtsRequest, TtsSpan, synthesize_speech
from vidcraft.ai.tts import prepare_speech
from vidcraft.ai.tts_espeak import EspeakNgTts
from vidcraft.domain.errors import DomainError


def test_pronunciation_preserves_original_and_targets_approved_language():
    request = TtsRequest(
        voice_id="vi",
        spans=(
            TtsSpan(lang="vi", text="Hôm nay nói ML và ML thuật toán."),
            TtsSpan(lang="en-US", text="ML machine learning. MLflow."),
            TtsSpan(lang="ja", text="日本語"),
        ),
        lexicon=(
            PronunciationOverride(id="vi", lang="vi", term="ML", reading="em eo", approved=True),
            PronunciationOverride(id="en", lang="en-US", term="ML", reading="machine learning",
                                  approved=True, version=3),
            PronunciationOverride(id="long", lang="en-US", term="machine learning", reading="test",
                                  approved=True, voice_id="vi"),
            PronunciationOverride(id="skip", lang="ja", term="日本語", reading="にほんご"),
        ),
    )
    prepared, used = prepare_speech(request)
    assert [span.text for span in prepared] == [
        "Hôm nay nói em eo và em eo thuật toán.", "machine learning test. MLflow.", "日本語",
    ]
    assert [(entry.span_index, entry.id, entry.version) for entry in used] == [
        (0, "vi", 1), (1, "en", 3), (1, "long", 1),
    ]
    assert request.spans[0].text == "Hôm nay nói ML và ML thuật toán."


def test_registry_lists_comparison_capability():
    items = {item["name"]: item for item in Registry().describe("tts")}
    item = items["espeak-ng"]
    assert items["vieneu-turbo"]["capabilities"]["quality"] == "experimental"
    assert item["capabilities"]["quality"] == "comparison"
    assert "vi" in item["capabilities"]["locales"]
    assert item["capabilities"]["voice_cloning"] is False


def test_unvalidated_wav_does_not_replace_existing_output(tmp_path, monkeypatch):
    monkeypatch.setattr(EspeakNgTts, "available", lambda self: True)

    def synthesize(self, request, spans, destination):
        with wave.open(str(destination), "wb") as writer:
            writer.setparams((1, 2, 22050, 4, "NONE", "not compressed"))
            writer.writeframes(b"\0" * 8)
        data = destination.read_bytes()
        destination.write_bytes(data[:-4])
        return "1.52"

    monkeypatch.setattr(EspeakNgTts, "synthesize", synthesize)
    dest = tmp_path / "existing.wav"
    dest.write_bytes(b"original")
    request = TtsRequest(voice_id="vi", spans=(TtsSpan(lang="vi", text="Xin chào"),))
    with pytest.raises(DomainError) as raised:
        synthesize_speech(request, dest, backend="espeak-ng")
    assert raised.value.payload["code"] == "MEDIA"
    assert dest.read_bytes() == b"original"


@pytest.mark.skipif(shutil.which("espeak-ng") is None, reason="requires a local eSpeak NG installation")
def test_real_mixed_language_synthesis_is_repeatable(tmp_path: Path):
    request = TtsRequest(
        voice_id="vi",
        spans=(
            TtsSpan(lang="vi", text="Hôm nay chúng ta sẽ tìm hiểu cách "),
            TtsSpan(lang="en-US", text="machine learning"),
            TtsSpan(lang="vi", text=" dự đoán "),
            TtsSpan(lang="en-US", text="customer churn."),
        ),
    )
    path = tmp_path / "mixed.wav"
    result = synthesize_speech(request, path, backend="espeak-ng")
    repeat = synthesize_speech(request, tmp_path / "repeat.wav", backend="espeak-ng")
    assert result.sha256 == repeat.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    with wave.open(str(path), "rb") as reader:
        assert result.samples == reader.getnframes() > result.sample_rate
        assert result.sample_rate == reader.getframerate() == 22050
        assert result.channels == reader.getnchannels() == 1
    assert result.model_version
    assert result.spans == request.spans
    assert "voice_continuity_unverified" in result.quality_warnings

    baseline_request = TtsRequest(
        voice_id="vi",
        spans=(TtsSpan(lang="vi", text="".join(span.text for span in request.spans)),),
    )
    baseline = synthesize_speech(baseline_request, tmp_path / "baseline.wav", backend="espeak-ng")
    assert baseline.sha256 != result.sha256

    revised_spans = request.spans[:-1] + (TtsSpan(lang="en-US", text="customer retention."),)
    revised_request = TtsRequest(voice_id="vi", spans=revised_spans)
    revised = synthesize_speech(revised_request, tmp_path / "revised.wav", backend="espeak-ng")
    assert revised.sha256 != result.sha256


def test_unsupported_language_is_a_typed_error(tmp_path, monkeypatch):
    monkeypatch.setattr(EspeakNgTts, "available", lambda self: True)
    request = TtsRequest(voice_id="vi", spans=(TtsSpan(lang="ja", text="日本語"),))
    with pytest.raises(DomainError) as raised:
        synthesize_speech(request, tmp_path / "unsupported.wav", backend="espeak-ng")
    assert raised.value.payload["code"] == "UNSUPPORTED"
    assert not (tmp_path / "unsupported.wav").exists()


def test_cli_uses_typed_request_without_echoing_speech_text(tmp_path, monkeypatch):
    import json

    from click.testing import CliRunner

    from vidcraft.cli import main

    monkeypatch.setattr(EspeakNgTts, "available", lambda self: True)

    def synthesize(self, request, spans, destination):
        assert spans[0].text == "Xin chào"
        with wave.open(str(destination), "wb") as writer:
            writer.setparams((1, 2, 22050, 4, "NONE", "not compressed"))
            writer.writeframes(b"\0" * 8)
        return "1.52"

    monkeypatch.setattr(EspeakNgTts, "synthesize", synthesize)
    request = tmp_path / "request.json"
    output = tmp_path / "comparison.wav"
    request.write_text('{"voice_id":"vi","spans":[{"lang":"vi","text":"Xin chào"}]}', encoding="utf-8")
    runner = CliRunner()
    result = runner.invoke(main, ["speech", "synthesize", str(request), str(output), "--backend", "espeak-ng"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["samples"] == 4
    assert report["spans"] == [{"lang": "vi"}]
    assert output.exists()

    request.write_text('{"spans":[{"lang":"vi","text":"private narration"}]}', encoding="utf-8")
    result = runner.invoke(main, ["speech", "synthesize", str(request), str(output)])
    assert result.exit_code != 0
    assert "Invalid speech request" in result.output
    assert "private narration" not in result.output


def test_pronunciation_expansion_uses_typed_error_without_speech_input():
    request = TtsRequest(
        voice_id="vi",
        spans=(TtsSpan(lang="vi", text="ML " * 100),),
        lexicon=(PronunciationOverride(id="long", lang="vi", term="ML",
                                       reading="private pronunciation " * 5, approved=True),),
    )
    with pytest.raises(DomainError) as raised:
        prepare_speech(request)
    assert raised.value.payload["code"] == "SCHEMA"
    assert "private" not in str(raised.value.payload)


def test_unicode_lexicon_casefold_preserves_unmatched_text():
    request = TtsRequest(
        voice_id="vi",
        spans=(TtsSpan(lang="de", text="STRASSE Straße Straßentest ı i İ"),),
        lexicon=(
            PronunciationOverride(id="street", lang="de", term="Straße", reading="Weg", approved=True),
            PronunciationOverride(id="letter", lang="de", term="i", reading="Laut", approved=True),
        ),
    )
    prepared, used = prepare_speech(request)
    assert prepared[0].text == "Weg Weg Straßentest ı Laut İ"
    assert [entry.id for entry in used] == ["street", "letter"]

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import wave

import pytest

from vidcraft.ai import tts_vieneu
from vidcraft.ai.registry import Registry
from vidcraft.ai.tts import TtsRequest, TtsSpan, synthesize_speech
from vidcraft.domain.errors import DomainError


def _request(*, rate=1.0):
    return TtsRequest(voice_id="minh-quan", rate=rate, spans=(
        TtsSpan(lang="vi", text="Hôm nay chúng ta tìm hiểu cách "),
        TtsSpan(lang="en", text="machine learning"),
        TtsSpan(lang="vi", text=" dự đoán "),
        TtsSpan(lang="en", text="customer churn."),
    ))


@pytest.fixture
def local_fixture(tmp_path, monkeypatch):
    cache = tmp_path / "hub"
    model, codec = tts_vieneu._checkpoints(cache)
    for root in (model, codec):
        root.mkdir(parents=True)
        (root / "artifact").write_bytes(b"pinned")
    expected = {"artifact": hashlib.sha256(b"pinned").hexdigest()}
    monkeypatch.setattr(tts_vieneu, "_MODEL_HASHES", expected)
    monkeypatch.setattr(tts_vieneu, "_CODEC_HASHES", expected)
    monkeypatch.setattr(tts_vieneu, "_sdk_available", lambda python: True)
    monkeypatch.setenv("VIDCRAFT_VIENEU_PYTHON", sys.executable)
    monkeypatch.setenv("VIDCRAFT_VIENEU_HUB_CACHE", str(cache))
    return model, codec


def test_registry_requires_explicit_local_installation(monkeypatch):
    monkeypatch.delenv("VIDCRAFT_VIENEU_PYTHON", raising=False)
    monkeypatch.delenv("VIDCRAFT_VIENEU_HUB_CACHE", raising=False)
    registry = Registry()
    assert not registry.available("tts", "vieneu-turbo")
    with pytest.raises(DomainError) as exc:
        registry.resolve("tts", "vieneu-turbo")
    assert exc.value.payload["code"] == "NEEDS_EXTRA"


def test_missing_pinned_codec_is_refused(local_fixture):
    _, codec = local_fixture
    (codec / "artifact").unlink()
    assert not Registry().available("tts", "vieneu-turbo")


def test_registry_refuses_missing_sdk_even_if_checkpoints_exist(local_fixture, monkeypatch):
    monkeypatch.setattr(tts_vieneu, "_sdk_available", lambda python: False)
    assert not Registry().available("tts", "vieneu-turbo")


def test_changed_weights_are_refused_before_worker_launch(tmp_path, local_fixture, monkeypatch):
    model, _ = local_fixture
    (model / "artifact").write_bytes(b"changed")
    monkeypatch.setattr(tts_vieneu.subprocess, "run",
                        lambda *args, **kwargs: pytest.fail("unverified model started"))
    output = tmp_path / "existing.wav"
    output.write_bytes(b"preserved")
    with pytest.raises(DomainError) as exc:
        synthesize_speech(_request(), output, backend="vieneu-turbo")
    assert exc.value.payload["code"] == "POLICY"
    assert output.read_bytes() == b"preserved"


def test_adjacent_language_spans_do_not_merge_words():
    spans = (
        TtsSpan(lang="vi-VN", text="Tìm hiểu"),
        TtsSpan(lang="en-US", text="machine"),
        TtsSpan(lang="en", text=" learning"),
        TtsSpan(lang="vi", text=", cùng xem "),
        TtsSpan(lang="en", text="results."),
    )
    assert tts_vieneu._join_spans(spans) == "Tìm hiểu machine learning, cùng xem results."


def test_worker_gets_only_offline_env_and_text_via_stdin(tmp_path, local_fixture, monkeypatch):
    request = _request()
    monkeypatch.setenv("HF_TOKEN", "unchecked-test-token")
    monkeypatch.setenv("HTTPS_PROXY", "unchecked-test-proxy")
    monkeypatch.setenv("PYTHONPATH", "unchecked-test-pythonpath")

    def time_out(argv, *, input, env, timeout, **kwargs):
        assert argv[0] == sys.executable
        assert argv[1:3] == ["-I", "-c"]
        assert not any(span.text in arg for span in request.spans for arg in argv)
        assert json.loads(input) == "".join(span.text for span in request.spans)
        assert env["HF_HUB_OFFLINE"] == "1"
        assert env["HF_HUB_DISABLE_IMPLICIT_TOKEN"] == "1"
        assert not ({"HF_TOKEN", "HTTPS_PROXY", "PYTHONPATH"} & env.keys())
        raise subprocess.TimeoutExpired(argv, timeout)

    monkeypatch.setattr(tts_vieneu.subprocess, "run", time_out)
    dest = tmp_path / "speech.wav"
    with pytest.raises(DomainError) as exc:
        synthesize_speech(request, dest, backend="vieneu-turbo")
    assert exc.value.payload["code"] == "INTERRUPTED"
    assert not dest.exists()


def test_unsupported_rate_is_explicit(tmp_path, local_fixture):
    with pytest.raises(DomainError) as exc:
        synthesize_speech(_request(rate=1.25), tmp_path / "speech.wav", backend="vieneu-turbo")
    assert exc.value.payload["code"] == "UNSUPPORTED"


@pytest.mark.skipif(
    os.environ.get("VIDCRAFT_TEST_VIENEU") != "1",
    reason="requires explicit opt-in with pinned local VieNeu CPU/ONNX SDK and weights",
)
def test_real_cpu_neural_synthesis(tmp_path):
    request = _request()
    dest = tmp_path / "speech.wav"
    result = synthesize_speech(request, dest, backend="vieneu-turbo")
    with wave.open(str(dest), "rb") as reader:
        assert reader.getnchannels() == 1
        assert reader.getsampwidth() == 2
        assert reader.getframerate() == 48000
        assert reader.getnframes() == result.samples > 48000
    assert result.spans == request.spans
    assert result.model_version.startswith(tts_vieneu._MODEL_REVISION)
    assert result.quality_warnings == ("experimental_voice", "voice_continuity_unverified")

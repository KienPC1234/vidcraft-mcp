"""Optional-AI wiring that must stay correct without the heavy extras installed.

No torch / faster-whisper / open_clip import here: the fallbacks and cache
lookups are exercised with fakes, so the default `uv sync` test suite stays
fast and offline.
"""
from __future__ import annotations

import sys
import types

import pytest

from vidcraft.domain.errors import DomainError
from vidcraft.media import semantic, stt


class _FakeWhisper:
    def __init__(self, name: str, device: str, compute_type: str):
        if device == "cuda":
            raise RuntimeError("Library libcublas.so.12 is not found")
        self.device = device

    def transcribe(self, audio, **kwargs):
        return iter(()), None


def test_stt_auto_falls_back_to_cpu():
    model, ref = stt._init_with_fallback(_FakeWhisper, "tiny", "cuda",
                                         allow_cpu=True)
    assert ref == "tiny@cpu"
    assert model.device == "cpu"


def test_stt_explicit_cuda_stays_loud():
    with pytest.raises(DomainError):
        stt._init_with_fallback(_FakeWhisper, "tiny", "cuda", allow_cpu=False)


def _fake_hub(monkeypatch, result):
    mod = types.ModuleType("huggingface_hub")
    mod.try_to_load_from_cache = lambda repo, filename: result
    monkeypatch.setitem(sys.modules, "huggingface_hub", mod)


def test_semantic_finds_explicitly_fetched_checkpoint(tmp_path, monkeypatch):
    ckpt = tmp_path / "open_clip_pytorch_model.bin"
    ckpt.write_bytes(b"x")
    monkeypatch.delenv("VID_CRAFT_CLIP", raising=False)
    _fake_hub(monkeypatch, str(ckpt))
    assert semantic._cached_clip_path() == ckpt
    assert semantic._resolve_clip_path(None) == ckpt


def test_semantic_env_beats_cache(tmp_path, monkeypatch):
    explicit = tmp_path / "custom.pt"
    explicit.write_bytes(b"x")
    cached = tmp_path / "cached.pt"
    cached.write_bytes(b"y")
    monkeypatch.setenv("VID_CRAFT_CLIP", str(explicit))
    _fake_hub(monkeypatch, str(cached))
    assert semantic._resolve_clip_path(None) == explicit


def test_semantic_cache_miss_is_none(monkeypatch):
    monkeypatch.delenv("VID_CRAFT_CLIP", raising=False)
    _fake_hub(monkeypatch, None)
    assert semantic._cached_clip_path() is None


def test_lang_tag_never_fakes_english():
    assert stt.lang_tag("en", "vi") == "en"       # explicit request wins
    assert stt.lang_tag("", "vi") == "vi"         # auto-detected is stored
    assert stt.lang_tag("auto", "vi") == "vi"
    assert stt.lang_tag(None, None) == "und"      # unknown is not English
    assert stt.lang_tag("auto", "") == "und"

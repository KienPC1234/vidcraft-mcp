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


def test_semantic_review_window_keeps_sample_position_after_decode_gap(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import numpy as np

    from vidcraft.ai.registry import registry
    from vidcraft.app import assets
    from vidcraft.media import model_cache, probe
    from vidcraft.render import frames
    from vidcraft.settings import Settings

    settings = Settings(data_dir=tmp_path)
    source = tmp_path / "v.mp4"
    source.touch()
    monkeypatch.setattr(assets, "get_assets_manifest",
                        lambda *args: {"asset": {"kind": "video", "rel": "v.mp4"}})
    monkeypatch.setattr(assets, "_resolve_asset", lambda *args: source)
    monkeypatch.setattr(probe, "probe", lambda *args: {"duration": 4})
    image = np.zeros((4, 4, 3), dtype=np.uint8)
    monkeypatch.setattr(frames, "grab_samples", lambda *a, **kw: [(0, image), (3, image)])
    inference = []

    def encode(*args):
        inference.append(True)
        return [[0, 1], [1, 0]]

    backend = SimpleNamespace(name="fake", handler=SimpleNamespace(
        load=lambda *_: object(), encode_text=lambda *_: [1, 0], encode_images=encode))
    monkeypatch.setattr(registry, "resolve", lambda *a: backend)
    model_cache.clear()
    try:
        first = semantic.search(settings, "test", "bus", frames_per_video=4)
        second = semantic.search(settings, "test", "bus", frames_per_video=4)
        third = semantic.search(settings, "test", "bus", frames_per_video=8)
    finally:
        model_cache.clear()
    assert first["hits"][0]["sample_ms"] == 3500
    assert first["hits"][0]["inspect_request"]["end_sec"] == 4.0
    assert first["indexed_this_call"] == third["indexed_this_call"] == ["asset"]
    assert second["indexed_this_call"] == []
    assert len(inference) == 2


def test_machine_transcript_requires_explicit_replace_and_preserves_language(tmp_path):
    from PIL import Image

    from vidcraft.app.projects import create_project
    from vidcraft.app.service import ingest_local
    from vidcraft.media import transcripts
    from vidcraft.settings import Settings

    settings = Settings(data_dir=tmp_path / "ws")
    project = create_project(settings, "Transcript review", "square_social").project_id
    source = tmp_path / "slide.png"
    Image.new("RGB", (16, 16)).save(source)
    asset = ingest_local(settings, project, source)["asset_id"]
    transcripts.attach_transcript(settings, project, asset, text="手動修正", lang="ja")
    assert transcripts.search(settings, project, "手")["hits"][0]["asset_id"] == asset
    report = {"cues": [{"start_ms": 0, "end_ms": 1000, "text": "Hello"}],
              "language": "ja", "task": "translate", "model": "fixture", "note": "Review"}
    with pytest.raises(DomainError, match="already attached"):
        transcripts.apply_machine_transcript(settings, project, asset, report)
    assert transcripts.read_page(settings, project, asset, 0, 1)["text"] == "手動修正"
    assert transcripts.apply_machine_transcript(settings, project, asset, report,
                                               replace_existing=True)["attached"]
    page = transcripts.read_page(settings, project, asset, 0, 1)
    assert page["lang"] == "en" and page["requires_review"] is True
    assert page["cues"][0]["text"] == "Hello"


def test_cross_language_search_keeps_source_times_and_invalidates_edited_cues(tmp_path, monkeypatch):
    import numpy as np
    from PIL import Image

    from vidcraft.app.projects import create_project
    from vidcraft.app.service import ingest_local
    from vidcraft.media import transcript_search, transcripts
    from vidcraft.settings import Settings

    settings = Settings(data_dir=tmp_path / "ws")
    project = create_project(settings, "Language retrieval", "square_social").project_id
    source = tmp_path / "image.png"
    Image.new("RGB", (16, 16)).save(source)
    aid = ingest_local(settings, project, source)["asset_id"]
    cues = [
        {"start_ms": 1000, "end_ms": 1800, "text": "明日は暑くなります。", "lang": "ja-JP"},
        {"start_ms": 2000, "end_ms": 2800, "text": "駅はどこですか？", "lang": "ja-JP"},
        {"start_ms": 3000, "end_ms": 3800, "text": "أين المحطة؟", "lang": "ar"},
    ]
    transcripts.attach_transcript(settings, project, aid, lang="mul", cues=cues)
    monkeypatch.setattr(transcript_search, "_encoder", lambda: (None, None))

    def encode(bundle, texts):
        vectors = np.zeros((len(texts), 384), dtype=np.float32)
        for i, text in enumerate(texts):
            vectors[i, int(text == cues[0]["text"])] = 1.0
        return vectors

    monkeypatch.setattr(transcript_search, "_encode", encode)
    query = "Where is the station?"
    first = transcript_search.search(settings, project, query, language="ja")
    assert first["indexed_batches"] == 1 and first["remaining_batches"] == 0
    assert first["hits"][0]["start_ms"] == 2000 and first["hits"][0]["lang"] == "ja-JP"
    arabic = transcript_search.search(settings, project, query, language="ar")
    assert arabic["hits"][0]["start_ms"] == 3000 and arabic["indexed_batches"] == 0
    cues[1]["text"] = "駅はどこにありますか？"
    transcripts.attach_transcript(settings, project, aid, lang="mul", cues=cues)
    updated = transcript_search.search(settings, project, query, language="ja")
    assert updated["indexed_batches"] == 1 and updated["hits"][0]["text"] == cues[1]["text"]


def test_vtt_import_keeps_unicode_text_and_source_timing(tmp_path):
    from PIL import Image

    from vidcraft.app.projects import create_project
    from vidcraft.app.service import ingest_local
    from vidcraft.media import transcripts
    from vidcraft.settings import Settings

    s = Settings(data_dir=tmp_path / "ws")
    pid = create_project(s, "WebVTT", "square_social").project_id
    src = tmp_path / "slide.png"
    Image.new("RGB", (16, 16)).save(src)
    aid = ingest_local(s, pid, src)["asset_id"]
    vtt = tmp_path / "speech.vtt"
    vtt.write_text("WEBVTT\n\nNOTE This block is metadata\n\n"
                   "part-a\n00:01.200 --> 00:03.500 align:start\n<v مريم>مرحبًا &amp; أهلاً\n",
                   encoding="utf-8")
    transcripts.attach_transcript(s, pid, aid, path=str(vtt), lang="AR-eg")
    cue = transcripts.read_page(s, pid, aid, 0, 1)["cues"][0]
    assert (cue["start_ms"], cue["end_ms"], cue["lang"]) == (1200, 3500, "ar-EG")
    assert cue["text"] == "مرحبًا & أهلاً"

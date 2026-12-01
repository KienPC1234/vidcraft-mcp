"""Open AI layer: options validation, registry selection, model presets.

No heavy deps, no network, no GPU: backends are fakes registered on a
throwaway Registry, and preset files live in tmp_path via VIDCRAFT_MODELS_FILE.
"""
from __future__ import annotations

import pytest

from vidcraft.ai import EmbedOptions, Registry, SttOptions
from vidcraft.ai import models as _models
from vidcraft.ai.registry import Backend
from vidcraft.domain.errors import DomainError


def _fake_backend(name: str, kind: str = "stt",
                  usable: bool = True, priority: int = 10):
    class _H:
        def available(self):
            return usable

        def transcribe(self, settings, wav, opts):
            return {"cues": [], "model": name, "backend": "cpu"}

    return Backend(kind=kind, name=name, priority=priority, requires=(),
                   handler=_H(), description=f"fake {name}")


def test_stt_options_validation():
    o = SttOptions(backend="faster-whisper", device="cuda",
                   compute_type="float16", beam_size=3, temperature=0.2)
    assert o.device == "cuda" and o.compute_type == "float16"
    with pytest.raises(Exception):
        SttOptions(device="tpu")
    with pytest.raises(Exception):
        SttOptions(compute_type="fp64")
    with pytest.raises(Exception):
        SttOptions(beam_size=99)
    with pytest.raises(Exception):
        SttOptions(backend="x", extra_key=1)  # frozen: no invented kwargs


def test_embed_options_validation():
    o = EmbedOptions(arch="ViT-L-14", device="cpu", frames_per_video=4)
    assert o.arch == "ViT-L-14"
    with pytest.raises(Exception):
        EmbedOptions(device="tpu")
    with pytest.raises(Exception):
        EmbedOptions(frames_per_video=0)


def test_registry_resolve_and_priority():
    reg = Registry(discover_builtins=False)
    reg.register(_fake_backend("slow", priority=1))
    reg.register(_fake_backend("fast", priority=50))
    assert reg.resolve("stt", "auto").name == "fast"
    assert reg.resolve("stt", "slow").name == "slow"
    with pytest.raises(DomainError) as e:
        reg.resolve("stt", "nope")
    assert e.value.payload["code"] == "UNSUPPORTED"


def test_registry_duplicate_and_unusable():
    reg = Registry()
    assert reg.register(_fake_backend("x")) is True
    assert reg.register(_fake_backend("x")) is False  # no silent override
    assert len(reg.warnings) == 1
    reg2 = Registry(discover_builtins=False)
    reg2.register(_fake_backend("dead", usable=False))
    with pytest.raises(DomainError) as e:
        reg2.resolve("stt", "dead")
    assert e.value.payload["code"] == "NEEDS_EXTRA"
    with pytest.raises(DomainError) as e2:
        reg2.resolve("stt", "auto")
    assert e2.value.payload["code"] == "NEEDS_EXTRA"


def test_plugin_file_discovery(tmp_path, monkeypatch):
    plug = tmp_path / "myplug.py"
    plug.write_text(
        "def register(reg):\n"
        "    from vidcraft.ai.registry import Backend\n"
        "    class H:\n"
        "        def available(self): return True\n"
        "        def transcribe(self, s, wav, o): return {'cues': []}\n"
        "    reg.register(Backend(kind='stt', name='myplug', priority=5,\n"
        "                         requires=(), handler=H()))\n",
        encoding="utf-8")
    monkeypatch.setenv("VIDCRAFT_AI_PLUGINS", str(tmp_path))
    reg = Registry()
    reg.discover()
    assert reg.get("stt", "myplug") is not None
    assert reg.resolve("stt", "myplug").source == "plugin"


def test_broken_plugin_is_isolated(tmp_path, monkeypatch):
    (tmp_path / "bad.py").write_text("raise RuntimeError('boom')",
                                     encoding="utf-8")
    monkeypatch.setenv("VIDCRAFT_AI_PLUGINS", str(tmp_path))
    reg = Registry()
    reg.discover()  # must not raise
    assert reg.warnings


def test_presets_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("VIDCRAFT_MODELS_FILE", str(tmp_path / "m.yaml"))
    assert _models.load_presets() == {}
    _models.save_preset(_models.ModelPreset(
        name="whisper-vi", kind="stt", backend="faster-whisper",
        path="/models/fw-vi", language="vi", license="MIT"))
    got = _models.get_preset("whisper-vi")
    assert got is not None and got.language == "vi"
    assert _models.status(got)["path_exists"] is False
    assert _models.delete_preset("whisper-vi") is True
    assert _models.get_preset("whisper-vi") is None


def test_preset_name_and_kind_guards(tmp_path, monkeypatch):
    monkeypatch.setenv("VIDCRAFT_MODELS_FILE", str(tmp_path / "m.yaml"))
    with pytest.raises(Exception):
        _models.ModelPreset(name="a/b", kind="stt")
    _models.save_preset({"name": "clipx", "kind": "embedding",
                         "arch": "ViT-L-14"})
    preset, arg = _models.resolve_for("embedding", "clipx")
    assert preset is not None and arg == "clipx"  # path empty -> name passes
    with pytest.raises(DomainError):
        _models.resolve_for("stt", "clipx")  # kind mismatch is SCHEMA
    _, raw = _models.resolve_for("embedding", "/tmp/custom.pt")
    assert raw == "/tmp/custom.pt"  # raw paths pass through


def test_stt_preset_merges_with_explicit_wins(tmp_path, monkeypatch):
    from vidcraft.media import stt

    monkeypatch.setenv("VIDCRAFT_MODELS_FILE", str(tmp_path / "m.yaml"))
    _models.save_preset(_models.ModelPreset(
        name="fw-small", kind="stt", backend="faster-whisper",
        path="/models/small", language="vi", device="cpu",
        options={"beam_size": 3}))
    opts, preset = stt._stt_opts(model="fw-small")
    assert opts.model == "/models/small"
    assert opts.language == "vi" and opts.device == "cpu"
    assert opts.beam_size == 3
    opts2, _ = stt._stt_opts(model="fw-small", device="cuda", beam_size=7,
                              compute_type="int8")
    assert opts2.device == "cuda" and opts2.beam_size == 7
    assert opts2.compute_type == "int8"


def test_embed_preset_merge(tmp_path, monkeypatch):
    from vidcraft.media import semantic

    monkeypatch.setenv("VIDCRAFT_MODELS_FILE", str(tmp_path / "m.yaml"))
    _models.save_preset(_models.ModelPreset(
        name="clipx", kind="embedding", arch="ViT-L-14", device="cpu",
        pretrained="laion2b_s32b_b79k"))
    opts, preset = semantic._embed_opts(model="clipx")
    assert opts.arch == "ViT-L-14" and opts.pretrained == "laion2b_s32b_b79k"
    opts2, _ = semantic._embed_opts(model="clipx", arch="ViT-B-32")
    assert opts2.arch == "ViT-B-32"  # explicit wins


def test_model_key_distinguishes_space(tmp_path, monkeypatch):
    from vidcraft.media import semantic
    from vidcraft.settings import Settings

    s = Settings(data_dir=tmp_path / "ws")
    monkeypatch.delenv("VID_CRAFT_CLIP", raising=False)
    # neutralize the real HF cache on machines that already fetched a model
    monkeypatch.setattr(semantic, "_cached_clip_path", lambda: None)
    # legacy shape: backend + arch + resolved path (or default marker)
    assert semantic._model_key(s, None) == "open-clip::ViT-B-32::default"
    ckpt = tmp_path / "custom.pt"
    ckpt.write_bytes(b"x")
    monkeypatch.setenv("VID_CRAFT_CLIP", str(ckpt))
    assert str(ckpt) in semantic._model_key(s, None)
    # opts shape: a different arch/tag is a different space
    from vidcraft.ai import EmbedOptions

    a = semantic._model_key(s, None, "open-clip",
                            EmbedOptions(arch="ViT-B-32"))
    b = semantic._model_key(s, None, "open-clip",
                            EmbedOptions(arch="ViT-L-14"))
    c = semantic._model_key(s, None, "open-clip",
                            EmbedOptions(pretrained="laion2b_s32b_b79k"))
    assert len({a, b, c}) == 3

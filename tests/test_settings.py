"""Settings & secrets (v3.4): config roundtrip, redaction, status safety, diagnostics shape."""
import json

from vidcraft.config import diagnostics, manager, provider_test
from vidcraft.config.schema import AppConfig
from vidcraft.config.secrets import SecretsStore, scrub


def test_config_roundtrip_and_migration(tmp_path):
    cfg = AppConfig()
    cfg.ai.whisper_model = "small"
    cfg.storage.workspace = "D:/Videos/VIDCraft"
    manager.save(cfg, tmp_path)
    back = manager.load(tmp_path)
    assert back.ai.whisper_model == "small"
    assert back.storage.workspace == "D:/Videos/VIDCraft"
    assert back.version == 1
    # v0 partial dict migrates to defaults
    m = manager.migrate({"ai": {"whisper_model": "base"}})
    assert m.version == 1 and m.ai.whisper_model == "base"
    assert m.render.crf_export == 18


def test_secrets_fallback_never_leaks(tmp_path):
    store = SecretsStore(tmp_path)
    sentinel = "sk-test-SENTINEL-9f8e7d6c5b4a"
    store.set("pexels", sentinel)
    assert store.is_configured("pexels") is True
    assert sentinel in (store.get("pexels") or "")
    status = store.status_all()
    blob = json.dumps(status)
    assert sentinel not in blob  # booleans only
    assert status["pexels"]["configured"] is True
    assert "backend" not in status["pexels"]
    store.delete("pexels")
    assert store.is_configured("pexels") is False


def test_provider_test_never_echoes_key():
    sentinel = "sk-test-SENTINEL-abcdef123456"
    res = provider_test.test_provider("pexels", "")  # empty -> not configured, no network
    assert res["code"] == "NOT_CONFIGURED"
    res2 = provider_test.test_provider("nope", sentinel)
    assert res2["code"] == "UNKNOWN_PROVIDER"
    assert sentinel not in json.dumps(res2)


def test_scrub_redacts():
    sentinel = "SECRETXYZ"
    obj = {"a": f"prefix {sentinel} suffix", "b": [{"c": sentinel}], "n": 3}
    out = scrub(obj, [sentinel])
    assert sentinel not in json.dumps(out)
    assert out["n"] == 3


def test_unknown_provider_rejected(tmp_path):
    import pytest

    from vidcraft.domain.errors import DomainError

    store = SecretsStore(tmp_path)
    with pytest.raises(DomainError):
        store.set("evil-provider", "x")


def test_diagnostics_shape(tmp_path):
    from vidcraft.settings import Settings

    info = diagnostics.collect(Settings(data_dir=tmp_path), bench=False)
    assert set(info) == {"hardware", "ffmpeg", "storage", "ai"}
    assert "encoders" in info["ffmpeg"] and "libass" in info["ffmpeg"]
    assert "cpu_count" in info["hardware"]
    assert set(info["ai"]) >= {"faster_whisper", "torch", "cuda", "whisper_cpp"}

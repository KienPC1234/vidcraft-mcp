"""Settings GUI logic without a display. state.py never imports Dear PyGui,
so the whole contract (values in, config out, validation, secrets hygiene)
is testable headless."""
from __future__ import annotations

import json

import pytest


class _FakeStore:
    def __init__(self):
        self.keys: dict = {}
        self.saw: list = []

    def is_configured(self, pid):
        return pid in self.keys

    def set(self, pid, key):
        self.saw.append(key)
        self.keys[pid] = key

    def get(self, pid):
        return self.keys.get(pid)

    def delete(self, pid):
        self.keys.pop(pid, None)


def test_load_state_snapshot(tmp_path):
    from vidcraft.config import manager
    from vidcraft.config.schema import AppConfig
    from vidcraft.gui import state as st

    d = tmp_path / "cfg"
    d.mkdir()
    cfg = AppConfig()
    cfg.ai.whisper_model = "small"
    manager.save(cfg, config_dir=d)
    loaded = manager.load(config_dir=d)
    snap = st.load_state(loaded, _FakeStore())
    assert snap["whisper_model"] == "small"
    assert snap["hwaccel"] == "auto"
    assert all(p["configured"] is False for p in snap["providers"])
    assert {p["id"] for p in snap["providers"]} >= {"pexels", "openai"}


def test_provider_save_test_clear_roundtrip(tmp_path, monkeypatch):
    from vidcraft.gui import state as st

    store = _FakeStore()
    status, msg = st.provider_save(store, "pexels", "k-123")
    assert status == st.status_text(True) and "credential" in msg
    assert store.saw == ["k-123"]  # typed value reached the store verbatim

    monkeypatch.setattr("vidcraft.config.provider_test.test_provider",
                        lambda pid, key: {"code": "OK", "latency_ms": 12})
    assert st.provider_test(store, "pexels", "") == "OK (12 ms)"  # stored key used
    assert st.provider_test(_FakeStore(), "pexels", "") == "No key to test."

    status, msg = st.provider_clear(store, "pexels")
    assert status == st.status_text(False) and not store.is_configured("pexels")


def test_apply_ai_render_storage_validation(tmp_path):
    from vidcraft.config import manager
    from vidcraft.config.schema import AppConfig
    from vidcraft.gui import state as st

    d = tmp_path / "cfg2"
    d.mkdir()
    cfg = AppConfig()

    _cfg, msg = st.apply_ai(cfg, "base", "cuda")
    assert (cfg.ai.whisper_model, cfg.ai.device) == ("base", "cuda")

    _cfg, bad = st.apply_render(cfg, "auto", "not-a-number")
    assert "number" in bad and cfg.render.crf_export == 18
    _cfg, bad2 = st.apply_render(cfg, "auto", "99")
    assert "0..51" in bad2 and cfg.render.crf_export == 18
    _cfg, ok = st.apply_render(cfg, "cuda", "20")
    assert ok == "Saved." and cfg.render.crf_export == 20

    _cfg, msg = st.apply_storage(cfg, "  /tmp/ws  ")
    assert cfg.storage.workspace == "/tmp/ws"

    # persisted through the real manager
    manager.save(cfg, config_dir=d)
    assert manager.load(config_dir=d).render.crf_export == 20


def test_diagnostics_text_is_json(tmp_path, monkeypatch):
    from vidcraft.gui import state as st

    monkeypatch.setattr("vidcraft.config.diagnostics.collect",
                        lambda s, bench=False: {"ok": True})
    monkeypatch.setattr("vidcraft.settings.SETTINGS", object())
    assert json.loads(st.diagnostics_text()) == {"ok": True}


dpg = pytest.importorskip("dearpygui.dearpygui")


def test_dpg_ui_builds_headless(tmp_path, monkeypatch):
    """Structural wiring: all tabs/items exist, defaults match config."""
    from vidcraft.config import manager
    from vidcraft.config.schema import AppConfig
    from vidcraft.gui import pages

    monkeypatch.setattr(manager, "config_path",
                        lambda config_dir=None: tmp_path / "cfg.toml")
    cfg = AppConfig()
    cfg.ai.whisper_model = "base"
    cfg.render.crf_export = 22
    manager.save(cfg)
    dpg.create_context()
    try:
        with dpg.window(tag="t_gui_test"):
            tabs = pages.build_all()
        assert sorted(tabs) == ["ai", "diagnostics", "providers",
                                "render", "storage"]
        assert dpg.get_value("vidcraft_ai_model") == "base"
        assert dpg.get_value("vidcraft_render_crf") == "22"
        assert dpg.get_value("vidcraft_diag_out").startswith("Press Run")
        pages.select_tab(tabs, "render")  # must not raise
        pages.select_tab(tabs, "nope")  # unknown keeps current, no raise
        assert dpg.does_item_exist("vidcraft_folder_dialog")
        assert dpg.does_item_exist("vidcraft_entry_pexels")
    finally:
        dpg.destroy_context()

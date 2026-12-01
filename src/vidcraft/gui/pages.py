"""Settings GUI pages (Dear PyGui, immediate-style retained widgets).

All reads/writes go through gui.state (pure logic) + config.manager +
SecretsStore. Keys are shown as configured/not-configured only; entry fields
hold the typed value transiently and are wiped after Save/Test.
"""
from __future__ import annotations

from typing import Any


def build_all(parent: Any = None) -> dict:
    """Create the tab bar with all five tabs. Returns {tab_name: tab_tag}."""
    import dearpygui.dearpygui as dpg

    from vidcraft.config import manager, secrets as secrets_mod
    from vidcraft.gui import state as st

    cfg = manager.load()
    store = secrets_mod.SecretsStore()
    snap = st.load_state(cfg, store)
    # parent=None means "current container stack"; DPG rejects an explicit
    # None, so only forward a real parent.
    bar = (dpg.tab_bar(tag="vidcraft_tabs", parent=parent) if parent is not None
           else dpg.tab_bar(tag="vidcraft_tabs"))
    with bar:
        tabs = {
            "providers": build_providers(store, snap),
            "ai": build_ai(cfg, snap),
            "render": build_render(cfg, snap),
            "storage": build_storage(cfg, snap),
            "diagnostics": build_diagnostics(),
        }
    return tabs


def select_tab(tabs: dict, name: str) -> None:
    """Activate a tab by name; unknown names keep the default tab."""
    import dearpygui.dearpygui as dpg

    tag = tabs.get(name)
    if tag is not None:
        try:
            dpg.set_value("vidcraft_tabs", tag)
        except Exception:  # noqa: BLE001 — theme/viewport quirks keep tab 0
            pass


def _header(text: str) -> None:
    import dearpygui.dearpygui as dpg

    dpg.add_text(text, color=(140, 200, 255))


def _msg_tag(prefix: str, pid: str = "") -> str:
    return f"vidcraft_msg_{prefix}_{pid}" if pid else f"vidcraft_msg_{prefix}"


def build_providers(store: Any, snap: dict) -> Any:
    import dearpygui.dearpygui as dpg

    from vidcraft.gui import state as st

    with dpg.tab(label="Providers", tag="vidcraft_tab_providers") as tab:
        _header("Provider Connections")
        dpg.add_text("Keys go to the OS credential store. This window never prints them.")
        dpg.add_separator()
        for p in snap["providers"]:
            pid = p["id"]
            with dpg.collapsing_header(label=f"{p['label']} — {p['desc']}",
                                       default_open=True):
                status_tag = f"vidcraft_status_{pid}"
                entry_tag = f"vidcraft_entry_{pid}"
                msg_tag = _msg_tag("provider", pid)
                with dpg.group(horizontal=True):
                    dpg.add_text(st.status_text(p["configured"]),
                                 tag=status_tag,
                                 color=(110, 220, 130) if p["configured"]
                                 else (150, 150, 150))
                    dpg.add_input_text(tag=entry_tag, password=True,
                                       width=340, hint="paste key to save/test")
                    dpg.add_button(
                        label="Save",
                        callback=_make_provider_save(
                            store, pid, entry_tag, status_tag, msg_tag))
                    dpg.add_button(
                        label="Test",
                        callback=_make_provider_test(
                            store, pid, entry_tag, msg_tag))
                    dpg.add_button(
                        label="Clear",
                        callback=_make_provider_clear(
                            store, pid, entry_tag, status_tag, msg_tag))
                dpg.add_text("", tag=msg_tag)
    return tab


def _make_provider_save(store, pid, entry_tag, status_tag, msg_tag):
    def _cb(sender, app_data):
        import dearpygui.dearpygui as dpg

        from vidcraft.gui import state as st

        typed = dpg.get_value(entry_tag) or ""
        status, msg = st.provider_save(store, pid, typed)
        dpg.set_value(entry_tag, "")
        dpg.set_value(status_tag, status)
        dpg.set_value(msg_tag, msg)
    return _cb


def _make_provider_test(store, pid, entry_tag, msg_tag):
    def _cb(sender, app_data):
        import dearpygui.dearpygui as dpg

        from vidcraft.gui import state as st

        typed = dpg.get_value(entry_tag) or ""
        dpg.set_value(msg_tag, "Testing…")
        dpg.set_value(msg_tag, st.provider_test(store, pid, typed))
        dpg.set_value(entry_tag, "")
    return _cb


def _make_provider_clear(store, pid, entry_tag, status_tag, msg_tag):
    def _cb(sender, app_data):
        import dearpygui.dearpygui as dpg

        from vidcraft.gui import state as st

        status, msg = st.provider_clear(store, pid)
        dpg.set_value(entry_tag, "")
        dpg.set_value(status_tag, status)
        dpg.set_value(msg_tag, msg)
    return _cb


def build_ai(cfg: Any, snap: dict) -> Any:
    import dearpygui.dearpygui as dpg

    from vidcraft.gui import state as st

    with dpg.tab(label="AI Local", tag="vidcraft_tab_ai") as tab:
        _header("Local AI Models")
        dpg.add_text("Whisper model (tiny = fastest, larger = more accurate):")
        dpg.add_combo(list(st.WHISPER_MODELS), tag="vidcraft_ai_model",
                      default_value=snap["whisper_model"], width=220)
        dpg.add_text("Device:")
        dpg.add_combo(list(st.AI_DEVICES), tag="vidcraft_ai_device",
                      default_value=snap["ai_device"], width=220)
        dpg.add_text("", tag=_msg_tag("ai"))

        def _save(sender, app_data):
            _cfg, msg = st.apply_ai(cfg, dpg.get_value("vidcraft_ai_model"),
                                    dpg.get_value("vidcraft_ai_device"))
            dpg.set_value(_msg_tag("ai"), msg)

        dpg.add_button(label="Save", callback=_save)
    return tab


def build_render(cfg: Any, snap: dict) -> Any:
    import dearpygui.dearpygui as dpg

    from vidcraft.gui import state as st

    with dpg.tab(label="Render", tag="vidcraft_tab_render") as tab:
        _header("Render Settings")
        dpg.add_text("Hardware acceleration:")
        dpg.add_combo(list(st.HWACCELS), tag="vidcraft_render_hw",
                      default_value=snap["hwaccel"], width=220)
        dpg.add_text("Export CRF (lower = better, 18 default):")
        dpg.add_input_text(tag="vidcraft_render_crf",
                           default_value=snap["crf_export"], width=120)
        dpg.add_text("", tag=_msg_tag("render"))

        def _save(sender, app_data):
            _cfg, msg = st.apply_render(cfg, dpg.get_value("vidcraft_render_hw"),
                                        dpg.get_value("vidcraft_render_crf"))
            dpg.set_value(_msg_tag("render"), msg)

        dpg.add_button(label="Save", callback=_save)
    return tab


def build_storage(cfg: Any, snap: dict) -> Any:
    import dearpygui.dearpygui as dpg

    from vidcraft.gui import state as st

    with dpg.tab(label="Storage", tag="vidcraft_tab_storage") as tab:
        _header("Workspace & Cache")
        dpg.add_text("Workspace folder (empty = env/default):")
        dpg.add_input_text(tag="vidcraft_storage_ws",
                           default_value=snap["workspace"], width=520)
        dpg.add_text("", tag=_msg_tag("storage"))

        def _browse(sender, app_data):
            dpg.show_item("vidcraft_folder_dialog")

        def _picked(sender, app_data):
            dpg.set_value("vidcraft_storage_ws", app_data.get("file_path_name", ""))

        with dpg.file_dialog(directory_selector=True, show=False,
                             tag="vidcraft_folder_dialog",
                             callback=_picked, width=640, height=420):
            pass

        def _save(sender, app_data):
            _cfg, msg = st.apply_storage(
                cfg, dpg.get_value("vidcraft_storage_ws"))
            dpg.set_value(_msg_tag("storage"), msg)

        with dpg.group(horizontal=True):
            dpg.add_button(label="Browse…", callback=_browse)
            dpg.add_button(label="Save", callback=_save)
    return tab


def build_diagnostics() -> Any:
    import dearpygui.dearpygui as dpg

    from vidcraft.gui import state as st

    with dpg.tab(label="Diagnostics", tag="vidcraft_tab_diagnostics") as tab:
        _header("System Diagnostics")

        def _run(sender, app_data):
            dpg.set_value("vidcraft_diag_out",
                          "Collecting (includes ~1s encode benchmark)…")
            dpg.set_value("vidcraft_diag_out", st.diagnostics_text())

        dpg.add_button(label="Run checks", callback=_run)
        dpg.add_input_text(tag="vidcraft_diag_out", multiline=True,
                           readonly=True, width=-1, height=-1,
                           default_value="Press Run checks.")
    return tab

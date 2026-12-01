"""Settings GUI entry point (Dear PyGui). Runs in its OWN process, never inside the MCP server.

Launch: `python -m vidcraft.gui.settings_app [--tab providers|ai|render|storage|diagnostics]`
Headless (no desktop session): exits 2 with a CLI/env hint instead of hanging.
Requires the `dearpygui` package (`uv pip install dearpygui`; re-run after
`uv sync`, which prunes non-locked packages).
"""
from __future__ import annotations

import os
import subprocess
import sys

TABS = ("providers", "ai", "render", "storage", "diagnostics")


class HeadlessError(RuntimeError):
    pass


def has_display() -> bool:
    if sys.platform == "win32" or sys.platform == "darwin":
        return True  # still guarded by viewport creation errors below
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def launch(tab: str = "providers") -> int:
    """Spawn the GUI detached. Returns child pid. Agent-safe: fixed argv only."""
    if tab not in TABS:
        raise ValueError(f"unknown tab {tab}")
    if not has_display():
        raise HeadlessError(
            "No desktop session (headless/Docker/remote). "
            "Configure via CLI: `vidcraft settings-status`, or set keys in the OS "
            "credential store / VIDCraft Settings on a desktop machine."
        )
    proc = subprocess.Popen(  # noqa: S603 — fixed argv, sys.executable, no shell
        [sys.executable, "-m", "vidcraft.gui.settings_app", "--tab", tab],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
        **_detach_kwargs(),
    )
    return proc.pid


def _detach_kwargs() -> dict:
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "DETACHED_PROCESS", 0)}
    return {"start_new_session": True}


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="vidcraft-settings")
    ap.add_argument("--tab", default="providers", choices=TABS)
    args = ap.parse_args(argv)
    try:
        import dearpygui.dearpygui as dpg
    except Exception as e:  # noqa: BLE001
        print(f"dearpygui unavailable: {e}", file=sys.stderr)
        print("Install it with `uv pip install dearpygui` (re-run after `uv sync`).",
              file=sys.stderr)
        return 2
    if not has_display():
        print("Headless machine: use `vidcraft settings-status` or environment config.",
              file=sys.stderr)
        return 2
    dpg.create_context()
    try:
        try:
            dpg.create_viewport(title="VIDCraft Settings — Local Configuration Manager",
                                width=860, height=620)
        except Exception as e:  # noqa: BLE001 — no GL/display after all
            print(f"cannot open display: {e}", file=sys.stderr)
            return 2
        dpg.set_global_font_scale(1.12)
        with dpg.window(tag="vidcraft_main", no_title_bar=True, no_move=True,
                        no_resize=True, no_close=True):
            from vidcraft.gui import pages

            tabs = pages.build_all()
            pages.select_tab(tabs, args.tab)
        dpg.setup_dearpygui()
        dpg.show_viewport()
        dpg.set_primary_window("vidcraft_main", True)
        dpg.start_dearpygui()
    finally:
        try:
            dpg.destroy_context()
        except Exception:  # noqa: BLE001
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

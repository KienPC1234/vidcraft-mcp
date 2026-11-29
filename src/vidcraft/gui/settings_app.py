"""Settings GUI entry point. Runs in its OWN process, never inside the MCP server.

Launch: `python -m vidcraft.gui.settings_app [--tab providers|ai|render|storage|diagnostics]`
Headless (no desktop session): exits 2 with a CLI/env hint instead of hanging.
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
        return True  # still guarded by TclError at Tk() creation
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
        import tkinter as tk
        from tkinter import ttk
    except Exception as e:  # noqa: BLE001
        print(f"tkinter unavailable: {e}", file=sys.stderr)
        return 2
    try:
        root = tk.Tk()
    except Exception as e:  # noqa: BLE001 — e.g. TclError: no display
        print(f"cannot open display: {e}", file=sys.stderr)
        print("Headless machine: use `vidcraft settings-status` or environment config.",
              file=sys.stderr)
        return 2
    root.title("VIDCraft Settings — Local Configuration Manager")
    root.geometry("720x520")
    try:
        from vidcraft.gui import pages

        nb = ttk.Notebook(root)
        nb.pack(fill="both", expand=True, padx=8, pady=8)
        frames = pages.build_all(nb)
        nb.select(frames.get(args.tab, frames["providers"]))
        root.mainloop()
    finally:
        try:
            root.destroy()
        except Exception:  # noqa: BLE001
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

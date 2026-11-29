"""Settings GUI pages. All reads/writes go through config.manager + SecretsStore.

Keys are shown as configured/not-configured only; entry fields hold the typed
value transiently and write straight to the OS credential store on Save.
"""
from __future__ import annotations

from typing import Any


def build_all(notebook: Any) -> dict:
    from vidcraft.config import manager, secrets as secrets_mod
    from vidcraft.config.schema import AppConfig

    cfg: AppConfig = manager.load()
    store = secrets_mod.SecretsStore()
    frames = {
        "providers": build_providers(notebook, store),
        "ai": build_ai(notebook, cfg),
        "render": build_render(notebook, cfg),
        "storage": build_storage(notebook, cfg),
        "diagnostics": build_diagnostics(notebook),
    }
    return frames


def _save_cfg(cfg) -> str:
    from vidcraft.config import manager

    manager.save(cfg)
    return "Saved."


def build_providers(nb: Any, store: Any) -> Any:
    from tkinter import ttk
    from vidcraft.config import provider_test
    from vidcraft.config.schema import PROVIDERS

    frame = ttk.Frame(nb)
    nb.add(frame, text="Providers")
    ttk.Label(frame, text="Provider Connections",
              font=("TkDefaultFont", 12, "bold")).pack(anchor="w", padx=10, pady=(10, 2))
    ttk.Label(frame, text="Keys go to the OS credential store. This window never prints them.",
              foreground="gray").pack(anchor="w", padx=10, pady=(0, 8))
    for p in PROVIDERS:
        pid = p["id"]
        box = ttk.LabelFrame(frame, text=f"{p['label']} — {p['desc']}")
        box.pack(fill="x", padx=10, pady=4)
        status = ttk.Label(box, text=_status_text(store.is_configured(pid)))
        status.grid(row=0, column=0, padx=6, pady=4, sticky="w")
        import tkinter as tk

        entry = ttk.Entry(box, show="•", width=44)
        entry.grid(row=0, column=1, padx=6, pady=4)
        msg = ttk.Label(box, text="", foreground="gray")
        msg.grid(row=1, column=0, columnspan=4, padx=6, sticky="w")

        def _save(pid=pid, entry=entry, status=status, msg=msg):
            store.set(pid, entry.get())
            entry.delete(0, tk.END)
            status.config(text=_status_text(store.is_configured(pid)))
            msg.config(text="Saved to credential store.")

        def _test(pid=pid, entry=entry, msg=msg):
            typed = entry.get().strip()
            key = typed if typed else (store.get(pid) or "")
            if not key:
                msg.config(text="No key to test.")
                return
            msg.config(text="Testing…")
            msg.update_idletasks()
            # NOTE: key is used in-process only, result carries no secret
            res = provider_test.test_provider(pid, key)
            entry.delete(0, tk.END)
            msg.config(text=f"{res['code']} ({res['latency_ms']} ms)")

        def _clear(pid=pid, status=status, msg=msg, entry=entry):
            store.delete(pid)
            entry.delete(0, tk.END)
            status.config(text=_status_text(False))
            msg.config(text="Removed.")

        ttk.Button(box, text="Save", command=_save).grid(row=0, column=2, padx=2)
        ttk.Button(box, text="Test", command=_test).grid(row=0, column=3, padx=2)
        ttk.Button(box, text="Clear", command=_clear).grid(row=0, column=4, padx=2)
    return frame


def _status_text(configured: bool) -> str:
    return "● Configured" if configured else "○ Not configured"


def build_ai(nb: Any, cfg: Any) -> Any:
    from tkinter import ttk

    frame = ttk.Frame(nb)
    nb.add(frame, text="AI Local")
    ttk.Label(frame, text="Local AI Models", font=("TkDefaultFont", 12, "bold")).pack(anchor="w", padx=10, pady=(10, 8))
    import tkinter as tk

    model = tk.StringVar(value=cfg.ai.whisper_model)
    ttk.Label(frame, text="Whisper model (tiny = fastest, larger = more accurate):").pack(anchor="w", padx=10)
    ttk.Combobox(frame, textvariable=model,
                 values=["tiny", "base", "small", "medium", "large-v3", "turbo"],
                 state="readonly", width=20).pack(anchor="w", padx=10, pady=4)
    device = tk.StringVar(value=cfg.ai.device)
    ttk.Label(frame, text="Device:").pack(anchor="w", padx=10)
    ttk.Combobox(frame, textvariable=device, values=["auto", "cpu", "cuda"],
                 state="readonly", width=20).pack(anchor="w", padx=10, pady=4)
    msg = ttk.Label(frame, text="", foreground="gray")
    msg.pack(anchor="w", padx=10, pady=8)

    def _save():
        cfg.ai.whisper_model = model.get()
        cfg.ai.device = device.get()
        msg.config(text=_save_cfg(cfg))

    ttk.Button(frame, text="Save", command=_save).pack(anchor="w", padx=10)
    return frame


def build_render(nb: Any, cfg: Any) -> Any:
    from tkinter import ttk
    import tkinter as tk

    frame = ttk.Frame(nb)
    nb.add(frame, text="Render")
    ttk.Label(frame, text="Render Settings", font=("TkDefaultFont", 12, "bold")).pack(anchor="w", padx=10, pady=(10, 8))
    hw = tk.StringVar(value=cfg.render.hwaccel)
    ttk.Label(frame, text="Hardware acceleration:").pack(anchor="w", padx=10)
    ttk.Combobox(frame, textvariable=hw,
                 values=["auto", "off", "cuda", "qsv", "videotoolbox"],
                 state="readonly", width=20).pack(anchor="w", padx=10, pady=4)
    crf_e = tk.StringVar(value=str(cfg.render.crf_export))
    ttk.Label(frame, text="Export CRF (lower = better, 18 default):").pack(anchor="w", padx=10)
    ttk.Entry(frame, textvariable=crf_e, width=10).pack(anchor="w", padx=10, pady=4)
    msg = ttk.Label(frame, text="", foreground="gray")
    msg.pack(anchor="w", padx=10, pady=8)

    def _save():
        try:
            cfg.render.crf_export = max(0, min(51, int(crf_e.get())))
        except ValueError:
            msg.config(text="CRF must be a number.")
            return
        cfg.render.hwaccel = hw.get()
        msg.config(text=_save_cfg(cfg))

    ttk.Button(frame, text="Save", command=_save).pack(anchor="w", padx=10)
    return frame


def build_storage(nb: Any, cfg: Any) -> Any:
    from tkinter import filedialog, ttk
    import tkinter as tk

    frame = ttk.Frame(nb)
    nb.add(frame, text="Storage")
    ttk.Label(frame, text="Workspace & Cache", font=("TkDefaultFont", 12, "bold")).pack(anchor="w", padx=10, pady=(10, 8))
    ws = tk.StringVar(value=cfg.storage.workspace or "(follow VIDCRAFT_WORKSPACE env)")
    ttk.Label(frame, text="Workspace folder (empty = env/default):").pack(anchor="w", padx=10)
    ttk.Entry(frame, textvariable=ws, width=64).pack(anchor="w", padx=10, pady=4)
    msg = ttk.Label(frame, text="", foreground="gray")
    msg.pack(anchor="w", padx=10, pady=4)

    def _browse():
        d = filedialog.askdirectory()
        if d:
            ws.set(d)

    def _save():
        v = ws.get().strip()
        cfg.storage.workspace = "" if v.startswith("(follow") else v
        msg.config(text=_save_cfg(cfg))

    ttk.Button(frame, text="Browse…", command=_browse).pack(anchor="w", padx=10)
    ttk.Button(frame, text="Save", command=_save).pack(anchor="w", padx=10, pady=(6, 0))
    return frame


def build_diagnostics(nb: Any) -> Any:
    from tkinter import ttk

    frame = ttk.Frame(nb)
    nb.add(frame, text="Diagnostics")
    ttk.Label(frame, text="System Diagnostics", font=("TkDefaultFont", 12, "bold")).pack(anchor="w", padx=10, pady=(10, 4))
    import tkinter as tk

    out = tk.Text(frame, height=20, width=80, wrap="word")
    out.pack(fill="both", expand=True, padx=10, pady=4)

    def _run():
        from vidcraft.config import diagnostics as diag
        from vidcraft.settings import SETTINGS

        out.delete("1.0", tk.END)
        out.insert(tk.END, "Collecting (includes ~1s encode benchmark)…\n")
        out.update_idletasks()
        info = diag.collect(SETTINGS, bench=True)
        import json

        out.delete("1.0", tk.END)
        out.insert(tk.END, json.dumps(info, indent=2, ensure_ascii=False))

    ttk.Button(frame, text="Run checks", command=_run).pack(anchor="w", padx=10, pady=6)
    return frame

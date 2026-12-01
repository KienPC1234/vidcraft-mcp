"""Settings GUI business logic. Pure Python, no Dear PyGui import.

Everything here is unit-testable headless: it maps AppConfig/SecretsStore
to plain widget values and back, validates, and runs provider checks.
pages.py only renders these values with DPG items and forwards callbacks.
Secrets pass through transiently (typed value -> store) and are never
returned in any message.
"""
from __future__ import annotations

from typing import Any

WHISPER_MODELS = ("tiny", "base", "small", "medium", "large-v3", "turbo")
AI_DEVICES = ("auto", "cpu", "cuda")
HWACCELS = ("auto", "off", "cuda", "qsv", "videotoolbox")


def load_state(cfg: Any, store: Any) -> dict:
    """Snapshot config + provider flags into plain widget values."""
    from vidcraft.config.schema import PROVIDERS

    return {
        "providers": [
            {"id": p["id"], "label": p["label"], "desc": p["desc"],
             "configured": bool(store.is_configured(p["id"]))}
            for p in PROVIDERS
        ],
        "whisper_model": cfg.ai.whisper_model,
        "ai_device": cfg.ai.device,
        "hwaccel": cfg.render.hwaccel,
        "crf_export": str(cfg.render.crf_export),
        "workspace": cfg.storage.workspace or "",
    }


def status_text(configured: bool) -> str:
    return "● Configured" if configured else "○ Not configured"


def provider_save(store: Any, pid: str, typed: str) -> tuple[str, str]:
    """Store a typed key. Returns (status_text, message). Clears nothing here;
    the view wipes the entry field after calling."""
    store.set(pid, typed)
    return status_text(store.is_configured(pid)), "Saved to credential store."


def provider_test(store: Any, pid: str, typed: str) -> str:
    """Test typed-or-stored key. Returns a message with no secret in it."""
    from vidcraft.config import provider_test

    key = (typed or "").strip() or (store.get(pid) or "")
    if not key:
        return "No key to test."
    res = provider_test.test_provider(pid, key)
    return f"{res['code']} ({res['latency_ms']} ms)"


def provider_clear(store: Any, pid: str) -> tuple[str, str]:
    store.delete(pid)
    return status_text(False), "Removed."


def apply_ai(cfg: Any, whisper_model: str, device: str) -> tuple[Any, str]:
    from vidcraft.config import manager

    cfg.ai.whisper_model = whisper_model
    cfg.ai.device = device
    manager.save(cfg)
    return cfg, "Saved."


def apply_render(cfg: Any, hwaccel: str, crf_text: str) -> tuple[Any, str]:
    from vidcraft.config import manager

    try:
        crf = int(str(crf_text).strip())
    except (TypeError, ValueError):
        return cfg, "CRF must be a number."
    if not 0 <= crf <= 51:
        return cfg, "CRF must be 0..51."
    cfg.render.crf_export = crf
    cfg.render.hwaccel = hwaccel
    manager.save(cfg)
    return cfg, "Saved."


def apply_storage(cfg: Any, workspace: str) -> tuple[Any, str]:
    from vidcraft.config import manager

    cfg.storage.workspace = workspace.strip()
    manager.save(cfg)
    return cfg, "Saved."


def diagnostics_text() -> str:
    """Blocking collect with benchmark, formatted for the text view."""
    import json

    from vidcraft.config import diagnostics as diag
    from vidcraft.settings import SETTINGS

    info = diag.collect(SETTINGS, bench=True)
    return json.dumps(info, indent=2, ensure_ascii=False)

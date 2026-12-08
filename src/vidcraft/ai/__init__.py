"""Open, typed AI backend layer for VIDCraft.

    from vidcraft.ai import SttOptions, EmbedOptions, resolve, register, Backend

- `resolve("stt", "auto")` picks the best locally usable engine.
- `register(...)` adds a backend (installed entry point or explicit local
  plugin) without touching the MCP layer.
- `vidcraft.ai.models` stores named local checkpoints; nothing here downloads.
"""
from __future__ import annotations

from vidcraft.ai import models
from vidcraft.ai.base import DetectBackend, EmbeddingBackend, SttBackend, TtsBackend
from vidcraft.ai.options import DetectOptions, EmbedOptions, SttOptions
from vidcraft.ai.registry import (
    PLUGIN_ENV,
    PLUGIN_GROUP,
    Backend,
    Registry,
    describe,
    register,
    registry,
    resolve,
)
from vidcraft.ai.tts import (
    PronunciationOverride,
    TtsCapabilities,
    TtsRequest,
    TtsResult,
    TtsSpan,
    TtsVoice,
    synthesize_speech,
)


def status() -> dict:
    """Read-only snapshot for settings_capabilities / diagnostics."""
    return {
        "backends": describe(),
        "models": models.overview(),
        "models_file": str(models.presets_path()),
        "warnings": list(registry.warnings),
    }


__all__ = [
    "Backend", "DetectBackend", "DetectOptions", "EmbedOptions",
    "EmbeddingBackend", "PLUGIN_ENV", "PLUGIN_GROUP", "Registry",
    "SttBackend", "SttOptions", "describe", "models", "register",
    "PronunciationOverride", "TtsBackend", "TtsCapabilities", "TtsRequest",
    "TtsResult", "TtsSpan", "TtsVoice", "registry", "resolve", "status",
    "synthesize_speech",
]

"""Config schema. Non-secret options only — keys live in SecretsStore (master §17)."""
from __future__ import annotations

from pydantic import BaseModel, Field


class RenderConfig(BaseModel):
    crf_preview: int = 30
    crf_export: int = 18
    preset_preview: str = "veryfast"
    preset_export: str = "medium"
    hwaccel: str = "auto"  # auto | off | cuda | qsv | videotoolbox


class AIConfig(BaseModel):
    whisper_model: str = "tiny"
    device: str = "auto"  # auto | cpu | cuda
    stt_engine: str = "local"  # local | remote


class StorageConfig(BaseModel):
    workspace: str = ""  # empty = follow VIDCRAFT_WORKSPACE env / default
    cache_limit_mb: int = 10240


class AppConfig(BaseModel):
    version: int = 1
    render: RenderConfig = Field(default_factory=RenderConfig)
    ai: AIConfig = Field(default_factory=AIConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    providers_enabled: dict[str, bool] = Field(default_factory=dict)


# Static provider catalog. Keys are NEVER stored here.
PROVIDERS: tuple[dict, ...] = (
    {"id": "pexels", "label": "Pexels", "desc": "Stock photos & videos", "required": False},
    {"id": "pixabay", "label": "Pixabay", "desc": "Music, images & sound effects", "required": False},
    {"id": "openai", "label": "OpenAI", "desc": "Optional cloud transcription", "required": False},
    {"id": "groq", "label": "Groq", "desc": "Optional fast cloud transcription", "required": False},
)

PROVIDER_IDS = frozenset(p["id"] for p in PROVIDERS)

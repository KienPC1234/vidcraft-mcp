"""Named model presets: user-declared local checkpoints, no downloads.

A preset is how a user/agent says "use this local model for this job" without
hardcoding paths in every MCP call:

    models:
      whisper-vi-small:
        kind: stt
        backend: faster-whisper
        path: /models/faster-whisper-small-vi
        language: vi
        license: MIT
      clip-b32-custom:
        kind: embedding
        backend: open-clip
        arch: ViT-B-32
        pretrained: laion2b_s34b_b79k

The file lives in the user config dir (or `VIDCRAFT_MODELS_FILE`), never in a
project: a portable project must not smuggle executable/model config across
machines (AGENTS.md §0.5/§0.6). `fetch` remains the only network path.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from vidcraft.platforms import user_config_dir
from vidcraft.storage.atomic import write_text
from vidcraft.storage.locks import file_lock

PRESET_ENV = "VIDCRAFT_MODELS_FILE"


class ModelPreset(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    kind: Literal["stt", "embedding", "detect"]
    backend: str = "auto"
    path: str = ""                 # local checkpoint directory/file
    repo: str = ""                 # HF repo id (for status only; never fetched here)
    pretrained: str = ""           # open_clip tag
    arch: str = "ViT-B-32"
    device: str = "auto"
    language: str = ""             # preferred BCP-47 hint
    license: str = ""
    options: dict = Field(default_factory=dict)

    @field_validator("name", mode="before")
    @classmethod
    def _name(cls, v):
        text = str(v or "").strip()
        if not text or any(c in text for c in "/\\"):
            raise ValueError("preset name must be a non-empty file-name-safe string")
        return text

    @field_validator("device", mode="before")
    @classmethod
    def _device(cls, v):
        text = str(v or "auto").strip().lower()
        if text not in ("auto", "cpu", "cuda"):
            raise ValueError("device must be auto|cpu|cuda")
        return text


def presets_path() -> Path:
    raw = os.environ.get(PRESET_ENV, "").strip()
    if raw:
        return Path(raw).expanduser()
    directory = user_config_dir()
    primary = directory / "models.yaml"
    if primary.exists():
        return primary
    # Older releases ignored XDG_CONFIG_HOME and used lowercase on macOS.
    legacy = (directory.parent / "vidcraft" if directory.name == "VIDCraft"
              else Path.home() / ".config" / "vidcraft") / "models.yaml"
    return legacy if legacy.is_file() else primary


def load_presets() -> dict[str, ModelPreset]:
    return _load_presets(presets_path())


def _load_presets(path: Path) -> dict[str, ModelPreset]:
    if not path.exists():
        return {}
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001 — a bad file must not break every AI call
        return {}
    raw = doc.get("models", doc) if isinstance(doc, dict) else {}
    out: dict[str, ModelPreset] = {}
    if not isinstance(raw, dict):
        return out
    for name, item in raw.items():
        if not isinstance(item, dict):
            continue
        try:
            out[str(name)] = ModelPreset(name=str(name), **item)
        except Exception:  # noqa: BLE001 — skip invalid entries, keep the rest
            continue
    return out


def get_preset(name: str) -> ModelPreset | None:
    if not name:
        return None
    return load_presets().get(str(name).strip())


def _write_presets(path: Path, current: dict[str, ModelPreset]) -> Path:
    doc = {"models": {name: preset.model_dump(exclude={"name"})
                      for name, preset in sorted(current.items())}}
    return write_text(path, yaml.safe_dump(doc, sort_keys=False, allow_unicode=True))


def save_preset(preset: ModelPreset | dict) -> Path:
    item = preset if isinstance(preset, ModelPreset) else ModelPreset(**preset)
    path = presets_path()
    with file_lock(path.with_suffix(".lock")):
        current = _load_presets(path)
        current[item.name] = item
        return _write_presets(path, current)


def delete_preset(name: str) -> bool:
    path = presets_path()
    if not path.is_file():
        return False
    with file_lock(path.with_suffix(".lock")):
        current = _load_presets(path)
        if name not in current:
            return False
        del current[name]
        _write_presets(path, current)
        return True


def status(preset: ModelPreset) -> dict:
    """Local readiness only; never touches the network."""
    path = Path(preset.path).expanduser() if preset.path else None
    return {
        "name": preset.name,
        "kind": preset.kind,
        "backend": preset.backend,
        "path": str(path) if path else "",
        "path_exists": bool(path and path.exists()),
        "repo": preset.repo,
        "license": preset.license,
        "language": preset.language,
    }


def overview() -> list[dict]:
    return [status(p) for p in sorted(load_presets().values(), key=lambda p: p.name)]


def resolve_for(kind: str, name: str) -> tuple[ModelPreset | None, str]:
    """Return (preset, model argument) for a kind; unknown names pass through.

    A name that matches a preset wins; a raw path stays a path. This keeps
    ad-hoc `model=/path/to/checkpoint` working exactly as before.
    """
    item = get_preset(name)
    if item is None:
        return None, str(name or "")
    if item.kind != kind:
        from vidcraft.domain.errors import err

        raise err("SCHEMA",
                  f"model preset '{name}' is for {item.kind}, not {kind}",
                  location={"model": name, "kind": kind},
                  suggestions=[{"kind": item.kind}])
    return item, (item.path or item.repo or name)

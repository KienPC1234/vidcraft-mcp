"""Config file manager. User config dir, never repo, never project. Atomic writes + migration."""
from __future__ import annotations

import os
import tomllib
from pathlib import Path

from vidcraft.config.schema import AppConfig

CONFIG_FILENAME = "config.toml"


def user_config_dir() -> Path:
    """OS-appropriate per-user config dir (multi-platform, no new dependency)."""
    if os.name == "nt":
        base = os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming"))
        return Path(base) / "VIDCraft"
    if __import__("sys").platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "VIDCraft"
    base = os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))
    return Path(base) / "vidcraft"


def config_path(config_dir: Path | None = None) -> Path:
    return (config_dir or user_config_dir()) / CONFIG_FILENAME


def load(config_dir: Path | None = None) -> AppConfig:
    """Load config, migrating older versions. Missing file -> defaults."""
    p = config_path(config_dir)
    if not p.exists():
        cfg = AppConfig()
        _import_env_once(cfg)
        return cfg
    try:
        raw = tomllib.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — corrupt config falls back, never crashes server
        return AppConfig()
    return migrate(raw)


def migrate(raw: dict) -> AppConfig:
    """v0 (no version / partial) -> current. Unknown keys ignored by Pydantic."""
    if not isinstance(raw, dict):
        return AppConfig()
    raw = dict(raw)
    raw["version"] = 1
    try:
        return AppConfig.model_validate(raw)
    except Exception:  # noqa: BLE001
        return AppConfig()


def save(cfg: AppConfig, config_dir: Path | None = None) -> Path:
    """Atomic TOML write. Secrets are never part of cfg (enforced by schema)."""
    import tomli_w

    p = config_path(config_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    data = cfg.model_dump()
    text = tomli_w.dumps(data)
    tmp = p.with_suffix(".toml.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(p)
    return p


def _import_env_once(cfg: AppConfig) -> None:
    """First-run convenience: pick up VIDCRAFT_WORKSPACE into config (no secrets)."""
    ws = os.environ.get("VIDCRAFT_WORKSPACE", "").strip()
    if ws:
        cfg.storage.workspace = ws


def effective_workspace(cfg: AppConfig) -> str:
    """Config override wins; empty falls back to env/defaults handled by Settings."""
    return cfg.storage.workspace.strip()

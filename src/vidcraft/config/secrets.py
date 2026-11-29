"""Secrets store: OS credential store first, restricted file fallback otherwise.

ARCHITECTURE RULE (AGENTS.md): API keys never appear in MCP tool arguments,
responses, or logs. Tools expose is_configured()/status_all() only.
get() exists for server-side provider calls (M3) and the local GUI process.

Backends: `keyring` (Windows Credential Locker / macOS Keychain /
Secret Service) when installed (uv: `vidcraft-mcp[settings]`), else a
0600 JSON file in the user config dir. The file backend is explicitly
NOT OS-keychain grade — status reports which backend is active.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

SERVICE_NAME = "vidcraft-mcp"


class SecretsStore:
    def __init__(self, config_dir: Path | None = None):
        from vidcraft.config.manager import user_config_dir

        self.dir = config_dir or user_config_dir()
        self._keyring = self._load_keyring()

    @staticmethod
    def _load_keyring() -> Any | None:
        try:
            import keyring  # type: ignore

            # fail-safe: keyring without usable backend raises at call time
            return keyring
        except Exception:  # noqa: BLE001
            return None

    @property
    def backend(self) -> str:
        if self._keyring is not None:
            try:
                self._keyring.get_keyring()
                return "os_keychain"
            except Exception:  # noqa: BLE001
                return "file_0600"
        return "file_0600"

    def _fallback_path(self) -> Path:
        return self.dir / "secrets.json"

    def _read_fallback(self) -> dict:
        p = self._fallback_path()
        if not p.exists():
            return {}
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return {}

    def _write_fallback(self, data: dict) -> None:
        from vidcraft.storage.store import write_json

        write_json(self._fallback_path(), data)
        try:
            os.chmod(self._fallback_path(), 0o600)
        except Exception:  # noqa: BLE001 — Windows: best effort
            pass

    def set(self, provider: str, key: str) -> None:
        from vidcraft.config.schema import PROVIDER_IDS

        if provider not in PROVIDER_IDS:
            from vidcraft.domain.errors import err as _err

            raise _err("SCHEMA", f"Unknown provider {provider}",
                       location={"provider": provider})
        key = (key or "").strip()
        if not key:
            self.delete(provider)
            return
        if self.backend == "os_keychain":
            assert self._keyring is not None
            self._keyring.set_password(SERVICE_NAME, provider, key)
            return
        data = self._read_fallback()
        data[provider] = key
        self._write_fallback(data)

    def get(self, provider: str) -> str | None:
        """Server/GUI-side only. NEVER call from an MCP tool handler."""
        if self.backend == "os_keychain":
            assert self._keyring is not None
            try:
                return self._keyring.get_password(SERVICE_NAME, provider)
            except Exception:  # noqa: BLE001
                return None
        val = self._read_fallback().get(provider)
        return val if isinstance(val, str) and val else None

    def delete(self, provider: str) -> None:
        if self.backend == "os_keychain":
            assert self._keyring is not None
            try:
                self._keyring.delete_password(SERVICE_NAME, provider)
            except Exception:  # noqa: BLE001
                pass
            return
        data = self._read_fallback()
        data.pop(provider, None)
        self._write_fallback(data)

    def is_configured(self, provider: str) -> bool:
        return bool(self.get(provider))

    def status_all(self) -> dict[str, dict[str, Any]]:
        """MCP-safe: booleans + backend name only. No secret material."""
        from vidcraft.config.schema import PROVIDERS

        out: dict[str, dict[str, Any]] = {}
        for p in PROVIDERS:
            out[p["id"]] = {"label": p["label"], "configured": self.is_configured(p["id"]),
                            "required": p["required"]}
        return out


def scrub(obj: Any, secrets: list[str]) -> Any:
    """Defensive redaction for anything leaving the process boundary."""
    if isinstance(obj, dict):
        return {k: scrub(v, secrets) for k, v in obj.items()}
    if isinstance(obj, list):
        return [scrub(v, secrets) for v in obj]
    if isinstance(obj, str):
        for s in secrets:
            if s and s in obj:
                obj = obj.replace(s, "***")
        return obj
    return obj

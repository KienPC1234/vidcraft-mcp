"""Bounded TTL JSON cache for provider search results.

Keys are ``sha256(provider|query|params)``; values never contain API keys
(callers pass normalized provider results only).  Writes go through
``vidcraft.storage.store.write_json`` (atomic tmp + fsync + os.replace).
The cache is deletable at any time — it is never source of truth.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

from vidcraft.settings import Settings
from vidcraft.storage.store import write_json

_KEY_RE = re.compile(r"^[0-9a-f]{64}$")


def _now() -> float:
    """Indirection so tests can advance TTL without sleeping."""
    return time.time()


def cache_key(provider: str, query: str, params: dict[str, Any]) -> str:
    raw = json.dumps(
        {"provider": provider, "query": query, "params": params},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class ProviderCache:
    """Per-workspace search cache under ``shared_cache_dir/providers/<ns>``."""

    def __init__(
        self,
        settings: Settings,
        *,
        ttl_sec: float = 30 * 60,
        max_entries: int = 256,
        namespace: str = "",
    ) -> None:
        if int(max_entries) < 1:
            raise ValueError("max_entries must be >= 1")
        base = settings.shared_cache_dir / "providers"
        self.root = base / namespace if namespace else base
        self.ttl_sec = float(ttl_sec)
        self.max_entries = int(max_entries)

    def _path(self, key: str) -> Path:
        if not isinstance(key, str) or not _KEY_RE.fullmatch(key):
            raise ValueError("cache key must be a lowercase sha256 hex digest")
        return self.root / f"{key}.json"

    def _entries(self) -> list[Path]:
        if not self.root.exists():
            return []
        # Only this cache's sha256 files; ``providers/pixabay_items`` and
        # ``providers/items`` are separate caches with numeric item names.
        return sorted(
            (
                p
                for p in self.root.glob("*.json")
                if p.is_file() and _KEY_RE.fullmatch(p.stem)
            ),
            key=lambda p: p.stat().st_mtime,
        )

    def get(self, key: str) -> dict[str, Any] | None:
        path = self._path(key)
        if not path.exists():
            return None
        try:
            if path.stat().st_size > 4 * 1024 * 1024:
                return None
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 — a torn cache entry is simply a miss
            path.unlink(missing_ok=True)
            return None
        if not isinstance(payload, dict) or payload.get("key") != key:
            path.unlink(missing_ok=True)
            return None
        stored_at = payload.get("stored_at")
        if not isinstance(stored_at, (int, float)):
            path.unlink(missing_ok=True)
            return None
        if self.ttl_sec > 0 and (_now() - float(stored_at)) > self.ttl_sec:
            path.unlink(missing_ok=True)
            return None
        value = payload.get("value")
        return value if isinstance(value, dict) else None

    def put(self, key: str, value: dict[str, Any]) -> None:
        if not isinstance(value, dict):
            raise ValueError("cache value must be a dict")
        path = self._path(key)
        self._prune(keep=path)
        write_json(
            path,
            {"key": key, "stored_at": _now(), "value": value},
        )

    def _prune(self, *, keep: Path) -> None:
        entries = [p for p in self._entries() if p != keep]
        while len(entries) >= self.max_entries:
            oldest = entries.pop(0)
            try:
                oldest.unlink(missing_ok=True)
            except OSError:
                break

    def stats(self) -> dict[str, Any]:
        entries = self._entries()
        total = 0
        for p in entries:
            try:
                total += p.stat().st_size
            except OSError:
                continue
        return {
            "entries": len(entries),
            "bytes": total,
            "ttl_sec": self.ttl_sec,
            "max_entries": self.max_entries,
            "namespace": self.root.name,
        }

    def clear(self) -> int:
        removed = 0
        for p in self._entries():
            try:
                p.unlink(missing_ok=True)
                removed += 1
            except OSError:
                continue
        return removed


__all__ = ["ProviderCache", "cache_key"]

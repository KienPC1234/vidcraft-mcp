"""Process-wide cache for optional ML models (max 2 entries, LRU).

faster-whisper and CLIP model loads cost seconds-to-tens-of-seconds plus
hundreds of MB; without this cache every transcribe/search call pays that
again. The MCP server is long-lived, so caching across calls is the whole
win. Thread-safe; concurrent first-loads may duplicate work once but always
return a usable model.
"""
from __future__ import annotations

import threading
from typing import Any, Callable

_CACHE: dict = {}
_LOCK = threading.Lock()
_MAXSIZE = 2


def get_or_load(key: tuple, loader: Callable[[], Any],
                on_evict: Callable[[Any], None] | None = None) -> Any:
    """Return the cached object for key, else build it with loader()."""
    with _LOCK:
        if key in _CACHE:
            _CACHE[key] = _CACHE.pop(key)  # refresh: most-recently-used last
            return _CACHE[key]
    obj = loader()
    evicted = None
    with _LOCK:
        _CACHE[key] = obj
        while len(_CACHE) > _MAXSIZE:
            _old = next(iter(_CACHE))
            evicted = _CACHE.pop(_old)
    if evicted is not None and on_evict is not None:
        try:
            on_evict(evicted)
        except Exception:  # noqa: BLE001 — eviction must never break inference
            pass
    return obj


def clear() -> None:
    """Test hook: drop all cached models."""
    with _LOCK:
        _CACHE.clear()

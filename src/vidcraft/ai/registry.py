"""Open registry for local AI backends.

Built-ins register themselves; installed packages can add more through the
`vidcraft.ai.backends` entry-point group; an explicit `VIDCRAFT_AI_PLUGINS`
directory is also supported for local development. There is deliberately no
project-level plugin path: `timeline.json` and a downloaded asset bundle must
never be able to execute code (AGENTS.md §0.1).

Selection is deterministic: explicit name wins, `auto` walks available
backends by priority. An unavailable backend is a typed error with a reason,
never a silent fallback to a different model.
"""
from __future__ import annotations

import builtins
import importlib.util
import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from vidcraft.domain.errors import err

PLUGIN_GROUP = "vidcraft.ai.backends"
PLUGIN_ENV = "VIDCRAFT_AI_PLUGINS"


@dataclass(frozen=True)
class Backend:
    kind: str                     # "stt" | "embedding" | "detect" | "tts"
    name: str
    priority: int
    requires: tuple[str, ...]
    handler: Any
    description: str = ""
    source: str = "builtin"       # builtin | entrypoint | plugin


def _module_present(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:  # noqa: BLE001 — malformed/partial installs count as absent
        return False


class Registry:
    def __init__(self, discover_builtins: bool = True) -> None:
        self._items: dict[tuple[str, str], Backend] = {}
        self._discovered = False
        self._builtins = discover_builtins
        self._source = "builtin"
        self.warnings: list[str] = []

    # -- registration -------------------------------------------------
    def register(self, backend: Backend, *, override: bool = False,
                 source: str | None = None) -> bool:
        backend = replace(backend, source=source or self._source
                          or backend.source or "builtin")
        key = (backend.kind, backend.name)
        if key in self._items and not override:
            self.warnings.append(
                f"ignored duplicate {backend.kind} backend '{backend.name}' "
                f"from {backend.source}")
            return False
        self._items[key] = backend
        return True

    # -- lookup -------------------------------------------------------
    def discover(self) -> None:
        if self._discovered:
            return
        self._discovered = True
        if self._builtins:
            from vidcraft.ai import builtins as _builtins

            _builtins.register_defaults(self)
        self._discover_entry_points()
        self._discover_user_dir()

    def get(self, kind: str, name: str) -> Backend | None:
        self.discover()
        return self._items.get((kind, str(name)))

    def list(self, kind: str | None = None) -> list[Backend]:
        self.discover()
        items = list(self._items.values())
        if kind:
            items = [b for b in items if b.kind == kind]
        return sorted(items, key=lambda b: (-b.priority, b.name))

    def available(self, kind: str, name: str) -> bool:
        b = self.get(kind, name)
        return bool(b and self._usable(b))

    # -- selection ----------------------------------------------------
    def _usable(self, b: Backend) -> bool:
        try:
            probe = getattr(b.handler, "available", None)
            if callable(probe):
                return bool(probe())
        except Exception:  # noqa: BLE001 — a broken probe is "not usable"
            return False
        return all(_module_present(m) for m in b.requires)

    def _reason(self, b: Backend) -> str:
        try:
            reason = getattr(b.handler, "unavailable_reason", None)
            if callable(reason):
                msg = reason()
                if msg:
                    return str(msg)
        except Exception:  # noqa: BLE001
            pass
        if b.requires:
            return f"requires {', '.join(b.requires)}"
        return "not available on this machine"

    def resolve(self, kind: str, name: str = "auto") -> Backend:
        self.discover()
        wanted = str(name or "auto").strip()
        if wanted.lower() != "auto":
            b = self.get(kind, wanted)
            if b is None:
                names = [x.name for x in self.list(kind)]
                raise err("UNSUPPORTED", f"unknown {kind} backend '{wanted}'",
                          location={"backend": wanted},
                          suggestions=[{"backend": n} for n in names] or
                                      [{"hint": "install a backend or use auto"}])
            if not self._usable(b):
                raise err("NEEDS_EXTRA",
                          f"{kind} backend '{b.name}' is not usable: {self._reason(b)}",
                          location={"backend": b.name}, recoverable=True,
                          suggestions=[{"backend": "auto"},
                                       {"hint": "install the optional extra or set the model path"}])
            return b
        for b in self.list(kind):
            if self._usable(b):
                return b
        wanted_reqs = sorted({r for x in self.list(kind) for r in x.requires})
        raise err("NEEDS_EXTRA",
                  f"no usable {kind} backend on this machine",
                  location={"kind": kind}, recoverable=True,
                  suggestions=[{"hint": "install one of: " + (", ".join(wanted_reqs) or "a backend")},
                               {"hint": "see vidcraft models status"}])

    # -- discovery ----------------------------------------------------
    def _discover_entry_points(self) -> None:
        try:
            from importlib.metadata import entry_points

            eps = entry_points()
            group = (eps.select(group=PLUGIN_GROUP) if hasattr(eps, "select")
                     else eps.get(PLUGIN_GROUP, ()))
        except Exception as e:  # noqa: BLE001 — metadata is advisory
            self.warnings.append(f"entry-point discovery unavailable: {e}")
            return
        for ep in group:
            prev, self._source = self._source, f"entrypoint:{ep.name}"
            try:
                loader = ep.load()
                loader(self)
            except Exception as e:  # noqa: BLE001 — one bad plugin must not win
                self.warnings.append(f"plugin '{ep.name}' failed: {e}")
            finally:
                self._source = prev

    def _discover_user_dir(self) -> None:
        raw = os.environ.get(PLUGIN_ENV, "").strip()
        if not raw:
            return
        root = Path(raw).expanduser()
        if not root.is_dir():
            self.warnings.append(f"{PLUGIN_ENV} is not a directory: {root}")
            return
        for path in sorted(root.glob("*.py")):
            if path.name.startswith("_"):
                continue
            mod_name = f"vidcraft_ai_plugin_{path.stem}"
            prev, self._source = self._source, "plugin"
            try:
                spec = importlib.util.spec_from_file_location(mod_name, path)
                if spec is None or spec.loader is None:
                    raise RuntimeError("not a loadable module")
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                register = getattr(mod, "register", None)
                if not callable(register):
                    raise RuntimeError("missing register(registry) callable")
                register(self)
            except Exception as e:  # noqa: BLE001 — explicit opt-in, but isolate
                self.warnings.append(f"plugin file '{path.name}' failed: {e}")
            finally:
                self._source = prev

    # -- introspection ------------------------------------------------
    def describe(self, kind: str | None = None) -> builtins.list[dict]:
        from vidcraft.ai.base import TtsBackend

        return [{
            "kind": b.kind,
            "name": b.name,
            "priority": b.priority,
            "requires": list(b.requires),
            "available": self._usable(b),
            "source": b.source,
            "description": b.description,
            **({"capabilities": b.handler.capabilities.model_dump(mode="json")}
               if b.kind == "tts" and isinstance(b.handler, TtsBackend) else {}),
        } for b in self.list(kind)]


registry = Registry()


def register(backend: Backend, *, override: bool = False) -> bool:
    return registry.register(backend, override=override)


def resolve(kind: str, name: str = "auto") -> Backend:
    return registry.resolve(kind, name)


def describe(kind: str | None = None) -> list[dict]:
    return registry.describe(kind)

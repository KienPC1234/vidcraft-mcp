"""Effect Registry: typed catalog, capability filtering, no fake availability.

Master §35: Effect Definition (stable semantic ID) vs Implementation (backend adapter).
M1: only backends marked tested render; experimental returns honest unavailable error.
"""
from __future__ import annotations

import sys
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from vidcraft.resources import load_yaml_resource, packaged_yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CATALOG = REPO_ROOT / "presets" / "effects.yaml"


class Implementation(BaseModel):
    backend: str
    status: str = "experimental"  # tested | experimental | broken_on_platform
    priority: int = 10


class EffectDef(BaseModel):
    id: str
    version: str = "1.0.0"
    label: str = ""
    family: str = ""
    params: dict = Field(default_factory=dict)
    requires: dict = Field(default_factory=dict)
    implementations: list[Implementation] = Field(default_factory=list)
    cost: dict = Field(default_factory=dict)
    fallback: list[str] = Field(default_factory=list)
    qa: dict = Field(default_factory=dict)


def _catalog_path() -> Path:
    # Packaged wheel resources first so an installed wheel works from any
    # CWD; fall back to the source-tree presets for editable checkouts.
    pkg = packaged_yaml("effects.yaml")
    if pkg is not None and pkg.exists():
        return pkg
    if DEFAULT_CATALOG.exists():
        return DEFAULT_CATALOG
    # installed package layout fallback
    alt = Path(sys.prefix) / "share" / "vidcraft" / "effects.yaml"
    return alt


@lru_cache(maxsize=1)
def load_catalog(path: str | Path | None = None) -> dict[str, EffectDef]:
    if path is not None:
        p = Path(path)
        if not p.exists():
            return {}
        docs = [doc for doc in yaml.safe_load_all(p.read_text(encoding="utf-8")) if doc]
    else:
        docs = load_yaml_resource("effects.yaml", many=True)
    out: dict[str, EffectDef] = {}
    for doc in docs:
        ef = EffectDef.model_validate(doc)
        out[ef.id] = ef
    return out


def catalog_list(family: str | None = None, tested_only: bool = True) -> list[EffectDef]:
    defs: list[EffectDef] = list(load_catalog().values())
    if family:
        defs = [d for d in defs if d.family == family]
    if tested_only:
        defs = [d for d in defs if any(i.status == "tested" for i in d.implementations)]
    return sorted(defs, key=lambda d: d.id)


def inspect_effect(effect_id: str) -> EffectDef:
    cat = load_catalog()
    if effect_id not in cat:
        from vidcraft.domain.errors import err as _err

        raise _err("NOT_FOUND", f"Unknown effect {effect_id}", location={"effect_id": effect_id})
    return cat[effect_id]


def require_tested(effect_id: str) -> EffectDef:
    ef = inspect_effect(effect_id)
    if not any(i.status == "tested" for i in ef.implementations):
        from vidcraft.domain.errors import err as _err

        raise _err(
            "UNSUPPORTED",
            f"Effect {effect_id} is experimental in M1 (no tested backend)",
            message_vi=f"Effect {effect_id} chưa hỗ trợ ở M1",
            location={"effect_id": effect_id},
            suggestions=[{"effect_id": f} for f in ef.fallback] or [{"action": "pick tested effect"}],
        )
    return ef

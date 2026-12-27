"""In-process template registry (P04)."""
from __future__ import annotations

import builtins
from collections.abc import Sequence
from functools import lru_cache

from vidcraft.domain.errors import err
from vidcraft.templates.schema import TemplateSpec


class TemplateRegistry:
    """Validated template collection; stable ordering by registration/name."""

    def __init__(self) -> None:
        self._specs: dict[str, TemplateSpec] = {}

    def register(self, spec: TemplateSpec | dict, *, replace: bool = False) -> TemplateSpec:
        typed = spec if isinstance(spec, TemplateSpec) else TemplateSpec.model_validate(spec)
        if typed.id in self._specs and not replace:
            raise err("CONFLICT", f"Template {typed.id!r} already registered",
                      location={"template_id": typed.id})
        self._specs[typed.id] = typed
        return typed

    def get(self, template_id_or_name: str) -> TemplateSpec:
        key = str(template_id_or_name or "").strip()
        if key in self._specs:
            return self._specs[key]
        lowered = key.lower()
        for spec in self._specs.values():
            if spec.id.lower() == lowered or spec.name.lower() == lowered:
                return spec
        raise err("NOT_FOUND", f"Unknown template {template_id_or_name!r}",
                  location={"template_id": template_id_or_name},
                  suggestions=[{"template_id": tid} for tid in sorted(self._specs)])

    def list(self) -> Sequence[TemplateSpec]:
        return [self._specs[key] for key in sorted(self._specs)]

    def names(self) -> builtins.list[str]:
        return [spec.name for spec in self.list()]

    def validate_all(self) -> builtins.list[str]:
        """Validate cross-references; returns list of spec ids."""
        problems: list[str] = []
        for spec in self._specs.values():
            if spec.fallback.template_id == spec.id:
                problems.append(f"{spec.id}: fallback template cannot be self")
            elif spec.fallback.template_id not in self._specs:
                problems.append(
                    f"{spec.id}: fallback template {spec.fallback.template_id!r} missing"
                )
        if problems:
            raise err("SCHEMA", "Template registry validation failed: " + "; ".join(problems),
                      suggestions=[{"action": "register fallback templates first"}])
        return [spec.id for spec in self.list()]

    def __len__(self) -> int:
        return len(self._specs)


@lru_cache(maxsize=1)
def builtin_registry() -> TemplateRegistry:
    from vidcraft.templates.builtin import BUILTIN_TEMPLATES

    registry = TemplateRegistry()
    for spec in BUILTIN_TEMPLATES:
        registry.register(spec)
    registry.validate_all()
    return registry


def get_template(template_id_or_name: str) -> TemplateSpec:
    return builtin_registry().get(template_id_or_name)


def list_templates() -> builtins.list[TemplateSpec]:
    return builtins.list(builtin_registry().list())


def clear_registry_cache() -> None:
    builtin_registry.cache_clear()

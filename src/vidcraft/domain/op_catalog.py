"""Machine-readable catalog of timeline ops (discovery for agents).

`timeline_patch` accepts 40+ typed ops but its schema only surfaces through
validation errors. These helpers generate the catalog straight from the
Pydantic `Op` union, so docs can never drift from what the transaction
actually accepts: one entry per op tag with its docstring summary, required
fields, and the full JSON schema on demand via `inspect`.
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from vidcraft.domain import operations as _ops

_EXCLUDE = {"Op", "PatchRequest", "Keyframe"}


def _models() -> list[type[BaseModel]]:
    out = []
    for name in dir(_ops):
        if name in _EXCLUDE or name.startswith("_"):
            continue
        obj = getattr(_ops, name)
        if (isinstance(obj, type)
                and hasattr(obj, "model_fields")
                and "op" in getattr(obj, "model_fields", {})):
            try:
                tag = obj.model_fields["op"].default
            except Exception:  # noqa: BLE001
                continue
            if isinstance(tag, str):
                out.append(obj)
    return sorted(out, key=lambda m: str(m.model_fields["op"].default))


def _summary(model: type[BaseModel]) -> str:
    doc = (model.__doc__ or "").strip().splitlines()
    return doc[0].strip() if doc else ""


def _field_type(field: Any) -> str:
    ann = getattr(field, "annotation", None)
    name = getattr(ann, "__name__", None) or str(ann)
    # Literal['a','b'] -> a|b; Optional[X] stays readable
    if name == "Literal":
        try:
            args = getattr(ann, "__args__", ())
            return "|".join(str(a) for a in args)
        except Exception:  # noqa: BLE001
            pass
    return name


def catalog() -> list[dict]:
    """One entry per op tag: name, one-line summary, required fields."""
    out = []
    for m in _models():
        fields = m.model_fields
        required = [n for n, f in fields.items() if f.is_required()]
        out.append({
            "op": str(fields["op"].default),
            "summary": _summary(m),
            "required": required,
            "fields": {n: {"type": _field_type(f),
                           "required": f.is_required(),
                           "default": None if f.is_required()
                           else f.get_default(call_default_factory=True)}
                       for n, f in fields.items() if n != "op"},
        })
    return out


def op_names() -> list[str]:
    return [e["op"] for e in catalog()]


def inspect_op(name: str) -> dict:
    """Full schema for one op tag (JSON Schema + docstring + field table)."""
    want = str(name or "").strip()
    for m in _models():
        if str(m.model_fields["op"].default) == want:
            schema = m.model_json_schema()
            fields = m.model_fields
            return {
                "op": want,
                "summary": _summary(m),
                "doc": (m.__doc__ or "").strip(),
                "required": [n for n, f in fields.items() if f.is_required()],
                "json_schema": schema,
            }
    from vidcraft.domain.errors import err

    raise err("NOT_FOUND", f"Unknown op '{want}'",
              location={"op": want},
              suggestions=[{"op": n} for n in op_names()])

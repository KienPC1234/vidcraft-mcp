"""Validated contracts for the optional, experimental Remotion adapter.

A Remotion composition is represented as an extension of the existing VCM
content type: a deterministic ``.vcm`` package whose manifest declares
``runtime.type = "remotion"``. The package retains the editable TSX source in
the existing authoring namespace, keeps the canonical project timeline and
exact-hash trust flow unchanged, and carries Remotion-specific metadata in a
regular ``composition.json`` file validated by :class:`RemotionSourceConfig`.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from vidcraft.domain.errors import err

REMOTION_CONFIG_NAME = "composition.json"
REMOTION_FORMAT = "vidcraft.remotion.composition"
REMOTION_RUNTIME_TYPE = "remotion"
REMOTION_MAX_FILES = 512
REMOTION_MAX_TOTAL_BYTES = 16 * 1024 * 1024
REMOTION_MAX_FILE_BYTES = 4 * 1024 * 1024
REMOTION_ALLOWED_EXTENSIONS = frozenset({
    ".tsx", ".ts", ".css", ".json", ".svg", ".png", ".jpg", ".jpeg", ".webp",
    ".gif", ".woff", ".woff2", ".ttf", ".otf", ".md", ".txt",
})
REMOTION_REJECTED_NAMES = frozenset({
    "package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
    "remotion.config.ts", "remotion.config.js", "vite.config.ts",
    "vite.config.js", "webpack.config.js", "tsconfig.json", ".env",
    # Reserved generated/package names: allowing these in the editable source
    # snapshot either collides with generated files or smuggles a VCM package.
    "manifest.json", "bundle.lock.json", "vidcraft-authoring-v1",
})
_DRIVE_PREFIX = re.compile(r"^[A-Za-z]:")
_COMPONENT_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")


def _relative_file(value: str, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty relative POSIX path")
    if "\\" in value:
        raise ValueError(f"{label} must use POSIX '/' separators")
    if _DRIVE_PREFIX.match(value) or value.startswith("/") or ":" in value:
        raise ValueError(f"{label} must be relative")
    if any(part in ("", ".", "..") for part in value.split("/")):
        raise ValueError(f"{label} must not contain empty, '.' or '..' components")
    if Path(value).suffix.lower() not in REMOTION_ALLOWED_EXTENSIONS:
        raise ValueError(f"{label} uses an unsupported extension")
    return value


class RemotionFps(BaseModel):
    model_config = ConfigDict(extra="forbid")

    num: int = Field(gt=0, le=240)
    den: int = Field(gt=0, le=1001)

    @model_validator(mode="after")
    def _rational_rate(self) -> "RemotionFps":
        if self.num > self.den * 240:
            raise ValueError("fps rate exceeds 240 fps")
        return self

    def as_float(self) -> float:
        return self.num / self.den


class RemotionSourceConfig(BaseModel):
    """Validated ``composition.json`` inside a Remotion composition package."""

    model_config = ConfigDict(extra="forbid")

    format: Literal["vidcraft.remotion.composition"] = "vidcraft.remotion.composition"
    version: int = Field(default=1, ge=1, le=1)
    name: str = Field(min_length=1, max_length=120)
    composition: str = Field(min_length=1, max_length=120)
    component: str = Field(min_length=1, max_length=120)
    entry: str = Field(default="Root.tsx", max_length=180)
    component_entry: str = Field(default="Composition.tsx", max_length=180)
    license: str = Field(default="UNLICENSED", min_length=1, max_length=120)
    alpha: bool = False
    width: int = Field(default=1920, ge=16, le=3840)
    height: int = Field(default=1080, ge=16, le=2160)
    fps: RemotionFps = Field(default_factory=lambda: RemotionFps(num=30, den=1))
    duration_frames: int = Field(default=120, ge=1, le=108000)
    default_props: dict[str, Any] = Field(default_factory=dict)
    props_schema: dict[str, Any] = Field(default_factory=dict)

    @field_validator("entry", "component_entry")
    @classmethod
    def _entry_paths(cls, value: str, info: Any) -> str:
        return _relative_file(value, f"composition.json {info.field_name}")

    @field_validator("composition", "component")
    @classmethod
    def _component_names(cls, value: str, info: Any) -> str:
        text = value.strip()
        if info.field_name == "component" and not _COMPONENT_RE.fullmatch(text):
            raise ValueError("component must be a valid JavaScript export identifier")
        if info.field_name == "composition" and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}", text):
            raise ValueError("composition must use letters, digits, '.', '_' or '-'")
        return text

    @field_validator("default_props", "props_schema")
    @classmethod
    def _bounded_json(cls, value: dict[str, Any], info: Any) -> dict[str, Any]:
        import json

        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True)
        if len(encoded.encode("utf-8")) > 64 * 1024:
            raise ValueError(f"{info.field_name} exceeds 64 KiB")
        return value


def validate_source_tree(source_dir: Path) -> list[tuple[str, Path]]:
    """Return sorted regular files or raise a typed POLICY error.

    The adapter deliberately rejects npm metadata/scripts, bundled configs,
    environment files, symlinks, dotfiles, node_modules and oversized trees:
    Remotion bundling must never execute arbitrary package hooks or config
    pulled from an AI-generated source directory.
    """
    root = Path(source_dir)
    if root.is_symlink() or not root.is_dir():
        raise err(
            "SCHEMA",
            "Remotion source must be a regular directory",
            location={"source": root.name},
            suggestions=[{"hint": "pass a source directory containing composition.json and TSX files"}],
        )
    files: list[tuple[str, Path]] = []
    total = 0
    import os

    for current, dir_names, file_names in os.walk(root):
        kept: list[str] = []
        for dir_name in sorted(dir_names):
            full = Path(current) / dir_name
            rel = full.relative_to(root).as_posix()
            if dir_name in {"node_modules", ".git", "__pycache__", ".pytest_cache"}:
                raise err(
                    "POLICY",
                    f"Remotion source must not contain {dir_name}/; dependencies belong to the operator runtime",
                    location={"entry": rel},
                )
            if dir_name.lower() in REMOTION_REJECTED_NAMES or dir_name.lower() == "composition.json":
                raise err(
                    "POLICY",
                    "Remotion source uses a reserved file/directory name",
                    location={"entry": rel},
                )
            if dir_name.startswith(".") or full.is_symlink():
                raise err(
                    "POLICY",
                    "Remotion source must not contain hidden directories or symlinks",
                    location={"entry": rel},
                )
            if not full.is_dir():
                raise err("POLICY", "Remotion source contains a non-directory entry", location={"entry": rel})
            kept.append(dir_name)
        dir_names[:] = kept
        for name in sorted(file_names):
            full = Path(current) / name
            rel = full.relative_to(root).as_posix()
            if full.is_symlink() or not full.is_file():
                raise err("POLICY", "Remotion source must contain only regular files", location={"entry": rel})
            if (name.startswith(".")
                    or name.lower() in REMOTION_REJECTED_NAMES
                    or (name.lower() == "composition.json" and rel != "composition.json")):
                raise err(
                    "POLICY",
                    "Remotion source must not contain package metadata, config, reserved or dotfiles",
                    location={"entry": rel},
                    suggestions=[{"hint": "ship only composition.json and TSX/CSS/assets; no package.json or remotion.config.*"}],
                )
            suffix = full.suffix.lower()
            if suffix not in REMOTION_ALLOWED_EXTENSIONS:
                raise err(
                    "POLICY",
                    f"Remotion source file type {suffix or '(none)'} is not allowed",
                    location={"entry": rel},
                )
            size = full.stat().st_size
            if size > REMOTION_MAX_FILE_BYTES:
                raise err("POLICY", "Remotion source file exceeds the 4 MiB limit", location={"entry": rel})
            total += size
            if len(files) + 1 > REMOTION_MAX_FILES:
                raise err("POLICY", "Remotion source exceeds 512 files")
            if total > REMOTION_MAX_TOTAL_BYTES:
                raise err("POLICY", "Remotion source exceeds the 16 MiB total source limit")
            files.append((rel, full))
    files.sort(key=lambda item: item[0])
    return files


def load_source_config(source_dir: Path) -> RemotionSourceConfig:
    """Parse and validate ``composition.json`` from a source directory."""
    import json

    path = Path(source_dir) / REMOTION_CONFIG_NAME
    if not path.is_file() or path.is_symlink():
        raise err(
            "SCHEMA",
            "Remotion source needs composition.json",
            location={"source_file": REMOTION_CONFIG_NAME},
            suggestions=[{"action": "add_composition_json"}],
        )
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise err(
            "VCM_SCHEMA_INVALID",
            f"Invalid {REMOTION_CONFIG_NAME}: {type(exc).__name__}",
            location={"source_file": REMOTION_CONFIG_NAME},
        ) from None
    try:
        return RemotionSourceConfig.model_validate(raw)
    except Exception as exc:  # noqa: BLE001 - pydantic envelope conversion
        from pydantic import ValidationError

        if isinstance(exc, ValidationError):
            first = exc.errors(include_url=False)[0]
            field = ".".join(str(part) for part in first.get("loc", ())) or "composition.json"
            raise err(
                "VCM_SCHEMA_INVALID",
                f"Invalid {REMOTION_CONFIG_NAME} ({field}): {first.get('msg', 'validation failed')}",
                location={"source_file": REMOTION_CONFIG_NAME, "path": field},
                suggestions=[{"action": "fix_composition_json", "path": field}],
            ) from None
        raise


def validate_props(schema: dict[str, Any], props: dict[str, Any]) -> dict[str, Any]:
    """Validate editable props against the declared JSON-schema subset.

    Supported keywords: type (object/array/string/number/integer/boolean),
    required, properties, additionalProperties, enum, minimum, maximum,
    minLength, maxLength, pattern, minItems, maxItems, items. Unknown
    keywords are ignored, never treated as permissive code execution.
    """
    errors: list[str] = []

    def check(value: Any, node: Any, path: str) -> None:
        if not isinstance(node, dict):
            return
        expected = node.get("type")
        if expected == "object" and not isinstance(value, dict):
            errors.append(f"{path} must be an object")
            return
        if expected == "array" and not isinstance(value, list):
            errors.append(f"{path} must be an array")
            return
        if expected == "string" and not isinstance(value, str):
            errors.append(f"{path} must be a string")
            return
        if expected == "boolean" and not isinstance(value, bool):
            errors.append(f"{path} must be a boolean")
            return
        if expected in ("number", "integer"):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                errors.append(f"{path} must be a number")
                return
            if expected == "integer" and not isinstance(value, int):
                errors.append(f"{path} must be an integer")
                return
        if "enum" in node:
            if not isinstance(node["enum"], list):
                raise ValueError("enum must be a list")
            if value not in node["enum"]:
                errors.append(f"{path} must be one of {node['enum']!r}")
        if expected == "object":
            raw_properties = node.get("properties")
            if raw_properties is not None and not isinstance(raw_properties, dict):
                raise ValueError("properties must be an object")
            raw_required = node.get("required")
            if raw_required is not None and not isinstance(raw_required, list):
                raise ValueError("required must be a list")
            properties = raw_properties or {}
            for key in raw_required or []:
                if not isinstance(key, str):
                    raise ValueError("required entries must be strings")
                if key not in value:
                    errors.append(f"{path}.{key} is required")
            if node.get("additionalProperties") is False:
                extra = sorted(set(value) - set(properties))
                if extra:
                    errors.append(f"{path} has unknown propert{'y' if len(extra) == 1 else 'ies'} {extra!r}")
            for key, child in properties.items():
                if key in value:
                    check(value[key], child, f"{path}.{key}")
        elif expected == "array":
            if "items" in node and not isinstance(node["items"], dict):
                raise ValueError("items must be an object schema")
            if "minItems" in node and not isinstance(node["minItems"], int):
                raise ValueError("minItems must be an integer")
            if "maxItems" in node and not isinstance(node["maxItems"], int):
                raise ValueError("maxItems must be an integer")
            if "minItems" in node and len(value) < node["minItems"]:
                errors.append(f"{path} needs at least {node['minItems']} item(s)")
            if "maxItems" in node and len(value) > node["maxItems"]:
                errors.append(f"{path} allows at most {node['maxItems']} item(s)")
            items = node.get("items")
            if isinstance(items, dict):
                for index, item in enumerate(value):
                    check(item, items, f"{path}[{index}]")
        elif expected == "string":
            if "minLength" in node and len(value) < node["minLength"]:
                errors.append(f"{path} is shorter than {node['minLength']} characters")
            if "maxLength" in node and len(value) > node["maxLength"]:
                errors.append(f"{path} is longer than {node['maxLength']} characters")
            if "pattern" in node:
                try:
                    if re.search(str(node["pattern"]), value) is None:
                        errors.append(f"{path} does not match the required pattern")
                except re.error:
                    errors.append(f"{path} has an invalid schema pattern")
        elif expected in ("number", "integer"):
            if "minimum" in node and value < node["minimum"]:
                errors.append(f"{path} must be >= {node['minimum']}")
            if "maximum" in node and value > node["maximum"]:
                errors.append(f"{path} must be <= {node['maximum']}")

    if schema:
        try:
            check(props, schema, "props")
        except (TypeError, AttributeError, KeyError, ValueError):
            raise err(
                "SCHEMA",
                "Remotion props_schema is malformed",
                location={"props_schema": "composition.json"},
                suggestions=[{"hint": "use JSON-schema keyword types: properties/required/enum/minimum/maximum/minLength/maxLength/pattern/minItems/maxItems/items"}],
            ) from None
    if errors:
        raise err(
            "SCHEMA",
            "Remotion props failed validation: " + "; ".join(errors[:6]),
            location={"props": "props"},
            details={"errors": errors[:20]},
            suggestions=[{"hint": "use the composition's declared props schema and defaults"}],
        )
    return props

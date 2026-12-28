"""`.vcm` composition manifest schema (`vidcraft.composition`).

This module is a pure parser/validator: no filesystem writes, no execution and
no network.  The manifest is the trusted description of a code-video
composition, so enums are closed and every referenced path is checked before a
package is allowed near an extraction directory.

Errors always use the domain envelope from :mod:`vidcraft.domain.errors`:

* ``VCM_SCHEMA_INVALID`` for parse/validation/path failures,
* JSON syntax errors carry ``source_file`` plus 1-based ``line``/``column``
  derived from ``json.JSONDecodeError.pos``.

Unknown *extra* fields are preserved (forward compatibility).  Unknown role,
port-type or capability values are rejected because roles/port types are closed
enums; ``capabilities`` remains a free-form string list for now (the host must
probe them before trusting a package).
"""
from __future__ import annotations

import copy
import json
import re
from enum import Enum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from vidcraft.domain.errors import DomainError, err

FORMAT_NAME = "vidcraft.composition"

ManifestVersion = Literal["1.0.0-draft", "1.1.0-draft"]
_CURRENT_VERSION = "1.1.0-draft"


class Role(str, Enum):
    """Closed entrypoint role enum (plan v3.6 §2.3)."""

    SCENE = "scene"
    VIDEO_SOURCE = "video_source"
    OVERLAY = "overlay"
    TITLE = "title"
    GENERATOR = "generator"
    EFFECT = "effect"
    TRANSITION = "transition"
    COMPOSITION = "composition"
    AUDIO_VISUALIZER = "audio_visualizer"


class PortType(str, Enum):
    """Closed port type enum (plan v3.6 §2.4)."""

    VIDEO_FRAME = "video_frame"
    FRAME_SEQUENCE = "frame_sequence"
    AUDIO_SAMPLES = "audio_samples"
    MASK_FRAME = "mask_frame"
    TEXT = "text"
    SCALAR = "scalar"
    VECTOR2 = "vector2"
    COLOR = "color"
    SIGNAL_TRACK = "signal_track"


_DRIVE_PREFIX = re.compile(r"^[A-Za-z]:")


def _check_relative_path(value: str, label: str) -> str:
    """Reject absolute, traversal, UNC, drive and backslash paths.

    Manifest paths are relative POSIX paths inside the package.  ``.`` and
    empty path components are rejected too: canonical paths only.
    """
    if not value or not value.strip():
        raise ValueError(f"{label} must be a non-empty relative POSIX path")
    if "\\" in value:
        raise ValueError(f"{label} must use POSIX '/' separators, not backslashes: {value!r}")
    if _DRIVE_PREFIX.match(value) or ":" in value:
        raise ValueError(f"{label} must not contain a drive prefix or ':': {value!r}")
    if value.startswith("/"):
        raise ValueError(f"{label} must be relative, not absolute: {value!r}")
    if value.endswith("/"):
        raise ValueError(f"{label} must name a file, not end with '/': {value!r}")
    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"{label} must not contain empty, '.' or '..' components: {value!r}")
    return value


class Runtime(BaseModel):
    model_config = ConfigDict(extra="allow")

    # ``remotion`` is the optional experimental adapter runtime; the package,
    # trust and entrypoint contracts stay identical to browser-html modules.
    type: Literal["browser-html", "remotion"]
    entry: str = Field(min_length=1)
    seek_api: str | None = None
    deterministic: bool = True
    offline: bool = True

    @field_validator("entry")
    @classmethod
    def _entry_is_relative(cls, value: str) -> str:
        return _check_relative_path(value, "runtime.entry")


class CanvasFps(BaseModel):
    model_config = ConfigDict(extra="allow")

    num: int = Field(gt=0)
    den: int = Field(gt=0)


class Canvas(BaseModel):
    model_config = ConfigDict(extra="allow")

    width: int = Field(gt=0)
    height: int = Field(gt=0)
    fps: CanvasFps
    duration_frames: int = Field(ge=0)
    alpha_mode: Literal["straight", "premultiplied", "opaque"] = "straight"
    color_space: Literal["srgb", "rec709"] = "srgb"
    background: str = "transparent"


class Port(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str = Field(min_length=1)
    type: PortType
    required: bool = False


class Entrypoint(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str = Field(min_length=1)
    role: Role
    entry: str = Field(min_length=1)
    input_ports: list[Port] = Field(default_factory=list)
    output_ports: list[Port] = Field(min_length=1)

    @field_validator("entry")
    @classmethod
    def _entry_is_relative(cls, value: str) -> str:
        return _check_relative_path(value, "entrypoints[].entry")

    @model_validator(mode="after")
    def _port_names_unique(self) -> Entrypoint:
        names = [p.name for p in self.input_ports] + [p.name for p in self.output_ports]
        if len(set(names)) != len(names):
            raise ValueError(
                f"port names in entrypoint {self.id!r} must be unique "
                "and input/output names must not clash"
            )
        return self


class MediaBinding(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str = Field(min_length=1)
    type: Literal["video_slot", "image_slot", "model_slot"]
    required: bool = False
    source: Literal["project_asset_id"] = "project_asset_id"
    render_mode: Literal["host_composite", "browser_model"] = "host_composite"

    @model_validator(mode="after")
    def _mode_matches_slot(self) -> MediaBinding:
        if (self.type == "model_slot") != (self.render_mode == "browser_model"):
            raise ValueError("model_slot requires browser_model; image and video slots require host_composite")
        return self


class CompositionManifest(BaseModel):
    model_config = ConfigDict(extra="allow")

    format: Literal["vidcraft.composition"]
    format_version: ManifestVersion
    id: str = Field(min_length=1)
    version: str = Field(min_length=1)
    runtime: Runtime
    canvas: Canvas
    entrypoints: list[Entrypoint] = Field(min_length=1)
    media_bindings: list[MediaBinding] = Field(default_factory=list)
    design_tokens: str | None = None
    dependencies: list[Any] = Field(default_factory=list)
    assets: list[Any] = Field(default_factory=list)
    capabilities: list[str] = Field(default_factory=list)
    license: str = Field(min_length=1)

    @field_validator("design_tokens")
    @classmethod
    def _design_tokens_is_relative(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _check_relative_path(value, "design_tokens")

    @model_validator(mode="after")
    def _entrypoint_and_binding_names_unique(self) -> CompositionManifest:
        ids = [ep.id for ep in self.entrypoints]
        if len(set(ids)) != len(ids):
            raise ValueError("entrypoint ids must be unique")
        binding_names = [binding.name for binding in self.media_bindings]
        if len(set(binding_names)) != len(binding_names):
            raise ValueError("media binding names must be unique")
        return self


def migrate_manifest(payload: dict[str, Any]) -> dict[str, Any]:
    """Pure 1.0.0-draft -> 1.1.0-draft migration.

    * entrypoint ``output_port`` (single object) becomes ``output_ports`` list
    * input port ``kind`` becomes ``type``
    * ``media_bindings`` defaults to ``[]``
    * canvas gains ``color_space="srgb"`` and ``alpha_mode="straight"``

    The input mapping is never mutated; a deep copy is returned.
    """
    data = copy.deepcopy(payload)
    if data.get("format_version") != "1.0.0-draft":
        return data

    for entrypoint in data.get("entrypoints", []) or []:
        if not isinstance(entrypoint, dict):
            continue
        if "output_port" in entrypoint:
            single = entrypoint.pop("output_port")
            if "output_ports" not in entrypoint or not entrypoint.get("output_ports"):
                if isinstance(single, dict):
                    entrypoint["output_ports"] = [single]
                elif isinstance(single, list):
                    entrypoint["output_ports"] = single
                else:
                    entrypoint["output_ports"] = []
        for port in entrypoint.get("input_ports", []) or []:
            if isinstance(port, dict) and "kind" in port:
                port.setdefault("type", port["kind"])
                port.pop("kind", None)

    data.setdefault("media_bindings", [])
    canvas = data.get("canvas")
    if isinstance(canvas, dict):
        canvas.setdefault("color_space", "srgb")
        canvas.setdefault("alpha_mode", "straight")
    data["format_version"] = _CURRENT_VERSION
    return data


def _line_column(text: str, position: int) -> tuple[int, int]:
    line = text.count("\n", 0, position) + 1
    last_newline = text.rfind("\n", 0, position)
    column = position - last_newline
    return line, column


def _json_safe_error_items(exc: ValidationError) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for item in exc.errors(include_url=False):
        value = item.get("input")
        if isinstance(value, (str, int, float, bool)) or value is None:
            safe_value: Any = value
        else:
            safe_value = repr(value)[:200]
        items.append(
            {
                "type": str(item.get("type", "")),
                "loc": [str(part) for part in item.get("loc", ())],
                "msg": str(item.get("msg", "")),
                "input": safe_value,
            }
        )
    return items


def _validation_error(exc: ValidationError, source_file: str) -> DomainError:
    items = _json_safe_error_items(exc)
    first = items[0] if items else {"loc": [], "msg": "manifest validation failed"}
    field = ".".join(first["loc"]) or "manifest"
    return err(
        "VCM_SCHEMA_INVALID",
        f"Invalid composition manifest ({field}): {first['msg']}",
        location={"source_file": source_file, "path": field},
        details={"source_file": source_file, "errors": items},
        suggestions=[{"action": "fix_manifest", "path": field}],
    )


def parse_manifest(
    data: str | bytes | dict[str, Any],
    source_file: str = "manifest.json",
) -> CompositionManifest:
    """Parse JSON text/bytes or a dict, migrate it, and validate strictly."""
    payload: Any
    if isinstance(data, bytes):
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise err(
                "VCM_SCHEMA_INVALID",
                f"{source_file} is not valid UTF-8",
                location={"source_file": source_file},
                details={"source_file": source_file, "reason": str(exc)},
                suggestions=[{"action": "save_manifest_as_utf8", "path": source_file}],
            ) from None
        payload = _parse_json_text(text, source_file)
    elif isinstance(data, str):
        payload = _parse_json_text(data, source_file)
    elif isinstance(data, dict):
        payload = copy.deepcopy(data)
    else:
        raise err(
            "VCM_SCHEMA_INVALID",
            "manifest input must be JSON text, bytes or an object",
            location={"source_file": source_file},
            details={"source_file": source_file, "received_type": type(data).__name__},
            suggestions=[{"action": "pass_manifest_json_object", "path": source_file}],
        )

    if not isinstance(payload, dict):
        raise err(
            "VCM_SCHEMA_INVALID",
            "composition manifest root must be a JSON object",
            location={"source_file": source_file},
            details={"source_file": source_file, "received_type": type(payload).__name__},
            suggestions=[{"action": "wrap_manifest_in_object", "path": source_file}],
        )

    payload = migrate_manifest(payload)
    try:
        return CompositionManifest.model_validate(payload)
    except ValidationError as exc:
        raise _validation_error(exc, source_file) from None


def _parse_json_text(text: str, source_file: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        line, column = _line_column(text, exc.pos)
        raise err(
            "VCM_SCHEMA_INVALID",
            f"{source_file}:{line}:{column}: invalid JSON ({exc.msg})",
            location={
                "source_file": source_file,
                "line": line,
                "column": column,
                "path": "",
            },
            details={
                "source_file": source_file,
                "line": line,
                "column": column,
                "position": exc.pos,
                "reason": exc.msg,
            },
            suggestions=[{"action": "fix_json_at", "line": line, "column": column}],
        ) from None


def load_manifest(path: str | Path) -> CompositionManifest:
    """Read a manifest file from disk without leaking an absolute path."""
    manifest_path = Path(path)
    try:
        data = manifest_path.read_bytes()
    except OSError as exc:
        raise err(
            "VCM_SCHEMA_INVALID",
            f"cannot read manifest {manifest_path.name!r}: {exc.strerror or exc}",
            location={"source_file": manifest_path.name},
            details={"source_file": manifest_path.name, "reason": str(exc)},
            suggestions=[{"action": "check_manifest_path", "path": manifest_path.name}],
        ) from None
    return parse_manifest(data, source_file=manifest_path.name)


def dump_manifest(manifest: CompositionManifest) -> dict[str, Any]:
    """Return a JSON-ready dict (enums as strings, no ``None`` fields)."""
    return manifest.model_dump(mode="json", exclude_none=True)

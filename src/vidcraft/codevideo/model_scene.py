"""Project-local Product Orbit template using a pinned offline Three.js bundle."""
from __future__ import annotations

import json
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from vidcraft.codevideo.build import build_module
from vidcraft.domain.errors import err
from vidcraft.settings import Settings, is_path_allowed
from vidcraft.storage.atomic import copy_file
from vidcraft.storage.locks import project_lock
from vidcraft.storage.store import load_project, sha256_file, write_json

MODEL_SCENE_ID = "org.vidcraft.product-orbit"
PROP_CONTRACT = "vidcraft.product-orbit.v1"


class OrbitProps(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    start_yaw: float = Field(default=0, ge=-360, le=360)
    orbit_degrees: float = Field(default=360, ge=-720, le=720)
    camera_pitch: float = Field(default=15, ge=-65, le=65)
    camera_distance: float = Field(default=4.8, ge=3, le=12)
    key_light: float = Field(default=3, ge=0, le=8)
    fill_light: float = Field(default=1.8, ge=0, le=6)


def validate_orbit_props(entrypoint, props: dict) -> None:
    if getattr(entrypoint, "props_contract", "") != PROP_CONTRACT:
        return
    try:
        OrbitProps.model_validate(props)
    except ValidationError as exc:
        errors = [{"field": ".".join(map(str, e["loc"])), "type": e["type"]} for e in exc.errors()]
        raise err("SCHEMA", "Invalid Product Orbit props", details={"fields": errors}) from None


def create_model_scene(s: Settings, project_id: str, duration_frames: int | None = None) -> dict:
    try:
        project = load_project(s, project_id)
    except FileNotFoundError:
        raise err("NOT_FOUND", "Project does not exist", location={"project_id": project_id}) from None
    fps = project.timebase
    duration = duration_frames if duration_frames is not None else (
        3 * fps.fps_num + fps.fps_den // 2) // fps.fps_den
    if not 1 <= duration <= 900:
        raise err("SCHEMA", "Product Orbit duration must be 1 to 900 project frames")
    manifest = {
        "format": "vidcraft.composition", "format_version": "1.1.0-draft",
        "id": MODEL_SCENE_ID, "version": "1.0.0",
        "runtime": {"type": "browser-html", "entry": "entry.html",
                    "seek_api": "window.VidCraft.seek", "deterministic": True, "offline": True},
        "canvas": {**project.canvas.model_dump(), "fps": {"num": fps.fps_num, "den": fps.fps_den},
                   "duration_frames": duration, "background": "transparent",
                   "alpha_mode": "straight", "color_space": "srgb"},
        "entrypoints": [{"id": "scene", "role": "overlay", "entry": "entry.html",
                         "props_contract": PROP_CONTRACT,
                         "output_ports": [{"name": "video", "type": "video_frame"}]}],
        "media_bindings": [{"name": "model", "type": "model_slot", "required": True,
                            "render_mode": "browser_model"}],
        "capabilities": ["browser-webgl"],
        "license": "AGPL-3.0-only AND MIT",
    }
    modules = s.project_dir(project_id) / ".vidcraft" / "modules"
    if not is_path_allowed(s, modules) or not modules.resolve().is_relative_to(s.project_dir(project_id).resolve()):
        raise err("POLICY", "Module directory is outside the project")
    staging_root = s.data_dir if is_path_allowed(s, s.data_dir) else modules.parent
    staging_root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".vidcraft-orbit-", dir=staging_root) as temporary:
        work = Path(temporary)
        source = work / "product-orbit"
        source.mkdir()
        template = files("vidcraft.resources").joinpath("model_scene")
        for name in ("entry.html", "orbit.js", "three-gltf.min.js", "THREE_LICENSE.txt"):
            (source / name).write_bytes(template.joinpath(name).read_bytes())
        (source / "config.js").write_text(
            "window.__vcOrbitConfig = Object.freeze("
            f"{json.dumps({'duration': duration, 'defaults': OrbitProps().model_dump()})});\n",
            encoding="utf-8",
        )
        write_json(source / "manifest.json", manifest)
        staged = work / "product-orbit.vcm"
        result = build_module(s, source, out_path=staged)
        target = modules / f"product-orbit-{result['sha256'][:16]}.vcm"
        with project_lock(s, project_id):
            if target.is_symlink() or (target.exists() and sha256_file(target) != result["sha256"]):
                raise err("CONFLICT", "Product Orbit package path already has different content")
            if not target.exists():
                copy_file(staged, target)
    return {"project_id": project_id, "path": str(target), "sha256": result["sha256"],
            "module_id": MODEL_SCENE_ID, "entrypoint": "scene", "binding": "model",
            "duration_frames": duration, "props_schema": OrbitProps.model_json_schema()}

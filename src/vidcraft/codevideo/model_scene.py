"""Project-local Product Orbit template using a pinned offline Three.js bundle."""
from __future__ import annotations

import json
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from vidcraft.codevideo.build import build_module
from vidcraft.domain.errors import err
from vidcraft.settings import Settings, is_path_allowed
from vidcraft.storage.atomic import copy_file
from vidcraft.storage.locks import project_lock
from vidcraft.storage.store import load_project, sha256_file, write_json

MODEL_SCENE_ID = "org.vidcraft.product-orbit"
PROP_CONTRACT = "vidcraft.product-orbit.v1"
KEYFRAME_CONTRACT = "vidcraft.product-orbit.v2"
OBJECT_TRANSFORM_CONTRACT = "vidcraft.product-orbit.v3"
_OBJECT_TRANSFORMS = {"object_x", "object_y", "object_scale"}


class OrbitKeyframe(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    frame: int = Field(ge=0, le=899)
    yaw: float | None = Field(default=None, ge=-720, le=720)
    camera_pitch: float | None = Field(default=None, ge=-65, le=65)
    camera_distance: float | None = Field(default=None, ge=3, le=12)
    key_light: float | None = Field(default=None, ge=0, le=8)
    fill_light: float | None = Field(default=None, ge=0, le=6)
    object_x: float | None = Field(default=None, ge=-1, le=1)
    object_y: float | None = Field(default=None, ge=-1, le=1)
    object_scale: float | None = Field(default=None, ge=0.25, le=1.5)

    @model_validator(mode="after")
    def has_value(self):
        if not self.model_dump(exclude={"frame"}, exclude_none=True):
            raise ValueError("at least one parameter is required in a keyframe")
        return self


class OrbitProps(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    start_yaw: float = Field(default=0, ge=-360, le=360)
    orbit_degrees: float = Field(default=360, ge=-720, le=720)
    camera_pitch: float = Field(default=15, ge=-65, le=65)
    camera_distance: float = Field(default=4.8, ge=3, le=12)
    key_light: float = Field(default=3, ge=0, le=8)
    fill_light: float = Field(default=1.8, ge=0, le=6)
    object_x: float = Field(default=0, ge=-1, le=1)
    object_y: float = Field(default=0, ge=-1, le=1)
    object_scale: float = Field(default=1, ge=0.25, le=1.5)
    keyframes: list[OrbitKeyframe] = Field(default_factory=list, max_length=64)

    @model_validator(mode="after")
    def require_order(self):
        frames = [key.frame for key in self.keyframes]
        if frames != sorted(set(frames)):
            raise ValueError("keyframes need strictly increasing frame numbers")
        return self


def _parse_props(props: dict) -> OrbitProps:
    try:
        return OrbitProps.model_validate(props)
    except ValidationError as exc:
        errors = [{"field": ".".join(map(str, e["loc"])), "type": e["type"]} for e in exc.errors()]
        raise err("SCHEMA", "Invalid Product Orbit props", details={"fields": errors}) from None


def validate_orbit_props(entrypoint, props: dict, duration: int) -> None:
    contract = getattr(entrypoint, "props_contract", "")
    if contract in (PROP_CONTRACT, KEYFRAME_CONTRACT, OBJECT_TRANSFORM_CONTRACT):
        _validate_prop_contract(_parse_props(props), duration, contract)


def _validate_prop_contract(props: OrbitProps, duration: int, contract: str) -> None:
    if props.keyframes and contract == PROP_CONTRACT:
        raise err("UNSUPPORTED", "Rebuild Product Orbit to use keyframes")
    if contract != OBJECT_TRANSFORM_CONTRACT and (
        props.model_fields_set & _OBJECT_TRANSFORMS
        or any(key.model_fields_set & _OBJECT_TRANSFORMS for key in props.keyframes)
    ):
        raise err("UNSUPPORTED", "Rebuild Product Orbit to use object transforms")
    if props.keyframes and props.keyframes[-1].frame >= duration:
        raise err("SCHEMA", "Orbit keyframe is outside the module duration",
                  location={"frame": props.keyframes[-1].frame, "duration_frames": duration})


def create_model_scene(s: Settings, project_id: str, duration_frames: int | None = None, *,
                       asset_id: str = "", props: dict | None = None, at_frame: int = 0) -> dict:
    parsed_props = _parse_props(props or {})
    try:
        project = load_project(s, project_id)
    except FileNotFoundError:
        raise err("NOT_FOUND", "Project does not exist", location={"project_id": project_id}) from None
    fps = project.timebase
    duration = duration_frames if duration_frames is not None else (
        3 * fps.fps_num + fps.fps_den // 2) // fps.fps_den
    if not 1 <= duration <= 900:
        raise err("SCHEMA", "Product Orbit duration must be 1 to 900 project frames")
    _validate_prop_contract(parsed_props, duration, OBJECT_TRANSFORM_CONTRACT)
    selected_props = parsed_props.model_dump(exclude_unset=True, exclude_none=True)
    if asset_id:
        from vidcraft.app.assets import _resolve_asset, get_assets_manifest

        info = get_assets_manifest(s, project_id).get(asset_id)
        if not info or info.get("kind") != "model_3d":
            raise err("SCHEMA", "Product Orbit requires a project GLB asset",
                      location={"asset_id": asset_id},
                      suggestions=[{"action": "asset_inspect",
                                    "params": {"project_id": project_id, "kind": "model_3d"}}])
        path = _resolve_asset(s, project_id, info)
        if not path.is_file() or not is_path_allowed(s, path):
            raise err("MEDIA", "Product Orbit model is missing or offline",
                      location={"asset_id": asset_id},
                      suggestions=[{"action": "project_maintain",
                                    "params": {"project_id": project_id, "action": "relink"}}])
    manifest = {
        "format": "vidcraft.composition", "format_version": "1.1.0-draft",
        "id": MODEL_SCENE_ID, "version": "1.2.0",
        "runtime": {"type": "browser-html", "entry": "entry.html",
                    "seek_api": "window.VidCraft.seek", "deterministic": True, "offline": True},
        "canvas": {**project.canvas.model_dump(), "fps": {"num": fps.fps_num, "den": fps.fps_den},
                   "duration_frames": duration, "background": "transparent",
                   "alpha_mode": "straight", "color_space": "srgb"},
        "entrypoints": [{"id": "scene", "role": "overlay", "entry": "entry.html",
                         "props_contract": OBJECT_TRANSFORM_CONTRACT,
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
    output = {
        "project_id": project_id, "revision": project.revision,
        "path": str(target), "sha256": result["sha256"], "module_id": MODEL_SCENE_ID,
        "entrypoint": "scene", "binding": "model", "duration_frames": duration,
        "props_schema": OrbitProps.model_json_schema(),
        "trust_request": {"action": "trust_request", "package_id": MODEL_SCENE_ID,
                          "hash": result["sha256"]},
    }
    if asset_id:
        from vidcraft.domain.operations import AddTrack, AddVcmClip

        tracks = {track.id for track in project.tracks}
        track_id = next(f"V{i}" for i in range(2, len(tracks) + 3) if f"V{i}" not in tracks)
        bindings = {"model": asset_id}
        clip = AddVcmClip(track_id=track_id, module_id=MODEL_SCENE_ID, module_hash=result["sha256"],
                          duration_frames=duration, at_frame=at_frame, props=selected_props,
                          bindings=bindings)
        output.update({
            "preview_request": {"action": "preview", "project_id": project_id,
                                "path": str(target), "entrypoint": "scene",
                                "bindings": bindings, "props": selected_props},
            "draft_patch": {"project_id": project_id, "base_revision": project.revision,
                            "dry_run": True, "ops": [
                                AddTrack(track_id=track_id, type="overlay").model_dump(),
                                clip.model_dump(exclude_none=True)]},
        })
    return output

"""Project lifecycle: create / open / list. Portable folders + sqlite index."""
from __future__ import annotations

import unicodedata
import uuid
from pathlib import Path

from vidcraft import __version__
from vidcraft.app.assets import _resolve_asset, get_assets_manifest
from vidcraft.domain.errors import err
from vidcraft.domain.models import Canvas, Project, Timebase, Track
from vidcraft.resources import load_yaml_resource, packaged_yaml
from vidcraft.settings import Settings
from vidcraft.storage import registry
from vidcraft.storage.store import load_project, read_manifest, save_revision, write_manifest


def _formats_path() -> Path | None:
    # Packaged wheel resources first (CWD-independent), then source-tree
    # presets for editable checkouts, then legacy CWD fallback.
    pkg = packaged_yaml("formats.yaml")
    if pkg is not None and pkg.exists():
        return pkg
    repo = Path(__file__).resolve().parents[2] / "presets" / "formats.yaml"
    if repo.exists():
        return repo
    cwd = Path.cwd() / "presets" / "formats.yaml"
    return cwd if cwd.exists() else None


PRESETS = _formats_path()


def _formats() -> dict:
    data = load_yaml_resource("formats.yaml")
    return data if isinstance(data, dict) else {}


def slugify(name: str) -> str:
    """Da Lat Travel -> dalat_travel. Vietnamese diacritics folded to ASCII."""
    name = name.replace("Đ", "D").replace("đ", "d")  # no NFKD decomposition
    norm = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    out = "".join(c.lower() if c.isalnum() else "_" for c in norm)
    return "_".join(p for p in out.split("_") if p) or "project"


def create_project(s: Settings, name: str, profile: str = "short_vertical",
                   policy_id: str = "personal_noncommercial",
                   media_mode: str = "copy",
                   brand_kit: str | dict = "") -> Project:
    fmts = _formats()
    if profile not in fmts:
        raise err("SCHEMA", f"Unknown profile {profile}", location={"profile": profile},
                  suggestions=[{"profile": k} for k in sorted(fmts)][:5])
    if media_mode not in ("copy", "link"):
        raise err("SCHEMA", f"media_mode must be copy|link, got {media_mode}",
                  location={"media_mode": media_mode})
    f = fmts[profile]
    pid = f"{slugify(name)[:40]}_{uuid.uuid4().hex[:8]}"
    p = Project(
        project_id=pid, revision=1, profile_id=profile,
        timebase=Timebase(fps_num=int(f.get("fps_num", 30)), fps_den=int(f.get("fps_den", 1))),
        canvas=Canvas(width=int(f.get("width", 1080)), height=int(f.get("height", 1080))),
        tracks=[
            Track(id="V1", type="video"),
            Track(id="A1", type="audio"),
            Track(id="T1", type="text"),
        ],
        policy_id=policy_id,
    )
    root = s.project_dir(pid)
    for sub in ("source", "renders", "exports", ".vidcraft"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    (root / "README.md").write_text(
        f"# {name}\n\nVIDCraft project `{pid}`. Portable: copy this folder to another\n"
        f"machine with VIDCraft installed; open reads `.vidcraft/project.json`.\n",
        encoding="utf-8",
    )
    manifest_brand: object = brand_kit
    if isinstance(brand_kit, dict) or (isinstance(brand_kit, str) and brand_kit.strip().startswith("{")):
        from vidcraft.app.brand_kit import normalize_brand_kit

        kit = normalize_brand_kit(brand_kit)
        if kit is not None:
            manifest_brand = kit.model_dump(mode="json")
            p.brand_kit = dict(manifest_brand)
    write_manifest(s, pid, {
        "name": name, "profile_id": profile, "media_mode": media_mode,
        "canvas": {"width": p.canvas.width, "height": p.canvas.height},
        "timebase": {"fps_num": p.timebase.fps_num, "fps_den": p.timebase.fps_den},
        "timeline": ".vidcraft/timeline.json",
        "asset_manifest": ".vidcraft/assets.json",
        "current_revision": 1, "brand_kit": manifest_brand,
        "vidcraft_version": __version__,
    })
    save_revision(s, p)
    registry.upsert(s, pid, name, media_mode, profile, 1)
    return p


def open_project(s: Settings, project_id: str) -> dict:
    """Open a portable folder and return its current editing context."""
    try:
        p = load_project(s, project_id)
    except FileNotFoundError:
        raise err("NOT_FOUND", f"Project {project_id} not found in workspace {s.data_dir}",
                  location={"project_id": project_id},
                  suggestions=[{"action": "project_list"}]) from None
    m = read_manifest(s, project_id)
    assets = get_assets_manifest(s, project_id)
    missing = [aid for aid, info in assets.items()
               if not _resolve_asset(s, project_id, info).is_file()]
    registry.upsert(s, project_id, m.get("name", project_id),
                    m.get("media_mode", "copy"), p.profile_id, p.revision)
    return {"project_id": project_id, "name": m.get("name", project_id),
            "revision": p.revision, "duration_frames": p.duration_frames(),
            "profile": p.profile_id, "canvas": p.canvas.model_dump(),
            "timebase": p.timebase.model_dump(),
            "tracks": [{"id": t.id, "type": t.type, "locked": t.locked,
                        "muted": t.muted} for t in p.tracks],
            "assets": len(assets), "missing": missing,
            "media_mode": m.get("media_mode", "copy"),
            "template_id": m.get("template_id", p.template_id),
            "template_version": m.get("template_version", p.template_version),
            "brand_kit": m.get("brand_kit", p.brand_kit)}


def list_projects(s: Settings) -> list[dict]:
    return registry.scan_workspace(s)


def list_profiles() -> list[dict]:
    return [{"id": profile,
             "canvas": {"width": int(f.get("width", 1080)),
                        "height": int(f.get("height", 1080))},
             "timebase": {"fps_num": int(f.get("fps_num", 30)),
                          "fps_den": int(f.get("fps_den", 1))}}
            for profile, f in sorted(_formats().items())]

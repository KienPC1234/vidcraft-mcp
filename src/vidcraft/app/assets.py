"""Asset ingest + manifest: copy (portable) or link (reference + hash)."""
from __future__ import annotations

import json
import shutil
import uuid
from pathlib import Path

from vidcraft.domain.errors import err
from vidcraft.media.probe import probe
from vidcraft.media.proxy import make_thumb
from vidcraft.settings import Settings, is_path_allowed
from vidcraft.storage.store import (
    assets_manifest_path,
    dot_dir,
    load_project,
    read_manifest,
    sha256_file,
    write_json,
)


def get_assets_manifest(s: Settings, project_id: str) -> dict:
    p = assets_manifest_path(s, project_id)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def save_assets_manifest(s: Settings, project_id: str, manifest: dict) -> None:
    write_json(dot_dir(s, project_id) / "assets.json", manifest)


def _resolve_asset(s: Settings, project_id: str, info: dict) -> Path:
    """Portable relative ref first, legacy absolute path as fallback."""
    rel = info.get("rel", "")
    if rel:
        return s.project_dir(project_id) / rel
    return Path(info.get("path", ""))


def asset_paths(s: Settings, project_id: str) -> dict[str, Path]:
    m = get_assets_manifest(s, project_id)
    return {aid: _resolve_asset(s, project_id, info) for aid, info in m.items()}


def ingest_local(s: Settings, project_id: str, src: Path,
                 mode: str = "copy") -> dict:
    try:
        project = load_project(s, project_id)
    except FileNotFoundError:
        raise err("NOT_FOUND", f"Project {project_id} not found", location={"project_id": project_id})
    _ = project
    manifest = read_manifest(s, project_id)
    default_mode = manifest.get("media_mode", "copy")
    if mode == "project":
        mode = default_mode
    if mode not in ("copy", "link"):
        raise err("SCHEMA", f"mode must be copy|link, got {mode}", location={"mode": mode})
    rp = src.expanduser()
    if not is_path_allowed(s, rp):
        raise err(
            "POLICY",
            f"Path outside approved roots: {src}",
            message_vi="Đường dẫn nằm ngoài thư mục cho phép (VIDCRAFT_WORKSPACE/VIDCRAFT_ALLOWED_ROOTS)",
            location={"path": str(src)},
            suggestions=[{"hint": "copy file vào workspace hoặc set VIDCRAFT_ALLOWED_ROOTS"}],
        )
    if not rp.exists():
        raise err("NOT_FOUND", f"File not found: {src}", location={"path": str(src)})
    size_mb = rp.stat().st_size / (1024 * 1024)
    if size_mb > s.max_file_mb:
        raise err("POLICY", f"File too large ({size_mb:.1f}MB > {s.max_file_mb}MB)", location={"path": str(src)})

    ext = rp.suffix.lower()
    kind = "video" if ext in (".mp4", ".mov", ".mkv", ".webm") else \
        "audio" if ext in (".mp3", ".wav", ".m4a", ".flac", ".aac") else "image"
    aid = f"{'img' if kind == 'image' else 'aud' if kind == 'audio' else 'vid'}_{uuid.uuid4().hex[:8]}{ext}"
    root = s.project_dir(project_id)
    if mode == "copy":
        dest = root / "source" / aid
        shutil.copyfile(rp, dest)
        rel = f"source/{aid}"
        record_path = str(dest)
    else:  # link: keep footage in place, store reference + hash for relink
        dest = rp.resolve()
        rel = ""
        record_path = str(dest)
    digest = sha256_file(dest)
    meta: dict = {"asset_id": aid, "path": record_path, "rel": rel, "kind": kind,
                  "sha256": digest, "origin": f"local_{mode}", "media_mode": mode,
                  "source_path": str(rp.resolve()), "size": dest.stat().st_size}
    if kind in ("video", "audio"):
        try:
            meta.update(probe(s, dest))
        except Exception as e:  # noqa: BLE001
            meta["probe_error"] = str(e)[:300]
    else:
        try:
            from PIL import Image

            with Image.open(dest) as im:
                meta.update({"width": im.width, "height": im.height, "duration": 0})
        except Exception as e:  # noqa: BLE001
            meta["probe_error"] = str(e)[:300]
    try:
        if kind != "audio":
            make_thumb(s, dest, root / "renders" / "thumbs" / f"{aid}.jpg")
    except Exception:  # noqa: BLE001, S110 — best effort
        pass
    saved = get_assets_manifest(s, project_id)
    saved[aid] = meta
    save_assets_manifest(s, project_id, saved)
    return meta

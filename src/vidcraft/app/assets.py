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


def register_font_family(s: Settings, project_id: str, asset_ids: list[str],
                         family: str) -> dict:
    """Declare the font family name for ingested font assets.

    Family naming is agent-declared (no fontTools dependency); when `fc-scan`
    exists the file's real family is read back and a mismatch is reported
    (warning, not a block — the name still stores so offline machines work).
    """
    import shutil
    import subprocess

    fam = (family or "").strip()
    if not fam or len(fam) > 64 or any(ord(c) < 32 for c in fam):
        from vidcraft.domain.errors import err as _err

        raise _err("SCHEMA", "font family must be 1..64 printable chars",
                   location={"family": family})
    manifest = get_assets_manifest(s, project_id)
    done, warnings = [], []
    for aid in asset_ids:
        info = manifest.get(aid)
        if info is None:
            from vidcraft.domain.errors import err as _err

            raise _err("NOT_FOUND", f"Asset {aid} not ingested",
                       location={"asset_id": aid})
        if info.get("kind") != "font":
            from vidcraft.domain.errors import err as _err

            raise _err("SCHEMA", f"Asset {aid} is {info.get('kind')}, not a font",
                       location={"asset_id": aid},
                       suggestions=[{"hint": "ingest a .ttf/.otf/.ttc first"}])
        p = _resolve_asset(s, project_id, info)
        if not p.exists():
            from vidcraft.domain.errors import err as _err

            raise _err("ASSET_OFFLINE", f"Font file for {aid} is offline",
                       location={"asset_id": aid})
        scanned: str | None = None  # None = no scanner available
        if shutil.which("fc-scan") is not None:
            try:
                r = subprocess.run(["fc-scan", "--format", "%{family}\\n", str(p)],
                                   capture_output=True, text=True, timeout=15, shell=False)
                scanned = ((r.stdout or "").strip().splitlines() or [""])[0].strip() if r.returncode == 0 else ""
            except Exception:  # noqa: BLE001
                scanned = ""
        info["font_family"] = fam
        if scanned is None:
            pass  # no scanner on this machine: accept, render falls back if wrong
        elif not scanned:
            warnings.append(f"FONT_UNVERIFIED: fc-scan cannot parse {aid}; "
                            f"family '{fam}' accepted unverified")
        elif scanned.lower() != fam.lower():
            warnings.append(f"FONT_NAME_MISMATCH: {aid} declares '{fam}' but the file "
                            f"reports '{scanned}'; libass matches by declared name")
        done.append(aid)
    save_assets_manifest(s, project_id, manifest)
    out: dict = {"registered": done, "family": fam}
    if warnings:
        out["warnings"] = warnings
    return out


def apply_asset_edits(s: Settings, project_id: str, asset_edits: list[dict]) -> list[str]:
    """Persist validated image.edit stacks from a committed timeline.patch.

    Called AFTER the timeline transaction validates (dry-run never reaches
    here). Each asset keeps an edit_stack_version for cache invalidation.
    """
    from vidcraft.domain.image_edits import normalize_stack, validate_image_ops

    manifest = get_assets_manifest(s, project_id)
    touched = []
    for ae in asset_edits:
        aid = ae["asset_id"]
        info = manifest.get(aid)
        if info is None:
            from vidcraft.domain.errors import err as _err

            raise _err("NOT_FOUND", f"Asset {aid} has no manifest entry "
                                    "(ingest it before image_adjust)",
                       location={"asset_id": aid})
        stack = validate_image_ops(ae["stack"])  # re-validate at commit boundary
        if ae.get("mode", "append") == "replace":
            info["edit_stack"] = stack
        else:
            info["edit_stack"] = normalize_stack(
                (info.get("edit_stack", []) or []) + stack)
        info["edit_stack_version"] = int(info.get("edit_stack_version", 0)) + 1
        touched.append(aid)
    if touched:
        save_assets_manifest(s, project_id, manifest)
    return touched


def export_edited_images(s: Settings, project_id: str, asset_ids: list[str],
                         fmt: str = "JPEG", quality: int = 85,
                         out_dir: str = "") -> dict:
    """Standalone photo export (v3.4 W4): apply each asset's edit stack with
    the Pillow executor and write NEW files. Sources are never overwritten."""
    from PIL import Image

    from vidcraft.render.image_dsp import apply_stack, export_image

    manifest = get_assets_manifest(s, project_id)
    root = s.project_dir(project_id)
    dest_dir = Path(out_dir).expanduser() if out_dir else root / "exports" / "photos"
    done, skipped = [], []
    for aid in asset_ids:
        info = manifest.get(aid)
        if info is None:
            skipped.append({"asset_id": aid, "reason": "unknown asset"})
            continue
        src = _resolve_asset(s, project_id, info)
        if not src.exists():
            skipped.append({"asset_id": aid, "reason": "offline"})
            continue
        try:
            with Image.open(src) as im:
                edited = apply_stack(im.convert("RGB"), info.get("edit_stack", []) or [])
            out = export_image(edited, dest_dir / f"{aid}.{fmt.lower().replace('jpeg', 'jpg')}",
                               fmt, quality)
            done.append({"asset_id": aid, "file": str(out)})
        except Exception as e:  # noqa: BLE001
            skipped.append({"asset_id": aid, "reason": str(e)[:200]})
    return {"exported": done, "skipped": skipped, "dir": str(dest_dir)}


def expand_import_srt(s: Settings, project_id: str, op: dict) -> tuple[list[dict], int]:
    """Expand an import_srt op into validated add_text ops (never ML-guessed).

    Path must live under approved roots. Returns (ops, skipped_cues).
    """
    from vidcraft.render.captions import cues_to_ops, parse_srt, read_srt_file

    raw = str(op.get("path", ""))
    rp = Path(raw).expanduser()
    if not is_path_allowed(s, rp) or not rp.exists():
        from vidcraft.domain.errors import err as _err

        raise _err("POLICY", f"SRT outside approved roots or missing: {raw}",
                   location={"path": raw},
                   suggestions=[{"hint": "place the SRT in the workspace first"}])
    cues, skipped = parse_srt(read_srt_file(rp))
    if not cues:
        from vidcraft.domain.errors import err as _err

        raise _err("SCHEMA", f"No valid cues in {raw} (skipped {skipped})",
                   location={"path": raw})
    project = load_project(s, project_id)
    ops = cues_to_ops(cues, op.get("track_id", "T1"), project.timebase.fps_num,
                      project.timebase.fps_den, op.get("style_id", "caption.punchy_vi"))
    return ops, skipped


def _resolve_asset(s: Settings, project_id: str, info: dict) -> Path:
    """Portable relative ref first, legacy absolute path as fallback."""
    rel = info.get("rel", "")
    if rel:
        return s.project_dir(project_id) / rel
    return Path(info.get("path", ""))


def asset_paths(s: Settings, project_id: str) -> dict[str, Path]:
    m = get_assets_manifest(s, project_id)
    return {aid: _resolve_asset(s, project_id, info) for aid, info in m.items()}


def collage_grids(s: Settings, project_id: str, asset_ids: list[str],
                  cols: int = 2, gutter: int = 16, max_w: int = 1920,
                  out_name: str = "") -> dict:
    """Photo grid: fit each image into uniform cells on a dark backdrop.
    Sources are only read; the collage is a new deliverable under renders/."""
    from PIL import Image

    manifest = get_assets_manifest(s, project_id)
    paths: list[Path] = []
    for aid in asset_ids:
        info = manifest.get(aid)
        if info is None or info.get("kind") != "image":
            continue
        p = _resolve_asset(s, project_id, info)
        if p.exists():
            paths.append(p)
    if not paths:
        from vidcraft.domain.errors import err as _err

        raise _err("NOT_FOUND", "No readable images for collage",
                   location={"project_id": project_id})
    cols = max(1, min(4, int(cols)))
    gutter = max(0, min(128, int(gutter)))
    cw = max(64, (min(max_w, 1920) - gutter * (cols + 1)) // cols)
    cells = []
    for p in paths:
        with Image.open(p) as im:
            im = im.convert("RGB")
            im.thumbnail((cw, cw * 4), Image.LANCZOS)
            cells.append(im.copy())
    ch = max(im.height for im in cells)
    rows = (len(cells) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * cw + gutter * (cols + 1),
                              rows * ch + gutter * (rows + 1)), (16, 16, 16))
    for i, im in enumerate(cells):
        r, c = divmod(i, cols)
        x = gutter + c * (cw + gutter) + (cw - im.width) // 2
        y = gutter + r * (ch + gutter) + (ch - im.height) // 2
        sheet.paste(im, (x, y))
    out = s.project_dir(project_id) / "renders" / (out_name or "collage.jpg")
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out, "JPEG", quality=90)
    return {"collage": str(out), "images": len(cells), "cols": cols}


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
    if ext in (".mp4", ".mov", ".mkv", ".webm"):
        kind = "video"
    elif ext in (".mp3", ".wav", ".m4a", ".flac", ".aac"):
        kind = "audio"
    elif ext in (".ttf", ".otf", ".ttc"):
        kind = "font"
    elif ext in (".cube",):
        kind = "lut"
    else:
        kind = "image"
    prefix = {"video": "vid", "audio": "aud", "image": "img",
              "font": "fnt", "lut": "lut"}[kind]
    aid = f"{prefix}_{uuid.uuid4().hex[:8]}{ext}"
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
    elif kind == "lut":
        # LUTs are data, never executed: validate the header, record the size.
        try:
            head = dest.read_bytes()[:4096].decode("utf-8", errors="replace")
            size = 0
            for line in head.splitlines():
                line = line.strip()
                if line.startswith("LUT_3D_SIZE"):
                    size = int(line.split()[-1])
                    break
            if size <= 0:
                raise ValueError("no LUT_3D_SIZE header")
            meta.update({"lut_size": size, "duration": 0})
        except Exception as e:  # noqa: BLE001
            raise err("SCHEMA", f"Not a valid .cube LUT: {src.name}",
                      location={"path": str(src)},
                      suggestions=[{"hint": "ingest a .cube file with a LUT_3D_SIZE header"}]) from e
    elif kind == "font":
        meta.update({"duration": 0})  # family declared via font_attach; verified there
    else:
        try:
            from PIL import Image

            with Image.open(dest) as im:
                meta.update({"width": im.width, "height": im.height, "duration": 0})
        except Exception as e:  # noqa: BLE001
            meta["probe_error"] = str(e)[:300]
    try:
        if kind not in ("audio", "font", "lut"):
            make_thumb(s, dest, root / "renders" / "thumbs" / f"{aid}.jpg")
    except Exception:  # noqa: BLE001, S110 — best effort
        pass
    if kind == "audio" or meta.get("has_audio"):
        try:
            from vidcraft.media.proxy import make_waveform

            wv = root / "renders" / "waves" / f"{aid}.png"
            if make_waveform(s, dest, wv):
                meta["waves"] = str(wv)
        except Exception:  # noqa: BLE001 — best effort
            pass
    saved = get_assets_manifest(s, project_id)
    saved[aid] = meta
    save_assets_manifest(s, project_id, saved)
    return meta

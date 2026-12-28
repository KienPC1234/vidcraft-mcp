"""Asset ingest + manifest: copy (portable) or link (reference + hash)."""
from __future__ import annotations

import json
import uuid
from pathlib import Path

from pydantic import BaseModel

from vidcraft.domain.errors import err
from vidcraft.media.glb import inspect_glb, read_glb
from vidcraft.media.probe import MediaProbeError, probe
from vidcraft.media.proxy import make_thumb
from vidcraft.providers.contracts import AcquisitionRecord, MediaType
from vidcraft.settings import Settings, is_path_allowed
from vidcraft.storage.atomic import copy_file, write_bytes, write_text
from vidcraft.storage.locks import project_lock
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
        manifest = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(manifest, dict) and all(isinstance(info, dict) for info in manifest.values()):
            return manifest
        raise ValueError("expected an object of asset records")
    except (OSError, ValueError) as exc:
        raise err("MEDIA", "Project asset manifest is unreadable",
                  location={"project_id": project_id},
                  suggestions=[{"action": "restore the asset manifest from a backup"}]) from exc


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
        if scanned is None:
            pass  # no scanner on this machine: accept, render falls back if wrong
        elif not scanned:
            warnings.append(f"FONT_UNVERIFIED: fc-scan cannot parse {aid}; "
                            f"family '{fam}' accepted unverified")
        elif scanned.lower() != fam.lower():
            warnings.append(f"FONT_NAME_MISMATCH: {aid} declares '{fam}' but the file "
                            f"reports '{scanned}'; libass matches by declared name")
        done.append(aid)
    with project_lock(s, project_id):
        current = get_assets_manifest(s, project_id)
        for aid in done:
            if aid not in current or current[aid].get("sha256") != manifest[aid].get("sha256"):
                raise err("CONFLICT", "Font asset changed during registration",
                          location={"asset_id": aid})
            current[aid]["font_family"] = fam
            current[aid]["status"] = "ready"
            current[aid]["ready"] = True
            current[aid]["font_registered"] = True
        save_assets_manifest(s, project_id, current)
    out: dict = {"registered": done, "family": fam}
    if warnings:
        out["warnings"] = warnings
    return out


def apply_asset_edits(s: Settings, project_id: str, asset_edits: list[dict], *,
                      dry_run: bool = False) -> list[str]:
    """Persist validated image.edit stacks from a committed timeline.patch.

    The same checks run for preview and commit. Only commits publish the
    manifest. Each asset keeps an edit_stack_version for cache invalidation.
    """
    from vidcraft.domain.image_edits import normalize_stack, validate_image_ops

    if not asset_edits:
        return []
    manifest = get_assets_manifest(s, project_id)
    touched = []
    for ae in asset_edits:
        aid = ae["asset_id"]
        info = manifest.get(aid)
        if info is None:
            raise err("NOT_FOUND", f"Asset {aid} has no manifest entry "
                                    "(ingest it before image_adjust)",
                       location={"asset_id": aid},
                       suggestions=[{"action": "asset_inspect"}])
        if info.get("kind") != "image":
            raise err("SCHEMA", "image_adjust requires an image asset",
                      location={"asset_id": aid})
        stack = validate_image_ops(ae["stack"])  # re-validate at commit boundary
        if ae.get("mode", "append") == "replace":
            info["edit_stack"] = stack
        else:
            info["edit_stack"] = normalize_stack(
                (info.get("edit_stack", []) or []) + stack)
        info["edit_stack_version"] = int(info.get("edit_stack_version", 0)) + 1
        touched.append(aid)
    if touched and not dry_run:
        save_assets_manifest(s, project_id, manifest)
    return touched


def _sanitize_deliverable_name(raw: str, default: str, kind: str) -> str:
    """Basename-only output file name for renders/photos (Wave 1 B2).

    Rejects path separators, ``..``, absolute paths, and empty stems with
    POLICY (a ``../../x.jpg`` out_name must never escape ``renders/``),
    and forces a safe image suffix since both callers always encode JPEG/PNG.
    """
    name = (raw or "").strip() or default
    p = Path(name)
    if p.is_absolute() or "/" in name or "\\" in name or ".." in p.parts:
        raise err("POLICY", f"Output name escapes renders/: {raw!r}",
                   location={"out_name": raw},
                   suggestions=[{"hint": "pass a plain file name like 'collage.jpg'"}])
    stem = p.stem.strip()
    if not stem or stem in (".", "..") or len(name) > 128:
        raise err("SCHEMA", f"Invalid output name: {raw!r}",
                   location={"out_name": raw})
    suffix = p.suffix.lower()
    if suffix not in (".jpg", ".jpeg", ".png"):
        suffix = ".jpg"
    return f"{stem}{suffix}"


def _resolve_out_dir(s: Settings, project_id: str, out_dir: str) -> Path:
    """Gate an explicit export directory (Wave 1 B2): resolve once, then
    require containment in the approved roots. Defaults to the project."""
    root = s.project_dir(project_id)
    if not out_dir:
        return root / "exports" / "photos"
    try:
        dest = Path(out_dir).expanduser().resolve()
    except Exception:  # noqa: BLE001
        raise err("POLICY", f"Export dir is not a valid path: {out_dir!r}",
                   location={"out_dir": out_dir})
    if not is_path_allowed(s, dest):
        raise err("POLICY", f"Export dir outside approved roots: {out_dir}",
                   location={"out_dir": out_dir},
                   suggestions=[{"hint": "export inside the workspace or set VIDCRAFT_ALLOWED_ROOTS"}])
    return dest


_EXPORT_FORMATS = {"JPEG": "jpg", "JPG": "jpg", "PNG": "png", "WEBP": "webp"}


def export_edited_images(s: Settings, project_id: str, asset_ids: list[str],
                         fmt: str = "JPEG", quality: int = 85,
                         out_dir: str = "") -> dict:
    """Standalone photo export (v3.4 W4): apply each asset's edit stack with
    the Pillow executor and write NEW files. Sources are never overwritten."""
    from PIL import Image

    from vidcraft.render.image_dsp import apply_stack, export_image

    manifest = get_assets_manifest(s, project_id)
    fmt_key = (fmt or "").strip().upper()
    if fmt_key not in _EXPORT_FORMATS:
        raise err("SCHEMA", f"Unsupported photo format: {fmt!r} (jpeg|png|webp)",
                   location={"format": fmt})
    dest_dir = _resolve_out_dir(s, project_id, out_dir)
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
            out = export_image(edited, dest_dir / f"{aid}.{_EXPORT_FORMATS[fmt_key]}",
                               fmt_key, quality)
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
                      project.timebase.fps_den, op.get("style_id", "caption.punchy_vi"),
                      lang=op.get("lang", "en"))
    return ops, skipped


def _resolve_asset(s: Settings, project_id: str, info: dict) -> Path:
    """Portable relative ref first, legacy absolute path as fallback.

    The manifest is integrity-checked here, never trusted blindly: a
    hand-edited ``rel`` containing ``..``, an absolute path, or anything
    resolving outside the project directory raises POLICY instead of
    silently escaping the workspace (Wave 1 B3). The legacy absolute
    ``path`` fallback (link mode) is returned as-is so legit in-roots
    footage keeps working after a portable move; missing files simply
    report as offline via ``.exists()`` checks at call sites.
    """
    rel = info.get("rel", "")
    if rel:
        raw = str(rel)
        p = Path(raw)
        if p.is_absolute() or ".." in p.parts:
            raise err("POLICY", f"Asset manifest rel escapes project: {raw!r}",
                       location={"rel": raw},
                       suggestions=[{"hint": "re-ingest the asset; rel must be source/<id>"}])
        try:
            root = s.project_dir(project_id).resolve()
            full = (s.project_dir(project_id) / p).resolve()
        except Exception:  # noqa: BLE001 — NUL bytes, bad encodings, etc.
            raise err("POLICY", f"Asset manifest rel is not a valid path: {raw!r}",
                       location={"rel": raw})
        if full != root and root not in full.parents:
            raise err("POLICY", f"Asset manifest rel escapes project: {raw!r}",
                       location={"rel": raw},
                       suggestions=[{"hint": "re-ingest the asset; rel must be source/<id>"}])
        return full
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
    cells: list[Image.Image] = []
    for p in paths:
        with Image.open(p) as _fh:
            im = _fh.convert("RGB")
            im.thumbnail((cw, cw * 4), Image.Resampling.LANCZOS)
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
    out = s.project_dir(project_id) / "renders" / _sanitize_deliverable_name(
        out_name, "collage.jpg", "collage")
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out, "JPEG", quality=90)
    return {"collage": str(out), "images": len(cells), "cols": cols}


class VerifiedProviderImport(BaseModel):
    """Verified download handed off by the provider service under the project lock."""

    media_type: MediaType
    record: AcquisitionRecord
    metadata: dict
    license_notice: str | None = None


_VIDEO_EXTS = frozenset({".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"})
_AUDIO_EXTS = frozenset({".mp3", ".wav", ".m4a", ".flac", ".aac", ".ogg", ".opus"})
_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"})
_FONT_EXTS = frozenset({".ttf", ".otf", ".ttc"})
_LUT_EXTS = frozenset({".cube"})
_MODEL_EXTS = frozenset({".glb"})


def _classify_extension(ext: str, src: Path) -> str:
    if ext in _VIDEO_EXTS:
        return "video"
    if ext in _AUDIO_EXTS:
        return "audio"
    if ext in _IMAGE_EXTS:
        return "image"
    if ext in _FONT_EXTS:
        return "font"
    if ext in _LUT_EXTS:
        return "lut"
    if ext in _MODEL_EXTS:
        return "model_3d"
    if ext == ".gltf":
        raise err(
            "UNSUPPORTED",
            "Ingest requires a self-contained .glb for 3D models",
            location={"path": str(src)},
            recoverable=True,
            suggestions=[{"action": "convert the asset to binary .glb and retry"}],
        )
    raise err(
        "UNSUPPORTED",
        f"Unsupported file extension {ext or '(none)'} for asset ingest",
        location={"path": str(src)},
        details={
            "extension": ext,
            "supported_extensions": sorted(
                _VIDEO_EXTS | _AUDIO_EXTS | _IMAGE_EXTS | _FONT_EXTS | _LUT_EXTS | _MODEL_EXTS
            ),
        },
        recoverable=True,
        suggestions=[{"action": "ingest a supported video, audio, image, font, .cube LUT, or .glb file"}],
    )


def _validate_av_probe(s: Settings, src_path: Path, kind: str) -> dict:
    info = probe(s, src_path)
    if kind == "video":
        if not info.get("has_video") or int(info.get("width") or 0) <= 0 or int(info.get("height") or 0) <= 0:
            raise MediaProbeError(
                "NO_MEDIA_STREAMS",
                f"Video file contains no valid video stream: {src_path.name}",
                capability={"ffprobe_available": True},
            )
        if not str(info.get("vcodec") or "").strip():
            raise MediaProbeError(
                "UNSUPPORTED_CODEC",
                f"Video stream has an unrecognized or unsupported codec: {src_path.name}",
                capability={"ffprobe_available": True},
            )
    elif kind == "audio":
        if not info.get("has_audio"):
            raise MediaProbeError(
                "NO_MEDIA_STREAMS",
                f"Audio file contains no valid audio stream: {src_path.name}",
                capability={"ffprobe_available": True},
            )
        if not str(info.get("acodec") or "").strip():
            raise MediaProbeError(
                "UNSUPPORTED_CODEC",
                f"Audio stream has an unrecognized or unsupported codec: {src_path.name}",
                capability={"ffprobe_available": True},
            )
    return info


def _validate_lut_file(src_path: Path, src: Path) -> int:
    try:
        head = src_path.read_bytes()[:4096].decode("utf-8", errors="replace")
        size = 0
        for line in head.splitlines():
            stripped = line.strip()
            if stripped.startswith("LUT_3D_SIZE"):
                size = int(stripped.split()[-1])
                break
        if size <= 0:
            raise ValueError("no LUT_3D_SIZE header")
        return size
    except Exception as e:  # noqa: BLE001
        raise err(
            "SCHEMA",
            f"Not a valid .cube LUT: {src.name}",
            location={"path": str(src)},
            recoverable=True,
            suggestions=[{"action": "ingest a .cube file with a valid LUT_3D_SIZE header"}],
        ) from e


def _probe_failure_error(
    src: Path,
    kind: str,
    code: str,
    message: str,
    capability: dict,
) -> Exception:
    if code == "FFPROBE_MISSING":
        suggestion = [{"action": "install FFmpeg and ffprobe, then verify with vidcraft doctor"}]
    elif code == "PROBE_TIMEOUT":
        suggestion = [{"action": "verify the file is not truncated or stalled on slow storage and retry"}]
    else:
        suggestion = [{"action": f"re-encode or repair the {kind} file before ingesting"}]
    return err(
        "MEDIA",
        message,
        location={"path": str(src)},
        details={"probe_error_code": code, "kind": kind, **capability},
        recoverable=True,
        suggestions=suggestion,
    )


def _artifact_stat_fields(path: Path) -> dict:
    """Stat identity recorded at ingest so preview can trust manifest metadata
    only while the live file still matches (mtime+ctime+size+dev+ino)."""
    st = path.stat()
    return {
        "file_mtime_ns": int(st.st_mtime_ns),
        "file_ctime_ns": int(st.st_ctime_ns),
        "file_dev": int(getattr(st, "st_dev", 0)),
        "file_ino": int(getattr(st, "st_ino", 0)),
    }


def _ingest_image_sequence(
    s: Settings,
    project_id: str,
    directory: Path,
    *,
    sequence_fps: str,
    sequence_start_frame: int | None,
    is_cancelled=None,
) -> dict:
    """Validate a numbered image sequence and ingest a lossless `.mov` copy."""
    from vidcraft.media.sequence import encode_image_sequence, scan_image_sequence

    if sequence_start_frame is None:
        raise err("SCHEMA", "Image sequence ingest needs an explicit start_frame",
                  location={"start_frame": sequence_start_frame},
                  suggestions=[{"hint": "pass the first frame number, e.g. start_frame=1"}])
    info = scan_image_sequence(s, directory, fps=sequence_fps,
                               start_frame=sequence_start_frame,
                               is_cancelled=is_cancelled)
    size_cap = int(s.max_file_mb) * 1024 * 1024
    if int(info.get("total_bytes") or 0) > size_cap:
        raise err(
            "POLICY",
            f"Image sequence input too large ({int(info['total_bytes']) / (1024 * 1024):.1f}MB > "
            f"{s.max_file_mb}MB; raise VIDCRAFT_MAX_FILE_MB for long sequences)",
            location={"path": str(directory)},
            details={"total_bytes": int(info["total_bytes"]),
                     "limit_bytes": size_cap, "frame_count": info["frame_count"]},
        )
    root = s.project_dir(project_id)
    aid = f"vid_{uuid.uuid4().hex[:8]}.mov"
    dest = root / "source" / aid
    thumb = root / "renders" / "thumbs" / f"{aid}.jpg"
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        encode_image_sequence(s, info, dest, is_cancelled=is_cancelled)
        encoded_bytes = dest.stat().st_size
        if encoded_bytes > size_cap:
            raise err(
                "POLICY",
                f"Encoded image sequence too large ({encoded_bytes / (1024 * 1024):.1f}MB > "
                f"{s.max_file_mb}MB; raise VIDCRAFT_MAX_FILE_MB for long sequences)",
                location={"path": str(directory)},
                details={"encoded_bytes": encoded_bytes, "limit_bytes": size_cap,
                         "frame_count": info["frame_count"]},
            )
        try:
            probed = _validate_av_probe(s, dest, "video")
        except MediaProbeError as exc:
            raise _probe_failure_error(dest, "video", exc.code, str(exc)[:300],
                                       exc.capability) from exc
        if (int(probed.get("width") or 0), int(probed.get("height") or 0)) != (
                int(info["width"]), int(info["height"])):
            raise err("MEDIA", "Encoded sequence dimensions do not match the source frames",
                      location={"path": str(directory)})
        if int(probed.get("nb_frames_int") or 0) not in (0, int(info["frame_count"])):
            raise err("MEDIA", "Encoded sequence frame count does not match the source frames",
                      location={"path": str(directory)},
                      details={"expected": info["frame_count"],
                               "encoded": probed.get("nb_frames_int")})
        digest = sha256_file(dest)
        meta: dict = {
            "asset_id": aid, "path": str(dest), "rel": f"source/{aid}",
            "kind": "video", "sha256": digest, "origin": "local_sequence",
            "media_mode": "copy", "source_path": str(directory),
            "size": dest.stat().st_size,
            **_artifact_stat_fields(dest),
            "status": "ready", "ready": True,
            **probed,
            "source_sequence": {
                k: info[k] for k in (
                    "directory", "prefix", "extension", "padding", "pattern",
                    "start_frame", "end_frame", "frame_count", "fps_num",
                    "fps_den", "width", "height", "has_alpha", "mixed_alpha",
                    "modes", "total_bytes")
            },
        }
        try:
            make_thumb(s, dest, thumb)
        except Exception:  # noqa: BLE001, S110 — best effort
            pass
        with project_lock(s, project_id):
            _record_asset(s, project_id, aid, meta)
        return meta
    except BaseException:
        dest.unlink(missing_ok=True)
        thumb.unlink(missing_ok=True)
        raise


def ingest_local(s: Settings, project_id: str, src: Path,
                 mode: str = "copy", *,
                 verified: VerifiedProviderImport | None = None,
                 strict_probe: bool = False,
                 sequence_fps: str = "",
                 sequence_start_frame: int | None = None,
                 is_cancelled=None) -> dict:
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
    rp = Path(src).expanduser()
    try:
        # Resolve ONCE up front (symlinks included) so the POLICY check and
        # the copy below operate on the same target: a pre-existing symlink
        # pointing outside the roots is rejected instead of trusted (B7).
        # A true swap between check and copy remains best-effort — callers
        # needing atomicity should copy with O_NOFOLLOW/O_TMPFILE themselves.
        rp = rp.resolve()
    except Exception:  # noqa: BLE001 — NUL bytes, bad encodings, etc.
        raise err("POLICY", f"Path is not valid: {src}",
                  location={"path": str(src)})
    if not is_path_allowed(s, rp):
        raise err(
            "POLICY",
            f"Path outside approved roots: {src}",
            message_vi="Đường dẫn nằm ngoài thư mục cho phép (VIDCRAFT_WORKSPACE/VIDCRAFT_ALLOWED_ROOTS)",
            location={"path": str(src)},
            suggestions=[{"hint": "copy file vào workspace hoặc set VIDCRAFT_ALLOWED_ROOTS"}],
        )
    if rp.is_dir():
        if verified is not None:
            raise err("MEDIA", "Verified provider imports must be files")
        return _ingest_image_sequence(
            s, project_id, rp, sequence_fps=sequence_fps,
            sequence_start_frame=sequence_start_frame,
            is_cancelled=is_cancelled)
    if not rp.is_file():
        raise err("NOT_FOUND", f"File not found: {src}", location={"path": str(src)})
    if sequence_fps or sequence_start_frame is not None:
        raise err("SCHEMA", "fps/start_frame apply only to image-sequence directories",
                  location={"path": str(src)})
    file_size = rp.stat().st_size
    if file_size <= 0:
        raise err(
            "MEDIA",
            f"File is empty (0 bytes): {rp.name}",
            location={"path": str(src)},
            details={"size_bytes": 0},
            recoverable=True,
            suggestions=[{"action": "provide a non-empty media file"}],
        )
    size_mb = file_size / (1024 * 1024)
    if size_mb > s.max_file_mb:
        raise err("POLICY", f"File too large ({size_mb:.1f}MB > {s.max_file_mb}MB)", location={"path": str(src)})

    ext = rp.suffix.lower()
    kind = _classify_extension(ext, rp)
    if verified is not None and (kind != verified.media_type or mode != "copy"):
        raise err("MEDIA", "Verified download type does not match its file extension")

    # Validate before copying bytes into source/ so failed ingests leave no junk copies.
    model_meta = {}
    model_payload = None
    probed_info: dict = {}
    probe_error: str = ""
    probe_error_code: str = ""
    probe_capability: dict = {}
    asset_status = "ready"
    asset_ready = True

    if kind == "model_3d" and verified is None:
        model_payload = read_glb(rp)
        model_meta = inspect_glb(model_payload).model_dump()
    elif kind == "lut":
        probed_info = {"lut_size": _validate_lut_file(rp, rp), "duration": 0}
    elif kind == "font":
        probed_info = {"duration": 0}
        asset_status = "registered"
        asset_ready = True
    elif kind in ("video", "audio") and verified is None:
        try:
            probed_info = _validate_av_probe(s, rp, kind)
        except MediaProbeError as exc:
            probe_error = str(exc)[:300]
            probe_error_code = exc.code
            probe_capability = exc.capability
        except Exception as exc:  # noqa: BLE001
            probe_error = str(exc)[:300]
            probe_error_code = "MEDIA_UNREADABLE"
            probe_capability = {}
        if probe_error:
            reject_on_probe = strict_probe or (
                mode == "copy" and probe_error_code not in ("FFPROBE_MISSING", "PROBE_TIMEOUT")
            )
            if reject_on_probe:
                raise _probe_failure_error(rp, kind, probe_error_code, probe_error, probe_capability)
            asset_status = "unverified"
            asset_ready = False
    elif kind == "image" and verified is None:
        try:
            from PIL import Image

            with Image.open(rp) as im:
                im.load()
                if im.width <= 0 or im.height <= 0:
                    raise ValueError("image has zero dimensions")
                has_alpha = im.mode in ("RGBA", "LA", "PA") or (
                    im.mode == "P" and "transparency" in im.info)
                probed_info = {
                    "width": im.width, "height": im.height, "duration": 0,
                    "image_format": str(im.format or ""), "image_mode": im.mode,
                    "pix_fmt": im.mode, "has_alpha": has_alpha, "alpha": has_alpha,
                }
        except Exception as exc:  # noqa: BLE001
            probe_error = str(exc)[:300]
            probe_error_code = "IMAGE_UNREADABLE"
            if strict_probe or mode == "copy":
                raise _probe_failure_error(rp, kind, probe_error_code, f"Image decode failed: {probe_error}", {}) from exc
            asset_status = "unverified"
            asset_ready = False

    prefix = {"video": "vid", "audio": "aud", "image": "img",
              "font": "fnt", "lut": "lut", "model_3d": "model"}[kind]
    aid = f"{prefix}_{uuid.uuid4().hex[:8]}{ext}"
    root = s.project_dir(project_id)
    if mode == "copy":
        dest = root / "source" / aid
        if model_payload is None:
            copy_file(rp, dest)
        else:
            write_bytes(dest, model_payload)
        rel = f"source/{aid}"
        record_path = str(dest)
    else:  # link: keep footage in place, store reference + hash for relink
        dest = rp.resolve()
        rel = ""
        record_path = str(dest)
    digest = sha256_file(dest)
    if model_payload is not None and mode == "link":
        from hashlib import sha256

        if digest != sha256(model_payload).hexdigest():
            raise err("CONFLICT", "GLB changed while ingesting it")
    if verified is not None and digest != verified.record.sha256:
        dest.unlink(missing_ok=True)
        raise err("MEDIA", "Ingest hash does not match the verified download")
    meta: dict = {
        "asset_id": aid, "path": record_path, "rel": rel, "kind": kind,
        "sha256": digest, "origin": f"local_{mode}", "media_mode": mode,
        "source_path": str(rp.resolve()), "size": dest.stat().st_size,
        **_artifact_stat_fields(dest),
        "status": asset_status, "ready": asset_ready,
    }
    if verified is not None:
        meta.update(verified.metadata)
        meta["origin"] = "provider"
        meta["status"] = "ready"
        meta["ready"] = True
        record = verified.record.model_copy(update={"asset_id": aid}, deep=True)
        if verified.license_notice:
            relative = Path("licenses") / f"{aid}.OFL.txt"
            write_text(root / relative, verified.license_notice)
            record.source_metadata["license_file"] = relative.as_posix()
        meta["provenance"] = record.model_dump()
    elif kind == "model_3d":
        meta.update(model_meta)
    elif probed_info:
        meta.update(probed_info)
    if probe_error:
        meta["probe_error"] = probe_error
        meta["probe_error_code"] = probe_error_code
        if probe_capability:
            meta["capability"] = probe_capability
    try:
        if asset_ready and kind not in ("audio", "font", "lut", "model_3d"):
            make_thumb(s, dest, root / "renders" / "thumbs" / f"{aid}.jpg")
    except Exception:  # noqa: BLE001, S110 — best effort
        pass
    if asset_ready and (kind == "audio" or meta.get("has_audio")):
        try:
            from vidcraft.media.proxy import make_waveform

            wv = root / "renders" / "waves" / f"{aid}.png"
            if make_waveform(s, dest, wv):
                meta["waves"] = str(wv)
        except Exception:  # noqa: BLE001 — best effort
            pass
    if verified is None:
        with project_lock(s, project_id):
            _record_asset(s, project_id, aid, meta)
    else:
        # The provider holds the same lock across its quota and ingest update.
        _record_asset(s, project_id, aid, meta)
    return meta


def _record_asset(s: Settings, project_id: str, asset_id: str, meta: dict) -> None:
    manifest = get_assets_manifest(s, project_id)
    manifest[asset_id] = meta
    save_assets_manifest(s, project_id, manifest)

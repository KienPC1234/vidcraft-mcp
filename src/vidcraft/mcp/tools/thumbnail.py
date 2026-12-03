"""First-class HTML/Pillow thumbnail workflow (MCP surface).

One tool, four actions (mirrors the ``codevideo`` tool shape):
``compile`` dry-runs validation, ``render`` captures the offline Pillow
still, ``preview`` captures the Chromium HTML/TSX composition, and
``package`` renders parameterized variants plus an editable manifest.
Compositions persist under ``<project>/thumbnails/<composition_id>/`` so
the project package stays portable and the source stays editable.

Error contract: helpers raise typed ``DomainError``; every public impl
returns the canonical ``ok``/``fail`` envelope only, so the MCP surface
never leaks a raw-shaped dict.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
from pathlib import Path
from typing import Any

from vidcraft.domain.errors import err

from .common import fail, ok

_COMPOSITION_RE = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
_FORMATS = ("PNG", "JPEG", "WEBP")
_MAX_VARIANTS = 8


def _check_shape(inp) -> None:
    """Shared input-shape gate (raises SCHEMA)."""
    if not _COMPOSITION_RE.fullmatch(inp.composition_id or ""):
        raise err("SCHEMA",
                  f"composition_id {inp.composition_id!r} must match "
                  "[A-Za-z0-9_-]{1,64}",
                  location={"composition_id": inp.composition_id},
                  suggestions=[{"hint": "use e.g. cover, hero-sale-1"}])
    if inp.action not in ("compile", "render", "preview", "package"):
        raise err("SCHEMA", f"unknown action {inp.action!r}",
                  location={"action": inp.action},
                  suggestions=[{"hint": "compile|render|preview|package"}])
    if not (16 <= inp.width <= 4096 and 16 <= inp.height <= 4096):
        raise err("SCHEMA",
                  f"canvas {inp.width}x{inp.height} out of 16..4096",
                  location={"width": inp.width, "height": inp.height},
                  suggestions=[{"hint": "1280x720 for YouTube"}])
    if inp.output_format not in _FORMATS:
        raise err("SCHEMA",
                  f"output_format {inp.output_format!r} must be "
                  "PNG|JPEG|WEBP",
                  location={"output_format": inp.output_format})
    if not 1 <= inp.quality <= 100:
        raise err("SCHEMA", "quality must be 1..100",
                  location={"quality": inp.quality})
    if inp.source_kind not in ("", "html", "tsx"):
        raise err("SCHEMA",
                  f"source_kind {inp.source_kind!r} must be html|tsx",
                  location={"source_kind": inp.source_kind})
    if inp.frame < 0 or not 1 <= inp.device_scale <= 3:
        raise err("SCHEMA", "frame must be >= 0, device_scale 1..3",
                  location={"frame": inp.frame,
                            "device_scale": inp.device_scale})


def _context(settings, project_id: str):
    """Load project + assets (verifies the project exists)."""
    from vidcraft.app.service import asset_paths
    from vidcraft.storage.store import load_project

    project = load_project(settings, project_id)
    return project, asset_paths(settings, project_id)


def _thumb_dir(settings, project_id: str, composition_id: str) -> Path:
    out = (settings.project_dir(project_id) / "thumbnails" / composition_id)
    out.mkdir(parents=True, exist_ok=True)
    return out


def _bind_footage_frame(settings, assets: dict, asset_id: str,
                        t_sec: float):
    """Extract one footage frame as a PIL image (BGR -> RGB); raises typed."""
    from PIL import Image

    from vidcraft.render import frames as _frames

    if not asset_id or asset_id not in assets:
        raise err("NOT_FOUND",
                  f"footage asset {asset_id!r} is not in this project",
                  location={"footage_asset_id": asset_id},
                  suggestions=[{"action": "asset_ingest"}])
    try:
        grabs = _frames.grab_frames(Path(assets[asset_id]),
                                    [max(float(t_sec), 0.0)])
    except Exception as exc:  # noqa: BLE001 - input boundary, typed below.
        raise err("MEDIA", f"footage frame unreadable: {exc}"[:300],
                  location={"footage_asset_id": asset_id}) from None
    if not grabs:
        raise err("MEDIA",
                  "no decodable frame at "
                  f"{max(float(t_sec), 0.0):.3f}s",
                  location={"footage_asset_id": asset_id,
                            "footage_time_sec": t_sec},
                  suggestions=[{"hint": "pick a timestamp inside the asset "
                                        "duration"}])
    return Image.fromarray(grabs[0][:, :, ::-1])


def _check_font_stack(spec) -> None:
    """Reject host-path font faces at the MCP boundary; ensure a covering face.

    Family names are resolved inside the configured font dirs; an agent
    must not be able to point the renderer at arbitrary host files
    (``ThumbnailSpec`` used to be test-only). When none of the authored
    faces resolve on this host (e.g. Windows CI without DejaVu), append
    platform-standard families so Vietnamese headlines do not silently
    fall back to a bitmap face; the renderer still warns if all miss.
    """
    from vidcraft.render.design_tokens import resolve_font

    fallbacks = ["Arial", "Liberation Sans", "Segoe UI", "Noto Sans"]
    for layer in spec.layers:
        style = getattr(layer, "style", None)
        if style is None:
            continue
        for face in style.font_stack:
            text = str(face).strip()
            if not text:
                continue
            if (Path(text).suffix.lower() in (".ttf", ".otf", ".ttc")
                    or "/" in text or "\\" in text or text.startswith("~")
                    or ".." in text):
                raise err("POLICY",
                          f"font face {text!r} looks like a file path; use a "
                          "family name (fonts come from the configured dirs "
                          "or project font assets)",
                          location={"font_stack": text},
                          suggestions=[{"action": "font_attach",
                                        "hint": "attach project fonts first"}])
        stack = [str(f) for f in style.font_stack]
        if not any(resolve_font(face) is not None for face in stack):
            merged = stack + [f for f in fallbacks if f not in stack]
            style.font_stack = merged[:8]


def _pillow_spec(inp) -> Any:
    """Validate the Pillow spec dict (raises SCHEMA/POLICY)."""
    from vidcraft.render import thumbnail as _th

    if not inp.spec:
        raise err("SCHEMA", "render needs a spec dict (ThumbnailSpec)",
                  location={"spec": inp.spec})
    try:
        spec = _th.ThumbnailSpec.model_validate(inp.spec)
    except Exception as exc:  # noqa: BLE001 - pydantic ValidationError.
        raise err("SCHEMA", f"invalid ThumbnailSpec: {exc}"[:500],
                  location={"spec": "ThumbnailSpec"},
                  suggestions=[{"action": "thumbnail",
                                "hint": "compile first"}]) from None
    _check_font_stack(spec)
    canvas = spec.canvas
    if (int(canvas.width), int(canvas.height)) != (inp.width, inp.height):
        # The tool-level width/height is authoritative for both engines
        # (contract: "Output shape (both paths)"); the spec canvas is a
        # default the caller may omit when passing explicit dims.
        spec.canvas = canvas.model_copy(update={
            "width": int(inp.width), "height": int(inp.height)})
    return spec


def _apply_headline(spec, headline: str) -> None:
    """Variant override: replace the first text layer (or append one)."""
    from vidcraft.render import thumbnail as _th

    if not (headline or "").strip():
        return
    for layer in spec.layers:
        if getattr(layer, "kind", "") == "text":
            layer.text = headline
            return
    spec.layers.append(_th.TextLayer(text=headline))


def _footage_frames(inp, settings, assets) -> dict[str, Any]:
    """Pillow frames map for a footage background (raises typed)."""
    from vidcraft.render import thumbnail as _th

    spec = _pillow_spec(inp)
    frames: dict[str, Any] = {}
    if isinstance(spec.background, _th.FootageBackground):
        if not inp.footage_asset_id:
            raise err("SCHEMA", "footage backgrounds need footage_asset_id",
                      location={"footage_asset_id": ""})
        frames[spec.background.frame_id] = _bind_footage_frame(
            settings, assets, inp.footage_asset_id, inp.footage_time_sec)
    return frames


def thumbnail_dispatch(settings, inp) -> dict:
    """Action dispatcher (keeps branching out of the MCP handler)."""
    action = inp.action or "compile"
    if action == "render":
        return thumbnail_render_impl(settings, inp)
    if action == "preview":
        return thumbnail_preview_impl(settings, inp)
    if action == "package":
        return thumbnail_package_impl(settings, inp)
    return thumbnail_compile_impl(settings, inp)


def thumbnail_compile_impl(settings, inp) -> dict:
    from vidcraft.render import thumbnail as _th

    try:
        _check_shape(inp)
        project, assets = _context(settings, inp.project_id)
        if inp.spec:
            spec = _pillow_spec(inp)
            frames = _footage_frames(inp, settings, assets)
            result = _th.render_thumbnail(spec, frames or None)
            return ok({"rendered": False, "engine": "pillow",
                       "width": result.width, "height": result.height,
                       "warnings": result.warnings,
                       "font_faces": result.font_faces},
                      project.revision,
                      next_actions=["thumbnail", "qa_inspect"])
        if inp.source_kind in ("html", "tsx"):
            from vidcraft.codevideo import runtime as _runtime
            from vidcraft.render import browser_thumbnail as _bt

            _bt.BrowserThumbnailSource(
                kind=inp.source_kind, document=inp.document,
                css=inp.css, use_tailwind=inp.use_tailwind)
            report = _runtime.probe_render()
            return ok({"rendered": False, "engine": "browser",
                       "configured": bool(report.get("configured")),
                       "reason": str(report.get("reason", ""))},
                      project.revision,
                      next_actions=["thumbnail"])
        raise err("SCHEMA", "compile needs a spec dict or "
                            "source_kind html|tsx",
                  location={"spec": bool(inp.spec),
                            "source_kind": inp.source_kind})
    except Exception as e:  # noqa: BLE001
        return fail(e)


def thumbnail_render_impl(settings, inp) -> dict:
    from vidcraft.render import thumbnail as _th

    try:
        _check_shape(inp)
        project, assets = _context(settings, inp.project_id)
        spec = _pillow_spec(inp)
        _apply_headline(spec, inp.headline)
        frames = _footage_frames(inp, settings, assets)
        result = _th.render_thumbnail(spec, frames or None)
        out_dir = _thumb_dir(settings, inp.project_id, inp.composition_id)
        dest = out_dir / f"render.{inp.output_format.lower()}"
        _th.export_thumbnail(result, dest, fmt=inp.output_format,
                             quality=inp.quality)
        spec_path = out_dir / "spec.json"
        spec_path.write_text(spec.model_dump_json(indent=2),
                             encoding="utf-8")
        digest = hashlib.sha256(
            spec.model_dump_json().encode("utf-8")).hexdigest()
        return ok({"file": str(dest), "spec": str(spec_path),
                   "width": result.width, "height": result.height,
                   "format": inp.output_format,
                   "warnings": result.warnings,
                   "font_faces": result.font_faces,
                   "spec_sha256": digest},
                  project.revision,
                  warnings=result.warnings,
                  next_actions=["thumbnail", "qa_inspect"])
    except Exception as e:  # noqa: BLE001
        return fail(e)


def thumbnail_preview_impl(settings, inp) -> dict:
    from vidcraft.render import browser_thumbnail as _bt

    try:
        _check_shape(inp)
        project, assets = _context(settings, inp.project_id)
        if inp.source_kind not in ("html", "tsx") or not inp.document:
            raise err("SCHEMA", "preview needs source_kind html|tsx "
                                "and a document",
                      location={"source_kind": inp.source_kind})
        footage_png: bytes | None = None
        footage_sha: str | None = None
        if inp.footage_asset_id:
            img = _bind_footage_frame(settings, assets,
                                      inp.footage_asset_id,
                                      inp.footage_time_sec)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            footage_png = buf.getvalue()
            footage_sha = hashlib.sha256(footage_png).hexdigest()
        spec = _bt.BrowserThumbnailSpec(
            source=_bt.BrowserThumbnailSource(
                kind=inp.source_kind, document=inp.document,
                css=inp.css, use_tailwind=inp.use_tailwind),
            width=inp.width, height=inp.height, frame=inp.frame,
            props=dict(inp.props or {}), footage_png=footage_png,
            output_format=inp.output_format, quality=inp.quality,
            device_scale=inp.device_scale)
        result = _bt.render_browser_thumbnail(spec)
        out_dir = _thumb_dir(settings, inp.project_id, inp.composition_id)
        dest = out_dir / f"preview.{inp.output_format.lower()}"
        dest.write_bytes(result.image)
        staged = out_dir / "staged.html"
        staged.write_text(result.staged_entry, encoding="utf-8")
        doc_name = ("document.html" if inp.source_kind == "html"
                    else "app.tsx")
        (out_dir / doc_name).write_text(inp.document, encoding="utf-8")
        if inp.css:
            (out_dir / "author.css").write_text(inp.css, encoding="utf-8")
        return ok({"file": str(dest), "staged_entry": str(staged),
                   "source": str(out_dir / doc_name),
                   "width": result.width, "height": result.height,
                   "format": result.output_format,
                   "renderer_version": result.renderer_version,
                   "source_sha256": result.source_sha256,
                   "footage_sha256": footage_sha},
                  project.revision,
                  next_actions=["thumbnail", "qa_inspect"])
    except Exception as e:  # noqa: BLE001
        return fail(e)


def _variant_names(variants: list[dict]) -> list[dict]:
    """Validate package variants (raises SCHEMA)."""
    seen: set[str] = set()
    clean: list[dict] = []
    for raw in variants:
        if not isinstance(raw, dict):
            raise err("SCHEMA", "variants must be objects",
                      location={"variants": variants})
        name = str(raw.get("name", ""))
        if not _COMPOSITION_RE.fullmatch(name):
            raise err("SCHEMA",
                      f"variant name {name!r} must match [A-Za-z0-9_-]{1,64}",
                      location={"variant": raw})
        if name in seen:
            raise err("SCHEMA", f"duplicate variant {name!r}",
                      location={"variant": name})
        seen.add(name)
        clean.append({"name": name, "headline": str(raw.get("headline", "")),
                      "props": dict(raw.get("props", {}) or {})})
    return clean


def thumbnail_package_impl(settings, inp) -> dict:
    from vidcraft.render import browser_thumbnail as _bt
    from vidcraft.render import thumbnail as _th

    try:
        _check_shape(inp)
        project, assets = _context(settings, inp.project_id)
        if not inp.variants or len(inp.variants) > _MAX_VARIANTS:
            raise err("SCHEMA",
                      f"package needs 1..{_MAX_VARIANTS} variants",
                      location={"variants": len(inp.variants or [])})
        variants = _variant_names(inp.variants)
        engine = ("browser" if inp.source_kind in ("html", "tsx")
                  else "pillow" if inp.spec else "")
        if not engine:
            raise err("SCHEMA", "package needs a spec dict or "
                                "source_kind html|tsx",
                      location={"spec": bool(inp.spec),
                                "source_kind": inp.source_kind})
        out_dir = _thumb_dir(settings, inp.project_id, inp.composition_id)
        ext = inp.output_format.lower()
        files: list[dict[str, Any]] = []
        warnings: list[dict[str, Any]] = []
        source_sha = ""
        footage_sha: str | None = None
        if engine == "pillow":
            spec = _pillow_spec(inp)
            frames = _footage_frames(inp, settings, assets)
            base_json = spec.model_dump_json()
            for var in variants:
                var_spec = _th.ThumbnailSpec.model_validate_json(base_json)
                _apply_headline(var_spec, var["headline"] or inp.headline)
                result = _th.render_thumbnail(var_spec, frames or None)
                dest = out_dir / f"variant_{var['name']}.{ext}"
                _th.export_thumbnail(result, dest,
                                     fmt=inp.output_format,
                                     quality=inp.quality)
                warnings.extend(result.warnings)
                files.append({"name": var["name"], "file": str(dest),
                              "headline": var["headline"] or inp.headline})
            source_sha = hashlib.sha256(base_json.encode("utf-8")).hexdigest()
            (out_dir / "spec.json").write_text(
                _th.ThumbnailSpec.model_validate_json(
                    base_json).model_dump_json(indent=2), encoding="utf-8")
        else:
            if not inp.document:
                raise err("SCHEMA", "browser package needs a document",
                          location={"document": ""})
            footage_png: bytes | None = None
            if inp.footage_asset_id:
                img = _bind_footage_frame(settings, assets,
                                          inp.footage_asset_id,
                                          inp.footage_time_sec)
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                footage_png = buf.getvalue()
                footage_sha = hashlib.sha256(footage_png).hexdigest()
            source = _bt.BrowserThumbnailSource(
                kind=inp.source_kind, document=inp.document,
                css=inp.css, use_tailwind=inp.use_tailwind)
            source_sha = hashlib.sha256(
                (inp.document + inp.css).encode("utf-8")).hexdigest()
            staged_entry = ""
            for var in variants:
                merged = dict(inp.props or {})
                merged.update(var["props"])
                bresult = _bt.render_browser_thumbnail(
                    _bt.BrowserThumbnailSpec(
                        source=source, width=inp.width,
                        height=inp.height, frame=inp.frame, props=merged,
                        footage_png=footage_png,
                        output_format=inp.output_format,
                        quality=inp.quality,
                        device_scale=inp.device_scale))
                staged_entry = bresult.staged_entry
                dest = out_dir / f"variant_{var['name']}.{ext}"
                dest.write_bytes(bresult.image)
                files.append({"name": var["name"], "file": str(dest),
                              "props": merged})
            (out_dir / "staged.html").write_text(staged_entry,
                                                 encoding="utf-8")
            doc_name = ("document.html" if inp.source_kind == "html"
                        else "app.tsx")
            (out_dir / doc_name).write_text(inp.document, encoding="utf-8")
            if inp.css:
                (out_dir / "author.css").write_text(inp.css,
                                                    encoding="utf-8")
        manifest = {
            "composition_id": inp.composition_id, "engine": engine,
            "width": inp.width, "height": inp.height,
            "format": inp.output_format, "quality": inp.quality,
            "source_sha256": source_sha,
            "footage_asset_id": inp.footage_asset_id,
            "footage_time_sec": inp.footage_time_sec,
            "footage_sha256": footage_sha if engine == "browser" else None,
            "variants": files, "warnings": warnings,
        }
        manifest_path = out_dir / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False),
            encoding="utf-8")
        return ok({"manifest": str(manifest_path), "dir": str(out_dir),
                   "engine": engine, "variants": files,
                   "source_sha256": source_sha},
                  project.revision,
                  warnings=warnings,
                  next_actions=["qa_inspect", "project_maintain"])
    except Exception as e:  # noqa: BLE001
        return fail(e)

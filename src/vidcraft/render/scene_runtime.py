"""Deterministic multi-scene composition runtime (W5-02).

``codevideo/composition.py`` owns timing (windows, nesting, cycles);
this module owns pixels. All scenes of a (possibly nested) composition are
staged into **one** entry page as hidden sections; ``seek(frame)`` shows
exactly the section covering that global frame and reports the
``(scene_id, local_frame)`` address. One browser session therefore serves
non-sequential frames with O(1) seeks — rendering frame N never requires
frames 0..N-1.

Layer mapping (no invented geometry — the model carries no x/y):
* ``media`` — full-frame ``<img data-vc-slot="layer:<id>">``; bytes come
  from the context as data URIs (host decodes, page lays out).
* ``component`` — server-rendered snippet from
  :mod:`vidcraft.codevideo.components` (XSS-escaped, deterministic).
* ``precomp`` — nested composition section shown full-frame at the layer
  window (time-mapped 1:1 by ``flatten``; opacity honored).
* ``audio_cue`` — no pixels; recorded in the result metadata only.

Transitions are *described* (scene windows expose them) but not composited
in this still stage — the video path (Phase 5) owns overlap blending.
Unknown component names and missing media are ``SCHEMA``; stateful
compositions stay ``UNSUPPORTED`` via ``flatten``. No second renderer:
every pixel comes from :class:`BrowserExecutor`.
"""
from __future__ import annotations

import base64
import hashlib
import html
import io
import json
import re
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image
from pydantic import BaseModel, Field

from vidcraft.codevideo import components as _components
from vidcraft.codevideo import composition as _composition
from vidcraft.codevideo.composition import Composition
from vidcraft.domain.errors import DomainError, err
from vidcraft.render.browser_executor import BrowserExecutor, FrameResult, Rational

__all__ = [
    "CompositionSession",
    "RENDERER_VERSION",
    "SceneFrameResult",
    "SceneRenderContext",
    "composition_cache_key",
    "render_composition_frame",
]

#: Bump when staging/seek/capture changes invalidate cached frames.
RENDERER_VERSION = "vidcraft-scene-runtime/1"


class SceneRenderContext(BaseModel):
    """Everything a deterministic composition evaluation needs."""

    model_config = {"arbitrary_types_allowed": True}

    fps_num: int = Field(default=30, gt=0)
    fps_den: int = Field(default=1, gt=0)
    seed: int = 0
    #: Layer/media ref -> PNG bytes (caller-decoded; never read from disk here).
    media_frames: dict[str, bytes] = Field(default_factory=dict)
    #: Nested compositions for ``precomp`` layers (id -> Composition).
    library: dict[str, Composition] = Field(default_factory=dict)
    #: Optional content-addressed frame cache (miss = render, hit = load).
    cache_dir: Path | None = None
    timeout_ms: int = Field(default=30000, gt=0, le=300000)


class SceneFrameResult(BaseModel):
    """One evaluated frame plus its scene address."""

    model_config = {"frozen": True, "arbitrary_types_allowed": True}

    frame: FrameResult
    composition_id: str
    scene_id: str
    local_frame: int
    audio_cues: list[str] = Field(default_factory=list)


def _schema(message: str, location: dict, hint: str) -> DomainError:
    return err("SCHEMA", message, location=location,
               suggestions=[{"hint": hint}])


def composition_cache_key(composition: Composition,
                          ctx: SceneRenderContext) -> str:
    """Content signature: composition + media bytes + params + renderer."""
    media_digests = {ref: hashlib.sha256(raw).hexdigest()
                     for ref, raw in sorted(ctx.media_frames.items())}
    canonical = json.dumps({
        "renderer": RENDERER_VERSION,
        "composition": composition.model_dump(mode="json"),
        "library": {cid: comp.model_dump(mode="json")
                    for cid, comp in sorted(ctx.library.items())},
        "media": media_digests,
        "fps": [ctx.fps_num, ctx.fps_den],
        "seed": ctx.seed,
    }, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _motion_attrs(params: dict) -> str:
    """Constrained deterministic animation primitive (no arbitrary JS).

    ``layer.params["motion"]`` may carry ``rotate_deg_per_frame`` and/or
    ``translate_x_px_per_frame`` (finite numbers, bounded). The staged seek
    script applies ``transform: translateX(local*tx) rotate(local*rot)`` to
    the layer wrapper, so animation is a pure function of the local frame:
    deterministic, random-access, wall-clock free.
    """
    motion = params.get("motion")
    if not isinstance(motion, dict):
        return ""
    try:
        rot = float(motion.get("rotate_deg_per_frame", 0.0))
        tx = float(motion.get("translate_x_px_per_frame", 0.0))
    except (TypeError, ValueError):
        raise _schema("layer motion values must be numbers",
                      {"motion": motion},
                      "use finite rotate_deg_per_frame / "
                      "translate_x_px_per_frame") from None
    for value in (rot, tx):
        if value != value or value in (float("inf"), float("-inf")):
            raise _schema("layer motion values must be finite",
                          {"motion": motion},
                          "use finite numbers")
    if abs(rot) > 360 or abs(tx) > 4096:
        raise _schema("layer motion exceeds bounds (|rot|<=360, |tx|<=4096)",
                      {"motion": motion},
                      "keep per-frame motion within bounds")
    if rot == 0.0 and tx == 0.0:
        return ""
    return f' data-motion="1" data-rot="{rot}" data-tx="{tx}"'


#: Scene background allow-list: strict hex (staged into an attribute/style).
_HEX_BG = re.compile(r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?")


def _attr(value: object) -> str:
    """Escape one interpolated value for a double-quoted HTML attribute."""
    return html.escape(str(value), quote=True)


def _safe_background(raw: object, *, scene_id: str) -> str:
    """Scene backgrounds must be #RRGGBB[AA] (or the keyword transparent).

    Anything else is SCHEMA: an unvalidated string would land inside a
    ``style``/attribute context in the staged page.
    """
    bg = str(raw or "#000000")
    if bg == "transparent":
        return bg
    if _HEX_BG.fullmatch(bg):
        return bg
    raise _schema(f"scene {scene_id!r} background {bg!r} is not "
                  "#RRGGBB[AA] or transparent",
                  {"scene_id": scene_id, "background": bg},
                  "use a hex color such as #101828")


def _scene_section(comp_id: str,
                   scene: _composition.Scene,
                   media_slots: dict[str, str]) -> str:
    """Render one scene to a hidden section (components server-side)."""
    parts: list[str] = []
    for layer in scene.layers:
        opacity = f"opacity:{layer.opacity};" if layer.opacity < 1.0 else ""
        motion = _motion_attrs(dict(layer.params or {}))
        if layer.kind == "media":
            slot = f"layer:{layer.id}"
            media_slots[slot] = layer.ref
            parts.append(
                f'<img data-vc-slot="{_attr(slot)}" class="lyr" '
                f'style="{opacity}"{motion}/>')
        elif layer.kind == "component":
            try:
                snippet = _components.render_component(layer.ref,
                                                       dict(layer.params))
            except Exception as exc:  # noqa: BLE001 - typed below
                raise _schema(
                    f"unknown component {layer.ref!r} in scene {scene.id!r}: "
                    + " ".join(str(exc).split())[:200],
                    {"scene_id": scene.id, "layer_id": layer.id},
                    "use one of the names in codevideo.components.COMPONENTS"
                ) from exc
            parts.append(f'<div class="lyr" style="{opacity}"{motion}>'
                         f"{snippet}</div>")
        elif layer.kind == "precomp":
            parts.append(
                f'<div class="lyr nested" data-precomp="{_attr(layer.ref)}" '
                f'data-window="{layer.start_frame}:{layer.duration_frames}" '
                f'style="{opacity}"{motion}></div>')
        else:  # audio_cue: no pixels, listed in result metadata.
            parts.append(f"<!-- audio:{_attr(layer.ref)} -->")
    bg = _safe_background(scene.background, scene_id=scene.id)
    inner = "\n".join(parts)
    return (f'<section class="scene" data-comp="{_attr(comp_id)}" '
            f'data-scene="{_attr(scene.id)}" data-bg="{_attr(bg)}" '
            f'style="display:none">{inner}</section>')


_SEEK_JS = """
window.VidCraft = {
  seek: function (frame) {
    frame = frame | 0;
    var sections = document.querySelectorAll("section.scene");
    var shown = null;
    for (var i = 0; i < sections.length; i++) {
      var el = sections[i];
      var start = parseInt(el.getAttribute("data-start") || "0", 10);
      var dur = parseInt(el.getAttribute("data-dur") || "0", 10);
      if (frame >= start && frame < start + dur) {
        el.style.display = "block";
        shown = el;
      } else {
        el.style.display = "none";
      }
    }
    if (shown) {
      var start = parseInt(shown.getAttribute("data-start") || "0", 10);
      var local = (frame - start) | 0;
      window.__VCM_FRAME__ = local;
      document.body.style.background =
        shown.getAttribute("data-bg") || "#000000";
      var movers = shown.querySelectorAll("[data-motion]");
      for (var j = 0; j < movers.length; j++) {
        var m = movers[j];
        var rot = parseFloat(m.getAttribute("data-rot") || "0") * local;
        var tx = parseFloat(m.getAttribute("data-tx") || "0") * local;
        m.style.transform =
          "translateX(" + tx + "px) rotate(" + rot + "deg)";
      }
    }
    return frame;
  }
};
"""


def stage_composition(stage: Path, composition: Composition,
                      library: dict[str, Composition]) -> dict:
    """Write ``entry.html`` with every scene; return the frame address table.

    Returns ``{"windows": [{"start", "dur", "comp", "scene", "cues"}]}``
    used by tests to assert timing without a browser.
    """
    lib = dict(library)
    lib[composition.id] = composition
    flat = _composition.flatten(composition, lib)  # rejects stateful/cycles
    _ = flat  # timing authority stays in composition.scene_windows()
    sections: list[str] = []
    media_slots: dict[str, str] = {}
    windows: list[dict] = []
    cursor = 0
    for scene in composition.scenes:
        sections.append(_scene_section(composition.id, scene, media_slots))
        cues = [lay.ref for lay in scene.layers if lay.kind == "audio_cue"]
        windows.append({"start": cursor, "dur": scene.duration_frames,
                        "comp": composition.id, "scene": scene.id,
                        "cues": cues})
        cursor += scene.duration_frames
    nested_sections: list[str] = []
    for cid, comp in sorted(lib.items()):
        if cid == composition.id:
            continue
        for scene in comp.scenes:
            nested_sections.append(_scene_section(cid, scene, media_slots))
    table = {"windows": windows, "media_slots": media_slots,
             "total": cursor}
    # Annotate sections with absolute windows (document order = scene order).
    annotated: list[str] = []
    for section, window in zip(sections, windows):
        marker = (f'data-scene="{window["scene"]}"')
        annotated.append(section.replace(
            marker,
            f'{marker} data-start="{window["start"]}" '
            f'data-dur="{window["dur"]}"', 1))
    page = ("<!doctype html><html><head><meta charset=\"utf-8\">"
            "<style>html,body{margin:0;width:100%;height:100%;overflow:hidden}"
            ".scene{position:absolute;inset:0}.lyr{position:absolute;inset:0;"
            "width:100%;height:100%}</style>"
            f"<script>{_SEEK_JS}</script></head><body>"
            + "".join(annotated) + "".join(nested_sections)
            + "<script>window.VidCraft.seek(0);</script></body></html>")
    (stage / "entry.html").write_text(page, encoding="utf-8")
    (stage / "table.json").write_text(
        json.dumps(table, sort_keys=True, ensure_ascii=False), encoding="utf-8")
    return table


def _address(table: dict, frame: int) -> dict:
    for window in table["windows"]:
        if window["start"] <= frame < window["start"] + window["dur"]:
            return window
    raise _schema(
        f"frame {frame} is outside composition "
        f"(0..{table['total'] - 1})",
        {"frame": frame, "total_frames": table["total"]},
        "seek within the flattened total duration")


def _caller_dir(raw: str | Path, name: str) -> Path:
    """Canonicalize a caller-owned directory (absolute, symlinks resolved).

    Relative paths and ``..`` escapes are refused: staging and cache writes
    must stay inside an explicit absolute directory.
    """
    candidate = Path(raw)
    if not candidate.is_absolute():
        raise _schema(f"{name} must be an absolute path",
                      {name: str(raw)},
                      "pass an absolute caller-owned directory")
    try:
        resolved = candidate.resolve()
    except (OSError, ValueError) as exc:
        raise _schema(f"{name} is not a usable path: {exc.__class__.__name__}",
                      {name: str(raw)},
                      "pass an existing absolute directory") from exc
    return resolved


class CompositionSession:
    """One staged composition + one browser for O(1) random-access frames.

    Trust boundary: ``work_dir``/``ctx.cache_dir`` are caller-owned local
    directories (never MCP-exposed); they must be absolute paths and are
    canonicalized with symlinks resolved. Staging writes stay inside them.
    """

    def __init__(self, composition: Composition, ctx: SceneRenderContext,
                 *, work_dir: str | Path | None = None) -> None:
        total = composition.total_frames()
        if total <= 0:
            raise _schema("composition has no frames to render",
                          {"composition_id": composition.id},
                          "give every scene a positive duration")
        self._composition = composition
        self._ctx = ctx
        self._owned = work_dir is None
        if work_dir is not None:
            self._work = _caller_dir(work_dir, "work_dir")
        else:
            self._work = Path(tempfile.mkdtemp(prefix="vidcraft-scene-"))
        if ctx.cache_dir is not None:
            # Canonicalize early so cache hits/misses share one identity.
            self._cache_dir: Path | None = _caller_dir(ctx.cache_dir,
                                                       "cache_dir")
        else:
            self._cache_dir = None
        self._table = stage_composition(self._work, composition,
                                       dict(ctx.library))
        self._key = composition_cache_key(composition, ctx)
        self._executor: BrowserExecutor | None = None
        self._media_uris: dict[str, str] = {}
        for slot, ref in self._table["media_slots"].items():
            raw = ctx.media_frames.get(ref)
            if raw is None:
                raise _schema(
                    f"media layer {slot!r} references {ref!r} with no "
                    "decoded bytes in the render context",
                    {"slot": slot, "ref": ref},
                    "put caller-decoded PNG bytes in ctx.media_frames[ref]")
            try:
                with Image.open(io.BytesIO(raw)) as image:
                    image.load()
            except Exception as exc:  # noqa: BLE001 - input boundary
                raise _schema(
                    f"media {ref!r} is not a decodable image",
                    {"slot": slot, "ref": ref},
                    "provide caller-decoded PNG bytes") from exc
            self._media_uris[slot] = ("data:image/png;base64,"
                                      + base64.b64encode(raw).decode("ascii"))

    @property
    def total_frames(self) -> int:
        return int(self._table["total"])

    @property
    def cache_key(self) -> str:
        return self._key

    def start(self) -> CompositionSession:
        from vidcraft.codevideo import runtime as _runtime

        if not _runtime.probe_render().get("configured"):
            raise err("NEEDS_EXTRA",
                      "scene runtime needs the managed Chromium browser",
                      location={"stage": "scene-runtime"})
        width = self._composition.width
        height = self._composition.height
        self._executor = BrowserExecutor(
            self._work, "entry.html", width=width, height=height,
            fps=Rational(num=self._ctx.fps_num, den=self._ctx.fps_den),
            seed=self._ctx.seed, timeout_ms=self._ctx.timeout_ms)
        self._executor.start()
        return self

    def close(self) -> None:
        if self._executor is not None:
            self._executor.close()
            self._executor = None

    def __enter__(self) -> CompositionSession:
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def _cached(self, frame: int) -> bytes | None:
        if self._cache_dir is None:
            return None
        candidate = self._cache_dir / self._key / f"frame_{frame:06d}.png"
        try:
            if candidate.is_file() and not candidate.is_symlink():
                return candidate.read_bytes()
        except OSError:
            return None
        return None

    def _store(self, frame: int, png: bytes) -> None:
        if self._cache_dir is None or png is None:
            return
        target = self._cache_dir / self._key / f"frame_{frame:06d}.png"
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".tmp")
            tmp.write_bytes(png)
            tmp.replace(target)
        except OSError:
            pass  # cache is best-effort; the frame itself is returned

    def render_frame(self, frame: int) -> SceneFrameResult:
        """Evaluate one global frame (any order, any repetition)."""
        if isinstance(frame, bool) or not isinstance(frame, int):
            raise _schema("frame must be a non-negative integer",
                          {"frame": frame},
                          "seek with integer project frames only")
        window = _address(self._table, frame)
        cached = self._cached(frame)
        if cached is not None:
            rgba = Image.open(io.BytesIO(cached)).convert("RGBA").tobytes(
                "raw", "RGBA")
            result = FrameResult(frame=frame,
                                 width=self._composition.width,
                                 height=self._composition.height,
                                 rgba=rgba, png=cached)
        else:
            if self._executor is None:
                raise err("BROWSER_START_FAILED",
                          "composition session is not started",
                          location={"composition_id": self._composition.id})
            result = self._executor.render(frame, media=self._media_uris
                                           or None)
            if result.png is not None:
                self._store(frame, result.png)
        return SceneFrameResult(
            frame=result,
            composition_id=window["comp"],
            scene_id=window["scene"],
            local_frame=frame - window["start"],
            audio_cues=list(window["cues"]))


def render_composition_frame(composition: Composition, frame_index: int,
                             render_context: SceneRenderContext,
                             *, work_dir: str | Path | None = None
                             ) -> SceneFrameResult:
    """One-shot deterministic evaluation of a single composition frame."""
    session = CompositionSession(composition, render_context,
                                 work_dir=work_dir)
    with session:
        return session.render_frame(frame_index)

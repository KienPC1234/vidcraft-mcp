"""Deterministic multi-scene composition runtime (W5-02).

``codevideo/composition.py`` owns timing (windows, nesting, cycles);
this module owns pixels. All scenes of a (possibly nested) composition are
staged into **one** entry page as hidden sections; ``seek(frame)`` shows
exactly the section covering that global frame and reports the
``(scene_id, local_frame)`` address. One browser session therefore serves
non-sequential frames with direct seeks — rendering frame N never requires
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
import io
import json
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image
from pydantic import BaseModel, Field

from vidcraft.codevideo.composition import Composition
from vidcraft.codevideo.scene_staging import stage_composition as stage_composition
from vidcraft.domain.errors import DomainError, err
from vidcraft.render.browser_executor import (
    BrowserExecutor,
    FrameResult,
    Rational,
    SandboxProfile,
    enforce_browser_sandbox,
)
from vidcraft.storage.atomic import write_bytes

__all__ = [
    "CompositionSession",
    "RENDERER_VERSION",
    "SceneFrameResult",
    "SceneRenderContext",
    "composition_cache_key",
    "render_composition_frame",
]

#: Bump when staging/seek/capture changes invalidate cached frames.
RENDERER_VERSION = "vidcraft-scene-runtime/3"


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
    sandbox: SandboxProfile | None = None
    settings: Any = None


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


def composition_cache_key(
    composition: Composition,
    ctx: SceneRenderContext,
    *,
    sandbox: SandboxProfile | None = None,
    settings: Any = None,
) -> str:
    """Content signature: composition + media bytes + params + isolation + renderer."""
    effective_settings = settings if settings is not None else ctx.settings
    requested_sandbox = sandbox if sandbox is not None else ctx.sandbox
    _, isolation_report = enforce_browser_sandbox(requested_sandbox, effective_settings)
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
        "isolation": {
            "enforced": bool(isolation_report.get("enforced", False)),
            "mode": str(isolation_report.get("mode", "unisolated")),
        },
    }, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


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
                 *, work_dir: str | Path | None = None,
                 sandbox: SandboxProfile | None = None,
                 settings: Any = None) -> None:
        total = composition.total_frames()
        if total <= 0:
            raise _schema("composition has no frames to render",
                          {"composition_id": composition.id},
                          "give every scene a positive duration")
        self._composition = composition
        self._ctx = ctx
        effective_settings = settings if settings is not None else ctx.settings
        requested_sandbox = sandbox if sandbox is not None else ctx.sandbox
        self._sandbox, isolation_report = enforce_browser_sandbox(
            requested_sandbox, effective_settings
        )
        self._isolation_enforced = bool(isolation_report.get("enforced", False))
        self._isolation_mode = str(isolation_report.get("mode", "unisolated"))
        self._cache_dir = _caller_dir(ctx.cache_dir, "cache_dir") if ctx.cache_dir else None
        self._temporary = None
        if work_dir is None:
            self._temporary = tempfile.TemporaryDirectory(prefix="vidcraft-scene-")
            self._work = Path(self._temporary.name)
        else:
            self._work = _caller_dir(work_dir, "work_dir")
        self._executor: BrowserExecutor | None = None
        self._active = False
        self._closed = False
        try:
            self._table = stage_composition(self._work, composition, dict(ctx.library))
            self._key = composition_cache_key(
                composition,
                ctx,
                sandbox=requested_sandbox,
                settings=effective_settings,
            )
            self._media_uris = self._prepare_media()
        except BaseException:
            self.close()
            raise

    def _prepare_media(self) -> dict[str, str]:
        media_uris: dict[str, str] = {}
        for slot, ref in self._table["media_slots"].items():
            raw = self._ctx.media_frames.get(ref)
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
            media_uris[slot] = "data:image/png;base64," + base64.b64encode(raw).decode("ascii")
        return media_uris

    @property
    def total_frames(self) -> int:
        return int(self._table["total"])

    @property
    def cache_key(self) -> str:
        return self._key

    def start(self) -> CompositionSession:
        if self._closed:
            raise err("BROWSER_START_FAILED", "composition session is closed")
        self._active = True
        return self

    def _browser(self) -> BrowserExecutor:
        if self._executor is None:
            executor = BrowserExecutor(
                self._work, "entry.html",
                width=self._composition.width, height=self._composition.height,
                fps=Rational(num=self._ctx.fps_num, den=self._ctx.fps_den),
                seed=self._ctx.seed, timeout_ms=self._ctx.timeout_ms,
                sandbox=self._sandbox)
            executor.start()
            self._executor = executor
        return self._executor

    def close(self) -> None:
        self._active = False
        self._closed = True
        try:
            if self._executor is not None:
                self._executor.close()
                self._executor = None
        finally:
            if self._temporary is not None:
                self._temporary.cleanup()

    def __enter__(self) -> CompositionSession:
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def _cached(self, frame: int) -> FrameResult | None:
        if self._cache_dir is None:
            return None
        entry_dir = self._cache_dir / self._key
        if self._isolation_enforced:
            sidecar = entry_dir / "isolation.json"
            try:
                if sidecar.is_symlink() or not sidecar.is_file():
                    return None
                meta = json.loads(sidecar.read_text(encoding="utf-8"))
                if (
                    not isinstance(meta, dict)
                    or meta.get("enforced") is not True
                    or meta.get("mode") != self._isolation_mode
                ):
                    return None
            except (OSError, ValueError, UnicodeError):
                return None
        candidate = entry_dir / f"frame_{frame:06d}.png"
        try:
            if candidate.is_symlink() or candidate.parent.is_symlink():
                return None
            png = candidate.read_bytes()
            with Image.open(io.BytesIO(png)) as image:
                if image.format != "PNG" or image.size != (
                    self._composition.width, self._composition.height
                ):
                    return None
                rgba = image.convert("RGBA").tobytes("raw", "RGBA")
            return FrameResult(frame=frame, width=self._composition.width,
                               height=self._composition.height, rgba=rgba, png=png)
        except (OSError, ValueError, Image.DecompressionBombError):
            return None

    def _store(self, frame: int, png: bytes) -> None:
        if self._cache_dir is None:
            return
        entry_dir = self._cache_dir / self._key
        target = entry_dir / f"frame_{frame:06d}.png"
        sidecar = entry_dir / "isolation.json"
        try:
            if not target.parent.is_symlink():
                write_bytes(target, png, durable=False)
                if not sidecar.is_symlink():
                    meta = json.dumps(
                        {"enforced": self._isolation_enforced, "mode": self._isolation_mode},
                        sort_keys=True,
                    ).encode("utf-8")
                    write_bytes(sidecar, meta, durable=False)
        except OSError:
            pass  # cache is best-effort; the frame itself is returned

    def render_frame(self, frame: int) -> SceneFrameResult:
        """Evaluate one global frame (any order, any repetition)."""
        if isinstance(frame, bool) or not isinstance(frame, int):
            raise _schema("frame must be a non-negative integer",
                          {"frame": frame},
                          "seek with integer project frames only")
        window = _address(self._table, frame)
        if not self._active:
            raise err("BROWSER_START_FAILED", "composition session is not started",
                      location={"composition_id": self._composition.id})
        result = self._cached(frame)
        if result is None:
            result = self._browser().render(frame, media=self._media_uris or None)
            if result.png is not None:
                self._store(frame, result.png)
        return SceneFrameResult(
            frame=result,
            composition_id=window["comp"],
            scene_id=window["scene"],
            local_frame=frame - window["start"],
            audio_cues=[cue.layer_ref for cue in self._table["audio_windows"]
                        if cue.start_frame <= frame < cue.start_frame + cue.duration_frames])


def render_composition_frame(composition: Composition, frame_index: int,
                             render_context: SceneRenderContext,
                             *, work_dir: str | Path | None = None,
                             sandbox: SandboxProfile | None = None,
                             settings: Any = None
                             ) -> SceneFrameResult:
    """One-shot deterministic evaluation of a single composition frame."""
    session = CompositionSession(composition, render_context,
                                 work_dir=work_dir, sandbox=sandbox,
                                 settings=settings)
    with session:
        return session.render_frame(frame_index)

"""Real HTML thumbnail renderer through the controlled VCM toolchain.

The Pillow engine (``render/thumbnail.py``) stays the lightweight offline
path. This module is the production browser path: an editable HTML or TSX
source is compiled with the fixed-argv toolchain (esbuild, optional
Tailwind CLI), loaded in Playwright's **managed, version-pinned** Chromium
via :class:`BrowserExecutor`, and captured to PNG with a validated
JPEG/WebP conversion. No second renderer is introduced — the executor owns
every pixel.

Security posture (inherited, not re-implemented)
------------------------------------------------
* ``allow_network=False`` always: no http/https/ws/wss, file reads confined
  to the staged composition directory (the executor's request guard).
* Inline author source is staged under ``tempfile`` and removed after the
  render; nothing is persisted, nothing is uploaded.
* Toolchain binaries come from ``worker.toolchain.which`` and run through
  the fixed-argv compiler (no shell, scrubbed env, timeouts).

Determinism: integer canvas pixels, ``device_scale`` renders at an integer
multiple and downsamples with LANCZOS once. Re-rendering the same spec on
the same host yields byte-identical PNG; JPEG/WebP are byte-stable for a
fixed quality on one Pillow build.
"""
from __future__ import annotations

import base64
import hashlib
import io
import tempfile
from pathlib import Path
from typing import Any, Literal

from PIL import Image
from pydantic import BaseModel, Field, field_validator

from vidcraft.codevideo.worker import compiler as _compiler
from vidcraft.codevideo.worker import toolchain as _toolchain
from vidcraft.domain.errors import DomainError, err
from vidcraft.render.browser_executor import (
    BrowserExecutor,
    Rational,
    SandboxProfile,
    enforce_browser_sandbox,
)

__all__ = [
    "BrowserThumbnailResult",
    "BrowserThumbnailSource",
    "BrowserThumbnailSpec",
    "RENDERER_VERSION",
    "render_browser_thumbnail",
]

#: Bump when the staging/compile/capture pipeline changes enough to
#: invalidate reproducibility comparisons.
RENDERER_VERSION = "vidcraft-browser-thumbnail/2"

#: Hard caps (security rule: bounded work before decode/compose).
MAX_DIMENSION = 4096
MAX_SOURCE_CHARS = 512 * 1024
MAX_FOOTAGE_BYTES = 20 * 1024 * 1024

#: Contract stub installed before author code. ``seek`` stays synchronous and
#: idempotent: it records the frame and forwards to the optional author hook
#: ``window.VidCraftThumbnail.onFrame(frame, props)``. No wall-clock timers.
_CONTRACT_STUB = """
<script>
window.VidCraft = {
  seek: function (frame) {
    window.__VCM_FRAME__ = frame | 0;
    var hook = window.VidCraftThumbnail;
    if (hook && typeof hook.onFrame === "function") {
      hook.onFrame(frame | 0, window.__VCM_PROPS__ || {});
    }
    return frame | 0;
  }
};
</script>
"""


def _schema(message: str, location: dict[str, Any], hint: str) -> DomainError:
    return err("SCHEMA", message, location=location,
               suggestions=[{"hint": hint}])


class BrowserThumbnailSource(BaseModel):
    """Editable thumbnail source: full HTML document or a TSX entry.

    ``html`` is staged verbatim (plus the seek-contract stub). ``tsx`` is a
    module whose top-level code builds the DOM; it is compiled with the
    fixed-argv esbuild step and loaded as ``app.js``. ``css`` is staged as
    ``author.css``; with ``use_tailwind=True`` it is compiled by the
    Tailwind CLI first (``@import "tailwindcss";`` plus utilities).
    """

    kind: Literal["html", "tsx"] = "html"
    document: str = Field(min_length=1, max_length=MAX_SOURCE_CHARS)
    css: str = Field(default="", max_length=MAX_SOURCE_CHARS)
    use_tailwind: bool = False


class BrowserThumbnailSpec(BaseModel):
    """Everything one deterministic browser thumbnail needs."""

    source: BrowserThumbnailSource
    width: int = Field(default=1280, gt=0, le=MAX_DIMENSION)
    height: int = Field(default=720, gt=0, le=MAX_DIMENSION)
    #: Integer supersample factor for crisp text; downsampled once via LANCZOS.
    device_scale: int = Field(default=1, ge=1, le=3)
    #: Composition-local animation frame captured by the executor.
    frame: int = Field(default=0, ge=0)
    seed: int = 0
    props: dict[str, Any] = Field(default_factory=dict)
    #: Caller-extracted footage frame (PNG bytes) bound to
    #: ``<img data-vc-slot="footage">``; ``None`` means no footage layer.
    footage_png: bytes | None = None
    output_format: Literal["PNG", "JPEG", "WEBP"] = "PNG"
    quality: int = Field(default=90, ge=1, le=100)
    timeout_ms: int = Field(default=30000, gt=0, le=300000)

    @field_validator("footage_png")
    @classmethod
    def _footage_bounded(cls, value: bytes | None) -> bytes | None:
        if value is not None and len(value) > MAX_FOOTAGE_BYTES:
            raise ValueError(
                f"footage_png exceeds {MAX_FOOTAGE_BYTES} bytes")
        return value


class BrowserThumbnailResult(BaseModel):
    """Validated render output plus reproducibility metadata."""

    model_config = {"frozen": True}

    image: bytes
    output_format: Literal["PNG", "JPEG", "WEBP"]
    width: int
    height: int
    frame: int
    seed: int
    renderer_version: str = RENDERER_VERSION
    source_sha256: str
    footage_sha256: str | None = None
    #: The editable source as staged (HTML entry actually rendered).
    staged_entry: str


def _needs_extra(reason: str) -> DomainError:
    return err(
        "NEEDS_EXTRA",
        "browser thumbnail rendering is not configured: " + " ".join(
            str(reason).split())[:400],
        location={"stage": "browser-thumbnail"},
        suggestions=[
            {"action": "install_playwright_chromium",
             "reason": "run `playwright install chromium`; VIDCraft never "
                       "downloads a browser during render"},
            {"action": "install_toolchain",
             "reason": "TSX/Tailwind sources need node + esbuild "
                       "(+ tailwindcss for utilities)"},
        ],
    )


def _check_probe() -> None:
    from vidcraft.codevideo import runtime as _runtime

    report = _runtime.probe_render()
    if not report.get("configured"):
        raise _needs_extra(str(report.get("reason", "not configured")))


def _validate_footage(raw: bytes) -> None:
    try:
        with Image.open(io.BytesIO(raw)) as image:
            image.load()
            if image.size[0] <= 0 or image.size[1] <= 0:
                raise ValueError("empty footage frame")
    except Exception as exc:  # noqa: BLE001 - input boundary, typed below
        raise _schema("footage_png is not a decodable image",
                      {"footage_png": f"{len(raw)} bytes"},
                      "extract a PNG frame with render.frames.grab_frames") from exc


def _compile_tsx(stage: Path, tsx: str) -> str:
    """Compile inline TSX to ``app.js`` with the fixed-argv esbuild step."""
    esbuild = _toolchain.which("esbuild")
    if esbuild is None:
        raise _needs_extra("esbuild binary not found for TSX source")
    src = stage / "app.tsx"
    out = stage / "app.js"
    src.write_text(tsx, encoding="utf-8")
    argv = _compiler.esbuild_argv(esbuild, src, out)
    try:
        import subprocess as _sp

        proc = _sp.run(_compiler.child_argv(argv), capture_output=True, text=True, timeout=120,
                       shell=False, cwd=str(stage),
                       env=_compiler.scrubbed_env(binary=argv[0]))
    except (OSError, _sp.SubprocessError) as exc:
        raise _needs_extra(f"esbuild could not run: {exc.__class__.__name__}") from None
    if proc.returncode != 0:
        raise err(
            "VCM_BUILD_FAILED",
            "TSX thumbnail source failed to compile: "
            + " ".join((proc.stderr or "").split())[:400],
            location={"kind": "tsx"},
            suggestions=[{"hint": "fix the TSX syntax; no output was staged"}],
        )
    return '<script defer src="./app.js"></script>'


def _compile_css(stage: Path, css: str, use_tailwind: bool) -> str:
    """Stage author CSS, optionally compiled by the Tailwind CLI."""
    if not css.strip():
        return ""
    src = stage / "author_in.css"
    out = stage / "author.css"
    src.write_text(css, encoding="utf-8")
    if not use_tailwind:
        out.write_bytes(src.read_bytes())
        return '<link rel="stylesheet" href="./author.css">'
    tailwind = _toolchain.which("tailwindcss")
    if tailwind is None:
        raise _needs_extra("tailwindcss binary not found for Tailwind source")
    import subprocess as _sp

    argv = _compiler.tailwind_argv(tailwind, src, out)
    try:
        proc = _sp.run(_compiler.child_argv(argv), capture_output=True, text=True, timeout=180,
                       shell=False, cwd=str(stage),
                       env=_compiler.scrubbed_env(binary=argv[0]))
    except (OSError, _sp.SubprocessError):
        raise _needs_extra("tailwindcss could not run") from None
    if proc.returncode != 0:
        raise err(
            "VCM_BUILD_FAILED",
            "Tailwind CSS failed to compile: "
            + " ".join((proc.stderr or "").split())[:400],
            location={"use_tailwind": True},
            suggestions=[{"hint": "fix the CSS input; no output was staged"}],
        )
    return '<link rel="stylesheet" href="./author.css">'


def _stage_entry(stage: Path, spec: BrowserThumbnailSpec) -> str:
    """Write ``entry.html``; return the staged document (for the result)."""
    source = spec.source
    head_extra = ""
    body_extra = ""
    if source.kind == "tsx":
        head_extra += _compile_tsx(stage, source.document)
    if source.css:
        head_extra += _compile_css(stage, source.css, source.use_tailwind)
    if source.kind == "html":
        document = source.document
        if "<head" in document.lower():
            document = document.replace("</head>", head_extra + "</head>", 1) \
                if head_extra else document
            entry = document.replace("</head>", _CONTRACT_STUB + "</head>", 1)
        else:
            entry = (_CONTRACT_STUB + head_extra + document)
    else:
        entry = ("<!doctype html><html><head><meta charset=\"utf-8\">"
                 + head_extra + _CONTRACT_STUB + "</head>"
                 "<body><div id=\"root\"></div>" + body_extra
                 + "</body></html>")
    (stage / "entry.html").write_text(entry, encoding="utf-8")
    return entry


def render_browser_thumbnail(
    spec: BrowserThumbnailSpec,
    sandbox: SandboxProfile | None = None,
    settings: Any = None,
) -> BrowserThumbnailResult:
    """Compile (if needed), render one frame in managed Chromium, convert.

    Raises ``NEEDS_EXTRA`` when the browser/toolchain is absent,
    ``SCHEMA`` for invalid inputs, ``VCM_BUILD_FAILED`` for uncompilable
    TSX/CSS, and the executor's ``BROWSER_*`` envelopes for render faults.
    Nothing is written outside a temporary staging directory, which is
    always removed — even on failure.
    """
    sandbox, _ = enforce_browser_sandbox(sandbox, settings)
    _check_probe()
    if spec.footage_png is not None:
        _validate_footage(spec.footage_png)

    render_w = spec.width * spec.device_scale
    render_h = spec.height * spec.device_scale
    media: dict[str, str] | None = None
    footage_sha: str | None = None
    if spec.footage_png is not None:
        footage_sha = hashlib.sha256(spec.footage_png).hexdigest()
        media = {"footage": ("data:image/png;base64,"
                             + base64.b64encode(spec.footage_png).decode("ascii"))}

    with tempfile.TemporaryDirectory(prefix="vidcraft-thumb-") as tmp:
        stage = Path(tmp)
        staged_entry = _stage_entry(stage, spec)
        executor = BrowserExecutor(
            stage,
            "entry.html",
            width=render_w,
            height=render_h,
            fps=Rational(num=30, den=1),
            seed=spec.seed,
            timeout_ms=spec.timeout_ms,
            sandbox=sandbox,
        )
        try:
            executor.start()
            try:
                result = executor.render(spec.frame, props=spec.props,
                                         media=media)
            finally:
                executor.close()
        except DomainError:
            raise
        if result.png is None:
            raise err("BROWSER_RENDER_FAILED",
                      "thumbnail frame produced no capture",
                      location={"frame": spec.frame})
        image = Image.open(io.BytesIO(result.png)).convert("RGBA")
        if spec.device_scale != 1:
            image = image.resize((spec.width, spec.height),
                                 Image.Resampling.LANCZOS)
        out = io.BytesIO()
        fmt = spec.output_format
        if fmt == "PNG":
            image.save(out, "PNG")
        elif fmt == "JPEG":
            # JPEG has no alpha: composite over white (documented).
            flat = Image.alpha_composite(
                Image.new("RGBA", image.size, (255, 255, 255, 255)), image)
            flat.convert("RGB").save(out, "JPEG", quality=spec.quality)
        else:  # WEBP keeps alpha.
            image.save(out, "WEBP", quality=spec.quality)
        payload = out.getvalue()

    # Validate the conversion round-trips (never return corrupt bytes).
    check = Image.open(io.BytesIO(payload))
    check.load()
    if check.size != (spec.width, spec.height):
        raise err("INTERNAL",
                  f"thumbnail conversion produced {check.size}, "
                  f"expected {(spec.width, spec.height)}",
                  location={"output_format": fmt})

    return BrowserThumbnailResult(
        image=payload,
        output_format=fmt,
        width=spec.width,
        height=spec.height,
        frame=spec.frame,
        seed=spec.seed,
        source_sha256=hashlib.sha256(
            staged_entry.encode("utf-8")).hexdigest(),
        footage_sha256=footage_sha,
        staged_entry=staged_entry,
    )

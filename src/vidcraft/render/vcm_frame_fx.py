"""Frame-input VCM effect/transition runtime (W5-04, wired in W6-02).

The CPU ``fx.*``/``tx.*`` registry (:mod:`vidcraft.render.code_effects`) owns
deterministic code effects. This module is the browser backend backing the
``effect``/``transition`` roles in
:mod:`vidcraft.render.codevideo_render` (H3): one RGBA frame (effect) or two
RGBA frames plus a progress value (transition) are staged as ``data:`` URIs,
an inline author script draws them to a ``W`` x ``H`` canvas under the strict
contract ``window.VidCraftFx.render(progress)``, and the managed-Chromium
screenshot is the output RGBA frame. ``BrowserExecutor`` owns every pixel and
its request guard (``allow_network=False``) is inherited, never
re-implemented. H3 opens one browser per clip and resets its context per frame, with
``progress = local_frame / (duration - 1)`` (``0.0`` for single-frame clips)
and encodes the opaque frames host-side.

Pixel contract / color-space boundary note
------------------------------------------
Inputs and outputs are 8-bit straight-alpha RGBA in sRGB (``rgba8`` /
``straight`` / ``srgb``, row-major ``width * height * 4`` bytes). Canvas 2D
composites in sRGB directly, so multi-layer blending here is
gamma-incorrect by construction — the same documented stance as the
compositing helpers. No linear-light conversion is performed
and none is claimed. Time is integer project frames in a rational timebase
(``fps_num``/``fps_den``); float seconds never cross this boundary.

Failure contract: ``SCHEMA`` for invalid dims/bytes/progress/size-mismatch,
``BROWSER_CONTRACT_MISSING`` when the author source does not install the
``render`` hook, ``NEEDS_EXTRA`` when managed Chromium is absent, and the
executor's ``BROWSER_*`` envelopes for render faults. ``cpu_fallback`` names
a real ``fx.*``/``tx.*`` registry entry and is honored only on explicit
request — the result always reports ``fallback_used`` so a CPU render is
never silent.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal, cast

from PIL import Image
from pydantic import BaseModel, Field

from vidcraft.codevideo import runtime as _runtime
from vidcraft.domain.errors import DomainError, err
from vidcraft.render import code_effects as _code_fx
from vidcraft.render.browser_executor import (
    BrowserExecutor,
    FrameResult,
    IsolationPolicy,
    Rational,
    SandboxProfile,
    enforce_browser_sandbox,
    scale_sandbox_for_frames,
)

__all__ = [
    "CACHE_KEY_VERSION",
    "FrameFxResult",
    "FrameInput",
    "FrameEffectSpec",
    "FrameTransitionSpec",
    "MAX_AUTHOR_CHARS",
    "MAX_DIMENSION",
    "MAX_FRAME_BYTES",
    "RENDERER_VERSION",
    "clear_frame_fx_cache",
    "cpu_effect_fallback",
    "cpu_transition_fallback",
    "frame_fx_sequence",
    "render_frame_effect",
    "render_frame_transition",
]

#: Bump when staging/contract/capture changes invalidate cached frames.
RENDERER_VERSION = "vidcraft-frame-fx/2"
CACHE_KEY_VERSION = RENDERER_VERSION

#: Hard caps (bounded work before decode/capture).
MAX_DIMENSION = 4096
MAX_AUTHOR_CHARS = 512 * 1024
MAX_FRAME_BYTES = 64 * 1024 * 1024
MAX_TIMEOUT_MS = 300000


def _schema(message: str, location: dict[str, Any], hint: str) -> DomainError:
    return err("SCHEMA", message, location=location,
               suggestions=[{"hint": hint}])


def _needs_extra(reason: str) -> DomainError:
    return err(
        "NEEDS_EXTRA",
        "frame-fx rendering is not configured: "
        + " ".join(str(reason).split())[:400],
        location={"stage": "frame-fx"},
        suggestions=[
            {"action": "install_playwright_chromium",
             "reason": "run `playwright install chromium`; VIDCraft never "
                       "downloads a browser during render"},
        ],
    )


def _contract_missing(detail: str) -> DomainError:
    return err(
        "BROWSER_CONTRACT_MISSING",
        "author source must install window.VidCraftFx.render(progress): "
        + " ".join(str(detail).split())[:300],
        location={"contract": "window.VidCraftFx.render"},
        details={"stage": "frame-fx"},
        suggestions=[{"hint": "define window.VidCraftFx = "
                              "{ render: function (progress) { ... } } "
                              "drawing the [data-vc-slot] image(s) to #vc-fx"}],
    )


class FrameInput(BaseModel):
    """One straight-RGBA sRGB frame handed to the browser backend."""

    model_config = {"frozen": True}

    rgba: bytes
    width: int
    height: int
    fps_num: int = 30
    fps_den: int = 1


class FrameEffectSpec(BaseModel):
    """Everything one deterministic browser effect frame needs."""

    model_config = {"frozen": True}

    frame: FrameInput
    #: Inline author JS installing ``window.VidCraftFx.render(progress)``.
    author_js: str
    #: Progress value forwarded to the author hook (effect intensity).
    progress: float = 0.0
    #: Extra author data exposed as ``window.__VCM_PROPS__`` (the reserved
    #: ``progress`` key always wins). Must be JSON-serializable; part of the
    #: frame cache key. Added in W6-02 so H3 timeline props reach the hook.
    props: dict[str, Any] = Field(default_factory=dict)
    seed: int = 0
    timeout_ms: int = 30000
    #: Explicit CPU escape hatch: a real ``fx.*`` registry id, used only
    #: when the browser path is unavailable or fails. ``None`` disables it.
    cpu_fallback: str | None = None


class FrameTransitionSpec(BaseModel):
    """Two RGBA frames plus progress for one deterministic wipe-style frame."""

    model_config = {"frozen": True}

    a: FrameInput
    b: FrameInput
    #: 0.0 = all A, 1.0 = all B.
    progress: float
    #: Inline author JS installing ``window.VidCraftFx.render(progress)``.
    author_js: str
    #: Extra author data exposed as ``window.__VCM_PROPS__`` (the reserved
    #: ``progress`` key always wins). Must be JSON-serializable; part of the
    #: frame cache key. Added in W6-02 so H3 timeline props reach the hook.
    props: dict[str, Any] = Field(default_factory=dict)
    seed: int = 0
    timeout_ms: int = 30000
    #: Explicit CPU escape hatch: a real ``tx.*`` registry id, used only
    #: when the browser path is unavailable or fails. ``None`` disables it.
    cpu_fallback: str | None = None


class FrameFxResult(BaseModel):
    """Validated browser (or explicit-CPU-fallback) frame output."""

    model_config = {"frozen": True}

    rgba: bytes
    png: bytes
    width: int
    height: int
    progress: float
    cache_hit: bool = False
    fallback_used: bool = False
    fallback_id: str | None = None
    source_sha256: str
    renderer_version: str = RENDERER_VERSION


_CACHE: dict[str, FrameFxResult] = {}


def clear_frame_fx_cache() -> int:
    """Drop all cached frame-fx outputs; returns the entries removed."""
    removed = len(_CACHE)
    _CACHE.clear()
    return removed


# ------------------------------------------------------------- validation


def _check_dims(width: int, height: int) -> None:
    if (isinstance(width, bool) or isinstance(height, bool)
            or not isinstance(width, int) or not isinstance(height, int)
            or not (1 <= width <= MAX_DIMENSION)
            or not (1 <= height <= MAX_DIMENSION)):
        raise _schema(
            f"frame dims {width!r}x{height!r} must be integers in "
            f"1..{MAX_DIMENSION}",
            {"width": width, "height": height},
            f"fit frames to 1..{MAX_DIMENSION} px per side first")


def _check_timebase(fps_num: int, fps_den: int) -> None:
    sane = (isinstance(fps_num, int) and isinstance(fps_den, int)
            and not isinstance(fps_num, bool) and not isinstance(fps_den, bool)
            and 1 <= fps_num <= 1_000_000 and 1 <= fps_den <= 1_000_000)
    if not sane:
        raise _schema(
            f"timebase {fps_num!r}/{fps_den!r} is not a sane rational",
            {"fps_num": fps_num, "fps_den": fps_den},
            "use integer fps_num/fps_den in 1..1000000 (e.g. 30000/1001)")


def _check_progress(progress: float) -> None:
    if (isinstance(progress, bool) or not isinstance(progress, (int, float))
            or not 0.0 <= float(progress) <= 1.0):
        raise _schema(
            f"progress {progress!r} is outside [0, 1]",
            {"progress": progress},
            "progress runs 0.0 (all A) to 1.0 (all B)")


def _check_frame(frame: FrameInput, name: str) -> None:
    _check_dims(frame.width, frame.height)
    _check_timebase(frame.fps_num, frame.fps_den)
    expected = frame.width * frame.height * 4
    if expected > MAX_FRAME_BYTES:
        raise _schema(
            f"frame {name} needs {expected} bytes, over the "
            f"{MAX_FRAME_BYTES} cap",
            {"frame": name, "bytes": expected},
            "downscale before the frame-fx stage")
    if len(frame.rgba) != expected:
        raise _schema(
            f"frame {name} carries {len(frame.rgba)} bytes, expected "
            f"{expected} ({frame.width}x{frame.height}x4)",
            {"frame": name, "bytes": len(frame.rgba)},
            "pass row-major straight-RGBA sRGB bytes matching width/height")


def _check_author(author_js: str) -> None:
    if not isinstance(author_js, str) or not author_js.strip():
        raise _schema("author_js must be a non-empty string",
                      {"author_js": type(author_js).__name__},
                      "inline the author script defining "
                      "window.VidCraftFx.render")
    if len(author_js) > MAX_AUTHOR_CHARS:
        raise _schema(
            f"author_js is {len(author_js)} chars, over the "
            f"{MAX_AUTHOR_CHARS} cap",
            {"chars": len(author_js)},
            "keep the author hook small; stage footage as data URIs")
    if "</script" in author_js.lower():
        raise _schema("author_js must not contain a closing </script> tag",
                      {"author_js": f"{len(author_js)} chars"},
                      "inline one script body; split sources stay out of scope")


def _check_timeout(timeout_ms: int) -> None:
    if (isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int)
            or not 1 <= timeout_ms <= MAX_TIMEOUT_MS):
        raise _schema(
            f"timeout_ms {timeout_ms!r} must be an integer in "
            f"1..{MAX_TIMEOUT_MS}",
            {"timeout_ms": timeout_ms},
            "keep renders fast; raise the cap only for huge frames")


def _check_props(props: Any) -> dict[str, Any]:
    """Author params must be a JSON-serializable mapping (page-evaluated)."""
    if not isinstance(props, dict):
        raise _schema(
            f"props must be a mapping of JSON values, got "
            f"{type(props).__name__}",
            {"props": type(props).__name__},
            "pass JSON-safe author params or omit props")
    try:
        json.dumps(props, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise _schema(
            "props are not JSON-serializable: "
            + " ".join(str(exc).split())[:200],
            {"props": f"{len(props)} keys"},
            "pass JSON-safe author params (no bytes, sets or objects)") from None
    return props


def _check_cpu_fallback(fallback: str | None, kind: Literal["fx", "tx"]) -> None:
    if fallback is None:
        return
    registry = (_code_fx.EFFECTS if kind == "fx" else _code_fx.TRANSITIONS)
    if not isinstance(fallback, str) or fallback not in registry:
        raise err(
            "UNSUPPORTED",
            f"cpu_fallback {fallback!r} is not a registered "
            f"{kind}.* code effect",
            location={"cpu_fallback": fallback},
            details={"kind": kind},
            suggestions=[{"hint": f"use one of {sorted(registry)}"}],
        )


# ---------------------------------------------------------------- staging


_CONTRACT_STUB = """
<script>
window.VidCraft = {
  seek: function (frame) {
    window.__VCM_FRAME__ = frame | 0;
    var props = window.__VCM_PROPS__ || {};
    var p = (typeof props.progress === "number") ? props.progress : 0;
    if (!window.VidCraftFx ||
        typeof window.VidCraftFx.render !== "function") {
      throw new Error("window.VidCraftFx.render(progress) is not defined");
    }
    return window.VidCraftFx.render(p);
  }
};
</script>
"""

_CONTRACT_PROBE_JS = (
    "() => !!(window.VidCraftFx && "
    "typeof window.VidCraftFx.render === 'function')"
)


def _entry_html(width: int, height: int, slots: tuple[str, ...], author_js: str) -> str:
    imgs = "\n".join(
        f'<img id="vc-{slot}" data-vc-slot="{slot}" width="{width}" '
        f'height="{height}" alt="">' for slot in slots
    )
    return (
        "<!doctype html><html><head><meta charset=\"utf-8\">"
        f"<style>html,body{{margin:0;padding:0;width:{width}px;"
        f"height:{height}px;overflow:hidden;background:transparent}}"
        f"canvas{{display:block;width:{width}px;height:{height}px}}"
        f"img[data-vc-slot]{{position:absolute;visibility:hidden;width:{width}px;"
        f"height:{height}px}}</style>"
        + _CONTRACT_STUB + "</head><body>"
        + imgs
        + f'<canvas id="vc-fx" width="{width}" height="{height}"></canvas>'
        + "<script>\n" + author_js + "\n</script>"
        + "</body></html>"
    )


def _rgba_to_png(rgba: bytes, width: int, height: int) -> bytes:
    image = Image.frombytes("RGBA", (width, height), bytes(rgba))
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def _png_data_uri(png: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def _cache_key(kind: str, width: int, height: int, fps_num: int, fps_den: int,
               seed: int, progress: float, staged_entry: str,
               frame_shas: list[str],
               props: dict[str, Any] | None = None,
               isolation_report: dict[str, Any] | None = None) -> str:
    digest = hashlib.sha256()
    digest.update(CACHE_KEY_VERSION.encode("utf-8"))
    digest.update(f"|{kind}|{width}x{height}|{fps_num}/{fps_den}|".encode())
    digest.update(f"{seed}|{float(progress):.6f}|".encode("utf-8"))
    iso_enforced = int(bool((isolation_report or {}).get("enforced", False)))
    iso_mode = str((isolation_report or {}).get("mode", "unisolated"))
    digest.update(f"iso={iso_enforced}:{iso_mode}|".encode("utf-8"))
    digest.update(hashlib.sha256(staged_entry.encode("utf-8")).digest())
    props_json = json.dumps(props or {}, sort_keys=True, ensure_ascii=False,
                            separators=(",", ":"), default=str)
    digest.update(hashlib.sha256(props_json.encode("utf-8")).digest())
    for sha in frame_shas:
        digest.update(f"|{sha}".encode("utf-8"))
    return digest.hexdigest()


# ------------------------------------------------------------ cpu fallback


def cpu_effect_fallback(frame: FrameInput, effect_id: str) -> FrameFxResult:
    """Run a registered ``fx.*`` CPU effect on a frame (explicit fallback).

    Used when the browser path is unavailable and the caller named a real
    registry entry. Unknown ids raise ``UNSUPPORTED`` — never silent.
    """
    _check_frame(frame, "frame")
    _check_cpu_fallback(effect_id, "fx")
    assert effect_id is not None  # narrowed by _check_cpu_fallback
    image = Image.frombytes("RGBA", (frame.width, frame.height),
                            bytes(frame.rgba))
    out = _code_fx.apply_effect(effect_id, image, {})
    rgba = out.convert("RGBA").tobytes("raw", "RGBA")
    png = _rgba_to_png(rgba, frame.width, frame.height)
    return FrameFxResult(
        rgba=rgba, png=png, width=frame.width, height=frame.height,
        progress=0.0, fallback_used=True, fallback_id=effect_id,
        source_sha256=hashlib.sha256(frame.rgba).hexdigest(),
    )


def cpu_transition_fallback(a: FrameInput, b: FrameInput, progress: float,
                            transition_id: str) -> FrameFxResult:
    """Run a registered ``tx.*`` CPU transition (explicit fallback only)."""
    _check_frame(a, "a")
    _check_frame(b, "b")
    _check_progress(progress)
    if (a.width, a.height) != (b.width, b.height):
        raise _schema(
            f"A/B size mismatch {a.width}x{a.height} vs "
            f"{b.width}x{b.height}",
            {"a": [a.width, a.height], "b": [b.width, b.height]},
            "fit both inputs to one canvas first")
    _check_cpu_fallback(transition_id, "tx")
    assert transition_id is not None  # narrowed by _check_cpu_fallback
    img_a = Image.frombytes("RGBA", (a.width, a.height), bytes(a.rgba))
    img_b = Image.frombytes("RGBA", (b.width, b.height), bytes(b.rgba))
    out = _code_fx.apply_transition(transition_id, img_a, img_b,
                                    float(progress), {})
    rgba = out.convert("RGBA").tobytes("raw", "RGBA")
    png = _rgba_to_png(rgba, a.width, a.height)
    return FrameFxResult(
        rgba=rgba, png=png, width=a.width, height=a.height,
        progress=float(progress), fallback_used=True,
        fallback_id=transition_id,
        source_sha256=hashlib.sha256(a.rgba + b.rgba).hexdigest(),
    )


# ---------------------------------------------------------------- browser


def _resolve_fx_sandbox(
    sandbox: SandboxProfile | None,
    settings: Any,
) -> tuple[SandboxProfile | None, dict[str, Any]]:
    return enforce_browser_sandbox(sandbox, settings)


@contextmanager
def frame_fx_sequence(width: int, height: int, fps: Rational, author_js: str,
                      slots: tuple[str, ...], props: dict[str, Any],
                      *, seed: int = 0, timeout_ms: int = 30000,
                      sandbox: SandboxProfile | None = None,
                      settings: Any = None,
                      duration_frames: int = 1,
                      cancel: Callable[[], bool] | None = None
                      ) -> Iterator[Callable[[tuple[bytes, ...], float], FrameResult]]:
    """Reuse Chromium while isolating author state in a fresh context per frame."""
    _check_dims(width, height)
    _check_timebase(fps.num, fps.den)
    _check_author(author_js)
    _check_props(props)
    _check_timeout(timeout_ms)
    effective_sandbox, isolation_info = _resolve_fx_sandbox(sandbox, settings)
    if effective_sandbox is None:
        # ``None`` previously meant "re-resolve defaults" inside BrowserExecutor,
        # which could silently re-enable a sandbox under TRUSTED_LOCAL_ONLY or
        # an explicit helper="none" profile. Materialize the resolved
        # unisolated policy so the executor preserves it.
        policy = (isolation_info or {}).get("policy")
        if policy not in ("ISOLATION_REQUIRED", "ISOLATION_BEST_EFFORT",
                          "TRUSTED_LOCAL_ONLY"):
            policy = getattr(settings, "browser_isolation",
                             "ISOLATION_BEST_EFFORT")
        effective_sandbox = SandboxProfile(
            helper="none", policy=cast(IsolationPolicy, policy))
    effective_sandbox = scale_sandbox_for_frames(
        effective_sandbox, frames=duration_frames, width=width, height=height)
    document = _entry_html(width, height, slots, author_js)
    with tempfile.TemporaryDirectory(prefix="vidcraft-framefx-") as tmp:
        stage = Path(tmp)
        (stage / "entry.html").write_text(document, encoding="utf-8")
        with BrowserExecutor(stage, "entry.html", width=width, height=height,
                             fps=fps, seed=seed, timeout_ms=timeout_ms,
                             sandbox=effective_sandbox, cancel=cancel) as executor:
            rendered = False

            def render(frames: tuple[bytes, ...], progress: float) -> FrameResult:
                nonlocal rendered
                _check_progress(progress)
                try:
                    media = {slot: _png_data_uri(_rgba_to_png(rgba, width, height))
                             for slot, rgba in zip(slots, frames, strict=True)}
                    if rendered:
                        executor.reset_context()
                    rendered = True
                    if not executor.evaluate(_CONTRACT_PROBE_JS):
                        raise _contract_missing("no VidCraftFx.render function after page load")
                    result = executor.render(0, props={**props, "progress": progress}, media=media)
                except DomainError:
                    raise
                except Exception as exc:  # noqa: BLE001 - external browser fault
                    raise err("BROWSER_RENDER_FAILED",
                              "frame-fx render failed: " + " ".join(str(exc).split())[:400],
                              location={"stage": "frame-fx"}) from exc
                if result.png is None or (result.width, result.height) != (width, height):
                    raise err("BROWSER_RENDER_FAILED", "frame-fx capture has invalid dimensions or data",
                              location={"stage": "frame-fx"})
                return result

            yield render


def _run_browser(frames: dict[str, FrameInput], width: int, height: int,
                 fps_num: int, fps_den: int, seed: int, timeout_ms: int,
                 author_js: str, progress: float,
                 extra_props: dict[str, Any] | None = None,
                 sandbox: SandboxProfile | None = None,
                 settings: Any = None,
                 cancel: Callable[[], bool] | None = None) -> tuple[bytes, bytes, str]:
    """One-shot entry point shared by the frame effect and transition tools."""
    effective_sandbox, _ = _resolve_fx_sandbox(sandbox, settings)
    report = _runtime.probe_render()
    if not report.get("configured"):
        raise _needs_extra(str(report.get("reason", "not configured")))
    slots = tuple(frames)
    with frame_fx_sequence(width, height, Rational(num=fps_num, den=fps_den),
                           author_js, slots, extra_props or {},
                           seed=seed, timeout_ms=timeout_ms,
                           sandbox=effective_sandbox, settings=settings,
                           cancel=cancel) as render:
        result = render(tuple(frame.rgba for frame in frames.values()), progress)
    assert result.png is not None
    return result.rgba, result.png, _entry_html(width, height, slots, author_js)


def render_frame_effect(
    spec: FrameEffectSpec,
    sandbox: SandboxProfile | None = None,
    settings: Any = None,
    cancel: Callable[[], bool] | None = None,
) -> FrameFxResult:
    """Render one effect frame through managed Chromium (or explicit CPU)."""
    frame = spec.frame
    _check_frame(frame, "frame")
    _check_author(spec.author_js)
    _check_progress(spec.progress)
    _check_timeout(spec.timeout_ms)
    _check_cpu_fallback(spec.cpu_fallback, "fx")
    _check_props(spec.props)
    effective_sandbox, isolation_report = _resolve_fx_sandbox(sandbox, settings)

    staged_preview = _entry_html(frame.width, frame.height, ("a",), spec.author_js)
    key = _cache_key("effect", frame.width, frame.height,
                     frame.fps_num, frame.fps_den, spec.seed,
                     float(spec.progress), staged_preview,
                     [hashlib.sha256(frame.rgba).hexdigest()],
                     props=spec.props,
                     isolation_report=isolation_report)
    cached = _CACHE.get(key)
    if cached is not None:
        return cached.model_copy(update={"cache_hit": True})

    try:
        rgba, png, staged_entry = _run_browser(
            {"a": frame}, frame.width, frame.height,
            frame.fps_num, frame.fps_den, spec.seed, spec.timeout_ms,
            spec.author_js, float(spec.progress), extra_props=spec.props,
            sandbox=effective_sandbox, settings=settings, cancel=cancel)
    except DomainError as exc:
        if spec.cpu_fallback is None:
            raise
        code = exc.payload.get("code", "")
        if code not in ("NEEDS_EXTRA", "BROWSER_START_FAILED",
                        "BROWSER_LOAD_FAILED", "BROWSER_RENDER_FAILED"):
            raise
        # Explicit fallback only, always labeled in the result.
        assert spec.cpu_fallback is not None
        fallen = cpu_effect_fallback(frame, spec.cpu_fallback)
        return fallen.model_copy(update={"progress": float(spec.progress)})
    result = FrameFxResult(
        rgba=rgba, png=png, width=frame.width, height=frame.height,
        progress=float(spec.progress),
        source_sha256=hashlib.sha256(staged_entry.encode("utf-8")).hexdigest(),
    )
    _CACHE[key] = result
    return result


def render_frame_transition(
    spec: FrameTransitionSpec,
    sandbox: SandboxProfile | None = None,
    settings: Any = None,
    cancel: Callable[[], bool] | None = None,
) -> FrameFxResult:
    """Render one A/B transition frame through managed Chromium (or CPU)."""
    _check_frame(spec.a, "a")
    _check_frame(spec.b, "b")
    _check_author(spec.author_js)
    _check_progress(spec.progress)
    _check_timeout(spec.timeout_ms)
    _check_cpu_fallback(spec.cpu_fallback, "tx")
    _check_props(spec.props)
    if (spec.a.width, spec.a.height) != (spec.b.width, spec.b.height):
        raise _schema(
            f"A/B size mismatch {spec.a.width}x{spec.a.height} vs "
            f"{spec.b.width}x{spec.b.height}",
            {"a": [spec.a.width, spec.a.height],
             "b": [spec.b.width, spec.b.height]},
            "fit both inputs to one canvas first")
    if (spec.a.fps_num, spec.a.fps_den) != (spec.b.fps_num, spec.b.fps_den):
        raise _schema(
            f"A/B timebase mismatch {spec.a.fps_num}/{spec.a.fps_den} vs "
            f"{spec.b.fps_num}/{spec.b.fps_den}",
            {"a": [spec.a.fps_num, spec.a.fps_den],
             "b": [spec.b.fps_num, spec.b.fps_den]},
            "retime both inputs to one rational timebase first")
    effective_sandbox, isolation_report = _resolve_fx_sandbox(sandbox, settings)

    width, height = spec.a.width, spec.a.height
    staged_preview = _entry_html(width, height, ("a", "b"), spec.author_js)
    key = _cache_key("transition", width, height,
                     spec.a.fps_num, spec.a.fps_den, spec.seed,
                     float(spec.progress), staged_preview,
                     [hashlib.sha256(spec.a.rgba).hexdigest(),
                      hashlib.sha256(spec.b.rgba).hexdigest()],
                     props=spec.props,
                     isolation_report=isolation_report)
    cached = _CACHE.get(key)
    if cached is not None:
        return cached.model_copy(update={"cache_hit": True})

    try:
        rgba, png, staged_entry = _run_browser(
            {"a": spec.a, "b": spec.b}, width, height,
            spec.a.fps_num, spec.a.fps_den, spec.seed, spec.timeout_ms,
            spec.author_js, float(spec.progress), extra_props=spec.props,
            sandbox=effective_sandbox, settings=settings, cancel=cancel)
    except DomainError as exc:
        if spec.cpu_fallback is None:
            raise
        code = exc.payload.get("code", "")
        if code not in ("NEEDS_EXTRA", "BROWSER_START_FAILED",
                        "BROWSER_LOAD_FAILED", "BROWSER_RENDER_FAILED"):
            raise
        assert spec.cpu_fallback is not None
        return cpu_transition_fallback(spec.a, spec.b, float(spec.progress),
                                       spec.cpu_fallback)
    result = FrameFxResult(
        rgba=rgba, png=png, width=width, height=height,
        progress=float(spec.progress),
        source_sha256=hashlib.sha256(staged_entry.encode("utf-8")).hexdigest(),
    )
    _CACHE[key] = result
    return result

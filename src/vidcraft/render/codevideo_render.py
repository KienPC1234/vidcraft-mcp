"""Pre-render trusted VCM clips into ordinary video assets (H1/H2/H3).

Three hybrid slices share one trust posture and one replacement mechanism;
they differ only in what the managed Chromium executes:

* H1 overlay (``scene``/``overlay``/``title``/…): transparent module output
  is rendered frame-by-frame with the managed Chromium executor, encoded
  losslessly to a QTRLE alpha movie, and handed to the existing FFmpeg
  compositor as an ordinary overlay asset. Raw footage stays on V1.
* H2 media slots: a trusted module on an overlay track composites
  host-decoded footage (``video_slot``/``image_slot`` media bindings reach
  the page as data URIs only) and is likewise replaced by an alpha movie.
* H3 frame input (``effect``/``transition``): the module's inline author
  script (``window.VidCraftFx.render(progress)``) runs once per project
  frame over host-decoded RGBA input frame(s) — exactly one bound
  ``video_frame`` input port for ``effect``, exactly two (manifest order,
  conventionally ``a_frame``/``b_frame``) for ``transition`` with
  ``progress = local_frame / (duration - 1)`` — and the opaque frames are
  encoded to H.264 and handed back as an ordinary video asset.

The MCP render tools therefore never ask the user to pre-render a
composition by hand.

Determinism and timing
----------------------
The timeline clock stays rational. For H1/H2 ``clip.src_in`` /
``duration_frames`` are project frames, so split/trim move the module window
exactly like any other clip. For project frame ``i`` in the clip the
composition-local frame is::

    local_frame = floor((clip.src_in + i) * comp_fps / project_fps)

``floor`` is the single rational rounding from plan v3.6 §3.3; both rates are
integer rationals from the manifest/project timebase. The browser is seeked by
that local frame and captured at the project canvas size, so the overlay
composites 1:1 before any timeline transform. H3 has no module timeline:
input footage is decoded host-side from the clip's ``src_in`` offset (one
frame per project frame, same clock as H2 slots) and the author hook is
driven by the clip-local progress above, so trims move inputs and the mix
together.

Security and trust
------------------
Only a package whose exact ZIP SHA-256 is approved in the :class:`TrustStore`
is extracted and executed. The archive is copied into the cache while being
hashed, and the copy (not the mutable original) is what gets extracted, so a
package swapped between inspection and extraction cannot run under an
approved hash. H3 inherits the H1/H2 posture: the author script is read from
the verified composition copy, footage is decoded host-side by FFmpeg (raw
bytes never cross into JS except as staged PNG data URIs), and every frame
renders in managed Chromium with ``allow_network=False``. A missing module,
browser or trust approval raises the domain envelope instead of falling back
to a black/placeholder frame, and no silent CPU fallback is ever invented:
``cpu_fallback`` stays an explicit, labeled opt-in inside
:mod:`vidcraft.render.vcm_frame_fx`.

Caching
-------
H1/H2 overlays are keyed by module hash + entrypoint + props + local frame
range + canvas + fps + renderer version and stored under::

    <workspace>/cache/render/vcm/<key>/overlay.mov
    <workspace>/cache/render/vcm/<key>/meta.json

H3 frame-input outputs use a separate namespace and filename (they are opaque
H.264, never alpha movies)::

    <workspace>/cache/render/vcm/<key>/fx.mp4
    <workspace>/cache/render/vcm/<key>/meta.json

The H3 key commits to module hash + entry file + entrypoint + props + bound
media digests + ``src_in`` + clip frame list + canvas + fps + the author
source hash, so a props edit, rebinding, trim or module change misses while
an unchanged clip reuses the exact opaque bytes without starting a browser.
Cache entries contain no host paths and are safe to delete.

Known limits
------------
* H1/H2 composite transparent module output over raw footage. Premultiplied
  alpha and non-sRGB canvases are rejected as ``UNSUPPORTED`` instead of
  being rendered wrong.
* A VCM clip is intended for an overlay track. On a plain video track the
  alpha movie decodes over black, which is correct for an opaque scene but
  not a substitute for slot compositing.
* H3 transition clips bind two assets to their own frame ports by default.
  A role=``transition`` VCM clip with no manual bindings on an overlay
  track whose window exactly covers a timeline transition's overlap
  consumes that transition instead: the host decodes the neighbors' tail
  and head, the module blends them, and prepare swaps the fold for the
  opaque output (single transition per clip; shared-clip overlaps stay
  ``UNSUPPORTED``). Neighbor sides may carry a *static placement*
  (``mode`` fill/fit, numeric ``x``/``y`` pan, ``scale``/``scale_x``/
  ``scale_y`` zoom, ``flip``) baked host-side with the v1 fill/fit
  geometry before staging; every other styling (effects, masks, motion,
  speed, rotation, deinterlace, tonemap, expression pans) stays
  ``UNSUPPORTED`` with a typed reason.
* H3 outputs are opaque: staged straight-alpha sRGB captures are flattened
  by the yuv420p encode, so the compositor treats the result as ordinary
  footage (``alpha: False``). Data props are validated and keyed, and reach
  the author hook as ``window.__VCM_PROPS__``; the canvas stays
  straight-alpha sRGB throughout.
* Overlay transform (x/y/scale/flip, normal blend) and x/y/scale/opacity
  motion are applied by the existing compositor. Clip speed, speed curves,
  effects, static EQ, grade motion (brightness/contrast/saturation), tracked
  masks, fades, rotation/axis scales and non-normal blend modes have no safe
  alpha-overlay implementation, so preflight blocks them on VCM clips rather
  than silently ignoring or corrupting the alpha plane.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import shutil
import tempfile
from fractions import Fraction
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from PIL import Image

from vidcraft.codevideo.build import requires_toolchain
from vidcraft.codevideo.package import build_package, extract_package, inspect_package
from vidcraft.codevideo.runtime import probe_render
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.errors import DomainError, err
from vidcraft.domain.models import Project
from vidcraft.render import ffmpeg_backend
from vidcraft.render.browser_executor import BrowserExecutor, Rational
from vidcraft.render.cache_keys import hash_key
from vidcraft.render.vcm_frame_fx import (
    FrameEffectSpec,
    FrameInput,
    FrameTransitionSpec,
    render_frame_effect,
    render_frame_transition,
)
from vidcraft.settings import Settings, is_path_allowed

__all__ = ["prepare_codevideo_project"]

#: Bump when the browser/encoder pipeline changes enough to invalidate cached
#: alpha movies.  Part of every H1/H2 overlay cache key.
RENDERER_VERSION = "vidcraft-codevideo-render/2"

#: Bump when the frame-input staging/encode pipeline changes enough to
#: invalidate cached H3 outputs.  Part of every H3 cache key; separate from
#: RENDERER_VERSION so opaque H.264 caches never collide with alpha movies.
#: /2 adds neighbor-consumed timeline transitions (auto-bound A/B windows
#: keyed separately from manually bound ports).
FX_RENDERER_VERSION = "vidcraft-codevideo-framefx/2"

#: Executor advertised for pixel-input roles (managed Chromium frame loop,
#: ``allow_network=False``; see :mod:`vidcraft.render.vcm_frame_fx`).
FRAME_FX_EXECUTOR = "frame-fx"

#: Roles executed by the H3 frame-input pipeline. ``effect`` needs exactly
#: one bound ``video_frame`` input port; ``transition`` needs exactly two,
#: bound in manifest declaration order (conventionally ``a_frame`` then
#: ``b_frame`` — the order is the contract, not the names).
FRAME_FX_ROLES = frozenset({"effect", "transition"})

#: Typed entrypoint roles and the executor that can run them (plan v3.6 §2.3,
#: §8). Only roles with a real executor are advertised. Overlay roles use
#: ``browser`` (H1/H2: Chromium frame seek + QTRLE alpha); pixel-input roles
#: use ``frame-fx`` (H3: host-decoded RGBA staged per frame, opaque H.264
#: out). Unknown roles map to ``None`` and stay ``UNSUPPORTED``.
ROLE_EXECUTORS: dict[str, str | None] = {
    "scene": "browser",
    "video_source": "browser",
    "overlay": "browser",
    "title": "browser",
    "generator": "browser",
    "composition": "browser",
    "audio_visualizer": "browser",
    "effect": FRAME_FX_EXECUTOR,
    "transition": FRAME_FX_EXECUTOR,
}

#: Input port types satisfied by entrypoint ``props`` (plain JSON values).
_DATA_PORT_TYPES = frozenset(
    {"text", "scalar", "vector2", "color", "signal_track", "audio_samples"}
)

#: Input port types satisfied by media bindings (project assets), never props.
_FRAME_PORT_TYPES = frozenset({"video_frame", "frame_sequence", "mask_frame"})

_OVERLAY_FILE = "overlay.mov"
_FX_FILE = "fx.mp4"
_META_FILE = "meta.json"
_FRAME_PATTERN = "frame_%06d.png"


def supported_roles() -> list[str]:
    """Roles with a real executor (advertised); the rest stay experimental."""
    return sorted(role for role, executor in ROLE_EXECUTORS.items()
                  if executor is not None)


def role_capability(role: str | object) -> dict[str, object]:
    """Describe what the renderer can honestly do with an entrypoint role.

    Returns ``{"role", "advertised", "executor", "reason"}``. Unknown roles
    are never advertised. Overlay roles render through ``browser``;
    ``effect``/``transition`` render through ``frame-fx`` (managed Chromium
    frame loop, ``allow_network=False``) and only with their binding
    contract: exactly one bound ``video_frame`` input port for ``effect``,
    exactly two (manifest order) for ``transition`` — or, for
    ``transition`` with no manual bindings, one timeline transition whose
    overlap window the overlay clip exactly covers (neighbors auto-bound).
    """
    name = str(getattr(role, "value", role))
    executor = ROLE_EXECUTORS.get(name)
    if executor is None:
        if name in ROLE_EXECUTORS:
            reason = (
                f"role {name!r} needs a frame-input backend (upstream A/B "
                "frames on the GPU), which is not implemented yet"
            )
        else:
            reason = f"role {name!r} is not a known composition role"
        return {"role": name, "advertised": False, "executor": None,
                "reason": reason}
    if name in FRAME_FX_ROLES:
        need = ("exactly one bound video_frame input port"
                if name == "effect" else
                "exactly two bound video_frame input ports in manifest "
                "order (A/B mix 0->1 across the clip)")
        extra = ("; without manual bindings the clip must exactly cover "
                 "one timeline transition overlap (neighbors auto-bound; "
                 "static side placement (mode/x/y/scale/flip) bakes "
                 "host-side, other styling stays v1)"
                 if name == "transition" else "")
        return {
            "role": name,
            "advertised": True,
            "executor": executor,
            "reason": (f"role {name!r} renders through the frame-fx input "
                       f"pipeline (managed Chromium, allow_network=False): "
                       f"{need}; straight-alpha sRGB in, opaque H.264 out"
                       f"{extra}"),
        }
    return {"role": name, "advertised": True, "executor": executor,
            "reason": f"role {name!r} renders through the {executor} overlay path"}


# --------------------------------------------------------------------- errors


def _unsupported_bindings(clip_id: str, ports: list[str]) -> DomainError:
    return err(
        "UNSUPPORTED",
        f"VCM clip {clip_id!r} uses media bindings/video slots "
        f"({', '.join(ports) or 'unnamed'}); the hybrid render path only "
        "composites transparent module output and does not host raw footage "
        "inside a composition yet",
        location={"clip_id": clip_id, "ports": ports},
        details={"reason": "vcm_media_bindings_unimplemented", "ports": ports},
        suggestions=[
            {"action": "remove_vcm_binding", "clip_id": clip_id,
             "reason": "render the slot host in a later VideoSlot/compiler slice"},
        ],
    )


def _needs_extra(reason: object) -> DomainError:
    text = " ".join(str(reason).split())[:400]
    return err(
        "NEEDS_EXTRA",
        "rendering a VCM overlay needs the managed Chromium browser: " + text,
        location={"stage": "codevideo"},
        details={"stage": "render", "reason": text},
        suggestions=[
            {"action": "install_playwright_chromium",
             "reason": "run `playwright install chromium`; VIDCraft never uses "
                       "the host chromium/chrome on PATH and never downloads a "
                       "browser during render"},
            {"action": "install_os_sandbox",
             "reason": "provide bubblewrap/nsjail on Linux or sandbox-exec on "
                       "macOS before running untrusted compositions"},
        ],
    )


def _module_missing(module_id: str, module_hash: str) -> DomainError:
    return err(
        "VCM_MODULE_MISSING",
        f"no .vcm package under .vidcraft/modules matches {module_id!r} "
        f"({module_hash}); build/import the module and pin its hash",
        location={"module_id": module_id, "module_hash": module_hash},
        details={"module_id": module_id, "module_hash": module_hash},
        suggestions=[
            {"action": "codevideo build", "module_id": module_id},
            {"action": "codevideo list"},
        ],
    )


def _module_untrusted(module_id: str, sha256: str) -> DomainError:
    return err(
        "VCM_UNTRUSTED",
        f"VCM package {module_id!r} (sha256 {sha256}) is not trusted; hybrid "
        "overlay rendering only executes hashes approved in the local trust store",
        location={"module_id": module_id, "sha256": sha256},
        details={"module_id": module_id, "sha256": sha256},
        suggestions=[
            {"action": "codevideo trust_request", "sha256": sha256},
            {"action": "run: vidcraft codevideo trust <hash>"},
        ],
    )


def _package_changed(expected: str, actual: str) -> DomainError:
    return err(
        "VCM_UNTRUSTED",
        "the VCM package changed between inspection and extraction; refusing "
        f"to execute bytes with sha256 {actual} under approved hash {expected}",
        location={"expected_sha256": expected, "actual_sha256": actual},
        details={"expected_sha256": expected, "actual_sha256": actual,
                 "reason": "package_changed_after_inspection"},
        suggestions=[
            {"action": "codevideo validate"},
            {"action": "run: vidcraft codevideo trust <hash>"},
        ],
    )


def _entrypoint_missing(module_id: str, entrypoint: str,
                        available: list[str]) -> DomainError:
    return err(
        "VCM_ENTRYPOINT_MISSING",
        f"entrypoint {entrypoint!r} does not exist in VCM module {module_id!r}",
        location={"module_id": module_id, "entrypoint": entrypoint},
        details={"module_id": module_id, "entrypoint": entrypoint,
                 "available": available},
        suggestions=[
            {"action": "codevideo describe", "module_id": module_id},
            {"hint": "use one of the entrypoint ids returned by describe"},
        ],
    )


def _frame_range_outside(clip_id: str, first: int, last: int,
                         duration_frames: int,
                         module_id: str) -> DomainError:
    return err(
        "VCM_FRAME_RANGE",
        f"VCM clip {clip_id!r} maps to local frames {first}..{last}, outside "
        f"module {module_id!r} duration of {duration_frames} frames",
        location={"clip_id": clip_id, "module_id": module_id,
                  "local_frame_range": [first, last],
                  "duration_frames": duration_frames},
        details={"clip_id": clip_id, "module_id": module_id,
                 "first_frame": first, "last_frame": last,
                 "duration_frames": duration_frames},
        suggestions=[
            {"hint": "trim the clip, lower src_in, or rebuild the module longer"},
            {"action": "codevideo describe", "module_id": module_id},
        ],
    )


def check_required_props(
    entrypoint: Any,
    props: dict[str, Any],
    *,
    clip_id: str,
) -> None:
    """Type-check required data ports against entrypoint ``props``.

    Required ``text``/``scalar``/``vector2``/``color``/``signal_track``/
    ``audio_samples`` input ports must be present in ``props``; a missing one
    is ``PORT_MISMATCH``. Frame ports (``video_frame``/``frame_sequence``/
    ``mask_frame``) are satisfied by clip bindings to project assets, never
    props, so they are skipped here (each render path validates its own
    binding contract separately as ``UNSUPPORTED``/``MISSING_BINDING``).
    """
    given = dict(props or {})
    missing = sorted(
        port.name
        for port in (entrypoint.input_ports or [])
        if port.required
        and str(getattr(port.type, "value", port.type)) in _DATA_PORT_TYPES
        and port.name not in given
    )
    if missing:
        raise err(
            "PORT_MISMATCH",
            f"VCM clip {clip_id!r} entrypoint {entrypoint.id!r} is missing "
            f"required props: {', '.join(missing)}",
            location={"clip_id": clip_id, "entrypoint": entrypoint.id,
                      "ports": missing},
            details={"clip_id": clip_id, "entrypoint": entrypoint.id,
                     "missing": missing, "reason": "missing_required_props"},
            suggestions=[
                {"action": "set_vcm_props", "clip_id": clip_id,
                 "reason": "provide the required props or pick another entrypoint"},
            ],
        )


def _required_frame_ports(entrypoint: Any) -> list[str]:
    """Required frame-input port names in manifest declaration order.

    Frame ports (``video_frame``/``frame_sequence``/``mask_frame``) are
    satisfied by clip bindings to project assets, never by ``props``. Order
    is the manifest order: for ``transition`` the first port supplies the A
    frames and the second the B frames.
    """
    return [
        port.name for port in (entrypoint.input_ports or [])
        if port.required and str(getattr(port.type, "value", port.type))
        in _FRAME_PORT_TYPES
    ]


def _check_canvas_contract(manifest: Any, entrypoint: Any,
                           *, clip_id: str) -> None:
    """Shared H1/H3 canvas gate: straight-alpha sRGB only (typed)."""
    if manifest.canvas.alpha_mode == "premultiplied":
        raise _unsupported_contract(
            clip_id,
            "premultiplied alpha output is not converted to the straight "
            "alpha contract yet",
            {"alpha_mode": manifest.canvas.alpha_mode},
        )
    if manifest.canvas.color_space != "srgb":
        raise _unsupported_contract(
            clip_id,
            f"canvas color_space {manifest.canvas.color_space!r} is not "
            "converted to sRGB before compositing",
            {"color_space": manifest.canvas.color_space},
        )


def _frame_fx_arity(role: str) -> int:
    """Required frame-input count: 1 for ``effect``, 2 for ``transition``."""
    return 1 if role == "effect" else 2


def validate_entrypoint_contract(
    manifest: Any,
    entrypoint: Any,
    *,
    clip_id: str,
) -> None:
    """Reject entrypoints no executor can run (typed, never silent).

    Only roles with an executor (see :func:`role_capability`) pass; the
    entrypoint must expose a ``video_frame`` output and the canvas must be
    straight-alpha sRGB. Overlay roles take no required frame inputs (the
    H1 path composites transparent module output). Pixel-input roles take a
    fixed count instead: exactly one required frame input for ``effect``,
    exactly two for ``transition``. A transition clip with no manual
    bindings is resolved at prepare time against the timeline (neighbor
    auto-bind); anything else unmatched is ``UNSUPPORTED`` with a reason
    naming the gap, so callers never have to guess which contract failed.
    """
    role = str(getattr(getattr(entrypoint, "role", ""), "value",
                       getattr(entrypoint, "role", "")))
    output_types = {
        str(getattr(port.type, "value", port.type))
        for port in entrypoint.output_ports
    }
    if "video_frame" not in output_types:
        raise _unsupported_contract(
            clip_id,
            f"entrypoint {entrypoint.id!r} has no video_frame output "
            f"(got {sorted(output_types) or 'none'})",
            {"entrypoint": entrypoint.id, "output_types": sorted(output_types)},
        )
    frame_ports = _required_frame_ports(entrypoint)
    if role in FRAME_FX_ROLES:
        need = _frame_fx_arity(role)
        if len(frame_ports) != need:
            raise _unsupported_fx_contract(
                clip_id,
                f"entrypoint {entrypoint.id!r} role {role!r} needs exactly "
                f"{need} required video_frame input(s), got "
                f"{len(frame_ports)} ({', '.join(frame_ports) or 'none'})",
                {"entrypoint": entrypoint.id, "role": role,
                 "frame_ports": frame_ports, "need": need},
            )
        _check_canvas_contract(manifest, entrypoint, clip_id=clip_id)
        return
    capability = role_capability(getattr(entrypoint, "role", ""))
    if not capability["advertised"]:
        raise _unsupported_contract(
            clip_id,
            f"entrypoint role {capability['role']!r} needs an upstream frame "
            "input, which H1 cannot provide",
            {"entrypoint": entrypoint.id, "role": capability["role"]},
        )
    frame_inputs = sorted(frame_ports)
    if frame_inputs:
        raise _unsupported_contract(
            clip_id,
            "required frame inputs are not available in the H1 overlay "
            f"path ({', '.join(frame_inputs)})",
            {"entrypoint": entrypoint.id, "ports": frame_inputs},
        )
    _check_canvas_contract(manifest, entrypoint, clip_id=clip_id)


def _unsupported_fx_contract(clip_id: str, reason: str,
                               details: dict | None = None) -> DomainError:
    return err(
        "UNSUPPORTED",
        f"VCM clip {clip_id!r} cannot render through the H3 frame-input path: {reason}",
        location={"clip_id": clip_id},
        details={"reason": reason, **(details or {})},
        suggestions=[
            {"hint": "bind exactly one video_frame input for effect (two, in "
                     "manifest order, for transition) to project assets, keep "
                     "the canvas straight-alpha sRGB, and run the module "
                     "offline; timeline crossfades across neighboring clips "
                     "are a follow-up, not a binding"},
        ],
    )


def _unsupported_contract(clip_id: str, reason: str,
                          details: dict | None = None) -> DomainError:
    return err(
        "UNSUPPORTED",
        f"VCM clip {clip_id!r} cannot render through the H1 overlay path: {reason}",
        location={"clip_id": clip_id},
        details={"reason": reason, **(details or {})},
        suggestions=[
            {"hint": "render a straight-alpha, sRGB video_frame overlay without "
                     "media bindings or frame inputs"},
        ],
    )


# ------------------------------------------------------------------ helpers


def _hash_hex(value: str) -> str:
    """Lowercase 64-hex form of ``sha256:<hex>``/``<hex>``; invalid -> ''."""
    raw = str(value or "").strip().lower()
    if raw.startswith("sha256:"):
        raw = raw[len("sha256:"):]
    if len(raw) == 64 and all(ch in "0123456789abcdef" for ch in raw):
        return raw
    return ""


def _local_frame(index: int, src_in: int, comp_fps: Fraction,
                 project_fps: Fraction) -> int:
    """``floor((src_in + i) * comp_fps / project_fps)`` with one rounding.

    ``src_in`` is a project-frame offset, so trimming or splitting a VCM clip
    in the timeline moves the module window by exactly the same project time.
    """
    value = Fraction(src_in + index) * comp_fps / project_fps
    return value.numerator // value.denominator


def _cache_key(module_hash: str, entry: str, entrypoint: str, props: dict,
               frames: list[int], width: int, height: int,
               comp_fps: Fraction, project_fps: Fraction,
               media: dict | None = None) -> str:
    # The exact local frame list (not just min/max) is hashed so two different
    # sampling windows can never share an alpha movie. Bound media digests are
    # part of the key: rebinding or re-ingesting an asset invalidates frames.
    return hash_key(
        "vcm_alpha_overlay",
        RENDERER_VERSION,
        module_hash,
        entry,
        entrypoint,
        props,
        frames,
        width,
        height,
        f"{comp_fps.numerator}/{comp_fps.denominator}",
        f"{project_fps.numerator}/{project_fps.denominator}",
        media or {},
    )


def _cache_root(s: Settings) -> Path:
    return s.shared_cache_dir / "render" / "vcm"


def _cached_overlay(cache_dir: Path, key: str) -> Path | None:
    """Return a validated cached alpha movie, never a partial/stale entry."""
    overlay = cache_dir / _OVERLAY_FILE
    meta_path = cache_dir / _META_FILE
    try:
        if overlay.is_symlink() or not overlay.is_file() or overlay.stat().st_size <= 0:
            return None
        if meta_path.is_symlink() or not meta_path.is_file():
            return None
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return None
    if not isinstance(meta, dict) or meta.get("key") != key:
        return None
    return overlay


def _write_meta(path: Path, key: str, *, module_id: str, module_hash: str,
                entry: str, entrypoint: str, props: dict, first_frame: int,
                last_frame: int, count: int, width: int, height: int,
                comp_fps: Fraction, project_fps: Fraction) -> None:
    """Write a small, host-path-free cache record (UTF-8, stable order)."""
    payload = {
        "key": key,
        "renderer_version": RENDERER_VERSION,
        "module_id": module_id,
        "module_hash": module_hash,
        "entry": entry,
        "entrypoint": entrypoint,
        "props": props,
        "local_frame_range": [first_frame, last_frame],
        "frames": count,
        "canvas": [width, height],
        "composition_fps": f"{comp_fps.numerator}/{comp_fps.denominator}",
        "project_fps": f"{project_fps.numerator}/{project_fps.denominator}",
        "codec": "qtrle",
        "pix_fmt": "argb",
        "alpha": True,
    }
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, sort_keys=True, ensure_ascii=False, indent=2)
        handle.write("\n")


def _package_matches(package: Path, module_id: str, module_hash: str) -> dict | None:
    """Inspect a package and return its info only on an exact id+hash match."""
    try:
        info = inspect_package(package)
    except Exception:  # noqa: BLE001 - a broken neighbour never hides a good one
        return None
    manifest = info.get("manifest")
    if manifest is None or manifest.id != module_id:
        return None
    if _hash_hex(info.get("sha256", "")) != module_hash:
        return None
    return info


def _locate_module(s: Settings, project: Project, module_id: str,
                   module_hash: str) -> tuple[Path, dict, tempfile.TemporaryDirectory | None]:
    """Find the matching package under ``<project>/.vidcraft/modules``.

    Packages are inspected as-is.  A plain source directory (no TS/JSX, no
    bundler config/build script) is copy-built into a throwaway ``.vcm`` and
    inspected with the same rules.  The returned temporary directory, when not
    ``None``, stays alive until the caller has extracted the built package.
    """
    modules = s.project_dir(project.project_id) / ".vidcraft" / "modules"
    if not modules.is_dir():
        raise _module_missing(module_id, module_hash)

    entries = []
    for entry in sorted(modules.iterdir(), key=lambda item: item.name):
        if entry.name.startswith(".") or entry.is_symlink():
            continue
        if not is_path_allowed(s, entry):
            continue
        entries.append(entry)

    for entry in entries:
        if entry.is_file() and entry.suffix.lower() == ".vcm":
            info = _package_matches(entry, module_id, module_hash)
            if info is not None:
                return entry, info, None

    for entry in entries:
        if not entry.is_dir() or not (entry / "manifest.json").is_file():
            continue
        try:
            if requires_toolchain(entry):
                continue
        except Exception:  # noqa: BLE001 - an unreadable source is just a miss
            continue
        temp = tempfile.TemporaryDirectory(prefix="vidcraft-vcm-render-")
        built = Path(temp.name) / f"{entry.name or 'module'}.vcm"
        try:
            build_package(entry, built)
        except Exception:  # noqa: BLE001 - broken source, keep scanning
            temp.cleanup()
            continue
        info = _package_matches(built, module_id, module_hash)
        if info is not None:
            return built, info, temp
        temp.cleanup()

    raise _module_missing(module_id, module_hash)


def _copy_verified(package: Path, target: Path, expected_sha: str) -> None:
    """Copy ``package`` to ``target`` while hashing; reject changed bytes."""
    digest = hashlib.sha256()
    try:
        with package.open("rb") as src, target.open("wb") as dst:
            while True:
                chunk = src.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
                dst.write(chunk)
    except OSError as exc:
        raise err(
            "VCM_MODULE_MISSING",
            f"the VCM package disappeared before it could be extracted: {exc}",
            location={"sha256": expected_sha},
            details={"sha256": expected_sha, "reason": str(exc)},
        ) from exc
    actual = digest.hexdigest()
    if actual != expected_sha:
        raise _package_changed(expected_sha, actual)


def _composition_dir(s: Settings, package: Path, package_sha: str) -> Path:
    """Extract a trusted package once and reuse the verified composition tree.

    The archive is first copied into the cache while its SHA-256 is computed.
    Only that immutable copy is extracted, so swapping the source file between
    the trust check and extraction cannot execute unapproved bytes.
    """
    target = _cache_root(s) / package_sha / "composition"
    if (target / "manifest.json").is_file():
        return target
    cache_root = _cache_root(s)
    cache_root.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".composition-", dir=cache_root))
    try:
        verified = staging / "package.vcm"
        _copy_verified(package, verified, package_sha)
        composition = staging / "composition"
        extract_package(verified, composition)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        composition.replace(target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return target


def _data_uri(path: Path) -> str:
    import base64
    import mimetypes

    mime = mimetypes.guess_type(str(path))[0] or "image/png"
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def _slot_start_sec(src_in: int, project_fps: Fraction,
                    asset_info: dict | None = None) -> Fraction:
    """Clip source offset in exact source seconds for a bound video slot.

    Uses the stamped asset rate (``fps_num``/``fps_den`` off the asset
    manifest — the same field names ``_stamp_src_rates`` copies onto clips)
    when it is usable, so a trimmed module clip starts the bound footage at
    the same source moment on mixed-rate timelines. Missing/invalid stamps
    fall back to ``src_in / project fps`` — byte-identical to before.
    """
    try:
        info = asset_info or {}
        n = int(info.get("fps_num") or 0)
        d = int(info.get("fps_den") or 0)
    except (TypeError, ValueError):
        n, d = 0, 0
    if n > 0 and d > 0:
        return Fraction(int(src_in), 1) / Fraction(n, d)
    return Fraction(int(src_in), 1) / project_fps


def _extract_slot_frames(s: Settings, asset: Path, duration: int,
                         project_fps: Fraction, out_dir: Path,
                         start_sec: Fraction | None = None) -> list[Path]:
    """Decode one frame per project frame for a bound video slot (FFmpeg).

    Decoding stays on the host: JavaScript only receives PNG data URIs.
    One batched ``fps`` filter run, never one process per frame. ``start_sec``
    is the clip's source offset in seconds (stamped asset rate when known,
    else ``src_in / project fps`` — see :func:`_slot_start_sec`), so a
    trimmed module clip starts the bound footage at the same moment.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    pattern = out_dir / "slot_%06d.png"
    rate = f"{project_fps.numerator}/{project_fps.denominator}"
    cmd = [s.ffmpeg_bin, "-y", "-v", "error"]
    if start_sec is not None and start_sec > 0:
        # ffmpeg wants decimal seconds, not a fraction: convert once here.
        cmd += ["-ss", f"{float(start_sec):.9f}"]
    cmd += [
        "-i", str(asset),
        "-vf", f"fps={rate}",
        "-frames:v", str(duration),
        "-start_number", "1",
        str(pattern),
    ]
    import subprocess

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=max(120, duration), shell=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise err("MEDIA", f"could not decode bound footage: {exc.__class__.__name__}",
                  location={"asset": asset.name}) from None
    if proc.returncode != 0:
        raise err("MEDIA", "bound footage decode failed: "
                  + (proc.stderr or "").strip().splitlines()[-1][:200],
                  location={"asset": asset.name})
    frames = sorted(out_dir.glob("slot_*.png"))
    if not frames:
        raise err("MEDIA", "bound footage produced no frames",
                  location={"asset": asset.name})
    # Clamp/loop the tail rather than inventing frames: short footage holds
    # its last decoded frame for the rest of the clip.
    while len(frames) < duration:
        frames.append(frames[-1])
    return frames[:duration]


def _render_alpha_overlay(
    s: Settings,
    composition: Path,
    entry: str,
    *,
    width: int,
    height: int,
    project_fps: Rational,
    frames: list[int],
    props: dict,
    out_dir: Path,
    media_frames: dict[str, list[Path]] | None = None,
) -> Path:
    """Render local frames sequentially and encode them to QTRLE alpha.

    ``media_frames`` maps a slot port to one image path per rendered frame
    (same order as ``frames``); each is inlined as a data URI and injected
    as ``window.__VCM_MEDIA__`` / ``<img data-vc-slot="port">``.
    """
    frame_dir = out_dir / "frames"
    frame_dir.mkdir(parents=True, exist_ok=True)
    executor = BrowserExecutor(
        composition,
        entry,
        width=width,
        height=height,
        fps=project_fps,
        seed=0,
    )
    try:
        executor.start()
        for index, local_frame in enumerate(frames):
            media = {}
            if media_frames:
                for port, paths in media_frames.items():
                    if paths:
                        media[port] = _data_uri(paths[min(index, len(paths) - 1)])
            result = executor.render(local_frame, props=props, media=media or None)
            if result.png is None:
                raise err(
                    "BROWSER_RENDER_FAILED",
                    f"frame {local_frame} did not produce a PNG capture",
                    location={"frame": local_frame},
                )
            (frame_dir / f"frame_{index:06d}.png").write_bytes(result.png)
    finally:
        executor.close()

    overlay = out_dir / _OVERLAY_FILE
    ffmpeg_backend.encode_alpha_png_sequence(
        s,
        frame_dir,
        _FRAME_PATTERN,
        project_fps.num,
        project_fps.den,
        overlay,
        timeout=max(600, len(frames) * 30),
    )
    return overlay


# ------------------------------------------------- H3 frame-input helpers


class _InlineScriptCollector(HTMLParser):
    """Collect inline (``src``-less) ``<script>`` bodies in document order."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._current: list[str] | None = None
        self.chunks: list[str] = []

    def handle_starttag(self, tag: str,
                        attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "script":
            names = {str(name).lower() for name, _ in attrs}
            self._current = [] if "src" not in names else None

    def handle_data(self, data: str) -> None:
        if self._current is not None:
            self._current.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script" and self._current is not None:
            self.chunks.append("".join(self._current))
            self._current = None


def _read_author_js(composition: Path, entry: str, *,
                    clip_id: str) -> tuple[str, str]:
    """Return ``(author_js, source_sha256)`` for a frame-input entrypoint.

    The entry file is read from the verified composition copy (the trust
    gate in :func:`prepare_codevideo_project` already approved its hash).
    HTML entries contribute their inline (``src``-less) ``<script>`` bodies
    in document order — external scripts stay out of scope because the
    frame-input stage runs with ``allow_network=False`` and only stages
    inlined source; any other file type is treated as raw author JS. The
    hash commits to the raw file bytes and keys the H3 cache.
    """
    root = composition.resolve()
    if not entry or Path(entry).is_absolute():
        raise err(
            "BROWSER_LOAD_FAILED",
            f"entry {entry!r} must be a relative path inside the composition",
            location={"entry": entry},
        )
    target = (root / Path(entry)).resolve()
    if not target.is_relative_to(root):
        raise err(
            "BROWSER_LOAD_FAILED",
            "entry must resolve inside the composition directory; path "
            "traversal and symlink escapes are refused",
            location={"entry": entry},
        )
    if not target.is_file():
        raise err(
            "VCM_ENTRYPOINT_MISSING",
            f"entrypoint file {entry!r} is missing inside the trusted "
            "composition",
            location={"entry": entry},
            details={"entry": entry, "reason": "entry_file_missing"},
        )
    try:
        raw = target.read_bytes()
    except OSError as exc:
        raise err(
            "VCM_ENTRYPOINT_MISSING",
            f"entrypoint file {entry!r} cannot be read: "
            f"{exc.__class__.__name__}",
            location={"entry": entry},
            details={"entry": entry, "reason": "entry_file_unreadable"},
        ) from None
    source_sha256 = hashlib.sha256(raw).hexdigest()
    if target.suffix.lower() in (".html", ".htm"):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise err(
                "VCM_ENTRYPOINT_MISSING",
                f"entrypoint file {entry!r} is not valid UTF-8",
                location={"entry": entry},
                details={"entry": entry, "reason": "entry_file_not_utf8"},
            ) from exc
        collector = _InlineScriptCollector()
        try:
            collector.feed(text)
            collector.close()
        except Exception as exc:  # noqa: BLE001 - malformed neighbour markup
            raise err(
                "VCM_ENTRYPOINT_MISSING",
                f"entrypoint file {entry!r} does not parse as HTML: "
                f"{exc.__class__.__name__}",
                location={"entry": entry},
                details={"entry": entry, "reason": "entry_file_not_html"},
            ) from None
        author_js = "\n;\n".join(
            chunk for chunk in (part.strip() for part in collector.chunks)
            if chunk
        )
    else:
        try:
            author_js = raw.decode("utf-8").strip()
        except UnicodeDecodeError as exc:
            raise err(
                "VCM_ENTRYPOINT_MISSING",
                f"entrypoint file {entry!r} is not valid UTF-8",
                location={"entry": entry},
                details={"entry": entry, "reason": "entry_file_not_utf8"},
            ) from exc
    if not author_js:
        raise _unsupported_fx_contract(
            clip_id,
            f"entrypoint file {entry!r} provides no inline author script "
            "installing window.VidCraftFx.render(progress)",
            {"entry": entry, "reason": "no_inline_author_script"},
        )
    return author_js, source_sha256


def _fit_rgba(png_bytes: bytes, width: int, height: int) -> bytes:
    """Decode a PNG to straight-RGBA bytes at exactly ``width`` x ``height``.

    Host-decoded footage is fitted to the project canvas before staging so
    every frame-input render composites 1:1. Inputs already at canvas size
    pass through untouched; anything else is scaled to fill with LANCZOS
    (aspect is not preserved — modules must declare a matching canvas).
    """
    try:
        with Image.open(io.BytesIO(png_bytes)) as img:
            rgba = img.convert("RGBA")
            if rgba.size != (width, height):
                rgba = rgba.resize((width, height),
                                   Image.Resampling.LANCZOS)
            return rgba.tobytes("raw", "RGBA")
    except Exception as exc:  # noqa: BLE001 - corrupt neighbour bytes
        raise err(
            "MEDIA",
            "bound footage frame is not decodable: "
            f"{exc.__class__.__name__}",
            location={"bytes": len(png_bytes)},
        ) from None


def _fx_progress(index: int, duration: int) -> float:
    """Clip-local A/B mix for frame ``index``: ``index / (duration - 1)``.

    Frame 0 is all-A (``0.0``), the last frame is all-B (``1.0``); a
    single-frame clip is ``0.0`` (no division by zero). Deterministic in the
    clip-local index, so trims move the input footage and the mix together.
    """
    if duration <= 1:
        return 0.0
    return index / (duration - 1)


def _fx_cache_key(module_hash: str, entry: str, entrypoint: str,
                  props: dict, media_digest: dict, duration: int,
                  src_in: int, width: int, height: int,
                  project_fps: Fraction, author_sha256: str,
                  neighbor_tag: str = "") -> str:
    # The exact clip frame list (not just the count) plus src_in is hashed
    # so two trims of one asset never share opaque bytes; the author source
    # hash invalidates on any module edit even when props are unchanged.
    return hash_key(
        "vcm_frame_fx",
        FX_RENDERER_VERSION,
        module_hash,
        entry,
        entrypoint,
        props,
        media_digest,
        list(range(int(duration))),
        int(src_in),
        width,
        height,
        f"{project_fps.numerator}/{project_fps.denominator}",
        author_sha256,
        neighbor_tag,
    )


def _cached_fx(cache_dir: Path, key: str) -> Path | None:
    """Return a validated cached opaque output, never a partial/stale entry."""
    fx = cache_dir / _FX_FILE
    meta_path = cache_dir / _META_FILE
    try:
        if fx.is_symlink() or not fx.is_file() or fx.stat().st_size <= 0:
            return None
        if meta_path.is_symlink() or not meta_path.is_file():
            return None
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return None
    if not isinstance(meta, dict) or meta.get("key") != key:
        return None
    return fx


def _write_fx_meta(path: Path, key: str, *, module_id: str, module_hash: str,
                   entry: str, entrypoint: str, role: str,
                   frame_ports: list[str], props: dict, author_sha256: str,
                   duration: int, src_in: int, width: int, height: int,
                   project_fps: Fraction,
                   media_digest: dict,
                   neighbor: dict | None = None) -> None:
    """Write a small, host-path-free H3 cache record (UTF-8, stable order)."""
    payload = {
        "key": key,
        "renderer_version": FX_RENDERER_VERSION,
        "module_id": module_id,
        "module_hash": module_hash,
        "entry": entry,
        "entrypoint": entrypoint,
        "role": role,
        "frame_ports": list(frame_ports),
        "props": props,
        "author_sha256": author_sha256,
        "frames": int(duration),
        "src_in": int(src_in),
        "canvas": [width, height],
        "project_fps": f"{project_fps.numerator}/{project_fps.denominator}",
        "progress": "local_frame/(duration-1); 0.0 when duration is 1",
        "media_digest": media_digest,
        "neighbor": dict(neighbor or {}),
        "codec": "h264",
        "pix_fmt": "yuv420p",
        "alpha": False,
    }
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, sort_keys=True, ensure_ascii=False, indent=2)
        handle.write("\n")


def _encode_opaque_png_sequence(s: Settings, frames_dir: Path, pattern: str,
                                fps_num: int, fps_den: int, out: Path,
                                timeout: int = 600) -> Path:
    """Encode a numbered PNG sequence to single-threaded opaque H.264.

    List-only argv (no shell), pinned ``settings.ffmpeg_bin``.
    ``-threads 1`` keeps the encoder deterministic so fresh re-renders are
    byte-identical; ``yuv420p`` flattens the staged straight alpha, which is
    the documented H3 boundary (outputs are opaque footage, ``alpha`` is
    ``False`` downstream — never an alpha overlay).
    """
    import subprocess

    target = Path(out)
    target.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        s.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
        "-framerate", f"{int(fps_num)}/{int(fps_den)}",
        "-i", str(pattern),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
        "-pix_fmt", "yuv420p", "-threads", "1",
        "-movflags", "+faststart",
        str(target),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout, shell=False, cwd=Path(frames_dir))
    except (OSError, subprocess.SubprocessError) as exc:
        raise err(
            "MEDIA",
            "opaque frame encode failed to start: "
            f"{exc.__class__.__name__}",
            location={"stage": "frame-fx"},
        ) from None
    if proc.returncode != 0:
        lines = (proc.stderr or "").strip().splitlines()
        raise err(
            "MEDIA",
            "opaque frame encode failed: "
            + (lines[-1][:200] if lines else f"exit {proc.returncode}"),
            location={"stage": "frame-fx"},
        )
    if not target.is_file() or target.stat().st_size <= 0:
        raise err(
            "MEDIA",
            "opaque frame encoder produced no file",
            location={"stage": "frame-fx"},
        )
    return target


def _decode_fx_inputs(s: Settings, asset: Path, kind: str, duration: int,
                      project_fps: Fraction, src_in: int, asset_info: dict,
                      out_dir: Path, width: int, height: int,
                      *, clip_id: str, port: str,
                      start_sec: Fraction | None = None,
                      placement: dict | None = None,
                      side_label: str = "") -> list[bytes]:
    """Decode one canvas-sized straight-RGBA frame per project frame.

    Decoding stays on the host: JavaScript only receives staged PNG data
    URIs. Images repeat one fitted frame; video decodes via the H2 slot
    clock (one batched ``fps`` filter from the clip's ``src_in`` offset, so
    a trimmed clip starts the bound footage at the same moment). A static
    ``placement`` (neighbor-side transform, validated by
    :func:`_static_placement`) bakes the v1 fill/fit geometry into every
    frame instead of the default stretch-to-canvas fit; ``None`` keeps the
    historical stretch path byte-for-byte.
    """
    if kind == "image":
        try:
            raw = Path(asset).read_bytes()
        except OSError as exc:
            raise err(
                "MEDIA",
                f"VCM clip {clip_id!r} cannot read frame port {port!r}: "
                f"{exc.__class__.__name__}",
                location={"clip_id": clip_id, "port": port,
                          "asset_id": Path(asset).name},
            ) from None
        if placement is not None:
            return [_fit_static_placement(raw, width, height, placement,
                                          clip_id=clip_id,
                                          side_label=side_label)] * duration
        return [_fit_rgba(raw, width, height)] * duration
    paths = _extract_slot_frames(
        s, Path(asset), duration, project_fps, out_dir,
        start_sec=(start_sec if start_sec is not None
                   else _slot_start_sec(src_in, project_fps, asset_info)))
    frames: list[bytes] = []
    for decoded in paths:
        try:
            raw = decoded.read_bytes()
        except OSError as exc:
            raise err(
                "MEDIA",
                f"VCM clip {clip_id!r} cannot read decoded frame for port "
                f"{port!r}: {exc.__class__.__name__}",
                location={"clip_id": clip_id, "port": port},
            ) from None
        if placement is not None:
            frames.append(_fit_static_placement(raw, width, height, placement,
                                                clip_id=clip_id,
                                                side_label=side_label))
        else:
            frames.append(_fit_rgba(raw, width, height))
    return frames


def _overlay_track_of(project: Project, clip: Any) -> Any | None:
    """Overlay track holding ``clip`` (VCM transitions live on overlays)."""
    for track in project.tracks:
        if track.type != "overlay":
            continue
        if any(c.id == clip.id for c in track.clips if c.enabled):
            return track
    return None


def _find_neighbor_transition(project: Project, clip: Any,
                              ) -> list[tuple[Any, Any, Any, Any]]:
    """Timeline transitions this overlay VCM clip can consume (usually 0-1).

    A match needs: the clip on an overlay track; a transition with
    ``duration == clip duration`` whose sides are enabled, ordinary
    (asset-backed, no vcm/sequence), adjacent video clips on one video
    track with ``right.start - duration == clip.start``. Returns
    ``(transition, track, left, right)`` tuples. The caller validates
    sides and bindings; 0 matches fall back to the missing-bindings
    error, 2+ are ambiguous and refuse loudly.
    """
    window = (int(clip.start_frame), int(clip.duration_frames))
    if window[1] <= 0:
        return []
    if _overlay_track_of(project, clip) is None:
        return []
    by_id: dict[str, tuple[Any, Any]] = {}
    for track in project.tracks:
        for cand in track.clips:
            if cand.enabled:
                by_id.setdefault(str(cand.id), (track, cand))
    first_video = next((t for t in project.tracks if t.type == "video"), None)
    matches: list[tuple[Any, Any, Any, Any]] = []
    for tr in project.transitions or []:
        d = int(getattr(tr, "duration_frames", 0) or 0)
        if d != window[1]:
            continue
        left = by_id.get(str(getattr(tr, "left_clip_id", "")))
        right = by_id.get(str(getattr(tr, "right_clip_id", "")))
        if left is None or right is None:
            continue
        ltrack, lclip = left
        rtrack, rclip = right
        if ltrack is not rtrack or ltrack.type != "video":
            continue
        if first_video is not None and ltrack.id != first_video.id:
            # v1 renders only the first video track: consuming a fold from
            # another track would desync the delivered picture.
            continue
        if str(lclip.id) == str(clip.id) or str(rclip.id) == str(clip.id):
            continue
        if (int(rclip.start_frame) - d != window[0]
                or int(rclip.start_frame) != int(lclip.start_frame)
                + int(lclip.duration_frames)):
            continue
        if (getattr(lclip, "vcm", None) is not None
                or getattr(rclip, "vcm", None) is not None
                or getattr(lclip, "sequence_id", None)
                or getattr(rclip, "sequence_id", None)):
            continue
        if not getattr(lclip, "asset_id", None) \
                or not getattr(rclip, "asset_id", None):
            continue
        matches.append((tr, ltrack, lclip, rclip))
    return matches


def _check_neighbor_sides(clip_id: str, left: Any, right: Any, d: int) -> None:
    """Refuse non-static styling on auto-bound sides (typed per feature).

    Speed curves, effects, masks and motion have no frame-fx baking, so
    they stay a v1 feature (bake the look first or bind assets manually).
    A plain ``transform`` dict is validated by :func:`_static_placement`:
    static placement (mode/x/y/scale/flip) is baked host-side with the v1
    fill/fit geometry, while rotation, deinterlace, tonemap, expression
    pans and unknown keys raise their own ``UNSUPPORTED`` reason.
    """
    for side, name in ((left, "left"), (right, "right")):
        problems = []
        if float(getattr(side, "speed", 1.0) or 1.0) != 1.0 \
                or getattr(side, "speed_curve", []):
            problems.append("speed")
        for field in ("effects", "masks", "motion"):
            if getattr(side, field, None):
                problems.append(field)
        if problems:
            raise _unsupported_fx_contract(
                clip_id,
                f"neighbor {name} clip {side.id!r} carries "
                f"{', '.join(problems)}: auto-bound A/B frames decode raw "
                "footage, so styled sides beyond static placement stay a v1 "
                "feature (bake the look first or bind assets manually)",
                {"side": name, "clip_id": str(side.id),
                 "features": problems},
            )
        _static_placement(clip_id, name, side)
        if int(side.duration_frames) <= d:
            raise _unsupported_fx_contract(
                clip_id,
                f"neighbor {name} clip {side.id!r} holds "
                f"{side.duration_frames} frames but the overlap needs more "
                f"than {d} (v1 would silently cut)",
                {"side": name, "clip_id": str(side.id)},
            )


#: Transform keys the H3 static-placement baker understands. Rotation,
#: deinterlace and tonemap are known but refused with their own typed
#: reason (no resampling-equivalence proof yet); anything outside this
#: set is an unknown key and stays a v1 feature.
_STATIC_PLACEMENT_KNOWN = frozenset({
    "mode", "x", "y", "scale", "scale_x", "scale_y",
    "rotation_deg", "flip", "deinterlace", "tonemap",
})

_STATIC_PLACEMENT_MODES = frozenset({"fill", "fit"})
_STATIC_PLACEMENT_FLIPS = frozenset({"none", "h", "v", "hv"})

#: Upper zoom bound for host-side baking (memory honesty: an 8x zoom of a
#: 1080p cover is already ~500 MPix of RGBA; anything larger stays v1).
_MAX_STATIC_ZOOM = 8.0


def _static_placement(clip_id: str, side_label: str,
                      side: Any) -> dict | None:
    """Validate a neighbor side's ``transform`` as static placement.

    Returns ``None`` for an unstyled side (plain ``{}``: the existing
    stretch-to-canvas decode path is used byte-for-byte as before).
    Otherwise returns a normalized placement
    ``{"mode", "x", "y", "sx", "sy", "flip"}`` where ``x``/``y`` are
    absolute crop origins in pixels (``None`` = v1 centered default) and
    ``sx``/``sy`` are zoom factors. Anything non-static raises
    ``UNSUPPORTED`` naming the key: rotation, deinterlace, tonemap,
    non-numeric (expression) pans, out-of-range zooms, unknown keys.
    Source-dependent checks (pan inside the cover window, zoomed size
    still covering the canvas) happen at bake time in
    :func:`_fit_static_placement`, which sees the decoded source aspect.
    """
    raw = dict(getattr(side, "transform", None) or {})
    if not raw:
        return None
    unknown = sorted(key for key in raw if key not in _STATIC_PLACEMENT_KNOWN)
    if unknown:
        raise _unsupported_fx_contract(
            clip_id,
            f"neighbor {side_label} clip {side.id!r} carries unknown "
            f"transform key(s) {', '.join(unknown)}: only static placement "
            "(mode/x/y/scale/flip) is baked host-side, the rest stays v1",
            {"side": side_label, "clip_id": str(side.id),
             "keys": unknown},
        )
    if float(raw.get("rotation_deg", 0.0) or 0.0) != 0.0:
        raise _unsupported_fx_contract(
            clip_id,
            f"neighbor {side_label} clip {side.id!r} carries rotation "
            f"({raw.get('rotation_deg')} deg): rotated sides stay a v1 "
            "feature (bake the look first or bind assets manually)",
            {"side": side_label, "clip_id": str(side.id),
             "rotation_deg": raw.get("rotation_deg")},
        )
    if raw.get("deinterlace", None) not in (None, False):
        raise _unsupported_fx_contract(
            clip_id,
            f"neighbor {side_label} clip {side.id!r} requests deinterlacing: "
            "interlaced sides stay a v1 feature",
            {"side": side_label, "clip_id": str(side.id)},
        )
    if raw.get("tonemap"):
        raise _unsupported_fx_contract(
            clip_id,
            f"neighbor {side_label} clip {side.id!r} requests tonemapping: "
            "tonemapped sides stay a v1 feature",
            {"side": side_label, "clip_id": str(side.id)},
        )
    mode = str(raw.get("mode", "fill") or "fill").lower()
    if mode not in _STATIC_PLACEMENT_MODES:
        raise _unsupported_fx_contract(
            clip_id,
            f"neighbor {side_label} clip {side.id!r} uses transform mode "
            f"{mode!r}: only fill/fit are baked host-side",
            {"side": side_label, "clip_id": str(side.id), "mode": mode},
        )
    flip = str(raw.get("flip", "none") or "none").lower()
    if flip not in _STATIC_PLACEMENT_FLIPS:
        raise _unsupported_fx_contract(
            clip_id,
            f"neighbor {side_label} clip {side.id!r} uses flip {flip!r}: "
            "only none/h/v/hv are baked host-side",
            {"side": side_label, "clip_id": str(side.id), "flip": flip},
        )
    origin: dict[str, float | None] = {}
    for axis in ("x", "y"):
        value = raw.get(axis, None)
        if value is None:
            origin[axis] = None
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise _unsupported_fx_contract(
                clip_id,
                f"neighbor {side_label} clip {side.id!r} pans with a "
                f"non-numeric {axis} ({value!r}): expression pans stay v1, "
                "only pixel offsets bake host-side",
                {"side": side_label, "clip_id": str(side.id), axis: value},
            )
        number = float(value)
        if not math.isfinite(number):
            raise _unsupported_fx_contract(
                clip_id,
                f"neighbor {side_label} clip {side.id!r} pans with a "
                f"non-finite {axis}: only finite pixel offsets bake host-side",
                {"side": side_label, "clip_id": str(side.id), axis: value},
            )
        origin[axis] = number
    try:
        sx_in = raw.get("scale_x", raw.get("scale", 1.0))
        sy_in = raw.get("scale_y", raw.get("scale", 1.0))
        if sx_in is None or sy_in is None:
            raise ValueError("explicit null scale is not static placement")
        sx = float(sx_in)
        sy = float(sy_in)
    except (TypeError, ValueError):
        raise _unsupported_fx_contract(
            clip_id,
            f"neighbor {side_label} clip {side.id!r} zooms with a "
            "non-numeric scale: only finite scale factors bake host-side",
            {"side": side_label, "clip_id": str(side.id)},
        ) from None
    for name, zoom in (("scale_x", sx), ("scale_y", sy)):
        if not math.isfinite(zoom) or zoom <= 0.0 \
                or zoom > _MAX_STATIC_ZOOM:
            raise _unsupported_fx_contract(
                clip_id,
                f"neighbor {side_label} clip {side.id!r} zooms with "
                f"{name}={zoom!r}: only (0, 8] zooms bake host-side",
                {"side": side_label, "clip_id": str(side.id), name: zoom},
            )
    return {"mode": mode, "x": origin["x"], "y": origin["y"],
            "sx": sx, "sy": sy, "flip": flip}


def _fit_static_placement(raw: bytes, width: int, height: int,
                          placement: dict, *, clip_id: str,
                          side_label: str) -> bytes:
    """Bake a static placement into straight-RGBA canvas bytes (Pillow).

    Geometry mirrors the v1 full-canvas picture chain
    (``ffmpeg_backend`` fill/fit base, zoom re-center, flip last):
    ``fill`` resizes the source to cover the canvas preserving aspect,
    ``fit`` resizes to fit and pads black centered; the zoom resizes that
    base; the crop window is the numeric ``x``/``y`` origin (or centered
    when unset, exactly the v1 default); flip transposes last. A pan
    outside the cover window or a zoom that no longer covers the canvas
    raises ``UNSUPPORTED`` (v1 fails the same encode instead of guessing),
    so this function never invents framing.
    """
    try:
        with Image.open(io.BytesIO(raw)) as img:
            source = img.convert("RGBA")
    except Exception as exc:  # noqa: BLE001 - corrupt neighbour bytes
        raise err(
            "MEDIA",
            "bound footage frame is not decodable: "
            f"{exc.__class__.__name__}",
            location={"bytes": len(raw)},
        ) from None
    sw, sh = source.size
    if sw <= 0 or sh <= 0:
        raise err(
            "MEDIA",
            "bound footage frame has no pixels to place",
            location={"clip_id": clip_id, "side": side_label},
        )
    mode = placement["mode"]
    if mode == "fit":
        scale = min(width / sw, height / sh)
        fw = max(1, int(sw * scale + 0.5))
        fh = max(1, int(sh * scale + 0.5))
        fitted = source.resize((fw, fh), Image.Resampling.LANCZOS)
        base = Image.new("RGBA", (width, height), (0, 0, 0, 255))
        base.paste(fitted, ((width - fw) // 2, (height - fh) // 2))
    else:
        if sw * height >= sh * width:  # source wider: height constrains
            cw = max(width, (sw * height + sh - 1) // sh)
            ch = height
        else:
            cw = width
            ch = max(height, (sh * width + sw - 1) // sw)
        base = source.resize((cw, ch), Image.Resampling.LANCZOS)
    bw, bh = base.size
    sx, sy = float(placement["sx"]), float(placement["sy"])
    if sx != 1.0 or sy != 1.0:
        zw, zh = max(1, int(bw * sx + 0.5)), max(1, int(bh * sy + 0.5))
        base = base.resize((zw, zh), Image.Resampling.LANCZOS)
        bw, bh = zw, zh
    if bw < width or bh < height:
        raise _unsupported_fx_contract(
            clip_id,
            f"neighbor {side_label} zoom ({sx:g}x{sy:g}) no longer covers "
            f"the {width}x{height} canvas: zoom-outs that reveal the edge "
            "stay v1 (v1 fails the same crop instead of padding)",
            {"side": side_label, "zoom": [sx, sy],
             "canvas": [width, height]},
        )
    ox = int(placement["x"] + 0.5) if placement["x"] is not None \
        else (bw - width) // 2
    oy = int(placement["y"] + 0.5) if placement["y"] is not None \
        else (bh - height) // 2
    if not (0 <= ox <= bw - width and 0 <= oy <= bh - height):
        raise _unsupported_fx_contract(
            clip_id,
            f"neighbor {side_label} pans to ({ox}, {oy}) outside the "
            f"{bw}x{bh} cover window for a {width}x{height} canvas: pans "
            "beyond the handles stay v1",
            {"side": side_label, "origin": [ox, oy],
             "cover": [bw, bh], "canvas": [width, height]},
        )
    frame = base.crop((ox, oy, ox + width, oy + height))
    flip = placement["flip"]
    if flip in ("h", "hv"):
        frame = frame.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    if flip in ("v", "hv"):
        frame = frame.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    return frame.tobytes("raw", "RGBA")


def _neighbor_style_tag(placements: dict[str, dict | None]) -> str:
    """Cache-key suffix separating styled sides from plain ones.

    Empty when no side carries a placement (existing plain-side cache
    entries keep their exact keys: no mass invalidation). Otherwise a
    ``:style:<sha16>`` over the canonical placement JSON, so a trim that
    keeps assets and windows but changes the styling still re-renders.
    """
    live = {port: placement for port, placement in placements.items()
            if placement}
    if not live:
        return ""
    canonical = json.dumps(live, sort_keys=True, separators=(",", ":"))
    return ":style:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _check_marker_clip(clip_id: str, original: Any) -> None:
    """Refuse VCM transition markers with editorial content of their own."""
    problems = []
    for field in ("effects", "masks", "motion", "transform"):
        if getattr(original, field, None):
            problems.append(field)
    if float(getattr(original, "speed", 1.0) or 1.0) != 1.0 \
            or getattr(original, "speed_curve", []):
        problems.append("speed")
    if int(getattr(original, "src_in", 0) or 0) != 0:
        problems.append("src_in")
    if problems:
        raise _unsupported_fx_contract(
            clip_id,
            f"transition marker carries {', '.join(problems)}: the marker "
            "window only positions the overlap, so its own styling is "
            "meaningless — clear it or bind assets manually",
            {"clip_id": clip_id, "features": problems},
        )


def _refuse_audible_sides(s: Settings, clip_id: str, left: Any,
                          right: Any, bound_paths: dict,
                          frame_ports: list) -> None:
    """Refuse sides whose assets carry audio streams.

    The H3 output is silent video: v1 dissolves side-camera audio across
    the fold while the swap would leave a d-frame hole (separate music
    beds are unaffected — they mix by delay in both paths). Audible
    footage keeps the v1 native transition or a manual standalone mix
    (timeline audio then continues untouched).
    """
    from vidcraft.media import probe as _probe

    for port, side in ((frame_ports[0], left), (frame_ports[1], right)):
        try:
            has_audio = bool(_probe.probe(
                s, bound_paths[port]).get("has_audio", False))
        except Exception:  # noqa: BLE001 - undecodable fails at decode.
            has_audio = False
        if has_audio:
            raise _unsupported_fx_contract(
                clip_id,
                "neighbor clip " + str(side.id) + " carries an audio "
                "stream: the opaque H3 output is silent, so consuming "
                "the fold would drop its mix while v1 dissolves it. "
                "Use a v1 native transition, strip the sides to silent, "
                "or bind assets manually (timeline audio then continues).",
                {"side": str(side.id), "port": port},
            )


def _missing_neighbor_asset(clip_id: str, port: str,
                            asset_id: str) -> DomainError:
    """MEDIA error for an auto-bound neighbor asset that is gone."""
    return err(
        "MEDIA",
        "VCM clip " + clip_id + " auto-binds frame port " + port
        + " to a missing asset " + asset_id + " (ingest or relink it first)",
        location={"clip_id": clip_id, "port": port, "asset_id": asset_id},
        suggestions=[{"action": "project_maintain",
                      "hint": "action=relink"}],
    )


def _prepare_frame_fx(
    s: Settings,
    *,
    project: Project,
    original: Any,
    ref: Any,
    manifest: Any,
    entrypoint: Any,
    role: str,
    package: Path,
    package_sha: str,
    assets: dict[str, Path],
    meta: dict,
    project_fps_frac: Fraction,
    width: int,
    height: int,
) -> tuple[Path, str, bool, dict | None]:
    """Render one frame-input VCM clip.

    Returns ``(output, key, rendered, consumption)``. ``rendered`` is
    ``False`` on a cache hit (no browser starts, no bytes are rewritten).
    ``consumption`` is None for standalone clips, or the neighbor
    auto-bind plan (transition/sides/marker) for overlay transition
    markers that exactly cover one timeline overlap. Inputs resolve and
    digest before any browser starts, so missing assets fail as ``MEDIA``
    without launching Chromium. Per-frame renders run through
    :mod:`vidcraft.render.vcm_frame_fx` with
    ``progress = local_frame / (duration - 1)``; the opaque PNG captures are
    encoded host-side to single-threaded H.264.
    """
    clip_id = str(original.id)
    frame_ports = _required_frame_ports(entrypoint)
    need = _frame_fx_arity(role)

    neighbor: tuple[Any, Any, Any, Any] | None = None
    marker_live: Any = original
    if role == "transition":
        # The marker is never a transition side: that overlap model stays
        # unsupported (it would double-render the fold).
        neighbours = sorted(
            str(getattr(item, "id", ""))
            for item in (project.transitions or [])
            if int(getattr(item, "duration_frames", 0) or 0) > 0
            and clip_id in (str(getattr(item, "left_clip_id", "")),
                            str(getattr(item, "right_clip_id", "")))
        )
        if neighbours:
            raise _unsupported_fx_contract(
                clip_id,
                "a VCM transition clip cannot be a timeline transition "
                "side: it either binds two assets (standalone) or marks "
                "one overlap from an overlay track (neighbor auto-bind) "
                f"(overlapping: {', '.join(neighbours)})",
                {"entrypoint": entrypoint.id, "role": role,
                 "transitions": neighbours},
            )
        manual = {str(name): str(asset_id)
                  for name, asset_id in (ref.bindings or {}).items()
                  if str(asset_id or "")}
        if not manual:
            live = original
            for track in project.tracks:
                for cand in track.clips:
                    if str(cand.id) == clip_id and cand.enabled:
                        live = cand
                        break
            marker_live = live
            candidates = _find_neighbor_transition(project, live)
            if len(candidates) > 1:
                raise _unsupported_fx_contract(
                    clip_id,
                    f"ambiguous transition marker matches "
                    f"{len(candidates)} timeline overlaps: bind two assets "
                    "manually or narrow the "
                    "marker to exactly one overlap window",
                    {"entrypoint": entrypoint.id, "role": role,
                     "candidates": [str(t.id) for t, _, _, _ in candidates]},
                )
            if candidates:
                _, _, left, right = candidates[0]
                _check_marker_clip(clip_id, original)
                _check_neighbor_sides(clip_id, left, right,
                                      int(original.duration_frames))
                neighbor = candidates[0]

    bound = {str(name): str(asset_id)
             for name, asset_id in (ref.bindings or {}).items()
             if str(asset_id or "")}
    # Manual bindings always win: a standalone mix is independent of any
    # timeline transition (the old behavior for this combination). Neighbor
    # auto-bind only fires with zero bindings.
    if neighbor is None:
        missing = sorted(set(frame_ports) - set(bound))
        extra = sorted(set(bound) - set(frame_ports))
        if missing or extra:
            parts = []
            if missing:
                parts.append("missing bindings for required frame port(s): "
                             + ", ".join(missing))
            if extra:
                parts.append("extra bindings outside the frame ports: "
                             + ", ".join(extra))
            raise _unsupported_fx_contract(
                clip_id,
                f"entrypoint {entrypoint.id!r} role {role!r} needs exactly "
                f"{need} bound video_frame input(s) "
                f"({', '.join(frame_ports)}); " + "; ".join(parts),
                {"entrypoint": entrypoint.id, "role": role,
                 "frame_ports": frame_ports, "missing": missing,
                 "extra": extra},
            )

    declared_slots = sorted(
        str(binding.name) for binding in (manifest.media_bindings or []))
    if declared_slots:
        raise _unsupported_fx_contract(
            clip_id,
            f"entrypoint {entrypoint.id!r} declares host-composite media "
            f"bindings ({', '.join(declared_slots)}) alongside frame-input "
            "ports; H3 v1 cannot stage media slots",
            {"entrypoint": entrypoint.id,
             "media_bindings": declared_slots},
        )

    if int(ref.local_offset_frames or 0) != 0:
        raise _unsupported_fx_contract(
            clip_id,
            f"local_offset_frames={ref.local_offset_frames} has no module "
            "timeline to offset in the progress-driven H3 path; trim the "
            "input asset instead",
            {"entrypoint": entrypoint.id,
             "local_offset_frames": ref.local_offset_frames},
        )

    if width % 2 or height % 2:
        raise _unsupported_fx_contract(
            clip_id,
            "the opaque H.264 encode needs even canvas dims (yuv420p); got "
            f"{width}x{height}",
            {"canvas": [width, height]},
        )

    duration = int(original.duration_frames)
    src_in = int(original.src_in)
    if duration <= 0:
        raise err(
            "SCHEMA",
            f"VCM clip {clip_id!r} has no duration to render",
            location={"clip_id": clip_id, "duration_frames": duration},
        )
    if src_in < 0:
        raise err(
            "SCHEMA",
            f"VCM clip {clip_id!r} has a negative src_in",
            location={"clip_id": clip_id, "src_in": src_in},
            suggestions=[{"hint": "trim forward or set src_in to 0"}],
        )

    # Resolve + digest every input before any browser starts. Manual binds
    # decode whole bound assets; neighbor auto-bind decodes the left tail
    # and right head through the same fps-filter clock (mixed-rate safe).
    from vidcraft.storage.store import sha256_file as _sha_file

    bound_paths: dict[str, Path] = {}
    media_digest: dict[str, str] = {}
    # (port, asset_id, frames, src_in, start_sec override).
    decode_plan: list[tuple[str, str, int, int, Fraction | None]] = []
    neighbor_tag = ""
    placements: dict[str, dict | None] = {}
    labels: dict[str, str] = {}
    _manual_ports = list(frame_ports) if neighbor is None else []
    for port in _manual_ports:
        asset_id = bound[port]
        asset_path = assets.get(asset_id)
        if asset_path is None or not Path(asset_path).exists():
            raise err(
                "MEDIA",
                f"VCM clip {clip_id!r} binds frame port {port!r} to a "
                f"missing asset {asset_id!r} (ingest or relink it first)",
                location={"clip_id": clip_id, "port": port,
                          "asset_id": asset_id},
                suggestions=[{"action": "project_maintain",
                              "hint": "action=relink"}],
            )
        info = meta.get(asset_id) or {}
        digest = str(info.get("sha256", "") or "") or _sha_file(
            Path(asset_path))
        bound_paths[port] = Path(asset_path)
        media_digest[port] = digest
        decode_plan.append((port, bound[port], duration, src_in, None))
    if neighbor is not None:
        tr, _, left, right = neighbor
        d = int(original.duration_frames)
        placements = {
            frame_ports[0]: _static_placement(clip_id, "left", left),
            frame_ports[1]: _static_placement(clip_id, "right", right),
        }
        labels = {frame_ports[0]: "left", frame_ports[1]: "right"}
        for port, side, tail in ((frame_ports[0], left, True),
                                (frame_ports[1], right, False)):
            asset_id = str(side.asset_id)
            asset_path = assets.get(asset_id)
            if asset_path is None or not Path(asset_path).exists():
                raise _missing_neighbor_asset(
                    clip_id, port, asset_id)
            info = meta.get(asset_id) or {}
            info = info if isinstance(info, dict) else {}
            digest = str(info.get("sha256", "") or "") or _sha_file(
                Path(asset_path))
            bound_paths[port] = Path(asset_path)
            media_digest[port] = digest
            if tail:
                tail_start = _slot_start_sec(
                    int(side.src_in), project_fps_frac, info) \
                    + Fraction(int(side.duration_frames) - d, 1) \
                    / project_fps_frac
                decode_plan.append(
                    (port, asset_id, d, int(side.src_out) - d, tail_start))
            else:
                head_start = _slot_start_sec(
                    int(side.src_in), project_fps_frac, info)
                decode_plan.append(
                    (port, asset_id, d, int(side.src_in), head_start))
        neighbor_tag = (
            str(getattr(tr, "id", "")) + ":" + str(left.id) + ":"
            + str(right.id) + ":" + str(d) + ":"
            + media_digest[frame_ports[0]][:16] + ":"
            + media_digest[frame_ports[1]][:16] + ":"
            # Side windows are part of the identity: a slip/trim edit that
            # keeps the same assets and overlap must invalidate the cached
            # pixels (review finding: stale transition footage otherwise).
            + f"{int(left.start_frame)}:{int(left.duration_frames)}:"
            + f"{int(left.src_in)}:{int(left.src_out)}:"
            + f"{int(right.start_frame)}:{int(right.duration_frames)}:"
            + f"{int(right.src_in)}:{int(right.src_out)}"
            # Static styling is part of the identity too: the same windows
            # with a different placement must re-render (empty for plain
            # sides, so existing cache entries keep their exact keys).
            + _neighbor_style_tag(placements)
        )
        _refuse_audible_sides(s, clip_id, left, right, bound_paths,
                              frame_ports)

    props = dict(ref.props or {})
    composition = _composition_dir(s, package, package_sha)
    author_js, author_sha = _read_author_js(
        composition, entrypoint.entry, clip_id=clip_id)
    key = _fx_cache_key(
        package_sha,
        entrypoint.entry,
        entrypoint.id,
        props,
        media_digest,
        duration,
        src_in,
        width,
        height,
        project_fps_frac,
        author_sha,
        neighbor_tag,
    )
    consumption: dict | None = None
    if neighbor is not None:
        tr, _, left, right = neighbor
        marker_track = _overlay_track_of(project, original)
        consumption = {
            "transition_id": str(getattr(tr, "id", "")),
            "left_id": str(left.id), "right_id": str(right.id),
            "track_id": str(left.track_id),
            "marker_id": clip_id,
            "marker_track_id": (str(marker_track.id)
                                if marker_track is not None else ""),
            "duration": int(original.duration_frames),
            "insert_at": int(marker_live.start_frame),
            "left_window": {
                "start": int(left.start_frame),
                "duration": int(left.duration_frames),
                "src_in": int(left.src_in),
                "src_out": int(left.src_out),
            },
            "right_window": {
                "start": int(right.start_frame),
                "duration": int(right.duration_frames),
                "src_in": int(right.src_in),
                "src_out": int(right.src_out),
            },
        }
    cache_dir = _cache_root(s) / key
    cached = _cached_fx(cache_dir, key)
    if cached is not None:
        return cached, key, False, consumption

    cache_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".framefx-", dir=cache_dir.parent))
    try:
        inputs: dict[str, list[bytes]] = {}
        for port, asset_id, frames, src, start in decode_plan:
            info = meta.get(asset_id) or {}
            inputs[port] = _decode_fx_inputs(
                s, bound_paths[port], str(info.get("kind", "") or ""),
                frames, project_fps_frac, src,
                info if isinstance(info, dict) else {},
                staging / "slots" / port, width, height,
                clip_id=clip_id, port=port, start_sec=start,
                placement=placements.get(port),
                side_label=labels.get(port, ""))
        frame_dir = staging / "frames"
        frame_dir.mkdir(parents=True, exist_ok=True)
        for index in range(duration):
            progress = _fx_progress(index, duration)
            if role == "effect":
                result = render_frame_effect(FrameEffectSpec(
                    frame=FrameInput(
                        rgba=inputs[frame_ports[0]][index],
                        width=width, height=height,
                        fps_num=project_fps_frac.numerator,
                        fps_den=project_fps_frac.denominator),
                    author_js=author_js, progress=progress,
                    props=props, seed=0))
            else:
                result = render_frame_transition(FrameTransitionSpec(
                    a=FrameInput(
                        rgba=inputs[frame_ports[0]][index],
                        width=width, height=height,
                        fps_num=project_fps_frac.numerator,
                        fps_den=project_fps_frac.denominator),
                    b=FrameInput(
                        rgba=inputs[frame_ports[1]][index],
                        width=width, height=height,
                        fps_num=project_fps_frac.numerator,
                        fps_den=project_fps_frac.denominator),
                    progress=progress, author_js=author_js,
                    props=props, seed=0))
            if result.png is None:  # pragma: no cover - executor always captures
                raise err(
                    "BROWSER_RENDER_FAILED",
                    f"H3 frame {index} did not produce a PNG capture",
                    location={"clip_id": clip_id, "frame": index},
                )
            (frame_dir / f"frame_{index:06d}.png").write_bytes(result.png)
        _encode_opaque_png_sequence(
            s, frame_dir, _FRAME_PATTERN,
            project_fps_frac.numerator, project_fps_frac.denominator,
            staging / _FX_FILE,
            timeout=max(600, duration * 30),
        )
        _write_fx_meta(
            staging / _META_FILE,
            key,
            module_id=ref.module_id,
            module_hash=package_sha,
            entry=entrypoint.entry,
            entrypoint=entrypoint.id,
            role=role,
            frame_ports=frame_ports,
            props=props,
            author_sha256=author_sha,
            duration=duration,
            src_in=src_in,
            width=width,
            height=height,
            project_fps=project_fps_frac,
            media_digest=media_digest,
            neighbor=(None if neighbor is None else {
                "transition_id": str(getattr(neighbor[0], "id", "")),
                "left_id": str(neighbor[2].id),
                "right_id": str(neighbor[3].id),
                "duration_frames": int(original.duration_frames),
            }),
        )
        shutil.rmtree(frame_dir, ignore_errors=True)
        shutil.rmtree(staging / "slots", ignore_errors=True)
        if cache_dir.exists():
            shutil.rmtree(cache_dir, ignore_errors=True)
        staging.replace(cache_dir)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return cache_dir / _FX_FILE, key, True, consumption


def _consume_neighbor_transition(prepared: Project, consumption: dict,
                                 fx_asset_id: str, fx_overlay: Path,
                                 out_assets: dict, out_meta: dict,
                                 report: dict, key: str) -> None:
    """Fold a neighbor-consumed timeline transition into prepared output.

    Trims the sides (left loses its overlapped tail, right shifts past its
    overlapped head), inserts the opaque H3 output on the video track at
    the marker window, drops the marker from its overlay track, and removes
    the consumed transition so v1 never folds the same overlap twice.
    Prepared windows are re-validated against the plan: anything already
    trimmed by an earlier consumption refuses loudly (shared-clip
    overlaps stay a v1 feature).
    """
    from vidcraft.domain.models import Clip as _Clip

    tr_id = consumption["transition_id"]
    track = prepared.track(consumption["track_id"])
    marker_track = prepared.track(consumption["marker_track_id"])
    d = int(consumption["duration"])
    tr = next((t for t in prepared.transitions
               if str(getattr(t, "id", "")) == tr_id), None)
    if tr is None:
        raise _unsupported_fx_contract(
            consumption["marker_id"],
            f"transition {tr_id!r} was already consumed by another marker: "
            "overlaps sharing clips stay a v1 feature",
            {"transition_id": tr_id},
        )
    left = next((c for c in track.clips if c.id == consumption["left_id"]),
                None)
    right = next((c for c in track.clips if c.id == consumption["right_id"]),
                 None)
    if left is None or right is None:
        raise _unsupported_fx_contract(
            consumption["marker_id"],
            f"sides of transition {tr_id!r} left the prepared timeline",
            {"transition_id": tr_id},
        )
    for side, window in ((left, consumption["left_window"]),
                         (right, consumption["right_window"])):
        if (int(side.start_frame) != int(window["start"])
                or int(side.duration_frames) != int(window["duration"])
                or int(side.src_in) != int(window["src_in"])
                or int(side.src_out) != int(window["src_out"])):
            raise _unsupported_fx_contract(
                consumption["marker_id"],
                f"side {side.id!r} changed under transition {tr_id!r}: "
                "overlaps sharing clips stay a v1 feature",
                {"side": str(side.id), "transition_id": tr_id},
            )
    if int(left.duration_frames) <= d or int(right.duration_frames) <= d:
        raise _unsupported_fx_contract(
            consumption["marker_id"],
            f"handles of transition {tr_id!r} no longer exceed the "
            f"{d}-frame overlap",
            {"transition_id": tr_id},
        )
    for index, clip in enumerate(track.clips):
        if clip.id == left.id:
            track.clips[index] = clip.model_copy(update={
                "duration_frames": int(clip.duration_frames) - d,
                "src_out": int(clip.src_out) - d,
            })
        elif clip.id == right.id:
            # Head-trim only: the start stays on the fold boundary (the
            # folded output is gapless: L' + H3 + R' with no transition).
            track.clips[index] = clip.model_copy(update={
                "src_in": int(clip.src_in) + d,
                "duration_frames": int(clip.duration_frames) - d,
            })
    r_start = int(right.start_frame)
    h3_id = consumption["marker_id"] + "~xfade"
    # Post-fold clock (mirrors the v1 _xfade_shift rule): content at or
    # after the right boundary sits d frames earlier; visual clips whose
    # window intersects the consumed B-head region have no proven mapping
    # and stay v1. Audio mixes by delay, so positioned beds shift with the
    # same rule and spanning beds ride through untouched.
    for other_track in prepared.tracks:
        for index, clip in enumerate(other_track.clips):
            if clip.id in (left.id, right.id, consumption["marker_id"],
                           h3_id) or not clip.enabled:
                continue
            cs = int(clip.start_frame)
            ce = cs + int(clip.duration_frames)
            if other_track.type == "audio":
                if cs >= r_start:
                    other_track.clips[index] = clip.model_copy(update={
                        "start_frame": cs - d})
                continue
            if cs < r_start + d and ce > r_start:
                raise _unsupported_fx_contract(
                    consumption["marker_id"],
                    "clip " + str(clip.id) + " intersects the consumed "
                    "overlap window: re-time it outside the fold or use a "
                    "v1 native transition",
                    {"clip_id": str(clip.id), "transition_id": tr_id},
                )
            if cs >= r_start + d:
                other_track.clips[index] = clip.model_copy(update={
                    "start_frame": cs - d})
    # Other VCM markers live on the same rule: anything intersecting the
    # consumed window refuses before it can render at a stale position.
    insert_at = next(i for i, clip in enumerate(track.clips)
                     if clip.id == consumption["left_id"])
    track.clips.insert(insert_at + 1, _Clip(
        id=h3_id,
        asset_id=fx_asset_id, track_id=track.id,
        start_frame=int(consumption["insert_at"]),
        duration_frames=d, src_in=0, src_out=d))
    # Track order must follow timeline order: insert by index alone could
    # misorder when authored order differs from timing order.
    track.clips.sort(key=lambda c: (int(c.start_frame), str(c.id)))
    marker_track.clips = [c for c in marker_track.clips
                          if c.id != consumption["marker_id"]]
    prepared.transitions = [t for t in prepared.transitions
                            if str(getattr(t, "id", "")) != tr_id]
    out_assets[fx_asset_id] = fx_overlay
    out_meta[fx_asset_id] = {"kind": "video", "alpha": False, "vcm": True}
    report["assets"].append(fx_asset_id)
    report["cache_keys"].append(key)


def _replace_vcm_clip(prepared: Project, track: Any, original: Any,
                      asset_id: str, overlay: Path,
                      out_assets: dict, out_meta: dict, report: dict,
                      key: str, *, duration: int, alpha: bool) -> None:
    """Swap a pre-rendered VCM clip for its output asset (shared H1/H3 tail).

    The VCM source is cleared and the clip window reset to the full output
    (``src_in=0``, ``src_out=duration``); ``alpha`` records whether the
    result is a transparent overlay (H1/H2) or opaque footage (H3).
    """
    target_track = prepared.track(track.id)
    for index, clip in enumerate(target_track.clips):
        if clip.id != original.id:
            continue
        target_track.clips[index] = clip.model_copy(update={
            "asset_id": asset_id,
            "vcm": None,
            "src_in": 0,
            "src_out": duration,
        })
        break
    else:  # pragma: no cover - deep copy preserves ids
        raise err(
            "INTERNAL",
            f"prepared clone lost VCM clip {original.id!r}",
            location={"clip_id": original.id},
        )

    out_assets[asset_id] = overlay
    out_meta[asset_id] = {"kind": "video", "alpha": alpha, "vcm": True}
    report["assets"].append(asset_id)
    report["cache_keys"].append(key)


# ------------------------------------------------------------------- public


def prepare_codevideo_project(
    s: Settings,
    project: Project,
    assets: dict[str, Path],
    meta: dict,
    *,
    trust_store: TrustStore | None = None,
) -> tuple[Project, dict[str, Path], dict, dict]:
    """Replace enabled VCM clips with cached pre-rendered video assets.

    The input project/assets/meta are never mutated.  When there is no enabled
    ``clip.vcm`` the exact inputs are returned with a zero report.  Otherwise a
    deep copy is returned whose VCM clips now reference ordinary video assets:
    overlay roles produce transparent alpha movies
    (``meta[...]["alpha"] is True``), while ``effect``/``transition`` roles
    produce opaque footage (``alpha`` is ``False``). A transition marker
    that consumes a timeline overlap additionally trims the sides, swaps
    the fold for the rendered output, and drops the transition.
    """
    vcm_clips = [
        (track, clip)
        for track in project.tracks
        for clip in track.clips
        if clip.enabled and clip.vcm is not None
    ]
    report: dict = {
        "rendered": 0,
        "cached": 0,
        "frames": 0,
        "assets": [],
        "cache_keys": [],
    }
    if not vcm_clips:
        return project, assets, meta, report

    store = trust_store if trust_store is not None else TrustStore()
    prepared = project.model_copy(deep=True)
    out_assets = dict(assets)
    out_meta = dict(meta)
    project_fps_frac = Fraction(project.timebase.fps_num, max(project.timebase.fps_den, 1))
    project_fps = Rational(num=project.timebase.fps_num,
                           den=max(project.timebase.fps_den, 1))

    for track, original in vcm_clips:
        ref = original.vcm
        if ref is None:
            continue
        module_hash = _hash_hex(ref.module_hash)
        if not module_hash:
            raise _module_missing(ref.module_id, ref.module_hash)

        package, info, temp = _locate_module(s, project, ref.module_id, module_hash)
        try:
            package_sha = _hash_hex(info.get("sha256", ""))
            if not package_sha or not store.is_trusted(package_sha):
                raise _module_untrusted(ref.module_id, package_sha or module_hash)

            capability = probe_render()
            if not capability.get("configured"):
                raise _needs_extra(capability.get("reason", "not configured"))

            manifest = info["manifest"]
            entrypoints = {ep.id: ep for ep in manifest.entrypoints}
            entrypoint = entrypoints.get(ref.entrypoint)
            if entrypoint is None:
                raise _entrypoint_missing(
                    ref.module_id, ref.entrypoint, sorted(entrypoints))
            validate_entrypoint_contract(
                manifest, entrypoint, clip_id=original.id)
            check_required_props(
                entrypoint, dict(ref.props or {}), clip_id=original.id)
            role = str(getattr(getattr(entrypoint, "role", ""), "value",
                               getattr(entrypoint, "role", "")))

            # H3 frame-input roles render through the managed-Chromium frame
            # loop over host-decoded RGBA and encode opaque H.264 (never an
            # alpha overlay); every other role keeps the H1/H2 path below.
            if role in FRAME_FX_ROLES:
                fx_overlay, fx_key, fx_rendered, fx_consumption = \
                    _prepare_frame_fx(
                    s,
                    # The live prepared project: earlier consumed folds shift
                    # later windows, so a second marker resolves against the
                    # shifted timeline (never the stale authored one).
                    project=prepared,
                    original=original,
                    ref=ref,
                    manifest=manifest,
                    entrypoint=entrypoint,
                    role=role,
                    package=package,
                    package_sha=package_sha,
                    assets=assets,
                    meta=meta,
                    project_fps_frac=project_fps_frac,
                    width=int(project.canvas.width),
                    height=int(project.canvas.height),
                )
                fx_asset_id = f"vcm_{fx_key[:12]}"
                fx_duration = int(original.duration_frames)
                if fx_rendered:
                    report["rendered"] += 1
                    report["frames"] += fx_duration
                else:
                    report["cached"] += 1
                if fx_consumption is not None:
                    _consume_neighbor_transition(
                        prepared, fx_consumption, fx_asset_id, fx_overlay,
                        out_assets, out_meta, report, fx_key)
                    continue
                _replace_vcm_clip(prepared, track, original, fx_asset_id,
                                  fx_overlay, out_assets, out_meta, report,
                                  fx_key, duration=fx_duration, alpha=False)
                continue

            # Typed media bindings (H2): validate ports/kinds, then decode on
            # the host. Frame data reaches the page as data URIs only.
            from vidcraft.render.videoslot import bind_slots

            slot_bindings = bind_slots(
                manifest.media_bindings,
                dict(ref.bindings or {}),
                {aid: str((meta.get(aid) or {}).get("kind", ""))
                 for aid in (ref.bindings or {}).values()},
                clip_id=original.id,
            )

            entry = entrypoint.entry
            comp_fps = Fraction(manifest.canvas.fps.num, max(manifest.canvas.fps.den, 1))
            duration = int(original.duration_frames)
            src_in = int(original.src_in)
            if duration <= 0:
                raise err(
                    "SCHEMA",
                    f"VCM clip {original.id!r} has no duration to render",
                    location={"clip_id": original.id, "duration_frames": duration},
                )
            if src_in < 0:
                raise err(
                    "SCHEMA",
                    f"VCM clip {original.id!r} has a negative src_in",
                    location={"clip_id": original.id, "src_in": src_in},
                    suggestions=[{"hint": "trim forward or set src_in to 0"}],
                )
            local_offset = int(ref.local_offset_frames)
            local_frames = [
                local_offset + _local_frame(i, src_in, comp_fps,
                                            project_fps_frac)
                for i in range(duration)
            ]
            module_duration = int(manifest.canvas.duration_frames)
            if module_duration > 0 and local_frames[-1] >= module_duration:
                raise _frame_range_outside(
                    original.id, local_frames[0], local_frames[-1],
                    module_duration, ref.module_id)

            # Resolve bound media once: digest for the cache key, path for
            # per-frame host decoding.
            from vidcraft.storage.store import sha256_file as _sha_file

            media_digest: dict[str, str] = {}
            bound_media: dict[str, tuple[Path, str]] = {}
            for slot in slot_bindings:
                asset_path = assets.get(slot.asset_id)
                if asset_path is None or not Path(asset_path).exists():
                    raise err(
                        "MEDIA",
                        f"VCM clip {original.id!r} binds media slot "
                        f"{slot.name!r} to a missing asset {slot.asset_id!r} "
                        "(ingest or relink it first)",
                        location={"clip_id": original.id, "port": slot.name,
                                  "asset_id": slot.asset_id},
                        suggestions=[{"action": "project_maintain",
                                      "hint": "action=relink"}],
                    )
                info = meta.get(slot.asset_id) or {}
                digest = str(info.get("sha256", "") or "") or _sha_file(
                    Path(asset_path))
                media_digest[slot.name] = digest
                bound_media[slot.name] = (Path(asset_path),
                                          str(info.get("kind", "")))
            # Port -> asset id for the stamped slot-clock lookup below.
            slot_asset_ids = {slot.name: slot.asset_id
                              for slot in slot_bindings}

            key = _cache_key(
                package_sha,
                entry,
                ref.entrypoint,
                dict(ref.props or {}),
                local_frames,
                int(project.canvas.width),
                int(project.canvas.height),
                comp_fps,
                project_fps_frac,
                media_digest,
            )
            cache_dir = _cache_root(s) / key
            cached = _cached_overlay(cache_dir, key)
            asset_id = f"vcm_{key[:12]}"
            if cached is not None:
                overlay = cached
                report["cached"] += 1
            else:
                composition = _composition_dir(s, package, package_sha)
                cache_dir.parent.mkdir(parents=True, exist_ok=True)
                staging = Path(tempfile.mkdtemp(prefix=".overlay-", dir=cache_dir.parent))
                try:
                    media_frames: dict[str, list[Path]] = {}
                    for port, (asset_path, kind) in bound_media.items():
                        if kind == "image":
                            media_frames[port] = [asset_path] * duration
                        else:
                            slot_info = meta.get(slot_asset_ids.get(port, "")) or {}
                            media_frames[port] = _extract_slot_frames(
                                s, asset_path, duration, project_fps_frac,
                                staging / "slots" / port,
                                start_sec=_slot_start_sec(
                                    src_in, project_fps_frac, slot_info))
                    overlay = _render_alpha_overlay(
                        s,
                        composition,
                        entry,
                        width=int(project.canvas.width),
                        height=int(project.canvas.height),
                        project_fps=project_fps,
                        frames=local_frames,
                        props=dict(ref.props or {}),
                        out_dir=staging,
                        media_frames=media_frames or None,
                    )
                    _write_meta(
                        staging / _META_FILE,
                        key,
                        module_id=ref.module_id,
                        module_hash=package_sha,
                        entry=entry,
                        entrypoint=ref.entrypoint,
                        props=dict(ref.props or {}),
                        first_frame=min(local_frames),
                        last_frame=max(local_frames),
                        count=duration,
                        width=int(project.canvas.width),
                        height=int(project.canvas.height),
                        comp_fps=comp_fps,
                        project_fps=project_fps_frac,
                    )
                    shutil.rmtree(staging / "frames", ignore_errors=True)
                    shutil.rmtree(staging / "slots", ignore_errors=True)
                    if cache_dir.exists():
                        shutil.rmtree(cache_dir, ignore_errors=True)
                    staging.replace(cache_dir)
                except BaseException:
                    shutil.rmtree(staging, ignore_errors=True)
                    raise
                report["rendered"] += 1
                report["frames"] += duration
                overlay = cache_dir / _OVERLAY_FILE
        finally:
            if temp is not None:
                temp.cleanup()

        # Replace the VCM source with the pre-rendered asset.
        _replace_vcm_clip(prepared, track, original, asset_id, overlay,
                          out_assets, out_meta, report, key,
                          duration=duration, alpha=True)

    return prepared, out_assets, out_meta, report

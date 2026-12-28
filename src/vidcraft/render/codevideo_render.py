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
* H1/H2 composite transparent module output over raw footage. Both
  ``straight`` and ``premultiplied`` sRGB canvases are accepted and
  normalized to canonical straight RGBA before QTRLE encoding or preview
  return; non-sRGB canvases stay ``UNSUPPORTED`` instead of being rendered
  wrong.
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

import atexit
import base64
import hashlib
import io
import json
import math
import os
import queue
import shutil
import tempfile
import threading
import time
import contextlib
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from fractions import Fraction
from itertools import repeat
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from PIL import Image

from vidcraft.codevideo.build import requires_toolchain
from vidcraft.codevideo.manifest import CompositionManifest, Entrypoint
from vidcraft.codevideo.package import build_package, copy_verified_package, extract_package, inspect_package
from vidcraft.codevideo.runtime import probe_render
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.errors import DomainError, err
from vidcraft.domain.models import Clip, Project
from vidcraft.render import ffmpeg_backend
from vidcraft.render.browser_executor import (
    BrowserExecutor,
    Rational,
    SandboxProfile,
    resolve_browser_sandbox,
    sandbox_status,
)
from vidcraft.render.cache_keys import hash_key
from vidcraft.render.vcm_frame_fx import frame_fx_sequence
from vidcraft.settings import Settings, is_path_allowed
from vidcraft.storage.jobs import Cancelled
from vidcraft.storage.locks import file_lock

__all__ = [
    "capture_overlay_frame",
    "close_preview_browser_pool",
    "preflight_vcm_bindings",
    "prepare_codevideo_project",
]

#: Bump when the browser/encoder pipeline changes enough to invalidate cached
#: alpha movies.  Part of every H1/H2 overlay cache key.
RENDERER_VERSION = "vidcraft-codevideo-render/3"

#: Bump when the frame-input staging/encode pipeline changes enough to
#: invalidate cached H3 outputs.  Part of every H3 cache key; separate from
#: RENDERER_VERSION so opaque H.264 caches never collide with alpha movies.
#: /2 adds neighbor-consumed timeline transitions (auto-bound A/B windows
#: keyed separately from manually bound ports).
FX_RENDERER_VERSION = "vidcraft-codevideo-framefx/3"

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

# Bounded process-local cache of validated package inspections. Identity
# includes file size + mtime_ns so any package replacement misses; trust is
# still re-checked by callers on every frame and is never cached here.
_PACKAGE_MATCH_CACHE: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()
_PACKAGE_MATCH_CACHE_MAX = 64
_PACKAGE_MATCH_LOCK = threading.Lock()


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
                           *, clip_id: str,
                           allow_premultiplied: bool = True) -> None:
    """Shared H1/H3 canvas gate: straight/premultiplied-alpha sRGB only (typed)."""
    if manifest.canvas.alpha_mode == "premultiplied" and not allow_premultiplied:
        raise _unsupported_contract(
            clip_id,
            "premultiplied alpha output is not converted to the straight "
            "alpha contract yet",
            {"alpha_mode": manifest.canvas.alpha_mode},
        )
    if manifest.canvas.alpha_mode not in ("straight", "premultiplied"):
        raise _unsupported_contract(
            clip_id,
            f"canvas alpha_mode {manifest.canvas.alpha_mode!r} is not "
            "supported for alpha compositing",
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
    allow_premultiplied: bool = False,
) -> None:
    """Reject entrypoints no executor can run (typed, never silent).

    Only roles with an executor (see :func:`role_capability`) pass; the
    entrypoint must expose a ``video_frame`` output and the canvas must be
    straight-alpha sRGB (or premultiplied when normalized by the runtime).
    Overlay roles take no required frame inputs (the H1 path composites
    transparent module output). Pixel-input roles take a fixed count instead:
    exactly one required frame input for ``effect``, exactly two for
    ``transition``. A transition clip with no manual bindings is resolved at
    prepare time against the timeline (neighbor auto-bind); anything else
    unmatched is ``UNSUPPORTED`` with a reason naming the gap, so callers
    never have to guess which contract failed.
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
        if any(slot.type == "model_slot" for slot in getattr(manifest, "media_bindings", ())):
            raise _unsupported_fx_contract(clip_id, "3D model slots require an overlay entrypoint")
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
        _check_canvas_contract(
            manifest, entrypoint, clip_id=clip_id,
            allow_premultiplied=allow_premultiplied,
        )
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
    _check_canvas_contract(
        manifest, entrypoint, clip_id=clip_id,
        allow_premultiplied=allow_premultiplied,
    )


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


def _check_cancelled(cancel: Callable[[], bool] | None) -> None:
    """Abort cooperatively between browser/encode stages without publishing partials."""
    if cancel is not None and cancel():
        raise Cancelled("codevideo render was cancelled")


def _is_sandbox_isolated(sandbox: SandboxProfile | None) -> bool:
    return sandbox is not None and sandbox.helper.strip().lower() != "none"


def _is_info_enforced(info: dict[str, Any] | None) -> bool:
    if not info:
        return False
    return bool(info.get("enforced", info.get("isolated", False)))


def _resolve_isolation(
    s: Settings,
    sandbox: SandboxProfile | None,
) -> tuple[SandboxProfile | None, dict[str, Any]]:
    """Resolve the active SandboxProfile and normalized isolation summary."""
    if sandbox is None:
        return resolve_browser_sandbox(s)
    settings_policy = getattr(s, "browser_isolation", "ISOLATION_BEST_EFFORT")
    sandbox_policy = getattr(sandbox, "policy", None)
    required = (
        settings_policy == "ISOLATION_REQUIRED"
        or sandbox_policy == "ISOLATION_REQUIRED"
    )
    helper = sandbox.helper.strip().lower()
    if helper == "none":
        if required:
            raise err(
                "SANDBOX_UNAVAILABLE",
                "OS sandbox is required by ISOLATION_REQUIRED policy; "
                "explicit helper='none' cannot bypass isolation",
                location={"helper": sandbox.helper},
                details={"policy": "ISOLATION_REQUIRED", "helper": sandbox.helper},
                recoverable=True,
                suggestions=[{
                    "action": "install_os_sandbox",
                    "reason": "provide bubblewrap on Linux or omit helper='none'",
                }],
            )
        return None, {
            "policy": str(settings_policy),
            "mode": "unisolated",
            "enforced": False,
            "isolated": False,
            "helper": "none",
            "limits": "none",
        }
    status = sandbox_status(sandbox)
    is_root = hasattr(os, "geteuid") and os.geteuid() == 0
    enforced = (
        _is_sandbox_isolated(sandbox)
        and bool(status.get("available"))
        and not is_root
    )
    if required and not enforced:
        reason = (
            "The Chromium namespace requires a non-root Linux process"
            if is_root
            else str(status.get("reason") or "OS sandbox helper is unavailable")
        )
        raise err(
            "SANDBOX_UNAVAILABLE",
            f"OS sandbox is not available for this composition run: {reason}",
            location={"helper": str(status.get("helper", sandbox.helper))},
            details={
                "policy": "ISOLATION_REQUIRED",
                "helper": str(status.get("helper", sandbox.helper)),
                "reason": reason,
            },
            recoverable=True,
            suggestions=[{
                "action": "install_os_sandbox",
                "reason": "provide bubblewrap on Linux before running "
                          "untrusted compositions with OS isolation",
            }],
        )
    if not enforced:
        return None, {
            "policy": str(settings_policy),
            "mode": "unisolated_fallback",
            "enforced": False,
            "isolated": False,
            "helper": "none",
            "limits": "none",
        }
    effective_policy = (
        "ISOLATION_REQUIRED"
        if required
        else str(sandbox_policy or settings_policy)
    )
    return sandbox, {
        "policy": effective_policy,
        "mode": "linux-bwrap",
        "enforced": True,
        "isolated": True,
        "helper": str(status.get("helper", sandbox.helper)),
        "limits": str(status.get("limits", "none")),
    }


def _sanitize_isolation_meta(info: dict[str, Any] | None) -> dict[str, Any]:
    """Strip any non-scalar or host-specific fields before writing cache sidecars."""
    raw = info or {}
    enforced = _is_info_enforced(raw)
    return {
        "policy": str(raw.get("policy", "")),
        "mode": str(raw.get("mode", "")),
        "enforced": enforced,
        "isolated": enforced,
        "helper": str(raw.get("helper", "none")),
        "limits": str(raw.get("limits", "none")),
    }


def _isolation_tag(
    sandbox: SandboxProfile | None,
    isolation_info: dict[str, Any] | None = None,
) -> str:
    enforced = (
        _is_info_enforced(isolation_info)
        if isolation_info is not None
        else _is_sandbox_isolated(sandbox)
    )
    helper = str(
        (isolation_info or {}).get("helper")
        or (sandbox.helper if sandbox is not None else "none")
    ).strip().lower()
    return f"isolated:{int(enforced)}:helper:{helper}"


def _cache_key(module_hash: str, entry: str, entrypoint: str, props: dict,
               frames: list[int], width: int, height: int,
               comp_fps: Fraction, project_fps: Fraction,
               media: dict | None = None,
               isolation: str = "",
               alpha_mode: str = "straight") -> str:
    # The exact local frame list (not just min/max) is hashed so two different
    # sampling windows can never share an alpha movie. Bound media digests and
    # isolation mode are part of the key: rebinding, re-ingesting, or tightening
    # sandbox policy invalidates cached outputs.
    parts: list[Any] = [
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
        isolation,
    ]
    if alpha_mode != "straight":
        parts.append(f"alpha:{alpha_mode}")
    return hash_key(*parts)


def _cache_root(s: Settings) -> Path:
    return s.shared_cache_dir / "render" / "vcm"


def _sha256_path(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _cached_movie(cache_dir: Path, key: str, filename: str,
                  *, require_isolated: bool = False) -> Path | None:
    """Validate the recorded identity, size, and isolation posture of a derived VCM movie."""
    movie = cache_dir / filename
    meta_path = cache_dir / _META_FILE
    try:
        if (cache_dir.is_symlink() or movie.is_symlink() or meta_path.is_symlink()
                or not movie.is_file() or not meta_path.is_file()):
            return None
        size = movie.stat().st_size
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (not isinstance(meta, dict) or meta.get("key") != key or size <= 0
            or meta.get("movie_bytes") != size):
        return None
    expected_sha = str(meta.get("movie_sha256", ""))
    if not expected_sha:
        return None
    try:
        if _sha256_path(movie) != expected_sha:
            return None
    except OSError:
        return None
    if require_isolated:
        iso = meta.get("isolation")
        if not isinstance(iso, dict) or not _is_info_enforced(iso):
            return None
    return movie


def _publish_movie(staging: Path, target: Path, key: str, filename: str) -> bool:
    """Publish once and keep a complete artifact produced by a concurrent job."""
    with file_lock(target.parent / ".publish.lock"):
        if _cached_movie(target, key, filename) is not None:
            shutil.rmtree(staging)
            return False
        if target.is_symlink() or (target.exists() and not target.is_dir()):
            target.unlink()
        elif target.exists():
            shutil.rmtree(target)
        staging.replace(target)
        return True


def _write_meta(path: Path, key: str, *, module_id: str, module_hash: str,
                entry: str, entrypoint: str, props: dict, first_frame: int,
                last_frame: int, count: int, width: int, height: int,
                comp_fps: Fraction, project_fps: Fraction,
                isolation: dict[str, Any] | None = None) -> None:
    """Write a small, host-path-free cache record (UTF-8, stable order)."""
    payload = {
        "key": key,
        "renderer_version": RENDERER_VERSION,
        "movie_bytes": (path.parent / _OVERLAY_FILE).stat().st_size,
        "movie_sha256": _sha256_path(path.parent / _OVERLAY_FILE),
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
        "isolation": _sanitize_isolation_meta(isolation),
    }
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, sort_keys=True, ensure_ascii=False, indent=2)
        handle.write("\n")


def _package_matches(package: Path, module_id: str, module_hash: str) -> dict | None:
    """Inspect a package and return its info only on an exact id+hash match."""
    cache_key: tuple[Any, ...] | None = None
    try:
        st = package.stat()
        cache_key = (
            str(package.resolve()), st.st_size, st.st_mtime_ns, st.st_ctime_ns,
            int(getattr(st, "st_dev", 0)), int(getattr(st, "st_ino", 0)),
            module_id, module_hash,
        )
        with _PACKAGE_MATCH_LOCK:
            cached = _PACKAGE_MATCH_CACHE.get(cache_key)
            if cached is not None:
                _PACKAGE_MATCH_CACHE.move_to_end(cache_key)
                return cached
    except OSError:
        cache_key = None
    try:
        info = inspect_package(package)
    except Exception:  # noqa: BLE001 - a broken neighbour never hides a good one
        return None
    manifest = info.get("manifest")
    if manifest is None or manifest.id != module_id:
        return None
    if _hash_hex(info.get("sha256", "")) != module_hash:
        return None
    if cache_key is not None:
        with _PACKAGE_MATCH_LOCK:
            _PACKAGE_MATCH_CACHE[cache_key] = info
            _PACKAGE_MATCH_CACHE.move_to_end(cache_key)
            while len(_PACKAGE_MATCH_CACHE) > _PACKAGE_MATCH_CACHE_MAX:
                _PACKAGE_MATCH_CACHE.popitem(last=False)
    return info


def has_local_vcm_module(s: Settings, project: Project,
                         module_id: str, module_hash: str) -> bool:
    """Return True when a matching ``.vcm`` package or source dir is present."""
    temp: tempfile.TemporaryDirectory | None = None
    try:
        _, _, temp = _locate_module(s, project, module_id, module_hash)
        return True
    except DomainError:
        return False
    finally:
        if temp is not None:
            temp.cleanup()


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
        copy_verified_package(package, verified, package_sha)
        composition = staging / "composition"
        extract_package(verified, composition, include_authoring=False)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            composition.rename(target)
        except OSError:
            # Export and interactive preview may extract the same hash.
            # Keep the first verified directory alive for either browser.
            if not (target / "manifest.json").is_file():
                raise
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


def _write_normalized_frame_png(png_bytes: bytes, dest: Path, alpha_mode: str) -> None:
    """Persist a captured PNG frame, converting premultiplied alpha to straight RGBA."""
    if alpha_mode == "premultiplied":
        from vidcraft.render.compositing import from_premultiplied

        with Image.open(io.BytesIO(png_bytes)) as captured:
            from_premultiplied(captured).save(dest, format="PNG")
    else:
        dest.write_bytes(png_bytes)


def _render_alpha_overlay(
    s: Settings,
    composition: Path,
    entry: str,
    *,
    width: int,
    height: int,
    project_fps: Rational,
    composition_fps: Rational,
    frames: list[int],
    props: dict,
    out_dir: Path,
    media_frames: dict[str, list[Path]] | None = None,
    models: dict[str, bytes] | None = None,
    alpha_mode: str = "straight",
    sandbox: SandboxProfile | None = None,
    cancel: Callable[[], bool] | None = None,
) -> Path:
    """Render local frames sequentially and encode them to QTRLE alpha.

    ``media_frames`` maps a slot port to one image path per rendered frame
    (same order as ``frames``); each is inlined as a data URI and injected
    as ``window.__VCM_MEDIA__`` / ``<img data-vc-slot="port">``.
    """
    _check_cancelled(cancel)
    resolved_sandbox, _ = _resolve_isolation(s, sandbox)
    _check_cancelled(cancel)
    frame_dir = out_dir / "frames"
    frame_dir.mkdir(parents=True, exist_ok=True)
    executor = BrowserExecutor(
        composition,
        entry,
        width=width,
        height=height,
        fps=composition_fps,
        seed=0,
        sandbox=resolved_sandbox,
        cancel=cancel,
    )
    try:
        _check_cancelled(cancel)
        executor.start()
        _check_cancelled(cancel)
        if models:
            from vidcraft.render.model_slots import inject_models

            inject_models(executor, models)
        for index, local_frame in enumerate(frames):
            _check_cancelled(cancel)
            media = {}
            if media_frames:
                for port, paths in media_frames.items():
                    if paths:
                        media[port] = _data_uri(paths[min(index, len(paths) - 1)])
            result = executor.render(local_frame, props=props, media=media or None)
            _check_cancelled(cancel)
            if result.png is None:
                raise err(
                    "BROWSER_RENDER_FAILED",
                    f"frame {local_frame} did not produce a PNG capture",
                    location={"frame": local_frame},
                )
            _write_normalized_frame_png(
                result.png,
                frame_dir / f"frame_{index:06d}.png",
                alpha_mode,
            )
    finally:
        executor.close()

    _check_cancelled(cancel)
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
    _check_cancelled(cancel)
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
                  neighbor_tag: str = "",
                  media_clock: dict[str, str] | None = None,
                  isolation: str = "") -> str:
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
        media_clock or {},
        isolation,
    )


def _write_fx_meta(path: Path, key: str, *, module_id: str, module_hash: str,
                   entry: str, entrypoint: str, role: str,
                   frame_ports: list[str], props: dict, author_sha256: str,
                   duration: int, src_in: int, width: int, height: int,
                   project_fps: Fraction,
                   media_digest: dict,
                   neighbor: dict | None = None,
                   isolation: dict[str, Any] | None = None) -> None:
    """Write a small, host-path-free H3 cache record (UTF-8, stable order)."""
    payload = {
        "key": key,
        "renderer_version": FX_RENDERER_VERSION,
        "movie_bytes": (path.parent / _FX_FILE).stat().st_size,
        "movie_sha256": _sha256_path(path.parent / _FX_FILE),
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
        "isolation": _sanitize_isolation_meta(isolation),
    }
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, sort_keys=True, ensure_ascii=False, indent=2)
        handle.write("\n")


def _decode_fx_inputs(s: Settings, asset: Path, kind: str, duration: int,
                      project_fps: Fraction, src_in: int, asset_info: dict,
                      out_dir: Path, width: int, height: int,
                      *, clip_id: str, port: str,
                      start_sec: Fraction | None = None,
                      placement: dict | None = None,
                      side_label: str = "") -> Iterator[bytes]:
    """Batch-decode to disk and fit one frame at a time for Chromium."""
    def fit(path: Path) -> bytes:
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise err("MEDIA", f"VCM clip {clip_id!r} cannot read frame port {port!r}",
                      location={"clip_id": clip_id, "port": port}) from exc
        if placement is not None:
            return _fit_static_placement(raw, width, height, placement,
                                         clip_id=clip_id, side_label=side_label)
        return _fit_rgba(raw, width, height)

    if kind == "image":
        return repeat(fit(asset), duration)
    paths = ffmpeg_backend.extract_slot_frames(
        s, asset, duration, project_fps, out_dir,
        start_sec=(start_sec if start_sec is not None
                   else _slot_start_sec(src_in, project_fps, asset_info)))
    return (fit(path) for path in paths)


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
    sandbox: SandboxProfile | None = None,
    isolation_info: dict[str, Any] | None = None,
    cancel: Callable[[], bool] | None = None,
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

    # Primary video clips are picture-only in both v1 and H3. Explicit audio
    # tracks preserve their mix on the folded output clock.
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

    media_clock = {
        port: str(start if start is not None else
                  _slot_start_sec(src, project_fps_frac, meta.get(asset_id) or {}))
        for port, asset_id, _frames, src, start in decode_plan
        if (meta.get(asset_id) or {}).get("kind") != "image"
    }
    props = dict(ref.props or {})
    if isolation_info is None:
        resolved_sandbox, resolved_iso = _resolve_isolation(s, sandbox)
    else:
        resolved_sandbox, resolved_iso = sandbox, isolation_info
    iso_tag = _isolation_tag(resolved_sandbox, resolved_iso)
    require_isolated = _is_info_enforced(resolved_iso)
    _check_cancelled(cancel)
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
        media_clock,
        iso_tag,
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
    cached = _cached_movie(cache_dir, key, _FX_FILE,
                           require_isolated=require_isolated)
    if cached is not None:
        return cached, key, False, consumption

    _check_cancelled(cancel)
    cache_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".framefx-", dir=cache_dir.parent))
    try:
        inputs: dict[str, Iterator[bytes]] = {}
        for port, asset_id, frames, src, start in decode_plan:
            _check_cancelled(cancel)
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
        fps = Rational(num=project_fps_frac.numerator, den=project_fps_frac.denominator)
        slots = ("a",) if role == "effect" else ("a", "b")
        with frame_fx_sequence(
            width, height, fps, author_js, slots, props,
            sandbox=resolved_sandbox, cancel=cancel,
        ) as render:
            for index, frame_inputs in enumerate(zip(*(inputs[port] for port in frame_ports), strict=True)):
                _check_cancelled(cancel)
                result = render(frame_inputs, _fx_progress(index, duration))
                _check_cancelled(cancel)
                assert result.png is not None
                _write_normalized_frame_png(
                    result.png,
                    frame_dir / f"frame_{index:06d}.png",
                    str(getattr(manifest.canvas, "alpha_mode", "straight") or "straight"),
                )
        _check_cancelled(cancel)
        ffmpeg_backend.encode_opaque_png_sequence(
            s, frame_dir, _FRAME_PATTERN,
            project_fps_frac.numerator, project_fps_frac.denominator,
            staging / _FX_FILE,
            timeout=max(600, duration * 30),
        )
        _check_cancelled(cancel)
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
            isolation=resolved_iso,
        )
        shutil.rmtree(frame_dir, ignore_errors=True)
        shutil.rmtree(staging / "slots", ignore_errors=True)
        published = _publish_movie(staging, cache_dir, key, _FX_FILE)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return cache_dir / _FX_FILE, key, published, consumption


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
    from vidcraft.render.subtitles import remap_captions

    prepared.tracks = remap_captions(prepared, [(r_start, d)]).tracks
    h3_id = consumption["marker_id"] + "~xfade"
    # Post-fold clock (mirrors the v1 _xfade_shift rule): content at or
    # after the right boundary sits d frames earlier; visual clips whose
    # window intersects the consumed B-head region have no proven mapping
    # and stay v1. Audio mixes by delay, so positioned beds shift with the
    # same rule and spanning beds ride through untouched.
    for other_track in prepared.tracks:
        if other_track.type == "text" or other_track.muted:
            continue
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


@contextmanager
def _verified_module(
    s: Settings, project: Project, clip: Clip, store: TrustStore, *, require_browser: bool = True,
) -> Iterator[tuple[Path, str, CompositionManifest, Entrypoint, str]]:
    ref = clip.vcm
    assert ref is not None
    module_hash = _hash_hex(ref.module_hash)
    if not module_hash:
        raise _module_missing(ref.module_id, ref.module_hash)
    package, info, temp = _locate_module(s, project, ref.module_id, module_hash)
    try:
        package_sha = _hash_hex(info.get("sha256", ""))
        if not package_sha or not store.is_trusted(package_sha):
            raise _module_untrusted(ref.module_id, package_sha or module_hash)
        manifest = info["manifest"]
        runtime_type = str(getattr(manifest.runtime, "type", "browser-html"))
        expected_backend = "remotion" if runtime_type == "remotion" else "vcm"
        if str(getattr(ref, "backend", "vcm")) != expected_backend:
            raise err(
                "SCHEMA",
                f"clip {clip.id!r} declares backend {getattr(ref, 'backend', 'vcm')!r} "
                f"but module {ref.module_id!r} uses runtime {runtime_type!r}",
                location={"clip_id": clip.id, "module_id": ref.module_id},
                details={"backend": getattr(ref, "backend", "vcm"), "runtime": runtime_type},
                suggestions=[{"hint": f"use add_vcm_clip/set_vcm_module with backend={expected_backend!r}"}],
            )
        if require_browser:
            if runtime_type == "remotion":
                from vidcraft.remotion.probe import require_remotion

                require_remotion()
            else:
                capability = probe_render()
                if not capability.get("configured"):
                    raise _needs_extra(capability.get("reason", "not configured"))
        entrypoints = {ep.id: ep for ep in manifest.entrypoints}
        entrypoint = entrypoints.get(ref.entrypoint)
        if entrypoint is None:
            raise _entrypoint_missing(ref.module_id, ref.entrypoint, sorted(entrypoints))
        validate_entrypoint_contract(
            manifest, entrypoint, clip_id=clip.id, allow_premultiplied=True,
        )
        check_required_props(entrypoint, ref.props, clip_id=clip.id)
        from vidcraft.codevideo.model_scene import validate_orbit_props

        validate_orbit_props(entrypoint, ref.props, manifest.canvas.duration_frames)
        role = str(getattr(entrypoint.role, "value", entrypoint.role))
        yield package, package_sha, manifest, entrypoint, role
    finally:
        if temp is not None:
            temp.cleanup()


def preflight_model_bindings(
    s: Settings, project: Project, clip: Clip, trust_store: TrustStore,
    assets: dict, meta: dict, *, require_browser: bool = True,
) -> None:
    """Validate GLB model slots (plus any paired H2 media slots on the same module)."""
    from vidcraft.render.videoslot import bind_slots

    ref = clip.vcm
    assert ref is not None
    with _verified_module(s, project, clip, trust_store, require_browser=require_browser) as (
        _, _, manifest, _, _,
    ):
        slots = [slot for slot in manifest.media_bindings if slot.type == "model_slot"]
        if not slots:
            raise err("PORT_MISMATCH", "The module has no model slot")
        bindings = bind_slots(
            manifest.media_bindings,
            ref.bindings,
            {aid: info.get("kind", "") for aid, info in meta.items()},
            clip_id=clip.id,
        )
        model_names = {slot.name for slot in slots}
        if sum(1 for binding in bindings if binding.name in model_names) > 2:
            raise err("MEDIA", "A module can bind at most two GLBs")
        for binding in bindings:
            path = assets.get(binding.asset_id)
            if binding.name in model_names:
                if (meta.get(binding.asset_id, {}).get("kind") != "model_3d"
                        or not path or not Path(path).is_file() or not is_path_allowed(s, Path(path))):
                    raise err("MEDIA", "Bound project GLB is missing or offline",
                              location={"clip_id": clip.id, "asset_id": binding.asset_id,
                                        "port": binding.name},
                              suggestions=[{"action": "project_maintain",
                                            "params": {"project_id": project.project_id,
                                                       "action": "relink"}}])
            else:
                if not path or not Path(path).is_file() or not is_path_allowed(s, Path(path)):
                    raise err("MISSING_ASSET",
                              f"VCM clip {clip.id!r} binds media slot {binding.name!r} to missing or offline asset {binding.asset_id!r}",
                              location={"clip_id": clip.id, "asset_id": binding.asset_id,
                                        "port": binding.name},
                              suggestions=[{"action": "project_maintain",
                                            "params": {"project_id": project.project_id,
                                                       "action": "relink"}}])
        fps = Fraction(project.timebase.fps_num, project.timebase.fps_den)
        comp_fps = Fraction(manifest.canvas.fps.num, manifest.canvas.fps.den)
        first = ref.local_offset_frames + _local_frame(0, clip.src_in, comp_fps, fps)
        last = ref.local_offset_frames + _local_frame(clip.duration_frames - 1, clip.src_in, comp_fps, fps)
        limit = manifest.canvas.duration_frames
        if first < 0 or (limit > 0 and last >= limit):
            raise _frame_range_outside(clip.id, first, last, limit, ref.module_id)


def preflight_vcm_bindings(
    s: Settings, project: Project, clip: Clip, trust_store: TrustStore,
    assets: dict, meta: dict, *, require_browser: bool = False,
) -> None:
    """Validate VCM bindings across model slots, H2 video/image slots, and H3 frame ports."""
    from vidcraft.render.videoslot import bind_slots

    ref = clip.vcm
    assert ref is not None
    with _verified_module(s, project, clip, trust_store, require_browser=require_browser) as (
        _, _, manifest, entrypoint, role,
    ):
        if role in FRAME_FX_ROLES:
            frame_ports = _required_frame_ports(entrypoint)
            bound = {
                str(name): str(asset_id)
                for name, asset_id in (ref.bindings or {}).items()
                if str(asset_id or "")
            }
            declared_slots = sorted(
                str(binding.name) for binding in (manifest.media_bindings or [])
            )
            if declared_slots:
                raise _unsupported_fx_contract(
                    clip.id,
                    f"entrypoint {entrypoint.id!r} declares host-composite media "
                    f"bindings ({', '.join(declared_slots)}) alongside frame-input "
                    "ports; H3 v1 cannot stage media slots",
                    {"entrypoint": entrypoint.id, "media_bindings": declared_slots},
                )
            if int(ref.local_offset_frames or 0) != 0:
                raise _unsupported_fx_contract(
                    clip.id,
                    f"local_offset_frames={ref.local_offset_frames} has no module "
                    "timeline to offset in the progress-driven H3 path; trim the "
                    "input asset instead",
                    {"entrypoint": entrypoint.id, "local_offset_frames": ref.local_offset_frames},
                )
            width, height = int(project.canvas.width), int(project.canvas.height)
            if width % 2 or height % 2:
                raise _unsupported_fx_contract(
                    clip.id,
                    f"the opaque H.264 encode needs even canvas dims (yuv420p); got {width}x{height}",
                    {"canvas": [width, height]},
                )
            if role == "transition" and not bound:
                candidates = _find_neighbor_transition(project, clip)
                if len(candidates) > 1:
                    raise _unsupported_fx_contract(
                        clip.id,
                        f"ambiguous transition marker matches {len(candidates)} timeline overlaps",
                        {"entrypoint": entrypoint.id, "role": role},
                    )
                if candidates:
                    _, _, left, right = candidates[0]
                    _check_marker_clip(clip.id, clip)
                    _check_neighbor_sides(clip.id, left, right, int(clip.duration_frames))
                    for port, side in zip(frame_ports, (left, right), strict=True):
                        aid = str(side.asset_id)
                        path = assets.get(aid)
                        if not path or not Path(path).is_file() or not is_path_allowed(s, Path(path)):
                            raise err(
                                "MISSING_ASSET",
                                f"VCM clip {clip.id!r} auto-binds frame port {port!r} to missing asset {aid!r}",
                                location={"clip_id": clip.id, "port": port, "asset_id": aid},
                            )
                    return
            missing = sorted(set(frame_ports) - set(bound))
            extra = sorted(set(bound) - set(frame_ports))
            if extra:
                raise err(
                    "PORT_MISMATCH",
                    f"VCM clip {clip.id!r} binds unknown frame port(s): {', '.join(extra)}",
                    location={"clip_id": clip.id, "ports": extra},
                    details={"clip_id": clip.id, "unknown": extra, "declared": frame_ports},
                )
            if missing:
                raise _unsupported_fx_contract(
                    clip.id,
                    f"entrypoint {entrypoint.id!r} role {role!r} needs bound "
                    f"video_frame input(s): missing {', '.join(missing)}",
                    {"entrypoint": entrypoint.id, "role": role, "missing": missing},
                )
            for port in frame_ports:
                aid = bound[port]
                path = assets.get(aid)
                info = (meta or {}).get(aid) or {}
                if not path or not Path(path).is_file() or not is_path_allowed(s, Path(path)):
                    raise err(
                        "MISSING_ASSET",
                        f"VCM clip {clip.id!r} binds frame port {port!r} to missing asset {aid!r}",
                        location={"clip_id": clip.id, "port": port, "asset_id": aid},
                    )
                kind = str(info.get("kind", "") or "")
                if kind not in ("video", "image"):
                    raise err(
                        "PORT_MISMATCH",
                        f"VCM clip {clip.id!r} binds {aid!r} ({kind or 'unknown'}) to "
                        f"video_frame port {port!r}, which needs a video or image asset",
                        location={"clip_id": clip.id, "port": port, "asset_id": aid},
                    )
            return

        slot_bindings = bind_slots(
            manifest.media_bindings,
            dict(ref.bindings or {}),
            {aid: str((meta.get(aid) or {}).get("kind", "")) for aid in (ref.bindings or {}).values()},
            clip_id=clip.id,
        )
        slot_types = {slot.name: slot.type for slot in manifest.media_bindings}
        if sum(1 for binding in slot_bindings if slot_types.get(binding.name) == "model_slot") > 2:
            raise err("MEDIA", "A module can bind at most two GLBs", location={"clip_id": clip.id})
        for binding in slot_bindings:
            aid = binding.asset_id
            slot_type = slot_types.get(binding.name, "")
            path = assets.get(aid)
            info = (meta or {}).get(aid) or {}
            if not path or not Path(path).is_file() or not is_path_allowed(s, Path(path)):
                raise err(
                    "MISSING_ASSET",
                    f"VCM clip {clip.id!r} binds {slot_type or 'media'} port "
                    f"{binding.name!r} to missing or offline asset {aid!r}",
                    location={"clip_id": clip.id, "port": binding.name, "asset_id": aid},
                    suggestions=[{"action": "project_maintain",
                                  "params": {"project_id": project.project_id, "action": "relink"}}],
                )
            expected_kind = {
                "model_slot": "model_3d",
                "video_slot": "video",
                "image_slot": "image",
            }.get(slot_type)
            actual_kind = str(info.get("kind", "") or "")
            if expected_kind and actual_kind != expected_kind:
                raise err(
                    "PORT_MISMATCH",
                    f"VCM clip {clip.id!r} binds {aid!r} ({actual_kind or 'unknown'}) to "
                    f"{slot_type} port {binding.name!r}, which needs a {expected_kind} asset",
                    location={"clip_id": clip.id, "port": binding.name, "asset_id": aid},
                )
        fps = Fraction(project.timebase.fps_num, max(project.timebase.fps_den, 1))
        comp_fps = Fraction(manifest.canvas.fps.num, max(manifest.canvas.fps.den, 1))
        first = int(ref.local_offset_frames) + _local_frame(0, clip.src_in, comp_fps, fps)
        last = int(ref.local_offset_frames) + _local_frame(clip.duration_frames - 1, clip.src_in, comp_fps, fps)
        limit = int(manifest.canvas.duration_frames)
        if first < 0 or (limit > 0 and last >= limit):
            raise _frame_range_outside(clip.id, first, last, limit, ref.module_id)


_PREVIEW_BROWSER_POOL_MAX = 3
_PREVIEW_BROWSER_TTL_SEC = 60.0
_PREVIEW_POOL_LOCK = threading.Lock()
_PREVIEW_BROWSER_POOL: OrderedDict[int, tuple[tuple[Any, ...], "_PooledBrowserSession"]] = OrderedDict()


class _PooledBrowserSession:
    """Dedicated single-thread wrapper around one ``BrowserExecutor`` instance.

    Playwright's sync API binds its greenlet to the thread that calls
    ``sync_playwright().start()``. Running all browser lifecycle and render
    calls on a dedicated session thread allows safe pooling across worker
    threads while ensuring eviction and ``atexit`` cleanup run on that thread.
    """

    def __init__(self) -> None:
        self._queue: queue.Queue[tuple[str, Any, dict[str, Any], Any]] = queue.Queue()
        self._active_cancel: list[Callable[[], bool] | None] = [None]
        self._browser: BrowserExecutor | None = None
        self._closed = False
        self.last_used = time.monotonic()
        self._thread = threading.Thread(
            target=self._run_loop,
            name=f"vcm-preview-{id(self):x}",
            daemon=True,
        )
        self._thread.start()

    def _cancel_proxy(self) -> bool:
        cb = self._active_cancel[0]
        return bool(cb is not None and cb())

    def _run_loop(self) -> None:
        while True:
            op, payload, meta, done_ev = self._queue.get()
            if op == "close":
                try:
                    if self._browser is not None:
                        self._browser.close()
                except Exception:  # noqa: BLE001
                    pass
                finally:
                    self._browser = None
                    meta["ok"] = True
                    done_ev.set()
                return
            try:
                if op == "start":
                    browser = BrowserExecutor(
                        payload["composition"],
                        payload["entry"],
                        width=payload["width"],
                        height=payload["height"],
                        fps=payload["fps"],
                        sandbox=payload["sandbox"],
                        cancel=self._cancel_proxy,
                    )
                    browser.start()
                    models = payload.get("models")
                    if models:
                        from vidcraft.render.model_slots import inject_models

                        inject_models(browser, models)
                    self._browser = browser
                    meta["result"] = True
                elif op == "render":
                    if self._browser is None:
                        raise RuntimeError("pooled browser session is not started")
                    res = self._browser.render(
                        payload["frame"],
                        props=payload.get("props"),
                        media=payload.get("media"),
                    )
                    meta["result"] = res.png
                meta["ok"] = True
            except BaseException as exc:  # noqa: BLE001
                meta["ok"] = False
                meta["error"] = exc
                if op == "start" and self._browser is None:
                    pass
            finally:
                done_ev.set()

    def _call(
        self,
        op: str,
        payload: dict[str, Any],
        *,
        cancel: Callable[[], bool] | None = None,
    ) -> Any:
        if self._closed:
            raise RuntimeError("pooled browser session is closed")
        done_ev = threading.Event()
        meta: dict[str, Any] = {}
        self._active_cancel[0] = cancel
        cancelled_in_call = False
        try:
            self._queue.put((op, payload, meta, done_ev))
            while not done_ev.wait(timeout=0.05):
                if cancel is not None and cancel():
                    cancelled_in_call = True
                    raise Cancelled("overlay preview was cancelled")
            if not meta.get("ok"):
                err_obj = meta.get("error")
                if isinstance(err_obj, BaseException):
                    raise err_obj
                raise RuntimeError("pooled browser call failed")
            return meta.get("result")
        finally:
            if not cancelled_in_call:
                self._active_cancel[0] = None

    def start(
        self,
        composition: Path,
        entry: str,
        *,
        width: int,
        height: int,
        fps: Rational,
        sandbox: SandboxProfile | None,
        models: dict[str, bytes] | None = None,
        cancel: Callable[[], bool] | None = None,
    ) -> None:
        self._call(
            "start",
            {
                "composition": composition,
                "entry": entry,
                "width": width,
                "height": height,
                "fps": fps,
                "sandbox": sandbox,
                "models": models,
            },
            cancel=cancel,
        )
        self.last_used = time.monotonic()

    def render(
        self,
        frame: int,
        *,
        props: dict[str, Any] | None = None,
        media: dict[str, str] | None = None,
        cancel: Callable[[], bool] | None = None,
    ) -> bytes | None:
        png = self._call(
            "render",
            {"frame": frame, "props": props, "media": media},
            cancel=cancel,
        )
        self.last_used = time.monotonic()
        return png

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        done_ev = threading.Event()
        meta: dict[str, Any] = {}
        try:
            self._queue.put(("close", {}, meta, done_ev))
            was_cancelled = bool(self._active_cancel[0] is not None and self._active_cancel[0]())
            wait_sec = 0.5 if was_cancelled else 5.0
            if not done_ev.wait(timeout=wait_sec):
                browser = self._browser
                if browser is not None:
                    with contextlib.suppress(Exception):
                        browser._kill_driver_process_group()
                done_ev.wait(timeout=2.0)
            self._thread.join(timeout=1.0)
        except Exception:  # noqa: BLE001
            pass
        finally:
            self._active_cancel[0] = None


def _close_sessions(sessions: list[_PooledBrowserSession]) -> None:
    for session in sessions:
        session.close()


def _drain_expired_sessions_locked(now: float) -> list[_PooledBrowserSession]:
    expired: list[_PooledBrowserSession] = []
    for sid in list(_PREVIEW_BROWSER_POOL.keys()):
        _, session = _PREVIEW_BROWSER_POOL[sid]
        if now - session.last_used > _PREVIEW_BROWSER_TTL_SEC:
            _PREVIEW_BROWSER_POOL.pop(sid, None)
            expired.append(session)
    return expired


def _checkout_preview_session(key: tuple[Any, ...]) -> _PooledBrowserSession | None:
    now = time.monotonic()
    found: _PooledBrowserSession | None = None
    expired: list[_PooledBrowserSession] = []
    with _PREVIEW_POOL_LOCK:
        expired = _drain_expired_sessions_locked(now)
        for sid in reversed(list(_PREVIEW_BROWSER_POOL.keys())):
            entry_key, session = _PREVIEW_BROWSER_POOL[sid]
            if entry_key == key:
                _PREVIEW_BROWSER_POOL.pop(sid, None)
                found = session
                break
    _close_sessions(expired)
    return found


def _checkin_preview_session(key: tuple[Any, ...], session: _PooledBrowserSession) -> None:
    now = time.monotonic()
    session.last_used = now
    to_close: list[_PooledBrowserSession] = []
    with _PREVIEW_POOL_LOCK:
        to_close.extend(_drain_expired_sessions_locked(now))
        _PREVIEW_BROWSER_POOL[id(session)] = (key, session)
        _PREVIEW_BROWSER_POOL.move_to_end(id(session))
        while len(_PREVIEW_BROWSER_POOL) > _PREVIEW_BROWSER_POOL_MAX:
            _, (_, evicted) = _PREVIEW_BROWSER_POOL.popitem(last=False)
            to_close.append(evicted)
    _close_sessions(to_close)


def close_preview_browser_pool() -> None:
    """Close and evict all idle pooled preview ``BrowserExecutor`` sessions."""
    with _PREVIEW_POOL_LOCK:
        sessions = [session for _, session in _PREVIEW_BROWSER_POOL.values()]
        _PREVIEW_BROWSER_POOL.clear()
    _close_sessions(sessions)


atexit.register(close_preview_browser_pool)


def _decode_video_slot_data_uri(
    asset_path: Path,
    *,
    rel_frame: int,
    src_in: int,
    project_fps: Fraction,
    info: dict[str, Any],
) -> str:
    from vidcraft.render.executor_v2_video import get_decoder, map_source_frame

    slot_fps_num = int(info.get("fps_num") or project_fps.numerator) or project_fps.numerator
    slot_fps_den = int(info.get("fps_den") or project_fps.denominator) or project_fps.denominator
    start_sec = _slot_start_sec(src_in, project_fps, info)
    slot_src_in = max(0, int(round(float(start_sec * Fraction(slot_fps_num, slot_fps_den)))))
    target_idx = slot_src_in + map_source_frame(
        max(0, rel_frame),
        slot_fps_num,
        slot_fps_den,
        project_fps.numerator,
        project_fps.denominator,
    )
    decoder = get_decoder(asset_path)
    rgb = None
    try:
        rgb = decoder.read(target_idx)
    except DomainError:
        for probe_idx in range(target_idx - 1, -1, -1):
            try:
                rgb = decoder.read(probe_idx)
                break
            except DomainError:
                continue
        if rgb is None:
            raise
    buf = io.BytesIO()
    Image.fromarray(rgb, "RGB").save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def capture_overlay_frame(
    s: Settings, project: Project, clip: Clip, frame: int,
    *, trust_store: TrustStore | None = None, assets: dict | None = None, meta: dict | None = None,
    sandbox: SandboxProfile | None = None, cancel: Callable[[], bool] | None = None,
    use_session_pool: bool = True,
) -> Image.Image:
    """Capture a deterministic overlay with optional model, image, or video slots."""
    _check_cancelled(cancel)
    ref = clip.vcm
    assert ref is not None
    with _verified_module(s, project, clip, trust_store or TrustStore()) as (
        package, package_sha, manifest, entrypoint, role,
    ):
        _check_cancelled(cancel)
        resolved_sandbox, isolation_info = _resolve_isolation(s, sandbox)
        if (role in FRAME_FX_ROLES
                or any(slot.type not in ("model_slot", "image_slot", "video_slot")
                       for slot in manifest.media_bindings)
                or (ref.bindings and not manifest.media_bindings)
                or not manifest.runtime.deterministic or not manifest.runtime.offline
                or manifest.runtime.seek_api != "window.VidCraft.seek"
                or any(getattr(item, "sequential_only", False)
                       for item in (manifest, manifest.runtime, entrypoint))):
            raise _unsupported_contract(clip.id, "module requires the reference preview", {})
        timebase = project.timebase
        fps = Fraction(timebase.fps_num, timebase.fps_den)
        comp_fps = Fraction(manifest.canvas.fps.num, manifest.canvas.fps.den)
        offset = ref.local_offset_frames
        first = offset + _local_frame(0, clip.src_in, comp_fps, fps)
        last = offset + _local_frame(clip.duration_frames - 1, clip.src_in, comp_fps, fps)
        limit = manifest.canvas.duration_frames
        if last >= limit:
            raise _frame_range_outside(clip.id, first, last, limit, ref.module_id)
        local = offset + _local_frame(frame - clip.start_frame, clip.src_in, comp_fps, fps)
        _check_cancelled(cancel)
        composition = _composition_dir(s, package, package_sha)

        models: dict[str, bytes] = {}
        model_hashes: dict[str, str] = {}
        media: dict[str, str] = {}
        if manifest.media_bindings:
            from vidcraft.render.model_slots import load_model_slot
            from vidcraft.render.videoslot import bind_slots

            info = meta or {}
            slots = bind_slots(
                manifest.media_bindings,
                ref.bindings,
                {aid: row.get("kind", "") for aid, row in info.items()},
                clip_id=clip.id,
            )
            slot_types = {slot.name: slot.type for slot in manifest.media_bindings}
            if sum(1 for slot in slots if slot_types.get(slot.name) == "model_slot") > 2:
                raise err("MEDIA", "A module can bind at most two GLBs")
            for slot in slots:
                slot_type = slot_types.get(slot.name, "")
                raw_path = (assets or {}).get(slot.asset_id)
                asset_info = info.get(slot.asset_id, {}) or {}
                if slot_type == "model_slot":
                    payload, digest = load_model_slot(
                        s, Path(raw_path) if raw_path else None, asset_info, slot.asset_id,
                    )
                    models[slot.name] = payload
                    model_hashes[slot.name] = digest
                elif slot_type == "image_slot":
                    if (raw_path is None or not Path(raw_path).is_file()
                            or not is_path_allowed(s, Path(raw_path))
                            or asset_info.get("kind") != "image"):
                        raise err("MEDIA", "Image slot binding needs an available image asset",
                                  location={"clip_id": clip.id, "port": slot.name, "asset_id": slot.asset_id})
                    media[slot.name] = _data_uri(Path(raw_path))
                elif slot_type == "video_slot":
                    if (raw_path is None or not Path(raw_path).is_file()
                            or not is_path_allowed(s, Path(raw_path))
                            or asset_info.get("kind") != "video"):
                        raise err("MEDIA", "Video slot binding needs an available video asset",
                                  location={"clip_id": clip.id, "port": slot.name, "asset_id": slot.asset_id})
                    if asset_info.get("vfr_suspect"):
                        raise _unsupported_contract(clip.id, "VFR video_slot requires the reference preview", {})
                    media[slot.name] = _decode_video_slot_data_uri(
                        Path(raw_path),
                        rel_frame=frame - clip.start_frame,
                        src_in=int(clip.src_in),
                        project_fps=fps,
                        info=asset_info,
                    )

        comp_rational = Rational(num=manifest.canvas.fps.num, den=manifest.canvas.fps.den)
        if not use_session_pool:
            with BrowserExecutor(
                composition,
                entrypoint.entry,
                width=project.canvas.width,
                height=project.canvas.height,
                fps=comp_rational,
                sandbox=resolved_sandbox,
                cancel=cancel,
            ) as browser:
                _check_cancelled(cancel)
                if models:
                    from vidcraft.render.model_slots import inject_models

                    inject_models(browser, models)
                _check_cancelled(cancel)
                png = browser.render(local, props=ref.props, media=media or None).png
                _check_cancelled(cancel)
        else:
            helper = resolved_sandbox.helper if resolved_sandbox is not None else "none"
            policy = (
                resolved_sandbox.policy
                if resolved_sandbox is not None
                else str(getattr(s, "browser_isolation", "ISOLATION_BEST_EFFORT"))
            )
            iso_tag = _isolation_tag(resolved_sandbox, isolation_info)
            sandbox_caps = (
                (
                    int(resolved_sandbox.cpu_sec),
                    int(resolved_sandbox.memory_mb),
                    int(resolved_sandbox.max_processes),
                    int(resolved_sandbox.max_file_mb),
                    int(resolved_sandbox.wall_seconds),
                    int(resolved_sandbox.cpu_quota_pct),
                )
                if resolved_sandbox is not None
                else None
            )
            pool_key = (
                package_sha,
                str(composition.resolve()),
                entrypoint.entry,
                int(project.canvas.width),
                int(project.canvas.height),
                int(manifest.canvas.fps.num),
                int(manifest.canvas.fps.den),
                iso_tag,
                helper,
                policy,
                sandbox_caps,
                tuple(sorted(model_hashes.items())),
            )
            session = _checkout_preview_session(pool_key)
            if session is None:
                session = _PooledBrowserSession()
                try:
                    session.start(
                        composition,
                        entrypoint.entry,
                        width=project.canvas.width,
                        height=project.canvas.height,
                        fps=comp_rational,
                        sandbox=resolved_sandbox,
                        models=models or None,
                        cancel=cancel,
                    )
                except BaseException:
                    session.close()
                    raise
            try:
                _check_cancelled(cancel)
                png = session.render(
                    local,
                    props=ref.props,
                    media=media or None,
                    cancel=cancel,
                )
                _check_cancelled(cancel)
                if not png:
                    raise err("BROWSER_RENDER_FAILED", "overlay frame did not produce a PNG",
                              location={"frame": frame})
            except BaseException:
                session.close()
                raise
            _checkin_preview_session(pool_key, session)

        if not png:
            raise err("BROWSER_RENDER_FAILED", "overlay frame did not produce a PNG",
                      location={"frame": frame})
        with Image.open(io.BytesIO(png)) as image:
            rgba_img = image.convert("RGBA")
        if manifest.canvas.alpha_mode == "premultiplied":
            from vidcraft.render.compositing import from_premultiplied

            return from_premultiplied(rgba_img)
        return rgba_img


def prepare_codevideo_project(
    s: Settings,
    project: Project,
    assets: dict[str, Path],
    meta: dict,
    *,
    trust_store: TrustStore | None = None,
    sandbox: SandboxProfile | None = None,
    cancel: Callable[[], bool] | None = None,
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
    _check_cancelled(cancel)
    vcm_clips = [
        (track, clip)
        for track in project.tracks
        if not track.muted
        for clip in track.clips
        if clip.enabled and clip.vcm is not None
    ]
    report: dict = {
        "rendered": 0,
        "cached": 0,
        "frames": 0,
        "assets": [],
        "cache_keys": [],
        "isolation": {
            "policy": str(getattr(s, "browser_isolation", "ISOLATION_BEST_EFFORT")),
            "mode": "unused",
            "enforced": False,
            "isolated": False,
            "helper": "none",
        },
    }
    if not vcm_clips:
        return project, assets, meta, report

    resolved_sandbox: SandboxProfile | None = sandbox
    isolation_info: dict[str, Any] | None = None
    store = trust_store if trust_store is not None else TrustStore()
    prepared = project.model_copy(deep=True)
    out_assets = dict(assets)
    out_meta = dict(meta)
    project_fps_frac = Fraction(project.timebase.fps_num, max(project.timebase.fps_den, 1))
    project_fps = Rational(num=project.timebase.fps_num,
                           den=max(project.timebase.fps_den, 1))

    for track, original in vcm_clips:
        _check_cancelled(cancel)
        ref = original.vcm
        if ref is None:
            continue
        with _verified_module(s, project, original, store) as (
            package, package_sha, manifest, entrypoint, role,
        ):
            if isolation_info is None:
                resolved_sandbox, isolation_info = _resolve_isolation(s, sandbox)
                report["isolation"] = _sanitize_isolation_meta(isolation_info)
            iso_tag = _isolation_tag(resolved_sandbox, isolation_info)
            require_isolated = _is_info_enforced(isolation_info)
            # Optional Remotion backend: render through the isolated Node
            # worker and hand the result to the same FFmpeg asset replacement
            # path used by VCM. Trust is already enforced by _verified_module.
            if str(getattr(manifest.runtime, "type", "browser-html")) == "remotion":
                from vidcraft.remotion.timeline import prepare_remotion_clip_asset

                duration = int(original.duration_frames)
                src_in = int(original.src_in)
                if duration <= 0:
                    raise err(
                        "SCHEMA",
                        f"Remotion clip {original.id!r} has no duration to render",
                        location={"clip_id": original.id, "duration_frames": duration},
                    )
                if src_in < 0:
                    raise err(
                        "SCHEMA",
                        f"Remotion clip {original.id!r} has a negative src_in",
                        location={"clip_id": original.id, "src_in": src_in},
                        suggestions=[{"hint": "trim forward or set src_in to 0"}],
                    )
                comp_fps = Fraction(manifest.canvas.fps.num, max(manifest.canvas.fps.den, 1))
                local_frames = [
                    int(ref.local_offset_frames) + _local_frame(i, src_in, comp_fps, project_fps_frac)
                    for i in range(duration)
                ]
                module_duration = int(manifest.canvas.duration_frames)
                if module_duration > 0 and local_frames and local_frames[-1] >= module_duration:
                    raise _frame_range_outside(
                        original.id, local_frames[0], local_frames[-1],
                        module_duration, ref.module_id)
                rendered = prepare_remotion_clip_asset(
                    s,
                    package=package,
                    package_sha=package_sha,
                    manifest=manifest,
                    props=dict(ref.props or {}),
                    local_frames=local_frames,
                    project_fps=project_fps_frac,
                    width=int(project.canvas.width),
                    height=int(project.canvas.height),
                    cancel=cancel,
                    require_os_isolation=require_isolated,
                )
                remotion_key = str(rendered["key"])
                remotion_asset_id = f"remotion_{remotion_key[:12]}"
                adapter = rendered.get("adapter") or {}
                report.setdefault("remotion", []).append({
                    "key": remotion_key,
                    "canvas": [int(project.canvas.width), int(project.canvas.height)],
                    "alpha": bool(rendered["alpha"]),
                    "sandbox": str(adapter.get("sandbox", "unknown")),
                    "isolation_requested": str(adapter.get("isolation_requested", "unknown")),
                })
                if rendered["rendered"]:
                    report["rendered"] += 1
                    report["frames"] += duration
                else:
                    report["cached"] += 1
                _replace_vcm_clip(
                    prepared, track, original, remotion_asset_id,
                    Path(rendered["path"]), out_assets, out_meta, report,
                    remotion_key, duration=duration,
                    alpha=bool(rendered["alpha"]),
                )
                continue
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
                    sandbox=resolved_sandbox,
                    isolation_info=isolation_info,
                    cancel=cancel,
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
            from vidcraft.render.model_slots import load_model_slot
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

            media_digest: dict[str, tuple[str, str]] = {}
            bound_media: dict[str, tuple[Path, Fraction | None]] = {}
            bound_models: dict[str, bytes] = {}
            model_names = {slot.name for slot in manifest.media_bindings if slot.type == "model_slot"}
            if sum(slot.name in model_names for slot in slot_bindings) > 2:
                raise err("MEDIA", "A module can bind at most two GLBs",
                          location={"clip_id": original.id})
            for slot in slot_bindings:
                asset_path = assets.get(slot.asset_id)
                if slot.name in model_names:
                    payload, digest = load_model_slot(s, asset_path, meta.get(slot.asset_id) or {}, slot.asset_id)
                    bound_models[slot.name] = payload
                    media_digest[slot.name] = (digest, "model_3d")
                    continue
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
                start_sec = (None if info.get("kind") == "image" else
                             _slot_start_sec(src_in, project_fps_frac, info))
                media_digest[slot.name] = (digest, str(start_sec))
                bound_media[slot.name] = (Path(asset_path), start_sec)

            alpha_mode = str(getattr(manifest.canvas, "alpha_mode", "straight") or "straight")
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
                iso_tag,
                alpha_mode=alpha_mode,
            )
            cache_dir = _cache_root(s) / key
            cached = _cached_movie(cache_dir, key, _OVERLAY_FILE,
                                   require_isolated=require_isolated)
            asset_id = f"vcm_{key[:12]}"
            if cached is not None:
                overlay = cached
                report["cached"] += 1
            else:
                _check_cancelled(cancel)
                composition = _composition_dir(s, package, package_sha)
                cache_dir.parent.mkdir(parents=True, exist_ok=True)
                staging = Path(tempfile.mkdtemp(prefix=".overlay-", dir=cache_dir.parent))
                try:
                    media_frames: dict[str, list[Path]] = {}
                    for port, (asset_path, start_sec) in bound_media.items():
                        _check_cancelled(cancel)
                        if start_sec is None:
                            media_frames[port] = [asset_path] * duration
                        else:
                            media_frames[port] = ffmpeg_backend.extract_slot_frames(
                                s, asset_path, duration, project_fps_frac,
                                staging / "slots" / port,
                                start_sec=start_sec)
                    overlay = _render_alpha_overlay(
                        s,
                        composition,
                        entry,
                        width=int(project.canvas.width),
                        height=int(project.canvas.height),
                        project_fps=project_fps,
                        composition_fps=Rational(
                            num=manifest.canvas.fps.num, den=manifest.canvas.fps.den),
                        frames=local_frames,
                        props=dict(ref.props or {}),
                        out_dir=staging,
                        media_frames=media_frames or None,
                        alpha_mode=alpha_mode,
                        sandbox=resolved_sandbox,
                        cancel=cancel,
                        **({"models": bound_models} if bound_models else {}),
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
                        isolation=isolation_info,
                    )
                    shutil.rmtree(staging / "frames", ignore_errors=True)
                    shutil.rmtree(staging / "slots", ignore_errors=True)
                    published = _publish_movie(staging, cache_dir, key, _OVERLAY_FILE)
                except BaseException:
                    shutil.rmtree(staging, ignore_errors=True)
                    raise
                if published:
                    report["rendered"] += 1
                    report["frames"] += duration
                else:
                    report["cached"] += 1
                overlay = cache_dir / _OVERLAY_FILE
        # Replace the VCM source with the pre-rendered asset.
        _replace_vcm_clip(prepared, track, original, asset_id, overlay,
                          out_assets, out_meta, report, key,
                          duration=duration, alpha=True)

    return prepared, out_assets, out_meta, report

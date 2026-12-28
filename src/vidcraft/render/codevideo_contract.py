"""Pure VCM role, entrypoint, neighbour and static-placement contracts.

Deliberately lightweight: no browser, ffmpeg or Pillow imports so callers can
validate contracts without loading the render runtime. Cache/preparation
helpers live in :mod:`vidcraft.render.codevideo_prepare`; the H3 frame-input
pipeline lives in :mod:`vidcraft.render.codevideo_fx`.
"""
from __future__ import annotations

import hashlib
import json
import math
from fractions import Fraction
from typing import TYPE_CHECKING, Any, Callable

from vidcraft.domain.errors import DomainError, err
from vidcraft.storage.jobs import Cancelled

if TYPE_CHECKING:
    from vidcraft.domain.models import Project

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

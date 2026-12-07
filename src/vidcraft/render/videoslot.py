"""VideoSlot geometry + alpha mattes (master plan v3.6 §26, §39, §20).

Host-side groundwork for hybrid workflow H2: raw footage composited into a
designed frame. This module is pure geometry and Pillow rasterization. It does
not decode video, run a browser, or touch the network — no ffmpeg here.

Return conventions
-------------------
``crop_rect`` returns different things per ``fit`` because the two fits need
different compositor instructions:

* ``cover`` — returns a **source-space** crop rect ``(sx, sy, sw, sh)``. The
  compositor crops the source to this rect, then scales it to
  ``(slot.width, slot.height)``. ``sw / sh`` matches the slot aspect ratio to
  within one pixel, so the scaled result covers the slot with no letterbox.
* ``contain`` — returns a **slot-space** placement rect ``(x, y, w, h)``. The
  compositor scales the *whole* source to ``(w, h)`` and pastes it at
  ``(slot.x + x, slot.y + y)``. Nothing is cropped; the remaining slot area is
  letterbox background.

Coordinates are integers throughout; proportions are compared by cross
multiplication and rounded exactly once at the end. Matte alpha is 8-bit
``L`` (straight/unpremultiplied alpha, matching the browser RGBA contract in
§39 — the compositor converts to premultiplied if it works that way).
"""
from __future__ import annotations

import io
from typing import Annotated, Any, Literal

from PIL import Image, ImageDraw, ImageFilter
from pydantic import BaseModel, Field, StringConstraints

from vidcraft.domain.errors import err

__all__ = [
    "VideoSlot",
    "SlotBinding",
    "bind_slots",
    "clamp_radius",
    "crop_rect",
    "matte_png_bytes",
    "rounded_rect_matte",
    "shadow_matte",
    "slot_ir",
]

_MAX_SUPERSAMPLE = 16
_LANCZOS = Image.Resampling.LANCZOS


class VideoSlot(BaseModel):
    """A rectangular media placeholder inside a designed scene.

    ``radius`` is stored as declared and clamped by consumers
    (:func:`clamp_radius`); ``shadow`` is the layer alpha multiplier, not a
    CSS string. ``name`` is an opaque label, never a filesystem path.
    """

    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1)
    ]
    x: int = Field(ge=0)
    y: int = Field(ge=0)
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    radius: int = Field(default=0, ge=0)
    fit: Literal["cover", "contain"] = "cover"
    shadow: float = Field(default=0.0, ge=0.0, le=1.0)
    shadow_blur: int = Field(default=24, ge=0)
    shadow_offset_y: int = 8
    opacity: float = Field(default=1.0, gt=0.0, le=1.0)


def clamp_radius(slot: VideoSlot) -> int:
    """Effective corner radius: declared radius capped at half the short side."""
    return max(0, min(slot.radius, min(slot.width, slot.height) // 2))


def _round_ratio(num: int, den: int) -> int:
    """Round ``num / den`` half-up using integers only (both non-negative)."""
    return (2 * num + den) // (2 * den)


def _check_source(source_w: int, source_h: int) -> None:
    if source_w <= 0 or source_h <= 0:
        raise ValueError(
            f"source dimensions must be positive, got {source_w}x{source_h}"
        )


def crop_rect(
    source_w: int,
    source_h: int,
    slot: VideoSlot,
    *,
    already_fitted: bool = False,
) -> tuple[int, int, int, int]:
    """Geometry for placing a source of ``source_w`` x ``source_h`` in ``slot``.

    ``cover`` (default) returns ``(sx, sy, sw, sh)`` in **source pixels** — the
    center crop whose aspect ratio equals the slot's. Scale that crop to
    ``slot.width`` x ``slot.height`` to fill the slot.

    ``contain`` returns ``(x, y, w, h)`` in **slot pixels** — where the scaled
    source sits inside the slot (a letterbox/pillarbox offset), not a crop.
    Scale the whole source to ``(w, h)`` and place it at
    ``(slot.x + x, slot.y + y)``.

    ``already_fitted`` means the source is already a slot-sized proxy (the
    standard preview path): ``cover`` then returns ``(0, 0, width, height)``
    and ``contain`` returns the full slot. Degenerate source dimensions raise
    ``ValueError`` regardless of the flag.
    """
    _check_source(source_w, source_h)

    if already_fitted:
        return (0, 0, slot.width, slot.height)

    # Integer cross product replaces a float aspect comparison.
    source_is_wider = source_w * slot.height >= source_h * slot.width

    if slot.fit == "cover":
        if source_is_wider:
            sh = source_h
            sw = min(
                source_w,
                max(1, _round_ratio(source_h * slot.width, slot.height)),
            )
            sx = (source_w - sw) // 2
            sy = 0
        else:
            sw = source_w
            sh = min(
                source_h,
                max(1, _round_ratio(source_w * slot.height, slot.width)),
            )
            sx = 0
            sy = (source_h - sh) // 2
        return (sx, sy, sw, sh)

    # contain: fit the whole source, then center the fitted box in the slot.
    if source_is_wider:
        w = slot.width
        h = max(1, min(slot.height, _round_ratio(source_h * slot.width, source_w)))
    else:
        h = slot.height
        w = max(1, min(slot.width, _round_ratio(source_w * slot.height, source_h)))
    x = (slot.width - w) // 2
    y = (slot.height - h) // 2
    return (x, y, w, h)


def slot_ir(slot: VideoSlot) -> dict:
    """JSON-safe geometry descriptor; carries no paths, bytes, or models.

    ``radius`` is the declared value (mattes clamp it); the compositor should
    consume generated mattes rather than re-derive the shape.
    """
    return {
        "name": slot.name,
        "x": int(slot.x),
        "y": int(slot.y),
        "width": int(slot.width),
        "height": int(slot.height),
        "radius": int(slot.radius),
        "fit": slot.fit,
        "shadow": float(slot.shadow),
        "shadow_blur": int(slot.shadow_blur),
        "shadow_offset_y": int(slot.shadow_offset_y),
        "opacity": float(slot.opacity),
    }


class SlotBinding(BaseModel):
    """A typed media binding: one manifest slot port bound to a project asset.

    ``name`` is the ``media_bindings[].name`` entry of the VCM manifest,
    ``asset_id`` the bound project asset (``""`` unbinds the port, matching
    ``set_vcm_binding`` semantics). ``fit`` is the host-side placement policy
    resolved from the clip binding (``cover`` default).
    """

    model_config = {"extra": "forbid"}

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    asset_id: str = ""
    fit: Literal["cover", "contain"] = "cover"


#: Manifest slot type -> project asset kind the host must supply.
_SLOT_ASSET_KIND: dict[str, str] = {
    "video_slot": "video",
    "image_slot": "image",
    "model_slot": "model_3d",
}


def bind_slots(
    manifest_bindings: Any,
    clip_bindings: dict[str, str],
    asset_kinds: dict[str, str],
    *,
    clip_id: str = "",
) -> list[SlotBinding]:
    """Type-check clip bindings against the manifest's declared slot ports.

    Returns the bound :class:`SlotBinding` list (sorted by port name, empty
    values dropped). Raises ``PORT_MISMATCH`` for an unknown port, a port
    bound to the wrong asset kind, or an invalid ``fit``; ``MISSING_BINDING``
    for a required port with no asset. This is the H2 typed-binding gate:
    the H1 overlay path still refuses *executing* any binding afterwards as
    ``UNSUPPORTED`` — validation here only makes the refusal precise.
    """
    declared = {binding.name: binding for binding in (manifest_bindings or [])}
    bound = dict(clip_bindings or {})
    unknown = sorted(name for name in bound if name not in declared)
    if unknown:
        raise err(
            "PORT_MISMATCH",
            f"VCM clip {clip_id!r} binds unknown media port(s): "
            f"{', '.join(unknown)}",
            location={"clip_id": clip_id, "ports": unknown},
            details={"clip_id": clip_id, "unknown": unknown,
                     "declared": sorted(declared),
                     "reason": "unknown_media_port"},
            suggestions=[
                {"action": "remove_vcm_binding", "clip_id": clip_id,
                 "reason": "bind only ports declared in the manifest"},
            ],
        )
    resolved: list[SlotBinding] = []
    for name in sorted(declared):
        asset_id = str(bound.get(name, "") or "")
        required = bool(getattr(declared[name], "required", False))
        if not asset_id:
            if required:
                raise err(
                    "MISSING_BINDING",
                    f"VCM clip {clip_id!r} is missing required media binding "
                    f"{name!r}",
                    location={"clip_id": clip_id, "port": name},
                    details={"clip_id": clip_id, "port": name,
                             "reason": "missing_required_binding"},
                    suggestions=[
                        {"action": "set_vcm_binding", "clip_id": clip_id,
                         "port": name,
                         "reason": "bind a project asset or drop the requirement"},
                    ],
                )
            continue
        slot_type = str(getattr(declared[name], "type", ""))
        expected = _SLOT_ASSET_KIND.get(slot_type)
        actual = str((asset_kinds or {}).get(asset_id, "") or "")
        if expected is not None and actual and actual != expected:
            raise err(
                "PORT_MISMATCH",
                f"VCM clip {clip_id!r} binds {asset_id!r} ({actual}) to "
                f"{slot_type} port {name!r}, which needs a {expected} asset",
                location={"clip_id": clip_id, "port": name, "asset_id": asset_id},
                details={"clip_id": clip_id, "port": name, "asset_id": asset_id,
                         "expected": expected, "actual": actual,
                         "reason": "binding_kind_mismatch"},
                suggestions=[
                    {"action": "set_vcm_binding", "clip_id": clip_id,
                     "port": name,
                     "reason": f"bind a {expected} asset to {name!r}"},
                ],
            )
        try:
            resolved.append(SlotBinding(name=name, asset_id=asset_id))
        except Exception as exc:  # noqa: BLE001 - pydantic input boundary
            raise err(
                "PORT_MISMATCH",
                f"VCM clip {clip_id!r} has an invalid binding for port {name!r}",
                location={"clip_id": clip_id, "port": name},
                details={"clip_id": clip_id, "port": name,
                         "reason": "invalid_binding"},
            ) from exc
    return resolved


def _check_canvas(width: int, height: int) -> None:
    if width <= 0 or height <= 0:
        raise ValueError(f"canvas must be positive, got {width}x{height}")


def _check_supersample(supersample: int) -> int:
    if not isinstance(supersample, int):
        raise ValueError(f"supersample must be an integer, got {supersample!r}")
    if supersample < 1 or supersample > _MAX_SUPERSAMPLE:
        raise ValueError(
            f"supersample must be between 1 and {_MAX_SUPERSAMPLE}, "
            f"got {supersample}"
        )
    return supersample


def _scale_alpha(img: Image.Image, factor: float) -> Image.Image:
    """Multiply 8-bit alpha by ``factor`` in [0, 1], rounding once per pixel."""
    if factor >= 1.0:
        return img
    lut = [int(round(v * factor)) for v in range(256)]
    return img.point(lut)


def _slot_alpha(
    width: int,
    height: int,
    slot: VideoSlot,
    supersample: int,
    offset_y: int = 0,
) -> Image.Image:
    """Supersampled rounded-rect coverage, downsampled to canvas size."""
    scale = supersample
    canvas = Image.new("L", (width * scale, height * scale), 0)
    draw = ImageDraw.Draw(canvas)
    # Pillow coordinates are inclusive; ``- 1`` keeps the span exactly slot-
    # sized after supersampling instead of one subpixel wide.
    left = slot.x * scale
    top = (slot.y + offset_y) * scale
    right = (slot.x + slot.width) * scale - 1
    bottom = (slot.y + slot.height + offset_y) * scale - 1
    draw.rounded_rectangle(
        (left, top, right, bottom),
        radius=clamp_radius(slot) * scale,
        fill=255,
    )
    return canvas.resize((width, height), _LANCZOS)


def rounded_rect_matte(
    width: int,
    height: int,
    slot: VideoSlot,
    *,
    supersample: int = 4,
) -> Image.Image:
    """Antialiased ``L`` matte: white inside the slot, black outside.

    The slot is drawn at ``slot.x``/``slot.y`` and clipped by the canvas. The
    matte carries straight alpha; ``slot.opacity`` scales it, rounded once.
    """
    _check_canvas(width, height)
    _check_supersample(supersample)
    matte = _slot_alpha(width, height, slot, supersample)
    return _scale_alpha(matte, slot.opacity)


def shadow_matte(
    width: int,
    height: int,
    slot: VideoSlot,
    *,
    supersample: int = 4,
) -> Image.Image | None:
    """Soft drop-shadow ``L`` matte, or ``None`` when ``shadow <= 0``.

    The slot shape is offset by ``shadow_offset_y``, blurred by
    ``shadow_blur`` in output pixels, then scaled by ``shadow``. It is an
    independent layer drawn *under* the video; ``slot.opacity`` does not
    affect it.
    """
    if slot.shadow <= 0:
        return None
    _check_canvas(width, height)
    _check_supersample(supersample)
    alpha = _slot_alpha(
        width, height, slot, supersample, offset_y=slot.shadow_offset_y
    )
    if slot.shadow_blur > 0:
        alpha = alpha.filter(
            ImageFilter.GaussianBlur(radius=float(slot.shadow_blur))
        )
    return _scale_alpha(alpha, slot.shadow)


def matte_png_bytes(matte: Image.Image) -> bytes:
    """Deterministic 8-bit PNG bytes (no timestamp metadata) for cache/tests."""
    buf = io.BytesIO()
    matte.save(buf, format="PNG", optimize=False)
    return buf.getvalue()

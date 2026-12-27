"""Template compatibility, override validation, and typed-op compiler (P04)."""
from __future__ import annotations

import re
from typing import Any

from vidcraft.domain.errors import err
from vidcraft.render.design_tokens import (
    BrandKit,
    Color,
    aspect_of_dimensions,
    canvas_spec_for_dimensions,
    validate_vietnamese_font_chain,
)
from vidcraft.render.subtitle_ass import fit_caption_to_safe_zone
from vidcraft.templates.registry import TemplateRegistry, builtin_registry
from vidcraft.templates.schema import (
    KNOWN_CAPABILITIES,
    CompatibilityResult,
    CompilationResult,
    CompileContext,
    TemplateSpec,
)

_INSTANCE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$")


def _slug(value: str, *, upper: bool = False, limit: int = 24) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", str(value or "")).strip("_")
    cleaned = cleaned[:limit] or "TPL"
    return cleaned.upper() if upper else cleaned.lower()


def _resolve_brand_kit(value: Any) -> BrandKit | None:
    if value is None:
        return None
    if isinstance(value, BrandKit):
        return value
    if isinstance(value, dict) and isinstance(value.get("colors"), dict):
        value = {
            **value,
            "colors": {
                key: (Color(hex=val) if isinstance(val, str) else val)
                for key, val in value["colors"].items()
            },
        }
    try:
        return BrandKit.model_validate(value)
    except Exception as exc:  # noqa: BLE001
        raise err(
            "SCHEMA", f"Invalid brand_kit: {exc}",
            location={"brand_kit": "invalid"},
            suggestions=[{"action": "provide BrandKit colors/fonts/logo/watermark fields"}],
        ) from None


def resolve_compatible_template(
    template_id_or_spec: str | TemplateSpec,
    *,
    aspect: str | None = None,
    capabilities: list[str] | None = None,
    registry: TemplateRegistry | None = None,
) -> tuple[TemplateSpec, CompatibilityResult]:
    """Resolve aspect/capability compatibility with declarative fallback."""
    reg = registry or builtin_registry()
    requested_spec = (
        template_id_or_spec if isinstance(template_id_or_spec, TemplateSpec)
        else reg.get(template_id_or_spec)
    )
    caps = (
        list(capabilities) if capabilities is not None
        else sorted(KNOWN_CAPABILITIES)
    )
    unknown_caps = set(caps) - KNOWN_CAPABILITIES
    if unknown_caps:
        raise err("SCHEMA", f"Unknown capability(ies): {sorted(unknown_caps)}",
                  location={"capabilities": caps},
                  suggestions=[{"capabilities": sorted(KNOWN_CAPABILITIES)}])
    req_aspect = str(aspect or "").strip() or (
        "16:9" if "16:9" in requested_spec.supported_aspects
        else requested_spec.supported_aspects[0]
    )
    warnings: list[str] = []
    aspect_fallback = False
    if req_aspect not in requested_spec.supported_aspects:
        aspect_fallback = True
        eff_aspect = (
            requested_spec.fallback.aspect
            if requested_spec.fallback.aspect in requested_spec.supported_aspects
            else requested_spec.supported_aspects[0]
        )
        warnings.append(
            f"ASPECT_FALLBACK: {req_aspect!r} unsupported by {requested_spec.id}; "
            f"using {eff_aspect!r}"
        )
    else:
        eff_aspect = req_aspect

    effective_spec = requested_spec
    effective_caps = set(caps)
    missing: list[str] = sorted({str(c) for c in (set(requested_spec.required_capabilities) - effective_caps)})
    template_fallback = False
    if missing:
        if requested_spec.fallback.on_missing_capabilities == "reject":
            raise err(
                "UNSUPPORTED",
                f"Template {requested_spec.id} requires missing capabilities {missing}",
                location={"template_id": requested_spec.id,
                          "capabilities": missing},
                suggestions=[{"capabilities": list(requested_spec.required_capabilities)}],
            )
        fallback_id = requested_spec.fallback.template_id
        try:
            candidate = (
                requested_spec if fallback_id == requested_spec.id
                else reg.get(fallback_id)
            )
        except Exception:  # noqa: BLE001
            candidate = None
        if candidate is None or candidate.id == requested_spec.id:
            raise err(
                "UNSUPPORTED",
                f"Template {requested_spec.id} requires missing capabilities {missing} "
                "and has no usable fallback",
                location={"template_id": requested_spec.id,
                          "capabilities": missing},
            )
        still_missing: list[str] = sorted({str(c) for c in (set(candidate.required_capabilities) - effective_caps)})
        if still_missing:
            raise err(
                "UNSUPPORTED",
                f"Template fallback {candidate.id} also requires missing "
                f"capabilities {still_missing}",
                location={"template_id": requested_spec.id,
                          "fallback_template_id": candidate.id,
                          "capabilities": still_missing},
            )
        effective_spec = candidate
        template_fallback = True
        warnings.append(
            f"TEMPLATE_FALLBACK: {requested_spec.id} requires {missing}; "
            f"using fallback template {candidate.id}"
        )
        if req_aspect not in candidate.supported_aspects:
            aspect_fallback = True
            eff_aspect = (
                candidate.fallback.aspect
                if candidate.fallback.aspect in candidate.supported_aspects
                else candidate.supported_aspects[0]
            )
            warnings.append(
                f"ASPECT_FALLBACK: {req_aspect!r} unsupported by fallback "
                f"{candidate.id}; using {eff_aspect!r}"
            )
        elif aspect_fallback and eff_aspect not in candidate.supported_aspects:
            eff_aspect = candidate.supported_aspects[0]
    fallback_used = aspect_fallback or template_fallback
    result = CompatibilityResult(
        requested_template_id=requested_spec.id,
        effective_template_id=effective_spec.id,
        requested_aspect=req_aspect,
        effective_aspect=eff_aspect,
        requested_capabilities=caps,
        required_capabilities=list(effective_spec.required_capabilities),
        missing_capabilities=missing,
        compatible=not missing and not aspect_fallback,
        fallback_used=fallback_used,
        aspect_fallback_used=aspect_fallback,
        template_fallback_used=template_fallback,
        warnings=warnings,
    )
    return effective_spec, result


def check_compatibility(
    template_id_or_spec: str | TemplateSpec,
    *,
    aspect: str | None = None,
    capabilities: list[str] | None = None,
    registry: TemplateRegistry | None = None,
) -> CompatibilityResult:
    """Public compatibility check (returns result, including fallback info)."""
    _spec, result = resolve_compatible_template(
        template_id_or_spec, aspect=aspect, capabilities=capabilities,
        registry=registry,
    )
    return result


def resolve_overrides(
    spec: TemplateSpec,
    overrides: dict[str, Any] | None,
) -> dict[str, Any]:
    """Validate param overrides against ranges/choices and return effective params."""
    raw = dict(overrides or {})
    unknown = sorted(set(raw) - set(spec.params))
    if unknown:
        raise err(
            "SCHEMA",
            f"Unknown override parameter(s) {unknown} for template {spec.id}",
            location={"template_id": spec.id, "overrides": unknown},
            suggestions=[{"valid_params": sorted(spec.params)}],
        )
    effective = spec.param_defaults()
    for name, value in raw.items():
        param = spec.params[name]
        try:
            effective[name] = param.validate_value(value)
        except ValueError as exc:
            raise err(
                "SCHEMA",
                f"Invalid override {name!r} for template {spec.id}: {exc}",
                location={"template_id": spec.id, "param": name},
                details={
                    "type": param.type, "min": param.min, "max": param.max,
                    "choices": param.choices, "default": param.default,
                },
                suggestions=[{"param": name, "range": [param.min, param.max]}
                             if param.min is not None or param.max is not None
                             else {"param": name, "choices": param.choices}],
            ) from None
    return effective


def _palette_with_brand(spec: TemplateSpec, params: dict[str, Any],
                        brand: BrandKit | None,
                        explicitly_overridden: set[str]) -> dict[str, str]:
    palette = spec.palette.hex_map()
    if brand is not None:
        aliases = {
            "primary": "accent", "secondary": "accent_alt",
            "accent": "accent", "accent_alt": "accent_alt",
            "background": "background", "surface": "surface",
            "text": "text", "muted": "muted", "outline": "outline",
            "foreground": "text",
        }
        ordered_colors = sorted(
            brand.colors.items(),
            key=lambda item: 0 if str(item[0]).lower() in ("primary", "secondary",
                                                            "foreground") else 1,
        )
        for key, value in ordered_colors:
            role = aliases.get(str(key).lower())
            if role:
                palette[role] = value.hex
    if "accent_color" in explicitly_overridden:
        palette["accent"] = str(params["accent_color"])
    return palette


def _safe_asset_list(context: CompileContext) -> set[str] | None:
    if context.available_assets is None:
        return None
    return set(context.available_assets)


def _motion_ops(clip_id: str, component: Any, duration: int,
                instance_id: str) -> list[dict[str, Any]]:
    preset = component.preset
    intensity = float(component.intensity)
    if preset == "none" or intensity <= 0.0 or duration < 3:
        return []
    ops: list[dict[str, Any]] = []
    fade_in = min(int(component.fade_in_frames), max(0, duration // 3))
    fade_out = min(int(component.fade_out_frames), max(0, duration // 3))
    if preset in ("fade", "slide_up", "ken_burns", "pop"):
        keys: list[dict[str, Any]] = []
        if fade_in > 0:
            keys.append({"frame": 0, "value": 0.0, "interp": "linear"})
            keys.append({"frame": fade_in, "value": 1.0, "interp": "linear"})
        else:
            keys.append({"frame": 0, "value": 1.0, "interp": "linear"})
        if fade_out > 0:
            out_start = max(fade_in + 1 if fade_in > 0 else 0, duration - 1 - fade_out)
            # Ensure strictly increasing keyframe frames.
            if out_start <= keys[-1]["frame"]:
                out_start = keys[-1]["frame"] + 1
            if out_start < duration - 1:
                keys.append({"frame": out_start, "value": 1.0, "interp": "linear"})
                keys.append({"frame": duration - 1, "value": 0.0, "interp": "linear"})
        dedup: dict[int, dict[str, Any]] = {}
        for key in keys:
            dedup[int(key["frame"])] = key
        ordered = [dedup[frame] for frame in sorted(dedup)]
        if len(ordered) >= 2:
            ops.append({
                "op": "motion_add", "clip_id": clip_id, "property": "opacity",
                "keyframes": ordered, "mode": "replace",
                "template_instance_id": instance_id,
            })
    if preset == "pop" and duration >= 4:
        fin = max(1, min(fade_in or 4, duration - 2))
        start_scale = round(max(0.1, 1.0 - 0.16 * intensity), 3)
        peak_scale = round(min(4.0, 1.0 + 0.06 * intensity), 3)
        end_frame = max(fin + 1, min(duration - 1, fin + 6))
        scale_keys: list[dict[str, Any]] = [
            {"frame": 0, "value": start_scale, "interp": "smooth"},
            {"frame": fin, "value": peak_scale, "interp": "smooth"},
            {"frame": end_frame, "value": 1.0, "interp": "smooth"},
        ]
        # Keep unique frame numbers while preserving at least two keys.
        unique: dict[int, dict[str, Any]] = {}
        for key in scale_keys:
            unique[int(key["frame"])] = key
        ordered_scale = [unique[f] for f in sorted(unique)]
        if len(ordered_scale) >= 2:
            ops.append({
                "op": "motion_add", "clip_id": clip_id, "property": "scale",
                "keyframes": ordered_scale, "mode": "replace",
                "template_instance_id": instance_id,
            })
    return ops


def _text_style(palette: dict[str, str], size_px: int, outline_px: int,
                font_stack: list[str], position: str, max_lines: int,
                fill_key: str = "text", align: str = "center") -> dict[str, Any]:
    fill = palette.get(fill_key, palette.get("text", "#FFFFFF"))
    return {
        "size_px": int(size_px),
        "fill": fill,
        "outline": palette.get("outline", "#000000"),
        "outline_px": int(outline_px),
        "font_stack": list(font_stack),
        "position": position,
        "align": align,
        "max_lines": int(max_lines),
        "bold": True,
    }


def _parse_cues(raw: list[Any], duration: int, fps: float,
                default_text: str, default_lang: str) -> list[dict[str, Any]]:
    items = list(raw) if raw else ([default_text] if default_text.strip() else [])
    if not items:
        return []
    cues: list[dict[str, Any]] = []
    any_timed = any(
        isinstance(item, dict) and any(k in item for k in (
            "start_frame", "duration_frames", "start_sec", "end_sec",
            "duration_sec"))
        for item in items
    )
    share = max(1, duration // max(1, len(items)))
    for idx, item in enumerate(items):
        if isinstance(item, str):
            cue: dict[str, Any] = {"text": item}
        elif isinstance(item, dict):
            cue = dict(item)
        else:
            continue
        text = str(cue.get("text") or "").strip()
        if not text:
            continue
        if "start_frame" in cue and cue["start_frame"] is not None:
            start = int(cue["start_frame"])
        elif "start_sec" in cue and cue["start_sec"] is not None:
            start = int(round(float(cue["start_sec"]) * fps))
        elif any_timed:
            start = 0
        else:
            start = idx * share
        if "duration_frames" in cue and cue["duration_frames"] is not None:
            dur = int(cue["duration_frames"])
        elif "end_frame" in cue and cue["end_frame"] is not None:
            dur = int(cue["end_frame"]) - start
        elif "duration_sec" in cue and cue["duration_sec"] is not None:
            dur = int(round(float(cue["duration_sec"]) * fps))
        elif "end_sec" in cue and cue["end_sec"] is not None:
            dur = int(round(float(cue["end_sec"]) * fps)) - start
        elif any_timed:
            dur = duration - start
        else:
            dur = share
        start = max(0, min(max(0, duration - 1), start))
        dur = max(1, min(dur, max(1, duration - start)))
        cues.append({
            "text": text, "start_frame": start, "duration_frames": dur,
            "lang": str(cue.get("lang") or default_lang),
            "words": cue.get("words"),
        })
    return cues


def _brand_overlay_plan(spec: TemplateSpec, params: dict[str, Any],
                        brand: BrandKit | None, context: CompileContext,
                        available: set[str] | None, warnings: list[str]
                        ) -> list[dict[str, Any]]:
    if not bool(params.get("watermark_enabled", True)):
        return []
    overlays: list[dict[str, Any]] = []
    mode = spec.watermark
    if brand is not None and mode in ("logo", "both") and brand.logo is not None:
        overlays.append({"role": "logo", "overlay": brand.logo})
    if brand is not None and mode in ("watermark", "both") and brand.watermark is not None:
        overlays.append({"role": "watermark", "overlay": brand.watermark})
    # Explicit per-call asset ids override/add brand-kit wiring.
    if context.logo_asset_id and mode in ("logo", "both") and not any(
            item["role"] == "logo" for item in overlays):
        from vidcraft.render.design_tokens import BrandOverlay

        overlays.append({"role": "logo",
                         "overlay": BrandOverlay(asset_id=context.logo_asset_id)})
    if context.watermark_asset_id and mode in ("watermark", "both") and not any(
            item["role"] == "watermark" for item in overlays):
        from vidcraft.render.design_tokens import BrandOverlay

        overlays.append({"role": "watermark",
                         "overlay": BrandOverlay(
                             asset_id=context.watermark_asset_id,
                             position="bottom_left")})
    kept: list[dict[str, Any]] = []
    for item in overlays:
        overlay = item["overlay"]
        asset_id = str(overlay.asset_id or "").strip()
        if item["role"] == "logo" and context.logo_asset_id:
            asset_id = context.logo_asset_id
        if item["role"] == "watermark" and context.watermark_asset_id:
            asset_id = context.watermark_asset_id
        if not asset_id:
            continue
        if available is not None and asset_id not in available:
            warnings.append(
                f"BRAND_OVERLAY_ASSET_MISSING: {item['role']} asset "
                f"{asset_id!r} is not in the project manifest; skipped"
            )
            continue
        if overlay.opacity < 0.999:
            warnings.append(
                "BRAND_OVERLAY_OPACITY: static opacity is not rendered by the "
                "overlay transform; using full opacity"
            )
        kept.append({**item, "asset_id": asset_id, "overlay": overlay})
    return kept


def compile_template(
    template_id_or_spec: str | TemplateSpec,
    context: CompileContext | None = None,
    *,
    registry: TemplateRegistry | None = None,
) -> CompilationResult:
    """Compile a template into tagged standard timeline_patch operations."""
    ctx = context or CompileContext()
    reg = registry or builtin_registry()
    instance_id = str(ctx.instance_id or "default").strip() or "default"
    if not _INSTANCE_RE.match(instance_id):
        raise err(
            "SCHEMA", f"Invalid template instance_id {instance_id!r}",
            location={"instance_id": instance_id},
            suggestions=[{"hint": "use 1-48 chars [A-Za-z0-9_-]"}],
        )
    spec, compat = resolve_compatible_template(
        template_id_or_spec, aspect=ctx.aspect,
        capabilities=ctx.capabilities, registry=reg,
    )
    effective = resolve_overrides(spec, ctx.overrides)
    brand = _resolve_brand_kit(ctx.brand_kit)
    warnings: list[str] = list(compat.warnings)
    palette = _palette_with_brand(
        spec, effective, brand, set((ctx.overrides or {}).keys())
    )

    # Font chain: explicit override > brand kit fonts > param default.
    raw_font_stack = str(effective.get("font_stack") or "").strip()
    if "font_stack" not in (ctx.overrides or {}) and brand and brand.fonts:
        raw_font_stack = ",".join(brand.fonts)
    font_result = validate_vietnamese_font_chain(raw_font_stack or None)
    warnings.extend(font_result.warnings)
    font_stack = font_result.effective_stack
    primary_font = font_result.resolved_face or (
        font_stack[0] if font_stack else "DejaVu Sans"
    )

    width = int(ctx.canvas_width or 1080)
    height = int(ctx.canvas_height or 1920)
    canvas = canvas_spec_for_dimensions(width, height)
    duration = max(int(ctx.duration_frames or 0),
                   int(ctx.project_duration_frames or 0))
    if duration <= 0:
        duration = max(30, int(round(float(effective.get("_duration_sec", 3.0)) * (
            int(ctx.fps_num) / max(1, int(ctx.fps_den))))))
    fps = int(ctx.fps_num) / max(1, int(ctx.fps_den))
    safe_margin = int(effective.get("safe_margin_px", 0) or 0)
    lang_default = str(effective.get("lang") or "vi")

    # ---- removal of prior layers tagged with the same instance id --------
    ops: list[dict[str, Any]] = []
    removed_clip_ids: set[str] = set()
    removed_track_ids: set[str] = set()
    used_clip_ids: set[str] = set()
    track_clip_counts: dict[str, int] = {}
    for track in ctx.existing_tracks:
        tid = str(track.get("id") or "")
        clips = list(track.get("clips") or [])
        remaining = 0
        for clip in clips:
            cid = str(clip.get("id") or "")
            if str(clip.get("template_instance_id") or "") == instance_id:
                if cid:
                    ops.append({"op": "remove_clip", "clip_id": cid,
                                "template_instance_id": instance_id,
                                "template_role": "teardown"})
                    removed_clip_ids.add(cid)
                continue
            remaining += 1
            if cid:
                used_clip_ids.add(cid)
        track_clip_counts[tid] = remaining
        if (str(track.get("template_instance_id") or "") == instance_id
                and remaining == 0):
            ops.append({"op": "remove_track", "track_id": tid,
                        "template_instance_id": instance_id,
                        "template_role": "teardown"})
            removed_track_ids.add(tid)
    remaining_tracks = {
        str(track.get("id") or "") for track in ctx.existing_tracks
        if str(track.get("id") or "") not in removed_track_ids
    }

    def alloc_clip_id(role: str, idx: int = 0) -> str:
        base = f"tpl_{_slug(instance_id, limit=12)}_{_slug(spec.id, limit=20)}_{role}"
        if idx:
            base = f"{base}_{idx}"
        cand = base[:64]
        n = 2
        while cand in used_clip_ids:
            suffix = f"_{n}"
            cand = f"{base[:64 - len(suffix)]}{suffix}"
            n += 1
        used_clip_ids.add(cand)
        return cand

    def track_id(prefix: str, role: str) -> str:
        return f"{prefix}_{_slug(spec.id, upper=True, limit=18)}_{_slug(instance_id, upper=True, limit=12)}_{role.upper()}"[:64]

    def ensure_track(tid: str, ttype: str, role: str) -> None:
        if tid not in remaining_tracks:
            ops.append({
                "op": "add_track", "track_id": tid, "type": ttype,
                "template_instance_id": instance_id, "template_role": role,
            })
            remaining_tracks.add(tid)

    components: dict[str, Any] = {
        "palette": palette,
        "caption": spec.caption.model_dump(),
        "title": spec.title.model_dump(),
        "motion": spec.motion.model_dump(),
        "audio": spec.audio.model_dump(),
        "font": font_result.model_dump(),
        "brand_overlays": [],
    }
    preview: dict[str, Any] = {
        "template_id": spec.id, "template_name": spec.name,
        "version": spec.version, "aspect": compat.effective_aspect,
        "canvas": {"width": width, "height": height},
        "safe_box": list(canvas.safe_box()),
        "palette": palette, "font": font_result.model_dump(),
        "title": None, "captions": [], "brand_overlays": [],
    }

    # ---- motion base clips ------------------------------------------------
    if spec.motion.preset == "ken_burns" and spec.motion.intensity > 0:
        for track in ctx.existing_tracks:
            if track.get("type") not in ("video", "overlay"):
                continue
            for clip in track.get("clips") or []:
                cid = str(clip.get("id") or "")
                if not cid or cid in removed_clip_ids or clip.get("asset_id") in (None, ""):
                    continue
                dur = int(clip.get("duration_frames") or 0)
                if dur < 4:
                    continue
                scale_end = round(1.0 + 0.08 * float(spec.motion.intensity), 3)
                ops.append({
                    "op": "motion_add", "clip_id": cid, "property": "scale",
                    "keyframes": [
                        {"frame": 0, "value": 1.0, "interp": "linear"},
                        {"frame": max(1, dur - 1), "value": scale_end, "interp": "linear"},
                    ],
                    "mode": "replace", "template_instance_id": instance_id,
                    "template_role": "base_motion",
                })

    # ---- title layer ------------------------------------------------------
    title_text = str(effective.get("title_text") or "").strip()
    show_title = bool(effective.get("show_title", True)) and bool(spec.title.enabled)
    title_layout = None
    if show_title and title_text:
        title_size = int(effective.get("title_size") or spec.title.size_px)
        title_layout = fit_caption_to_safe_zone(
            title_text, canvas, size_px=title_size,
            font_stack=font_stack, max_lines=spec.title.max_lines,
            position=spec.title.position, align="center",
            margin_px=safe_margin,
        )
        warnings.extend(title_layout.warnings)
        title_track = track_id("T", "title")
        ensure_track(title_track, "text", "title")
        title_clip = alloc_clip_id("title")
        title_dur = max(1, min(duration, max(30, int(round(duration * 0.45)))))
        title_style = _text_style(
            palette, title_layout.font_size, max(1, spec.caption.outline_px),
            font_stack, spec.title.position, spec.title.max_lines,
            fill_key=spec.title.fill_key,
        )
        ops.append({
            "op": "add_text", "track_id": title_track, "clip_id": title_clip,
            "text": title_layout.text, "start_frame": 0,
            "duration_frames": title_dur, "style_id": spec.title.style_id,
            "lang": lang_default, "font_family": primary_font,
            "text_style": title_style,
            "template_instance_id": instance_id, "template_role": "title",
        })
        ops.extend(_motion_ops(title_clip, spec.motion, title_dur, instance_id))
        preview["title"] = title_layout.model_dump(mode="json")

    # ---- caption layer(s) -------------------------------------------------
    caption_cues = _parse_cues(
        ctx.captions, duration, fps,
        str(effective.get("caption_text") or ""), lang_default,
    )
    caption_style_id = str(effective.get("caption_style") or spec.caption.style_id)
    caption_track = track_id("T", "caption")
    caption_layouts: list[dict[str, Any]] = []
    if caption_cues:
        ensure_track(caption_track, "text", "caption")
        caption_size = int(effective.get("caption_size") or 72)
        for idx, cue in enumerate(caption_cues):
            raw_text = cue["text"]
            if spec.caption.uppercase:
                raw_text = raw_text.upper()
            layout = fit_caption_to_safe_zone(
                raw_text, canvas, size_px=caption_size,
                font_stack=font_stack, max_lines=spec.caption.max_lines,
                position=spec.caption.position, align="center",
                margin_px=safe_margin,
            )
            warnings.extend(f"CAPTION_{w}" if not w.startswith("CAPTION_") else w
                            for w in layout.warnings)
            clip_id = alloc_clip_id("caption", idx if idx else 0)
            style = _text_style(
                palette, layout.font_size, spec.caption.outline_px,
                font_stack, spec.caption.position, spec.caption.max_lines,
            )
            ops.append({
                "op": "add_text", "track_id": caption_track, "clip_id": clip_id,
                "text": layout.text, "start_frame": int(cue["start_frame"]),
                "duration_frames": int(cue["duration_frames"]),
                "style_id": caption_style_id, "lang": cue["lang"],
                "font_family": primary_font, "text_style": style,
                "template_instance_id": instance_id,
                "template_role": "caption",
            })
            words = cue.get("words")
            if isinstance(words, list) and words:
                ops.append({
                    "op": "caption_words", "clip_id": clip_id,
                    "words": words, "mode": "replace",
                })
                if spec.caption.karaoke and effective.get("karaoke_highlight"):
                    ops.append({
                        "op": "motion_add", "clip_id": clip_id,
                        "property": "opacity",
                        "keyframes": [
                            {"frame": 0, "value": 1.0, "interp": "hold"},
                            {"frame": max(1, int(cue["duration_frames"]) - 1),
                             "value": 1.0, "interp": "hold"},
                        ],
                        "mode": "append",
                    })
            ops.extend(_motion_ops(
                clip_id, spec.motion, int(cue["duration_frames"]), instance_id
            ))
            layout_dump = layout.model_dump(mode="json")
            layout_dump["clip_id"] = clip_id
            caption_layouts.append(layout_dump)
    preview["captions"] = caption_layouts

    # ---- brand logo / watermark overlays ----------------------------------
    available = _safe_asset_list(ctx)
    overlay_plan = _brand_overlay_plan(spec, effective, brand, ctx,
                                       available, warnings)
    overlay_summaries: list[dict[str, Any]] = []
    for item in overlay_plan:
        overlay = item["overlay"]
        role = str(item["role"])
        asset_id = str(item["asset_id"])
        start = max(0, min(max(0, duration - 1), int(overlay.start_frame)))
        dur = int(overlay.duration_frames)
        dur = max(1, min(duration - start if dur <= 0 else dur, duration - start))
        ov_track = track_id("O", role)
        ensure_track(ov_track, "overlay", role)
        ov_clip = alloc_clip_id(role)
        ops.append({
            "op": "insert_clip", "track_id": ov_track, "clip_id": ov_clip,
            "asset_id": asset_id, "at_frame": start,
            "duration_frames": dur, "src_in": 0,
            "template_instance_id": instance_id, "template_role": role,
        })
        logo_w = max(16, int(round(width * float(overlay.width_ratio))))
        scale = round(max(0.1, min(8.0, logo_w / 480.0)), 4)
        margin = int(overlay.margin_px)
        est_h = int(round(logo_w * 9 / 16))
        positions = {
            "top_left": (margin, margin),
            "top_right": (max(0, width - logo_w - margin), margin),
            "bottom_left": (margin, max(0, height - est_h - margin)),
            "bottom_right": (max(0, width - logo_w - margin),
                             max(0, height - est_h - margin)),
            "center": (max(0, (width - logo_w) // 2),
                       max(0, (height - est_h) // 2)),
        }
        x, y = positions.get(overlay.position, positions["top_right"])
        ops.append({
            "op": "set_transform", "clip_id": ov_clip,
            "transform": {"scale": scale, "x": float(x), "y": float(y)},
        })
        if spec.motion.preset in ("fade", "pop", "slide_up") and dur >= 4:
            fade = max(1, min(int(spec.motion.fade_in_frames) or 6, dur - 2))
            ops.append({
                "op": "motion_add", "clip_id": ov_clip, "property": "opacity",
                "keyframes": [
                    {"frame": 0, "value": 0.0, "interp": "linear"},
                    {"frame": fade, "value": 1.0, "interp": "linear"},
                ],
                "mode": "replace", "template_instance_id": instance_id,
                "template_role": role,
            })
        summary = {
            "role": role, "asset_id": asset_id,
            "position": overlay.position, "scale": scale,
            "x": x, "y": y, "start_frame": start, "duration_frames": dur,
            "clip_id": ov_clip, "track_id": ov_track,
        }
        overlay_summaries.append(summary)
        preview["brand_overlays"].append(summary)
    components["brand_overlays"] = overlay_summaries

    # ---- audio presets ----------------------------------------------------
    audio = spec.audio
    loudness_target = float(effective.get("loudness_lufs")
                            or audio.loudness_target_lufs)
    ops.append({
        "op": "set_loudness", "target_lufs": loudness_target,
        "true_peak": audio.true_peak, "enabled": True, "mode": "single",
        "template_instance_id": instance_id, "template_role": "audio",
    })
    if audio.ducking:
        existing_track_ids = {
            str(track.get("id") or "") for track in ctx.existing_tracks
        }
        music = [tid for tid in audio.music_tracks if tid in existing_track_ids]
        if music:
            ops.append({
                "op": "set_ducking", "voice_track": audio.voice_track,
                "music_tracks": music,
                "threshold_db": audio.duck_threshold_db,
                "ratio": audio.duck_ratio,
                "template_instance_id": instance_id,
                "template_role": "audio",
            })
        else:
            warnings.append(
                "AUDIO_DUCKING_SKIPPED: no configured music track exists yet"
            )

    # ---- metadata op (recorded in timeline + mirrored to manifest) --------
    brand_dump = brand.model_dump(mode="json") if brand is not None else None
    manifest = {
        "template_id": spec.id,
        "template_name": spec.name,
        "template_version": spec.version,
        "template_schema_version": spec.schema_version,
        "template_instance_id": instance_id,
        "template_aspect": compat.effective_aspect,
        "template_params": effective,
    }
    if brand_dump is not None:
        manifest["brand_kit"] = brand_dump
    ops.append({
        "op": "set_template_meta",
        "template_id": spec.id, "template_version": spec.version,
        "template_instance_id": instance_id,
        "template_aspect": compat.effective_aspect,
        "template_params": effective,
        "brand_kit": brand_dump,
    })

    return CompilationResult(
        template_id=spec.id, template_name=spec.name,
        template_version=spec.version, schema_version=spec.schema_version,
        instance_id=instance_id, aspect=compat.effective_aspect,
        effective_params=effective, compatibility=compat,
        components=components, ops=ops, warnings=warnings,
        preview=preview, manifest=manifest,
    )


def compile_template_for_project(
    project: Any,
    template_id_or_spec: str | TemplateSpec,
    *,
    instance_id: str = "default",
    overrides: dict[str, Any] | None = None,
    aspect: str | None = None,
    brand_kit: Any | None = None,
    captions: list[Any] | None = None,
    capabilities: list[str] | None = None,
    available_assets: list[str] | None = None,
    logo_asset_id: str = "",
    watermark_asset_id: str = "",
) -> CompilationResult:
    """Compile against a live :class:`vidcraft.domain.models.Project`."""
    existing_tracks = [
        {
            "id": track.id, "type": track.type,
            "template_instance_id": track.template_instance_id or "",
            "clips": [
                {
                    "id": clip.id, "asset_id": clip.asset_id,
                    "duration_frames": clip.duration_frames,
                    "template_instance_id": clip.template_instance_id or "",
                }
                for clip in track.clips
            ],
        }
        for track in project.tracks
    ]
    ctx = CompileContext(
        project_id=project.project_id,
        revision=project.revision,
        canvas_width=int(project.canvas.width),
        canvas_height=int(project.canvas.height),
        fps_num=int(project.timebase.fps_num),
        fps_den=int(project.timebase.fps_den),
        project_duration_frames=int(project.duration_frames()),
        aspect=aspect or aspect_of_dimensions(int(project.canvas.width),
                                              int(project.canvas.height)),
        instance_id=instance_id,
        overrides=dict(overrides or {}),
        brand_kit=brand_kit,
        captions=list(captions or []),
        capabilities=capabilities,
        available_assets=available_assets,
        logo_asset_id=logo_asset_id,
        watermark_asset_id=watermark_asset_id,
        existing_tracks=existing_tracks,
    )
    return compile_template(template_id_or_spec, ctx)


def color_hex(value: Any) -> str:
    """Expose validated hex for API/UI consumers."""
    return value.hex if isinstance(value, Color) else str(value)

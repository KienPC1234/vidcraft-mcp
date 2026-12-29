"""Content-addressed cache keys for VCM frames and rendered segments (v3.6 §28, §41).

The module is deliberately pure: it reads no environment variable, clock,
workspace path or cache directory, and performs no filesystem or network I/O.
Given the same arguments it returns the same 64-character SHA-256 hex digest on
every host and Python run.

Payload format
--------------
Every named key is::

    sha256(canonical_json([CACHE_KEY_VERSION, namespace, *parts]).encode("utf-8"))

:func:`key_payload` builds that list and every builder uses it, so changing
:data:`CACHE_KEY_VERSION` invalidates every key at once.  ``key_payload`` is
also exposed for callers that want to inspect or persist the exact bytes that
were hashed.  :func:`hash_key` itself is the unversioned primitive: it hashes
``canonical_json(list(parts))`` exactly, as documented by its signature.

Conventions shared by every key builder
---------------------------------------
* Mapping order is irrelevant: :func:`canonical_json` sorts keys.
* Sequence order is significant (asset lists, layer stacks, composite frames).
  Callers that have a set of hashes must pass ``sorted(...)``.
* ``None`` and a missing mapping key are different inputs.  ``canonical_json``
  renders null explicitly, so ``{"a": None}`` and ``{}`` have different keys.
  Callers pass ``None`` explicitly when an input is intentionally absent.
* The builders add no implicit inputs: no absolute host path, cwd, user name,
  environment value, timestamp, secret or random nonce.  A caller that passes
  such a value hashes it deliberately; keys must therefore be built from
  portable ids, relative names and content hashes.
* ``default=str`` is a last-resort serialisation for non-JSON values.  Passing
  a :class:`pathlib.Path` would hash its textual path, not its contents, and an
  absolute path would appear in the payload.  Pass a content hash instead.
  Sets and other unordered containers are not canonicalised: use a sorted list.

Key hierarchy (v3.6 §41)
-----------------------
``vcm_bundle_key`` -> ``scene_frame_key`` -> ``composite_key`` ->
``output_segment_key``.  A change invalidates that level and everything below
it, never the other way around.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Sequence
from typing import Any

from vidcraft.domain.models import Timebase
from vidcraft.render.ir_v2 import IRNodeV2, RenderPlanV2

#: Cache key scheme version.  Part of every payload; bump on any key-layout
#: change so old artifacts are not mistaken for current ones.
CACHE_KEY_VERSION = "1"
INCREMENTAL_CHUNK_VERSION = "inc-chunk/1"
AUDIO_BED_VERSION = "inc-audio/1"


def canonical_json(obj: Any) -> str:
    """Return deterministic JSON text for ``obj``.

    Dict keys are sorted, whitespace is removed and non-ASCII text stays
    readable (``ensure_ascii=False``).  Values that JSON cannot encode fall
    back to ``str(value)``; see the module docstring for that caveat.
    """
    return json.dumps(
        obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )


def key_payload(
    namespace: str,
    *parts: Any,
    version: str | None = None,
) -> list[Any]:
    """Return the JSON-ready list hashed for a key.

    Order is ``[version, namespace, *parts]``.  ``version`` defaults to the
    current :data:`CACHE_KEY_VERSION`, resolved at call time so a test or a
    long-lived process can point at another scheme version explicitly.
    Exposed so tests and diagnostic reports can show exactly what a key
    commits to.  Production callers should use the named key builders.
    """
    resolved = CACHE_KEY_VERSION if version is None else version
    return [resolved, namespace, *parts]


def hash_key(*parts: Any) -> str:
    """Return the SHA-256 hex digest of ``canonical_json(list(parts))``."""
    payload = canonical_json(list(parts))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def vcm_bundle_key(
    source_tree_hash: str,
    package_lock_hash: str,
    compiler_version: str,
    target_runtime: str,
    target_profile: str,
) -> str:
    """Key a compiled ``.vcm`` bundle (source tree + lock + toolchain + target)."""
    return hash_key(*key_payload(
        "vcm_bundle",
        source_tree_hash,
        package_lock_hash,
        compiler_version,
        target_runtime,
        target_profile,
    ))


def scene_frame_key(
    bundle_key: str,
    entrypoint: str,
    frame: int,
    props: Any,
    asset_hashes: Any,
    signals: Any,
    font_hashes: Any,
    renderer_version: str,
) -> str:
    """Key one browser-rendered scene frame.

    ``asset_hashes``, ``signals`` and ``font_hashes`` may be mappings or
    ordered lists; list order is part of the key.
    """
    return hash_key(*key_payload(
        "scene_frame",
        bundle_key,
        entrypoint,
        frame,
        props,
        asset_hashes,
        signals,
        font_hashes,
        renderer_version,
    ))


def raw_frame_key(
    asset_hash: str,
    stream: str,
    source_pts: int,
    transform: Any,
    color_profile: str,
    proxy_quality: str,
    decoder_version: str,
) -> str:
    """Key a decoded/transformed raw source frame at one source PTS."""
    return hash_key(*key_payload(
        "raw_frame",
        asset_hash,
        stream,
        source_pts,
        transform,
        color_profile,
        proxy_quality,
        decoder_version,
    ))


def composite_key(
    ordered_input_keys: Sequence[str],
    blend_mask: Any,
    output_frame: int,
    output_colorspace: str,
    alpha_mode: str,
) -> str:
    """Key a composited frame; ``ordered_input_keys`` is bottom-to-top order."""
    return hash_key(*key_payload(
        "composite",
        list(ordered_input_keys),
        blend_mask,
        output_frame,
        output_colorspace,
        alpha_mode,
    ))


def output_segment_key(
    composite_frames: Sequence[str],
    audio_segment: Any,
    encoder_settings: Any,
) -> str:
    """Key an encoded segment built from ordered composite frames + audio."""
    return hash_key(*key_payload(
        "output_segment",
        list(composite_frames),
        audio_segment,
        encoder_settings,
    ))


def _timebase_payload(timebase: Timebase | None) -> Any:
    if timebase is None:
        return None
    return timebase.model_dump(mode="json")


def _node_payload(node: IRNodeV2) -> dict[str, Any]:
    return {
        "id": node.id,
        "kind": node.kind,
        "inputs": node.inputs,
        "params": node.params,
        "start_frame": node.start_frame,
        "duration_frames": node.duration_frames,
        "timebase": _timebase_payload(node.timebase),
        "alpha_mode": node.alpha_mode,
        "color_space": node.color_space,
        "backend_hint": node.backend_hint,
    }


def plan_fingerprint(plan: RenderPlanV2) -> str:
    """Key all render-relevant inputs of ``plan``; diagnostics are excluded.

    ``project_revision`` is deliberately not hashed: it is the timeline's
    optimistic-lock counter, not a render input, so a marker-only edit or an
    unrelated revision bump must not invalidate an unchanged graph.  The
    fingerprint commits to the graph content instead.

    Node list order is preserved (a reorder produces a different fingerprint).
    That can only cause a conservative cache miss, never a false hit.
    """
    return hash_key(*key_payload(
        "render_plan",
        plan.schema_version,
        {"width": plan.width, "height": plan.height},
        _timebase_payload(plan.timebase),
        list(plan.outputs),
        [_node_payload(node) for node in plan.nodes],
    ))


def plan_cache_report(plan: RenderPlanV2, reusable: Iterable[str]) -> dict[str, Any]:
    """Classify plan node ids as reusable or invalidated.

    ``reusable`` is the set of node ids the caller found in cache; ids that do
    not exist in ``plan`` are ignored.  Every plan node not listed is
    invalidated.  The returned lists are sorted and no cache I/O happens here.
    """
    plan_ids = {node.id for node in plan.nodes}
    reusable_ids = {node_id for node_id in reusable if node_id in plan_ids}
    invalidated_ids = plan_ids - reusable_ids
    reusable_sorted = sorted(reusable_ids)
    invalidated_sorted = sorted(invalidated_ids)
    return {
        "reusable_nodes": len(reusable_sorted),
        "invalidated_nodes": len(invalidated_sorted),
        "reusable": reusable_sorted,
        "invalidated": invalidated_sorted,
    }


def manifest_key(entries: Sequence[Any]) -> str:
    """Key a manifest entry list (segment or asset manifest digest).

    Entries are canonicalised individually and sorted, so entry order never
    changes the key but any entry change does.  The manifest that is
    published under this key must list exactly these entries; verification
    re-hashes and compares before any byte is reused.
    """
    canonical = sorted(canonical_json(entry) for entry in entries)
    return hash_key(*key_payload("manifest", canonical))


def delivery_key(plan_fingerprint_hex: str, delivery_settings: Any) -> str:
    """Key a delivery profile bound to one render graph.

    The same graph rendered with different delivery settings (codec,
    container, bitrate, warnings) must never share cache entries with the
    profiled render; the fingerprint binds the graph, the settings bind the
    profile.  Mirrors the ``delivery_signature`` side of the ``*.sig.json``
    content signature in the v1 path.
    """
    return hash_key(*key_payload(
        "delivery", plan_fingerprint_hex, delivery_settings))


def incremental_chunk_key(
    *,
    chunk_version: str = INCREMENTAL_CHUNK_VERSION,
    duration_frames: int,
    start_frame: int | None = None,
    base_slices: Sequence[Any],
    overlays: Sequence[Any],
    captions: Sequence[Any],
    font_hashes: Sequence[Any],
    caption_fonts: Sequence[str],
    adjustments: Sequence[Any],
    canvas: dict[str, Any],
    video_options: dict[str, Any],
) -> str:
    """Key one incremental render chunk (zero host paths, zero timestamps)."""
    return hash_key(*key_payload(
        "incremental_chunk",
        chunk_version,
        int(duration_frames),
        start_frame,
        list(base_slices),
        list(overlays),
        list(captions),
        list(font_hashes),
        list(caption_fonts),
        list(adjustments),
        canvas,
        video_options,
    ))


def audio_bed_key(
    *,
    audio_version: str = AUDIO_BED_VERSION,
    audio_nodes: Sequence[Any],
    xfade_spans: Sequence[Any],
    node_ends: dict[str, int],
    duck: Any,
    loudness: Any,
    out_dur_sec: str,
    fps_num: int,
    fps_den: int,
    audio_options: dict[str, Any],
    ffmpeg_major: int,
    audio_xfade_spans: Sequence[Any] = (),
) -> str:
    """Key the mixed, normalized project audio bed."""
    payload = key_payload(
        "incremental_audio_bed",
        audio_version,
        list(audio_nodes),
        list(xfade_spans),
        node_ends,
        duck,
        loudness,
        out_dur_sec,
        int(fps_num),
        int(fps_den),
        audio_options,
        int(ffmpeg_major),
    )
    if audio_xfade_spans:
        # Opt-in audio crossfade only: default plans keep their pre-6.5C key.
        payload.append(list(audio_xfade_spans))
    return hash_key(*payload)


# ---------------------------------------------------------------------------
# P09 additive invalidation keys (font attachments, mattes, nested sequences,
# brand kits/templates, and offline creative presets)
# ---------------------------------------------------------------------------


def font_attachment_key(
    *,
    clip_id: str,
    font_family: str,
    font_hashes: Any,
    caption_fonts: Sequence[str],
) -> str:
    """Key a caption/text render binding to attached font bytes and stack.

    ``font_hashes`` may be a mapping or sorted list of ``{id, font_family,
    sha256}`` entries; any attachment change (family, file bytes or global
    fallback stack) produces a new key.
    """
    return hash_key(*key_payload(
        "font_attachment",
        str(clip_id),
        str(font_family or ""),
        font_hashes,
        [str(f) for f in caption_fonts],
    ))


def matte_key(
    *,
    asset_hash: str,
    mode: str,
    src_in: int,
    feather_px: float,
    enabled: bool = True,
) -> str:
    """Key a track-matte compositing dependency (bytes + parameters)."""
    return hash_key(*key_payload(
        "matte",
        str(asset_hash),
        str(mode),
        int(src_in),
        round(float(feather_px), 6),
        bool(enabled),
    ))


def nested_sequence_key(
    *,
    sequences: Sequence[Any],
    asset_hashes: Any = None,
) -> str:
    """Key a nested-sequence mount tree (sequence identities + asset stamps)."""
    return hash_key(*key_payload(
        "nested_sequence",
        list(sequences),
        asset_hashes,
    ))


def brand_kit_key(brand_kit: Any) -> str:
    """Key a brand-kit document/identity (palette, styles, spacing, logo)."""
    return hash_key(*key_payload("brand_kit", brand_kit))


def template_key(template_id: str, template_payload: Any) -> str:
    """Key a template identity plus its full resolved definition."""
    return hash_key(*key_payload(
        "template",
        str(template_id or ""),
        template_payload,
    ))


def creative_preset_key(
    preset: str,
    params: Any,
    *,
    renderer: str = "pillow+ffmpeg",
    width: int = 0,
    height: int = 0,
    duration_frames: int = 0,
    fps_num: int = 30,
    fps_den: int = 1,
) -> str:
    """Key a deterministic offline creative-preset render."""
    return hash_key(*key_payload(
        "creative_preset",
        str(preset or ""),
        params,
        str(renderer or ""),
        int(width),
        int(height),
        int(duration_frames),
        int(fps_num),
        int(fps_den),
    ))

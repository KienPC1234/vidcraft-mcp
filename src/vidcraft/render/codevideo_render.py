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
import contextlib
import io
import queue
import shutil
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any, cast

from PIL import Image

from vidcraft.codevideo.build import (
    _module_missing as _module_missing,
    has_local_vcm_module as has_local_vcm_module,
    locate_module as _locate_module,  # noqa: F401 - re-exported for existing imports
)
from vidcraft.codevideo.manifest import (
    CompositionManifest as CompositionManifest,
    Entrypoint as Entrypoint,
)
from vidcraft.codevideo.package import (
    copy_verified_package as copy_verified_package,
    extract_package as extract_package,
)
from vidcraft.codevideo.runtime import probe_render as probe_render
from vidcraft.codevideo.trust import TrustStore, hash_hex as _hash_hex  # noqa: F401 - re-exported alias
from vidcraft.domain.errors import DomainError, err
from vidcraft.domain.models import Clip, Project
from vidcraft.render import ffmpeg_backend
from vidcraft.render.browser_executor import (
    BrowserExecutor,
    IsolationPolicy,
    Rational,
    SandboxProfile,
    resolve_browser_sandbox as resolve_browser_sandbox,
    sandbox_status as sandbox_status,
    scale_sandbox_for_frames as scale_sandbox_for_frames,
)
from vidcraft.render.cache_keys import hash_key as hash_key
from vidcraft.render.codevideo_contract import (
    FRAME_FX_EXECUTOR as FRAME_FX_EXECUTOR,
    FRAME_FX_ROLES,
    ROLE_EXECUTORS as ROLE_EXECUTORS,
    _DATA_PORT_TYPES as _DATA_PORT_TYPES,
    _FRAME_PATTERN,
    _FRAME_PORT_TYPES as _FRAME_PORT_TYPES,
    _FX_FILE as _FX_FILE,
    _MAX_STATIC_ZOOM as _MAX_STATIC_ZOOM,
    _META_FILE,
    _OVERLAY_FILE,
    _STATIC_PLACEMENT_FLIPS as _STATIC_PLACEMENT_FLIPS,
    _STATIC_PLACEMENT_KNOWN as _STATIC_PLACEMENT_KNOWN,
    _STATIC_PLACEMENT_MODES as _STATIC_PLACEMENT_MODES,
    _check_canvas_contract as _check_canvas_contract,
    _check_cancelled,
    _check_marker_clip as _check_marker_clip,
    _check_neighbor_sides as _check_neighbor_sides,
    _entrypoint_missing as _entrypoint_missing,
    _find_neighbor_transition as _find_neighbor_transition,
    _frame_fx_arity as _frame_fx_arity,
    _frame_range_outside,
    _local_frame,
    _missing_neighbor_asset as _missing_neighbor_asset,
    _module_untrusted as _module_untrusted,
    _needs_extra as _needs_extra,
    _neighbor_style_tag as _neighbor_style_tag,
    _overlay_track_of as _overlay_track_of,
    _required_frame_ports as _required_frame_ports,
    _static_placement as _static_placement,
    _unsupported_bindings as _unsupported_bindings,
    _unsupported_contract,
    _unsupported_fx_contract as _unsupported_fx_contract,
    check_required_props as check_required_props,
    role_capability as role_capability,
    supported_roles as supported_roles,
    validate_entrypoint_contract as validate_entrypoint_contract,
)
from vidcraft.render.codevideo_fx import (
    _InlineScriptCollector as _InlineScriptCollector,
    _consume_neighbor_transition,
    _decode_fx_inputs as _decode_fx_inputs,
    _fit_rgba as _fit_rgba,
    _fit_static_placement as _fit_static_placement,
    _fx_progress as _fx_progress,
    _prepare_frame_fx,
    _read_author_js as _read_author_js,
)
from vidcraft.render.codevideo_prepare import (
    FX_RENDERER_VERSION as FX_RENDERER_VERSION,
    RENDERER_VERSION as RENDERER_VERSION,
    _cache_key as _cache_key,
    _cache_root,
    _cached_movie,
    _composition_dir,
    _data_uri,
    _fx_cache_key as _fx_cache_key,
    _is_info_enforced,
    _is_sandbox_isolated as _is_sandbox_isolated,
    _isolation_tag,
    _publish_movie,
    _resolve_isolation,
    _sanitize_isolation_meta,
    _sha256_path as _sha256_path,
    _slot_start_sec,
    _verified_module,
    _write_fx_meta as _write_fx_meta,
    _write_meta as _write_meta,
    _write_normalized_frame_png,
    preflight_model_bindings as preflight_model_bindings,
    preflight_vcm_bindings as preflight_vcm_bindings,
)
from vidcraft.render.vcm_frame_fx import frame_fx_sequence as frame_fx_sequence
from vidcraft.settings import Settings, is_path_allowed
from vidcraft.storage.jobs import Cancelled
from vidcraft.storage.locks import file_lock as file_lock

__all__ = [
    "capture_overlay_frame",
    "close_preview_browser_pool",
    "preflight_vcm_bindings",
    "prepare_codevideo_project",
]


def _materialize_unisolated(
    sandbox: SandboxProfile | None,
    isolation_info: dict | None,
    settings: Settings | None = None,
) -> SandboxProfile | None:
    """Preserve a resolved no-sandbox policy as an explicit profile.

    ``BrowserExecutor`` re-resolves ``sandbox=None`` from environment defaults,
    so passing a resolved ``None`` could silently re-enable bwrap under
    ``TRUSTED_LOCAL_ONLY`` or an explicit ``helper="none"`` request. Only
    actual unisolated resolutions are materialized here; a real sandbox
    profile is returned unchanged.
    """
    if sandbox is not None:
        return sandbox
    policy = (isolation_info or {}).get("policy")
    if policy not in ("ISOLATION_REQUIRED", "ISOLATION_BEST_EFFORT",
                      "TRUSTED_LOCAL_ONLY"):
        policy = getattr(settings, "browser_isolation", "ISOLATION_BEST_EFFORT")
    return SandboxProfile(helper="none", policy=cast(IsolationPolicy, policy))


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
    resolved_sandbox, isolation_info = _resolve_isolation(s, sandbox)
    resolved_sandbox = _materialize_unisolated(
        resolved_sandbox, isolation_info, s)
    resolved_sandbox = scale_sandbox_for_frames(
        resolved_sandbox, frames=len(frames), width=width, height=height)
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
        resolved_sandbox = _materialize_unisolated(
            resolved_sandbox, isolation_info, s)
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
                resolved_sandbox = _materialize_unisolated(
                    resolved_sandbox, isolation_info, s)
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

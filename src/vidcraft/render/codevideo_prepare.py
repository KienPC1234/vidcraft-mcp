"""Shared VCM preparation: isolation, cache, package extraction, preflights."""
from __future__ import annotations

import io
import json
import os
import shutil
import tempfile
from contextlib import contextmanager
from fractions import Fraction
from pathlib import Path
from typing import Any, Iterator

from PIL import Image

from vidcraft.codevideo.build import _module_missing, locate_module as _locate_module
from vidcraft.codevideo.manifest import CompositionManifest, Entrypoint
from vidcraft.codevideo.package import copy_verified_package, extract_package
from vidcraft.codevideo.runtime import probe_render
from vidcraft.codevideo.trust import TrustStore, hash_hex as _hash_hex
from vidcraft.domain.errors import err
from vidcraft.domain.models import Clip, Project
from vidcraft.render.browser_executor import (
    SandboxProfile,
    resolve_browser_sandbox,
    sandbox_status,
)
from vidcraft.render.cache_keys import hash_key
from vidcraft.render.codevideo_contract import (
    FRAME_FX_ROLES,
    _FX_FILE,
    _META_FILE,
    _OVERLAY_FILE,
    _check_marker_clip,
    _check_neighbor_sides,
    _entrypoint_missing,
    _find_neighbor_transition,
    _frame_range_outside,
    _local_frame,
    _module_untrusted,
    _needs_extra,
    _required_frame_ports,
    _unsupported_fx_contract,
    check_required_props,
    validate_entrypoint_contract,
)
from vidcraft.settings import Settings, is_path_allowed
from vidcraft.storage.locks import file_lock

#: Bump when the browser/encoder pipeline changes enough to invalidate cached
#: alpha movies.  Part of every H1/H2 overlay cache key.
RENDERER_VERSION = "vidcraft-codevideo-render/3"

#: Bump when the frame-input staging/encode pipeline changes enough to
#: invalidate cached H3 outputs.  Part of every H3 cache key; separate from
#: RENDERER_VERSION so opaque H.264 caches never collide with alpha movies.
#: /2 adds neighbor-consumed timeline transitions (auto-bound A/B windows
#: keyed separately from manually bound ports).
FX_RENDERER_VERSION = "vidcraft-codevideo-framefx/3"


def _active_probe_render() -> dict[str, Any]:
    """Call the facade ``probe_render`` so existing patch targets keep working."""
    from vidcraft.render import codevideo_render as facade

    probe = getattr(facade, "probe_render", probe_render)
    return probe()


def _active_resolve_browser_sandbox(
    s: Settings,
) -> tuple[SandboxProfile | None, dict[str, Any]]:
    """Call the facade ``resolve_browser_sandbox`` (preserves patch targets)."""
    from vidcraft.render import codevideo_render as facade

    resolver = getattr(facade, "resolve_browser_sandbox", resolve_browser_sandbox)
    return resolver(s)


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
        return _active_resolve_browser_sandbox(s)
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
                capability = _active_probe_render()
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

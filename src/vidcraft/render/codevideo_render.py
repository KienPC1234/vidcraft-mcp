"""Pre-render trusted VCM overlay clips into transparent alpha videos.

This is the first hybrid render path (plan v3.6 §21 H1, §31.1, §38–§39):
raw footage stays on V1, a trusted code-video module on an overlay track is
rendered frame-by-frame with the managed Chromium executor, encoded losslessly
to a QTRLE alpha movie, and handed to the existing FFmpeg compositor as an
ordinary overlay asset.  The MCP render tools therefore never ask the user to
pre-render a composition by hand.

Determinism and timing
----------------------
The timeline clock stays rational.  ``clip.src_in`` / ``duration_frames`` are
project frames, so split/trim move the module window exactly like any other
clip.  For project frame ``i`` in the clip the composition-local frame is::

    local_frame = floor((clip.src_in + i) * comp_fps / project_fps)

``floor`` is the single rational rounding from plan v3.6 §3.3; both rates are
integer rationals from the manifest/project timebase.  The browser is seeked by
that local frame and captured at the project canvas size, so the overlay
composites 1:1 before any timeline transform.

Security and trust
------------------
Only a package whose exact ZIP SHA-256 is approved in the :class:`TrustStore`
is extracted and executed.  The archive is copied into the cache while being
hashed, and the copy (not the mutable original) is what gets extracted, so a
package swapped between inspection and extraction cannot run under an approved
hash.  Media bindings (video slots), frame-input entrypoints, premultiplied
alpha and non-sRGB output are rejected before any browser starts; a missing
module, browser or trust approval raises the domain envelope instead of
falling back to a black/placeholder frame.

Caching
-------
Generated overlays are keyed by module hash + entrypoint + props + local frame
range + canvas + fps + renderer version and stored under::

    <workspace>/cache/render/vcm/<key>/overlay.mov
    <workspace>/cache/render/vcm/<key>/meta.json

The key is the SHA-256 of canonical JSON, so a props edit or a module change
misses while an unchanged clip reuses the exact alpha bytes without starting a
browser.  Cache entries contain no host paths and are safe to delete.

Known limits
------------
* This path composites transparent module output over raw footage (H1).  Media
  bindings/video slots (H2), frame-input entrypoints, premultiplied alpha and
  non-sRGB canvases are rejected as ``UNSUPPORTED`` instead of being rendered
  wrong; they are later compiler slices.
* A VCM clip is intended for an overlay track.  On a plain video track the
  alpha movie decodes over black, which is correct for an opaque scene but not
  a substitute for slot compositing.
* Overlay transform (x/y/scale/flip, normal blend) and x/y/scale/opacity
  motion are applied by the existing compositor.  Clip speed, speed curves,
  effects, static EQ, grade motion (brightness/contrast/saturation), tracked
  masks, fades, rotation/axis scales and non-normal blend modes have no safe
  alpha-overlay implementation, so preflight blocks them on VCM clips rather
  than silently ignoring or corrupting the alpha plane.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
from fractions import Fraction
from pathlib import Path
from typing import Any

from vidcraft.codevideo.build import requires_toolchain
from vidcraft.codevideo.package import build_package, extract_package, inspect_package
from vidcraft.codevideo.runtime import probe_render
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.errors import DomainError, err
from vidcraft.domain.models import Project
from vidcraft.render import ffmpeg_backend
from vidcraft.render.browser_executor import BrowserExecutor, Rational
from vidcraft.render.cache_keys import hash_key
from vidcraft.settings import Settings, is_path_allowed

__all__ = ["prepare_codevideo_project"]

#: Bump when the browser/encoder pipeline changes enough to invalidate cached
#: alpha movies.  Part of every overlay cache key.
RENDERER_VERSION = "vidcraft-codevideo-render/2"

#: Typed entrypoint roles and the executor that can run them (plan v3.6 §2.3,
#: §8). Only roles with a real executor are advertised: ``browser`` is the H1
#: hybrid overlay path (Chromium frame seek + QTRLE alpha). ``effect`` and
#: ``transition`` need a frame-input/GPU backend (P2 UC7) that does not exist
#: yet, so they map to ``None`` and are rejected as ``UNSUPPORTED`` — never
#: rendered wrong or advertised as available.
ROLE_EXECUTORS: dict[str, str | None] = {
    "scene": "browser",
    "video_source": "browser",
    "overlay": "browser",
    "title": "browser",
    "generator": "browser",
    "composition": "browser",
    "audio_visualizer": "browser",
    "effect": None,
    "transition": None,
}

#: Input port types satisfied by entrypoint ``props`` (plain JSON values).
_DATA_PORT_TYPES = frozenset(
    {"text", "scalar", "vector2", "color", "signal_track", "audio_samples"}
)

#: Input port types satisfied by media bindings (project assets), never props.
_FRAME_PORT_TYPES = frozenset({"video_frame", "frame_sequence", "mask_frame"})

_OVERLAY_FILE = "overlay.mov"
_META_FILE = "meta.json"
_FRAME_PATTERN = "frame_%06d.png"


def supported_roles() -> list[str]:
    """Roles with a real executor (advertised); the rest stay experimental."""
    return sorted(role for role, executor in ROLE_EXECUTORS.items()
                  if executor is not None)


def role_capability(role: str | object) -> dict[str, object]:
    """Describe what the renderer can honestly do with an entrypoint role.

    Returns ``{"role", "advertised", "executor", "reason"}``. Unknown roles
    are never advertised. ``executor`` is ``None`` for pixel-input roles
    (``effect``/``transition``) until the UC7 frame-input backend lands.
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
    ``mask_frame``) are satisfied by media bindings, never props, so they are
    skipped here (the H1 path rejects them separately as ``UNSUPPORTED``).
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


def validate_entrypoint_contract(
    manifest: Any,
    entrypoint: Any,
    *,
    clip_id: str,
) -> None:
    """Reject entrypoints the H1 overlay path cannot execute (typed).

    Only roles with an executor (see :func:`role_capability`) pass; the
    entrypoint must expose a ``video_frame`` output, take no required frame
    inputs, and the canvas must be straight-alpha sRGB. Every rejection is
    ``UNSUPPORTED`` with a reason naming the gap, so callers never have to
    guess which contract failed.
    """
    capability = role_capability(getattr(entrypoint, "role", ""))
    if not capability["advertised"]:
        raise _unsupported_contract(
            clip_id,
            f"entrypoint role {capability['role']!r} needs an upstream frame "
            "input, which H1 cannot provide",
            {"entrypoint": entrypoint.id, "role": capability["role"]},
        )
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
    frame_inputs = sorted(
        port.name for port in entrypoint.input_ports
        if port.required and str(getattr(port.type, "value", port.type))
        in _FRAME_PORT_TYPES
    )
    if frame_inputs:
        raise _unsupported_contract(
            clip_id,
            "required frame inputs are not available in the H1 overlay "
            f"path ({', '.join(frame_inputs)})",
            {"entrypoint": entrypoint.id, "ports": frame_inputs},
        )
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


# ------------------------------------------------------------------- public


def prepare_codevideo_project(
    s: Settings,
    project: Project,
    assets: dict[str, Path],
    meta: dict,
    *,
    trust_store: TrustStore | None = None,
) -> tuple[Project, dict[str, Path], dict, dict]:
    """Replace enabled VCM clips with cached alpha-overlay assets.

    The input project/assets/meta are never mutated.  When there is no enabled
    ``clip.vcm`` the exact inputs are returned with a zero report.  Otherwise a
    deep copy is returned whose VCM clips now reference ordinary video assets
    with ``meta[...]["alpha"] is True``.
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

        # Replace the VCM source with the alpha movie in the cloned project.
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
        out_meta[asset_id] = {"kind": "video", "alpha": True, "vcm": True}
        report["assets"].append(asset_id)
        report["cache_keys"].append(key)

    return prepared, out_assets, out_meta, report

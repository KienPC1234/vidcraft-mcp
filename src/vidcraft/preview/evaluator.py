"""Unified project-frame evaluator (Wave 9A).

Given a project revision and an output-frame index, return the visible frame
with an explicit backend and provenance.

1. **v2-slice** — lower the project to RenderIR v2, adapt the supported
   subset to a ``VideoSliceSpec``, and compose *one* frame through the exact
   per-frame compositor the v2 renderer uses. No video is encoded; the
   ``SourceDecoder`` pool is reused. Captions and every node the adapter
   refuses are deliberately NOT composed here (no silent omission).
2. **v2-vcm-overlay** — compose one source frame and seek simple, trusted
   overlays directly in Chromium, without encoding the timeline.
3. **v1-preview** — prepare VCM modules (trust-gated), render one
   content-addressed full v1 reference preview through the production
   ``ffmpeg_backend.render_project``, and extract the requested frame with
   the pinned ffmpeg. This is the correct fallback for captions, VCM,
   grades/masks/motion, nested text/transition flattening and anything else
   v2 does not execute.

The fallback is explicit: the result names it in ``render_backend`` and
``limitations``. It is never presented as a v2 fast path.

``frame_index`` is the rendered/output clock (the same clock as
``render_preview``/``render_export``); ``authored_frame`` is informational
and ``None`` inside a transition blend where two authored frames are visible.
"""
from __future__ import annotations

import copy
import io
import hashlib
import json
import os
import subprocess
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from PIL import Image

from vidcraft.domain.errors import DomainError, err
from vidcraft.domain.models import Clip, Project
from vidcraft.preview.cache import PreviewFrameCache
from vidcraft.preview.contracts import (
    QUALITY_MAX_EDGE,
    CapabilityLimitation,
    PreviewContext,
    PreviewQuality,
    ProjectFrameResult,
)
from vidcraft.preview.scheduler import PreviewCancelled
from vidcraft.preview.signature import (
    frame_dependency_signature,
    project_content_signature,
    reference_preview_signature,
)
from vidcraft.render.frame_contract import FRAME_CONTEXT_VERSION

if TYPE_CHECKING:
    from vidcraft.render.browser_executor import SandboxProfile
from vidcraft.render.ffmpeg_backend import VCM_OVERLAY_CLOCK_VERSION
from vidcraft.render.executor_v2_video import (
    RENDERER_VERSION as V2_RENDERER_VERSION,
    VideoSliceSpec,
    compose_slice_frame,
    ensure_supported as _v2_ensure_supported,
    frame_plan_entry,
)
from vidcraft.render.lowering import lower_project
from vidcraft.render.plan_to_slice import (
    compose_direct_overlay,
    plan_to_slice,
    validate_direct_overlay_clip,
)
from vidcraft.settings import Settings
from vidcraft.storage.jobs import Cancelled
from vidcraft.storage.store import timeline_path

#: Bump when the v1 reference preview semantics change.
V1_REFERENCE_VERSION = (
    f"preview-reference-render/6|frame-context/{FRAME_CONTEXT_VERSION}|{VCM_OVERLAY_CLOCK_VERSION}"
)
CACHE_HASH_LEN = 40
# Each layer has its own Chromium capture. Bound the interactive path to 6
# simultaneous layers via the pooled BrowserExecutor runtime.
_MAX_DIRECT_VCM_OVERLAYS = 6


class _V2Refusal(Exception):
    def __init__(self, message: str, *, code: str = "UNSUPPORTED"):
        super().__init__(message)
        self.code = code
        self.message = message


#: Compiled v2 specs are bounded and keyed by content+paths+sequences. This
#: turns repeated scrub requests from "re-lower and re-probe every clip" into
#: an in-memory lookup; the disk frame cache remains the correctness layer.
_SPEC_CACHE: OrderedDict[
    str, tuple[VideoSliceSpec | None, int, _V2Refusal | None]] = OrderedDict()
_SPEC_LOCK = threading.RLock()
_SPEC_CACHE_MAX = 8
#: A compiled spec can retain overlay PIL images and VFR timestamp tables.
#: Keep the in-memory tier for ordinary projects only; a huge project still
#: renders correctly, it just re-lowers instead of pinning hundreds of MB.
_SPEC_MAX_SOURCES = 128
_SPEC_MAX_OVERLAYS = 16
_SPEC_MAX_VFR_STAMPS = 2_000_000
#: Verified reference-preview metadata keyed by path + stat + sidecar digest.
#: A new frame on an existing reference skips the whole-file SHA-256/ffprobe
#: re-validation while the file and sidecar are unchanged; any change (file or
#: sidecar bytes, signature, isolation requirement) is a cache miss.
_REF_VERIFY_MEMO: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()
_REF_VERIFY_LOCK = threading.Lock()
_REF_VERIFY_MAX = 64
#: On Windows st_ctime is creation time (not a change timestamp), so a
#: same-size in-place rewrite with a restored mtime could look unchanged;
#: keep the always-rehash/probe path there (POSIX ctime advances on writes).
_REF_VERIFY_MEMO_ENABLED = os.name != "nt"


def _spec_cache_worthy(spec: VideoSliceSpec) -> bool:
    if len(spec.sources) > _SPEC_MAX_SOURCES:
        return False
    if len(spec.overlays) > _SPEC_MAX_OVERLAYS:
        return False
    if sum(int(source.duration_frames) for source in spec.sources) > 200_000:
        return False
    overlay_bytes = 0
    for overlay in spec.overlays:
        image = getattr(overlay, "image", None)
        if image is not None:
            overlay_bytes += int(getattr(image, "width", 0)) * int(
                getattr(image, "height", 0)) * 4
    if overlay_bytes > 64 * 1024 * 1024:
        return False
    stamps = sum(len(source.vfr_pts or ()) for source in spec.sources)
    return stamps <= _SPEC_MAX_VFR_STAMPS


def _compiled_v2(settings: Settings, project: Project, assets: dict[str, Any],
                 meta: dict, sequences: dict[str, Project] | None
                 ) -> tuple[VideoSliceSpec | None, int, _V2Refusal | None]:
    key = (f"{settings.data_dir.resolve()}|"
           f"{project_content_signature(project, meta, assets, sequences)}")
    with _SPEC_LOCK:
        hit = _SPEC_CACHE.get(key)
        if hit is not None:
            _SPEC_CACHE.move_to_end(key)
            return hit
    try:
        spec, total = _build_v2_spec(settings, project, assets, meta,
                                     sequences)
        entry: tuple[VideoSliceSpec | None, int, _V2Refusal | None] = (
            spec, total, None)
    except _V2Refusal as exc:
        entry = (None, 0, exc)
    if entry[0] is not None and not _spec_cache_worthy(entry[0]):
        return entry
    with _SPEC_LOCK:
        _SPEC_CACHE[key] = entry
        _SPEC_CACHE.move_to_end(key)
        while len(_SPEC_CACHE) > _SPEC_CACHE_MAX:
            _SPEC_CACHE.popitem(last=False)
    return entry


def _quality_dims(width: int, height: int, quality: str) -> tuple[int, int]:
    max_edge = QUALITY_MAX_EDGE.get(quality, 0)
    if not max_edge or max(width, height) <= max_edge:
        return int(width), int(height)
    scale = max_edge / float(max(width, height))
    return max(1, round(width * scale)), max(1, round(height * scale))


def _png_bytes(image: Image.Image, width: int, height: int,
               quality: str) -> tuple[bytes, int, int]:
    target_w, target_h = _quality_dims(width, height, quality)
    if image.size != (target_w, target_h):
        image = image.resize((target_w, target_h), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    out_image = image if image.mode == "RGB" else image.convert("RGB")
    out_image.save(buf, format="PNG", compress_level=6)
    return buf.getvalue(), target_w, target_h


def _cache_key(content_signature: str, quality: str) -> str:
    return hashlib.sha256(
        f"{content_signature}|{quality}".encode("utf-8")).hexdigest()


def _build_v2_spec(settings: Settings, project: Project, assets: dict[str, Any],
                   meta: dict, sequences: dict[str, Project] | None
                   ) -> tuple[VideoSliceSpec, int]:
    try:
        plan, diagnostics = lower_project(
            project, asset_meta=meta, sequences=sequences or None)
        # asset_meta lets the adapter reuse ingest-recorded VFR flags instead
        # of spawning ffprobe for every source on a cold preview compile.
        spec = plan_to_slice(plan, diagnostics, assets, settings=settings,
                             asset_meta=meta)
        if spec.captions:
            raise _V2Refusal(
                "captions are burned after encode by libass; single-frame v2 "
                "compose would silently omit them")
        total = _v2_ensure_supported(spec)
        # The per-frame schedule is computed lazily (frame_plan_entry) for the
        # requested frame instead of materializing O(timeline) entries here.
        return spec, int(total)
    except _V2Refusal:
        raise
    except DomainError as exc:
        payload = exc.payload
        raise _V2Refusal(str(payload.get("message", "v2 unsupported")),
                         code=str(payload.get("code", "UNSUPPORTED"))) from exc
    except Exception as exc:  # noqa: BLE001 — an unexpected v2 bug is a refusal
        raise _V2Refusal(f"v2 frame path unavailable: {exc}") from exc


def _authored_frame(spec: VideoSliceSpec,
                    entry: tuple[Any, ...]) -> int | None:
    prefix: list[int] = []
    acc = 0
    for source in spec.sources:
        prefix.append(acc)
        acc += int(source.duration_frames)
    if entry[0] == "single":
        return prefix[int(entry[1])] + int(entry[2])
    # Inside a crossfade blend two authored frames are visible at once.
    return None


def _atomic_target(final: Path) -> Path:
    # Keep the real suffix last: ffmpeg infers the muxer from the extension.
    return final.with_name(
        f".{final.stem}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp{final.suffix}")


def _prune_reference_previews(root: Path, keep: int = 8) -> None:
    """Reference previews are content-addressed and re-renderable; keep the
    newest few so interactive use cannot grow the project forever."""
    try:
        files = sorted(root.glob("ref_*.mp4"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return
    for old in files[max(1, keep):]:
        try:
            old.unlink(missing_ok=True)
            old.with_name(old.name + ".json").unlink(missing_ok=True)
        except OSError:
            pass


def _video_probe(settings: Settings, path: Path) -> dict:
    from vidcraft.media.probe import probe

    return probe(settings, path)


def _video_frame_count(settings: Settings, path: Path,
                       info: dict | None = None) -> int:
    info = info or _video_probe(settings, path)
    nb = str(info.get("nb_frames", "") or "")
    if nb.isdigit() and int(nb) > 0:
        return int(nb)
    fps_num = int(info.get("fps_num", 0) or 0)
    fps_den = int(info.get("fps_den", 0) or 0)
    duration = float(info.get("duration", 0) or 0)
    if fps_num > 0 and duration > 0:
        return max(0, int(round(duration * fps_num / max(fps_den, 1))))
    import cv2

    cap = cv2.VideoCapture(str(path))
    try:
        count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        return max(0, count)
    finally:
        cap.release()


def _ref_usable(settings: Settings, path: Path, sidecar: Path,
                signature: str, *, require_isolated: bool = False) -> dict | None:
    try:
        meta = json.loads(sidecar.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(meta, dict):
        return None
    try:
        if meta.get("version") != V1_REFERENCE_VERSION \
                or meta.get("signature") != signature:
            return None
        if require_isolated:
            codevideo = meta.get("codevideo")
            iso = codevideo.get("isolation") if isinstance(codevideo, dict) else None
            if not isinstance(iso, dict) or not bool(
                    iso.get("enforced", iso.get("isolated", False))):
                return None
        if not path.is_file() or path.stat().st_size <= 0:
            return None
        stat = path.stat()
        if "bytes" in meta and int(meta["bytes"]) != stat.st_size:
            return None
        if "mtime_ns" in meta and int(meta["mtime_ns"]) != stat.st_mtime_ns:
            return None
        expected_sha = str(meta.get("sha256", ""))
        if not expected_sha:
            return None
        memo_key = (
            str(path.resolve()), stat.st_size, stat.st_mtime_ns,
            stat.st_ctime_ns, int(getattr(stat, "st_dev", 0)),
            int(getattr(stat, "st_ino", 0)), signature, bool(require_isolated),
            hashlib.sha256(json.dumps(meta, sort_keys=True, default=str)
                           .encode("utf-8")).hexdigest(),
        )
        if _REF_VERIFY_MEMO_ENABLED:
            with _REF_VERIFY_LOCK:
                cached = _REF_VERIFY_MEMO.get(memo_key)
                if cached is not None:
                    _REF_VERIFY_MEMO.move_to_end(memo_key)
                    return copy.deepcopy(cached)
        try:
            from vidcraft.storage.store import sha256_file

            if sha256_file(path) != expected_sha:
                return None
        except OSError:
            return None
        try:
            info = _video_probe(settings, path)
        except Exception:  # noqa: BLE001
            return None
        if int(info.get("width", 0)) != int(meta.get("width", -1)) \
                or int(info.get("height", 0)) != int(meta.get("height", -1)):
            return None
        expected = float(meta.get("duration_sec", 0) or 0)
        fps = int(meta.get("fps_num", 0) or 0) / max(
            int(meta.get("fps_den", 1) or 1), 1)
        tolerance = (2.0 / fps + 0.1) if fps > 0 else 0.25
        if abs(float(info.get("duration", 0) or 0) - expected) > tolerance:
            return None
        if _REF_VERIFY_MEMO_ENABLED:
            with _REF_VERIFY_LOCK:
                _REF_VERIFY_MEMO[memo_key] = copy.deepcopy(meta)
                _REF_VERIFY_MEMO.move_to_end(memo_key)
                while len(_REF_VERIFY_MEMO) > _REF_VERIFY_MAX:
                    _REF_VERIFY_MEMO.popitem(last=False)
        return meta
    except (TypeError, ValueError, AttributeError, OSError):
        return None


def _collect_vcm_hashes(
    project: Project,
    sequences: dict[str, Project] | None = None,
) -> list[str]:
    """Return sorted VCM module hashes across the project and mounted sequences."""
    projects = [project, *(sequences.values() if sequences else ())]
    return sorted({
        clip.vcm.module_hash
        for proj in projects
        for track in proj.tracks
        if not track.muted
        for clip in track.clips
        if clip.enabled and clip.vcm is not None
    })


def _isolation_enforced(isolation_info: dict[str, Any] | None) -> bool:
    if not isolation_info:
        return False
    return bool(isolation_info.get("enforced", isolation_info.get("isolated", False)))


def _isolation_tag(isolation_info: dict[str, Any] | None) -> str:
    if not isolation_info:
        return ""
    isolated = int(_isolation_enforced(isolation_info))
    helper = str(isolation_info.get("helper", "none")).strip().lower()
    return f"|iso:{isolated}:{helper}"


def _isolation_limitation(
    isolation_info: dict[str, Any],
    backend: str,
) -> CapabilityLimitation:
    isolated = _isolation_enforced(isolation_info)
    policy = str(isolation_info.get("policy", "unknown"))
    mode = str(isolation_info.get("mode", "isolated" if isolated else "unisolated"))
    helper = str(isolation_info.get("helper", "none"))
    if isolated:
        return CapabilityLimitation(
            code="BROWSER_ISOLATION",
            message=(
                f"browser render isolated with {helper} "
                f"(policy={policy}, mode={mode})"
            ),
            backend=backend,
        )
    return CapabilityLimitation(
        code="BROWSER_UNISOLATED",
        message=(
            f"browser render ran without OS sandbox "
            f"(policy={policy}, mode={mode})"
        ),
        backend=backend,
    )


def _ensure_reference_preview(
    settings: Settings, project: Project, assets: dict[str, Any], meta: dict,
    *, trust_store: Any, sequences: dict[str, Project] | None,
    cancel: Callable[[], bool] | None,
    sandbox: SandboxProfile | None = None,
    isolation_info: dict[str, Any] | None = None,
) -> tuple[Path, int, dict, list[str]]:
    """Render (or reuse) the full v1 reference preview for this content.

    A *pre-signature* over the raw project (including VCM module hashes and
    binding asset digests) is checked BEFORE preparing VCM modules, so a
    cached reference never pays the module-render cost again. The signature
    covers the full graph + asset bytes, so a revision bump with no visual
    change reuses it and any visible/timing edit re-keys it. A failed render
    never publishes a file under the reference name.
    """
    from vidcraft.render.codevideo_render import prepare_codevideo_project
    from vidcraft.render import ffmpeg_backend

    fps_num = int(project.timebase.fps_num)
    fps_den = max(int(project.timebase.fps_den), 1)
    caption_fonts_tag = repr(tuple(settings.caption_fonts))
    delivery_tag = (f"{V1_REFERENCE_VERSION}|crf=30|preset=veryfast|"
                    f"{project.canvas.width}x{project.canvas.height}|"
                    f"{fps_num}/{fps_den}|{V2_RENDERER_VERSION}|"
                    f"fonts:{caption_fonts_tag}")
    vcm_hashes = _collect_vcm_hashes(project, sequences)
    resolved_sandbox = sandbox
    resolved_isolation = isolation_info
    if vcm_hashes:
        # A reference rendered while a module was trusted must not be reused
        # after trust is revoked. Include the current trust bit and sandbox
        # isolation posture in the key.
        from vidcraft.codevideo.trust import TrustStore

        store = trust_store if trust_store is not None else TrustStore()
        tags = ",".join(f"{h}:{int(bool(store.is_trusted(h)))}"
                        for h in vcm_hashes)
        delivery_tag += f"|vcmtrust:{tags}"
        if resolved_isolation is None:
            from vidcraft.render.browser_executor import resolve_browser_sandbox

            resolved_sandbox, resolved_isolation = resolve_browser_sandbox(settings)
        delivery_tag += _isolation_tag(resolved_isolation)
    signature = reference_preview_signature(
        project, assets, meta, delivery_tag=delivery_tag, sequences=sequences)
    root = settings.project_dir(project.project_id) / "renders" / "preview_frames"
    root.mkdir(parents=True, exist_ok=True)
    final = root / f"ref_{signature[:CACHE_HASH_LEN]}.mp4"
    sidecar = final.with_name(final.name + ".json")
    warnings: list[str] = []
    require_isolated = _isolation_enforced(resolved_isolation)
    reused = _ref_usable(settings, final, sidecar, signature,
                         require_isolated=require_isolated)
    if reused is not None:
        return final, int(reused.get("frame_count", 0)), reused, warnings

    prepared, prepared_assets, prepared_meta, cv_report = prepare_codevideo_project(
        settings, project, assets, meta, trust_store=trust_store,
        sandbox=resolved_sandbox, cancel=cancel)
    staging = _atomic_target(final)
    record: dict = {}
    try:
        ffmpeg_backend.render_project(
            settings, prepared, prepared_assets, staging, crf=30,
            preset="veryfast", asset_meta=prepared_meta,
            cancel=cancel, sequences=sequences or None, record=record,
            include_audio=False)
        probe = _video_probe(settings, staging)
        frame_count = _video_frame_count(settings, staging, probe)
        if frame_count <= 0:
            raise RuntimeError("v1 reference preview produced zero frames")
        os.replace(staging, final)
        final_stat = final.stat()
        from vidcraft.storage.store import sha256_file

        payload = {
            "version": V1_REFERENCE_VERSION,
            "signature": signature,
            "project_id": prepared.project_id,
            "revision": int(prepared.revision),
            "width": int(probe.get("width", prepared.canvas.width)),
            "height": int(probe.get("height", prepared.canvas.height)),
            "fps_num": fps_num, "fps_den": fps_den,
            "duration_sec": float(probe.get("duration", 0) or 0),
            "frame_count": frame_count,
            "bytes": int(final_stat.st_size),
            "mtime_ns": int(final_stat.st_mtime_ns),
            "sha256": sha256_file(final),
            "xfade_applied_sec": float(record.get("xfade_applied_sec", 0.0) or 0.0),
            "codevideo": cv_report,
            "created_at": time.time(),
        }
        from vidcraft.storage.store import write_json

        write_json(sidecar, payload)
        _prune_reference_previews(root, keep=8)
        if int(cv_report.get("rendered", 0) or 0):
            warnings.append(
                f"VCM_PREPARED: {cv_report.get('rendered')} module render(s), "
                f"{cv_report.get('cached')} cached")
        return final, frame_count, payload, warnings
    finally:
        try:
            if staging.exists():
                staging.unlink()
        except OSError:
            pass


def _extract_v1_frame(settings: Settings, video: Path, frame: int,
                      cancel: Callable[[], bool] | None = None) -> Image.Image:
    from vidcraft.render.ffmpeg_backend import extract_numbered_frame

    out = video.with_name(f".frame_{os.getpid()}_{uuid.uuid4().hex[:8]}.png")
    try:
        extract_numbered_frame(settings, video, frame, out,
                               is_cancelled=cancel)
        if not out.is_file() or out.stat().st_size <= 0:
            raise err("SCHEMA",
                      f"frame {frame} is outside this project's rendered "
                      "timeline (transitions fold the output shorter)",
                      location={"frame": int(frame)})
        with Image.open(out) as im:
            return im.convert("RGB").copy()
    finally:
        try:
            out.unlink(missing_ok=True)
        except OSError:
            pass


def _hdr_preview_limitation(project: Project) -> CapabilityLimitation | None:
    for track in project.tracks:
        if track.type != "video":
            continue
        for clip in track.clips:
            if clip.enabled and (clip.transform or {}).get("hdr") == "passthrough":
                return CapabilityLimitation(
                    code="HDR_PREVIEW_8BIT",
                    message="HDR passthrough preview is decoded to an 8-bit PNG; "
                            "do not treat it as a color-managed HDR reference",
                    backend="v1-preview")
    return None


def _assert_vcm_trust(
    project: Project,
    trust_store: Any,
    *,
    sequences: dict[str, Project] | None = None,
) -> None:
    """Refuse a VCM frame before any cache hit when trust was revoked.

    Checks both the top-level project and any mounted sequences so preview
    never serves pixels from a module that is no longer trusted.
    """
    hashes = _collect_vcm_hashes(project, sequences)
    if not hashes:
        return
    from vidcraft.codevideo.trust import TrustStore

    store = trust_store if trust_store is not None else TrustStore()
    for module_hash in hashes:
        if not store.is_trusted(module_hash):
            raise err("VCM_UNTRUSTED",
                      "preview refused: a VCM module is not trusted",
                      location={"module_hash": module_hash},
                      suggestions=[{"action": "codevideo",
                                    "hint": "re-approve the package hash, "
                                            "then retry"}],
                      recoverable=True)


def _preflight_notes(settings: Settings, project: Project,
                     assets: dict[str, Any], meta: dict,
                     sequences: dict[str, Project] | None,
                     trust_store: Any) -> tuple[list[str], list[CapabilityLimitation]]:
    """Surface QA warnings/blocks on the v1 fallback (never silent).

    The v1 reference render is the correct path for captions/VCM/nested
    projects, but it can still render a warned/blocked feature as a no-op.
    The preview reports those names instead of pretending the frame is clean.
    """
    from vidcraft.render import qa as _qa

    seq = ({"projects": sequences or {}, "assets": assets, "meta": meta}
           if sequences else None)
    try:
        report = _qa.preflight(
            project, {k: str(v) for k, v in assets.items()}, meta, settings,
            seq=seq, trust_store=trust_store)
    except Exception as exc:  # noqa: BLE001 — QA must not break a preview
        return [f"PREFLIGHT_UNAVAILABLE: {exc}"[:300]], []
    warnings = [f"PREFLIGHT_WARN: {w}" for w in report.get("warns", [])]
    limitations = [
        CapabilityLimitation(code="PREFLIGHT_BLOCK", message=b,
                             backend="v1-preview")
        for b in report.get("blocks", [])
    ]
    return warnings, limitations


def _current_revision(settings: Settings, project_id: str,
                      fallback: int) -> int:
    try:
        raw = json.loads(timeline_path(settings, project_id).read_text(
            encoding="utf-8"))
        return int(raw.get("revision", fallback))
    except Exception:  # noqa: BLE001
        return int(fallback)


def _direct_vcm_overlays(project: Project, frame: int) -> list[Clip]:
    """Select simple VCM layers in the order used by the v1 compiler."""
    if project.transitions:
        return []
    visible: list[Clip] = []
    allowed_tf = {"x", "y", "scale", "flip", "opacity", "blend"}
    for track in project.tracks:
        if track.muted:
            continue
        clips = (sorted(track.clips, key=lambda item: item.start_frame)
                 if track.type == "overlay" else track.clips)
        for clip in clips:
            if not clip.enabled or clip.vcm is None:
                continue
            if getattr(clip.vcm, "backend", "vcm") != "vcm":
                # Remotion clips render through the isolated Node worker and
                # the v1 reference path; they never use the direct VCM seek.
                raise _V2Refusal("Remotion composition uses the reference preview")
            if track.type != "overlay":
                return []
            if clip.start_frame <= frame < clip.start_frame + clip.duration_frames:
                if (clip.effects or clip.motion or clip.masks
                        or clip.speed_curve or clip.speed != 1.0
                        or clip.sequence_id):
                    return []
                tf = clip.transform or {}
                if set(tf) - allowed_tf:
                    return []
                matte = getattr(clip, "matte", None)
                if matte is not None and getattr(matte, "enabled", True):
                    if str(getattr(matte, "mode", "luma") or "luma") not in (
                        "alpha", "alpha_inv", "luma", "luma_inv"
                    ):
                        return []
                    if float(getattr(matte, "feather_px", 0.0) or 0.0) < 0.0:
                        return []
                visible.append(clip)
    if len(visible) > _MAX_DIRECT_VCM_OVERLAYS:
        raise _V2Refusal(f"more than {_MAX_DIRECT_VCM_OVERLAYS} overlapping VCM layers "
                         "use the reference preview")
    return visible


def _applied_folds_from_spec(spec: VideoSliceSpec) -> list[tuple[int, int]]:
    folds: list[tuple[int, int]] = []
    acc = 0
    n_bounds = max(0, len(spec.sources) - 1)
    for i in range(n_bounds):
        acc += int(spec.sources[i].duration_frames)
        tid = spec.transitions[i] if i < len(spec.transitions) else "cut"
        dur = int(spec.transition_durations[i]) if i < len(spec.transition_durations) else 0
        if tid in ("crossfade", "transition.crossfade", "tx.crossfade") and dur > 0:
            folds.append((acc, dur))
    return folds


def _overlay_window_for_clip(
    clip: Clip,
    applied_folds: list[tuple[int, int]],
) -> tuple[int, int]:
    start = int(clip.start_frame)
    end = start + int(clip.duration_frames)
    if not applied_folds:
        return start, end
    shift_s = sum(d for boundary, d in applied_folds if boundary <= start)
    shift_e = sum(d for boundary, d in applied_folds if boundary <= end)
    return start - shift_s, end - shift_e


def _apply_ass_captions_single_frame(
    settings: Settings,
    image: Image.Image,
    project: Project,
    assets: dict[str, Any],
    meta: dict,
    frame_index: int,
    applied_folds: list[tuple[int, int]],
) -> Image.Image:
    """Burn timed ASS captions (static + karaoke + project fonts) for one frame."""
    from vidcraft.render import ffmpeg_backend
    from vidcraft.render.subtitle_ass import write_ass
    from vidcraft.render.subtitles import remap_captions

    captions_proj = remap_captions(project, applied_folds)
    active_any = False
    for track in captions_proj.tracks:
        if track.type != "text":
            continue
        for clip in track.clips:
            if not clip.enabled or not (clip.text or "").strip():
                continue
            if clip.start_frame - 1 <= frame_index <= clip.start_frame + clip.duration_frames + 1:
                active_any = True
                break
        if active_any:
            break
    if not active_any:
        return image

    fps_num = int(project.timebase.fps_num)
    fps_den = max(int(project.timebase.fps_den), 1)
    rgba = image if image.mode == "RGBA" else image.convert("RGBA")
    with tempfile.TemporaryDirectory(prefix="vidcraft-ass-frame-") as tmp_dir:
        tmp = Path(tmp_dir)
        fonts_dir = ffmpeg_backend._stage_project_fonts(settings, assets, meta, tmp)
        ass_path = tmp / "subs.ass"
        if write_ass(captions_proj, ass_path, fonts=settings.caption_fonts) is None:
            return image
        # Pin the exact frame time without floating-point division rounding:
        # (frame*den/num)/TB can evaluate to N-epsilon at NTSC rates and
        # truncate to N-1 ticks, keeping a half-open caption active one extra
        # frame. setpts in an exact den/num timebase uses integer N ticks.
        vf = (f"settb=expr={fps_den}/{fps_num},"
              f"setpts={int(frame_index)},ass=subs.ass")
        if fonts_dir:
            vf += f":fontsdir={fonts_dir}"
        proc = subprocess.run(
            [
                settings.ffmpeg_bin, "-y", "-v", "error",
                "-f", "rawvideo", "-pix_fmt", "rgba",
                "-s", f"{rgba.width}x{rgba.height}",
                "-r", f"{fps_num}/{fps_den}",
                "-i", "pipe:0",
                "-vf", vf,
                "-frames:v", "1",
                # Raw RGBA output is byte-identical to the previous lossless
                # PNG round-trip and skips PNG encode+decode (~70 ms/frame).
                "-f", "rawvideo", "-pix_fmt", "rgba", "pipe:1",
            ],
            input=rgba.tobytes("raw", "RGBA"),
            capture_output=True,
            cwd=tmp,
            timeout=60,
            shell=False,
        )
        expected = rgba.width * rgba.height * 4
        if proc.returncode != 0 or len(proc.stdout or b"") != expected:
            stderr = (proc.stderr or b"").decode(errors="replace")[-400:]
            raise RuntimeError(f"single-frame ASS subtitle burn failed: {stderr}")
        return Image.frombuffer("RGBA", (rgba.width, rgba.height),
                                proc.stdout, "raw", "RGBA", 0, 1).copy()


def _bound_model_hashes(settings: Settings, overlays: list[Clip],
                        assets: dict[str, Any], meta: dict) -> list[tuple[str, str]]:
    from vidcraft.settings import is_path_allowed
    from vidcraft.storage.store import sha256_file

    model_ids = {aid for clip in overlays if clip.vcm is not None
                 for aid in clip.vcm.bindings.values()
                 if meta.get(aid, {}).get("kind") == "model_3d"}
    fingerprints: list[tuple[str, str]] = []
    for aid in sorted(model_ids):
        raw = assets.get(aid)
        fingerprint = "offline"
        if raw:
            path = Path(raw)
            try:
                fingerprint = sha256_file(path) if is_path_allowed(settings, path) else "blocked"
            except OSError:
                pass
        fingerprints.append((aid, fingerprint))
    return fingerprints


def _renderer_telemetry(
    backend: str,
    *,
    cache_hit: bool,
    fallback_reason: str = "",
    refusal_code: str = "",
) -> dict[str, Any]:
    """Additive P09 telemetry describing path/fallback decisions."""
    return {
        "renderer": str(backend),
        "path": "v2" if str(backend).startswith("v2") else "v1",
        "cache_hit": bool(cache_hit),
        "fallback_reason": str(fallback_reason or "")[:500],
        "v2_refusal_code": str(refusal_code or ""),
    }


def render_project_frame(
    settings: Settings,
    project: Project,
    assets: dict[str, Any],
    meta: dict,
    frame_index: int,
    *,
    quality: str = PreviewQuality.standard.value,
    context: PreviewContext | None = None,
    cache: PreviewFrameCache | None = None,
    trust_store: Any = None,
    sequences: dict[str, Project] | None = None,
    cancel: Callable[[], bool] | None = None,
    expected_revision: int | None = None,
) -> ProjectFrameResult:
    """Evaluate one frame of a project revision.

    Raises typed ``DomainError`` for an invalid revision/frame or an
    unsupported fallback policy; never returns a frame from a different
    revision as current.
    """
    started = time.perf_counter()
    ctx = context or PreviewContext()
    if quality not in {q.value for q in PreviewQuality}:
        raise err("SCHEMA", f"unknown preview quality {quality!r}",
                  location={"quality": quality})
    if expected_revision is not None and int(expected_revision) != int(project.revision):
        raise err("CONFLICT",
                  f"preview requested revision {expected_revision} but the "
                  f"project is at revision {project.revision}",
                  location={"requested_revision": int(expected_revision),
                            "current_revision": int(project.revision)},
                  suggestions=[{"action": "reload the project, then request "
                                         "the frame again"}])
    frame_index = int(frame_index)
    if frame_index < 0:
        raise err("SCHEMA", "frame must be >= 0",
                  location={"frame": frame_index})
    cache = cache or PreviewFrameCache(settings)
    current = project
    _assert_vcm_trust(current, trust_store, sequences=sequences)
    limitations: list[CapabilityLimitation] = []
    hdr = _hdr_preview_limitation(current)
    if hdr is not None:
        limitations.append(hdr)
    warnings: list[str] = []
    base_signature = frame_dependency_signature(
        current, meta, frame_index, sequences=sequences, assets=assets)

    # ---- v2 single-frame path ------------------------------------------
    v2_refusal: _V2Refusal | None = None
    try:
        has_any_vcm = False
        has_vcm_non_overlay = False
        has_text_clips = False
        overlay_track_clips: list[Clip] = []
        if not sequences:
            for track in current.tracks:
                if track.type == "text":
                    for clip in track.clips:
                        if clip.enabled and (clip.text or "").strip():
                            has_text_clips = True
                if track.muted:
                    continue
                if track.type == "overlay":
                    for clip in sorted(track.clips, key=lambda item: item.start_frame):
                        if not clip.enabled:
                            continue
                        overlay_track_clips.append(clip)
                        if clip.vcm is not None:
                            has_any_vcm = True
                else:
                    for clip in track.clips:
                        if clip.enabled and clip.vcm is not None:
                            has_any_vcm = True
                            has_vcm_non_overlay = True

        vcm_blocked = has_vcm_non_overlay or (has_any_vcm and bool(current.transitions))
        overlays = (
            _direct_vcm_overlays(current, frame_index)
            if (not sequences and has_any_vcm and not vcm_blocked)
            else []
        )
        direct_vcm_ids = {clip.id for clip in overlays}
        if not sequences and has_any_vcm and not vcm_blocked:
            for clip in overlay_track_clips:
                if (clip.vcm is not None
                        and clip.start_frame <= frame_index < clip.start_frame + clip.duration_frames
                        and clip.id not in direct_vcm_ids):
                    raise _V2Refusal("overlay VCM requires the reference preview")

        use_direct_overlays = (
            not sequences
            and bool(overlay_track_clips)
            and not vcm_blocked
        )
        backend = "v2-vcm-overlay" if overlays else "v2-slice"
        base = current
        strip_types: set[str] = set()
        if use_direct_overlays:
            strip_types.add("overlay")
        if not sequences and has_text_clips:
            strip_types.add("text")
        if strip_types:
            base = current.model_copy(update={
                "tracks": [track for track in current.tracks if track.type not in strip_types],
            })
            if base.duration_frames() != current.duration_frames():
                raise _V2Refusal("overlay or caption extends the base timeline")
        # Single-frame previews carry no audio. Strip audio tracks (and their
        # project policies) from the V2 compile graph when they do not define
        # the timeline length, so audio-only features (fades/EQ/space/clean,
        # duck/loudness, audio under video crossfades) no longer force the
        # slow full-timeline V1 reference fallback. Visual timing remains
        # checked against the full project duration.
        if base.audio_duck or base.audio_loudness:
            # Single-frame preview is silent: project audio policies cannot
            # affect pixels and must not trigger audio lowering block
            # diagnostics that force the slow V1 reference fallback.
            base = base.model_copy(update={"audio_duck": {}, "audio_loudness": {}})
        if any(track.type == "audio" for track in base.tracks):
            visual_tracks = [track for track in base.tracks if track.type != "audio"]
            visual_base = base.model_copy(update={"tracks": visual_tracks})
            if visual_base.duration_frames() != base.duration_frames():
                # V1 repeats the last video frame (tpad stop_mode=clone) while
                # V2 lowering pads the tail with black; refuse V2 so the
                # preview matches the V1/export frame past the visual end.
                raise _V2Refusal(
                    "audio tracks extend beyond the visual timeline; "
                    "v2 would pad the tail with black instead of repeating "
                    "the last video frame")
            base = visual_base
        # Audio-only transition parameters (opt-in audio_crossfade/tracks) do
        # not change any video pixel; strip them from the silent compile copy
        # so V2 does not refuse a parameterized transition for audio-only data.
        audio_transition_keys = ("audio_crossfade", "audio_crossfade_tracks")
        if any(any(k in (tr.params or {}) for k in audio_transition_keys)
               for tr in base.transitions):
            cleaned = []
            for tr in base.transitions:
                params = {k: v for k, v in (tr.params or {}).items()
                          if k not in audio_transition_keys}
                cleaned.append(tr.model_copy(update={"params": params}))
            base = base.model_copy(update={"transitions": cleaned})

        # Audio-only transition parameters (opt-in audio_crossfade/tracks) do
        # not change any video pixel; strip them from the silent compile copy
        # so V2 does not refuse a parameterized transition for audio-only data.
        audio_transition_keys = ("audio_crossfade", "audio_crossfade_tracks")
        if any(any(k in (tr.params or {}) for k in audio_transition_keys)
               for tr in base.transitions):
            cleaned = []
            for tr in base.transitions:
                params = {k: v for k, v in (tr.params or {}).items()
                          if k not in audio_transition_keys}
                cleaned.append(tr.model_copy(update={"params": params}))
            base = base.model_copy(update={"transitions": cleaned})

        overlay_sandbox: SandboxProfile | None = None
        overlay_isolation: dict[str, Any] | None = None
        if overlays:
            from vidcraft.render.browser_executor import resolve_browser_sandbox

            overlay_sandbox, overlay_isolation = resolve_browser_sandbox(settings)
            limitations.append(_isolation_limitation(overlay_isolation, backend))
        spec, total, refusal = _compiled_v2(settings, base, assets, meta, sequences)
        if refusal is not None:
            raise refusal
        assert spec is not None  # refusal handled above
        if has_any_vcm and (
            any(source.vfr_pts for source in spec.sources)
            or any(meta.get(clip.asset_id, {}).get("edit_stack")
                   for track in base.tracks for clip in track.clips if clip.enabled)
        ):
            raise _V2Refusal("VCM over VFR footage or asset edits uses the reference preview")
        if frame_index >= total:
            raise err("SCHEMA",
                      f"frame {frame_index} outside rendered timeline "
                      f"[0,{total})",
                      location={"frame": frame_index, "frames": total})
        # Bounded-window schedule: compute only this output frame's entry
        # instead of a full-timeline per-frame table.
        frame_entry = frame_plan_entry(spec, frame_index)

        applied_folds = _applied_folds_from_spec(spec)
        active_overlay_layers: list[tuple[Clip, int]] = []
        if use_direct_overlays:
            try:
                for clip in overlay_track_clips:
                    if clip.vcm is not None:
                        out_start = int(clip.start_frame)
                        out_end = out_start + int(clip.duration_frames)
                        if out_start <= frame_index < out_end:
                            validate_direct_overlay_clip(clip, assets, meta)
                            active_overlay_layers.append((clip, out_start))
                    else:
                        out_start, out_end = _overlay_window_for_clip(clip, applied_folds)
                        if out_end > out_start and out_start <= frame_index < out_end:
                            validate_direct_overlay_clip(clip, assets, meta)
                            active_overlay_layers.append((clip, out_start))
            except DomainError as exc:
                payload = exc.payload
                raise _V2Refusal(
                    str(payload.get("message", "v2 overlay unsupported")),
                    code=str(payload.get("code", "UNSUPPORTED")),
                ) from exc

        model_hashes = _bound_model_hashes(settings, overlays, assets, meta) if overlays else []
        iso_tag = _isolation_tag(overlay_isolation) if overlays else ""
        picture_path = (
            f"v2-vcm-overlay/3|frame-context/{FRAME_CONTEXT_VERSION}{iso_tag}"
            if overlays else "v2/3"
        )
        caption_fonts_tag = repr(tuple(settings.caption_fonts)) if has_text_clips else ""
        content_signature = (
            f"{current.project_id}|{base_signature}|"
            f"{picture_path}|{quality}|"
            f"{V2_RENDERER_VERSION}|{model_hashes!r}|{caption_fonts_tag}")
        key = _cache_key(content_signature, quality)
        hit = cache.get(key, expected_signature=content_signature,
                        expected_quality=quality, project_id=current.project_id)
        if hit is not None and hit.frame_index == frame_index:
            png = cache.read_png(key)
            if png is not None:
                current_rev = _current_revision(settings, current.project_id,
                                                current.revision)
                authored = _authored_frame(spec, frame_entry)
                return ProjectFrameResult(
                    project_id=current.project_id, revision=current.revision,
                    current_revision=current_rev, frame_index=frame_index,
                    timestamp_num=frame_index * int(current.timebase.fps_den),
                    timestamp_den=int(current.timebase.fps_num),
                    timestamp_sec=round(float(Fraction(
                        frame_index * int(current.timebase.fps_den),
                        int(current.timebase.fps_num))), 6),
                    width=hit.width, height=hit.height,
                    render_backend=backend, cache_hit=True, cache_key=key,
                    quality=quality, content_signature=content_signature,
                    warnings=warnings, limitations=limitations,
                    render_ms=round((time.perf_counter() - started) * 1000, 2),
                    stale=current_rev != current.revision,
                    authored_frame=authored,
                    telemetry=_renderer_telemetry(backend, cache_hit=True),
                    png_bytes=png)
        try:
            image = compose_slice_frame(spec, frame_index, settings=settings,
                                        entry=frame_entry, cancel=cancel)
            if active_overlay_layers:
                from vidcraft.render.codevideo_render import capture_overlay_frame

                image = image if image.mode == "RGBA" else image.convert("RGBA")
                fps_num = int(current.timebase.fps_num)
                fps_den = max(int(current.timebase.fps_den), 1)
                for clip, out_start in active_overlay_layers:
                    if cancel is not None and cancel():
                        raise PreviewCancelled("overlay preview was cancelled")
                    vcm_layer: Image.Image | None = None
                    if clip.vcm is not None:
                        vcm_layer = capture_overlay_frame(
                            settings, current, clip, frame_index,
                            trust_store=trust_store, assets=assets, meta=meta,
                            sandbox=overlay_sandbox, cancel=cancel,
                        )
                    image = compose_direct_overlay(
                        image,
                        clip,
                        frame_index,
                        out_start=out_start,
                        fps_num=fps_num,
                        fps_den=fps_den,
                        assets=assets,
                        meta=meta,
                        vcm_image=vcm_layer,
                    )
                if cancel is not None and cancel():
                    raise PreviewCancelled("overlay preview was cancelled")
            if not sequences and has_text_clips:
                image = _apply_ass_captions_single_frame(
                    settings, image, current, assets, meta, frame_index, applied_folds,
                )
        except (PreviewCancelled, Cancelled):
            raise
        except DomainError as exc:
            payload = exc.payload
            code = str(payload.get("code", "UNSUPPORTED"))
            if code in ("VCM_UNTRUSTED", "VCM_MODULE_MISSING",
                        "SANDBOX_UNAVAILABLE", "CANCELLED"):
                raise
            raise _V2Refusal(str(payload.get("message", "v2 compose failed")),
                             code=code) from exc
        except Exception as exc:  # noqa: BLE001 — fall back, never guess
            raise _V2Refusal(f"v2 single-frame compose failed: {exc}") from exc
        png, width, height = _png_bytes(image, int(spec.width),
                                        int(spec.height), quality)
        cache.put(key, png, project_id=current.project_id,
                  revision=current.revision, frame_index=frame_index,
                  quality=quality, render_backend=backend,
                  content_signature=content_signature,
                  width=width, height=height)
        current_rev = _current_revision(settings, current.project_id,
                                        current.revision)
        return ProjectFrameResult(
            project_id=current.project_id, revision=current.revision,
            current_revision=current_rev, frame_index=frame_index,
            timestamp_num=frame_index * int(current.timebase.fps_den),
            timestamp_den=int(current.timebase.fps_num),
            timestamp_sec=round(float(Fraction(
                frame_index * int(current.timebase.fps_den),
                int(current.timebase.fps_num))), 6),
            width=width, height=height, render_backend=backend,
            cache_hit=False, cache_key=key, quality=quality,
            content_signature=content_signature, warnings=warnings,
            limitations=limitations,
            render_ms=round((time.perf_counter() - started) * 1000, 2),
            stale=current_rev != current.revision,
            authored_frame=_authored_frame(spec, frame_entry),
            telemetry=_renderer_telemetry(backend, cache_hit=False),
            png_bytes=png)
    except _V2Refusal as exc:
        v2_refusal = exc
        limitations.append(CapabilityLimitation(
            code=exc.code, message=exc.message, backend="v2-slice"))

    # ---- v1 reference-preview fallback ---------------------------------
    if not ctx.allow_v1_fallback or ctx.require_fast:
        reason = v2_refusal.message if v2_refusal is not None else "v2 path unavailable"
        raise err("UNSUPPORTED",
                  f"this frame needs the v1 preview fallback ({reason}); "
                  "set allow_v1_fallback=true to render it",
                  location={"frame": frame_index, "quality": quality},
                  details={"limitations": [item.model_dump() for item in limitations]},
                  suggestions=[{"action": "preview",
                                "params": {"allow_v1_fallback": True}}])
    pre_warnings, pre_limitations = _preflight_notes(
        settings, current, assets, meta, sequences, trust_store)
    warnings.extend(pre_warnings)
    limitations.extend(pre_limitations)
    vcm_hashes = _collect_vcm_hashes(current, sequences)
    v1_sandbox: SandboxProfile | None = None
    v1_isolation: dict[str, Any] | None = None
    if vcm_hashes:
        from vidcraft.render.browser_executor import resolve_browser_sandbox

        v1_sandbox, v1_isolation = resolve_browser_sandbox(settings)
        limitations = [
            item for item in limitations
            if item.code not in ("BROWSER_ISOLATION", "BROWSER_UNISOLATED")
        ]
        limitations.append(_isolation_limitation(v1_isolation, "v1-preview"))
    content_signature = (
        f"{current.project_id}|{base_signature}|v1|{quality}|"
        f"{V1_REFERENCE_VERSION}|fonts:{repr(tuple(settings.caption_fonts))}"
        f"{_isolation_tag(v1_isolation)}")
    key = _cache_key(content_signature, quality)
    hit = cache.get(key, expected_signature=content_signature,
                    expected_quality=quality, project_id=current.project_id)
    if hit is not None and hit.frame_index == frame_index:
        png = cache.read_png(key)
        if png is not None:
            current_rev = _current_revision(settings, current.project_id,
                                            current.revision)
            return ProjectFrameResult(
                project_id=current.project_id, revision=current.revision,
                current_revision=current_rev, frame_index=frame_index,
                timestamp_num=frame_index * int(current.timebase.fps_den),
                timestamp_den=int(current.timebase.fps_num),
                timestamp_sec=round(float(Fraction(
                    frame_index * int(current.timebase.fps_den),
                    int(current.timebase.fps_num))), 6),
                width=hit.width, height=hit.height,
                render_backend="v1-preview", cache_hit=True, cache_key=key,
                quality=quality, content_signature=content_signature,
                warnings=warnings, limitations=limitations,
                render_ms=round((time.perf_counter() - started) * 1000, 2),
                stale=current_rev != current.revision,
                authored_frame=None,
                telemetry=_renderer_telemetry(
                    "v1-preview", cache_hit=True,
                    fallback_reason=(v2_refusal.message if v2_refusal is not None else ""),
                    refusal_code=(v2_refusal.code if v2_refusal is not None else ""),
                ),
                png_bytes=png)

    reference, frame_count, ref_meta, ref_warnings = _ensure_reference_preview(
        settings, current, assets, meta, trust_store=trust_store,
        sequences=sequences, cancel=cancel,
        sandbox=v1_sandbox, isolation_info=v1_isolation)
    warnings.extend(ref_warnings)
    if frame_index >= frame_count:
        raise err("SCHEMA",
                  f"frame {frame_index} outside rendered timeline "
                  f"[0,{frame_count}) (transitions fold the output shorter)",
                  location={"frame": frame_index, "frames": frame_count},
                  details={"reference": reference.name})
    image = _extract_v1_frame(settings, reference, frame_index, cancel=cancel)
    png, width, height = _png_bytes(image, int(ref_meta.get(
        "width", current.canvas.width)), int(ref_meta.get(
            "height", current.canvas.height)), quality)
    cache.put(key, png, project_id=current.project_id,
              revision=current.revision, frame_index=frame_index,
              quality=quality, render_backend="v1-preview",
              content_signature=content_signature,
              width=width, height=height)
    current_rev = _current_revision(settings, current.project_id,
                                    current.revision)
    return ProjectFrameResult(
        project_id=current.project_id, revision=current.revision,
        current_revision=current_rev, frame_index=frame_index,
        timestamp_num=frame_index * int(current.timebase.fps_den),
        timestamp_den=int(current.timebase.fps_num),
        timestamp_sec=round(float(Fraction(
            frame_index * int(current.timebase.fps_den),
            int(current.timebase.fps_num))), 6),
        width=width, height=height, render_backend="v1-preview",
        cache_hit=False, cache_key=key, quality=quality,
        content_signature=content_signature, warnings=warnings,
        limitations=limitations,
        render_ms=round((time.perf_counter() - started) * 1000, 2),
        stale=current_rev != current.revision,
        authored_frame=None,
        telemetry=_renderer_telemetry(
            "v1-preview", cache_hit=False,
            fallback_reason=(v2_refusal.message if v2_refusal is not None else ""),
            refusal_code=(v2_refusal.code if v2_refusal is not None else ""),
        ),
        png_bytes=png)

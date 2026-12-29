"""FFmpeg backend: owns ALL filter construction. MCP/agents never build filters.

Built on ffmpeg-python (typed graph nodes, automatic escaping, list-args
execution) and OpenCV-headless (frame sampling). ffprobe stays a pinned
subprocess because ffmpeg-python cannot set timeouts or custom binaries.
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import re
import subprocess
import tempfile
import time
import uuid
from fractions import Fraction
from itertools import count
from pathlib import Path
from typing import Any, cast

import ffmpeg
from pydantic import BaseModel, ConfigDict

from vidcraft.domain.errors import err
from vidcraft.domain.models import Project
from vidcraft.platforms import kill_process_tree, process_rss_mb
from vidcraft.render.transitions import NATIVE_XFADE
from vidcraft.settings import Settings
from vidcraft.storage.jobs import Cancelled, JobContext

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


def should_deinterlace(transform: dict | None, info: dict | None) -> bool:
    """Auto-deinterlace rule (Batch A, no schema break).

    - transform.deinterlace is True  -> always yadif.
    - transform.deinterlace is False -> never yadif (manual opt-out).
    - missing/None                   -> yadif iff the ingested probe says
      the source is interlaced (field_order tt/bb/tb/bt).
    """
    t = transform or {}
    flag = t.get("deinterlace", None)
    if flag is True:
        return True
    if flag is False:
        return False
    return bool((info or {}).get("interlaced"))


def _is_image(p: Path) -> bool:
    return p.suffix.lower() in _IMAGE_EXTS


def _mem_cap_mb() -> int:
    """Per-process RSS cap for ffmpeg, MiB. 0 disables the guard.

    A runaway filter graph (e.g. reversing an infinite stream) can otherwise
    allocate tens of GB and trigger a system-wide OOM kill. The cap turns that
    into a clear, local ffmpeg error.
    """
    raw = os.environ.get("VIDCRAFT_FFMPEG_MAXRSS_MB", "8192").strip()
    try:
        return max(0, int(raw))
    except ValueError:
        return 8192


def _run(cmd: list[str], timeout: int = 600, cwd: Path | None = None,
         on_proc=None, is_cancelled=None) -> None:
    """Blocking run that can be killed on cancellation (job manager).

    on_proc(proc|None) registers the child so cancel kills the process tree
    instead of waiting for ffmpeg to finish. is_cancelled() is polled.
    Set VIDCRAFT_DUMP_ARGV=1 to log every compiled argv to stderr (CI
    diagnostics for hangs: the last dumped argv before a timeout is the
    hanging filtergraph).
    """
    import os as _os

    if _os.environ.get("VIDCRAFT_DUMP_ARGV") == "1":
        import sys as _sys

        try:
            printable = " ".join(cmd)
        except Exception:  # noqa: BLE001
            printable = repr(cmd)[:2000]
        print(f"vidcraft ffmpeg argv ({len(cmd)} args): {printable[:4000]}",
              file=_sys.stderr)
    # A file-backed stderr cannot deadlock on a full pipe. wait(timeout)
    # returns as soon as encoding ends and keeps cancellation checks bounded.
    with tempfile.TemporaryFile() as stderr:
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=stderr,
                                    shell=False, cwd=cwd)
        except FileNotFoundError as exc:
            raise RuntimeError("ffmpeg not found. Install FFmpeg (see README).") from exc
        if on_proc is not None:
            with contextlib.suppress(Exception):
                on_proc(proc)
        try:
            deadline = time.monotonic() + timeout
            mem_cap = _mem_cap_mb()
            while True:
                if is_cancelled is not None and is_cancelled():
                    raise Cancelled("cancel requested during ffmpeg run")
                rss = process_rss_mb(proc.pid) if mem_cap else None
                if rss is not None and rss > mem_cap:
                    raise RuntimeError(f"ffmpeg exceeded memory cap {mem_cap} MiB (RSS {rss:.0f} MiB)")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError(f"ffmpeg timed out after {timeout}s")
                try:
                    proc.wait(timeout=min(0.2, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
            if proc.returncode:
                if is_cancelled is not None and is_cancelled():
                    raise Cancelled("ffmpeg killed on cancel request")
                size = stderr.seek(0, os.SEEK_END)
                stderr.seek(max(0, size - 2000))
                reason = stderr.read().decode(errors="replace").strip() or f"exit {proc.returncode}"
                raise RuntimeError(f"ffmpeg failed: {reason}")
        finally:
            if proc.poll() is None:
                # Windows package-manager shims (e.g. Chocolatey) are parent
                # processes of the real ffmpeg.exe; kill the whole tree so a
                # timed-out/cancelled export cannot leave an orphan encoder.
                with contextlib.suppress(ProcessLookupError, OSError):
                    kill_process_tree(proc)
                proc.wait()
            if on_proc is not None:
                with contextlib.suppress(Exception):
                    on_proc(None)


def extract_analysis_audio(s: Settings, source: Path, out: Path, max_sec: float,
                           ctx: JobContext | None = None, *,
                           source_range_ms: tuple[int, int] | None = None) -> None:
    """Decode first-stream PCM, preserving source-relative audio delay."""
    seek: list[str] = []
    duration = f"{max_sec:.3f}"
    if source_range_ms is not None:
        start, end = source_range_ms
        if start < 0 or end <= start:
            raise err("SCHEMA", "Invalid source audio range")
        seconds, milliseconds = divmod(start, 1000)
        seek = ["-ss", f"{seconds}.{milliseconds:03d}"]
        seconds, milliseconds = divmod(end - start, 1000)
        duration = f"{seconds}.{milliseconds:03d}"
    cmd = [s.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
           *seek, "-i", str(source), "-map", "0:a:0", "-t", duration,
           "-af", "aresample=async=1:first_pts=0", "-ac", "1", "-ar", "16000",
           "-c:a", "pcm_s16le", "-f", "wav", str(out)]
    _run(cmd, timeout=300, on_proc=ctx.on_proc if ctx is not None else None,
         is_cancelled=(lambda: ctx.cancelled) if ctx is not None else None)


def _run_graph(stream: Any, s: Settings, timeout: int = 600, cwd: Path | None = None,
               on_proc=None, is_cancelled=None) -> None:
    """Compile an ffmpeg-python graph and run it with OUR pinned binary.

    compile() output always starts with the exe name; swapping argv[0] keeps
    PATH hijacking and shell injection out while keeping typed construction.
    cwd pins relative filter inputs (e.g. the ASS file) deterministically.
    """
    cmd = list(stream.compile())
    cmd[0] = s.ffmpeg_bin
    cmd[1:1] = ["-hide_banner", "-y", "-v", "error"]
    _run(cmd, timeout=timeout, cwd=cwd, on_proc=on_proc, is_cancelled=is_cancelled)


_ORIG_RUN = _run
_ORIG_RUN_GRAPH = _run_graph


def encode_alpha_png_sequence(s: Settings, frames_dir: Path, pattern: str,
                              fps_num: int, fps_den: int, out: Path,
                              timeout: int = 600, is_cancelled=None, *,
                              start_number: int | None = None,
                              frame_count: int | None = None,
                              pix_fmt: str = "argb") -> Path:
    """Encode a numbered PNG sequence to a lossless QTRLE alpha movie.

    List-only argv (no shell), pinned ``settings.ffmpeg_bin``, ``cwd`` at the
    frame directory so the caller can pass a relative ``pattern``.  QTRLE with
    ``argb`` keeps straight alpha; it is an intermediate, never a deliverable
    codec claim.  ``start_number``/``frame_count`` optionally pin the image2
    range (external sequence handoff); omitted callers keep old behavior.
    """
    target = Path(out)
    target.parent.mkdir(parents=True, exist_ok=True)
    start_args: list[str] = []
    if start_number is not None:
        start_args = ["-start_number", str(int(start_number))]
    count_args: list[str] = []
    if frame_count is not None:
        count_args = ["-frames:v", str(int(frame_count))]
    _run(
        [
            s.ffmpeg_bin,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-framerate",
            f"{int(fps_num)}/{int(fps_den)}",
            *start_args,
            "-i",
            str(pattern),
            *count_args,
            "-c:v",
            "qtrle",
            "-pix_fmt",
            str(pix_fmt),
            str(target),
        ],
        timeout=timeout,
        cwd=Path(frames_dir),
        is_cancelled=is_cancelled,
    )
    if not target.is_file() or target.stat().st_size <= 0:
        raise RuntimeError(f"alpha overlay encoder produced no file: {target.name}")
    return target



def encode_opaque_png_sequence(s: Settings, frames_dir: Path, pattern: str,
                               fps_num: int, fps_den: int, out: Path,
                               timeout: int = 600) -> Path:
    """Encode a deterministic opaque H.264 intermediate from numbered PNGs."""
    out = out.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        _run([s.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
              "-framerate", f"{fps_num}/{fps_den}", "-i", pattern,
              "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
              "-pix_fmt", "yuv420p", "-threads", "1", "-movflags", "+faststart",
              str(out)], timeout=timeout, cwd=frames_dir)
    except (OSError, RuntimeError) as exc:
        raise err("MEDIA", f"opaque frame encode failed: {str(exc)[-200:]}",
                  location={"stage": "frame-fx"}) from exc
    if not out.is_file() or out.stat().st_size <= 0:
        raise err("MEDIA", "opaque frame encoder produced no file",
                  location={"stage": "frame-fx"})
    return out


def extract_slot_frames(s: Settings, asset: Path, duration: int,
                        project_fps: Fraction, out_dir: Path,
                        start_sec: Fraction | None = None) -> list[Path]:
    """Decode a bound video to numbered PNGs at the project frame rate."""
    out_dir.mkdir(parents=True, exist_ok=True)
    pattern = out_dir / "slot_%06d.png"
    rate = f"{project_fps.numerator}/{project_fps.denominator}"
    seek = ["-ss", f"{float(start_sec):.9f}"] if start_sec is not None and start_sec > 0 else []
    try:
        _run([s.ffmpeg_bin, "-y", "-v", "error", *seek, "-i", str(asset),
              "-vf", f"fps={rate}", "-frames:v", str(duration), "-start_number", "1",
              str(pattern)], timeout=max(120, duration))
    except (OSError, RuntimeError) as exc:
        raise err("MEDIA", f"bound footage decode failed: {str(exc)[-200:]}",
                  location={"asset": asset.name}) from exc
    frames = sorted(out_dir.glob("slot_*.png"))
    if not frames:
        raise err("MEDIA", "bound footage produced no frames", location={"asset": asset.name})
    # Short source footage holds the last decoded frame.
    return frames[:duration] + [frames[-1]] * max(0, duration - len(frames))


def extract_numbered_frame(s: Settings, video: Path, frame: int, out: Path,
                           *, is_cancelled=None) -> None:
    """Decode exactly one frame from a rendered video by its frame index.

    Uses input seeking to a half-frame before the target timestamp when the
    video has a valid constant frame rate, so long-form reference previews do
    not decode every preceding frame. Ambiguous/VFR probes keep the exact
    decode-from-zero selector as a correctness fallback.
    """
    seek: list[str] = []
    try:
        from vidcraft.media.probe import probe as _probe

        info = _probe(s, Path(video))
        num, den = int(info.get("fps_num") or 0), int(info.get("fps_den") or 1)
        if (num > 0 and den > 0 and not info.get("vfr_suspect")
                and int(frame) >= 0):
            timestamp = max(0.0, (int(frame) - 0.5) * den / num)
            if timestamp > 0:
                seek = ["-ss", f"{timestamp:.9f}"]
    except Exception:  # noqa: BLE001 - fallback must still extract correctly
        seek = []
    try:
        if seek:
            _run([s.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                  *seek, "-i", str(video), "-fps_mode", "passthrough",
                  "-frames:v", "1", str(out)], timeout=180,
                 is_cancelled=is_cancelled)
        else:
            _run([s.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                  "-i", str(video), "-vf", f"select=eq(n\\,{frame})",
                  "-fps_mode", "passthrough", "-frames:v", "1", str(out)], timeout=180,
                 is_cancelled=is_cancelled)
    except (OSError, RuntimeError) as exc:
        raise err("PREFLIGHT", f"v1 reference frame extraction failed: {str(exc)[-400:]}",
                  location={"frame": frame, "video": video.name}) from exc


#: Bump when per-segment render semantics change. Part of every segment key
#: so an upgrade never serves pixels produced by different code.
SEG_RENDER_VERSION = "vidcraft-seg/3"
VCM_OVERLAY_CLOCK_VERSION = "vcm-overlay-clock/2"


def _content_sha256(path: Path) -> str:
    """SHA-256 of a source file (segment identity, not mtime+size).

    Hashed once per unique path per ``render_project`` call, so an in-place
    rewrite with a restored mtime cannot reuse a stale segment.
    """
    import hashlib

    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _seg_hash(asset_key: str, src_in: int, dur: int, W: int, H: int,
              fps_n: int, fps_d: int, extra: str = "") -> str:
    import hashlib

    h = hashlib.sha1()
    h.update(f"{asset_key}|{src_in}|{dur}|{W}x{H}|{fps_n}/{fps_d}|{extra}".encode())
    return h.hexdigest()[:16]


def _stamped_src_rate(params: dict, fps_n: int, fps_d: int) -> tuple[int, int]:
    """Source rate for seek math: stamped ``src_rate_num/den`` when usable.

    The compiler stamps primary video and direct audio nodes rationally
    with ``timemap.seek_for_node``. Missing or
    invalid stamps fall back to the PROJECT rate — byte-identical to the
    legacy ``src_in / project_fps`` seek (AGENTS.md §0.3 fallback rule).
    """
    try:
        n = int(params.get("src_rate_num") or 0)
        d = int(params.get("src_rate_den") or 0)
    except (TypeError, ValueError):
        n, d = 0, 0
    if n > 0 and d > 0:
        return n, d
    return int(fps_n), int(fps_d)


def _seek_sec(src_in: int, rate_num: int, rate_den: int) -> Fraction:
    """Exact source seconds for ``src_in`` source frames (rational ``ss``).

    ``ss = src_in * src_den / src_num`` — one rounding at the formatting
    boundary, never float division as the source of truth.
    """
    return Fraction(int(src_in), 1) * Fraction(int(rate_den), int(rate_num))


def _seg_extra(params: dict, transform: dict, info: dict, rate: float) -> dict:
    """Cache-key extras for one V1 segment (pure, unit-testable).

    Covers effects/transform/motion/speed/curve/interp/edit-stack, plus the
    stamped source rate WHEN present: re-stamping a clip's rate re-keys its
    segments (no false hit), while unstamped (legacy) plans omit the field
    and keep their existing cache keys (no mass invalidation).
    """
    extra: dict = {"effects": params.get("effects", []),
                   "transform": transform,
                   "motion": params.get("motion", {}),
                   "speed": rate,
                   "speed_curve": params.get("speed_curve", []) or [],
                   "speed_interp": params.get("speed_interp", "linear") or "linear",
                   "stack": info.get("edit_stack", [])}
    node_masks = params.get("masks", []) or []
    if node_masks:  # conditional: maskless clips keep their old cache keys
        extra["masks"] = node_masks
    if transform.get("tonemap"):
        extra["tonemap_linearize"] = bool(
            str(info.get("color_transfer", "unknown")).lower() not in ("unknown", ""))
    try:
        rn, rd = int(params.get("src_rate_num") or 0), int(params.get("src_rate_den") or 0)
    except (TypeError, ValueError):
        rn, rd = 0, 0
    if rn > 0 and rd > 0:
        extra["src_rate"] = [rn, rd]
    return extra


@contextlib.contextmanager
def _atomic_path(final: Path):
    """Yield a unique tmp sibling; ``os.replace`` onto `final` on success.

    Kills (cancel/timeout/OOM) never leave a partial at the cache name, so a
    later ``exists()`` hit cannot serve a truncated segment as done.
    """
    tmp = final.with_name(
        f"{final.stem}.tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}{final.suffix}")
    try:
        yield tmp
        os.replace(tmp, final)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _seg_usable(s: Settings, path: Path, *,
                expect_duration: float | None = None,
                width: int | None = None,
                height: int | None = None) -> bool:
    """Cache-hit validation: non-empty + decodable + optional shape check.

    A truncated kill-leftover (size 0, missing moov) probes as unusable and
    re-renders instead of poisoning the concat; when the caller knows the
    expected duration/canvas, a decodable but wrong file is also a miss.
    Never raises: doubt means re-render (a false miss, never a false hit).
    """
    try:
        if not path.is_file() or path.stat().st_size <= 0:
            return False
    except OSError:
        return False
    try:
        from vidcraft.media import probe as _probe

        info = _probe.probe(s, path)
        duration = float(info.get("duration", 0) or 0)
        if duration <= 0:
            return False
        if expect_duration is not None and expect_duration > 0:
            # Frame-scale tolerance: a 0.1 s segment must not accept a
            # 0.2 s file; long segments still allow encoder rounding.
            tolerance = max(0.05, min(0.15, 0.02 * float(expect_duration)))
            if abs(duration - float(expect_duration)) > tolerance:
                return False
        if width is not None and int(info.get("width", 0) or 0) != int(width):
            return False
        if height is not None and int(info.get("height", 0) or 0) != int(height):
            return False
    except Exception:  # noqa: BLE001 — unprobable file re-renders
        return False
    return True


def _vfr_remap_guard(info: dict | None, *, where: str, src_in: int = 0,
                     speed: float = 1.0, curve=None, effects=None) -> None:
    """Honest refusal: VFR + rate remap needs the Wave-2 PTS-table path.

    Plain VFR playback (any ``src_in`` at speed 1, no ramp/reverse) still
    renders via the rational average seek — the VFR E2E contract. But speed,
    ramps, reverse or freeze-last re-map source time through a single average
    rate, which is silently wrong on irregular PTS. Detect (``vfr_suspect``
    from probe: avg != r_frame) and refuse loudly instead of average-seeking.
    """
    if not bool((info or {}).get("vfr_suspect")):
        return
    eids: set[str] = set()
    last_hold = False
    for e in effects or []:
        if not isinstance(e, dict):
            continue
        eid = str(e.get("id", ""))
        eids.add(eid)
        if eid == "time.freeze" and str(
                (e.get("params", {}) or {}).get("hold_frame", "first")) == "last":
            last_hold = True
    remap = (float(speed or 1.0) != 1.0 or bool(curve)
             or "time.reverse" in eids or last_hold)
    if not remap:
        return
    raise RuntimeError(
        f"VFR_REMAP_UNSUPPORTED: {where} is VFR-suspect (avg_frame_rate != "
        "r_frame_rate); speed/ramp/reverse/freeze-last remap needs the "
        "Wave-2 PTS-table path — transcode to CFR or render at speed 1 "
        "without a ramp")


def _apply_tonemap(v: Any, algo: str, linearize: bool) -> Any:
    """HDR ingest -> SDR delivery (no HDR output claimed).

    The zscale conversions need KNOWN source tags — zscale has no conversion
    path from "unknown". Tagged sources get the full linearize -> curve ->
    bt709 chain; untagged sources get tonemap alone (no fake calibration).
    """
    if linearize:
        v = v.filter("zscale", transfer="linear")
        v = v.filter("tonemap", str(algo), desat=0)
        return v.filter("zscale", primaries="bt709", transfer="bt709",
                        matrix="bt709", range="tv")
    return v.filter("tonemap", str(algo), desat=0)


def _picture(v: Any, W: int, H: int, plan_fps: str, effects: list[dict],
               transform: dict | None, stack: list[dict],
               src_w: int, src_h: int, motion: dict | None = None,
               masks: list | None = None, seg_fps: float = 30.0,
               tonemap_linearize: bool = False, ten_bit: bool = False) -> Any:
    """Per-segment picture chain. Only registry-tested effect ids land here.

    Order (v3.4 §4.2): source-space stack crop/rotate/flip -> cover|fit base ->
    user transform (zoom/pan/rotate/flip) -> video motion pan/fades (Batch C,
    fill mode only) -> tone (stack, then clip effects) -> tracked masks ->
    normalize. Unknown ids are rejected loudly at patch time, never silently.
    """
    from vidcraft.render import motion as _motion

    t = transform or {}
    mo = motion or {}
    v = _apply_stack_geometry(v, stack, src_w, src_h)
    if t.get("deinterlace") is True:
        v = v.filter("yadif", mode="send_frame")
    if t.get("tonemap"):
        v = _apply_tonemap(v, str(t["tonemap"]), tonemap_linearize)
    if t.get("mode", "fill") == "fit":
        v = v.filter("scale", W, H, force_original_aspect_ratio="decrease")
        v = v.filter("pad", W, H, "(ow-iw)/2", "(oh-ih)/2", color="black")
    else:
        v = v.filter("scale", W, H, force_original_aspect_ratio="increase")
        # pan offsets in pixels; default centers the crop window.
        # motion.x/y keyframes (clip-local frames) animate the crop window
        # as offsets from this base (default 0 = follow the static framing).
        base_x = t.get("x", "(in_w-out_w)/2")
        base_y = t.get("y", "(in_h-out_h)/2")
        x_keys = (mo.get("x", []) or []) if isinstance(mo, dict) else []
        y_keys = (mo.get("y", []) or []) if isinstance(mo, dict) else []
        if len(x_keys) >= 2:
            curve = _motion.build_expr(
                [{"t": round(k["frame"] / seg_fps, 4), "value": float(k["value"]),
                  "interp": k.get("interp", "linear")} for k in x_keys], var="t")
            base_x = f"({base_x})+({curve})"
        if len(y_keys) >= 2:
            curve = _motion.build_expr(
                [{"t": round(k["frame"] / seg_fps, 4), "value": float(k["value"]),
                  "interp": k.get("interp", "linear")} for k in y_keys], var="t")
            base_y = f"({base_y})+({curve})"
        v = v.filter("crop", W, H, base_x, base_y)
    sx = float(t.get("scale_x", t.get("scale", 1.0)))
    sy = float(t.get("scale_y", t.get("scale", 1.0)))
    if sx != 1.0 or sy != 1.0:
        v = v.filter("scale", f"iw*{sx:.4f}", f"ih*{sy:.4f}")
        v = v.filter("crop", W, H)  # re-center after zoom
    rot = float(t.get("rotation_deg", 0.0))
    if rot:
        v = v.filter("rotate", f"{rot}*PI/180", fillcolor="black")
        v = v.filter("scale", W, H, force_original_aspect_ratio="increase")
        v = v.filter("crop", W, H)
    flip = str(t.get("flip", "none"))
    if flip in ("h", "hv"):
        v = v.filter("hflip")
    if flip in ("v", "hv"):
        v = v.filter("vflip")
    v = _apply_stack_tone(v, stack, W, H)
    v = _apply_effects_tone(v, effects)
    v = _apply_video_grade(v, mo, seg_fps)
    v = _apply_video_opacity(v, mo, seg_fps)
    v = _apply_tracked_masks(v, masks, W, H, seg_fps)
    pix = "yuv420p10le" if ten_bit else "yuv420p"
    return v.filter("setsar", 1).filter("fps", fps=plan_fps).filter("format", pix)


def _apply_video_grade(v: Any, motion: dict, fps: float,
                       offset_sec: float = 0.0) -> Any:
    """Keyframed eq grade (brightness/contrast/saturation) at clip-local time.

    Per-frame expression evaluation: `eq(..., eval="frame")` reads `t`, which
    is segment-local for timeline clips (each rendered segment starts at t=0)
    and absolute timeline time for overlays (their PTS was shifted by the
    overlay start), so callers pass ``offset_sec`` accordingly. Unkeyed
    components are left out of the filter so eq keeps its neutral defaults (a
    brightness-only ramp never resets contrast/saturation). Runs after the
    look/LUT chain and before the fade stage, so a fade-out still ends on black.
    """
    from vidcraft.render import motion as _motion

    if not isinstance(motion, dict):
        return v
    exprs: dict[str, str] = {}
    for prop in ("brightness", "contrast", "saturation"):
        keys = motion.get(prop, []) or []
        if not keys:
            continue
        ks = sorted(({"t": round(offset_sec + k["frame"] / fps, 4),
                      "value": float(k["value"]),
                      "interp": k.get("interp", "linear")} for k in keys),
                    key=lambda k: k["t"])
        exprs[prop] = _motion.build_expr(ks, var="t")
    if not exprs:  # only add the filter when something is actually keyed
        return v
    return v.filter("eq", eval="frame", **exprs)


def _apply_video_opacity(v: Any, motion: dict, fps: float) -> Any:
    """Fade-based video opacity (0/1 endpoints only, validated at patch).

    Segment-local time: each rendered segment starts at t=0, and motion
    keyframes are clip-local frames, so no timeline offset is needed here
    (unlike overlay opacity, which rides the absolute timeline).
    """
    keys = (motion or {}).get("opacity", []) if isinstance(motion, dict) else []
    if len(keys) < 2:
        return v
    ordered = sorted(keys, key=lambda k: k["frame"])
    for a, b in zip(ordered, ordered[1:]):
        if a["value"] == 0.0 and b["value"] == 1.0:
            d = max(0.04, (b["frame"] - a["frame"]) / fps)
            v = v.filter("fade", t="in", st=round(a["frame"] / fps, 4), d=round(d, 4))
        elif a["value"] == 1.0 and b["value"] == 0.0:
            d = max(0.04, (b["frame"] - a["frame"]) / fps)
            v = v.filter("fade", t="out", st=round(a["frame"] / fps, 4), d=round(d, 4))
    return v


def _apply_tracked_masks(v: Any, masks: list | None, W: int, H: int, fps: float) -> Any:
    """Keyframed local adjustments (Batch C). Position interpolates across
    the segment (segment-local seconds); size renders from the FIRST keyframe
    (QA warns when later keyframes resize). Polygon has no video path —
    skipped here, warned in QA (same rule as static masked_tone)."""
    from vidcraft.render import motion as _motion

    for m in masks or []:
        if not isinstance(m, dict) or m.get("shape") == "polygon":
            continue
        keys = m.get("keyframes", []) or []
        if len(keys) < 2:
            continue
        k0 = keys[0]
        ow = max(1, int(round(float(k0["w"]) * W)))
        oh = max(1, int(round(float(k0["h"]) * H)))
        feather = max(float(m.get("feather_px", 20.0) or 0.0), 1.0)
        invert = bool(m.get("invert", False))
        effect, value = m.get("effect", "darken"), float(m.get("value", 0.5))

        def _expr(comp: str, scale: int) -> str:
            ks = [{"t": round(k["frame"] / fps, 4),
                   "value": round(float(k[comp]) * scale, 2),
                   "interp": k.get("interp", "linear")} for k in keys]
            ks.sort(key=lambda k: k["t"])
            return _motion.build_expr(ks, var="t")

        # split first: the same frame feeds both the untouched base and the patch
        split = v.filter_multi_output("split")
        main, src = split.stream(0), split.stream(1)
        ox, oy = _expr("x", W), _expr("y", H)
        patch = src.filter("crop", ow, oh, ox, oy)
        if effect == "brighten":
            patch = patch.filter("eq", brightness=max(-1.0, min(1.0, value / 3.0)))
        elif effect == "darken":
            patch = patch.filter("eq", brightness=max(-1.0, min(1.0, -value / 3.0)))
        else:  # blur
            patch = patch.filter("boxblur", luma_radius=min(max(value, 0), 50), luma_power=1)
        if m.get("shape") == "ellipse":
            cx, cy = ow / 2.0, oh / 2.0
            rx, ry = max(ow / 2.0, 0.5), max(oh / 2.0, 0.5)
            norm_r = f"sqrt(pow((X-{cx:.2f})/{rx:.2f},2)+pow((Y-{cy:.2f})/{ry:.2f},2))"
            alpha = f"255*clip((1-{norm_r})*{min(rx, ry):.2f}/{feather:.2f},0,1)"
        else:
            edge = f"min(X,min(Y,min({ow - 1}-X,{oh - 1}-Y)))"
            alpha = f"255*clip({edge}/{feather:.2f},0,1)"
        if invert:
            alpha = f"255-({alpha})"
        patch = patch.filter("format", "rgba").filter(
            "geq", r="r(X,Y)", g="g(X,Y)", b="b(X,Y)", a=alpha)
        v = ffmpeg.overlay(main, patch, x=ox, y=oy)
    return v


def _apply_effects_tone(v: Any, effects: list[dict]) -> Any:
    """Clip-level look effects (registry-tested only)."""
    for e in effects:
        v = _apply_clip_effect(v, e)
    return v


def _apply_stack_geometry(v: Any, stack: list[dict], src_w: int, src_h: int) -> Any:
    from vidcraft.domain.image_edits import inscribed_scale

    for item in stack:
        name, p = item["op"], item["params"]
        if name == "crop_rect" and src_w > 0 and src_h > 0:
            x, y, w, h = p["rect_norm"]
            v = v.filter("crop", int(w * src_w), int(h * src_h),
                         int(x * src_w), int(y * src_h))
        elif name == "rotate":
            v = v.filter("rotate", f"{p['degrees']}*PI/180", fillcolor="black")
            if p.get("auto_crop") and src_w > 0 and src_h > 0:
                # ffmpeg rotate keeps the canvas size (unlike Pillow expand):
                # cut the largest centered rect that holds no empty corners
                s = inscribed_scale(src_w, src_h, float(p["degrees"]))
                cw, ch = max(1, int(src_w * s) - 2), max(1, int(src_h * s) - 2)
                v = v.filter("crop", cw, ch, (src_w - cw) // 2, (src_h - ch) // 2)
        elif name == "flip":
            d = p.get("direction", "h")
            if d in ("h", "hv"):
                v = v.filter("hflip")
            if d in ("v", "hv"):
                v = v.filter("vflip")
    return v


def _eq(v: Any, brightness: float = 0.0, contrast: float = 1.0,
        saturation: float = 1.0) -> Any:
    return v.filter("eq", brightness=round(brightness, 4),
                    contrast=round(contrast, 4), saturation=round(saturation, 4))


def _apply_stack_tone(v: Any, stack: list[dict], W: int, H: int) -> Any:
    for item in stack:
        name, p = item["op"], item["params"]
        if name == "masked_tone":
            v = _apply_mask_tone_ffmpeg(v, item, W, H)
        elif name == "sharpen":
            v = v.filter("unsharp", luma_msize_x=5, luma_msize_y=5,
                         luma_amount=max(0.0, min(5.0, float(p.get("amount", 1.0)))),
                         chroma_amount=0.0)
        elif name == "denoise":
            s = max(0.0, min(1.0, float(p.get("strength", 0.0))))
            if s > 0:
                v = v.filter("hqdnr", luma_spatial=max(0.1, s * 4.0))
        elif name == "vignette":
            s = max(0.0, min(1.0, float(p.get("strength", 0.5))))
            if s > 0:
                v = _apply_mask_tone_ffmpeg(v, {"shape": "ellipse",
                                                "rect_norm": [0.0, 0.0, 1.0, 1.0],
                                                "feather_px": 60, "invert": True,
                                                "effect": "darken",
                                                "value": 1.4 * s}, W, H)
        elif name == "grain":
            a = max(0.0, min(1.0, float(p.get("amount", 0.3))))
            if a > 0:
                v = v.filter("noise", alls=int(a * 25), allf="t")
        elif name == "exposure":
            v = _eq(v, brightness=max(-1.0, min(1.0, p["ev"] / 3.0)))
        elif name == "brightness":
            v = _eq(v, brightness=p["value"])
        elif name == "contrast":
            v = _eq(v, contrast=p["value"])
        elif name == "saturation":
            v = _eq(v, saturation=p["value"])
        elif name == "grayscale":
            v = v.filter("hue", s=0)
        elif name == "warm":
            w = p["value"]  # normalized UI delta, NOT Kelvin
            v = v.filter("colorbalance", rs=round(0.12 * w, 4),
                         bs=round(-0.12 * w, 4))
        elif name == "white_balance":
            t = float(p["temp"])  # normalized UI delta, NOT Kelvin
            v = v.filter("colorbalance", rs=round(0.12 * t, 4),
                         bs=round(-0.12 * t, 4),
                         gm=round(0.10 * float(p.get("tint", 0.0)), 4))
        elif name == "hsl":
            v = v.filter("hue", h=round(float(p["hue_deg"]), 4),
                         s=max(0.0, float(p["saturation"])))
            light = float(p["lightness"])
            if light != 0.0:
                v = _eq(v, brightness=max(-1.0, min(1.0, light)))
        elif name == "levels":
            v = v.filter("levels",
                         in_black=round(float(p["black"]) * 255.0, 2),
                         in_white=round(float(p["white"]) * 255.0, 2),
                         in_gamma=round(float(p["gamma"]), 4))
        elif name == "curves":
            pts = " ".join(f"{x:.4f}/{y:.4f}" for x, y in p["points"])
            ch = p.get("channel", "rgb")
            if ch == "rgb":
                for c in ("r", "g", "b"):
                    v = v.filter("curves", **{c: pts})
            else:
                v = v.filter("curves", **{ch: pts})
    return v


def _apply_mask_tone_ffmpeg(v: Any, item: dict, W: int, H: int) -> Any:
    """Local adjustment on video: crop the region (expanded by feather),
    apply the tone/blur, cut a feathered alpha with geq, overlay it back.

    Same stack semantics as the Pillow path (same validation, same order).
    Polygon masks have no video path — rejected at validation with a pointer
    to the Pillow exporter.
    """
    import math

    p = item["params"]
    shape = p["shape"]
    if shape == "polygon":
        # Pillow-only path (see qa MASK_POLYGON_VIDEO_IGNORED).
        return v
    feather = max(float(p.get("feather_px", 20.0)), 1.0)
    invert = bool(p.get("invert", False))
    effect, value = p["effect"], float(p["value"])
    # split first: the same frame feeds both the untouched base and the patch
    split = v.filter_multi_output("split")
    main, src = split.stream(0), split.stream(1)
    if shape == "linear":
        ang = math.radians(float(p.get("angle_deg", 0.0)))
        c, s = math.cos(ang), math.sin(ang)
        projs = [x * c + y * s for x, y in ((0, 0), (W, 0), (0, H), (W, H))]
        lo, hi = min(projs), max(projs)
        span = (hi - lo) or 1.0
        alpha = (f"255*clip(((X*{c:.4f}+Y*{s:.4f})-{lo:.2f})/{span:.2f},0,1)")
        patch, ox, oy = src, 0, 0
    else:
        x, y, w, h = p["rect_norm"]
        f = int(feather)
        ex0, ey0 = max(0, int(x * W) - f), max(0, int(y * H) - f)
        ex1 = min(W, int((x + w) * W) + f)
        ey1 = min(H, int((y + h) * H) + f)
        pw, ph = ex1 - ex0, ey1 - ey0
        if pw <= 1 or ph <= 1:
            return v
        patch = src.filter("crop", pw, ph, ex0, ey0)
        ox, oy = ex0, ey0
        if shape == "rect":
            edge = f"min(X,min(Y,min({pw - 1}-X,{ph - 1}-Y)))"
            alpha = f"255*clip({edge}/{feather:.2f},0,1)"
        else:  # ellipse inscribed in the patch
            alpha = (f"255*clip((1-hypot((X-{pw / 2:.2f})/({pw / 2:.2f}),"
                     f"(Y-{ph / 2:.2f})/({ph / 2:.2f})))*{min(pw, ph) / 2:.2f}/{feather:.2f},0,1)")
    if effect == "brighten":
        patch = patch.filter("eq", brightness=max(-1.0, min(1.0, value / 3.0)))
    elif effect == "darken":
        patch = patch.filter("eq", brightness=max(-1.0, min(1.0, -value / 3.0)))
    else:  # blur
        patch = patch.filter("boxblur", luma_radius=min(max(value, 0), 50), luma_power=1)
    if invert:
        alpha = f"255-({alpha})"
    patch = patch.filter("format", "rgba").filter(
        "geq", r="r(X,Y)", g="g(X,Y)", b="b(X,Y)", a=alpha)
    return ffmpeg.overlay(main, patch, x=ox, y=oy)


def _stage_project_fonts(s: Settings, assets: dict[str, Path], meta: dict | None,
                         tmp: Path) -> str:
    """Copy ingested project fonts into tmp/fonts/ for the ass `fontsdir`.

    Returns "fonts" (cwd-relative, same proven pattern as subs.ass/LUTs) or
    "" when the project bundles no fonts. Only assets with a declared
    font_family are staged; undeclared font files stay inert.
    """
    import shutil

    infos = meta or {}
    staged = 0
    for aid, info in infos.items():
        if not isinstance(info, dict) or info.get("kind") != "font":
            continue
        if not (info.get("font_family") or "").strip():
            continue
        src = assets.get(aid)
        if src is None or not Path(src).exists():
            continue
        dest_dir = tmp / "fonts"
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / f"{aid}{Path(src).suffix.lower() or '.ttf'}"
        try:
            if not dest.exists():
                shutil.copyfile(src, dest)
            staged += 1
        except Exception:  # noqa: BLE001 — one bad file never blocks the render
            continue
    return "fonts" if staged else ""


def _localize_lut_paths(s: Settings, effects: list[dict], tmp: Path,
                        assets: dict | None = None,
                        meta: dict | None = None) -> list[dict]:
    """Validate LUTs against the ORIGINAL absolute path, then rewrite relative
    to the graph cwd (tmp/).

    Absolute Windows paths break the lut3d filename parse (drive-letter
    colon), the same class of bug as the ASS filename. Validation must see
    the absolute path; the filter must see the relative one.
    """
    import copy
    import os

    from vidcraft.domain.errors import err as _err
    from vidcraft.settings import is_path_allowed as _allowed

    out = copy.deepcopy(effects)
    for e in out:
        if e.get("id") != "look.lut":
            continue
        lut = str((e.get("params", {}) or {}).get("path", ""))
        if lut.startswith("asset:"):
            # portable project LUT: resolve from ingested assets, stage into tmp
            aid = lut.split("asset:", 1)[1].strip()
            src = (assets or {}).get(aid)
            if src is None or not Path(src).exists():
                raise _err("NOT_FOUND", f"LUT asset {aid} missing (relink first)",
                           location={"effect": e.get("id")})
            if meta is not None and (meta.get(aid, {}) or {}).get("kind") != "lut":
                raise _err("SCHEMA", f"Asset {aid} is not a LUT",
                           location={"effect": e.get("id")})
            import shutil as _sh

            dest = tmp / f"{aid}.cube"
            try:
                if not dest.exists():
                    _sh.copyfile(src, dest)
            except Exception as exc:  # noqa: BLE001
                raise _err("MEDIA", f"Cannot stage LUT {aid}: {exc}",
                           location={"effect": e.get("id")}) from exc
            e["params"]["path"] = dest.name  # cwd-relative, colon-safe
            continue
        lp = Path(lut).expanduser()
        if not lut.lower().endswith(".cube") or not lp.exists() or not _allowed(s, lp):
            raise _err("POLICY",
                       f"LUT must be an existing .cube file under approved roots: {lut}",
                       location={"effect": e.get("id")},
                       suggestions=[{"hint": "ingest the LUT (asset_ingest accepts .cube), "
                                             "then reference it as asset:<asset_id>"}])
        try:
            e["params"]["path"] = os.path.relpath(
                str(lp.resolve()), str(tmp.resolve()))
        except (OSError, ValueError):
            raise _err("POLICY", f"LUT path cannot be relativized: {lut}",
                       location={"effect": e.get("id")})
    return out


def _overlay_motion_expr(motion: dict, prop: str, start: float,
                         fps: float, default: float | str) -> str:
    """Absolute-timeline expression for an overlay x/y/scale property."""
    from vidcraft.render import motion as _motion

    keys = (motion or {}).get(prop, [])
    if len(keys) < 2:
        return f"{default}"
    absolute = [{"t": round(start + k["frame"] / fps, 4),
                 "value": k["value"], "interp": k.get("interp", "linear")}
                for k in keys]
    absolute.sort(key=lambda k: k["t"])
    return _motion.build_expr(absolute, var="t")


def _overlay_width(motion: dict, start: float, end: float, fps: float,
                   base_scale: float = 1.0, base_width: float = 480.0) -> str:
    """Scaled overlay width expression.

    ``base_width`` is 480 for a normal footage PiP and the project width for a
    full-canvas code-video overlay, so ``transform.scale``/motion scale mean
    the same fraction of the overlay canvas in both cases.
    """
    label = (str(int(base_width)) if float(base_width).is_integer()
             else f"{base_width:g}")
    keys = (motion or {}).get("scale", [])
    if len(keys) < 2:
        return f"{label}*{base_scale:.3f}" if base_scale != 1.0 else label
    from vidcraft.render import motion as _motion

    absolute = [{"t": round(start + k["frame"] / fps, 4),
                 "value": float(base_width) * base_scale * k["value"],
                 "interp": k.get("interp", "linear")} for k in keys]
    absolute.sort(key=lambda k: k["t"])
    return f"({_motion.build_expr(absolute, var='t')})"


def _overlay_xy(motion: dict, start: float, end: float, fps: float,
                transform: dict | None = None):
    tf = transform or {}
    dx = str(tf.get("x", "W-w-40") if "x" in tf else "W-w-40")
    dy = str(tf.get("y", "H-h-40") if "y" in tf else "H-h-40")
    x = _overlay_motion_expr(motion, "x", start, fps, dx)
    y = _overlay_motion_expr(motion, "y", start, fps, dy)
    return x, y


def _apply_overlay_matte(pip: Any, *, matte_cfg: dict, assets: dict,
                         meta: dict, plan: Any, plan_fps: str, fps: float, dur: float,
                         skip_sec: float, start: float, loc_start_frame: int,
                         full_frame_vcm: bool, alpha: bool,
                         overlay_pix: str,
                         video_input: Any) -> tuple[Any, bool, str]:
    """Apply a clip matte to an overlay stream (shared by static/dynamic scale).

    ``scale2ref`` fixes its output size at init from the reference input, so
    a frame-varying ``scale=...:eval=frame`` overlay must be merged with the
    matte BEFORE dynamic scaling; the static path keeps the historical
    post-scale matte resolution/feather behavior.
    """
    assert isinstance(matte_cfg, dict)
    m_aid = str(matte_cfg.get("asset_id") or "")
    msrc = assets.get(m_aid)
    if msrc is None or not Path(msrc).exists():
        raise RuntimeError(f"Missing matte asset {m_aid}")
    m_info = meta.get(m_aid, {}) or {}
    m_mode = str(matte_cfg.get("mode", "luma") or "luma")
    if m_mode not in ("alpha", "alpha_inv", "luma", "luma_inv"):
        raise RuntimeError(f"Unsupported matte mode {m_mode!r}")
    m_src_in = int(matte_cfg.get("src_in", 0) or 0)
    m_feather = float(matte_cfg.get("feather_px", 0.0) or 0.0)
    if _is_image(Path(msrc)):
        m_stream = (video_input(Path(msrc), loop=1, t=f"{max(0.04, dur):.3f}")
                    .filter("fps", fps=plan_fps))
    else:
        mrn, mrd = _stamped_src_rate(
            {"src_rate_num": m_info.get("fps_num"), "src_rate_den": m_info.get("fps_den")},
            plan.fps_num, plan.fps_den,
        )
        m_seek_base = _seek_sec(m_src_in, mrn, mrd)
        mopts: dict[str, Any] = {"t": f"{max(0.04, dur):.3f}"}
        m_ss_total = (float(m_seek_base) if m_src_in > 0 else 0.0) + skip_sec
        if m_ss_total > 0:
            mopts["ss"] = f"{m_ss_total:.3f}"
        m_stream = (video_input(Path(msrc), **mopts)
                    .filter("setpts", "PTS-STARTPTS")
                    .filter("fps", fps=plan_fps))
    if full_frame_vcm:
        if loc_start_frame > 0:
            m_stream = m_stream.filter("setpts", f"PTS+{loc_start_frame}")
    elif start > 0:
        m_stream = m_stream.filter("setpts", f"PTS+{start:.6f}/TB")
    if m_mode == "luma":
        m_stream = m_stream.filter("format", "gray")
    elif m_mode == "luma_inv":
        m_stream = m_stream.filter("format", "gray").filter("negate")
    elif m_mode == "alpha":
        m_stream = m_stream.filter("format", "rgba").filter("alphaextract")
    else:
        m_stream = m_stream.filter("format", "rgba").filter("alphaextract").filter("negate")
    scaled_matte = ffmpeg.filter_multi_output([m_stream, pip], "scale2ref", w="rw", h="rh")
    m_mask = scaled_matte.stream(0).filter("format", "gray")
    pip = scaled_matte.stream(1)
    if m_feather > 0.0:
        m_mask = m_mask.filter("gblur", sigma=f"{m_feather:.4f}").filter("format", "gray")
    if alpha:
        pip_split = pip.filter("format", "rgba").filter_multi_output("split")
        pip_rgb = pip_split.stream(0)
        pip_alpha = pip_split.stream(1).filter("alphaextract").filter("format", "gray")
        combined_alpha = ffmpeg.filter([pip_alpha, m_mask], "blend", all_mode="multiply").filter("format", "gray")
        pip = ffmpeg.filter([pip_rgb, combined_alpha], "alphamerge").filter("format", "rgba")
    else:
        pip = ffmpeg.filter([pip.filter("format", "rgba"), m_mask], "alphamerge").filter("format", "rgba")
        alpha = True
        overlay_pix = "rgba"
    return pip, alpha, overlay_pix


def _apply_overlay_opacity(pip: Any, motion: dict, start: float, end: float, fps: float):
    """Fade in/out segments from 0/1 opacity keyframes (exact for endpoints)."""
    keys = (motion or {}).get("opacity", [])
    if len(keys) < 2:
        return pip
    absolute = sorted(
        ({"t": round(start + k["frame"] / fps, 4), "value": k["value"]}
         for k in keys), key=lambda k: k["t"])
    for a, b in zip(absolute, absolute[1:]):
        if a["value"] == 0.0 and b["value"] == 1.0:
            pip = pip.filter("format", "rgba").filter(
                "fade", t="in", st=a["t"], d=max(0.04, b["t"] - a["t"]), alpha=1)
        elif a["value"] == 1.0 and b["value"] == 0.0:
            pip = pip.filter("format", "rgba").filter(
                "fade", t="out", st=a["t"], d=max(0.04, b["t"] - a["t"]), alpha=1)
    return pip


def _apply_clip_effect(v: Any, e: dict) -> Any:
    eid = e.get("id", "")
    p = e.get("params", {})
    if eid == "look.brightness_contrast":
        return _eq(v, brightness=float(p.get("brightness", 0.0)),
                   contrast=float(p.get("contrast", 1.0)))
    if eid == "look.saturation":
        return _eq(v, saturation=float(p.get("saturation", 1.0)))
    if eid == "look.monochrome":
        return v.filter("hue", s=0)
    if eid == "key.chroma":
        import re as _re

        from vidcraft.domain.errors import err as _err

        color = str(p.get("color", "green")).strip()
        hexcol = color
        m = _re.fullmatch(r"#?([0-9a-fA-F]{6})", color)
        named = {"green": "0x00FF00", "blue": "0x0000FF", "red": "0xFF0000",
                 "magenta": "0xFF00FF"}
        if m:
            hexcol = "0x" + m.group(1).upper()
        elif color.lower() in named:
            hexcol = named[color.lower()]
        else:
            raise _err("SCHEMA", f"chroma color must be hex or green|blue|red|magenta, got '{color}'",
                       location={"effect": eid})
        return v.filter("chromakey", color=hexcol,
                        similarity=max(0.01, min(1.0, float(p.get("similarity", 0.3)))),
                        blend=max(0.0, min(1.0, float(p.get("blend", 0.1)))))
    if eid == "look.lut":
        # path arrives tmp-relative (see _localize_lut_paths); validated there
        return v.filter("lut3d", str(p.get("path", "")))
    if eid == "stabilize.deshake":
        # Classical single-pass deshake (no models, no 2-pass files).
        # rx/ry = max shake px corrected; mirror edges (no black borders).
        from vidcraft.domain.errors import err as _err

        try:
            want = int(p.get("shakiness", 16))
        except (TypeError, ValueError):
            raise _err("SCHEMA", "deshake shakiness must be an integer",
                       location={"effect": eid}) from None
        if not 4 <= want <= 64:
            raise _err("SCHEMA", f"deshake shakiness {want} out of range [4, 64]",
                       location={"effect": eid})
        # ffmpeg >= 8 rejects deshake rx/ry that are not multiples of 16
        # ("rx must be a multiple of 16"). Round up to the next valid step so
        # the same request renders on old and new binaries.
        rx = ry = min(64, max(16, ((want + 15) // 16) * 16))
        edge = str(p.get("edge", "mirror"))
        if edge not in ("blank", "original", "clamp", "mirror"):
            raise _err("SCHEMA", "deshake edge must be blank|original|clamp|mirror",
                       location={"effect": eid})
        return v.filter("deshake", rx=rx, ry=ry, edge=edge)
    if eid.startswith("frei0r."):
        # gated upstream: require_tested blocks experimental at patch time,
        # and render_project refuses the whole plan when the binary lacks the
        # wrapper (portable projects from capable machines fail loudly here,
        # never render silently unfiltered).
        from vidcraft.render import frei0r as _fr

        entry_key = eid.split(".", 1)[1]
        args = _fr.build_args(entry_key, p)
        return v.filter("frei0r", **args)
    return v


# --------------------------------------------------------------- delivery ---
# P0-2 delivery profiles: codec, rate control, fps, resolution, audio and
# hardware encode. resolve_delivery() is pure — it never spawns ffmpeg — and
# returns a plain dict that render_project() consumes. Pass ffmpeg_caps()
# output as `caps` to VERIFY encoders; caps=None maps only (unit tests) and
# never claims availability. Rational frame rates only: fps is (num, den).

# canonical delivery options (strings so the MCP layer can return an honest
# UNSUPPORTED envelope instead of a Pydantic validation error)
DELIVERY_CODECS = ("h264", "hevc", "av1", "prores")
RATE_CONTROLS = ("crf", "cbr", "vbr")

_SW_PRESETS = ("ultrafast", "superfast", "veryfast", "faster", "fast", "medium",
               "slow", "slower", "veryslow", "placebo")
_NVENC_CQ_OFFSET = 5  # calibrated against x264 CRF on 1080p H.264
_NVENC_PRESET = {"ultrafast": "p1", "superfast": "p2", "veryfast": "p3",
                 "faster": "p3", "fast": "p4", "medium": "p5", "slow": "p6",
                 "slower": "p7", "veryslow": "p7", "placebo": "p7"}
_SVTAV1_PRESET = {"ultrafast": 13, "superfast": 12, "veryfast": 11, "faster": 10,
                  "fast": 9, "medium": 8, "slow": 6, "slower": 4,
                  "veryslow": 2, "placebo": 0}
_AOM_PRESET = {"ultrafast": 8, "superfast": 8, "veryfast": 7, "faster": 6,
               "fast": 5, "medium": 4, "slow": 3, "slower": 2,
               "veryslow": 1, "placebo": 0}
_PRORES_PROFILES = {"proxy": 0, "lt": 1, "standard": 2, "hq": 3, "4444": 4,
                    "4444xq": 5}
_NTSC_FPS = {"23.976": (24000, 1001), "29.97": (30000, 1001),
             "47.952": (48000, 1001), "59.94": (60000, 1001),
             "119.88": (120000, 1001)}
_NAMED_SIZES = {"720p": 720, "1080p": 1080, "1440p": 1440, "2160p": 2160,
                "4k": 2160, "uhd": 2160}  # short-edge pixels
_MAX_PIXELS = 7680 * 4320  # matches Settings.max_pixels default

# sw encoder -> ffmpeg_caps()["encoders"] key
_SW_CAPS_KEY = {"libx264": "libx264", "libx265": "libx265",
                "libsvtav1": "svtav1", "libaom-av1": "libaom_av1",
                "prores_ks": "prores"}
_CODECS: dict[str, dict[str, Any]] = {
    "h264": {"sw": ("libx264",),
             "hw": (("nvenc", "h264_nvenc", "nvenc_h264"),
                    ("qsv", "h264_qsv", "qsv_h264")),
             "pix": {8: "yuv420p"}, "container": "mp4", "tag": None,
             "estimate": 1.0},
    "hevc": {"sw": ("libx265",),
             "hw": (("nvenc", "hevc_nvenc", "nvenc_hevc"),
                    ("qsv", "hevc_qsv", "qsv_hevc")),
             "pix": {8: "yuv420p", 10: "yuv420p10le"}, "container": "mp4",
             "tag": "hvc1", "estimate": 1.6},
    "av1": {"sw": ("libsvtav1", "libaom-av1"), "hw": (),
            "pix": {8: "yuv420p"}, "container": "mp4",
            "tag": None, "estimate": 3.0},
    "prores": {"sw": ("prores_ks",), "hw": (),
               "pix": {10: "yuv422p10le"}, "container": "mov", "tag": None,
               "estimate": 0.9},
}


class DeliveryRequest(BaseModel):
    """Optional export overrides. Every default preserves pre-P0-2 behavior."""
    model_config = ConfigDict(extra="forbid", frozen=True)

    codec: str = "h264"                 # h264 | hevc | av1 | prores
    rate_control: str = "crf"           # crf | cbr | vbr
    bitrate: str = ""                   # cbr/vbr target, e.g. "8M" or "8000k"
    crf: int | None = None              # None -> kind default (18 export / 30 preview)
    preset: str = ""                    # encoder preset; prores: proxy|lt|standard|hq|4444
    fps: str = ""                       # "24", "29.97" or rational "30000/1001"
    resolution: str = ""                # "1080p", "4k" or "1920x1080"; keeps canvas aspect
    audio_bitrate: str = "192k"
    channels: int = 0                   # 0 = leave ffmpeg default (no -ac)
    hwaccel: str = "off"                # auto (probe-gated) | off
    ten_bit: bool = False

    def is_default(self) -> bool:
        return self == DeliveryRequest()


def _encoders(caps: dict | None) -> dict:
    if not caps:
        return {}
    return caps.get("encoders", caps) or {}


def _parse_kbps(value: Any, field: str, lo: int = 8, hi: int = 1_000_000) -> int:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        kbps = float(value)
    else:
        text = str(value or "").strip().lower()
        m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([km]?)", text)
        if not m:
            raise err("SCHEMA", f"{field} '{value}' is not a bitrate (use e.g. '8M' or '8000k')",
                      location={field: str(value)})
        kbps = float(m.group(1)) * (1000 if m.group(2) == "m" else 1)
    if not lo <= kbps <= hi:
        raise err("SCHEMA", f"{field} {kbps:g}k out of range [{lo}, {hi}]",
                  location={field: str(value)})
    return int(round(kbps))


def _parse_fps(text: str) -> tuple[int, int] | None:
    """'24' | '30000/1001' | '29.97' -> (num, den). None keeps the timebase."""
    t = str(text or "").strip().lower()
    if not t:
        return None
    if t in _NTSC_FPS:
        return _NTSC_FPS[t]
    m = re.fullmatch(r"(\d+)\s*/\s*(\d+)", t)
    if m:
        n, d = int(m.group(1)), int(m.group(2))
    elif re.fullmatch(r"\d+", t):
        n, d = int(t), 1
    else:
        raise err("SCHEMA", f"fps '{text}' is not a rational frame rate",
                  location={"fps": text},
                  suggestions=[{"fps": x} for x in
                               ("24", "25", "30", "50", "60", "23.976", "29.97",
                                "30000/1001")])
    if n <= 0 or d <= 0 or not 1 <= n / d <= 240:
        raise err("SCHEMA", f"fps {n}/{d} out of range [1, 240]",
                  location={"fps": text})
    return n, d


def _parse_resolution(text: str, canvas_w: int, canvas_h: int) -> tuple[int, int]:
    """'1080p' | '4k' | '1920x1080' | '' (canvas) -> even (w, h) in pixels.

    Named sizes are the SHORT side (1080p = 1080 on the short edge), so a
    9:16 canvas yields 1080x1920 and 4k yields 2160x3840 — orientation is
    never silently flipped into letterboxed landscape.
    """
    t = str(text or "").strip().lower()
    if not t or t in ("source", "canvas"):
        w, h = int(canvas_w), int(canvas_h)
    else:
        m = re.fullmatch(r"(\d{2,5})\s*[x*]\s*(\d{2,5})", t)
        if m:
            w, h = int(m.group(1)), int(m.group(2))
        elif t in _NAMED_SIZES:
            short = _NAMED_SIZES[t]
            if int(canvas_w) <= int(canvas_h):
                w = short
                h = int(round(canvas_h * short / max(1, canvas_w)))
            else:
                h = short
                w = int(round(canvas_w * short / max(1, canvas_h)))
        else:
            raise err("SCHEMA", f"resolution '{text}' is not WxH or a named size (1080p, 4k)",
                      location={"resolution": text},
                      suggestions=[{"resolution": x} for x in
                                   ("1080p", "4k", "1920x1080", "1080x1920")])
    w -= w % 2
    h -= h % 2
    if w < 16 or h < 16 or w * h > _MAX_PIXELS:
        raise err("UNSUPPORTED", f"output {w}x{h} is outside [16px, 8K]",
                  location={"resolution": text},
                  details={"max_pixels": _MAX_PIXELS})
    return w, h


def _pick_encoder(codec: str, req: DeliveryRequest, caps: dict | None,
                  warnings: list[str]) -> tuple[str, bool, str | None]:
    info = _CODECS[codec]
    encoders = _encoders(caps)
    if req.hwaccel == "auto":
        if caps is None:
            raise err("UNSUPPORTED",
                      "hwaccel=auto needs encoder capabilities (ffmpeg_caps probe); "
                      "use hwaccel=off when none were collected",
                      location={"hwaccel": "auto"})
        for kind, name, key in info["hw"]:
            if encoders.get(key):
                return name, True, kind
    if caps is not None:
        for name in info["sw"]:
            if encoders.get(_SW_CAPS_KEY[name]):
                if req.hwaccel == "auto":
                    warnings.append(
                        f"{codec} hardware encoder unavailable on this ffmpeg; "
                        f"using {name} (software)")
                return name, False, None
        raise err("UNSUPPORTED",
                  f"this ffmpeg has no {codec} encoder ({' or '.join(info['sw'])})",
                  location={"codec": codec},
                  suggestions=[{"codec": c} for c in DELIVERY_CODECS if c != codec])
    return info["sw"][0], False, None


def resolve_delivery(request: DeliveryRequest | dict | None = None, *,
                     canvas: tuple[int, int], timebase: tuple[int, int],
                     caps: dict | None = None, default_crf: int = 18,
                     default_preset: str = "medium") -> dict:
    """Map a DeliveryRequest to a concrete ffmpeg output plan.

    Pure: no subprocess, no file I/O. `caps` is the ffmpeg_caps() dict; when
    given, a requested encoder that is absent raises UNSUPPORTED instead of
    silently degrading (software fallback for hwaccel=auto is explicit in
    `warnings`). Returns width/height/fps_num/fps_den as rationals plus the
    exact output_options/audio_options to hand to ffmpeg.output().
    """
    req = request if isinstance(request, DeliveryRequest) else DeliveryRequest(**(request or {}))
    codec = str(req.codec or "").strip().lower()
    if codec not in _CODECS:
        raise err("UNSUPPORTED", f"unknown delivery codec '{req.codec}'",
                  location={"codec": req.codec},
                  suggestions=[{"codec": c} for c in DELIVERY_CODECS])
    rc = str(req.rate_control or "").strip().lower()
    if rc not in RATE_CONTROLS:
        raise err("SCHEMA", f"rate_control must be {'|'.join(RATE_CONTROLS)}, got '{req.rate_control}'",
                  location={"rate_control": req.rate_control})
    hw = str(req.hwaccel or "").strip().lower()
    if hw not in ("auto", "off"):
        raise err("SCHEMA", "hwaccel must be auto|off", location={"hwaccel": req.hwaccel})

    warnings: list[str] = []
    info = _CODECS[codec]

    # ---- bitrate / crf validation ----
    kbps = _parse_kbps(req.bitrate, "bitrate") if str(req.bitrate or "").strip() else None
    if codec == "prores":
        if rc != "crf" or kbps is not None:
            raise err("UNSUPPORTED",
                      "ProRes has no crf/cbr/vbr rate control; pick a ProRes profile "
                      "with preset=proxy|lt|standard|hq|4444",
                      location={"codec": "prores"},
                      suggestions=[{"preset": p} for p in _PRORES_PROFILES])
        if req.crf is not None:
            raise err("UNSUPPORTED", "ProRes has no crf; use preset=proxy|lt|standard|hq|4444",
                      location={"codec": "prores"},
                      suggestions=[{"preset": p} for p in _PRORES_PROFILES])
        crf_eff = None
    else:
        if rc == "crf" and kbps is not None:
            raise err("SCHEMA", "bitrate only applies to rate_control=cbr|vbr",
                      location={"bitrate": req.bitrate})
        if rc in ("cbr", "vbr") and kbps is None:
            raise err("SCHEMA", f"rate_control={rc} needs a bitrate (e.g. bitrate='8M')",
                      location={"bitrate": req.bitrate})
        crf_eff = int(req.crf) if req.crf is not None else int(default_crf)
        crf_max = 63 if codec == "av1" else 51
        if not 0 <= crf_eff <= crf_max:
            raise err("SCHEMA", f"crf {crf_eff} out of range [0, {crf_max}] for {codec}",
                      location={"crf": crf_eff})

    # ---- pixel format (10-bit honesty) ----
    if req.ten_bit:
        if 10 not in info["pix"]:
            raise err("UNSUPPORTED",
                      f"{codec} cannot deliver 10-bit here; use hevc or prores",
                      location={"codec": codec, "ten_bit": True},
                      suggestions=[{"codec": c} for c in ("hevc", "prores")])
        pix_fmt = info["pix"][10]
        ten_bit = True
    else:
        pix_fmt = info["pix"].get(8) or info["pix"][10]
        ten_bit = codec == "prores"  # ProRes is 10-bit by definition

    # ---- encoder + preset ----
    preset = str(req.preset or "").strip().lower()
    if codec == "prores":
        prof_name = preset or "hq"
        if prof_name not in _PRORES_PROFILES:
            raise err("SCHEMA", f"unknown ProRes profile '{prof_name}'",
                      location={"preset": prof_name},
                      suggestions=[{"preset": p} for p in _PRORES_PROFILES])
    else:
        preset = preset or default_preset
        if preset not in _SW_PRESETS:
            raise err("SCHEMA", f"unknown encoder preset '{preset}'",
                      location={"preset": preset},
                      suggestions=[{"preset": p} for p in _SW_PRESETS])

    encoder, hardware, hw_kind = _pick_encoder(codec, req, caps, warnings)

    # qsv accepts the libx264 preset names; nvenc and SVT-AV1 need integers
    if encoder.endswith("_nvenc"):
        preset_eff: Any = _NVENC_PRESET[preset]
    elif encoder == "libsvtav1":
        preset_eff = _SVTAV1_PRESET[preset]
    elif encoder == "libaom-av1":
        preset_eff = _AOM_PRESET[preset]
    else:
        preset_eff = preset

    opts: dict[str, Any] = {"vcodec": encoder, "pix_fmt": pix_fmt}
    if codec == "prores":
        opts["profile:v"] = _PRORES_PROFILES[preset or "hq"]
    elif rc == "crf":
        if encoder.endswith("_nvenc"):
            # NVENC CQ is not the same scale as x264 CRF: measured on the
            # RTX 4070 SUPER fixture, cq18 produced ~64% more bytes than
            # x264 CRF18 while cq23 (~crf+5) matched size/BT.709 quality.
            assert crf_eff is not None
            cq_eff = min(crf_max, crf_eff + (_NVENC_CQ_OFFSET if codec == "h264" else 0))
            opts.update({"rc": "vbr", "cq": cq_eff, "preset": preset_eff})
        elif encoder.endswith("_qsv"):
            opts.update({"global_quality": crf_eff, "preset": preset})
        elif encoder == "libsvtav1":
            opts.update({"crf": crf_eff, "preset": preset_eff})
        elif encoder == "libaom-av1":
            opts.update({"crf": crf_eff, "b:v": 0, "cpu-used": preset_eff})
        else:  # libx264 / libx265
            opts.update({"crf": crf_eff, "preset": preset})
    else:
        rate = f"{kbps}k"
        opts["b:v"] = rate
        if encoder.endswith("_nvenc"):
            opts.update({"rc": rc, "preset": preset_eff})
        elif encoder.endswith("_qsv"):
            opts.update({"preset": preset})
        elif encoder == "libsvtav1":
            opts.update({"preset": preset_eff})
        elif encoder == "libaom-av1":
            opts.update({"cpu-used": preset_eff})
        else:
            opts.update({"preset": preset})
        if rc == "cbr":
            # Guarded above: cbr/vbr without a bitrate raises SCHEMA, so the
            # cast below only guides the type checker (runtime no-op).
            opts.update({"minrate": rate, "maxrate": rate,
                         "bufsize": f"{cast(int, kbps) * 2}k"})

    container = str(info["container"])
    if container == "mp4":
        opts["movflags"] = "+faststart"
    if info["tag"]:
        opts["tag:v"] = info["tag"]  # hevc in mp4: hvc1 (Apple/QuickTime)

    # ---- fps / resolution (rationals) ----
    fps = _parse_fps(req.fps)
    fps_num, fps_den = fps if fps else (int(timebase[0]), int(timebase[1]))
    out_w, out_h = _parse_resolution(req.resolution, int(canvas[0]), int(canvas[1]))

    # ---- audio ----
    channels = int(req.channels or 0)
    if channels not in (0, 1, 2):
        raise err("SCHEMA", "channels must be 0 (unset), 1 or 2",
                  location={"channels": channels})
    audio_kbps = _parse_kbps(req.audio_bitrate or "192k", "audio_bitrate",
                             lo=8, hi=1024)
    audio_opts: dict[str, Any] = {"acodec": "aac", "b:a": f"{audio_kbps}k",
                                  "ar": "48000"}
    if channels:
        audio_opts["ac"] = channels

    # ---- metadata: never claim hardware that was not selected ----
    signature = "|".join([
        codec, encoder, f"rc={rc}", f"crf={crf_eff}", f"b={kbps}", f"preset={preset}",
        f"{out_w}x{out_h}", f"{fps_num}/{fps_den}", pix_fmt,
        f"aac={audio_kbps}k/ac={channels}", f"hw={hw}",
    ])
    base_fps = int(timebase[0]) / max(int(timebase[1]), 1)
    pixel_factor = (out_w * out_h) / max(1, int(canvas[0]) * int(canvas[1]))
    fps_factor = (fps_num / fps_den) / max(base_fps, 1e-9)
    estimate = (float(info["estimate"]) * (0.4 if hardware else 1.0)
                * min(4.0, max(0.25, pixel_factor))
                * min(2.0, max(0.5, fps_factor)))
    tag = (f"{codec}_{out_w}x{out_h}_{fps_num}-{fps_den}_"
           f"{hashlib.sha1(signature.encode('utf-8')).hexdigest()[:8]}")

    return {
        "codec": codec,
        "encoder": encoder,
        "hardware": hardware,
        "hw_kind": hw_kind,
        "hwaccel": hw,
        "rate_control": rc,
        "crf": crf_eff,
        "bitrate_kbps": kbps,
        "preset": preset if codec == "prores" else preset_eff,
        "pix_fmt": pix_fmt,
        "ten_bit": ten_bit,
        "container": container,
        "width": out_w,
        "height": out_h,
        "fps_num": fps_num,
        "fps_den": fps_den,
        "audio_codec": "aac",
        "audio_bitrate": f"{audio_kbps}k",
        "channels": channels or None,
        "output_options": opts,
        "audio_options": audio_opts,
        "warnings": warnings,
        "signature": signature,
        "tag": tag,
        "estimate_factor": round(estimate, 3),
    }


def _xfade_shift(frame: int, node_end: dict[str, int],
                 spans: list[tuple[str, str, float]] | None) -> float:
    """Post-xfade output-clock shift for an authored-timeline frame.

    Each applied transition shrinks the timeline by its duration, so content
    at or after a folded boundary shifts left by the spans folded before it.
    ``node_end`` maps plan node ids to their authored end frames; ``spans``
    is the ``_apply_transitions`` ``[(left_id, right_id, seconds)]`` list.
    Empty/None spans (the common case) sum to exactly 0 — ``x - 0 == x`` in
    IEEE — so enable windows and delays format byte-identically to the
    authored clock.
    """
    if not spans:
        return 0
    return sum(d for (lid, _rid, d) in spans
               if node_end.get(lid, frame + 1) <= frame)


def render_project(s: Settings, project: Project, assets: dict[str, Path], out: Path,
                   crf: int = 18, preset: str = "medium",
                   asset_meta: dict | None = None,
                   progress=None, cancel=None, on_proc=None,
                   sequences: dict[str, Project] | None = None,
                   delivery: dict | None = None,
                   record: dict | None = None,
                   incremental: bool | None = None,
                   include_audio: bool = True) -> Path:
    """M1 renderer. Renders EXACTLY what compiler.compile_project emits.

    ``record`` (optional, caller-owned dict) receives render facts the
    backend alone knows — currently ``xfade_applied_sec`` (overlap seconds
    folded by applied transitions, so the output is shorter than the
    authored timeline). Callers performing delivery verification must
    subtract it from the authored duration instead of re-deriving the
    fold (re-derivation drifts from the handle/adjacency rule in
    ``_apply_transitions``). Nothing is written on failure: the exception
    propagates before any caller reads the record.

    Two stages: (1) per-segment cached mp4s (speed/transform/stack aware),
    (2) ONE assembly graph (xfade transitions + ASS burn + PiP overlay +
    mixed audio bed with fades/limiter) so the picture is encoded once.
    Transitions without sufficient handles render as cuts (qa warns); xfade
    details and limits are documented in the v3.4 plan.

    `delivery` is a resolve_delivery() plan (P0-2): it changes the final
    encode (codec/pix_fmt/audio) and resamples resolution/fps in the assembly
    step. Segments stay on the project canvas + timebase, so the segment cache
    is shared across delivery profiles and timeline timing stays rational.
    None = legacy path: libx264 + crf/preset + aac 192k, byte-for-byte as
    before P0-2.

    progress(stage, done, total) reports segment-level progress for job
    polling. cancel() is polled between stages and inside ffmpeg runs;
    cancellation raises storage.jobs.Cancelled.
    """
    from vidcraft.render import compiler
    from vidcraft.render.subtitle_ass import write_ass
    from vidcraft.storage.jobs import Cancelled as _Cancelled

    def _check():
        if cancel is not None and cancel():
            raise _Cancelled("cancel requested between render stages")

    def _report(stage: str, done: int, total: int) -> None:
        if progress is not None:
            try:
                progress(stage, done, total)
            except Exception:  # noqa: BLE001 — progress must never break a render
                pass

    meta = asset_meta or {}
    plan = compiler.compile_project(project, sequences, asset_meta=meta)
    # Overlay-audio bed nodes survive only with manifest proof of a sounding
    # video asset; otherwise the overlay stays picture-only (images, silent
    # clips, or manifest-less direct calls keep the old behavior exactly).
    plan.audio_nodes = [
        a for a in plan.audio_nodes
        if not (a.params.get("overlay_audio", False) or False)
        or ((meta.get(a.params.get("asset_id", ""), {}) or {}).get("kind") == "video"
            and (meta.get(a.params.get("asset_id", ""), {}) or {}).get("has_audio"))
    ]
    from vidcraft.render import frei0r as _frei0r

    need_frei0r = sorted({e.get("id", "") for n in plan.nodes
                          for e in (n.params.get("effects", []) or [])
                          if str(e.get("id", "")).startswith("frei0r.")})
    if need_frei0r and not _frei0r.is_available(s):
        raise RuntimeError(
            f"frei0r effects {need_frei0r} need an ffmpeg with --enable-frei0r "
            "(this binary lacks the wrapper; unmount the effect or rebuild ffmpeg)")
    hdr = _hdr_delivery(plan, meta)  # None (SDR) or tag dict (uniform 10-bit)
    ten_bit = hdr is not None
    if ten_bit:
        if any(n.kind == "overlay" for n in plan.nodes):
            raise RuntimeError("HDR passthrough with overlays is v1-unsupported")
        if any(n.kind == "text_ass" for n in plan.nodes):
            raise RuntimeError("HDR passthrough with burned text is v1-unsupported")
    pix_fmt = "yuv420p10le" if ten_bit else "yuv420p"
    fps = plan.fps_num / max(plan.fps_den, 1)
    W, H = plan.width, plan.height
    plan_fps = f"{plan.fps_num}/{plan.fps_den}"

    # Delivery overrides (P0-2). Segments stay on the project canvas/timebase
    # (cache-safe); the assembly resamples once, right before the encode.
    if delivery:
        out_w = int(delivery.get("width") or W)
        out_h = int(delivery.get("height") or H)
        out_fps_num = int(delivery.get("fps_num") or plan.fps_num)
        out_fps_den = int(delivery.get("fps_den") or plan.fps_den)
        out_pix_fmt = str(delivery.get("pix_fmt") or pix_fmt)
        out_opts = dict(delivery.get("output_options") or {})
        audio_opts = dict(delivery.get("audio_options")
                          or {"acodec": "aac", "b:a": "192k", "ar": "48000"})
    else:
        out_w, out_h = W, H
        out_fps_num, out_fps_den = plan.fps_num, plan.fps_den
        out_pix_fmt = pix_fmt
        out_opts = {"vcodec": "libx264", "crf": crf, "preset": preset,
                    "pix_fmt": pix_fmt, "movflags": "+faststart"}
        audio_opts = {"acodec": "aac", "b:a": "192k", "ar": "48000"}
    audio_opts = _aac_audio_opts(audio_opts, _ffmpeg_major(s))
    segments = compiler.video_segments(plan)
    if not segments or all(n.kind == "gap" for n in segments):
        raise RuntimeError("No video clips to render")

    cache = out.parent / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    tmp = out.parent / "_segments"
    tmp.mkdir(parents=True, exist_ok=True)

    seg_files: list[Path] = []
    seg_durs: list[float] = []  # seconds, post-speed
    seg_kinds: list[str] = []  # "gap" | "clip:<id>" for transition folding
    total_units = len(segments) + 2  # segments + transitions + assembly
    content_digests: dict[str, str] = {}
    for i, n in enumerate(segments):
        _check()
        _report("segments", i, total_units)
        if n.kind == "gap":
            gap_dur = n.duration_frames / fps
            gap = cache / (f"gap_v2_{n.duration_frames}_{plan.fps_num}-{plan.fps_den}_"
                           f"{W}x{H}{'_10' if ten_bit else ''}.mp4")
            if not _seg_usable(s, gap, expect_duration=gap_dur,
                               width=W, height=H):
                color = ffmpeg.input(f"color=c=black:s={W}x{H}:r={plan_fps}", f="lavfi").filter(
                    "trim", end_frame=n.duration_frames)
                with _atomic_path(gap) as _gap_tmp:
                    _run_graph(ffmpeg.output(color, str(_gap_tmp),
                                             vcodec="libx264", pix_fmt=pix_fmt), s,
                               on_proc=on_proc, is_cancelled=cancel)
            seg_files.append(gap)
            seg_durs.append(gap_dur)
            seg_kinds.append("gap")
            continue
        aid = n.params["asset_id"]
        src = assets.get(aid)
        if src is None or not Path(src).exists():
            raise RuntimeError(f"Missing asset {aid}")
        info = meta.get(aid, {})
        rate = float(n.params.get("speed", 1.0) or 1.0)
        dur = n.duration_frames / fps
        curve = n.params.get("speed_curve", []) or []
        interp = n.params.get("speed_interp", "linear") or "linear"
        read_len = dur * rate
        from vidcraft.render import motion as _motion_mod

        if curve and not _is_image(src):
            read_len = sum(p["read_sec"] for p in
                           _motion_mod.ramp_pieces(curve, interp, n.duration_frames, fps))
        base_tf = dict(n.params.get("transform", {}) or {})
        auto_di = should_deinterlace(base_tf, info)
        if auto_di:
            base_tf = {**base_tf, "deinterlace": True}
        # Rational source clock: stamped src_rate when the compiler knows it,
        # project rate otherwise (legacy, byte-identical). ss is exact source
        # seconds — never src_in / project_fps on mixed-rate timelines.
        srn, srd = _stamped_src_rate(n.params, plan.fps_num, plan.fps_den)
        seg_src_in = int(n.params.get("src_in", 0) or 0)
        seek_base = _seek_sec(seg_src_in, srn, srd)
        _vfr_remap_guard(info, where=f"clip {n.id}", src_in=seg_src_in,
                         speed=rate, curve=curve,
                         effects=n.params.get("effects", []) or [])
        key_extra = _seg_extra(n.params, base_tf, info, rate)
        # Delivery pixel format and the segment renderer version belong in
        # the identity: SDR yuv420p and 10-bit HDR deliveries used to share a
        # key even though the encoded segments differ.
        key_extra = dict(key_extra)
        key_extra["pix_fmt"] = pix_fmt
        key_extra["renderer"] = SEG_RENDER_VERSION
        src_key = content_digests.get(str(src))
        if src_key is None:
            src_key = _content_sha256(Path(src))
            content_digests[str(src)] = src_key
        key = _seg_hash(
            f"{src}|{src_key}",
            n.params["src_in"], n.duration_frames, W, H,
            plan.fps_num, plan.fps_den,
            _canonical(key_extra),
        )
        seg = cache / f"seg_{key}.mp4"
        if not _seg_usable(s, seg,
                           expect_duration=n.duration_frames / max(fps, 1e-9),
                           width=W, height=H):
            stack = info.get("edit_stack", [])
            src_w = int(info.get("width", 0) or 0)
            src_h = int(info.get("height", 0) or 0)
            effects = _localize_lut_paths(s, n.params["effects"], tmp, assets, meta)
            motion = n.params.get("motion", {}) or {}
            masks = n.params.get("masks", []) or []
            tl = bool(key_extra.get("tonemap_linearize", False))
            scale_keys = motion.get("scale", []) if isinstance(motion, dict) else []
            if _is_image(src) and len(scale_keys) >= 1:
                # Ken Burns: zoom from first to last scale keyframe
                # (single key = static hold). Tone stack applies after.
                s0 = float(scale_keys[0]["value"])
                s1 = float(scale_keys[-1]["value"]) if len(scale_keys) > 1 else s0
                frames = max(1, n.duration_frames)
                inp = ffmpeg.input(str(src), loop=1).video
                v = _apply_stack_geometry(inp, stack, src_w, src_h)
                v = v.filter("zoompan", z=f"{s0}+({s1}-{s0})*on/{frames}",
                             d=n.duration_frames, s=f"{W}x{H}", fps=plan_fps)
                v = _apply_stack_tone(v, stack, W, H)
                v = _apply_effects_tone(v, effects)
                if base_tf.get("tonemap"):
                    v = _apply_tonemap(v, str(base_tf["tonemap"]), tl)
                v = _apply_video_grade(v, motion, fps)
                v = _apply_video_opacity(v, motion, fps)
                v = _apply_tracked_masks(v, masks, W, H, fps)
                v = v.filter("setsar", 1).filter("format", pix_fmt)
            elif _is_image(src):
                inp = ffmpeg.input(str(src), loop=1).video
                v = _picture(inp, W, H, plan_fps, effects,
                             base_tf, stack, src_w, src_h,
                             motion=motion, masks=masks, seg_fps=fps,
                             tonemap_linearize=tl, ten_bit=ten_bit)
            else:
                if curve:
                    # Variable ramp: decode each interval at its mean rate with a
                    # bare picture chain, concat, then apply output-space motion
                    # (pan/fades) and tracked masks ONCE on the full segment —
                    # keyframes live on the output timeline, so no per-piece
                    # remapping is needed and the motion stays exact.
                    from vidcraft.render import motion as _ramp

                    pieces = _ramp.ramp_pieces(curve, interp, n.duration_frames, fps)
                    parts, in_off = [], 0.0
                    for pc in pieces:
                        # Source clock: exact stamped base + source-second
                        # offsets (read_sec is source time at speed 1, any
                        # rates) — never src_in / project_fps on mixed rates.
                        ss = float(seek_base) + in_off
                        po: dict[str, Any] = {"t": f"{pc['read_sec']:.3f}"}
                        if ss > 0:
                            po["ss"] = f"{ss:.3f}"
                        pinp = ffmpeg.input(str(src), **po).video
                        pv = _picture(pinp, W, H, plan_fps, effects,
                                      base_tf, stack, src_w, src_h,
                                      motion=None, masks=None, seg_fps=fps,
                                      tonemap_linearize=tl, ten_bit=ten_bit)
                        if pc["rate"] != 1.0:
                            pv = pv.filter("setpts", f"PTS/{pc['rate']}")
                        parts.append(pv)
                        in_off += pc["read_sec"]
                    v = ffmpeg.concat(*parts) if len(parts) > 1 else parts[0]
                    v = _apply_video_grade(v, motion, fps)
                    v = _apply_video_opacity(v, motion, fps)
                    v = _apply_tracked_masks(v, masks, W, H, fps)
                else:
                    opts: dict[str, Any] = {}
                    if seg_src_in > 0:
                        opts["ss"] = f"{float(seek_base):.3f}"
                    opts["t"] = f"{read_len:.3f}"
                    inp = ffmpeg.input(str(src), **opts).video
                    eids = {e.get("id") for e in n.params["effects"]}
                    if "time.freeze" in eids:
                        # hold one decoded frame for the whole segment: the
                        # first by default, the last with hold_frame=last
                        # (reverse once, then select frame 0 — exact, no
                        # frame counting).
                        hold = next((e.get("params", {}) or {}).get("hold_frame", "first")
                                    for e in n.params["effects"]
                                    if e.get("id") == "time.freeze")
                        if str(hold) not in ("first", "last"):
                            raise RuntimeError(
                                f"time.freeze hold_frame must be first|last, got '{hold}'")
                        if str(hold) == "last":
                            inp = inp.filter("reverse").filter("setpts", "PTS-STARTPTS")
                        # After selecting a single frame the `loop` filter emits
                        # that frame forever; a second `reverse` would wait for
                        # EOF on an infinite stream and buffer every frame in
                        # RAM (unbounded growth, OOM on long holds). Repeating
                        # one frame is direction-agnostic, so no reverse.
                        inp = (inp.filter("select", "eq(n,0)")
                               .filter("loop", loop=-1, size=max(1, n.duration_frames))
                               .filter("setpts", "N/FRAME_RATE/TB"))
                    v = _picture(inp, W, H, plan_fps, effects,
                                 base_tf, stack, src_w, src_h,
                                 motion=motion, masks=masks, seg_fps=fps,
                                 tonemap_linearize=tl, ten_bit=ten_bit)
                    if rate != 1.0:
                        v = v.filter("setpts", f"PTS/{rate}")
                    if "time.reverse" in eids:
                        v = v.filter("reverse").filter("setpts", "PTS-STARTPTS")
            # cwd=tmp: relative filter inputs (LUT files) stay valid on Windows,
            # whose drive-letter colon breaks absolute filter paths.
            # Atomic publish: a killed render never leaves a partial at the
            # cache name (a later name-hit re-renders instead of false-hit).
            with _atomic_path(seg) as _seg_tmp:
                _run_graph(ffmpeg.output(v, str(_seg_tmp), t=f"{dur:.3f}",
                                         vcodec="libx264", pix_fmt=pix_fmt), s, cwd=tmp,
                           on_proc=on_proc, is_cancelled=cancel)
        seg_files.append(seg)
        seg_durs.append(dur)
        seg_kinds.append(f"clip:{n.id}")

    _check()
    _report("transitions", len(segments), total_units)
    seg_files, seg_durs, xfade_applied, xfade_spans = _apply_transitions(
        s, cache, plan_fps, seg_files, seg_durs, seg_kinds,
        project.transitions, fps, pix_fmt=pix_fmt,
        on_proc=on_proc, is_cancelled=cancel)
    if record is not None:
        # Exact applied fold for delivery verification (see docstring).
        record["xfade_applied_sec"] = float(xfade_applied)
    # Post-xfade output clock: each applied transition shrinks the timeline
    # by its duration, so overlay windows authored on the pre-shrink timeline
    # shift left by the transitions folded before them. Zero spans (the
    # common case) shift nothing — byte-identical filter graphs.
    _node_end = {nd.id: nd.start_frame + nd.duration_frames for nd in plan.nodes}
    from vidcraft.render.subtitles import caption_windows, remap_captions

    overlap_frames = {(tr.left_clip_id, tr.right_clip_id): tr.duration_frames
                      for tr in project.transitions}
    applied_folds = [
        (_node_end[left], overlap_frames[left, right])
        for left, right, _ in xfade_spans if left in _node_end
    ]
    captions = remap_captions(project, applied_folds)
    if record is not None:
        record["caption_windows"] = caption_windows(captions)

    def _xshift(frame: int) -> float:
        return _xfade_shift(frame, _node_end, xfade_spans)

    total = project.duration_frames() / fps
    out_dur = max(0.1, total - xfade_applied)  # overlap transitions shrink output
    same_rate = out_fps_num * plan.fps_den == plan.fps_num * out_fps_den
    output_frames = 0
    if same_rate:
        folded_frames = sum(overlap_frames[left, right] for left, right, _ in xfade_spans)
        output_frames = max(1, project.duration_frames() - folded_frames)
        out_dur = output_frames / fps

    if hdr is not None:
        # Stock ffmpeg drops -color_trc/-color_primaries on some builds
        # (verified here), so belt-and-braces: standard tags plus encoder VUI.
        out_opts.update({"color_primaries": hdr["primaries"],
                         "color_trc": hdr["transfer"],
                         "colorspace": hdr["space"]})
        if delivery is not None and not delivery.get("ten_bit"):
            codec = str(delivery.get("codec") or "h264")
            if codec not in ("hevc", "prores"):
                raise err("UNSUPPORTED",
                          "HDR passthrough needs a 10-bit delivery codec "
                          "(hevc or prores); h264/av1 10-bit is not offered here",
                          location={"codec": codec},
                          suggestions=[{"codec": "hevc"}, {"codec": "prores"}])
            # HDR is inherently 10-bit: upgrade a compatible profile honestly
            out_pix_fmt = "yuv422p10le" if codec == "prores" else "yuv420p10le"
        if out_opts.get("vcodec") == "libx264":
            out_opts["x264opts"] = (f"transfer={hdr['transfer']}:"
                                    f"colorprim={hdr['primaries']}:"
                                    f"colormatrix={hdr['space']}")
        elif out_opts.get("vcodec") == "libx265":
            out_opts["x265-params"] = (f"colorprim={hdr['primaries']}:"
                                       f"transfer={hdr['transfer']}:"
                                       f"colormatrix={hdr['space']}")
    out_opts["pix_fmt"] = out_pix_fmt
    sdr_hd = hdr is None and (int(out_h) >= 720 or int(out_w) >= 1280)
    if hdr is None:
        out_opts["color_range"] = "tv"
    if sdr_hd:
        if record is not None:
            # Carry the exact applied color plan to delivery QA so the
            # post-export probe verifies what the renderer actually stamped.
            record["delivery_color"] = {
                "color_range": "tv",
                "color_space": "bt709",
                "color_primaries": "bt709",
                "color_transfer": "bt709",
            }
        # HD SDR delivery uses the standard BT.709 tags so players and
        # downstream validators do not guess the matrix from resolution.
        out_opts.setdefault("colorspace", "bt709")
        out_opts.setdefault("color_primaries", "bt709")
        out_opts.setdefault("color_trc", "bt709")
        # Stock ffmpeg drops -color_primaries/-color_trc VUI on some builds;
        # encoder params carry them into the bitstream too. Tags must be set
        # BEFORE the incremental path so chunk encodes include them.
        for flag in ("x264opts", "x265-params"):
            if flag == "x264opts" and out_opts.get("vcodec") == "libx264":
                existing = str(out_opts.get(flag, "") or "")
                extra = "transfer=bt709:colorprim=bt709:colormatrix=bt709"
                out_opts[flag] = f"{existing}:{extra}" if existing else extra
            elif flag == "x265-params" and out_opts.get("vcodec") == "libx265":
                existing = str(out_opts.get(flag, "") or "")
                extra = "transfer=bt709:colorprim=bt709:colormatrix=bt709"
                out_opts[flag] = f"{existing}:{extra}" if existing else extra

    from vidcraft.render import incremental as _incremental

    if _incremental.try_render_incremental(
        s,
        project=project,
        plan=plan,
        assets=assets,
        meta=meta,
        out=out,
        cache=cache,
        tmp=tmp,
        seg_files=seg_files,
        seg_durs=seg_durs,
        xfade_spans=xfade_spans,
        xfade_applied=xfade_applied,
        captions=captions,
        node_end=_node_end,
        W=W,
        H=H,
        out_w=out_w,
        out_h=out_h,
        out_fps_num=out_fps_num,
        out_fps_den=out_fps_den,
        same_rate=same_rate,
        ten_bit=ten_bit,
        out_pix_fmt=out_pix_fmt,
        out_opts=out_opts,
        audio_opts=audio_opts,
        delivery=delivery,
        include_audio=include_audio,
        output_frames=output_frames,
        out_dur=out_dur,
        incremental=incremental,
        progress=progress,
        cancel=cancel,
        on_proc=on_proc,
        record=record,
    ):
        _report("done", len(segments) + 2, len(segments) + 2)
        return out

    list_file = tmp / "concat.txt"
    list_file.write_text("\n".join(f"file '{p.resolve().as_posix()}'" for p in seg_files),
                         encoding="utf-8")
    v = ffmpeg.input(str(list_file), f="concat", safe=0).video

    v = _apply_overlays_to_stream(
        s,
        v,
        project=project,
        plan=plan,
        assets=assets,
        meta=meta,
        fps=fps,
        plan_fps=plan_fps,
        W=W,
        H=H,
        xfade_spans=xfade_spans,
        node_end=_node_end,
    )

    # T1 text burn via libass (Unicode, any script), layered ABOVE overlays so
    # full-frame VCM/GLB scenes never cover native captions. No-op when no text clips.
    # Bare filename with cwd=tmp: absolute Windows paths break the ass
    # filter's filename:original_size split (drive-letter colon), even escaped.
    # Project fonts (ingested .ttf/.otf with declared families) ride along via
    # fontsdir, same cwd-relative trick.
    ass_path = tmp / "subs.ass"
    fonts_dir = _stage_project_fonts(s, assets, meta, tmp)
    if write_ass(captions, ass_path, fonts=s.caption_fonts) is not None:
        if fonts_dir:
            v = v.filter("ass", "subs.ass", fontsdir=fonts_dir)
        else:
            v = v.filter("ass", "subs.ass")

    v = _apply_adjustments_to_stream(
        v,
        plan=plan,
        fps=fps,
        xfade_spans=xfade_spans,
        node_end=_node_end,
    )

    v = v.filter("tpad", stop=-1, stop_mode="clone", stop_duration=f"{out_dur:.3f}")
    if same_rate:
        # Millisecond mux durations round up for some frame counts. End the
        # picture by integer index before the muxer cutoff can emit another frame.
        v = v.filter("trim", end_frame=output_frames)
    if (out_w, out_h) != (W, H):
        v = v.filter("scale", out_w, out_h, flags="lanczos")
    if not same_rate:
        # rational resample; the timeline itself stays on its timebase
        v = v.filter("fps", fps=f"{out_fps_num}/{out_fps_den}")

    _check()
    _report("assembly", len(segments) + 1, len(segments) + 2)
    mixed = None
    if include_audio:
        mixed = _mix_audio_bed(s, plan, assets, fps, out_dur,
                               duck=getattr(project, "audio_duck", None) or None,
                               loudness=getattr(project, "audio_loudness", None) or None,
                               tmp=tmp, cache=cache,
                               on_proc=on_proc, is_cancelled=cancel,
                               asset_meta=meta, xfade_spans=xfade_spans,
                               audio_xfade_spans=_audio_xfade_spans(
                                   project, xfade_spans))
    graph_kwargs: dict[str, Any] = {"cwd": tmp, "on_proc": on_proc, "is_cancelled": cancel}
    if hdr is None:
        # JPEG/PNG stills can carry a full-range (yuvj420p) signal through the
        # graph; convert to limited-range SDR so the delivered file matches the
        # requested yuv420p profile instead of failing the delivery check after
        # a successful encode. HD outputs explicitly convert to BT.709 so the
        # tag matches the pixel matrix even for BT.601/RGB sources.
        scale_kwargs: dict[str, Any] = {"flags": "lanczos", "out_range": "tv"}
        if sdr_hd:
            scale_kwargs["out_color_matrix"] = "bt709"
        v = v.filter("scale", out_w, out_h, **scale_kwargs)
        v = v.filter("format", out_pix_fmt)
    with _atomic_path(out) as _out_tmp:
        if mixed is not None:
            _run_graph(ffmpeg.output(v, mixed, str(_out_tmp), t=f"{out_dur:.3f}",
                                     **audio_opts, **out_opts), s, **graph_kwargs)
        else:
            _run_graph(ffmpeg.output(v, str(_out_tmp), t=f"{out_dur:.3f}",
                                     **out_opts), s, **graph_kwargs)
    _report("done", len(segments) + 2, len(segments) + 2)
    return out


def _apply_overlays_to_stream(
    s: Settings,
    v: Any,
    *,
    project: Project,
    plan: Any,
    assets: dict[str, Path],
    meta: dict,
    fps: float,
    plan_fps: str,
    W: int,
    H: int,
    xfade_spans: list[tuple[str, str, float]],
    node_end: dict[str, int],
    chunk_start_frame: int = 0,
    chunk_end_frame: int | None = None,
    chunk_dur: float | None = None,
) -> Any:
    """Composite plan overlay nodes onto ``v`` (full timeline or chunk-local)."""
    from vidcraft.render import compiler

    overlap_frames = {(tr.left_clip_id, tr.right_clip_id): tr.duration_frames
                      for tr in project.transitions}
    applied_folds = [
        (node_end[left], overlap_frames[left, right])
        for left, right, _ in xfade_spans if left in node_end
    ]

    def _xshift(frame: int) -> float:
        return _xfade_shift(frame, node_end, xfade_spans)

    ov_inputs = count()

    def _ov_video_input(path: Path, **window: Any) -> Any:
        split = ffmpeg.input(str(path), **window).video.filter_multi_output("split")
        return split.stream(next(ov_inputs))

    chunked = chunk_end_frame is not None
    chunk_t0 = chunk_start_frame / fps

    for ov in compiler.overlay_nodes(plan):
        osrc = assets.get(ov.params["asset_id"])
        if osrc is None or not Path(osrc).exists():
            continue
        info = meta.get(ov.params["asset_id"], {}) or {}
        alpha = bool(info.get("alpha"))
        full_frame_vcm = bool(info.get("vcm"))
        matte_cfg = ov.params.get("matte")
        has_matte = isinstance(matte_cfg, dict) and bool(matte_cfg.get("enabled", True))
        if has_matte and _is_image(osrc):
            alpha = True
        overlay_pix = "rgba" if alpha else "yuv420p"
        clip_start = ov.start_frame
        clip_end = clip_start + ov.duration_frames
        if full_frame_vcm:
            start_frame = clip_start - sum(
                span for boundary, span in applied_folds if boundary <= clip_start)
            end_frame = clip_end - sum(
                span for boundary, span in applied_folds if boundary < clip_end)
            if end_frame <= start_frame:
                raise err(
                    "UNSUPPORTED", "A native transition collapses the VCM overlay window",
                    location={"clip_id": ov.id, "start_frame": clip_start, "end_frame": clip_end},
                    suggestions=[{"hint": "Place the overlay on one side of the transition or extend it"}],
                )
            if chunked:
                assert chunk_end_frame is not None
                c_start = max(chunk_start_frame, start_frame)
                c_end = min(chunk_end_frame, end_frame)
                if c_end <= c_start:
                    continue
                vcm_skip_frames = c_start - start_frame
                vcm_keep_frames = c_end - c_start
                loc_start_frame = c_start - chunk_start_frame
                loc_end_frame = c_end - chunk_start_frame
                start = loc_start_frame / fps
                end = loc_end_frame / fps
                dur = vcm_keep_frames / fps
            else:
                vcm_skip_frames = 0
                vcm_keep_frames = end_frame - start_frame
                loc_start_frame = start_frame
                loc_end_frame = end_frame
                start, end = start_frame / fps, end_frame / fps
                dur = ov.duration_frames / fps
            skip_sec = vcm_skip_frames / fps
        else:
            g_start = clip_start / fps - _xshift(clip_start)
            g_end = clip_end / fps - _xshift(clip_end)
            if chunked:
                assert chunk_end_frame is not None and chunk_dur is not None
                gsf = int(round(g_start * fps))
                gef = int(round(g_end * fps))
                if gef < chunk_start_frame or gsf >= chunk_end_frame:
                    continue
                start = max(0.0, g_start - chunk_t0)
                end = min(chunk_dur, g_end - chunk_t0)
                skip_sec = max(0.0, chunk_t0 - g_start)
                dur = max(0.04, end - start)
            else:
                start, end = g_start, g_end
                skip_sec = 0.0
                dur = ov.duration_frames / fps
            vcm_skip_frames = 0
            vcm_keep_frames = 0
            loc_start_frame = 0
            loc_end_frame = 0

        om = ov.params.get("motion", {}) or {}
        tf = ov.params.get("transform", {}) or {}
        blend = str(tf.get("blend", "normal") or "normal")
        if blend not in ("normal", "screen", "multiply", "add", "darken", "lighten"):
            blend = "normal"
        orn, ord_ = _stamped_src_rate(ov.params, plan.fps_num, plan.fps_den)
        ov_src_in = int(ov.params.get("src_in", 0) or 0)
        ov_seek_base = _seek_sec(ov_src_in, orn, ord_)
        ov_rate = float(ov.params.get("speed", 1.0) or 1.0)
        ov_curve = ov.params.get("speed_curve", []) or []
        _vfr_remap_guard(info, where=f"overlay {ov.id}", src_in=ov_src_in,
                         speed=ov_rate, curve=ov_curve,
                         effects=ov.params.get("effects", []) or [])
        if _is_image(osrc):
            # A still is normally a single frame. Matte alpha merging and any
            # time-varying motion (scale/opacity/brightness keyframes) need a
            # frame stream across the clip window, otherwise frame-evaluated
            # filters (e.g. scale eval=frame) freeze on the first frame.
            needs_stream = has_matte or any(
                isinstance(v, list) and len(v) >= 2 for v in (om or {}).values())
            if needs_stream:
                pip = (_ov_video_input(Path(osrc), loop=1, t=f"{max(0.04, dur):.3f}")
                       .filter("fps", fps=plan_fps).filter("format", overlay_pix))
            else:
                pip = _ov_video_input(Path(osrc))
        elif full_frame_vcm and chunked:
            pip = (
                _ov_video_input(Path(osrc))
                .filter("fps", fps=plan_fps)
                .filter("format", overlay_pix)
            )
            if vcm_skip_frames > 0 or vcm_keep_frames < (end_frame - start_frame):
                pip = (pip.filter("trim", start_frame=vcm_skip_frames,
                                  end_frame=vcm_skip_frames + vcm_keep_frames)
                       .filter("setpts", "PTS-STARTPTS"))
        else:
            curve = ov.params.get("speed_curve", []) or []
            interp = ov.params.get("speed_interp", "linear") or "linear"
            if curve:
                from vidcraft.render import motion as _ramp

                parts, in_off = [], 0.0
                for pc in _ramp.ramp_pieces(curve, interp, ov.duration_frames, fps):
                    ss = float(ov_seek_base) + in_off
                    pop: dict[str, Any] = {"t": f"{pc['read_sec']:.3f}"}
                    if ss > 0:
                        pop["ss"] = f"{ss:.3f}"
                    part = _ov_video_input(Path(osrc), **pop)
                    if pc["rate"] != 1.0:
                        part = part.filter("setpts", f"PTS/{pc['rate']}")
                    parts.append(part.filter("fps", fps=plan_fps)
                                 .filter("format", overlay_pix))
                    in_off += pc["read_sec"]
                pip = ffmpeg.concat(*parts) if len(parts) > 1 else parts[0]
            else:
                rate = ov_rate
                read_len = dur * rate
                oopts: dict[str, Any] = {}
                ss_total = (float(ov_seek_base) if ov_src_in > 0 else 0.0) + skip_sec * rate
                if ss_total > 0:
                    oopts["ss"] = f"{ss_total:.3f}"
                oopts["t"] = f"{read_len:.3f}"
                pip = _ov_video_input(Path(osrc), **oopts)
                if rate != 1.0:
                    pip = pip.filter("setpts", f"PTS/{rate}")
                pip = pip.filter("fps", fps=plan_fps).filter("format", overlay_pix)
        if full_frame_vcm:
            if loc_start_frame > 0:
                pip = pip.filter("setpts", f"PTS+{loc_start_frame}")
        elif start > 0:
            pip = pip.filter("setpts", f"PTS+{start:.6f}/TB")

        dynamic_scale = len((om or {}).get("scale", []) or []) >= 2
        if has_matte and dynamic_scale:
            assert isinstance(matte_cfg, dict)
            # scale2ref freezes its output size from the first reference
            # frame, so merge the matte at native overlay resolution before
            # the frame-varying scale; scaling then carries the merged alpha.
            pip, alpha, overlay_pix = _apply_overlay_matte(
                pip, matte_cfg=matte_cfg, assets=assets, meta=meta, plan=plan,
                plan_fps=plan_fps, fps=fps, dur=dur, skip_sec=skip_sec, start=start,
                loc_start_frame=loc_start_frame,
                full_frame_vcm=full_frame_vcm, alpha=alpha,
                overlay_pix=overlay_pix, video_input=_ov_video_input)

        authored_scale = ("scale" in tf) or bool(om.get("scale"))
        width_base = float(W) if full_frame_vcm else 480.0
        if full_frame_vcm and not authored_scale:
            pw = str(int(W))
        else:
            pw = _overlay_width(om, start, end, fps,
                                float(tf.get("scale", 1.0) or 1.0),
                                base_width=width_base)
        if dynamic_scale:
            # Keyframed overlay scale uses time-dependent width expressions;
            # the scale filter defaults to eval=init, where t/n/pos are invalid
            # (rendering failed with "Expressions with frame variables ... not
            # valid in init eval_mode"). Evaluate per frame instead.
            pip = pip.filter("scale", pw, -1, eval="frame")
        else:
            pip = pip.filter("scale", pw, -1)
        if alpha:
            pip = pip.filter("format", "rgba")
        if str(tf.get("flip", "none")) in ("h", "hv"):
            pip = pip.filter("hflip")
        if str(tf.get("flip", "none")) in ("v", "hv"):
            pip = pip.filter("vflip")
        pip = _apply_video_grade(pip, om, fps, offset_sec=start)
        if has_matte and not dynamic_scale:
            assert isinstance(matte_cfg, dict)
            pip, alpha, overlay_pix = _apply_overlay_matte(
                pip, matte_cfg=matte_cfg, assets=assets, meta=meta, plan=plan,
                plan_fps=plan_fps, fps=fps, dur=dur, skip_sec=skip_sec, start=start,
                loc_start_frame=loc_start_frame,
                full_frame_vcm=full_frame_vcm, alpha=alpha,
                overlay_pix=overlay_pix, video_input=_ov_video_input)
        pip = _apply_overlay_opacity(pip, om, start, end, fps)
        if full_frame_vcm:
            vcm_tf = {"x": 0, "y": 0, **tf}
            ox, oy = _overlay_xy(om, start, end, fps, vcm_tf)
        else:
            ox, oy = _overlay_xy(om, start, end, fps, tf)
        if full_frame_vcm:
            en = f"between(n,{loc_start_frame},{loc_end_frame - 1})"
        else:
            # Frame-accurate half-open window: 3-decimal ``between`` rounding
            # shifted the first/last visible frame (e.g. 0.1667 -> 0.167).
            en = (f"gte(t,{max(0.0, start - 1e-5):.6f})*"
                  f"lt(t,{max(0.0, end - 1e-5):.6f})")
        if blend == "normal":
            if alpha:
                v = ffmpeg.overlay(v, pip, x=ox, y=oy, enable=en, format="auto")
            else:
                v = ffmpeg.overlay(v, pip, x=ox, y=oy, enable=en)
        else:
            full = pip.filter("scale", W, H, force_original_aspect_ratio="increase")
            full = full.filter("crop", W, H, "(in_w-out_w)/2", "(in_h-out_h)/2")
            if alpha or has_matte:
                full_split = full.filter("format", "rgba").filter_multi_output("split")
                full_alpha = full_split.stream(0).filter("alphaextract").filter("format", "gray")
                full_blend = full_split.stream(1).filter("format", "yuv420p")
                v_split = v.filter_multi_output("split")
                v_base = v_split.stream(0)
                v_top = v_split.stream(1).filter("format", "yuv420p")
                blended = ffmpeg.filter([v_top, full_blend], "blend", all_mode=blend, all_opacity=1)
                blended_rgba = ffmpeg.filter(
                    [blended.filter("format", "rgba"), full_alpha], "alphamerge"
                ).filter("format", "rgba")
                v = ffmpeg.overlay(v_base, blended_rgba, x=0, y=0, enable=en, format="auto")
            else:
                full = full.filter("format", overlay_pix)
                v = ffmpeg.filter([v, full], "blend", all_mode=blend,
                                  all_opacity=1, enable=en)
    return v


def _apply_adjustments_to_stream(
    v: Any,
    *,
    plan: Any,
    fps: float,
    xfade_spans: list[tuple[str, str, float]],
    node_end: dict[str, int],
    chunk_start_frame: int = 0,
    chunk_dur: float | None = None,
) -> Any:
    """Apply adjustment layer grades onto ``v`` (full timeline or chunk-local)."""
    from vidcraft.render import compiler

    def _xshift(frame: int) -> float:
        return _xfade_shift(frame, node_end, xfade_spans)

    chunk_t0 = chunk_start_frame / fps
    for gr in compiler.adjustment_nodes(plan):
        gstart = gr.start_frame / fps - _xshift(gr.start_frame)
        gend = (gr.start_frame + gr.duration_frames) / fps - _xshift(
            gr.start_frame + gr.duration_frames)
        if chunk_dur is not None:
            gstart = max(0.0, gstart - chunk_t0)
            gend = min(chunk_dur, gend - chunk_t0)
            if gend <= gstart:
                continue
        gsplit = v.filter_multi_output("split")
        gmain, gsrc = gsplit.stream(0), gsplit.stream(1)
        gpatch = _apply_effects_tone(gsrc, gr.params.get("effects", []) or [])
        v = ffmpeg.overlay(gmain, gpatch,
                           x=0, y=0,
                           enable=f"between(t,{gstart:.3f},{gend:.3f})")
    return v


def _hdr_delivery(plan, meta: dict | None) -> dict | None:
    """Uniform HDR passthrough? Returns color tags or None (SDR).

    Raises loudly on inconsistency (QA preflight blocks first; this is the
    backstop, never a silent SDR crush)."""
    meta = meta or {}
    flagged = [n for n in plan.nodes if n.kind == "video"
               and (n.params.get("transform", {}) or {}).get("hdr") == "passthrough"]
    if not flagged:
        return None
    total = [n for n in plan.nodes if n.kind == "video"]
    if len(flagged) != len(total):
        raise RuntimeError("HDR passthrough needs every video clip flagged (mixed HDR/SDR)")
    tags = set()
    for n in flagged:
        info = meta.get(n.params.get("asset_id", ""), {}) or {}
        tr = str(info.get("color_transfer", "unknown")).lower()
        pr = str(info.get("color_primaries", "unknown")).lower()
        if tr not in ("smpte2084", "arib-std-b67", "smpte2084+") or pr != "bt2020":
            raise RuntimeError(f"HDR passthrough needs HDR-tagged sources ({tr}/{pr})")
        tags.add((tr, pr))
    if len(tags) > 1:
        raise RuntimeError(f"HDR passthrough needs uniform source tags ({sorted(tags)})")
    tr, pr = next(iter(tags))
    if tr == "smpte2084+":
        tr = "smpte2084"
    return {"transfer": tr, "primaries": pr, "space": "bt2020nc"}


def _apply_channel_layout(au: Any, layout: str) -> Any:
    if layout == "mono":
        return au.filter("pan", "mono", c0="0.5*c0+0.5*c1")
    if layout == "swap":
        return au.filter("pan", "stereo", c0="c1", c1="c0")
    if layout == "invert_left":
        return au.filter("pan", "stereo", c0="-c0", c1="c1")
    if layout == "invert_right":
        return au.filter("pan", "stereo", c0="c0", c1="-c1")
    return au  # stereo: passthrough


def _apply_clip_eq(au: Any, eq: dict) -> Any:
    """Per-clip corrective EQ + classic DSP cleanup (v3.4 §11). Zero = bypass."""
    hp = float(eq.get("hp", 0.0) or 0.0)
    if hp > 0:
        au = au.filter("highpass", f=hp)
    if float(eq.get("low", 0.0) or 0.0) != 0.0:
        au = au.filter("lowshelf", f=200, g=float(eq["low"]))
    if float(eq.get("mid", 0.0) or 0.0) != 0.0:
        au = au.filter("equalizer", f=1000, width_type="o", width=1,
                       g=float(eq["mid"]))
    if float(eq.get("high", 0.0) or 0.0) != 0.0:
        au = au.filter("highshelf", f=8000, g=float(eq["high"]))
    if float(eq.get("denoise", 0.0) or 0.0) > 0:
        au = au.filter("afftdn", nr=min(24.0, max(0.0, float(eq["denoise"]) * 24.0)))
    if float(eq.get("comp_ratio", 0.0) or 0.0) > 1.0:
        au = au.filter("acompressor",
                       threshold=float(eq.get("comp_threshold", -20.0)),
                       ratio=float(eq["comp_ratio"]),
                       attack=int(eq.get("comp_attack", 20)),
                       release=int(eq.get("comp_release", 200)))
    lp = float(eq.get("lp", 0.0) or 0.0)
    if lp > 0:
        au = au.filter("lowpass", f=lp)
    return au


_AUDIO_CLEAN_MODELS: dict[str, str] = {"voice": "rnnoise/voice.rnnn"}


def _audio_clean_model_path(model: str) -> Path:
    """Bundled RNNoise model path (typed error when the id/asset is missing)."""
    relative = _AUDIO_CLEAN_MODELS.get(str(model))
    if relative is None:
        raise err("SCHEMA",
                  f"unknown audio_clean model {model!r}; bundled: "
                  + ", ".join(sorted(_AUDIO_CLEAN_MODELS)),
                  location={"model": str(model)},
                  suggestions=[{"hint": "use model='voice'"}])
    from vidcraft.resources import packaged_model

    path = packaged_model(relative)
    if path is None or not path.is_file():
        raise err("NEEDS_EXTRA",
                  "the bundled RNNoise model is missing from this install",
                  location={"model": str(model)},
                  suggestions=[{"action": "reinstall",
                                "hint": "reinstall the wheel; the model ships "
                                        "inside vidcraft/resources/models"}])
    return Path(path)


def _has_audio_filter(s: Settings, name: str) -> bool:
    """True when the pinned ffmpeg build lists ``name`` in -filters."""
    import functools
    import re

    @functools.lru_cache(maxsize=16)
    def _probe(bin_path: str, stamp: float, wanted: str) -> bool:
        import subprocess

        try:
            proc = subprocess.run(
                [bin_path, "-hide_banner", "-filters"],
                capture_output=True, text=True, timeout=30, shell=False)
        except (OSError, subprocess.SubprocessError):
            return False
        if proc.returncode != 0:
            return False
        pattern = re.compile(rf"^\s*[TSC.]{{1,3}}\s+{re.escape(wanted)}\s",
                             re.MULTILINE)
        return bool(pattern.search(proc.stdout or ""))

    try:
        stamp = Path(s.ffmpeg_bin).stat().st_mtime
    except OSError:
        stamp = 0.0
    return _probe(str(s.ffmpeg_bin), stamp, name)


def _valid_clean_wav(path: Path, expected_sec: float) -> bool:
    """Validate a cached GTCRN WAV: real stereo 48 kHz, right length.

    A truncated/partial WAV (or a decodable file of the wrong shape) must be
    a cache miss, never a false hit. ``soundfile`` opens the container and
    reports frames/rate/channels; any doubt means re-render.
    """
    try:
        if not path.is_file() or path.stat().st_size < 1024:
            return False
        import soundfile as sf

        info = sf.info(str(path))
        if int(info.samplerate) != 48000 or int(info.channels) != 2:
            return False
        duration = float(info.frames) / float(info.samplerate)
        if duration <= 0:
            return False
        # A header-valid WAV truncated in the data area still reports its
        # header frame count; require the PCM bytes to actually be present.
        data_bytes = int(info.frames) * int(info.channels) * 2
        if path.stat().st_size < 44 + int(data_bytes * 0.95):
            return False
        if expected_sec > 0:
            tolerance = max(0.05, min(0.2, 0.01 * expected_sec))
            if abs(duration - expected_sec) > tolerance:
                return False
        return True
    except Exception:  # noqa: BLE001 - doubt means re-render
        return False


def _gtcrn_clean_window(s: Settings, asset: Path, src_in_sec: float,
                        duration_sec: float, cfg: dict, *,
                        asset_sha: str = "", where: str = "audio") -> Path:
    """Clean one clip window with GTCRN and cache the 48 kHz stereo result.

    The model runs at 16 kHz mono (resampled by the pinned ffmpeg), then the
    result is written back at 48 kHz stereo so the normal audio chain and
    timeline delay apply unchanged. Cache key pins the model hash, asset
    digest, window, strength and highpass.
    """
    import os
    import subprocess

    import numpy as np

    from vidcraft.render import audio_clean_gtcrn as gt
    from vidcraft.render.cache_keys import hash_key

    if not gt.available():
        raise err("NEEDS_EXTRA",
                  "GTCRN cleanup needs onnxruntime and the bundled model",
                  location={"where": where, "engine": "gtcrn"},
                  suggestions=[{"action": "install",
                                "hint": "uv sync --extra audio-ai"}])
    strength = min(1.0, max(0.05, float(cfg.get("strength", 0.8))))
    highpass = min(300.0, max(0.0, float(cfg.get("highpass_hz", 0.0))))
    digest = asset_sha or ""
    if not digest:
        from vidcraft.storage.store import sha256_file

        digest = sha256_file(asset)
    key = hash_key(
        "audio_clean_gtcrn",
        gt.VERSION,
        gt.model_sha256(),
        digest,
        f"{float(src_in_sec):.6f}",
        f"{float(duration_sec):.6f}",
        f"{strength:.4f}",
        f"{highpass:.2f}",
    )
    cache_dir = Path(s.shared_cache_dir) / "audio_clean"
    cache_dir.mkdir(parents=True, exist_ok=True)
    out = cache_dir / f"{key}.wav"
    # Expected output length is the decoded window clipped to the asset's
    # real duration (a short source legitimately yields a short clean file).
    expected_sec = float(duration_sec)
    try:
        from vidcraft.media import probe as _probe

        asset_dur = float(_probe.probe(s, asset).get("duration", 0) or 0)
        if asset_dur > 0:
            expected_sec = min(expected_sec, max(0.001, asset_dur
                                                 - max(0.0, float(src_in_sec))))
    except Exception:  # noqa: BLE001 - length check stays conservative
        pass
    if _valid_clean_wav(out, expected_sec):
        return out

    decode = subprocess.run(
        [s.ffmpeg_bin, "-v", "error", "-nostdin",
         "-ss", f"{max(0.0, float(src_in_sec)):.6f}",
         "-t", f"{max(0.001, float(duration_sec)):.6f}",
         "-i", str(asset), "-ac", "2", "-ar", str(gt.SAMPLE_RATE),
         "-f", "f32le", "-"],
        capture_output=True, timeout=max(120, int(duration_sec * 10)),
        shell=False)
    if decode.returncode != 0:
        raise err("MEDIA", "could not decode audio for GTCRN cleanup",
                  location={"where": where},
                  suggestions=[{"action": "project_maintain",
                                "hint": "relink the asset"}])
    raw = np.frombuffer(decode.stdout, dtype="<f4").astype(np.float32)
    if raw.size < 2:
        raise err("MEDIA", "GTCRN cleanup got an empty audio window",
                  location={"where": where})
    stereo = raw[: (raw.size // 2) * 2].reshape(-1, 2)
    left, right = stereo[:, 0], stereo[:, 1]
    if np.array_equal(left, right):
        wet = gt.enhance(left)
        wet_l = wet_r = wet
    else:
        wet_l, wet_r = gt.enhance_stereo(left, right)
    n = min(len(left), len(wet_l), len(wet_r))
    dry = stereo[:n]
    wet = np.stack([wet_l[:n], wet_r[:n]], axis=1)
    blended = ((1.0 - strength) * dry + strength * wet).astype(np.float32)
    staged = cache_dir / f".{key}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp.wav"
    af = (f"highpass=f={highpass:.2f}," if highpass > 0 else "")
    encode = subprocess.run(
        [s.ffmpeg_bin, "-v", "error", "-nostdin", "-y",
         "-f", "f32le", "-ar", str(gt.SAMPLE_RATE), "-ac", "2", "-i", "-",
         "-af", af + "aresample=48000", "-ac", "2",
         "-c:a", "pcm_s16le", str(staged)],
        input=blended.tobytes(), capture_output=True,
        timeout=max(120, int(duration_sec * 10)), shell=False)
    if encode.returncode != 0:
        try:
            staged.unlink()
        except OSError:
            pass
        raise err("MEDIA", "could not encode the GTCRN result",
                  location={"where": where})
    os.replace(staged, out)
    return out


def _apply_audio_clean(au: Any, clean: dict | None, s: Settings,
                       *, where: str = "audio") -> Any:
    """Speech cleanup: RNNoise (ARNNDN, local model) or spectral afftdn.

    Empty dict = bypass. ``strength`` blends dry/wet for RNNoise (amix with
    normalize=0) and maps the afftdn reduction (1..30) for spectral; a 0..300
    Hz highpass runs first. RNNoise missing from the ffmpeg build is
    ``UNSUPPORTED`` (never silently skipped); a missing packaged model is
    ``NEEDS_EXTRA``.
    """
    cfg = clean or {}
    engine = str(cfg.get("engine", "") or "")
    if not engine:
        return au
    try:
        strength = float(cfg.get("strength", 0.8))
        highpass = float(cfg.get("highpass_hz", 0.0))
    except (TypeError, ValueError):
        raise err("SCHEMA", "audio_clean strength/highpass must be numbers",
                  location={"where": where}) from None
    strength = min(1.0, max(0.05, strength))
    if highpass > 0:
        au = au.filter("highpass", f=min(300.0, highpass))
    if engine == "spectral":
        # afftdn: nr 1..30 reduction, nf fixed floor, tn tracks the noise.
        return au.filter("afftdn", nr=f"{1.0 + 29.0 * strength:.1f}",
                         nf=-50, tn=1)
    if engine == "gtcrn":
        # The ONNX model already ran on the clip window (see
        # _gtcrn_clean_window); the graph consumes that cleaned WAV.
        return au
    if engine != "rnnoise":
        raise err("SCHEMA", f"unknown audio_clean engine {engine!r}",
                  location={"where": where, "engine": engine})
    model_path = _audio_clean_model_path(str(cfg.get("model", "voice")
                                             or "voice"))
    if not _has_audio_filter(s, "arnndn"):
        raise err("UNSUPPORTED",
                  "this ffmpeg build has no arnndn filter (RNNoise); use "
                  "engine='spectral' or install a build with arnndn",
                  location={"where": where},
                  suggestions=[{"hint": "set engine=spectral"}])
    if strength >= 0.999:
        return au.filter("arnndn", m=str(model_path))
    split = au.filter_multi_output("asplit")
    dry = split.stream(0)
    wet = split.stream(1).filter("arnndn", m=str(model_path))
    return ffmpeg.filter([dry, wet], "amix", inputs=2,
                         weights=f"{1.0 - strength:.4f} {strength:.4f}",
                         normalize=0)


def _apply_audio_space(au: Any, space: dict | None) -> Any:
    """SFX sends: echo (aecho single tap) + reverb/room tail (aecho taps).

    All zeros = bypass. room adds early small-room taps; damping shortens
    every tail decay. Pure aecho — renders identically on every ffmpeg build
    (verified: areverb is absent from stock builds, so it is not used)."""
    sp = space or {}
    echo = float(sp.get("echo", 0.0) or 0.0)
    rev = float(sp.get("reverb", 0.0) or 0.0)
    room = float(sp.get("room", 0.0) or 0.0)
    damp = float(sp.get("damping", 0.0) or 0.0)
    if echo <= 0 and rev <= 0 and room <= 0:
        return au
    if echo > 0:
        dly = max(20.0, min(500.0, float(sp.get("delay_ms", 180.0) or 180.0)))
        au = au.filter("aecho", 0.8, 0.7, dly, echo * 0.5)
    wet = max(rev, room * 0.8)
    if wet > 0:
        d = 1.0 - 0.7 * max(0.0, min(1.0, damp))
        au = au.filter("aecho", 0.8, 0.6, "60|180",
                       f"{wet * 0.30 * d:.3f}|{wet * 0.20 * d * d:.3f}")
        if room > 0:
            au = au.filter("aecho", 0.8, 0.5,
                           f"{30 + room * 90:.0f}|{250 + room * 250:.0f}",
                           f"{room * 0.18 * d:.3f}|{room * 0.12 * d * d:.3f}")
    return au


def _apply_gain_envelope(au: Any, motion: dict, start_frame: int,
                         dur_frames: int, fps: float,
                         base_shift_sec: float = 0.0) -> Any:
    """Per-clip volume envelope from motion.gain keyframes (dB, on top of the
    static gain_db already applied). Absolute-timeline expression evaluated
    per frame; empty envelope = bypass. ``base_shift_sec`` is the post-xfade
    output-clock correction (0 = authored clock, byte-identical)."""
    from vidcraft.render import motion as _motion

    keys = (motion or {}).get("gain", []) if isinstance(motion, dict) else []
    if len(keys) < 1:
        return au
    absolute = [{"t": round(start_frame / fps - base_shift_sec + k["frame"] / fps, 4),
                 "value": float(k["value"]),
                 "interp": k.get("interp", "linear")} for k in keys]
    absolute.sort(key=lambda k: k["t"])
    db_expr = _motion.build_expr(absolute, var="t")
    return au.filter("volume", f"pow(10,({db_expr})/20)", eval="frame")


def _bus_mix(streams: list):
    if not streams:
        return None
    if len(streams) == 1:
        return streams[0]
    return ffmpeg.filter(streams, "amix", inputs=len(streams), normalize=0)


def _audio_xfade_spans(project, xfade_spans):
    """Applied transition spans whose params opt into audio_crossfade."""
    if not xfade_spans:
        return None
    from vidcraft.render.transitions import applied_audio_crossfade_pairs

    opted = applied_audio_crossfade_pairs(project)
    if not opted:
        return None
    out = [span for span in xfade_spans
           if (span[0], span[1]) in opted and span[2] > 0]
    return out or None


def _mix_audio_bed(s: Settings, plan, assets: dict[str, Path],
                   fps: float, out_dur: float, duck: dict | None = None,
                   loudness: dict | None = None, tmp: Path | None = None,
                   cache: Path | None = None, on_proc=None, is_cancelled=None,
                   asset_meta: dict | None = None,
                   xfade_spans: list[tuple[str, str, float]] | None = None,
                   audio_xfade_spans: list[tuple[str, str, float]] | None = None):
    """Mix enabled audio clips: atempo -> EQ -> gain -> per-clip fades ->
    timeline delay -> (optional sidechain duck) -> amix -> limiter ->
    (optional single-pass loudnorm). Returns None when no usable audio
    (caller renders silent). `asset_meta` enables the VFR remap guard;
    omitted (e.g. audio-only export) skips that check. `xfade_spans` is the
    ``_apply_transitions`` span list: a folded video xfade shrinks the output
    clock, so delays (and the gain envelope's absolute base) shift left with
    the picture. None/empty (audio-only export, or no transitions) shifts
    exactly 0 — byte-identical to the authored clock."""
    groups: dict[str, list] = {"voice": [], "music": [], "all": []}
    voice_track = (duck or {}).get("voice_track")
    music_tracks = set((duck or {}).get("music_tracks", []))
    # Post-xfade output clock (same helper as overlay/adjustment windows):
    # authored clip starts after a folded transition sit earlier in the mix.
    _bend = {n.id: n.start_frame + n.duration_frames
             for n in (getattr(plan, "nodes", []) or [])}
    audio_inputs = count()
    # Opt-in source-audio crossfade: complementary fades across the folded
    # video overlap. Only audio nodes tied to a transition side are touched:
    # embedded audio nodes (`<clip_id>~audio` / source_clip_id) and explicit
    # audio clips whose timeline window matches the side exactly. Unrelated
    # narration/other beds keep their authored fades unchanged.
    _audio_fade_in: dict[str, float] = {}
    _audio_fade_out: dict[str, float] = {}
    if audio_xfade_spans:
        _clip_windows = {
            n.id: (n.start_frame, n.duration_frames)
            for n in (getattr(plan, "nodes", []) or [])
            if n.kind in ("video", "gap")
        }
        for _lid, _rid, _dsec in audio_xfade_spans:
            if _dsec <= 0:
                continue
            for side, cid in (("left", _lid), ("right", _rid)):
                cw = _clip_windows.get(cid)
                for a in plan.audio_nodes:
                    ap = a.params or {}
                    embedded = (
                        a.id == f"{cid}~audio"
                        or ap.get("source_clip_id") == cid
                    )
                    links = ap.get("audio_crossfade_links") or []
                    span_linked = any(
                        isinstance(pair, (list, tuple))
                        and len(pair) == 2
                        and str(pair[0]) == _lid and str(pair[1]) == _rid
                        for pair in links
                    )
                    linked = (
                        not ap.get("overlay_audio", False)
                        and bool(ap.get("audio_crossfade_linked", False))
                        and span_linked
                        and cw is not None
                        and (a.start_frame, a.duration_frames) == cw
                    )
                    if not (embedded or linked):
                        continue
                    target = _audio_fade_out if side == "left" else _audio_fade_in
                    target[a.id] = max(float(target.get(a.id, 0.0)), float(_dsec))

    def _ashift(frame: int) -> float:
        return _xfade_shift(frame, _bend, xfade_spans)

    def _audio_input(path: Path, **window: str) -> Any:
        # ffmpeg-python merges identical inputs and infers the asplit output
        # count from its used labels. Each clip/window gets an independent
        # edge before tempo and trim even when its input options match.
        split = ffmpeg.input(str(path), **window).audio.filter_multi_output("asplit")
        return split.stream(next(audio_inputs))

    def _chain(a) -> Any:
        asrc = assets.get(a.params["asset_id"])
        if asrc is None or not Path(asrc).exists():
            return None
        ameta = (asset_meta or {}).get(a.params.get("asset_id", ""), {}) or {}
        curve = a.params.get("speed_curve", []) or []
        interp = a.params.get("speed_interp", "linear") or "linear"
        arate = float(a.params.get("speed", 1.0) or 1.0)
        # The node carries a source rate for direct audio clips. Older
        # unstamped nodes retain the project-rate seek.
        arn, ard = _stamped_src_rate(a.params, plan.fps_num, plan.fps_den)
        a_src_in = int(a.params.get("src_in", 0) or 0)
        a_seek_base = float(_seek_sec(a_src_in, arn, ard))
        _vfr_remap_guard(ameta, where=f"audio {a.id}", src_in=a_src_in,
                         speed=arate, curve=curve,
                         effects=a.params.get("effects", []) or [])
        clean = a.params.get("audio_clean", {}) or {}
        duration_sec = a.duration_frames / fps
        if str(clean.get("engine", "")) == "gtcrn":
            from vidcraft.render import motion as _ramp

            if curve:
                # Clean the whole source span the ramp will read, then run
                # the existing windowed atempo decode over the cleaned file
                # (offsets restart at 0). One model pass, exact ramp timing.
                pieces = _ramp.ramp_pieces(curve, interp,
                                           a.duration_frames, fps)
                span_sec = sum(float(pc["read_sec"]) for pc in pieces)
                cleaned = _gtcrn_clean_window(
                    s, Path(asrc), a_seek_base, span_sec, clean,
                    asset_sha=str(ameta.get("sha256", "") or ""),
                    where=f"audio {a.id}")
                parts, in_off = [], 0.0
                for pc in pieces:
                    gpo: dict[str, Any] = {"t": f"{pc['read_sec']:.3f}"}
                    if in_off > 0:
                        gpo["ss"] = f"{in_off:.3f}"
                    part = _audio_input(cleaned, **gpo)
                    part = _atempo_chain(part, pc["rate"])
                    parts.append(part)
                    in_off += float(pc["read_sec"])
                au = (ffmpeg.concat(*parts, v=0, a=1)
                      if len(parts) > 1 else parts[0])
            else:
                source_sec = duration_sec * max(arate, 1e-6)
                cleaned = _gtcrn_clean_window(
                    s, Path(asrc), a_seek_base, source_sec, clean,
                    asset_sha=str(ameta.get("sha256", "") or ""),
                    where=f"audio {a.id}")
                au = _audio_input(cleaned)
                au = _atempo_chain(au, arate)
            au = au.filter("atrim", start=0,
                           duration=round(duration_sec, 4))
            au = au.filter("asetpts", "PTS-STARTPTS")
        elif curve:
            # Ramp: windowed decode per interval (src_in honored here, unlike
            # the constant path which keeps its legacy full-decode behavior),
            # atempo per piece, concat, then the shared static chain.
            from vidcraft.render import motion as _ramp

            pieces = _ramp.ramp_pieces(curve, interp, a.duration_frames, fps)
            parts, in_off = [], 0.0
            src_base = a_seek_base
            for pc in pieces:
                po: dict[str, Any] = {"t": f"{pc['read_sec']:.3f}"}
                if src_base + in_off > 0:
                    po["ss"] = f"{src_base + in_off:.3f}"
                part = _audio_input(asrc, **po)
                part = _atempo_chain(part, pc["rate"])
                parts.append(part)
                in_off += pc["read_sec"]
            au = ffmpeg.concat(*parts, v=0, a=1) if len(parts) > 1 else parts[0]
        else:
            # Constant rate: the decode is windowed to the clip (src_in honored,
            # timeline duration enforced). Previously the full source played
            # from the clip start and leaked past the clip end — fixed here.
            rate = arate
            au = _audio_input(asrc)
            au = _atempo_chain(au, rate)
            start = a_seek_base / max(rate, 1e-6)
            au = au.filter("atrim", start=round(start, 4),
                           duration=round(a.duration_frames / fps, 4))
            au = au.filter("asetpts", "PTS-STARTPTS")
        au = _apply_channel_layout(au, a.params.get("layout", "stereo") or "stereo")
        # Speech cleanup runs before corrective EQ: denoise the raw take,
        # then shape it. Empty config is a byte-identical bypass.
        au = _apply_audio_clean(au, a.params.get("audio_clean", {}) or {}, s,
                                where=f"audio {a.id}")
        au = _apply_clip_eq(au, a.params.get("eq", {}) or {})
        au = _apply_audio_space(au, a.params.get("audio_space", {}) or {})
        au = au.filter("volume", db_to_gain(a.params.get("gain_db", 0.0)))
        au = _apply_gain_envelope(au, a.params.get("motion", {}) or {},
                                 a.start_frame, a.duration_frames, fps,
                                 base_shift_sec=_ashift(a.start_frame))
        fi = int(a.params.get("fade_in_frames", 0) or 0) / fps
        fo = int(a.params.get("fade_out_frames", 0) or 0) / fps
        fi_fmt, fo_fmt = f"{fi:.3f}", f"{fo:.3f}"
        fo_start_fmt: str | None = None
        # Combine with crossfade fades by max (never stacking two fades on
        # the same edge): an explicit fade >= the overlap is preserved as-is.
        cxf_in = _audio_fade_in.get(a.id)
        if cxf_in is not None and cxf_in > fi:
            fi = cxf_in
            fi_fmt = f"{fi:.6f}"
        cxf_out = _audio_fade_out.get(a.id)
        if cxf_out is not None and cxf_out > fo:
            fo = cxf_out
            fo_fmt = f"{fo:.6f}"
            fo_start_fmt = f"{max(0.0, a.duration_frames / fps - fo):.6f}"
        if fi > 0:
            au = au.filter("afade", t="in", st=0, d=fi_fmt)
        if fo > 0:
            # Clip-local fade-out (pre-delay stream): unaffected by the
            # output-clock shrink, no shift needed.
            start = max(0.0, a.duration_frames / fps - fo)
            if fo_start_fmt is None:
                fo_start_fmt = f"{start:.3f}"
            au = au.filter("afade", t="out", st=fo_start_fmt, d=fo_fmt)
        # Timeline delay on the post-shrink clock: content after a folded
        # xfade sits earlier in the output (same _xshift as overlays).
        delay = int(max(0.0, a.start_frame / fps - _ashift(a.start_frame)) * 1000)
        return au.filter("adelay", f"{delay}|{delay}")

    for a in plan.audio_nodes:
        built = _chain(a)
        if built is None:
            continue
        tid = a.params.get("track_id", "")
        if duck and tid == voice_track:
            groups["voice"].append(built)
        elif duck and (tid in music_tracks or not music_tracks):
            groups["music"].append(built)
        elif duck:
            groups["music"].append(built)  # unlisted tracks ride the music bus
        else:
            groups["all"].append(built)
    if duck:
        vbus = _bus_mix(groups["voice"])
        mbus = _bus_mix(groups["music"])
        if vbus is None or mbus is None:
            return None  # qa warns DUCK_NO_VOICE; render stays silent-safe
        thr = 10.0 ** (float(duck.get("threshold_db", -20.0)) / 20.0)
        v_parts = vbus.filter_multi_output("asplit")
        v_main, v_key = v_parts.stream(0), v_parts.stream(1)
        ducked = ffmpeg.filter(
            [mbus, v_key], "sidechaincompress",
            threshold=round(thr, 4), ratio=float(duck.get("ratio", 8.0)),
            attack=int(duck.get("attack_ms", 20)),
            release=int(duck.get("release_ms", 400)))
        mixed = ffmpeg.filter([v_main, ducked], "amix", inputs=2, normalize=0)
    else:
        mixed = _bus_mix(groups["all"])
        if mixed is None:
            return None
    mixed = mixed.filter("alimiter", limit=0.9)
    if loudness:
        # tmp/cache are always set on loudness paths (callers pass the render
        # dirs); the casts only guide the type checker (runtime no-ops).
        mixed = _apply_loudness(s, plan, assets, fps, mixed, loudness, duck,
                                cast(Path, tmp), cast(Path, cache),
                                on_proc=on_proc, is_cancelled=is_cancelled,
                                audio_xfade_spans=audio_xfade_spans,
                                xfade_spans=xfade_spans)
    # Deterministic bed length: pad silence to the joint output duration.
    # Without this, a bed shorter than the picture relies on muxer padding,
    # which differs across ffmpeg builds (Linux pads, some Windows builds
    # stop the audio stream early, yielding a short decode). Explicit apad +
    # atrim makes the audio stream exactly out_dur everywhere.
    try:
        _dur = float(out_dur)
    except (TypeError, ValueError):
        _dur = 0.0
    if _dur > 0:
        mixed = mixed.filter("apad").filter("atrim", duration=f"{_dur:.3f}")
        mixed = mixed.filter("asetpts", "PTS-STARTPTS")
    return mixed


def _audio_key(plan, duck: dict | None, loudness: dict,
               audio_xfade_spans=None, xfade_spans=None) -> str:
    import json as _json

    nodes = [
        {"params": n.params, "start_frame": int(n.start_frame),
         "duration_frames": int(n.duration_frames)}
        for n in plan.audio_nodes
    ]
    return _json.dumps({"audio": nodes,
                        "duck": duck or {}, "loud": loudness,
                        "xfade_spans": [list(s) for s in (xfade_spans or [])],
                        "audio_xfade_spans": list(audio_xfade_spans or [])},
                       sort_keys=True, ensure_ascii=False, default=str)


def _apply_loudness(s: Settings, plan, assets: dict[str, Path], fps: float,
                    mixed: Any, loudness: dict, duck: dict | None, tmp: Path,
                    cache: Path, on_proc=None, is_cancelled=None,
                    audio_xfade_spans=None, xfade_spans=None) -> Any:
    """Master loudness target. Single-pass by default (documented
    approximation); two_pass measures the rendered bed first, then applies
    linear gain. Exact within meter tolerance at the cost of one extra pass.
    """
    target = float(loudness.get("target_lufs", -14.0))
    peak = float(loudness.get("true_peak", -1.5))
    if loudness.get("mode", "single") != "two_pass":
        return mixed.filter("loudnorm", I=target, TP=peak, LRA=11)
    import hashlib as _hl

    key = _hl.sha1(_audio_key(plan, duck, loudness,
                              audio_xfade_spans, xfade_spans).encode()).hexdigest()[:16]
    bed = cache / f"bed_{key}.wav"
    if not _seg_usable(s, bed):
        with _atomic_path(bed) as _bed_tmp:
            _run_graph(ffmpeg.output(mixed, str(_bed_tmp), ar=48000, acodec="pcm_s16le"),
                        s, cwd=tmp, on_proc=on_proc, is_cancelled=is_cancelled)
    from vidcraft.render import scan as _scan

    measured = _scan.scan_loudness(s, bed)
    if measured.get("integrated_lufs") is None:
        # measurement failed: honest single-pass fallback (qa already warns)
        return mixed.filter("loudnorm", I=target, TP=peak, LRA=11)
    return mixed.filter(
        "loudnorm", I=target, TP=peak, LRA=11, linear=True,
        measured_I=measured["integrated_lufs"],
        measured_TP=measured["true_peak_dbtp"],
        measured_LRA=measured["lra"])


def db_to_gain(db: float) -> float:
    return 10.0 ** (db / 20.0)


_FFMPEG_MAJOR_CACHE: dict[str, int] = {}


def _ffmpeg_major(s: Settings) -> int:
    """Major version of the pinned ffmpeg binary (0 = unknown).

    Unknown means legacy behavior (no workarounds). Cached per binary path.
    """
    key = str(s.ffmpeg_bin)
    if key not in _FFMPEG_MAJOR_CACHE:
        major = 0
        try:
            import re as _re
            import subprocess as _sp

            r = _sp.run([s.ffmpeg_bin, "-version"], capture_output=True,
                        text=True, timeout=15, shell=False)
            m = _re.search(r"ffmpeg version (?:n?)(\d+)", r.stdout or "")
            if m:
                major = int(m.group(1))
        except Exception:  # noqa: BLE001 — unknown version = legacy path
            major = 0
        _FFMPEG_MAJOR_CACHE[key] = major
    return _FFMPEG_MAJOR_CACHE[key]


def _aac_coder_args(ffmpeg_major: int) -> list[str]:
    """FFmpeg 9.x native-AAC coder override for raw argv callers.

    FFmpeg 9.1 changed the native AAC default coder from ``twoloop`` to the
    new ``nmr`` coder, which can spin forever on near-silent onsets (upstream
    #25580, fixed after 9.1). ``twoloop`` is the pre-9.1 default and encodes
    the same content reliably. Older/future majors keep their defaults.
    """
    return ["-aac_coder", "twoloop"] if ffmpeg_major == 9 else []


def _aac_audio_opts(audio_opts: dict[str, Any], ffmpeg_major: int) -> dict[str, Any]:
    """Apply the FFmpeg 9.x AAC coder workaround to ffmpeg-python options."""
    opts = dict(audio_opts)
    if str(opts.get("acodec", "aac")) == "aac" and ffmpeg_major == 9:
        opts.setdefault("aac_coder", "twoloop")
    return opts


def _canonical(obj: Any) -> str:
    """Stable string for cache keys (dicts are not sortable)."""
    import json

    return json.dumps(obj, sort_keys=True, ensure_ascii=True, default=str)


def _atempo_chain(v: Any, rate: float) -> Any:
    """Pitch-safe tempo for 0.25..4 (atempo accepts 0.5..100 per stage)."""
    r = rate
    stages = []
    while r < 0.5:
        stages.append(0.5)
        r /= 0.5
    stages.append(r)
    for s in stages:
        v = v.filter("atempo", round(s, 4))
    return v


def _apply_transitions(s: Settings, cache: Path, plan_fps: str,
                       files: list[Path], durs: list[float], kinds: list[str],
                       transitions: list, fps: float, pix_fmt: str = "yuv420p",
                       on_proc=None, is_cancelled=None):
    """Fold adjacent xfade/dip transitions into the segment list.

    Overlap model: out = A[0:da-d] + xfade(A_tail, B_head) + B[d:].
    Output shrinks by d per applied transition. Non-adjacent pairs (gap in
    between), insufficient handles, or unknown kinds keep a hard cut
    (qa.preflight warns). Returns (files, durs, applied_seconds, spans)
    where spans is [(left_id, right_id, d_sec)] per APPLIED transition —
    the overlay clock uses it to place windows on the post-shrink timeline.

    The xfade key is content-addressed: segment file NAMES (already
    content hashes) + exact transition frame counts + kind. No absolute
    paths (cache-dir moves keep keys) and no ``:.3f`` rounding (frame-exact).
    """
    items: list[dict[str, Any]] = [{"kind": k, "file": f, "dur": d}
                                     for f, d, k in zip(files, durs, kinds)]
    applied = 0.0
    spans: list[tuple[str, str, float]] = []
    clip_pos = {k[5:]: idx for idx, k in enumerate(kinds) if k.startswith("clip:")}
    orig_dur = {k[5:]: d for d, k in zip(durs, kinds) if k.startswith("clip:")}
    used_head: dict[str, float] = {}
    used_tail: dict[str, float] = {}

    def find_clip(cid: str) -> int:
        # A folded item keeps the ORIGINAL rightmost clip id, so a transition
        # that starts on the merged item (B>C after A>B) still finds its left
        # side. The old clip:-only match silently dropped every chained
        # transition to a hard cut.
        for i, it in enumerate(items):
            if it["kind"] == f"clip:{cid}":
                return i
            if it.get("right_id") == cid:
                return i
        return -1

    ordered = sorted(
        enumerate(transitions),
        key=lambda pair: (clip_pos.get(getattr(pair[1], "left_clip_id", ""), len(kinds)), pair[0]),
    )
    for _, tr in ordered:
        if getattr(tr, "id", "") not in NATIVE_XFADE:
            continue
        d = int(getattr(tr, "duration_frames", 0)) / fps
        if d <= 0:
            continue
        if tr.left_clip_id in used_tail or tr.right_clip_id in used_head:
            raise err(
                "UNSUPPORTED",
                f"duplicate or conflicting transition on {tr.left_clip_id}->{tr.right_clip_id}",
                location={"left_clip_id": tr.left_clip_id, "right_clip_id": tr.right_clip_id},
            )
        li = find_clip(tr.left_clip_id)
        ri = find_clip(tr.right_clip_id)
        if li < 0 or ri != li + 1:
            continue  # gap between sides, or already merged
        A, B = items[li], items[ri]
        da, db = A["dur"], B["dur"]
        if (tr.left_clip_id in used_head
                and used_head[tr.left_clip_id] + d > orig_dur.get(tr.left_clip_id, da) + 1e-6):
            raise err(
                "UNSUPPORTED",
                f"overlapping sequential transitions exceed shared clip {tr.left_clip_id!r} duration",
                location={"left_clip_id": tr.left_clip_id, "right_clip_id": tr.right_clip_id},
            )
        if (tr.right_clip_id in used_tail
                and used_tail[tr.right_clip_id] + d > orig_dur.get(tr.right_clip_id, db) + 1e-6):
            raise err(
                "UNSUPPORTED",
                f"overlapping sequential transitions exceed shared clip {tr.right_clip_id!r} duration",
                location={"left_clip_id": tr.left_clip_id, "right_clip_id": tr.right_clip_id},
            )
        if da <= d or db <= d:
            continue  # insufficient handles -> hard cut, qa warns
        key = _seg_hash(
            f"xfade|{Path(A['file']).name}|{Path(B['file']).name}|"
            f"{int(tr.duration_frames)}|{tr.id}|{pix_fmt}|off0",
            0, tr.duration_frames, 0, 0, 0, 1)
        X = cache / f"x_{key}.mp4"
        if not _seg_usable(s, X, expect_duration=da + db - d):
            a_full = ffmpeg.input(str(A["file"])).video
            b_full = ffmpeg.input(str(B["file"])).video
            # trim resets timestamps but not the frame rate; xfade demands CFR
            ahead = (a_full.filter("trim", 0, da - d).filter("setpts", "PTS-STARTPTS")
                     .filter("fps", fps=plan_fps))
            ta = (a_full.filter("trim", da - d, da).filter("setpts", "PTS-STARTPTS")
                  .filter("fps", fps=plan_fps))
            tb = (b_full.filter("trim", 0, d).filter("setpts", "PTS-STARTPTS")
                  .filter("fps", fps=plan_fps))
            brest = (b_full.filter("trim", d, db).filter("setpts", "PTS-STARTPTS")
                     .filter("fps", fps=plan_fps))
            kind = NATIVE_XFADE[tr.id]
            # ta/tb are already the trimmed overlap windows (each exactly d
            # long), so the xfade clock starts at 0: the old full-length
            # da-d offset sat past ta's end and rendered still sides as
            # pure A through the overlap interior (endpoints agreed).
            x = ffmpeg.filter([ta, tb], "xfade", transition=kind,
                              duration=f"{d:.3f}", offset="0")
            v = ffmpeg.concat(ahead, x, brest)
            with _atomic_path(X) as _x_tmp:
                _run_graph(ffmpeg.output(v, str(_x_tmp), vcodec="libx264",
                                         pix_fmt=pix_fmt), s,
                           on_proc=on_proc, is_cancelled=is_cancelled)
        items[li:ri + 1] = [{
            "kind": f"xfade:{tr.left_clip_id}>{tr.right_clip_id}",
            "file": X, "dur": da + db - d,
            # Original boundary ids survive the fold: the next transition in
            # a chain must find this item as its left side.
            "left_id": A.get("left_id", tr.left_clip_id),
            "right_id": tr.right_clip_id,
        }]
        applied += d
        used_tail[tr.left_clip_id] = used_tail.get(tr.left_clip_id, 0.0) + d
        used_head[tr.right_clip_id] = used_head.get(tr.right_clip_id, 0.0) + d
        spans.append((tr.left_clip_id, tr.right_clip_id, d))
    return [it["file"] for it in items], [it["dur"] for it in items], applied, spans


def storyboard(s: Settings, video: Path, out: Path, n: int = 6) -> Path:
    """Contact sheet via OpenCV sampling (no per-thumb ffmpeg processes)."""
    import cv2

    from vidcraft.render import frames as _frames

    dur = _frames.duration_sec(video)
    n = min(max(n, 1), 12)
    times = [(dur * (i + 0.5) / n) if dur > 0 else 0.0 for i in range(n)]
    grabbed = _frames.grab_frames(video, times)
    if not grabbed:
        raise RuntimeError(f"could not sample frames from {video}")
    out.parent.mkdir(parents=True, exist_ok=True)
    for i, frame in enumerate(grabbed):
        cv2.imwrite(str(out.parent / f"sb_{i:02d}.jpg"),
                    frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
    cv2.imwrite(str(out), _frames.contact_sheet(grabbed))
    return out


def compose_slot(s: Settings, base: Path, slot_source: Path, matte: Path,
                 out: Path, *, x: int, y: int, width: int, height: int,
                 fit: str = "cover", duration_sec: float | None = None,
                 timeout: int = 600) -> Path:
    """Composite one image/video into a VideoSlot rectangle on a base media file.

    H2 groundwork (master plan v3.6 §26, §39): the precomputed Pillow matte is
    an 8-bit grayscale PNG exactly ``width x height``; ``x``/``y`` place it on
    the base. The base is never rescaled. One fixed, allow-listed filter graph:

        [0:v]setsar=1[base]
        [1:v]scale/crop(+setsar=1)[slot]
        [2:v]format=gray,scale=W:H[matte]
        [slot][matte]alphamerge[slotA]
        [base][slotA]overlay=x:X:y:Y:format=auto:shortest=1[outv]

    Images are looped; videos play as-is. Image outputs grab one frame, video
    outputs encode libx264/yuv420p + optional base audio. No shell, one argv
    list, no caller-supplied filter strings.
    """
    import math

    from PIL import Image

    for name, value, minimum in (("x", x, 0), ("y", y, 0),
                                 ("width", width, 1), ("height", height, 1)):
        if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
            raise ValueError(
                f"{name} must be an integer >= {minimum}, got {value!r}")
    if fit not in ("cover", "contain"):
        raise ValueError(f"fit must be 'cover' or 'contain', got {fit!r}")
    if duration_sec is not None:
        if (not isinstance(duration_sec, (int, float))
                or isinstance(duration_sec, bool)
                or not math.isfinite(float(duration_sec))
                or float(duration_sec) <= 0):
            raise ValueError(
                f"duration_sec must be a positive finite number, got {duration_sec!r}")

    try:
        with Image.open(matte) as matte_img:
            matte_size, matte_mode = matte_img.size, matte_img.mode
    except Exception as exc:  # noqa: BLE001 — surface a clear, local error
        raise RuntimeError(f"cannot read VideoSlot matte {matte}: {exc}") from exc
    if matte_size != (width, height):
        raise RuntimeError(
            f"VideoSlot matte must be {width}x{height}, got "
            f"{matte_size[0]}x{matte_size[1]} ({matte})")
    if matte_mode != "L":
        raise RuntimeError(
            f"VideoSlot matte must be 8-bit grayscale (mode L), got {matte_mode!r} "
            f"({matte})")

    if fit == "cover":
        slot_chain = (f"scale={width}:{height}:force_original_aspect_ratio=increase,"
                      f"crop={width}:{height}")
    else:
        slot_chain = (f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                      f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black@0")
    graph = ";".join([
        "[0:v]setsar=1[base]",
        f"[1:v]{slot_chain},setsar=1[slot]",
        f"[2:v]format=gray,scale={width}:{height}[matte]",
        "[slot][matte]alphamerge[slotA]",
        f"[base][slotA]overlay=x={x}:y={y}:format=auto:shortest=1[outv]",
    ])

    cmd = [s.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error"]
    if _is_image(base):
        cmd += ["-loop", "1"]
    cmd += ["-i", str(base)]
    if _is_image(slot_source):
        cmd += ["-loop", "1"]
    cmd += ["-i", str(slot_source), "-i", str(matte)]
    cmd += ["-filter_complex", graph, "-map", "[outv]"]

    if out.suffix.lower() in _IMAGE_EXTS:
        cmd += ["-frames:v", "1"]
    else:
        cmd += ["-map", "0:a?", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-c:a", "aac", *_aac_coder_args(_ffmpeg_major(s)), "-shortest"]
        if duration_sec is not None:
            cmd += ["-t", f"{float(duration_sec):.3f}"]
    cmd += [str(out)]

    out.parent.mkdir(parents=True, exist_ok=True)
    _run(cmd, timeout=timeout)
    return out

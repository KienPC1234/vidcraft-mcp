"""Incremental production rendering (W13-03).

Partitions post-xfade output timelines into content-addressed chunks
compatible with ``ffmpeg_backend.render_project``, caches each encoded chunk and
the mixed audio bed atomically with SHA-256 + ffprobe validation, enforces a
bounded disk quota, and falls back explicitly when unsafe.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import ffmpeg

from vidcraft.domain.errors import DomainError, err
from vidcraft.domain.models import Project
from vidcraft.render import compiler
from vidcraft.render.cache_keys import (
    AUDIO_BED_VERSION,
    INCREMENTAL_CHUNK_VERSION,
    audio_bed_key,
    incremental_chunk_key,
)
from vidcraft.render.subtitle_ass import write_ass
from vidcraft.settings import Settings
from vidcraft.storage.jobs import Cancelled

MIN_CHUNK_FRAMES = 12
DEFAULT_CHUNK_CACHE_MAX_MB = 2048


def is_incremental_enabled(explicit: bool | None) -> bool:
    """Resolve incremental rendering toggle (explicit arg > env > default True)."""
    if explicit is not None:
        return bool(explicit)
    raw = os.environ.get("VIDCRAFT_INCREMENTAL_RENDER", "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def chunk_cache_max_bytes() -> int:
    """Return configured chunk cache disk quota in bytes (default 2048 MiB)."""
    raw = os.environ.get("VIDCRAFT_CHUNK_CACHE_MAX_MB", str(DEFAULT_CHUNK_CACHE_MAX_MB)).strip()
    try:
        mb = int(raw)
    except ValueError:
        mb = DEFAULT_CHUNK_CACHE_MAX_MB
    return max(1, mb) * 1024 * 1024


@dataclass
class ChunkSpan:
    start_frame: int
    end_frame: int
    key: str = ""
    cache_path: Path | None = None
    reused: bool = False

    @property
    def duration_frames(self) -> int:
        return self.end_frame - self.start_frame


def sha256_file_cached(path: Path, cache: dict[str, str]) -> str:
    """Return SHA-256 hex digest of ``path`` using an in-run lookup map."""
    key = str(path)
    existing = cache.get(key)
    if existing is not None:
        return existing
    h = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            buf = handle.read(1024 * 1024)
            if not buf:
                break
            h.update(buf)
    digest = h.hexdigest()
    cache[key] = digest
    return digest


def _coalesce_unsplit_spans(
    intervals: list[list[int]],
    unsplit_spans: list[tuple[int, int]],
    total_frames: int,
) -> list[list[int]]:
    """Merge any chunk boundaries strictly inside a ``must_not_split`` span."""
    merged = [list(iv) for iv in intervals]
    for raw_s, raw_e in unsplit_spans:
        s = max(0, int(raw_s))
        e = min(total_frames, int(raw_e))
        if e <= s:
            continue
        out: list[list[int]] = []
        i = 0
        while i < len(merged):
            a, b = merged[i]
            # Does this interval overlap (s, e) AND cross an interior boundary?
            if a < e and b > s and not (a <= s and b >= e):
                grp_a = a
                grp_b = b
                j = i + 1
                while j < len(merged) and merged[j][0] < e and grp_b < e:
                    grp_b = merged[j][1]
                    j += 1
                out.append([grp_a, grp_b])
                i = j
            else:
                out.append([a, b])
                i += 1
        merged = out
    return merged


def partition_render_chunks(
    *,
    output_frames: int,
    seg_frames: list[int],
    overlay_spans: list[tuple[int, int, bool]],
    caption_spans: list[tuple[int, int, bool]],
    adjustment_spans: list[tuple[int, int, bool]],
    min_chunk_frames: int = MIN_CHUNK_FRAMES,
) -> list[ChunkSpan]:
    """Partition ``[0, output_frames)`` into safe, content-aligned chunks."""
    if output_frames <= 0:
        return []
    boundaries: set[int] = {0, output_frames}
    acc = 0
    for count in seg_frames:
        acc += int(count)
        if 0 < acc < output_frames:
            boundaries.add(acc)
    for s, e, _ in overlay_spans:
        if 0 < s < output_frames:
            boundaries.add(int(s))
        if 0 < e < output_frames:
            boundaries.add(int(e))
    for s, e, _ in caption_spans:
        if 0 < s < output_frames:
            boundaries.add(int(s))
        if 0 < e < output_frames:
            boundaries.add(int(e))
    for s, e, _ in adjustment_spans:
        if 0 < s < output_frames:
            boundaries.add(int(s))
        if 0 < e < output_frames:
            boundaries.add(int(e))

    pts = sorted(boundaries)
    intervals = [[pts[i], pts[i + 1]] for i in range(len(pts) - 1)]

    unsplit = [
        (s, e)
        for s, e, must_hold in (*overlay_spans, *caption_spans, *adjustment_spans)
        if must_hold
    ]
    if unsplit:
        intervals = _coalesce_unsplit_spans(intervals, unsplit, output_frames)

    # Coalesce tiny chunks (< min_chunk_frames) with the shorter adjacent neighbor.
    while len(intervals) > 1:
        small_idx = next(
            (idx for idx, (a, b) in enumerate(intervals) if (b - a) < min_chunk_frames),
            -1,
        )
        if small_idx < 0:
            break
        if small_idx == 0:
            intervals[0][1] = intervals[1][1]
            del intervals[1]
        elif small_idx == len(intervals) - 1:
            intervals[-2][1] = intervals[-1][1]
            del intervals[-1]
        else:
            prev_len = intervals[small_idx - 1][1] - intervals[small_idx - 1][0]
            next_len = intervals[small_idx + 1][1] - intervals[small_idx + 1][0]
            if prev_len <= next_len:
                intervals[small_idx - 1][1] = intervals[small_idx][1]
                del intervals[small_idx]
            else:
                intervals[small_idx][1] = intervals[small_idx + 1][1]
                del intervals[small_idx + 1]

    return [ChunkSpan(start_frame=a, end_frame=b) for a, b in intervals if b > a]


def _lock_path(artifact: Path) -> Path:
    return artifact.with_name(artifact.name + ".use.lock")


_LEASE_RETRY_TIMEOUT_S = 2.0
_LEASE_RETRY_INTERVAL_S = 0.02


def _flock_backend() -> Any | None:
    """Return the POSIX ``fcntl`` module, or None when leases are unsupported."""
    if os.name != "posix":
        return None
    try:
        import fcntl
    except ImportError:  # pragma: no cover - POSIX without fcntl
        return None
    return fcntl


def _lease_conflict_error(reason: str) -> DomainError:
    return err(
        "CONFLICT",
        "Chunk cache lease is unavailable; another render may be purging the same artifact",
        location={"resource": "chunk_cache_lease"},
        details={"reason": reason},
        suggestions=[{"action": "retry_render"}],
    )


def _try_flock(path: Path, *, shared: bool, timeout_s: float = 0.0) -> Any | None:
    """Acquire a POSIX advisory lock, or return ``None`` on unsupported hosts.

    ``None`` means the host has no POSIX ``flock`` support (non-POSIX platforms
    or missing ``fcntl``); callers treat that as an explicit no-op lease. On
    POSIX, open/lock failures and shared-lock contention that outlasts
    ``timeout_s`` raise a typed ``CONFLICT`` instead of silently proceeding
    unleased.
    """
    fcntl = _flock_backend()
    if fcntl is None:
        return None
    try:
        handle = open(path, "a+b")
    except OSError as exc:
        raise _lease_conflict_error("open_failed") from exc
    mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
    deadline = time.monotonic() + max(0.0, timeout_s)
    while True:
        try:
            fcntl.flock(handle, mode | fcntl.LOCK_NB)
            return handle
        except OSError as exc:
            contended = exc.errno in (
                errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES,
            )
            if shared and contended and time.monotonic() < deadline:
                time.sleep(_LEASE_RETRY_INTERVAL_S)
                continue
            handle.close()
            reason = "contention" if contended else "lock_failed"
            raise _lease_conflict_error(reason) from exc


def _release_flock(handle: Any | None) -> None:
    if handle is None:
        return
    try:
        import fcntl

        fcntl.flock(handle, fcntl.LOCK_UN)
    except (OSError, ImportError):
        pass
    try:
        handle.close()
    except OSError:
        pass


class _ChunkLeases:
    """Shared leases held by a running incremental job.

    Quota eviction and corrupt-artifact purges only delete artifacts whose
    ``.use.lock`` can be taken exclusively, so one concurrent render can never
    remove a chunk another job has verified and is about to concatenate.

    Leases are tracked by lock path in a dict and never store failed ``None``
    entries. On non-POSIX hosts shared leases are an explicit no-op (the
    eviction guard is best-effort only there); on POSIX an unavailable shared
    lease raises ``CONFLICT`` instead of proceeding unguarded.
    """

    def __init__(self, *, acquire_timeout_s: float = _LEASE_RETRY_TIMEOUT_S) -> None:
        self._handles: dict[str, Any] = {}
        self._acquire_timeout_s = acquire_timeout_s

    def acquire(self, artifact: Path) -> None:
        key = str(_lock_path(artifact))
        if key in self._handles:
            return
        handle = _try_flock(
            _lock_path(artifact),
            shared=True,
            timeout_s=self._acquire_timeout_s,
        )
        if handle is None:
            # Explicit no-op on platforms without POSIX advisory leases.
            return
        self._handles[key] = handle

    def release_artifact(self, artifact: Path) -> None:
        handle = self._handles.pop(str(_lock_path(artifact)), None)
        if handle is not None:
            _release_flock(handle)

    def release(self) -> None:
        for handle in list(self._handles.values()):
            _release_flock(handle)
        self._handles.clear()


def _purge_artifact(path: Path, meta_path: Path) -> bool:
    """Delete a cached artifact only while holding its exclusive lease.

    On POSIX the exclusive lock is non-blocking and held across the unlink, so
    a concurrent job cannot acquire a shared lease between the check and the
    deletion; an active shared lease makes this return False. Platforms
    without shared advisory locks keep the previous unguarded behaviour.
    Returns True when the files were removed.
    """
    handle: Any | None = None
    if _flock_backend() is not None:
        try:
            handle = _try_flock(_lock_path(path), shared=False)
        except DomainError:
            return False
        if handle is None:
            return False
    try:
        removed = False
        try:
            if path.exists():
                path.unlink(missing_ok=True)
                removed = True
        except OSError:
            pass
        try:
            if meta_path.exists():
                meta_path.unlink(missing_ok=True)
                removed = True
        except OSError:
            pass
        return removed
    finally:
        _release_flock(handle)


def verify_cached_artifact(
    s: Settings,
    path: Path,
    meta_path: Path,
    *,
    expected_key: str,
    expected_version: str,
    fps: float,
    expect_frames: int | None = None,
    expect_width: int | None = None,
    expect_height: int | None = None,
    expect_duration: float | None = None,
    purge_on_miss: bool = True,
) -> bool:
    """Verify artifact metadata, SHA-256 digest, and ffprobe structure before reuse."""
    def _drop() -> None:
        if purge_on_miss:
            _purge_artifact(path, meta_path)

    try:
        if not path.is_file() or not meta_path.is_file():
            _drop()
            return False
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if meta.get("key") != expected_key or meta.get("version") != expected_version:
            _drop()
            return False
        st = path.stat()
        if st.st_size <= 0 or int(meta.get("bytes", -1)) != int(st.st_size):
            _drop()
            return False
        actual_sha = sha256_file_cached(path, {})
        if str(meta.get("sha256", "")) != actual_sha:
            _drop()
            return False

        from vidcraft.media import probe as _probe

        info = _probe.probe(s, path)
        dur = float(info.get("duration", 0) or 0)
        if dur <= 0:
            _drop()
            return False
        if expect_frames is not None:
            nb = str(info.get("nb_frames", "") or "")
            if nb.isdigit() and int(nb) != int(expect_frames):
                _drop()
                return False
            exp_dur = expect_frames / max(fps, 1e-9)
            tol = max(0.05, 2.0 / max(fps, 1e-9))
            if abs(dur - exp_dur) > tol:
                _drop()
                return False
        if expect_width is not None and int(info.get("width", 0) or 0) != int(expect_width):
            _drop()
            return False
        if expect_height is not None and int(info.get("height", 0) or 0) != int(expect_height):
            _drop()
            return False
        if expect_duration is not None and expect_duration > 0:
            tol = max(0.08, min(0.25, 0.02 * float(expect_duration)))
            if abs(dur - float(expect_duration)) > tol:
                _drop()
                return False
        # Refresh the LRU mtime only after all validation succeeds, and only
        # when older than a grace window: touching on every verify busted the
        # ffprobe cache key (mtime/ctime/size), while a bounded refresh keeps
        # the LRU fresh without invalidating every probe.
        try:
            if time.time() - st.st_mtime > 120.0:
                os.utime(path, None)
                os.utime(meta_path, None)
        except OSError:
            pass
        return True
    except Exception:  # noqa: BLE001 — any corrupt/unprobable cache entry is purged
        _drop()
        return False


def write_artifact_meta(
    path: Path,
    meta_path: Path,
    *,
    key: str,
    version: str,
    frame_count: int | None = None,
    width: int | None = None,
    height: int | None = None,
    fps_num: int | None = None,
    fps_den: int | None = None,
    duration_sec: float | None = None,
) -> None:
    st = path.stat()
    payload: dict[str, Any] = {
        "key": key,
        "version": version,
        "bytes": int(st.st_size),
        "mtime_ns": int(st.st_mtime_ns),
        "sha256": sha256_file_cached(path, {}),
    }
    if frame_count is not None:
        payload["frame_count"] = int(frame_count)
    if width is not None:
        payload["width"] = int(width)
    if height is not None:
        payload["height"] = int(height)
    if fps_num is not None:
        payload["fps_num"] = int(fps_num)
    if fps_den is not None:
        payload["fps_den"] = int(fps_den)
    if duration_sec is not None:
        payload["duration_sec"] = float(duration_sec)
    tmp_meta = meta_path.with_name(f".{meta_path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    tmp_meta.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
    os.replace(tmp_meta, meta_path)


def enforce_chunk_cache_quota(
    chunks_dir: Path,
    *,
    max_bytes: int,
    protected_paths: set[Path],
) -> int:
    """Enforce LRU (oldest mtime) disk quota in ``chunks_dir``, keeping current artifacts."""
    if not chunks_dir.is_dir():
        return 0
    protected = {p.resolve() for p in protected_paths}
    entries: list[tuple[int, int, Path, Path]] = []
    total_bytes = 0
    for item in chunks_dir.iterdir():
        if not item.is_file():
            continue
        try:
            st = item.stat()
        except OSError:
            continue
        total_bytes += int(st.st_size)
        if item.suffix in (".mp4", ".m4a") and item.resolve() not in protected:
            meta_p = item.with_name(item.name + ".meta.json")
            meta_sz = 0
            try:
                if meta_p.is_file():
                    meta_sz = int(meta_p.stat().st_size)
            except OSError:
                pass
            entries.append((int(st.st_mtime_ns), int(st.st_size) + meta_sz, item, meta_p))
    if total_bytes <= max_bytes:
        return total_bytes
    entries.sort(key=lambda row: row[0])
    for _, combined_sz, art, meta_p in entries:
        if total_bytes <= max_bytes:
            break
        if not _purge_artifact(art, meta_p):
            # Another render holds the lease (or the file disappeared).
            continue
        total_bytes = max(0, total_bytes - combined_sz)
    return total_bytes


def _slice_base_segments(
    f0: int,
    f1: int,
    seg_files: list[Path],
    seg_frames: list[int],
    file_hashes: dict[str, str],
) -> tuple[list[tuple[Path, int, int, int]], list[dict[str, Any]]]:
    """Return intersecting ``(seg_path, local_a, local_b, seg_total)`` and key payloads."""
    slices: list[tuple[Path, int, int, int]] = []
    payload: list[dict[str, Any]] = []
    cursor = 0
    for seg_path, seg_len in zip(seg_files, seg_frames, strict=True):
        seg_end = cursor + seg_len
        if seg_end > f0 and cursor < f1:
            local_a = max(0, f0 - cursor)
            local_b = min(seg_len, f1 - cursor)
            slices.append((seg_path, local_a, local_b, seg_len))
            payload.append({
                "sha256": sha256_file_cached(seg_path, file_hashes),
                "a": local_a,
                "b": local_b,
            })
        cursor = seg_end
    return slices, payload


def _chunk_captions(
    captions: Project,
    f0: int,
    f1: int,
) -> tuple[Project, list[dict[str, Any]]]:
    """Shift and clip text clips from ``captions`` into chunk-local ``[0, f1 - f0)``."""
    dur = f1 - f0
    new_tracks = []
    payload: list[dict[str, Any]] = []
    for t in captions.tracks:
        if t.type != "text":
            new_tracks.append(t)
            continue
        kept = []
        for c in sorted(t.clips, key=lambda item: item.start_frame):
            if not c.enabled or not (c.text or "").strip():
                continue
            cs = int(c.start_frame)
            ce = cs + int(c.duration_frames)
            if ce <= f0 or cs >= f1:
                continue
            loc_s = max(0, cs - f0)
            loc_e = min(dur, ce - f0)
            if loc_e <= loc_s:
                continue
            shifted = c.model_copy(update={
                "start_frame": loc_s,
                "duration_frames": loc_e - loc_s,
            })
            kept.append(shifted)
            payload.append({
                "id": c.id,
                "text": c.text,
                "style_id": c.style_id,
                "font_family": getattr(c, "font_family", ""),
                "start_frame": loc_s,
                "duration_frames": loc_e - loc_s,
                "words": c.words or [],
                "motion": c.motion or {},
            })
        new_tracks.append(t.model_copy(update={"clips": kept}))
    return captions.model_copy(update={"tracks": new_tracks}), payload


def _staged_font_hashes(
    assets: dict[str, Path],
    meta: dict,
    file_hashes: dict[str, str],
) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for aid, info in sorted((meta or {}).items()):
        if not isinstance(info, dict) or info.get("kind") != "font":
            continue
        fam = str(info.get("font_family") or "").strip()
        if not fam:
            continue
        src = assets.get(aid)
        if src is None or not Path(src).exists():
            continue
        out.append({
            "id": aid,
            "font_family": fam,
            "sha256": sha256_file_cached(Path(src), file_hashes),
        })
    return out


def _run_concat_mux(
    s: Settings,
    *,
    chunk_paths: list[Path],
    audio_path: Path | None,
    out: Path,
    out_dur: float,
    tmp: Path,
    on_proc: Any,
    cancel: Callable[[], bool] | None,
) -> None:
    from vidcraft.render import ffmpeg_backend

    list_file = tmp / "inc_concat.txt"
    list_file.write_text(
        "\n".join(f"file '{p.resolve().as_posix()}'" for p in chunk_paths),
        encoding="utf-8",
    )
    cmd: list[str] = [
        s.ffmpeg_bin, "-hide_banner", "-y", "-v", "error",
        "-f", "concat", "-safe", "0", "-i", str(list_file),
    ]
    if audio_path is not None:
        cmd.extend(["-i", str(audio_path), "-c:v", "copy", "-c:a", "copy"])
    else:
        cmd.extend(["-c:v", "copy"])
    cmd.extend(["-t", f"{out_dur:.3f}", "-movflags", "+faststart"])
    with ffmpeg_backend._atomic_path(out) as staged:
        ffmpeg_backend._run(
            [*cmd, str(staged)],
            timeout=max(600, len(chunk_paths) * 30),
            cwd=tmp,
            on_proc=on_proc,
            is_cancelled=cancel,
        )


def try_render_incremental(
    s: Settings,
    *,
    project: Project,
    plan: Any,
    assets: dict[str, Path],
    meta: dict,
    out: Path,
    cache: Path,
    tmp: Path,
    seg_files: list[Path],
    seg_durs: list[float],
    xfade_spans: list[tuple[str, str, float]],
    xfade_applied: float,
    captions: Project,
    node_end: dict[str, int],
    W: int,
    H: int,
    out_w: int,
    out_h: int,
    out_fps_num: int,
    out_fps_den: int,
    same_rate: bool,
    ten_bit: bool,
    out_pix_fmt: str,
    out_opts: dict[str, Any],
    audio_opts: dict[str, Any],
    delivery: dict | None,
    include_audio: bool = True,
    output_frames: int,
    out_dur: float,
    incremental: bool | None,
    progress: Any,
    cancel: Callable[[], bool] | None,
    on_proc: Any,
    record: dict | None,
) -> bool:
    """Execute incremental chunked render if safe & beneficial; return True if handled."""
    from vidcraft.render import ffmpeg_backend

    enabled = is_incremental_enabled(incremental)

    def _fallback(reason: str) -> bool:
        if record is not None:
            record["incremental"] = {
                "enabled": enabled,
                "used": False,
                "fallback_reason": reason,
                "total_chunks": 0,
                "reused_chunks": 0,
                "rendered_chunks": 0,
                "audio_reused": False,
                "dirty_ranges": [],
                "reused_ranges": [],
                "chunk_cache_bytes": 0,
            }
        return False

    if not enabled:
        return _fallback("disabled")
    if (
        ffmpeg_backend._run_graph is not ffmpeg_backend._ORIG_RUN_GRAPH
        or ffmpeg_backend._run is not ffmpeg_backend._ORIG_RUN
    ):
        return _fallback("stubbed_ffmpeg_runner")
    if not same_rate:
        return _fallback("fps_resample")
    if ten_bit:
        return _fallback("hdr_10bit")
    vcodec = str(out_opts.get("vcodec", "libx264") or "libx264")
    if vcodec not in ("libx264", "libx265"):
        return _fallback(f"unsupported_vcodec:{vcodec}")
    if any(k in out_opts for k in ("pass", "passlogfile", "b:v", "maxrate", "bufsize")):
        return _fallback("rate_control_profile")
    if delivery and any(k in delivery for k in ("two_pass", "bitrate")):
        return _fallback("rate_control_profile")
    if out.suffix.lower() not in (".mp4", ".mov", ".m4v"):
        return _fallback(f"unsupported_container:{out.suffix.lower()}")
    acodec = str(audio_opts.get("acodec", "aac") or "aac")
    if acodec not in ("aac", "libfdk_aac"):
        return _fallback(f"unsupported_acodec:{acodec}")

    fps = plan.fps_num / max(plan.fps_den, 1)
    plan_fps = f"{plan.fps_num}/{plan.fps_den}"
    seg_frames = [max(0, int(round(d * fps))) for d in seg_durs]
    if sum(seg_frames) != output_frames:
        return _fallback("segment_frame_sum_mismatch")

    def _xshift(frame: int) -> float:
        return ffmpeg_backend._xfade_shift(frame, node_end, xfade_spans)

    overlay_nodes = compiler.overlay_nodes(plan)
    adjustment_nodes = compiler.adjustment_nodes(plan)
    file_hashes: dict[str, str] = {}

    overlay_spans: list[tuple[int, int, bool]] = []
    for ov in overlay_nodes:
        osrc = assets.get(ov.params["asset_id"])
        if osrc is None or not Path(osrc).exists():
            continue
        info = meta.get(ov.params["asset_id"], {}) or {}
        full_frame_vcm = bool(info.get("vcm"))
        om = ov.params.get("motion", {}) or {}
        curve = ov.params.get("speed_curve", []) or []
        rate = float(ov.params.get("speed", 1.0) or 1.0)
        matte_cfg = ov.params.get("matte")
        has_video_matte = False
        if isinstance(matte_cfg, dict) and matte_cfg.get("enabled", True):
            msrc = assets.get(str(matte_cfg.get("asset_id") or ""))
            if msrc is not None and Path(msrc).exists() and not ffmpeg_backend._is_image(Path(msrc)):
                has_video_matte = True
        is_video_ov = (not full_frame_vcm) and (not ffmpeg_backend._is_image(Path(osrc)))
        must_hold = bool(om or curve or rate != 1.0 or is_video_ov or has_video_matte)
        if full_frame_vcm:
            overlap_frames = {(tr.left_clip_id, tr.right_clip_id): tr.duration_frames for tr in project.transitions}
            applied_folds = [
                (node_end[left], overlap_frames[left, right])
                for left, right, _ in xfade_spans if left in node_end
            ]
            sf = ov.start_frame - sum(span for b, span in applied_folds if b <= ov.start_frame)
            ef = (ov.start_frame + ov.duration_frames) - sum(
                span for b, span in applied_folds if b < ov.start_frame + ov.duration_frames
            )
            overlay_spans.append((max(0, sf), min(output_frames, ef), must_hold))
        else:
            st_sec = ov.start_frame / fps - _xshift(ov.start_frame)
            en_sec = (ov.start_frame + ov.duration_frames) / fps - _xshift(ov.start_frame + ov.duration_frames)
            sf = max(0, int(round(st_sec * fps)))
            ef = min(output_frames, int(round(en_sec * fps)) + 1)
            overlay_spans.append((sf, ef, must_hold))

    caption_spans: list[tuple[int, int, bool]] = []
    for t in captions.tracks:
        if t.type != "text":
            continue
        for c in t.clips:
            if not c.enabled or not (c.text or "").strip():
                continue
            must_hold = bool(getattr(c, "words", None) or getattr(c, "motion", None))
            cs = max(0, int(c.start_frame))
            ce = min(output_frames, int(c.start_frame) + int(c.duration_frames))
            if ce > cs:
                caption_spans.append((cs, ce, must_hold))

    adj_spans: list[tuple[int, int, bool]] = []
    for gr in adjustment_nodes:
        gs = max(0, int(round((gr.start_frame / fps - _xshift(gr.start_frame)) * fps)))
        ge = min(
            output_frames,
            int(round(((gr.start_frame + gr.duration_frames) / fps - _xshift(gr.start_frame + gr.duration_frames)) * fps)) + 1,
        )
        if ge > gs:
            adj_spans.append((gs, ge, False))

    chunks = partition_render_chunks(
        output_frames=output_frames,
        seg_frames=seg_frames,
        overlay_spans=overlay_spans,
        caption_spans=caption_spans,
        adjustment_spans=adj_spans,
    )
    if len(chunks) < 2:
        return _fallback("single_chunk")

    chunks_dir = cache / "chunks"
    chunks_dir.mkdir(parents=True, exist_ok=True)
    chunk_video_opts = {
        k: v for k, v in out_opts.items() if k != "movflags"
    }
    chunk_video_opts["pix_fmt"] = out_pix_fmt
    chunk_video_opts["color_range"] = "tv"
    chunk_video_opts["bf"] = 0
    chunk_video_opts["video_track_timescale"] = 90000

    base_canvas_spec = {
        "w": W, "h": H, "out_w": out_w, "out_h": out_h,
        "fps_num": out_fps_num, "fps_den": out_fps_den,
        "pix_fmt": out_pix_fmt,
    }
    font_hashes = _staged_font_hashes(assets, meta, file_hashes)
    caption_fonts = [str(f) for f in (s.caption_fonts or ())]

    def _lut_hashes_for_effects(effects_list: list[Any]) -> dict[str, str]:
        hashes: dict[str, str] = {}
        for eff in effects_list:
            if isinstance(eff, dict) and eff.get("id") == "look.lut":
                lut_val = str((eff.get("params") or {}).get("path", "") or "")
                if lut_val.startswith("asset:"):
                    aid_lut = lut_val.split("asset:", 1)[1].strip()
                    lsrc = assets.get(aid_lut)
                    if lsrc is not None and Path(lsrc).exists():
                        hashes[aid_lut] = sha256_file_cached(Path(lsrc), file_hashes)
        return hashes

    # Prepare chunk keys and check cache hits up front.
    protected_paths: set[Path] = set()
    chunk_jobs: list[tuple[ChunkSpan, list[tuple[Path, int, int, int]], Project, list[Any], bool]] = []
    for chunk in chunks:
        f0, f1 = chunk.start_frame, chunk.end_frame
        base_slices, base_payload = _slice_base_segments(f0, f1, seg_files, seg_frames, file_hashes)
        chunk_caps, cap_payload = _chunk_captions(captions, f0, f1)
        ov_payload: list[dict[str, Any]] = []
        has_motion_ov = False
        chunk_uses_argb = False
        for ov in overlay_nodes:
            osrc = assets.get(ov.params["asset_id"])
            if osrc is None or not Path(osrc).exists():
                continue
            ov_info_meta = meta.get(ov.params["asset_id"], {}) or {}
            full_vcm = bool(ov_info_meta.get("vcm"))
            if full_vcm:
                overlap_frames = {(tr.left_clip_id, tr.right_clip_id): tr.duration_frames for tr in project.transitions}
                folds = [
                    (node_end[left], overlap_frames[left, right])
                    for left, right, _ in xfade_spans if left in node_end
                ]
                sf = ov.start_frame - sum(sp for b, sp in folds if b <= ov.start_frame)
                ef = (ov.start_frame + ov.duration_frames) - sum(
                    sp for b, sp in folds if b < ov.start_frame + ov.duration_frames
                )
                if ef <= f0 or sf >= f1:
                    continue
                skip_f = max(0, f0 - sf)
                loc_sf = max(0, sf - f0)
                loc_ef = min(chunk.duration_frames, ef - f0)
                window_desc: dict[str, Any] = {"vcm": True, "s": loc_sf, "e": loc_ef, "skip": skip_f}
            else:
                st_sec = ov.start_frame / fps - _xshift(ov.start_frame)
                en_sec = (ov.start_frame + ov.duration_frames) / fps - _xshift(ov.start_frame + ov.duration_frames)
                gsf = int(round(st_sec * fps))
                gef = int(round(en_sec * fps))
                if gef <= f0 or gsf >= f1:
                    continue
                chunk_t0 = f0 / fps
                chunk_dur = chunk.duration_frames / fps
                loc_st = max(0.0, st_sec - chunk_t0)
                loc_en = min(chunk_dur, en_sec - chunk_t0)
                if loc_en <= loc_st:
                    continue
                skip_s = max(0.0, chunk_t0 - st_sec)
                window_desc = {
                    "vcm": False,
                    "s": round(loc_st, 6),
                    "e": round(loc_en, 6),
                    "skip": round(skip_s, 6),
                }
            if ov.params.get("motion") or ov.params.get("speed_curve"):
                has_motion_ov = True
            matte_cfg = ov.params.get("matte")
            matte_sha = ""
            has_matte = isinstance(matte_cfg, dict) and bool(matte_cfg.get("enabled", True))
            if isinstance(matte_cfg, dict) and bool(matte_cfg.get("enabled", True)):
                m_aid = str(matte_cfg.get("asset_id") or "")
                msrc = assets.get(m_aid)
                if msrc is not None and Path(msrc).exists():
                    matte_sha = sha256_file_cached(Path(msrc), file_hashes)
            ov_alpha = bool(ov_info_meta.get("alpha"))
            if ov_alpha or has_matte:
                chunk_uses_argb = True
            effects_raw = ov.params.get("effects", []) or []
            effect_lut_hashes = _lut_hashes_for_effects(effects_raw)
            ov_payload.append({
                "id": ov.id,
                "sha256": sha256_file_cached(Path(osrc), file_hashes),
                "alpha": ov_alpha,
                "src_in": int(ov.params.get("src_in", 0) or 0),
                "src_rate_num": ov.params.get("src_rate_num"),
                "src_rate_den": ov.params.get("src_rate_den"),
                "speed": ov.params.get("speed", 1.0),
                "speed_curve": ov.params.get("speed_curve", []),
                "speed_interp": ov.params.get("speed_interp", "linear") or "linear",
                "effects": effects_raw,
                "effect_lut_hashes": effect_lut_hashes,
                "transform": ov.params.get("transform", {}),
                "motion": ov.params.get("motion", {}),
                "matte": matte_cfg,
                "matte_sha256": matte_sha,
                "window": window_desc,
            })

        adj_payload: list[dict[str, Any]] = []
        for gr in adjustment_nodes:
            gs = gr.start_frame / fps - _xshift(gr.start_frame)
            ge = (gr.start_frame + gr.duration_frames) / fps - _xshift(gr.start_frame + gr.duration_frames)
            chunk_t0 = f0 / fps
            chunk_dur = chunk.duration_frames / fps
            lgs = max(0.0, gs - chunk_t0)
            lge = min(chunk_dur, ge - chunk_t0)
            if lge > lgs:
                adj_effects = gr.params.get("effects", []) or []
                adj_payload.append({
                    "s": round(lgs, 6),
                    "e": round(lge, 6),
                    "effects": adj_effects,
                    "effect_lut_hashes": _lut_hashes_for_effects(adj_effects),
                })

        canvas_spec = {
            **base_canvas_spec,
            "base_fmt": "argb" if chunk_uses_argb else "yuv420p",
        }
        chunk_key = incremental_chunk_key(
            duration_frames=chunk.duration_frames,
            start_frame=f0 if has_motion_ov else None,
            base_slices=base_payload,
            overlays=ov_payload,
            captions=cap_payload,
            font_hashes=font_hashes if cap_payload else [],
            caption_fonts=caption_fonts if cap_payload else [],
            adjustments=adj_payload,
            canvas=canvas_spec,
            video_options=chunk_video_opts,
        )
        chunk.key = chunk_key
        chunk_mp4 = chunks_dir / f"chunk_{chunk_key[:40]}.mp4"
        chunk.cache_path = chunk_mp4
        protected_paths.add(chunk_mp4)
        chunk_jobs.append((chunk, base_slices, chunk_caps, cap_payload, chunk_uses_argb))

    # Hold shared leases for every chunk this job verifies/reuses/muxes so
    # concurrent quota eviction cannot delete a file between verify and mux.
    leases = _ChunkLeases()
    try:
        for _chunk, *_rest in chunk_jobs:
            if _chunk.cache_path is not None:
                leases.acquire(_chunk.cache_path)
        # Render dirty chunks
        reused_chunks = 0
        rendered_chunks = 0
        dirty_ranges: list[list[int]] = []
        reused_ranges: list[list[int]] = []

        for idx, (chunk, base_slices, chunk_caps, cap_payload, chunk_uses_argb) in enumerate(chunk_jobs):
            if cancel is not None and cancel():
                raise Cancelled("cancel requested during incremental chunk loop")
            assert chunk.cache_path is not None
            meta_path = chunk.cache_path.with_name(chunk.cache_path.name + ".meta.json")
            # We hold our own shared lease, so verification must not try to
            # take the exclusive lease itself (it would self-block). On a
            # miss release only this chunk's lease, purge, then re-take it.
            if verify_cached_artifact(
                s,
                chunk.cache_path,
                meta_path,
                expected_key=chunk.key,
                expected_version=INCREMENTAL_CHUNK_VERSION,
                fps=fps,
                expect_frames=chunk.duration_frames,
                expect_width=out_w,
                expect_height=out_h,
                purge_on_miss=False,
            ):
                chunk.reused = True
                reused_chunks += 1
                reused_ranges.append([chunk.start_frame, chunk.end_frame])
                continue
            leases.release_artifact(chunk.cache_path)
            _purge_artifact(chunk.cache_path, meta_path)
            leases.acquire(chunk.cache_path)

            if progress is not None:
                try:
                    progress("incremental_chunk", idx, len(chunk_jobs))
                except Exception:  # noqa: BLE001
                    pass

            f0, f1 = chunk.start_frame, chunk.end_frame
            chunk_dur = chunk.duration_frames / fps
            chunk_tmp = tmp / f"chunk_{idx}_{chunk.key[:12]}"
            chunk_tmp.mkdir(parents=True, exist_ok=True)

            # Build chunk base video stream
            piece_streams = []
            for seg_path, la, lb, seg_len in base_slices:
                inp = ffmpeg.input(str(seg_path)).video
                if la == 0 and lb == seg_len:
                    piece_streams.append(inp)
                else:
                    piece_streams.append(
                        inp.filter("trim", start_frame=la, end_frame=lb).filter("setpts", "PTS-STARTPTS")
                    )
            if len(piece_streams) == 1:
                v = piece_streams[0]
            else:
                v = ffmpeg.concat(*piece_streams)

            v = ffmpeg_backend._apply_overlays_to_stream(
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
                node_end=node_end,
                chunk_start_frame=f0,
                chunk_end_frame=f1,
                chunk_dur=chunk_dur,
            )
            if chunk_uses_argb:
                v = v.filter("format", "argb")

            if cap_payload:
                ass_path = chunk_tmp / "subs.ass"
                fonts_dir = ffmpeg_backend._stage_project_fonts(s, assets, meta, chunk_tmp)
                if write_ass(chunk_caps, ass_path, fonts=s.caption_fonts) is not None:
                    if fonts_dir:
                        v = v.filter("ass", "subs.ass", fontsdir=fonts_dir)
                    else:
                        v = v.filter("ass", "subs.ass")

            v = ffmpeg_backend._apply_adjustments_to_stream(
                v,
                plan=plan,
                fps=fps,
                xfade_spans=xfade_spans,
                node_end=node_end,
                chunk_start_frame=f0,
                chunk_dur=chunk_dur,
            )

            v = v.filter("tpad", stop=-1, stop_mode="clone", stop_duration=f"{chunk_dur:.3f}")
            v = v.filter("trim", end_frame=chunk.duration_frames)
            if (out_w, out_h) != (W, H):
                v = v.filter("scale", out_w, out_h, flags="lanczos")
            scale_kwargs: dict[str, Any] = {"flags": "lanczos", "out_range": "tv"}
            if int(out_h) >= 720 or int(out_w) >= 1280:
                scale_kwargs["out_color_matrix"] = "bt709"
            v = v.filter("scale", out_w, out_h, **scale_kwargs)
            v = v.filter("format", out_pix_fmt)

            with ffmpeg_backend._atomic_path(chunk.cache_path) as staged_chunk:
                ffmpeg_backend._run_graph(
                    ffmpeg.output(v, str(staged_chunk), t=f"{chunk_dur:.3f}", **chunk_video_opts),
                    s,
                    cwd=chunk_tmp,
                    on_proc=on_proc,
                    is_cancelled=cancel,
                )
            write_artifact_meta(
                chunk.cache_path,
                meta_path,
                key=chunk.key,
                version=INCREMENTAL_CHUNK_VERSION,
                frame_count=chunk.duration_frames,
                width=out_w,
                height=out_h,
                fps_num=out_fps_num,
                fps_den=out_fps_den,
                duration_sec=chunk_dur,
            )
            rendered_chunks += 1
            dirty_ranges.append([chunk.start_frame, chunk.end_frame])

        if cancel is not None and cancel():
            raise Cancelled("cancel requested before audio/mux")

        # Audio bed caching
        duck_cfg = getattr(project, "audio_duck", None) or None
        loud_cfg = getattr(project, "audio_loudness", None) or None
        audio_nodes_payload: list[dict[str, Any]] = []
        for a in plan.audio_nodes:
            asrc = assets.get(a.params.get("asset_id", ""))
            asha = sha256_file_cached(Path(asrc), file_hashes) if (asrc and Path(asrc).exists()) else ""
            audio_nodes_payload.append({
                "id": a.id,
                "start_frame": a.start_frame,
                "duration_frames": a.duration_frames,
                "params": a.params,
                "asset_sha256": asha,
            })

        audio_cache_path: Path | None = None
        audio_reused = False
        audio_xfade_spans = ffmpeg_backend._audio_xfade_spans(
            project, xfade_spans)
        if audio_nodes_payload and include_audio:
            akey = audio_bed_key(
                audio_nodes=audio_nodes_payload,
                xfade_spans=xfade_spans,
                node_ends=node_end,
                audio_xfade_spans=audio_xfade_spans or (),
                duck=duck_cfg,
                loudness=loud_cfg,
                out_dur_sec=f"{out_dur:.6f}",
                fps_num=plan.fps_num,
                fps_den=plan.fps_den,
                audio_options=audio_opts,
                ffmpeg_major=ffmpeg_backend._ffmpeg_major(s),
            )
            candidate_audio = chunks_dir / f"audio_{akey[:40]}.m4a"
            leases.acquire(candidate_audio)
            audio_meta = candidate_audio.with_name(candidate_audio.name + ".meta.json")
            if verify_cached_artifact(
                s,
                candidate_audio,
                audio_meta,
                expected_key=akey,
                expected_version=AUDIO_BED_VERSION,
                fps=fps,
                expect_duration=out_dur,
                purge_on_miss=False,
            ):
                audio_cache_path = candidate_audio
                audio_reused = True
                protected_paths.add(candidate_audio)
            else:
                leases.release_artifact(candidate_audio)
                _purge_artifact(candidate_audio, audio_meta)
                leases.acquire(candidate_audio)
                mixed = ffmpeg_backend._mix_audio_bed(
                    s, plan, assets, fps, out_dur,
                    duck=duck_cfg,
                    loudness=loud_cfg,
                    tmp=tmp,
                    cache=cache,
                    on_proc=on_proc,
                    is_cancelled=cancel,
                    asset_meta=meta,
                    xfade_spans=xfade_spans,
                    audio_xfade_spans=audio_xfade_spans,
                )
                if mixed is not None:
                    with ffmpeg_backend._atomic_path(candidate_audio) as staged_audio:
                        ffmpeg_backend._run_graph(
                            ffmpeg.output(mixed, str(staged_audio), t=f"{out_dur:.3f}", **audio_opts),
                            s,
                            cwd=tmp,
                            on_proc=on_proc,
                            is_cancelled=cancel,
                        )
                    write_artifact_meta(
                        candidate_audio,
                        audio_meta,
                        key=akey,
                        version=AUDIO_BED_VERSION,
                        duration_sec=out_dur,
                    )
                    audio_cache_path = candidate_audio
                    protected_paths.add(candidate_audio)

        chunk_paths = [c.cache_path for c in chunks if c.cache_path is not None]
        _run_concat_mux(
            s,
            chunk_paths=chunk_paths,
            audio_path=audio_cache_path,
            out=out,
            out_dur=out_dur,
            tmp=tmp,
            on_proc=on_proc,
            cancel=cancel,
        )

        cache_bytes = enforce_chunk_cache_quota(
            chunks_dir,
            max_bytes=chunk_cache_max_bytes(),
            protected_paths=protected_paths,
        )
        if record is not None:
            record["incremental"] = {
                "enabled": True,
                "used": True,
                "fallback_reason": "",
                "total_chunks": len(chunks),
                "reused_chunks": reused_chunks,
                "rendered_chunks": rendered_chunks,
                "audio_reused": audio_reused,
                "dirty_ranges": dirty_ranges,
                "reused_ranges": reused_ranges,
                "chunk_cache_bytes": cache_bytes,
            }
    finally:
        leases.release()
    return True

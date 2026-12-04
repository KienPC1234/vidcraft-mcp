"""Per-frame presentation timestamps (VFR) — scanned, exact, cached.

``probe()`` deliberately stays format/stream-level: ``-show_frames`` reads the
whole file and must never run on every lightweight project open. This module
is the controlled scan step. It asks ffprobe for integer PTS ticks plus the
stream ``time_base`` (never the lossy ``pts_time`` float), converts to exact
:class:`~fractions.Fraction` seconds, and stores the result in a content-
addressed JSON cache published atomically.

Rules (AGENTS.md rule 3 — rational time only):

* ticks are converted with ``Fraction(tick, 1) * Fraction(num, den)``.
* ``start_time`` (edit lists, reported by ffprobe in SECONDS) is subtracted
  from the presentation time so the table starts at 0.
* duplicate timestamps are kept in presentation order: the table index is
  the decoded frame index, so ``index_at`` selects the LAST frame carrying a
  duplicated timestamp (the one a player shows last). Collapsing them would
  desynchronise the table from the decoder's frame indices.
* non-monotonic input is stably sorted by PTS and counted.
* a missing PTS is a loud ``MEDIA`` refusal — timestamps are never invented.
* the table is bounded; huge sources are refused instead of exhausting RAM.

The returned :class:`PtsTable` is the input to
``executor_v2_video.map_vfr_output_index`` (prior-stamp rule) and
``SourceDecoder.read_vfr`` (timestamp-seek with verification).
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
import subprocess
import uuid
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

from vidcraft.domain.errors import err
from vidcraft.settings import Settings

__all__ = [
    "MAX_SCAN_FRAMES",
    "VFR_SCAN_VERSION",
    "PtsTable",
    "scan_frame_pts",
    "scan_frame_pts_cached",
]

#: Bump when parsing/caching semantics change (part of the cache key).
VFR_SCAN_VERSION = "vfr-pts/1"

#: Bounded metadata size: 1M frames ≈ 24 MB of exact rationals in memory and
#: ~40 MB as JSON. Longer sources must be transcoded or scanned externally.
MAX_SCAN_FRAMES = 1_000_000


@dataclass(frozen=True)
class PtsTable:
    """Exact per-frame presentation times, normalised to start at 0."""

    times: tuple[Fraction, ...]
    time_base: tuple[int, int]
    source_sha256: str
    duplicates: int = 0
    non_monotonic: int = 0
    warnings: tuple[str, ...] = ()

    def __len__(self) -> int:
        return len(self.times)

    def index_at(self, seconds: Fraction) -> int:
        """Newest frame with ``PTS <= seconds`` (prior-stamp, clamped)."""
        import bisect

        return max(0, bisect.bisect_right(self.times, seconds) - 1)

    def digest(self) -> str:
        """Stable digest of the timing table (cache identity, no paths)."""
        payload = ";".join(f"{t.numerator}/{t.denominator}"
                           for t in self.times)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def to_json(self) -> dict[str, Any]:
        return {
            "version": VFR_SCAN_VERSION,
            "time_base": list(self.time_base),
            "source_sha256": self.source_sha256,
            "duplicates": self.duplicates,
            "non_monotonic": self.non_monotonic,
            "warnings": list(self.warnings),
            "times": [f"{t.numerator}/{t.denominator}" for t in self.times],
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "PtsTable":
        if str(data.get("version", "")) != VFR_SCAN_VERSION:
            raise ValueError("pts cache version mismatch")
        raw = data.get("times")
        if not isinstance(raw, list) or not raw:
            raise ValueError("pts cache has no times")
        times: list[Fraction] = []
        for item in raw:
            text = str(item)
            if "/" not in text:
                raise ValueError("pts cache entry is not a rational")
            num, den = text.split("/", 1)
            times.append(Fraction(int(num), int(den)))
        tb_raw = data.get("time_base") or [0, 1]
        if len(tb_raw) != 2:
            raise ValueError("pts cache time_base malformed")
        return cls(
            times=tuple(times),
            time_base=(int(tb_raw[0]), int(tb_raw[1])),
            source_sha256=str(data.get("source_sha256", "")),
            duplicates=int(data.get("duplicates", 0) or 0),
            non_monotonic=int(data.get("non_monotonic", 0) or 0),
            warnings=tuple(str(w) for w in (data.get("warnings") or [])),
        )


def _parse_rate(text: Any) -> Fraction | None:
    s = str(text or "").strip()
    if "/" not in s:
        return None
    a, b = s.split("/", 1)
    try:
        n, d = int(a), int(b)
    except ValueError:
        return None
    if n <= 0 or d <= 0:
        return None
    return Fraction(n, d)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


@functools.lru_cache(maxsize=4)
def _ffprobe_identity(bin_path: str) -> str:
    try:
        proc = subprocess.run([bin_path, "-version"],
                              capture_output=True, text=True, timeout=20,
                              shell=False)
        return (proc.stdout or "").splitlines()[0][:200]
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _precheck_frame_cap(s: Settings, path: Path, cap: int) -> None:
    """Refuse a source whose declared frame count already exceeds ``cap``.

    ``-show_frames`` output is parsed in memory, so the hard cap inside the
    parser is too late for very large files. The stream metadata (when the
    container declares ``nb_frames`` or duration × avg rate) catches the
    common case before the full scan; unknown metadata proceeds and the
    parser cap still applies.
    """
    cmd = [s.ffprobe_bin, "-v", "error", "-select_streams", "v:0",
           "-show_entries", "stream=nb_frames,duration,avg_frame_rate",
           "-of", "json", str(path)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=60, shell=False)
    except (OSError, subprocess.SubprocessError):
        return
    if proc.returncode != 0:
        return
    try:
        stream = (json.loads(proc.stdout or "{}").get("streams") or [{}])[0]
    except (json.JSONDecodeError, IndexError, TypeError):
        return
    declared: int | None = None
    try:
        if stream.get("nb_frames") not in (None, "", "N/A"):
            declared = int(stream["nb_frames"])
    except (TypeError, ValueError):
        declared = None
    if declared is None:
        rate = _parse_rate(stream.get("avg_frame_rate"))
        try:
            duration = float(stream.get("duration") or 0)
        except (TypeError, ValueError):
            duration = 0.0
        if rate is not None and duration > 0:
            declared = int(float(rate) * duration) + 1
    if declared is not None and declared > cap:
        raise err("UNSUPPORTED",
                  f"VFR scan would cover ~{declared} frames (cap {cap})",
                  location={"path": str(path), "frames": declared},
                  suggestions=[{"hint": "split or transcode the source"}])


def _run_ffprobe(s: Settings, path: Path, timeout: int) -> dict[str, Any]:
    cmd = [
        s.ffprobe_bin, "-v", "error",
        "-select_streams", "v:0",
        "-show_entries",
        "stream=time_base,start_time,avg_frame_rate,r_frame_rate,nb_frames:"
        "frame=pts,best_effort_timestamp,duration,pkt_duration",
        "-of", "json", str(path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout, shell=False)
    except FileNotFoundError as exc:
        raise RuntimeError(f"ffprobe not found: {s.ffprobe_bin}") from exc
    except subprocess.TimeoutExpired as exc:
        raise err("MEDIA", "VFR timestamp scan timed out",
                  location={"path": str(path)},
                  suggestions=[{"hint": "transcode to CFR first"}]) from exc
    if proc.returncode != 0:
        raise err("MEDIA", "ffprobe could not scan frame timestamps",
                  location={"path": str(path),
                            "stderr": (proc.stderr or "")[-400:]},
                  suggestions=[{"hint": "check the file is a decodable video"}])
    try:
        return json.loads(proc.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise err("MEDIA", "ffprobe returned unparsable frame timestamps",
                  location={"path": str(path)}) from exc


def _table_from_document(data: dict[str, Any], sha: str,
                         where: Path) -> PtsTable:
    streams = data.get("streams") or []
    frames = data.get("frames") or []
    if not streams:
        raise err("MEDIA", f"no video stream to scan: {where}",
                  location={"path": str(where)})
    time_base = _parse_rate(streams[0].get("time_base"))
    if time_base is None:
        raise err("MEDIA", "video stream reports no usable time_base",
                  location={"path": str(where)},
                  suggestions=[{"hint": "remux with -vcodec copy first"}])
    # ffprobe reports stream.start_time in SECONDS (e.g. "1.400000"), not
    # in stream ticks. Keep it exact and subtract seconds from seconds.
    try:
        start_seconds = (Fraction(str(streams[0].get("start_time")))
                         if streams[0].get("start_time") is not None
                         else Fraction(0))
    except (ValueError, ZeroDivisionError):
        start_seconds = Fraction(0)
    if not frames:
        raise err("MEDIA", f"ffprobe returned no frames: {where}",
                  location={"path": str(where)})
    if len(frames) > MAX_SCAN_FRAMES:
        raise err("UNSUPPORTED",
                  f"VFR scan covers {len(frames)} frames (cap "
                  f"{MAX_SCAN_FRAMES})",
                  location={"path": str(where), "frames": len(frames)},
                  suggestions=[{"hint": "split or transcode the source"}])

    raw: list[tuple[int, Fraction, int]] = []
    missing = 0
    for decode_index, frame in enumerate(frames):
        if not isinstance(frame, dict):
            missing += 1
            continue
        tick_raw = frame.get("pts")
        if tick_raw is None:
            tick_raw = frame.get("best_effort_timestamp")
        if tick_raw is None:
            missing += 1
            continue
        try:
            tick = int(tick_raw)
        except (TypeError, ValueError):
            missing += 1
            continue
        seconds = Fraction(tick, 1) * time_base - start_seconds
        raw.append((decode_index, seconds, tick))
    if missing:
        raise err("MEDIA",
                  f"{missing} frame(s) carry no PTS; refusing to invent "
                  "timestamps for a VFR table",
                  location={"path": str(where), "missing": missing},
                  suggestions=[{"hint": "remux the file so every frame has "
                                        "a presentation timestamp"}])
    if not raw:
        raise err("MEDIA", f"no frame timestamps in {where}",
                  location={"path": str(where)})

    # Presentation order: stable sort by PTS; equal PTS = duplicate timestamp.
    sorted_raw = sorted(raw, key=lambda item: item[1])
    non_monotonic = sum(1 for a, b in zip(raw, raw[1:]) if b[1] < a[1])
    times: list[Fraction] = []
    duplicates = 0
    for _, seconds, _tick in sorted_raw:
        if seconds < 0:
            seconds = Fraction(0)
        if times and seconds == times[-1]:
            # Keep the duplicate: the table index must stay equal to the
            # decoder's presentation index. index_at() picks the last one.
            duplicates += 1
        if times and seconds < times[-1]:  # pragma: no cover - sorted above
            non_monotonic += 1
            continue
        times.append(seconds)
    if not times:
        raise err("MEDIA", f"no distinct frame timestamps in {where}",
                  location={"path": str(where)})
    warnings: list[str] = []
    if duplicates:
        warnings.append(f"{duplicates} duplicate timestamp(s) kept in "
                        "presentation order")
    if non_monotonic:
        warnings.append(f"{non_monotonic} non-monotonic timestamp(s) sorted")
    return PtsTable(times=tuple(times), time_base=(time_base.numerator,
                                                   time_base.denominator),
                    source_sha256=sha, duplicates=duplicates,
                    non_monotonic=non_monotonic,
                    warnings=tuple(warnings))


def scan_frame_pts(s: Settings, path: str | Path, *,
                   sha256: str = "",
                   timeout: int = 1800) -> PtsTable:
    """Scan every video frame's exact PTS (no cache; see the cached wrapper)."""
    target = Path(path)
    if not target.is_file():
        raise err("NOT_FOUND", f"video source not found: {target}",
                  location={"path": str(target)},
                  suggestions=[{"hint": "ingest the asset first"}])
    _precheck_frame_cap(s, target, MAX_SCAN_FRAMES)
    try:
        before = target.stat()
    except OSError:
        before = None
    digest = sha256 or _sha256_file(target)
    document = _run_ffprobe(s, target, timeout)
    if before is not None:
        try:
            after = target.stat()
        except OSError:
            after = None
        if after is None or (after.st_size != before.st_size
                             or after.st_mtime_ns != before.st_mtime_ns):
            raise err("MEDIA", "video source changed while its PTS table was "
                               "being scanned; refusing a mixed table",
                      location={"path": str(target)},
                      suggestions=[{"hint": "retry after ingest finishes"}])
    return _table_from_document(document, digest, target)


def _cache_path(s: Settings, sha: str, ffprobe_id: str) -> Path:
    key = hashlib.sha256(json.dumps(
        [VFR_SCAN_VERSION, sha, ffprobe_id],
        sort_keys=True).encode("utf-8")).hexdigest()
    return Path(s.shared_cache_dir) / "vfr" / f"{key}.json"


def scan_frame_pts_cached(s: Settings, path: str | Path, *,
                          sha256: str = "") -> PtsTable:
    """Scan with a content-addressed cache (atomic publish, corrupt = miss).

    The cache key pins the source content hash, the parser version and the
    ffprobe build. A hit is re-validated (version, rational entries,
    strictly increasing times); doubt means rescan, never a false hit.
    """
    target = Path(path)
    if not target.is_file():
        raise err("NOT_FOUND", f"video source not found: {target}",
                  location={"path": str(target)},
                  suggestions=[{"hint": "ingest the asset first"}])
    digest = sha256 or _sha256_file(target)
    cache = _cache_path(s, digest, _ffprobe_identity(s.ffprobe_bin))
    if cache.is_file():
        try:
            data = json.loads(cache.read_text(encoding="utf-8"))
            table = PtsTable.from_json(data)
            if (table.source_sha256 == digest and table.times
                    and all(b >= a for a, b in zip(table.times,
                                                   table.times[1:]))):
                return table
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            pass  # corrupt/partial cache = miss, rescan and republish
    table = scan_frame_pts(s, target, sha256=digest)
    cache.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache.with_name(f".{cache.name}.tmp-{os.getpid()}-"
                          f"{uuid.uuid4().hex[:8]}")
    try:
        with tmp.open("w", encoding="utf-8", newline="\n") as handle:
            json.dump(table.to_json(), handle, sort_keys=True,
                      ensure_ascii=False)
            handle.write("\n")
        os.replace(tmp, cache)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
    return table

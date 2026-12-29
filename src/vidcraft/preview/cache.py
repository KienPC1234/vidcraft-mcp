"""Bounded, validated preview-frame cache (Wave 9B).

Two storage tiers:

* a small in-process LRU of PNG bytes (repeat scrub requests skip disk),
* a bounded on-disk store under ``<workspace>/cache/preview_frames/``.

Cache identity is the *content signature* (plus quality/backend/renderer),
never just ``project.revision`` — see :mod:`vidcraft.preview.signature`.
Every disk hit is verified against its sidecar: file presence, byte count,
SHA-256, PNG decodability and expected width/height. An in-process memory hit
reuses the already validated tuple (entry + PNG bytes) for that exact key;
cross-process deletion/edits of the disk copy are irrelevant until a fresh
process loads it from disk. Doubt means a miss (re-render), never a stale hit.
Publication is atomic (unique tmp + ``os.replace``), so a cancelled or crashed
render cannot leave a truncated PNG under a valid key.
"""
from __future__ import annotations

import hashlib
import io
import os
import struct
import threading
import time
import uuid
import zlib
from collections import OrderedDict
from pathlib import Path

from PIL import Image

from vidcraft.preview.contracts import FrameCacheEntry, FrameCacheStats
from vidcraft.settings import Settings
from vidcraft.storage.store import write_json

#: Bounded by default; override via env for large interactive deployments.
DEFAULT_MAX_BYTES = 512 * 1024 * 1024
DEFAULT_MAX_ENTRIES = 4000
DEFAULT_MEMORY_ENTRIES = 64
DEFAULT_MEMORY_BYTES = 64 * 1024 * 1024
CACHE_VERSION = "preview-frame-cache/1"


def _env_int(name: str, default: int, lo: int, hi: int) -> int:
    try:
        value = int(os.environ.get(name, "") or default)
    except ValueError:
        value = default
    return max(lo, min(hi, value))


class _InterlacedPng(Exception):
    """Signal that the fast validator defers interlaced PNGs to Pillow."""


def _validate_png_fast(png: bytes, width: int, height: int) -> None:
    """Validate PNG framing, CRCs, IHDR, IDAT zlib stream and IEND without
    decoding pixels through Pillow.

    The fast ``put`` path trusts caller-supplied dimensions, so it must still
    reject truncated/corrupt payloads: a PNG signature + IHDR alone is not a
    valid image (it would be cached in memory and served as corrupt bytes).
    """
    if len(png) < 8 or png[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("preview cache only accepts PNG payloads")
    pos = 8
    ihdr: tuple[int, int, int, int, int, int, int] | None = None
    idat: list[bytes] = []
    seen_iend = False
    n = len(png)
    while pos + 8 <= n:
        length = struct.unpack(">I", png[pos:pos + 4])[0]
        ctype = png[pos + 4:pos + 8]
        end = pos + 8 + length
        if end + 4 > n:
            raise ValueError("truncated PNG chunk")
        data = png[pos + 8:end]
        crc = struct.unpack(">I", png[end:end + 4])[0]
        if (zlib.crc32(ctype + data) & 0xFFFFFFFF) != crc:
            raise ValueError("corrupt PNG chunk CRC")
        if ihdr is None:
            if ctype != b"IHDR" or length != 13:
                raise ValueError("PNG missing IHDR")
            ihdr = struct.unpack(">IIBBBBB", data)
        elif ctype == b"IDAT":
            idat.append(data)
        elif ctype == b"IEND":
            seen_iend = True
            break
        pos = end + 4
    if ihdr is None or not seen_iend or not idat:
        raise ValueError("incomplete PNG payload")
    w, h, depth, color_type, comp, filt, interlace = ihdr
    if (w, h) != (width, height) or comp != 0 or filt != 0:
        raise ValueError("PNG header dimensions do not match supplied width/height")
    if interlace != 0:
        raise _InterlacedPng()
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color_type)
    if channels is None or depth not in (1, 2, 4, 8, 16):
        raise ValueError("unsupported PNG color type/bit depth")
    try:
        raw = zlib.decompress(b"".join(idat))
    except zlib.error as exc:
        raise ValueError(f"corrupt PNG image data: {exc}") from exc
    stride_bits = width * channels * depth
    expected = height * (1 + (stride_bits + 7) // 8)
    if len(raw) != expected:
        raise ValueError("PNG image data size does not match dimensions")


class PreviewFrameCache:
    def __init__(self, settings: Settings, *, root: Path | None = None,
                 max_bytes: int | None = None,
                 max_entries: int | None = None,
                 memory_entries: int | None = None,
                 memory_bytes: int | None = None):
        self._root = (Path(root) if root is not None
                      else settings.shared_cache_dir / "preview_frames")
        self._root.mkdir(parents=True, exist_ok=True)
        self._max_bytes = max_bytes if max_bytes is not None else _env_int(
            "VIDCRAFT_PREVIEW_CACHE_MB", DEFAULT_MAX_BYTES // (1024 * 1024),
            8, 8192) * 1024 * 1024
        self._max_entries = max_entries if max_entries is not None else _env_int(
            "VIDCRAFT_PREVIEW_CACHE_ENTRIES", DEFAULT_MAX_ENTRIES, 16, 100_000)
        self._memory_entries = (memory_entries if memory_entries is not None
                                else DEFAULT_MEMORY_ENTRIES)
        self._memory_bytes = (memory_bytes if memory_bytes is not None
                              else DEFAULT_MEMORY_BYTES)
        self._mem_bytes = 0
        self._lock = threading.RLock()
        # key -> (validated entry, PNG bytes): a memory hit needs no disk read,
        # sidecar parse, SHA-256 or PNG decode.
        self._mem: OrderedDict[str, tuple[FrameCacheEntry, bytes]] = OrderedDict()
        self._hits = 0
        self._misses = 0
        self._invalid = 0
        self._evicted = 0

    # -- paths -----------------------------------------------------------
    @property
    def root(self) -> Path:
        return self._root

    def png_path(self, key: str) -> Path:
        return self._root / f"{key}.png"

    def meta_path(self, key: str) -> Path:
        return self._root / f"{key}.json"

    def display_path(self, key: str) -> str:
        return str(self.png_path(key))

    # -- read ------------------------------------------------------------
    def get(self, key: str, *, expected_signature: str | None = None,
            expected_quality: str | None = None,
            expected_width: int | None = None,
            expected_height: int | None = None,
            project_id: str | None = None) -> FrameCacheEntry | None:
        with self._lock:
            cached = self._mem.get(key)
            if cached is not None:
                entry, png = cached
                if self._meta_matches(
                        entry, expected_signature, expected_quality,
                        expected_width, expected_height, project_id):
                    self._mem.move_to_end(key)
                    self._hits += 1
                    return entry.model_copy(deep=True)
                self._mem.pop(key, None)
                self._invalid += 1

            disk_entry = self._read_meta(key)
            if disk_entry is None:
                self._misses += 1
                return None
            try:
                png = self.png_path(key).read_bytes()
            except OSError:
                self._misses += 1
                return None
            if not self._entry_matches(
                    disk_entry, png, expected_signature, expected_quality,
                    expected_width, expected_height, project_id):
                self._invalid += 1
                self._quarantine_if_stale(key, disk_entry)
                return None
            self._remember(key, png, disk_entry)
            self._hits += 1
            return disk_entry.model_copy(deep=True)

    def read_png(self, key: str) -> bytes | None:
        """Raw payload for a previously verified entry (transport path)."""
        with self._lock:
            cached = self._mem.get(key)
            if cached is not None:
                self._mem.move_to_end(key)
                return cached[1]
        # The memory entry may have been evicted by another thread between
        # get() and read_png(); validate the disk pair before returning bytes
        # so a corrupted replacement can never reach the transport.
        disk_entry = self._read_meta(key)
        if disk_entry is None:
            return None
        try:
            png = self.png_path(key).read_bytes()
        except OSError:
            return None
        if not self._entry_matches(disk_entry, png, None, None, None, None, None):
            return None
        with self._lock:
            self._remember(key, png, disk_entry)
        return png

    def _read_meta(self, key: str) -> FrameCacheEntry | None:
        path = self.meta_path(key)
        try:
            import json

            raw = json.loads(path.read_text(encoding="utf-8"))
            if raw.get("cache_version") != CACHE_VERSION:
                return None
            entry = FrameCacheEntry(**raw["entry"])
            if str(entry.key) != key:
                return None
            return entry
        except Exception:  # noqa: BLE001 — corrupt sidecar is a miss
            return None

    @staticmethod
    def _meta_matches(entry: FrameCacheEntry,
                      signature: str | None, quality: str | None,
                      width: int | None, height: int | None,
                      project_id: str | None) -> bool:
        if signature is not None and entry.content_signature != signature:
            return False
        if quality is not None and entry.quality != quality:
            return False
        if project_id is not None and entry.project_id != project_id:
            return False
        if width is not None and entry.width != width:
            return False
        if height is not None and entry.height != height:
            return False
        return True

    @classmethod
    def _entry_matches(cls, entry: FrameCacheEntry, png: bytes,
                       signature: str | None, quality: str | None,
                       width: int | None, height: int | None,
                       project_id: str | None) -> bool:
        if not png or len(png) != entry.bytes:
            return False
        if hashlib.sha256(png).hexdigest() != entry.png_sha256:
            return False
        if not cls._meta_matches(entry, signature, quality, width, height, project_id):
            return False
        try:
            with Image.open(io.BytesIO(png)) as im:
                if im.format != "PNG" or im.size != (entry.width, entry.height):
                    return False
                im.load()
            return True
        except Exception:  # noqa: BLE001
            return False

    # -- write -----------------------------------------------------------
    def put(self, key: str, png_bytes: bytes, *, project_id: str,
            revision: int, frame_index: int, quality: str,
            render_backend: str, content_signature: str,
            width: int | None = None, height: int | None = None) -> FrameCacheEntry:
        if not png_bytes:
            raise ValueError("refusing to cache an empty preview PNG")
        if width is not None and height is not None and int(width) > 0 and int(height) > 0:
            # Internal callers (evaluator) already decoded/encoded the PNG and
            # know its dimensions; skip the second full pixel decode in the
            # cache hot path, but still verify framing/CRCs/IDAT/IEND so a
            # corrupt or truncated payload can never be accepted or served
            # from the in-memory tier.
            width, height = int(width), int(height)
            try:
                _validate_png_fast(png_bytes, width, height)
            except _InterlacedPng:
                with Image.open(io.BytesIO(png_bytes)) as im:
                    if im.format != "PNG" or im.size != (width, height):
                        raise ValueError("preview cache only accepts PNG payloads")
                    im.load()
        else:
            with Image.open(io.BytesIO(png_bytes)) as im:
                if im.format != "PNG":
                    raise ValueError("preview cache only accepts PNG payloads")
                width, height = im.size
                im.load()
        entry = FrameCacheEntry(
            key=key, project_id=project_id, revision=int(revision),
            frame_index=int(frame_index), quality=quality, width=width,
            height=height, render_backend=render_backend,
            content_signature=content_signature,
            png_sha256=hashlib.sha256(png_bytes).hexdigest(),
            bytes=len(png_bytes), created_at=time.time())
        with self._lock:
            with self._publish_lock():
                self._atomic_write_bytes(self.png_path(key), png_bytes)
                write_json(self.meta_path(key), {
                    "cache_version": CACHE_VERSION,
                    "entry": entry.model_dump(mode="json"),
                })
                self._remember(key, png_bytes, entry)
                self._maintain()
        return entry.model_copy(deep=True)

    @staticmethod
    def _atomic_write_bytes(final: Path, data: bytes) -> None:
        final.parent.mkdir(parents=True, exist_ok=True)
        tmp = final.with_name(f".{final.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            with tmp.open("wb") as handle:
                handle.write(data)
                handle.flush()
                try:
                    os.fsync(handle.fileno())
                except OSError:
                    pass
            os.replace(tmp, final)
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass

    def _remember(self, key: str, png: bytes, entry: FrameCacheEntry) -> None:
        previous = self._mem.pop(key, None)
        if previous is not None:
            self._mem_bytes = max(0, self._mem_bytes - len(previous[1]))
        if len(png) > self._memory_bytes:
            # A single entry larger than the whole budget is never retained:
            # the byte cap is a hard limit, not a one-entry exception.
            return
        self._mem[key] = (entry, png)
        self._mem_bytes += len(png)
        self._mem.move_to_end(key)
        while (len(self._mem) > self._memory_entries
               or (self._mem_bytes > self._memory_bytes and len(self._mem) > 1)):
            _, (_, dropped) = self._mem.popitem(last=False)
            self._mem_bytes = max(0, self._mem_bytes - len(dropped))

    def _publish_lock(self):
        from vidcraft.storage.locks import file_lock

        return file_lock(self._root / "cache.lock", timeout_s=30.0)

    def _quarantine_if_stale(self, key: str, observed: FrameCacheEntry) -> None:
        """Delete a corrupt pair unless a concurrent publisher replaced it.

        Publishers write the PNG and sidecar under ``_publish_lock``. A
        reader that sees a digest mismatch takes the same lock and re-checks:
        if the sidecar changed or the new pair is valid, this was a
        read-vs-replace race and nothing is deleted.
        """
        with self._publish_lock():
            current = self._read_meta(key)
            if current != observed:
                return
            try:
                png = self.png_path(key).read_bytes()
            except OSError:
                png = b""
            if png and self._entry_matches(current, png, None, None, None, None, None):
                return
            for path in (self.png_path(key), self.meta_path(key)):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass

    # -- maintenance -----------------------------------------------------
    def _iter_meta(self) -> list[tuple[Path, dict]]:
        out: list[tuple[Path, dict]] = []
        for path in self._root.glob("*.json"):
            try:
                import json

                raw = json.loads(path.read_text(encoding="utf-8"))
                if raw.get("cache_version") != CACHE_VERSION or not isinstance(
                        raw.get("entry"), dict):
                    continue
                entry = FrameCacheEntry(**raw["entry"])
                # The sidecar must belong to the file it is named after;
                # otherwise a corrupt/mismatched key could protect the wrong
                # PNG or make quota accounting unreliable.
                if str(entry.key) != path.stem:
                    continue
                out.append((path, raw))
            except Exception:  # noqa: BLE001 — malformed sidecar is ignored
                continue
        return out

    def _quick_scan(self) -> tuple[int, int]:
        """Cheap directory scan for quota checks (caller holds publish lock).

        Returns ``(sidecar_count, referenced_png_bytes)``; removes unreferenced
        PNGs and interrupted ``.*.tmp`` files without parsing sidecars. This
        keeps ``put()`` O(scandir) instead of parsing every sidecar JSON.
        """
        json_stems: set[str] = set()
        pngs: dict[str, int] = {}
        try:
            with os.scandir(self._root) as entries:
                for entry in entries:
                    name = entry.name
                    if name.startswith(".") and name.endswith(".tmp"):
                        try:
                            Path(entry.path).unlink(missing_ok=True)
                        except OSError:
                            pass
                        continue
                    if name.endswith(".json"):
                        json_stems.add(name[:-5])
                    elif name.endswith(".png"):
                        try:
                            pngs[name[:-4]] = int(entry.stat().st_size)
                        except OSError:
                            continue
        except OSError:
            return 0, 0
        total = 0
        for stem, size in pngs.items():
            if stem in json_stems:
                total += size
            else:
                try:
                    (self._root / f"{stem}.png").unlink(missing_ok=True)
                except OSError:
                    pass
        return len(json_stems), total

    def _maintain(self) -> None:
        """Enforce quotas when over budget; skip sidecar parsing otherwise."""
        count, total = self._quick_scan()
        if count > self._max_entries or total > self._max_bytes:
            self._evict()

    def _evict(self) -> None:
        """Evict under the caller's publish lock (see ``put``/invalidate).

        Runs only when a quota is exceeded (or explicitly requested), so the
        expensive sidecar parse/sort is amortized: once over budget the oldest
        batch (10%, capped at 64 entries) is evicted, keeping subsequent puts
        on the cheap scandir path until the cache fills again.
        """
        metas = self._iter_meta()
        known = {path.stem for path, _raw in metas}
        # Malformed sidecars are unreachable; remove them with their pairs.
        for path in self._root.glob("*.json"):
            if path.stem in known:
                continue
            key = path.stem
            dropped = self._mem.pop(key, None)
            if dropped is not None:
                self._mem_bytes = max(0, self._mem_bytes - len(dropped[1]))
            for target in (path, self.png_path(key)):
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    pass
        # A crash between the PNG and sidecar writes leaves an unreferenced
        # PNG; it can never be served and must not grow forever.
        for png in self._root.glob("*.png"):
            if png.stem in known:
                continue
            try:
                png.unlink(missing_ok=True)
            except OSError:
                pass
        # Quota accounting uses actual PNG file sizes (same measure as the
        # quick scan), not self-reported sidecar bytes, so a forged/mismatched
        # sidecar cannot hide disk usage or trigger repeated no-op evictions.
        total = 0
        for path, raw in metas:
            key = path.stem
            try:
                actual = self.png_path(key).stat().st_size
            except OSError:
                actual = int(raw["entry"].get("bytes", 0))
            raw["_actual_bytes"] = actual
            total += actual
        over = total > self._max_bytes or len(metas) > self._max_entries
        if not over:
            return
        # Oldest first by creation time, then path for determinism.
        metas.sort(key=lambda item: (float(item[1]["entry"].get("created_at", 0)),
                                     str(item[0])))
        batch = max(1, min(len(metas) // 10, 64))
        evicted_now = 0
        while metas and (evicted_now < batch
                         or total > self._max_bytes
                         or len(metas) > self._max_entries):
            path, raw = metas.pop(0)
            key = path.stem
            size = int(raw.get("_actual_bytes", raw["entry"].get("bytes", 0)))
            dropped = self._mem.pop(key, None)
            if dropped is not None:
                self._mem_bytes = max(0, self._mem_bytes - len(dropped[1]))
            for target in (self.png_path(key), self.meta_path(key)):
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    pass
            total -= size
            evicted_now += 1
            self._evicted += 1

    def invalidate_project(self, project_id: str) -> int:
        """Explicitly drop every frame for one project (signature misses are
        the normal path; this supports cache hygiene/uninstall)."""
        removed = 0
        with self._lock:
            with self._publish_lock():
                for path, raw in self._iter_meta():
                    entry = raw["entry"]
                    if entry.get("project_id") != project_id:
                        continue
                    key = path.stem
                    dropped = self._mem.pop(key, None)
                    if dropped is not None:
                        self._mem_bytes = max(0, self._mem_bytes - len(dropped[1]))
                    for target in (self.png_path(key), self.meta_path(key)):
                        try:
                            target.unlink(missing_ok=True)
                            removed += 1
                        except OSError:
                            pass
                self._evict()
        return removed

    def stats(self, project_id: str | None = None) -> FrameCacheStats:
        with self._lock:
            metas = self._iter_meta()
            total = 0
            for path, raw in metas:
                try:
                    total += self.png_path(path.stem).stat().st_size
                except OSError:
                    total += int(raw["entry"].get("bytes", 0))
            per_project = 0
            if project_id is not None:
                per_project = sum(
                    1 for _, raw in metas
                    if raw["entry"].get("project_id") == project_id)
            return FrameCacheStats(
                entries=len(metas), bytes=total, max_bytes=self._max_bytes,
                max_entries=self._max_entries,
                memory_entries=len(self._mem), hits=self._hits,
                misses=self._misses, invalid=self._invalid,
                evicted=self._evicted, project_entries=per_project)

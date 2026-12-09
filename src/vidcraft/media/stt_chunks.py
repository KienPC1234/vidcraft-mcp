"""Resume CPU Whisper transcription from verified, bounded source windows."""
from __future__ import annotations

import hashlib
import json
import shutil
from importlib.metadata import PackageNotFoundError, version
from os import stat_result
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from vidcraft.ai.options import SttOptions, SttSourceRange
from vidcraft.domain.errors import err
from vidcraft.media.stt import _decode_stt, _local_model_path, lang_tag
from vidcraft.media.transcripts import MAX_CUES
from vidcraft.settings import Settings
from vidcraft.storage.atomic import write_bytes
from vidcraft.storage.jobs import JobContext

_CORE_MS = 56_000
_CONTEXT_MS = 2_000
_MAX_REPORT_BYTES = 256 * 1024
_ALGORITHM_VERSION = 1
_REQUIRED_MODEL_FILES = ("model.bin", "tokenizer.json", "config.json")
_OPTIONAL_MODEL_FILES = ("vocabulary.json", "vocabulary.txt", "preprocessor_config.json")


class _Word(BaseModel):
    model_config = ConfigDict(frozen=True)

    start_ms: int = Field(ge=0, strict=True)
    end_ms: int = Field(gt=0, strict=True)
    text: str = Field(min_length=1, max_length=1000)


class _Cue(_Word):
    words: tuple[_Word, ...] = Field(default=(), max_length=500)
    avg_logprob: float | None = None
    no_speech_prob: float | None = None
    compression_ratio: float | None = None
    review_flags: tuple[str, ...] = Field(default=(), max_length=10)


class _Checkpoint(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str
    window: SttSourceRange
    cues: tuple[_Cue, ...] = Field(max_length=MAX_CUES)
    detected: str = Field(max_length=35)
    language_probability: float | None = Field(default=None, ge=0, le=1)


def _stamp(value: stat_result) -> tuple[int, ...]:
    return value.st_size, value.st_mtime_ns, value.st_ctime_ns, value.st_dev, value.st_ino


def _check(ctx: JobContext | None) -> None:
    if ctx is not None:
        ctx.check()


def _digest(path: Path, ctx: JobContext | None) -> str:
    result = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            _check(ctx)
            result.update(block)
    return result.hexdigest()


def _read_checkpoint(path: Path, key: str, window: SttSourceRange) -> _Checkpoint | None:
    try:
        with path.open("rb") as stream:
            data = stream.read(_MAX_REPORT_BYTES + 1)
    except FileNotFoundError:
        return None
    try:
        if len(data) > _MAX_REPORT_BYTES:
            raise ValueError
        saved = _Checkpoint.model_validate_json(data)
        if saved.key != key or saved.window != window or any(
            not window.start_ms <= cue.start_ms < cue.end_ms <= window.end_ms
            or any(not cue.start_ms <= word.start_ms < word.end_ms <= cue.end_ms for word in cue.words)
            for cue in saved.cues
        ):
            raise ValueError
    except ValueError as exc:
        raise err("POLICY", "A transcription checkpoint failed validation",
                  suggestions=[{"action": "clear rebuildable project cache and retry"}]) from exc
    return saved


def _model_identity(s: Settings, opts: SttOptions, allow_registered_path: bool,
                    ctx: JobContext | None) -> tuple[Path, dict[Path, tuple[int, ...] | None], str, tuple[str, ...]]:
    try:
        from faster_whisper.utils import available_models

        runtimes = tuple(version(package) for package in ("faster-whisper", "ctranslate2", "numpy", "soundfile"))
    except (ImportError, PackageNotFoundError) as exc:
        raise err("NEEDS_EXTRA", "Chunked transcription needs the optional faster-whisper runtime") from exc
    want = opts.model or s.whisper_model or "tiny"
    if not allow_registered_path and (want not in available_models() or Path(want).is_dir()):
        raise err("POLICY", "Use a cached Whisper model name or a host-registered STT preset")
    folder = _local_model_path(want)
    files = [folder / name for name in (*_REQUIRED_MODEL_FILES, *_OPTIONAL_MODEL_FILES)]
    stamps = {path: _stamp(path.stat()) if path.is_file() else None for path in files}
    if any(stamps[folder / name] is None for name in _REQUIRED_MODEL_FILES):
        raise err("NEEDS_MODEL", "Chunked transcription requires a complete local Whisper checkpoint")
    model_hash = hashlib.sha256()
    for path, stamp in stamps.items():
        if stamp is not None:
            model_hash.update(f"{path.name}:{_digest(path, ctx)}\n".encode("ascii"))
    return folder, stamps, model_hash.hexdigest(), runtimes


def _ensure_current(source: Path, source_stat: stat_result, stamps: dict[Path, tuple[int, ...] | None]) -> None:
    try:
        stable = (_stamp(source.stat()) == _stamp(source_stat)
                  and all((_stamp(path.stat()) if path.is_file() else None) == stamp for path, stamp in stamps.items()))
    except OSError:
        stable = False
    if not stable:
        raise err("CONFLICT", "The source, model, or FFmpeg binary changed during analysis")


def _tag_window_cues(cues: tuple[_Cue, ...], start: int, end: int,
                        duration: int, language: str, index: int) -> list[dict]:
    rows: list[dict] = []
    for cue in cues:
        row = cue.model_dump(mode="json", exclude_none=True)
        row["lang"] = language
        row["_chunk"] = index
        row["_owner"] = (cue.start_ms + cue.end_ms) // (2 * _CORE_MS)
        if (row["_owner"] != index or (start > 0 and cue.start_ms < start + _CONTEXT_MS)
                or (end < duration and cue.end_ms > end - _CONTEXT_MS)):
            row["review_flags"].append("chunk_boundary")
        rows.append(row)
    return rows


def _reconcile(rows: list[dict]) -> list[dict]:
    """Prefer midpoint ownership and retain unmatched, reviewable context cues."""
    by_window: dict[int, list[dict]] = {}
    for row in rows:
        if row["_chunk"] == row["_owner"]:
            by_window.setdefault(row["_chunk"], []).append(row)
    for row in rows:
        if row["_chunk"] == row["_owner"]:
            continue
        # Timestamp shifts can put both matching decodes into the other
        # window. Retain a context candidate if its owner has no competing
        # cue with a substantially overlapping source interval.
        for incumbent in by_window.get(row["_owner"], ()):
            if _substantial_overlap(row, incumbent):
                break
        else:
            by_window.setdefault(row["_chunk"], []).append(row)
            continue
        if "chunk_boundary" not in incumbent["review_flags"]:
            incumbent["review_flags"].append("chunk_boundary")

    merged: list[dict] = []
    selected = [row for window in by_window.values() for row in window]
    for row in sorted(selected, key=lambda item: (item["start_ms"], item["end_ms"])):
        prev = merged[-1] if merged else None
        if (prev is not None and row["_chunk"] != prev["_chunk"]
                and row["start_ms"] < prev["end_ms"]):
            same_text = " ".join(row["text"].casefold().split()) == " ".join(prev["text"].casefold().split())
            if same_text and _substantial_overlap(row, prev):
                if len(row["words"]) > len(prev["words"]):
                    merged[-1] = row
                continue
            for conflicted in (prev, row):
                if "chunk_boundary" not in conflicted["review_flags"]:
                    conflicted["review_flags"].append("chunk_boundary")
        merged.append(row)
    for row in merged:
        row.pop("_chunk")
        row.pop("_owner")
    return merged


def _substantial_overlap(left: dict, right: dict) -> bool:
    overlap = min(left["end_ms"], right["end_ms"]) - max(left["start_ms"], right["start_ms"])
    shortest = min(left["end_ms"] - left["start_ms"], right["end_ms"] - right["start_ms"])
    return 2 * overlap >= shortest


def transcribe_chunks(s: Settings, project_id: str, asset_id: str, source: Path, source_stat: stat_result,
                      source_sha: str, duration_ms: int, opts: SttOptions, engine: str, *,
                      allow_registered_path: bool, ctx: JobContext | None) -> dict:
    if (engine != "faster-whisper" or opts.device not in ("auto", "cpu")
            or opts.compute_type not in ("", "auto", "int8") or opts.temperature != 0 or opts.binary):
        raise err("UNSUPPORTED", "Chunked transcription uses faster-whisper CPU int8 at temperature zero")
    if not 0 < duration_ms <= 3_600_000:
        raise err("SCHEMA", "Chunked transcription needs a source duration from 1 ms through one hour")
    if not source_sha or _digest(source, ctx) != source_sha:
        raise err("CONFLICT", "The source does not match its ingested digest",
                  location={"asset_id": asset_id})
    folder, stamps, model_sha, runtimes = _model_identity(s, opts, allow_registered_path, ctx)
    binary = shutil.which(s.ffmpeg_bin)
    if binary is None:
        raise err("NEEDS_BINARY", "Chunked transcription needs the configured FFmpeg binary")
    binary_path = Path(binary)
    stamps[binary_path] = _stamp(binary_path.stat())
    binary_digest = _digest(binary_path, ctx)
    _ensure_current(source, source_stat, stamps)
    opts = opts.model_copy(update={"backend": "faster-whisper", "device": "cpu", "compute_type": "int8",
                                   "model": str(folder), "max_sec": 60.0, "vad_separate_windows": True})
    identity = (source_sha, model_sha, runtimes, binary_digest, duration_ms,
                opts.model_dump(exclude={"model", "max_sec", "binary"}), _ALGORITHM_VERSION)
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    project_root = s.project_dir(project_id).resolve()
    cache = project_root / "renders" / "cache" / "stt" / key
    if not project_root.is_relative_to(s.data_dir.resolve()) or cache.resolve() != cache:
        raise err("POLICY", "Transcript checkpoint storage must stay inside the project")

    cues: list[dict] = []
    per_chunk: list[dict] = []
    reused = 0
    total = (duration_ms + _CORE_MS - 1) // _CORE_MS
    for index, start in enumerate(range(0, duration_ms, _CORE_MS)):
        _check(ctx)
        if ctx is not None:
            ctx.progress("transcribing_chunks", index, total)
            ctx.check()
        end = min(start + _CORE_MS, duration_ms)
        window = SttSourceRange(start_ms=max(0, start - _CONTEXT_MS),
                                end_ms=min(duration_ms, end + _CONTEXT_MS))
        checkpoint = cache / f"{index:03d}.json"
        if checkpoint.is_symlink() or (checkpoint.exists() and not checkpoint.is_file()):
            raise err("POLICY", "A transcript checkpoint must be a regular file")
        saved = _read_checkpoint(checkpoint, key, window)
        if saved is None:
            result = _decode_stt(s, source, opts, window, ctx, report_progress=False)
            _ensure_current(source, source_stat, stamps)
            saved = _Checkpoint(key=key, window=window, cues=result["cues"],
                                detected=result.get("detected", ""),
                                language_probability=result.get("language_probability"))
            payload = saved.model_dump_json().encode("utf-8")
            if len(payload) > _MAX_REPORT_BYTES:
                raise err("SCHEMA", "A transcription chunk exceeded the checkpoint size limit")
            _check(ctx)
            write_bytes(checkpoint, payload)
        else:
            reused += 1
        detected = lang_tag(saved.detected)
        language = "mul" if opts.mixed_language else lang_tag(opts.language, detected)
        candidates = _tag_window_cues(saved.cues, start, end, duration_ms, language, index)
        cues.extend(candidates)
        per_chunk.append({"start_ms": start, "end_ms": end, "decoded_cues": len(candidates),
                          "detected_language": detected, "language_probability": saved.language_probability})
        if len(cues) > MAX_CUES:
            raise err("SCHEMA", "The chunked transcript exceeded the attachment cue limit")
    _check(ctx)
    _ensure_current(source, source_stat, stamps)
    if ctx is not None:
        ctx.progress("transcribing_chunks", total, total)
    cues = _reconcile(cues)
    languages = {cue["lang"] for cue in cues}
    language = lang_tag(opts.language) if not languages else languages.pop() if len(languages) == 1 else "mul"
    return {"source_sha256": source_sha, "asset_id": asset_id, "task": opts.task, "engine": engine,
            "model": f"faster-whisper:{model_sha}", "backend": "cpu", "language": language,
            "language_mode": "mixed" if opts.mixed_language else ("hint" if opts.language else "auto"),
            "chunks": per_chunk, "chunks_reused": reused, "cues": cues,
            "words": sum(len(cue["words"]) for cue in cues),
            "note": "Chunked machine transcript; review segment boundaries and word timing before captioning."}

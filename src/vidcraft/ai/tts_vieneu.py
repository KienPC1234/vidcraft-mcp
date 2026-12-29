"""Opt-in VieNeu v3 Turbo CPU synthesis from an explicitly provisioned cache."""
from __future__ import annotations

import atexit
import contextlib
import hashlib
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import unicodedata
import wave
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from vidcraft.ai.tts import TtsCapabilities, TtsRequest, TtsSpan, TtsVoice
from vidcraft.domain.errors import DomainError, err
from vidcraft.platforms import process_rss_mb, replace_file
from vidcraft.storage.locks import file_lock
from vidcraft.storage.store import sha256_file

try:
    from vidcraft.platforms.windows import WindowsJobObject
except Exception:  # noqa: BLE001
    WindowsJobObject = None  # type: ignore[assignment,misc]

_MODEL_REVISION = "61b85e3d937fbbacb387714180e8182823512523"
_CODEC_REVISION = "ceff0d0749bfb3fa2d61149794ec6feef0d1e1ae"
_SDK_VERSION = "3.8.3"
_MODEL_DIR = "models--pnnbao-ump--VieNeu-TTS-v3-Turbo"
_CODEC_DIR = "models--OpenMOSS-Team--MOSS-Audio-Tokenizer-Nano-ONNX"
_MAX_PENDING = 4
_DEFAULT_TIMEOUT_SEC = 180
_DEFAULT_IDLE_SEC = 180.0
_DEFAULT_THREADS = 2
_DEFAULT_MAX_RSS_MB = 3072
_TTS_CACHE_VERSION = "1"
_MAX_WAV_BYTES = 64 * 1024 * 1024
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_APPROVED_VOICES: dict[str, str] = {"minh-quan": "Minh Quân"}
_CUSTOM_VOICE_ATTRS = ("voice_path", "voice_file", "ref_audio", "reference_audio", "speaker_wav", "prompt_audio")
_CREATE_NO_WINDOW = 0x08000000
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_ORIG_SUBPROCESS_RUN = subprocess.run

_MODEL_HASHES = {
    "config.json": "17d89d414ee302a82db7b330bf57b4cdf8541569392119c81f552178cafcb79b",
    "tokenizer.json": "6cc6bcbe380b8c37bd9f2514e37c5dfa3e00e122c6e3125dae5c4afe48e39158",
    "vieneu_acoustic_cached.onnx": "f631e3387c788c3d8b9a5ac5df94952af5bc4c4d1049ff8a751e76a246fff2d4",
    "vieneu_backbone_shared.data": "c7c072193db33d0542457e2612c7272c44c4279d1cafaf0aa4c379964911db2f",
    "vieneu_decode_step.onnx": "bedc379cea61ea5d616312750d95ad3924e055856662d19187a889a5edc24ceb",
    "vieneu_prefill.onnx": "27f8b064f6b57b5448e95d095f1959588c005d614678045c2b97ecccf3b7a0f7",
    "vieneu_v3_heads.npz": "fb22484baa424bbb775133a6e5f0d00d6299b2b256fbe3312a864b85b9aed01e",
}
_CODEC_HASHES = {
    "codec_browser_onnx_meta.json": "3e291c883bb7d11ff2fe8e964e3e495519760358859f35c951254c7741592731",
    "moss_audio_tokenizer_decode_full.onnx": "0fbbafe3fd4afa2a019af5c5ced204af6e2d1db044fa40f021525d2aee95b4ac",
    "moss_audio_tokenizer_decode_shared.data": "e69d52e0f4e84ca27850557ee54face46632d3a5a16c89bd246c7c408466dcad",
    "moss_audio_tokenizer_decode_step.onnx": "9527c86a29e1837edec1f74db57d5eeaadb3a715af3382703566460afed25855",
    "moss_audio_tokenizer_encode.data": "aa751265b2bab2887eac224484546b194875aa7494b607115439b3dc6b228a2c",
    "moss_audio_tokenizer_encode.onnx": "eadea4a645abdcf98714c7aead122ee2ce7da6e080f9f80b977cd1ca8e19473a",
}
_CAPABILITIES = TtsCapabilities(
    voices=(TtsVoice(id="minh-quan", lang="vi", label="Minh Quân (VieNeu bilingual preset)"),),
    locales=("vi", "vi-VN", "en", "en-US"),
    model="pnnbao-ump/VieNeu-TTS-v3-Turbo",
    license="Apache-2.0",
    source_url=f"https://huggingface.co/pnnbao-ump/VieNeu-TTS-v3-Turbo/tree/{_MODEL_REVISION}",
    redistribution="Model, codec and preset are separately provisioned under Apache-2.0",
    sample_rates=(48000,),
    device="cpu",
    code_switching="automatic",
    quality="experimental",
)

# Kept in an isolated worker because inference loads native libraries and may time out.
# Python isolated mode imports only from the configured interpreter's installation.
_CHECK_SDK = """
import sys
from importlib.metadata import PackageNotFoundError, version

try:
    compatible = version("vieneu") == sys.argv[1] and version("sea-g2p") == "0.10.0"
except PackageNotFoundError:
    compatible = False
if not compatible:
    sys.exit(2)
"""

_WORKER_PREAMBLE = _CHECK_SDK + r"""
import json
import logging
import os
import random
from pathlib import Path

logging.disable(logging.CRITICAL)
import numpy as np
import huggingface_hub
import onnxruntime
import soundfile as sf

codec_root = Path(sys.argv[3])
codec_files = frozenset(json.loads(sys.argv[4]))

# The pinned SDK exposes the graph directory but resolves the codec through
# Hugging Face. Resolve that call strictly from the verified codec snapshot.
def local_codec(repo_id, filename, **kwargs):
    if repo_id != "OpenMOSS-Team/MOSS-Audio-Tokenizer-Nano-ONNX" or filename not in codec_files:
        raise FileNotFoundError("VieNeu requested an unapproved model artifact")
    return str(codec_root / filename)

huggingface_hub.hf_hub_download = local_codec
from vieneu import Vieneu
"""

_ONESHOT_WORKER = _WORKER_PREAMBLE + r"""
text = json.load(sys.stdin)
output = Path(sys.argv[5])
engine = Vieneu(mode="v3turbo", backend="onnx", device="cpu", threads=2,
                backbone_repo=str(output.parent), onnx_dir=sys.argv[2])
random.seed(0)
np.random.seed(0)
audio = engine.infer(text, voice="Minh Quân", max_chars=180, batch_size=1)
if engine.sample_rate != 48000 or audio.ndim != 1 or not 0 < len(audio) <= 48000 * 300:
    sys.exit(3)
if not np.isfinite(audio).all() or not np.any(audio):
    sys.exit(3)
sf.write(str(output), audio, 48000, subtype="PCM_16")
output.with_suffix(".version").write_text(onnxruntime.__version__, encoding="ascii")
"""

_WARM_WORKER_SCRIPT = _WORKER_PREAMBLE + r"""
# Preserve fd 1 strictly for JSON-line protocol responses; route any stray prints to stderr.
_proto_fd = os.dup(sys.stdout.fileno())
os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
_proto_out = os.fdopen(_proto_fd, "w", encoding="utf-8", buffering=1)
sys.stdout = sys.stderr

def _emit(payload):
    _proto_out.write(json.dumps(payload, ensure_ascii=True) + "\n")
    _proto_out.flush()

model_dir = Path(sys.argv[2])
model_rev = sys.argv[5]
codec_rev = sys.argv[6]
threads = int(sys.argv[7])
staging_root = Path(sys.argv[8]).resolve()

if not model_dir.is_dir() or not codec_root.is_dir():
    sys.exit(3)
for fname in codec_files:
    if not (codec_root / fname).is_file():
        sys.exit(3)

engine = Vieneu(
    mode="v3turbo",
    backend="onnx",
    device="cpu",
    threads=threads,
    backbone_repo=str(staging_root),
    onnx_dir=str(model_dir),
)

_emit({
    "ready": True,
    "runtime": onnxruntime.__version__,
    "model_revision": model_rev,
    "codec_revision": codec_rev,
})

for raw_line in sys.stdin:
    line = raw_line.strip()
    if not line:
        continue
    try:
        req = json.loads(line)
    except ValueError:
        _emit({"ok": False, "error": "invalid_json"})
        continue
    if not isinstance(req, dict):
        _emit({"ok": False, "error": "invalid_request"})
        continue
    op = req.get("op")
    if op == "ping":
        _emit({"ok": True})
    elif op == "shutdown":
        _emit({"ok": True})
        break
    elif op == "synthesize":
        text = req.get("text")
        output = req.get("output")
        voice = req.get("voice", "Minh Quân")
        if (
            not isinstance(text, str)
            or not text.strip()
            or not isinstance(output, str)
            or not isinstance(voice, str)
            or voice != "Minh Quân"
        ):
            _emit({"ok": False, "error": "invalid_synthesize_params"})
            continue
        try:
            out_path = Path(output).resolve()
            if not out_path.is_relative_to(staging_root) or out_path.suffix.lower() != ".wav" or out_path.is_symlink():
                _emit({"ok": False, "error": "invalid_output_path"})
                continue
            random.seed(0)
            np.random.seed(0)
            audio = engine.infer(text, voice=voice, max_chars=180, batch_size=1)
            n_samples = int(len(audio))
            if engine.sample_rate != 48000 or audio.ndim != 1 or not 0 < n_samples <= 48000 * 300:
                _emit({"ok": False, "error": "invalid_audio_shape"})
                continue
            if not np.isfinite(audio).all() or not np.any(audio):
                _emit({"ok": False, "error": "invalid_audio_values"})
                continue
            sf.write(str(out_path), audio, 48000, subtype="PCM_16")
            del audio
            _emit({"ok": True, "samples": n_samples})
        except Exception:
            _emit({"ok": False, "error": "inference_failed"})
    else:
        _emit({"ok": False, "error": "unsupported_op"})
"""

_SDK_CACHE_LOCK = threading.Lock()
_SDK_AVAILABILITY_CACHE: dict[tuple[str, int], bool] = {}


class _WorkerCancelled(Exception):
    pass


class _WorkerTimedOut(Exception):
    pass


class _WorkerMemoryExceeded(Exception):
    def __init__(self, rss_mb: float) -> None:
        super().__init__(f"worker RSS {rss_mb:.1f} MiB exceeded limit")
        self.rss_mb = rss_mb


class _WorkerCrashed(Exception):
    pass


def _timeout_sec() -> int:
    raw = os.environ.get("VIDCRAFT_VIENEU_TIMEOUT_SEC", "").strip()
    if not raw:
        return _DEFAULT_TIMEOUT_SEC
    try:
        return max(5, min(600, int(raw)))
    except ValueError:
        return _DEFAULT_TIMEOUT_SEC


def _idle_sec() -> float:
    raw = os.environ.get("VIDCRAFT_VIENEU_IDLE_SEC", "").strip()
    if not raw:
        return _DEFAULT_IDLE_SEC
    try:
        return max(0.0, float(raw))
    except ValueError:
        return _DEFAULT_IDLE_SEC


def _max_rss_mb() -> int | None:
    raw = ""
    for env_name in ("VIDCRAFT_VIENEU_MAX_RSS_MB", "VIDCRAFT_VIENEU_MAX_MB"):
        candidate = os.environ.get(env_name, "").strip()
        if candidate:
            raw = candidate
            break
    if not raw:
        return _DEFAULT_MAX_RSS_MB
    try:
        val = int(raw)
    except ValueError:
        return _DEFAULT_MAX_RSS_MB
    return val if val > 0 else None


def tts_cache_enabled() -> bool:
    raw = os.environ.get("VIDCRAFT_TTS_CACHE", "").strip().lower()
    if not raw:
        return True
    return raw not in {"0", "false", "no", "off"}


def _threads() -> int:
    raw = os.environ.get("VIDCRAFT_VIENEU_THREADS", "").strip()
    if not raw:
        return _DEFAULT_THREADS
    try:
        return max(1, min(16, int(raw)))
    except ValueError:
        return _DEFAULT_THREADS


def _installation() -> tuple[Path, Path] | None:
    python = Path(os.environ.get("VIDCRAFT_VIENEU_PYTHON", ""))
    cache = Path(os.environ.get("VIDCRAFT_VIENEU_HUB_CACHE", ""))
    if not (python.is_absolute() and python.is_file() and cache.is_absolute() and cache.is_dir()):
        return None
    model, codec = _checkpoints(cache)
    if not all((root / name).is_file() for root, hashes in (
        (model, _MODEL_HASHES), (codec, _CODEC_HASHES),
    ) for name in hashes):
        return None
    return python, cache.resolve()


def _checkpoints(cache: Path) -> tuple[Path, Path]:
    return (cache / _MODEL_DIR / "snapshots" / _MODEL_REVISION / "onnx_update",
            cache / _CODEC_DIR / "snapshots" / _CODEC_REVISION)


def _stat_checkpoints(
    cache: Path,
    model: Path,
    codec: Path,
) -> dict[tuple[str, str], tuple[str, int, int]]:
    stamps: dict[tuple[str, str], tuple[str, int, int]] = {}
    for kind, root, hashes in (("model", model, _MODEL_HASHES), ("codec", codec, _CODEC_HASHES)):
        for name in hashes:
            try:
                source = (root / name).resolve(strict=True)
                if not source.is_relative_to(cache) or not source.is_file():
                    raise ValueError
                st = source.stat()
            except (OSError, ValueError, RuntimeError) as exc:
                raise err("POLICY", "A VieNeu checkpoint file did not match the pinned release",
                          location={"artifact": name}) from exc
            stamps[(kind, name)] = (str(source), st.st_size, st.st_mtime_ns)
    return stamps


def _verify_checkpoint(cache: Path, root: Path, hashes: dict[str, str]) -> None:
    for name, expected in hashes.items():
        try:
            source = (root / name).resolve(strict=True)
            if not source.is_relative_to(cache) or not source.is_file() or sha256_file(source) != expected:
                raise ValueError
        except (OSError, ValueError, RuntimeError) as exc:
            raise err("POLICY", "A VieNeu checkpoint file did not match the pinned release",
                      location={"artifact": name}) from exc


def _verify_all_checkpoints(
    cache: Path,
    model: Path,
    codec: Path,
) -> dict[tuple[str, str], tuple[str, int, int]]:
    _verify_checkpoint(cache, model, _MODEL_HASHES)
    _verify_checkpoint(cache, codec, _CODEC_HASHES)
    return _stat_checkpoints(cache, model, codec)


def _worker_env() -> dict[str, str]:
    return {name: os.environ[name] for name in ("SystemRoot", "WINDIR") if name in os.environ}


def _sdk_available(python: Path) -> bool:
    try:
        st = python.stat()
    except OSError:
        return False
    cache_key = (str(python), st.st_mtime_ns)
    with _SDK_CACHE_LOCK:
        cached = _SDK_AVAILABILITY_CACHE.get(cache_key)
    if cached is not None:
        return cached
    try:
        subprocess.run(
            [str(python), "-I", "-c", _CHECK_SDK, _SDK_VERSION],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=5, env=_worker_env(), check=True,
        )
        ok = True
    except (OSError, subprocess.SubprocessError):
        ok = False
    with _SDK_CACHE_LOCK:
        _SDK_AVAILABILITY_CACHE[cache_key] = ok
    return ok


def _join_spans(spans: tuple[TtsSpan, ...]) -> str:
    """Prevent the automatic G2P frontend joining words across a language change."""
    pieces = [spans[0].text]
    for before, after in zip(spans, spans[1:]):
        left, right = before.text[-1], after.text[0]
        if (before.lang.split("-", 1)[0] != after.lang.split("-", 1)[0]
                and (left.isalnum() or unicodedata.category(left).startswith("M"))
                and right.isalnum()):
            pieces.append(" ")
        pieces.append(after.text)
    return "".join(pieces)


def _validate_runtime_version(runtime: Any) -> str:
    if not isinstance(runtime, str):
        raise ValueError("invalid runtime version")
    if not 0 < len(runtime) <= 32 or not all(part.isdecimal() for part in runtime.split(".")):
        raise ValueError("invalid runtime version")
    return runtime


def _resolve_approved_voice(request: Any) -> str:
    for attr in _CUSTOM_VOICE_ATTRS:
        if getattr(request, attr, None):
            raise err(
                "POLICY",
                "Custom voice files are not permitted for VieNeu synthesis",
                location={"field": attr},
            )
    voice_id = getattr(request, "voice_id", None)
    if not isinstance(voice_id, str) or not voice_id.strip():
        raise err("SCHEMA", "Voice identifier must be a non-empty preset identifier")
    if "/" in voice_id or "\\" in voice_id or ".." in voice_id or Path(voice_id).is_absolute():
        raise err(
            "POLICY",
            "Arbitrary voice file paths are not permitted; use an approved preset",
            location={"voice_id": voice_id},
        )
    preset = _APPROVED_VOICES.get(voice_id)
    if preset is None:
        raise err(
            "POLICY",
            "Voice is not an approved VieNeu preset",
            location={"voice_id": voice_id},
            details={"approved_voices": sorted(_APPROVED_VOICES)},
        )
    return preset


def verify_pcm16_wav(
    wav_path: Path,
    *,
    expected_sample_rate: int | None = None,
) -> tuple[int, int, int, str]:
    """Validate a non-empty PCM16 WAV file and return (samples, rate, channels, sha256)."""
    if wav_path.is_symlink() or not wav_path.is_file():
        raise ValueError("WAV path is not a regular file")
    size = wav_path.stat().st_size
    if not 0 < size <= _MAX_WAV_BYTES:
        raise ValueError("WAV size exceeds limits")
    with wave.open(str(wav_path), "rb") as reader:
        samples = reader.getnframes()
        rate = reader.getframerate()
        channels = reader.getnchannels()
        sampwidth = reader.getsampwidth()
        comptype = reader.getcomptype()
        if (
            sampwidth != 2
            or comptype != "NONE"
            or samples <= 0
            or rate <= 0
            or channels not in (1, 2)
        ):
            raise ValueError("invalid PCM16 WAV header")
        if expected_sample_rate is not None and rate != expected_sample_rate:
            raise ValueError("unexpected WAV sample rate")
        expected_pcm_bytes = samples * channels * sampwidth
        if expected_pcm_bytes > _MAX_WAV_BYTES or size < 44 + expected_pcm_bytes:
            raise ValueError("truncated PCM16 WAV payload")
        remaining = samples
        while remaining:
            frames = min(65_536, remaining)
            chunk = reader.readframes(frames)
            if len(chunk) != frames * channels * sampwidth:
                raise ValueError("truncated WAV frames")
            remaining -= frames
    return samples, rate, channels, sha256_file(wav_path)


def compute_lexicon_digest(
    lexicon: tuple[Any, ...],
    *,
    rate: float = 1.0,
    span_langs: tuple[str, ...] = (),
) -> str:
    """Compute a deterministic SHA-256 digest for approved pronunciation rules and prosody."""
    approved_entries = []
    for entry in lexicon:
        if not getattr(entry, "approved", False):
            continue
        approved_entries.append({
            "id": str(getattr(entry, "id", "")),
            "version": int(getattr(entry, "version", 1)),
            "term": unicodedata.normalize("NFC", str(getattr(entry, "term", ""))),
            "reading": unicodedata.normalize("NFC", str(getattr(entry, "reading", ""))),
            "lang": str(getattr(entry, "lang", "")),
            "voice_id": getattr(entry, "voice_id", None),
        })
    approved_entries.sort(
        key=lambda item: (item["lang"], item["voice_id"] or "", item["id"], item["version"]),
    )
    payload = json.dumps(
        {
            "entries": approved_entries,
            "rate": float(rate),
            "span_langs": list(span_langs),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def compute_tts_cache_key(
    *,
    cache_version: str = _TTS_CACHE_VERSION,
    backend_id: str,
    model_revision: str,
    codec_revision: str,
    voice_id: str,
    normalized_text: str,
    sample_rate: int,
    lexicon_digest: str,
) -> str:
    """Build the content-addressed SHA-256 cache key for synthesized speech."""
    payload = json.dumps(
        [
            cache_version,
            backend_id,
            model_revision,
            codec_revision,
            voice_id,
            unicodedata.normalize("NFC", normalized_text),
            int(sample_rate),
            lexicon_digest,
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True)
class CachedTtsEntry:
    key: str
    wav_path: Path
    meta_path: Path
    sha256: str
    samples: int
    sample_rate: int
    channels: int
    backend: str
    model: str
    model_version: str


class TtsDiskCache:
    """Content-addressed, atomically published disk cache for verified PCM16 WAVs."""

    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = cache_dir
        self._lock = threading.Lock()

    def _entry_paths(self, key: str) -> tuple[Path, Path]:
        if not _HEX64_RE.fullmatch(key):
            raise ValueError("invalid TTS cache key")
        return self.cache_dir / f"{key}.wav", self.cache_dir / f"{key}.meta.json"

    def _purge_corrupt(self, wav_path: Path, meta_path: Path) -> None:
        for path in (wav_path, meta_path):
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)

    def _cache_lock(self):
        return file_lock(self.cache_dir / ".tts-cache.lock")

    @staticmethod
    def _is_strict_int(value: Any) -> bool:
        return isinstance(value, int) and not isinstance(value, bool)

    def get(
        self,
        key: str,
        *,
        expected_sample_rate: int | None = None,
    ) -> CachedTtsEntry | None:
        try:
            wav_path, meta_path = self._entry_paths(key)
        except ValueError:
            return None
        if not self.cache_dir.is_dir():
            return None
        with self._lock, self._cache_lock():
            if wav_path.is_symlink() or meta_path.is_symlink():
                self._purge_corrupt(wav_path, meta_path)
                return None
            has_wav = wav_path.is_file()
            has_meta = meta_path.is_file()
            if not (has_wav and has_meta):
                if has_wav or has_meta or wav_path.exists() or meta_path.exists():
                    self._purge_corrupt(wav_path, meta_path)
                return None
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                if not isinstance(meta, dict):
                    raise ValueError("invalid meta payload")
                if meta.get("cache_version") != _TTS_CACHE_VERSION or meta.get("key") != key:
                    raise ValueError("cache metadata version/key mismatch")
                wav_sha = meta.get("wav_sha256")
                if not isinstance(wav_sha, str) or not _HEX64_RE.fullmatch(wav_sha):
                    raise ValueError("invalid wav_sha256")
                meta_rate = meta.get("sample_rate")
                meta_samples = meta.get("samples")
                meta_channels = meta.get("channels")
                backend = meta.get("backend")
                model = meta.get("model")
                model_version = meta.get("model_version")
                if (
                    not self._is_strict_int(meta_rate)
                    or not self._is_strict_int(meta_samples)
                    or not self._is_strict_int(meta_channels)
                    or not isinstance(backend, str)
                    or not isinstance(model, str)
                    or not isinstance(model_version, str)
                ):
                    raise ValueError("incomplete metadata fields")
                if expected_sample_rate is not None and meta_rate != expected_sample_rate:
                    raise ValueError("sample rate mismatch")
                samples, rate, channels, actual_sha = verify_pcm16_wav(
                    wav_path,
                    expected_sample_rate=meta_rate,
                )
                if (samples, rate, channels, actual_sha) != (meta_samples, meta_rate, meta_channels, wav_sha):
                    raise ValueError("cached WAV does not match metadata digest")
            except (OSError, ValueError, wave.Error, EOFError):
                self._purge_corrupt(wav_path, meta_path)
                return None
            return CachedTtsEntry(
                key=key,
                wav_path=wav_path,
                meta_path=meta_path,
                sha256=actual_sha,
                samples=samples,
                sample_rate=rate,
                channels=channels,
                backend=backend,
                model=model,
                model_version=model_version,
            )

    def put(
        self,
        key: str,
        source_wav: Path,
        *,
        backend: str,
        model: str,
        model_version: str,
        model_revision: str,
        codec_revision: str,
        voice_id: str,
        sample_rate: int,
        lexicon_digest: str,
    ) -> CachedTtsEntry:
        wav_path, meta_path = self._entry_paths(key)
        with self._lock:
            self.cache_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
            with self._cache_lock():
                nonce = uuid4().hex
                tmp_wav = self.cache_dir / f".{key}.{nonce}.wav.tmp"
                tmp_meta = self.cache_dir / f".{key}.{nonce}.meta.json.tmp"
                try:
                    shutil.copyfile(source_wav, tmp_wav)
                    samples, rate_hz, channels, wav_sha256 = verify_pcm16_wav(
                        tmp_wav,
                        expected_sample_rate=sample_rate,
                    )
                    meta_payload = {
                        "cache_version": _TTS_CACHE_VERSION,
                        "key": key,
                        "backend": backend,
                        "model": model,
                        "model_version": model_version,
                        "model_revision": model_revision,
                        "codec_revision": codec_revision,
                        "voice_id": voice_id,
                        "sample_rate": rate_hz,
                        "channels": channels,
                        "samples": samples,
                        "wav_sha256": wav_sha256,
                        "lexicon_digest": lexicon_digest,
                    }
                    tmp_meta.write_text(
                        json.dumps(meta_payload, ensure_ascii=True, separators=(",", ":")) + "\n",
                        encoding="utf-8",
                    )
                    for staged in (tmp_wav, tmp_meta):
                        with staged.open("r+b") as handle:
                            with contextlib.suppress(OSError):
                                os.fsync(handle.fileno())
                    replace_file(tmp_wav, wav_path)
                    replace_file(tmp_meta, meta_path)
                except BaseException:
                    for staged in (tmp_wav, tmp_meta):
                        with contextlib.suppress(OSError):
                            staged.unlink(missing_ok=True)
                    raise
        return CachedTtsEntry(
            key=key,
            wav_path=wav_path,
            meta_path=meta_path,
            sha256=wav_sha256,
            samples=samples,
            sample_rate=rate_hz,
            channels=channels,
            backend=backend,
            model=model,
            model_version=model_version,
        )


_CACHE_STATS_LOCK = threading.Lock()
_CACHE_HITS = 0
_CACHE_MISSES = 0
_LAST_CACHE_HIT: bool | None = None


def record_tts_cache_event(*, hit: bool) -> None:
    """Record a speech disk cache hit/miss for telemetry."""
    global _CACHE_HITS, _CACHE_MISSES, _LAST_CACHE_HIT
    with _CACHE_STATS_LOCK:
        if hit:
            _CACHE_HITS += 1
        else:
            _CACHE_MISSES += 1
        _LAST_CACHE_HIT = hit


def _is_windows() -> bool:
    return os.name == "nt"


def _kill_proc(proc: subprocess.Popen[Any] | None, *, job: Any = None) -> None:
    if job is not None:
        with contextlib.suppress(OSError, RuntimeError):
            job.terminate(exit_code=1)
        with contextlib.suppress(OSError, RuntimeError):
            job.close()
    if proc is None:
        return
    if proc.poll() is not None:
        return
    if os.name == "posix":
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(ProcessLookupError, OSError):
        proc.kill()
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        proc.wait(timeout=2)


def _write_json_line(proc: subprocess.Popen[Any], payload: dict[str, Any]) -> None:
    stdin = proc.stdin
    if stdin is None:
        raise _WorkerCrashed("worker stdin unavailable")
    line = json.dumps(payload, ensure_ascii=True) + "\n"
    try:
        stdin.write(line.encode("ascii"))
    except TypeError:
        stdin.write(line)  # type: ignore[arg-type]
    stdin.flush()


class _PipeLineReader:
    """Cross-platform persistent background reader over a worker stdout stream."""

    def __init__(self, stream: Any) -> None:
        self._stream = stream
        self._queue: queue.Queue[bytes | str | BaseException | None] = queue.Queue()
        self._closed = threading.Event()
        self._thread = threading.Thread(
            target=self._pump,
            name="vieneu-stdout-reader",
            daemon=True,
        )
        self._thread.start()

    def _pump(self) -> None:
        try:
            while not self._closed.is_set():
                line = self._stream.readline()
                if not line:
                    self._queue.put(None)
                    return
                self._queue.put(line)
        except BaseException as exc:  # noqa: BLE001
            if self._closed.is_set():
                self._queue.put(None)
            else:
                self._queue.put(exc)

    def get(self, timeout: float) -> bytes | str | BaseException | None:
        return self._queue.get(timeout=timeout)

    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def close(self) -> None:
        self._closed.set()

    def join(self, timeout: float = 0.2) -> None:
        if self._thread.is_alive():
            self._thread.join(timeout=timeout)


_PIPE_READERS_LOCK = threading.Lock()
_PIPE_READERS: weakref.WeakKeyDictionary[Any, _PipeLineReader] = weakref.WeakKeyDictionary()


def _get_pipe_reader(stdout: Any) -> _PipeLineReader:
    with _PIPE_READERS_LOCK:
        reader = _PIPE_READERS.get(stdout)
        if reader is None or (not reader.is_alive() and reader._queue.empty()):
            reader = _PipeLineReader(stdout)
            with contextlib.suppress(TypeError):
                _PIPE_READERS[stdout] = reader
        return reader


def _read_json_line(
    proc: subprocess.Popen[Any],
    rx_buf: bytearray,
    *,
    timeout: float,
    cancel: Callable[[], bool] | None,
    max_mb: int | None,
    reader: _PipeLineReader | None = None,
) -> dict[str, Any]:
    stdout = proc.stdout
    if stdout is None:
        raise _WorkerCrashed("worker stdout unavailable")
    nl = rx_buf.find(b"\n")
    if nl != -1:
        raw = bytes(rx_buf[:nl + 1])
        del rx_buf[:nl + 1]
        return _parse_json_line(raw.decode("utf-8", errors="strict"))

    pipe_reader = reader if reader is not None else _get_pipe_reader(stdout)
    deadline = time.monotonic() + timeout
    dead_since: float | None = None
    item: bytes | str | BaseException | None = None
    while True:
        if cancel is not None and cancel():
            raise _WorkerCancelled()
        if max_mb is not None and getattr(proc, "pid", None):
            rss = process_rss_mb(proc.pid)
            if rss is not None and rss > max_mb:
                raise _WorkerMemoryExceeded(rss)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _WorkerTimedOut()
        try:
            item = pipe_reader.get(timeout=min(0.05, remaining))
            break
        except queue.Empty:
            if proc.poll() is not None:
                try:
                    item = pipe_reader._queue.get_nowait()
                    break
                except queue.Empty:
                    pass
                if not pipe_reader.is_alive():
                    if cancel is not None and cancel():
                        raise _WorkerCancelled() from None
                    raise _WorkerCrashed("worker exited unexpectedly") from None
                now = time.monotonic()
                if dead_since is None:
                    dead_since = now
                elif now - dead_since >= 0.5:
                    if cancel is not None and cancel():
                        raise _WorkerCancelled() from None
                    raise _WorkerCrashed("worker exited unexpectedly") from None
            continue

    if item is None:
        if cancel is not None and cancel():
            raise _WorkerCancelled()
        if rx_buf:
            raw = bytes(rx_buf)
            rx_buf.clear()
            return _parse_json_line(raw.decode("utf-8", errors="strict"))
        raise _WorkerCrashed("worker closed stdout")
    if isinstance(item, BaseException):
        if cancel is not None and cancel():
            raise _WorkerCancelled() from item
        raise _WorkerCrashed("worker stdout read error") from item
    if isinstance(item, bytes):
        if rx_buf:
            item = bytes(rx_buf) + item
            rx_buf.clear()
        text = item.decode("utf-8", errors="strict")
    else:
        if rx_buf:
            text = bytes(rx_buf).decode("utf-8", errors="strict") + item
            rx_buf.clear()
        else:
            text = item
    if not text:
        if cancel is not None and cancel():
            raise _WorkerCancelled()
        raise _WorkerCrashed("worker closed stdout")
    return _parse_json_line(text)


def _parse_json_line(line: str) -> dict[str, Any]:
    try:
        payload = json.loads(line)
    except ValueError as exc:
        raise _WorkerCrashed("invalid JSON line from worker") from exc
    if not isinstance(payload, dict):
        raise _WorkerCrashed("non-object JSON line from worker")
    return payload


class _VieneuWarmWorker:
    """Thread-safe persistent worker lifecycle manager for VieNeu CPU/ONNX synthesis."""

    def __init__(self) -> None:
        self._queue_lock = threading.Lock()
        self._exec_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._pending = 0
        self._proc: subprocess.Popen[Any] | None = None
        self._job: Any = None
        self._reader: _PipeLineReader | None = None
        self._rx_buf = bytearray()
        self._staging: tempfile.TemporaryDirectory[str] | None = None
        self._epoch = 0
        self._requests_served = 0
        self._rss_recycles = 0
        self._last_rss_mb: float | None = None
        self._model_version: str | None = None
        self._model_load_sec: float | None = None
        self._last_used_at: float | None = None
        self._busy = False
        self._idle_timer: threading.Timer | None = None
        self._config_key: tuple[Any, ...] | None = None
        self._verified_key: tuple[Any, ...] | None = None
        self._verified_stamps: dict[tuple[str, str], tuple[str, int, int]] | None = None

    def _cancel_idle_timer_locked(self) -> None:
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None

    def _arm_idle_timer_locked(self, idle_sec: float, epoch: int) -> None:
        self._cancel_idle_timer_locked()
        if idle_sec <= 0.0 or self._proc is None:
            return
        timer = threading.Timer(idle_sec, self._expire_if_idle, args=(epoch,))
        timer.daemon = True
        self._idle_timer = timer
        timer.start()

    def _expire_if_idle(self, epoch: int) -> None:
        if not self._exec_lock.acquire(blocking=False):
            return
        try:
            with self._state_lock:
                if self._epoch != epoch or self._busy or self._proc is None:
                    return
                idle_ttl = _idle_sec()
                if idle_ttl <= 0.0 or self._last_used_at is None:
                    return
                if time.monotonic() - self._last_used_at < max(0.0, idle_ttl - 0.05):
                    return
            self._teardown_worker(graceful=True)
        finally:
            self._exec_lock.release()

    def _teardown_worker(self, *, graceful: bool) -> None:
        with self._state_lock:
            self._cancel_idle_timer_locked()
            proc = self._proc
            job = self._job
            reader = self._reader
            staging = self._staging
        if reader is not None:
            reader.close()
        if proc is not None:
            if graceful and proc.poll() is None:
                try:
                    _write_json_line(proc, {"op": "shutdown"})
                    if proc.stdin is not None:
                        with contextlib.suppress(OSError):
                            proc.stdin.close()
                    proc.wait(timeout=2)
                    if job is not None:
                        with contextlib.suppress(OSError, RuntimeError):
                            job.close()
                except (OSError, subprocess.SubprocessError, _WorkerCrashed):
                    _kill_proc(proc, job=job)
            else:
                _kill_proc(proc, job=job)
            for pipe in (proc.stdin, proc.stdout):
                if pipe is not None:
                    with contextlib.suppress(OSError):
                        pipe.close()
        elif job is not None:
            with contextlib.suppress(OSError, RuntimeError):
                job.close()
        if reader is not None:
            reader.join(timeout=0.2)
        with self._state_lock:
            if self._proc is proc:
                self._proc = None
                self._job = None
                self._reader = None
                self._staging = None
                self._rx_buf.clear()
                self._requests_served = 0
                self._model_version = None
                self._model_load_sec = None
                self._last_used_at = None
                self._config_key = None
                self._verified_key = None
                self._verified_stamps = None
        if staging is not None:
            with contextlib.suppress(OSError):
                staging.cleanup()

    def shutdown(self) -> None:
        with self._exec_lock:
            self._teardown_worker(graceful=True)

    def force_kill(self) -> None:
        """Immediate kill used by active cancellation without blocking on graceful shutdown."""
        self._teardown_worker(graceful=False)

    def status(self) -> dict[str, Any]:
        with _CACHE_STATS_LOCK:
            cache_hits = _CACHE_HITS
            cache_misses = _CACHE_MISSES
            last_cache_hit = _LAST_CACHE_HIT
        max_mb = _max_rss_mb()
        with self._state_lock:
            proc = self._proc
            alive = proc is not None and proc.poll() is None
            if not alive:
                return {
                    "active": False,
                    "pid": None,
                    "requests_served": 0,
                    "model_version": None,
                    "idle_sec": 0.0,
                    "idle_timeout_sec": _idle_sec(),
                    "rss_mb": None,
                    "max_rss_mb": max_mb,
                    "rss_recycles": self._rss_recycles,
                    "last_rss_mb": self._last_rss_mb,
                    "model_load_sec": None,
                    "cache_hits": cache_hits,
                    "cache_misses": cache_misses,
                    "last_cache_hit": last_cache_hit,
                }
            idle_elapsed = 0.0
            if not self._busy and self._last_used_at is not None:
                idle_elapsed = round(max(0.0, time.monotonic() - self._last_used_at), 3)
            pid = getattr(proc, "pid", None)
            rss = process_rss_mb(pid) if isinstance(pid, int) and pid > 0 else None
            return {
                "active": True,
                "pid": pid,
                "requests_served": self._requests_served,
                "model_version": self._model_version,
                "idle_sec": idle_elapsed,
                "idle_timeout_sec": _idle_sec(),
                "rss_mb": round(rss, 2) if rss is not None else None,
                "max_rss_mb": max_mb,
                "rss_recycles": self._rss_recycles,
                "last_rss_mb": self._last_rss_mb,
                "model_load_sec": self._model_load_sec,
                "cache_hits": cache_hits,
                "cache_misses": cache_misses,
                "last_cache_hit": last_cache_hit,
            }

    def _ensure_checkpoints_verified(
        self,
        cache: Path,
        model: Path,
        codec: Path,
    ) -> None:
        force_rehash = os.environ.get("VIDCRAFT_VIENEU_FORCE_REHASH") == "1"
        expected_key = (str(cache), tuple(_MODEL_HASHES.items()), tuple(_CODEC_HASHES.items()))
        with self._state_lock:
            worker_alive = self._proc is not None and self._proc.poll() is None
            cached_stamps = self._verified_stamps if (worker_alive and self._verified_key == expected_key) else None

        if force_rehash or cached_stamps is None:
            try:
                new_stamps = _verify_all_checkpoints(cache, model, codec)
            except DomainError:
                self._teardown_worker(graceful=False)
                raise
            with self._state_lock:
                self._verified_key = expected_key
                self._verified_stamps = new_stamps
            return

        try:
            current_stamps = _stat_checkpoints(cache, model, codec)
        except DomainError:
            self._teardown_worker(graceful=False)
            raise
        if current_stamps != cached_stamps:
            try:
                new_stamps = _verify_all_checkpoints(cache, model, codec)
            except DomainError:
                self._teardown_worker(graceful=False)
                raise
            with self._state_lock:
                self._verified_key = expected_key
                self._verified_stamps = new_stamps

    def _start_worker(
        self,
        *,
        python: Path,
        cache: Path,
        model: Path,
        codec: Path,
        threads: int,
        max_mb: int | None,
        timeout: int,
        on_proc: Callable[[subprocess.Popen | None], None] | None,
        cancel: Callable[[], bool] | None,
    ) -> None:
        if cancel is not None and cancel():
            raise _WorkerCancelled()
        staging = tempfile.TemporaryDirectory(prefix="vidcraft-vieneu-worker-")
        env = _worker_env()
        env.update(
            HF_HOME=staging.name,
            HF_HUB_OFFLINE="1",
            HF_HUB_DISABLE_IMPLICIT_TOKEN="1",
            OPENBLAS_NUM_THREADS=str(threads),
            OMP_NUM_THREADS=str(threads),
            RAYON_NUM_THREADS=str(threads),
        )
        cmd = [
            str(python), "-I", "-c", _WARM_WORKER_SCRIPT,
            _SDK_VERSION, str(model), str(codec),
            json.dumps(tuple(_CODEC_HASHES)),
            _MODEL_REVISION, _CODEC_REVISION, str(threads), staging.name,
        ]
        if max_mb is not None and os.name == "posix" and not _is_windows():
            prlimit_bin = shutil.which("prlimit")
            if prlimit_bin is not None:
                cmd = [prlimit_bin, f"--rss={max_mb * 1024 * 1024}", "--", *cmd]

        popen_kwargs: dict[str, Any] = {}
        if _is_windows():
            popen_kwargs["creationflags"] = (
                getattr(subprocess, "CREATE_NO_WINDOW", _CREATE_NO_WINDOW)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", _CREATE_NEW_PROCESS_GROUP)
            )
        elif os.name == "posix":
            popen_kwargs["start_new_session"] = True

        t0 = time.perf_counter()
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=env,
                cwd=staging.name,
                shell=False,
                **popen_kwargs,
            )
        except OSError as exc:
            staging.cleanup()
            raise _WorkerCrashed("failed to launch VieNeu worker") from exc

        job: Any = None
        reader: _PipeLineReader | None = None
        rx_buf = bytearray()
        proc_notified = False
        try:
            if _is_windows() and WindowsJobObject is not None:
                try:
                    job = WindowsJobObject(memory_mb=max_mb, kill_on_close=True)
                    job.assign(proc)
                except OSError:
                    if job is not None:
                        with contextlib.suppress(Exception):
                            job.close()
                    job = None

            reader = _PipeLineReader(proc.stdout) if proc.stdout is not None else None
            if reader is not None:
                with _PIPE_READERS_LOCK:
                    with contextlib.suppress(TypeError):
                        _PIPE_READERS[proc.stdout] = reader

            if on_proc is not None:
                with contextlib.suppress(Exception):
                    on_proc(proc)
                proc_notified = True
            ready_msg = _read_json_line(
                proc, rx_buf, timeout=timeout, cancel=cancel, max_mb=max_mb, reader=reader,
            )
            if not ready_msg.get("ready"):
                raise _WorkerCrashed("worker did not emit ready handshake")
            if (
                ready_msg.get("model_revision") != _MODEL_REVISION
                or ready_msg.get("codec_revision") != _CODEC_REVISION
            ):
                raise _WorkerCrashed("worker revision mismatch")
            runtime = _validate_runtime_version(ready_msg.get("runtime"))
        except (_WorkerCancelled, _WorkerTimedOut, _WorkerMemoryExceeded):
            if reader is not None:
                reader.close()
            _kill_proc(proc, job=job)
            for pipe in (proc.stdin, proc.stdout):
                if pipe is not None:
                    with contextlib.suppress(OSError):
                        pipe.close()
            if reader is not None:
                reader.join(timeout=0.2)
            if proc_notified and on_proc is not None:
                with contextlib.suppress(Exception):
                    on_proc(None)
            staging.cleanup()
            raise
        except Exception as exc:
            rc = proc.poll()
            if reader is not None:
                reader.close()
            _kill_proc(proc, job=job)
            for pipe in (proc.stdin, proc.stdout):
                if pipe is not None:
                    with contextlib.suppress(OSError):
                        pipe.close()
            if reader is not None:
                reader.join(timeout=0.2)
            if proc_notified and on_proc is not None:
                with contextlib.suppress(Exception):
                    on_proc(None)
            staging.cleanup()
            if rc == 2:
                raise err("NEEDS_EXTRA", "VieNeu requires SDK 3.8.3 and sea-g2p 0.10.0") from exc
            raise _WorkerCrashed("worker startup failed") from exc

        load_sec = round(time.perf_counter() - t0, 4)
        model_version = f"{_MODEL_REVISION}:{_CODEC_REVISION}:sdk-{_SDK_VERSION}:ort-{runtime}"
        config_key = (
            str(python), str(cache), tuple(_MODEL_HASHES.items()),
            tuple(_CODEC_HASHES.items()), threads, max_mb,
        )
        with self._state_lock:
            self._epoch += 1
            self._proc = proc
            self._job = job
            self._reader = reader
            self._rx_buf = rx_buf
            self._staging = staging
            self._requests_served = 0
            self._model_version = model_version
            self._model_load_sec = load_sec
            self._last_used_at = time.monotonic()
            self._config_key = config_key

    def synthesize(
        self,
        *,
        python: Path,
        cache: Path,
        model: Path,
        codec: Path,
        text: str,
        voice: str = "Minh Quân",
        destination: Path,
        on_proc: Callable[[subprocess.Popen | None], None] | None,
        cancel: Callable[[], bool] | None,
    ) -> str:
        if cancel is not None and cancel():
            raise err("INTERRUPTED", "VieNeu synthesis cancelled")
        if voice not in _APPROVED_VOICES.values():
            raise err("POLICY", "Voice is not an approved VieNeu preset", location={"voice": voice})

        with self._queue_lock:
            if self._pending >= _MAX_PENDING:
                raise err("INTERRUPTED", "VieNeu speech worker queue is busy",
                          details={"reason": "busy", "max_pending": _MAX_PENDING})
            self._pending += 1

        try:
            while not self._exec_lock.acquire(timeout=0.05):
                if cancel is not None and cancel():
                    raise err("INTERRUPTED", "VieNeu synthesis cancelled")
            try:
                return self._synthesize_locked(
                    python=python,
                    cache=cache,
                    model=model,
                    codec=codec,
                    text=text,
                    voice=voice,
                    destination=destination,
                    on_proc=on_proc,
                    cancel=cancel,
                )
            finally:
                self._exec_lock.release()
        finally:
            with self._queue_lock:
                self._pending -= 1

    def _synthesize_locked(
        self,
        *,
        python: Path,
        cache: Path,
        model: Path,
        codec: Path,
        text: str,
        voice: str,
        destination: Path,
        on_proc: Callable[[subprocess.Popen | None], None] | None,
        cancel: Callable[[], bool] | None,
    ) -> str:
        threads = _threads()
        max_mb = _max_rss_mb()
        timeout = _timeout_sec()
        desired_config = (
            str(python), str(cache), tuple(_MODEL_HASHES.items()),
            tuple(_CODEC_HASHES.items()), threads, max_mb,
        )

        with self._state_lock:
            self._cancel_idle_timer_locked()
            self._busy = True
            config_changed = self._proc is not None and self._config_key != desired_config

        if config_changed:
            self._teardown_worker(graceful=True)

        registered_proc = False
        try:
            for attempt in range(2):
                if cancel is not None and cancel():
                    raise err("INTERRUPTED", "VieNeu synthesis cancelled")

                self._ensure_checkpoints_verified(cache, model, codec)

                with self._state_lock:
                    proc = self._proc
                    reader = self._reader
                    need_start = proc is None or proc.poll() is not None

                if not need_start and proc is not None:
                    if on_proc is not None:
                        with contextlib.suppress(Exception):
                            on_proc(proc)
                        registered_proc = True
                    try:
                        _write_json_line(proc, {"op": "ping"})
                        pong = _read_json_line(
                            proc, self._rx_buf, timeout=min(5.0, float(timeout)),
                            cancel=cancel, max_mb=max_mb, reader=reader,
                        )
                        if not pong.get("ok"):
                            raise _WorkerCrashed("ping failed")
                    except _WorkerCancelled:
                        self._teardown_worker(graceful=False)
                        raise err("INTERRUPTED", "VieNeu synthesis cancelled") from None
                    except _WorkerMemoryExceeded as exc:
                        self._teardown_worker(graceful=False)
                        raise err("MEDIA", "VieNeu worker exceeded memory budget") from exc
                    except (_WorkerTimedOut, _WorkerCrashed, OSError):
                        self._teardown_worker(graceful=False)
                        if cancel is not None and cancel():
                            raise err("INTERRUPTED", "VieNeu synthesis was cancelled") from None
                        if attempt == 0:
                            continue
                        raise err("MEDIA", "VieNeu could not synthesize and verify audio") from None
                else:
                    if proc is not None:
                        self._teardown_worker(graceful=False)
                    try:
                        self._start_worker(
                            python=python,
                            cache=cache,
                            model=model,
                            codec=codec,
                            threads=threads,
                            max_mb=max_mb,
                            timeout=timeout,
                            on_proc=on_proc,
                            cancel=cancel,
                        )
                        registered_proc = on_proc is not None
                    except _WorkerCancelled:
                        self._teardown_worker(graceful=False)
                        raise err("INTERRUPTED", "VieNeu synthesis cancelled") from None
                    except _WorkerTimedOut:
                        self._teardown_worker(graceful=False)
                        raise err("INTERRUPTED", "VieNeu synthesis timed out") from None
                    except _WorkerMemoryExceeded as exc:
                        self._teardown_worker(graceful=False)
                        raise err("MEDIA", "VieNeu worker exceeded memory budget") from exc
                    except _WorkerCrashed as exc:
                        self._teardown_worker(graceful=False)
                        if cancel is not None and cancel():
                            raise err("INTERRUPTED", "VieNeu synthesis was cancelled") from None
                        if attempt == 0:
                            continue
                        raise err("MEDIA", "VieNeu could not synthesize and verify audio") from exc

                with self._state_lock:
                    proc = self._proc
                    reader = self._reader
                    staging = self._staging
                    model_version = self._model_version
                    if proc is None or staging is None or model_version is None:
                        raise err("MEDIA", "VieNeu worker state unavailable")
                    req_wav = Path(staging.name) / f"req-{self._requests_served + 1}-{uuid4().hex}.wav"

                if on_proc is not None and not registered_proc:
                    with contextlib.suppress(Exception):
                        on_proc(proc)
                    registered_proc = True

                try:
                    _write_json_line(proc, {
                        "op": "synthesize",
                        "text": text,
                        "output": str(req_wav),
                        "voice": voice,
                    })
                    resp = _read_json_line(
                        proc, self._rx_buf, timeout=float(timeout),
                        cancel=cancel, max_mb=max_mb, reader=reader,
                    )
                except _WorkerCancelled:
                    self._teardown_worker(graceful=False)
                    raise err("INTERRUPTED", "VieNeu synthesis cancelled") from None
                except _WorkerTimedOut:
                    self._teardown_worker(graceful=False)
                    raise err("INTERRUPTED", "VieNeu synthesis timed out") from None
                except _WorkerMemoryExceeded as exc:
                    self._teardown_worker(graceful=False)
                    raise err("MEDIA", "VieNeu worker exceeded memory budget") from exc
                except (_WorkerCrashed, OSError):
                    with contextlib.suppress(OSError):
                        req_wav.unlink(missing_ok=True)
                    self._teardown_worker(graceful=False)
                    if cancel is not None and cancel():
                        raise err("INTERRUPTED", "VieNeu synthesis was cancelled") from None
                    if attempt == 0:
                        continue
                    raise err("MEDIA", "VieNeu could not synthesize and verify audio") from None

                if not resp.get("ok"):
                    with contextlib.suppress(OSError):
                        req_wav.unlink(missing_ok=True)
                    self._teardown_worker(graceful=False)
                    raise err("MEDIA", "VieNeu could not synthesize and verify audio")

                try:
                    if not req_wav.is_file() or req_wav.stat().st_size <= 44:
                        raise OSError("missing or empty synthesized WAV")
                    shutil.copyfile(req_wav, destination)
                except OSError as exc:
                    raise err("MEDIA", "VieNeu could not synthesize and verify audio") from exc
                finally:
                    with contextlib.suppress(OSError):
                        req_wav.unlink(missing_ok=True)

                pid = getattr(proc, "pid", None)
                post_rss = (
                    process_rss_mb(pid)
                    if max_mb is not None and isinstance(pid, int) and pid > 0
                    else None
                )
                with self._state_lock:
                    self._requests_served += 1
                    self._last_used_at = time.monotonic()
                    if post_rss is not None:
                        self._last_rss_mb = round(post_rss, 2)
                if post_rss is not None and max_mb is not None and post_rss > max_mb:
                    with self._state_lock:
                        self._rss_recycles += 1
                    self._teardown_worker(graceful=True)
                return model_version

            raise err("MEDIA", "VieNeu could not synthesize and verify audio")
        finally:
            if registered_proc and on_proc is not None:
                with contextlib.suppress(Exception):
                    on_proc(None)
            idle_ttl = _idle_sec()
            with self._state_lock:
                self._busy = False
                self._last_used_at = time.monotonic()
                active = self._proc is not None and self._proc.poll() is None
                epoch = self._epoch
                if active and idle_ttl > 0.0:
                    self._arm_idle_timer_locked(idle_ttl, epoch)
            if active and idle_ttl <= 0.0:
                self._teardown_worker(graceful=True)


_WarmWorkerPool = _VieneuWarmWorker
_WARM_WORKER = _VieneuWarmWorker()
atexit.register(_WARM_WORKER.shutdown)


def shutdown_warm_worker() -> None:
    """Gracefully terminate the persistent VieNeu warm worker if active."""
    _WARM_WORKER.shutdown()


def warm_worker_status() -> dict[str, Any]:
    """Return telemetry for the persistent VieNeu warm worker."""
    return _WARM_WORKER.status()


def _synthesize_oneshot(
    *,
    python: Path,
    model: Path,
    codec: Path,
    text: str,
    destination: Path,
) -> str:
    env = _worker_env()
    env.update(
        HF_HOME=str(destination.parent),
        HF_HUB_OFFLINE="1",
        HF_HUB_DISABLE_IMPLICIT_TOKEN="1",
        OPENBLAS_NUM_THREADS=str(_threads()),
        OMP_NUM_THREADS=str(_threads()),
        RAYON_NUM_THREADS=str(_threads()),
    )
    try:
        subprocess.run(
            [str(python), "-I", "-c", _ONESHOT_WORKER, _SDK_VERSION, str(model), str(codec),
             json.dumps(tuple(_CODEC_HASHES)), str(destination)],
            input=json.dumps(text).encode("ascii"),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
            cwd=destination.parent, timeout=_timeout_sec(), check=True,
        )
        with destination.with_suffix(".version").open("rb") as stream:
            runtime = stream.read(33).decode("ascii")
        runtime = _validate_runtime_version(runtime)
    except subprocess.TimeoutExpired as exc:
        raise err("INTERRUPTED", "VieNeu synthesis timed out") from exc
    except subprocess.CalledProcessError as exc:
        if exc.returncode == 2:
            raise err("NEEDS_EXTRA", "VieNeu requires SDK 3.8.3 and sea-g2p 0.10.0") from exc
        raise err("MEDIA", "VieNeu could not synthesize and verify audio") from exc
    except (OSError, ValueError) as exc:
        raise err("MEDIA", "VieNeu could not synthesize and verify audio") from exc
    return f"{_MODEL_REVISION}:{_CODEC_REVISION}:sdk-{_SDK_VERSION}:ort-{runtime}"


class VieneuTurboTts:
    capabilities = _CAPABILITIES

    def available(self) -> bool:
        installation = _installation()
        return installation is not None and _sdk_available(installation[0])

    def unavailable_reason(self) -> str:
        return ("configure VIDCRAFT_VIENEU_PYTHON and VIDCRAFT_VIENEU_HUB_CACHE "
                "with the supported SDK and pinned local model/codec revisions")

    def synthesize(
        self,
        request: TtsRequest,
        spans: tuple[TtsSpan, ...],
        destination: Path,
        *,
        on_proc: Callable[[subprocess.Popen | None], None] | None = None,
        cancel: Callable[[], bool] | None = None,
        cache_dir: Path | None = None,
        use_cache: bool | None = None,
    ) -> str:
        voice = _resolve_approved_voice(request)
        if request.rate != 1.0:
            raise err("UNSUPPORTED", "VieNeu Turbo only supports the preset speaking rate")
        if cancel is not None and cancel():
            raise err("INTERRUPTED", "VieNeu synthesis cancelled")
        installation = _installation()
        if installation is None:
            raise err("NEEDS_EXTRA", self.unavailable_reason())
        python, cache = installation
        model, codec = _checkpoints(cache)
        text = _join_spans(spans)

        effective_use_cache = (
            (use_cache if use_cache is not None else (cache_dir is not None))
            and tts_cache_enabled()
        )
        disk_cache: TtsDiskCache | None = None
        cache_key: str | None = None
        lexicon_digest = ""
        if effective_use_cache:
            if cache_dir is None:
                from vidcraft.settings import Settings

                resolved_cache_dir = Settings().shared_cache_dir / "tts_cache"
            else:
                resolved_cache_dir = cache_dir
            lexicon_digest = compute_lexicon_digest(
                getattr(request, "lexicon", ()),
                rate=request.rate,
                span_langs=tuple(s.lang for s in spans),
            )
            cache_key = compute_tts_cache_key(
                backend_id="vieneu-turbo",
                model_revision=_MODEL_REVISION,
                codec_revision=_CODEC_REVISION,
                voice_id=request.voice_id,
                normalized_text=unicodedata.normalize("NFC", text),
                sample_rate=48000,
                lexicon_digest=lexicon_digest,
            )
            disk_cache = TtsDiskCache(resolved_cache_dir)
            cached = disk_cache.get(cache_key, expected_sample_rate=48000)
            if cached is not None:
                try:
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(cached.wav_path, destination)
                    record_tts_cache_event(hit=True)
                    return cached.model_version
                except OSError:
                    pass

        if subprocess.run is not _ORIG_SUBPROCESS_RUN:
            _verify_all_checkpoints(cache, model, codec)
            model_version = _synthesize_oneshot(
                python=python, model=model, codec=codec, text=text, destination=destination,
            )
        else:
            model_version = _WARM_WORKER.synthesize(
                python=python,
                cache=cache,
                model=model,
                codec=codec,
                text=text,
                voice=voice,
                destination=destination,
                on_proc=on_proc,
                cancel=cancel,
            )

        if disk_cache is not None and cache_key is not None:
            disk_cache.put(
                cache_key,
                destination,
                backend="vieneu-turbo",
                model=_CAPABILITIES.model,
                model_version=model_version,
                model_revision=_MODEL_REVISION,
                codec_revision=_CODEC_REVISION,
                voice_id=request.voice_id,
                sample_rate=48000,
                lexicon_digest=lexicon_digest,
            )
            record_tts_cache_event(hit=False)

        return model_version

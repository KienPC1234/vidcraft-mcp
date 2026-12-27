"""Optional forced alignment of a canonical script to speech audio.

Never downloads model weights and never fabricates uniform linear timestamps.
Uses in-process faster-whisper when available, or an isolated subprocess via
VIDCRAFT_WHISPER_PYTHON / whisper_python with HF_HUB_OFFLINE=1.
"""
from __future__ import annotations

import contextlib
import importlib.util
import inspect
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import wave
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import numpy as np
import soundfile as sf
from pydantic import BaseModel, Field

from vidcraft.domain.errors import DomainError, err
from vidcraft.domain.language import normalize_tag
from vidcraft.media.stt import whisper_language

_TARGET_SR = 16000
_FRAME_MS = 10
_FRAME_SAMPLES = _TARGET_SR * _FRAME_MS // 1000
_SUBPROCESS_TIMEOUT_SEC = 300
_MIN_MATCH_SIM = 0.55
_MIN_MERGE_SIM = 0.72
_ORIG_SUBPROCESS_RUN = subprocess.run


class AlignedWord(BaseModel):
    text: str
    start_ms: int
    end_ms: int
    lang: str
    confidence: float
    aligned: bool
    review_flags: list[str] = Field(default_factory=list)


class AlignmentResult(BaseModel):
    backend: str
    model: str
    duration_ms: int
    source_offset_ms: int
    words: list[AlignedWord]
    matched_ratio: float
    review_flags: list[str] = Field(default_factory=list)
    timing_source: Literal["forced_alignment"] = "forced_alignment"


@dataclass(frozen=True)
class _CanonicalToken:
    index: int
    text: str
    norm: str
    folded: str
    lang: str


@dataclass(frozen=True)
class _AsrWord:
    text: str
    start_ms: int
    end_ms: int
    probability: float


_SUBPROCESS_CHECK_SCRIPT = """
import json
import os
import sys

try:
    import faster_whisper  # noqa: F401
    from faster_whisper.utils import download_model
except ImportError:
    print(json.dumps({"ok": False, "code": "NEEDS_EXTRA"}))
    sys.exit(0)

model = sys.argv[1]
from pathlib import Path
p = Path(model)
if p.is_dir():
    model_path = str(p.resolve())
else:
    try:
        model_path = str(Path(download_model(model, local_files_only=True)).resolve())
    except Exception as exc:
        print(json.dumps({"ok": False, "code": "NEEDS_MODEL", "detail": str(exc)}))
        sys.exit(0)
if not (Path(model_path) / "tokenizer.json").is_file():
    print(json.dumps({"ok": False, "code": "NEEDS_MODEL", "detail": "missing tokenizer.json"}))
    sys.exit(0)
print(json.dumps({"ok": True, "model_path": model_path}))
"""

_SUBPROCESS_DECODE_SCRIPT = """
import inspect
import json
import os
import sys
import wave
from pathlib import Path

try:
    import numpy as np
    from faster_whisper import WhisperModel
    from faster_whisper.utils import download_model
except ImportError as exc:
    print(json.dumps({"error": {"code": "NEEDS_EXTRA", "message": str(exc)}}))
    sys.exit(2)

audio_wav = sys.argv[1]
model_arg = sys.argv[2]
lang_arg = sys.argv[3] if sys.argv[3] else None
requested_langs = json.loads(sys.argv[4])

mp = Path(model_arg)
if mp.is_dir():
    model_path = str(mp.resolve())
else:
    try:
        model_path = str(Path(download_model(model_arg, local_files_only=True)).resolve())
    except Exception as exc:
        print(json.dumps({"error": {"code": "NEEDS_MODEL", "message": f"Whisper model unavailable offline: {exc}"}}))
        sys.exit(3)

if not (Path(model_path) / "tokenizer.json").is_file():
    print(json.dumps({"error": {"code": "NEEDS_MODEL", "message": "Local Whisper model is missing tokenizer.json"}}))
    sys.exit(3)

try:
    model_obj = WhisperModel(model_path, device="cpu", compute_type="int8", local_files_only=True)
except Exception as exc:
    print(json.dumps({"error": {"code": "MEDIA", "message": f"Failed to load Whisper model: {exc}"}}))
    sys.exit(5)

available = getattr(model_obj, "supported_languages", None)
tokenizer = getattr(model_obj, "hf_tokenizer", None)
for rlang in requested_langs:
    if available is not None:
        if available == ["en"] and rlang != "en":
            print(json.dumps({"error": {"code": "UNSUPPORTED", "message": f"Model supports English only, not {rlang}"}}))
            sys.exit(4)
        if rlang not in available:
            print(json.dumps({"error": {"code": "UNSUPPORTED", "message": f"Model does not support language: {rlang}"}}))
            sys.exit(4)
    if tokenizer is not None and tokenizer.token_to_id(f"<|{rlang}|>") is None:
        print(json.dumps({"error": {"code": "UNSUPPORTED", "message": f"Tokenizer has no token for language: {rlang}"}}))
        sys.exit(4)

with wave.open(audio_wav, "rb") as wf:
    raw = wf.readframes(wf.getnframes())
audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0

def _run_decode(vad_filter: bool):
    try:
        sig_params = inspect.signature(model_obj.transcribe).parameters
        accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values())
    except (ValueError, TypeError):
        sig_params = {}
        accepts_kw = False
    decode_kwargs = {
        "language": lang_arg,
        "beam_size": 5,
        "temperature": 0.0,
        "vad_filter": vad_filter,
        "word_timestamps": True,
        "condition_on_previous_text": False,
    }
    for opt_name, opt_val in (
        ("compression_ratio_threshold", 2.4),
        ("no_speech_threshold", 0.6),
        ("hallucination_silence_threshold", 1.0),
    ):
        if accepts_kw or opt_name in sig_params:
            decode_kwargs[opt_name] = opt_val
    segs, info = model_obj.transcribe(audio, **decode_kwargs)
    out_words = []
    for sg in segs:
        for w in (getattr(sg, "words", None) or []):
            wt = str(getattr(w, "word", "") or "").strip()
            if not wt:
                continue
            ws = int(round(float(w.start) * 1000.0))
            we = int(round(float(w.end) * 1000.0))
            prob = float(getattr(w, "probability", 0.0) or 0.0)
            out_words.append({"text": wt, "start_ms": ws, "end_ms": we, "probability": prob})
    return out_words, str(getattr(info, "language", "") or "")

words, detected = _run_decode(True)
if not words:
    words, detected = _run_decode(False)

print(json.dumps({"ok": True, "model_path": model_path, "detected": detected, "words": words}, ensure_ascii=False))
"""


def _has_in_process_faster_whisper() -> bool:
    if "faster_whisper" in sys.modules:
        return True
    try:
        return importlib.util.find_spec("faster_whisper") is not None
    except Exception:  # noqa: BLE001
        return False


def _resolve_whisper_python(whisper_python: Path | None) -> Path | None:
    if whisper_python is not None:
        # Keep venv bin/python symlinks intact so Python -I locates pyvenv.cfg site-packages.
        return Path(os.path.abspath(os.path.expanduser(str(whisper_python))))
    env_py = os.environ.get("VIDCRAFT_WHISPER_PYTHON", "").strip()
    if env_py:
        return Path(os.path.abspath(os.path.expanduser(env_py)))
    return None


def _resolve_hub_cache_dirs(hub_cache: Path | None) -> tuple[Path | None, Path | None]:
    """Return (hf_hub_cache, hf_home) pointing to existing local cache if configured."""
    raw = hub_cache
    if raw is None:
        for var in ("VIDCRAFT_WHISPER_HUB_CACHE", "HF_HUB_CACHE", "HF_HOME"):
            val = os.environ.get(var, "").strip()
            if val:
                raw = Path(val)
                break
    if raw is None:
        return None, None
    resolved = Path(raw).expanduser().resolve()
    if (resolved / "hub").is_dir() and resolved.name != "hub":
        return (resolved / "hub"), resolved
    return resolved, resolved.parent


def _offline_env(hub_cache: Path | None) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1",
    }
    for key in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "CT2_VERBOSE", "LD_LIBRARY_PATH"):
        if key in os.environ:
            env[key] = os.environ[key]
    hf_hub, hf_home = _resolve_hub_cache_dirs(hub_cache)
    if hf_hub is not None:
        env["HF_HUB_CACHE"] = str(hf_hub)
    if hf_home is not None:
        env["HF_HOME"] = str(hf_home)
    return env


def _clean_match_form(text: str) -> str:
    nfc = unicodedata.normalize("NFC", text).casefold()
    return "".join(ch for ch in nfc if unicodedata.category(ch)[0] in ("L", "N"))


def _accent_fold(text: str) -> str:
    replaced = text.replace("đ", "d").replace("Đ", "D")
    nfd = unicodedata.normalize("NFD", replaced)
    stripped = "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")
    return unicodedata.normalize("NFC", stripped).casefold()


def _edit_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        curr = [i]
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            curr.append(min(curr[-1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def _token_similarity(canon: _CanonicalToken, asr_text: str) -> float:
    asr_norm = _clean_match_form(asr_text)
    if not canon.norm or not asr_norm:
        return 0.0
    if canon.norm == asr_norm:
        return 1.0
    asr_fold = _accent_fold(asr_norm)
    if canon.folded == asr_fold:
        return 0.88
    max_len = max(len(canon.folded), len(asr_fold))
    if max_len == 0:
        return 0.0
    dist = _edit_distance(canon.folded, asr_fold)
    return max(0.0, 1.0 - (dist / float(max_len)))


def _pair_similarity(left: _CanonicalToken, right: _CanonicalToken, asr_text: str) -> float:
    combined_norm = left.norm + right.norm
    combined_fold = left.folded + right.folded
    asr_norm = _clean_match_form(asr_text)
    if not combined_norm or not asr_norm:
        return 0.0
    if combined_norm == asr_norm:
        return 1.0
    asr_fold = _accent_fold(asr_norm)
    if combined_fold == asr_fold:
        return 0.88
    max_len = max(len(combined_fold), len(asr_fold))
    dist = _edit_distance(combined_fold, asr_fold)
    return max(0.0, 1.0 - (dist / float(max_len)))


def _tokenize_script(
    script: str,
    default_lang: str,
    language_spans: list[dict[str, Any]] | None,
) -> list[_CanonicalToken]:
    validated_spans: list[tuple[int, int, str]] = []
    if language_spans is not None:
        if not isinstance(language_spans, list):
            raise err("SCHEMA", "language_spans must be a list of {start_char, end_char, lang}")
        for idx, sp in enumerate(language_spans):
            if not isinstance(sp, dict):
                raise err("SCHEMA", f"language_spans[{idx}] must be an object")
            try:
                sc = int(sp["start_char"])
                ec = int(sp["end_char"])
                slang = normalize_tag(str(sp["lang"]))
            except (KeyError, TypeError, ValueError) as exc:
                raise err("SCHEMA", f"language_spans[{idx}] requires start_char, end_char, and valid BCP-47 lang") from exc
            if sc < 0 or ec <= sc:
                raise err("SCHEMA", f"language_spans[{idx}] has invalid character range [{sc}, {ec})")
            validated_spans.append((sc, ec, slang))

    tokens: list[_CanonicalToken] = []
    for match in re.finditer(r"\S+", script):
        raw_tok = match.group(0)
        norm = _clean_match_form(raw_tok)
        if not norm:
            continue
        t_start, t_end = match.start(), match.end()
        tok_lang = default_lang
        best_overlap = 0
        for sc, ec, slang in validated_spans:
            ov = min(t_end, ec) - max(t_start, sc)
            if ov > best_overlap:
                best_overlap = ov
                tok_lang = slang
        nfc_text = unicodedata.normalize("NFC", raw_tok)
        tokens.append(
            _CanonicalToken(
                index=len(tokens),
                text=nfc_text,
                norm=norm,
                folded=_accent_fold(norm),
                lang=tok_lang,
            )
        )
    if not tokens:
        raise err("SCHEMA", "script must contain at least one alignable word token")
    return tokens


def _dp_align(
    canon: list[_CanonicalToken],
    asr: list[_AsrWord],
) -> dict[int, tuple[int, int, float, float]]:
    """Monotonic Needleman-Wunsch DP alignment from ASR words onto canonical tokens.

    Returns mapping: canon_index -> (start_ms, end_ms, probability, similarity).
    Supports 1-to-1, 1-to-2 (split ASR), and 2-to-1 (merged ASR) transitions.
    """
    n = len(canon)
    m = len(asr)
    if n == 0 or m == 0:
        return {}

    neg_inf = -1e12
    dp = [[neg_inf] * (m + 1) for _ in range(n + 1)]
    back: list[list[tuple[int, int, str] | None]] = [[None] * (m + 1) for _ in range(n + 1)]
    dp[0][0] = 0.0

    del_pen = -0.35
    ins_pen = -0.25

    for i in range(n + 1):
        for j in range(m + 1):
            cur = dp[i][j]
            if cur <= neg_inf / 2:
                continue
            if i < n:
                cand = cur + del_pen
                if cand > dp[i + 1][j]:
                    dp[i + 1][j] = cand
                    back[i + 1][j] = (i, j, "skip_c")
            if j < m:
                cand = cur + ins_pen
                if cand > dp[i][j + 1]:
                    dp[i][j + 1] = cand
                    back[i][j + 1] = (i, j, "skip_a")
            if i < n and j < m:
                sim = _token_similarity(canon[i], asr[j].text)
                if sim >= _MIN_MATCH_SIM:
                    cand = cur + (sim * 2.0 - 0.3)
                    if cand > dp[i + 1][j + 1]:
                        dp[i + 1][j + 1] = cand
                        back[i + 1][j + 1] = (i, j, "m11")
            if i < n and j + 1 < m:
                sim12 = _token_similarity(canon[i], asr[j].text + asr[j + 1].text)
                best_single = max(
                    _token_similarity(canon[i], asr[j].text),
                    _token_similarity(canon[i], asr[j + 1].text),
                )
                if sim12 >= _MIN_MERGE_SIM and sim12 > best_single + 0.1:
                    cand = cur + (sim12 * 2.2 - 0.35)
                    if cand > dp[i + 1][j + 2]:
                        dp[i + 1][j + 2] = cand
                        back[i + 1][j + 2] = (i, j, "m12")
            if i + 1 < n and j < m:
                sim21 = _pair_similarity(canon[i], canon[i + 1], asr[j].text)
                best_single = max(
                    _token_similarity(canon[i], asr[j].text),
                    _token_similarity(canon[i + 1], asr[j].text),
                )
                if sim21 >= _MIN_MERGE_SIM and sim21 > best_single + 0.1:
                    cand = cur + (sim21 * 2.2 - 0.35)
                    if cand > dp[i + 2][j + 1]:
                        dp[i + 2][j + 1] = cand
                        back[i + 2][j + 1] = (i, j, "m21")

    matched: dict[int, tuple[int, int, float, float]] = {}
    ci, cj = n, m
    while ci > 0 or cj > 0:
        step = back[ci][cj]
        if step is None:
            break
        pi, pj, kind = step
        if kind == "m11":
            sim = _token_similarity(canon[pi], asr[pj].text)
            matched[pi] = (asr[pj].start_ms, asr[pj].end_ms, asr[pj].probability, sim)
        elif kind == "m12":
            sim12 = _token_similarity(canon[pi], asr[pj].text + asr[pj + 1].text)
            prob = min(asr[pj].probability, asr[pj + 1].probability)
            matched[pi] = (asr[pj].start_ms, asr[pj + 1].end_ms, prob, sim12)
        elif kind == "m21":
            sim21 = _pair_similarity(canon[pi], canon[pi + 1], asr[pj].text)
            st, en = asr[pj].start_ms, asr[pj].end_ms
            dur = max(2, en - st)
            w1 = max(1, len(canon[pi].norm))
            w2 = max(1, len(canon[pi + 1].norm))
            split = st + max(1, min(dur - 1, int(round(dur * w1 / float(w1 + w2)))))
            matched[pi] = (st, split, asr[pj].probability, sim21)
            matched[pi + 1] = (split, max(split + 1, en), asr[pj].probability, sim21)
        ci, cj = pi, pj
    return matched


def _load_audio_16k(audio_path: Path) -> tuple[np.ndarray, int]:
    """Load audio as 16 kHz mono float32 and return (samples, duration_ms)."""
    if not audio_path.is_file():
        raise err("NOT_FOUND", f"Audio file not found: {audio_path}", location={"audio_path": str(audio_path)})
    audio: np.ndarray
    sr: int
    try:
        audio, sr = sf.read(str(audio_path), dtype="float32", always_2d=False)
    except Exception:
        try:
            with wave.open(str(audio_path), "rb") as wf:
                sr = wf.getframerate()
                ch = wf.getnchannels()
                sw = wf.getsampwidth()
                raw = wf.readframes(wf.getnframes())
            if sw == 2:
                arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            elif sw == 4:
                arr = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
            else:
                raise ValueError(f"Unsupported sample width {sw}")
            audio = arr.reshape(-1, ch).mean(axis=1, dtype=np.float32) if ch > 1 else arr
        except Exception as exc:
            from vidcraft.render.ffmpeg_backend import extract_analysis_audio
            from vidcraft.settings import Settings

            try:
                with tempfile.TemporaryDirectory(prefix="vidcraft_align_aud_") as td:
                    wav_tmp = Path(td) / "in.wav"
                    extract_analysis_audio(Settings(), audio_path, wav_tmp, 3600.0)
                    audio, sr = sf.read(str(wav_tmp), dtype="float32", always_2d=False)
            except Exception as inner_exc:
                raise err(
                    "MEDIA",
                    f"Cannot decode audio for alignment: {inner_exc}",
                    location={"audio_path": str(audio_path)},
                ) from exc

    if getattr(audio, "ndim", 1) > 1:
        audio = audio.mean(axis=1, dtype="float32")
    audio = np.asarray(audio, dtype=np.float32)
    if audio.size == 0 or sr <= 0:
        raise err("MEDIA", "Audio stream is empty", location={"audio_path": str(audio_path)})
    if int(sr) != _TARGET_SR:
        ffmpeg_bin = shutil.which("ffmpeg")
        if ffmpeg_bin is not None:
            with tempfile.TemporaryDirectory(prefix="vidcraft_align_rs_") as td:
                src_wav = Path(td) / "src.wav"
                dst_wav = Path(td) / "dst16k.wav"
                sf.write(str(src_wav), audio, int(sr), subtype="FLOAT")
                proc = _ORIG_SUBPROCESS_RUN(
                    [
                        ffmpeg_bin, "-hide_banner", "-v", "error", "-y",
                        "-i", str(src_wav), "-ac", "1", "-ar", str(_TARGET_SR),
                        "-c:a", "pcm_s16le", str(dst_wav),
                    ],
                    capture_output=True, text=True, timeout=60, shell=False, check=False,
                )
                if proc.returncode == 0 and dst_wav.is_file():
                    audio, sr = sf.read(str(dst_wav), dtype="float32", always_2d=False)
                    audio = np.asarray(audio, dtype=np.float32)
        if int(sr) != _TARGET_SR:
            target_len = max(1, int(round(len(audio) * (_TARGET_SR / float(sr)))))
            old_idx = np.linspace(0.0, 1.0, num=len(audio), endpoint=False)
            new_idx = np.linspace(0.0, 1.0, num=target_len, endpoint=False)
            audio = np.interp(new_idx, old_idx, audio).astype(np.float32)

    duration_ms = int(round(len(audio) * 1000.0 / float(_TARGET_SR)))
    if duration_ms <= 0:
        raise err("MEDIA", "Audio duration must be positive", location={"audio_path": str(audio_path)})
    return audio, duration_ms


def _compute_rms_envelope(audio: np.ndarray) -> tuple[np.ndarray, float, int | None, int | None]:
    """Compute 10 ms frame RMS envelope, silence threshold, and speech onset/offset (ms)."""
    n_frames = len(audio) // _FRAME_SAMPLES
    if n_frames <= 0:
        rms = np.array([float(np.sqrt(np.mean(audio * audio)))], dtype=np.float32)
    else:
        trimmed = audio[: n_frames * _FRAME_SAMPLES].reshape(n_frames, _FRAME_SAMPLES)
        rms = np.sqrt(np.mean(trimmed * trimmed, axis=1, dtype=np.float32))
    peak_rms = float(np.percentile(rms, 95)) if rms.size else 0.0
    silence_thresh = max(1e-4, peak_rms * 0.05)
    active = np.where(rms >= silence_thresh)[0]
    onset_ms = int(active[0] * _FRAME_MS) if active.size else None
    offset_ms = int((active[-1] + 1) * _FRAME_MS) if active.size else None
    return rms, silence_thresh, onset_ms, offset_ms


def _enforce_monotonic_bounds(
    words: list[AlignedWord],
    source_offset_ms: int,
    duration_ms: int,
) -> list[AlignedWord]:
    """Guarantee sorted, non-overlapping [start_ms, end_ms] within [offset, offset + duration]."""
    if not words:
        return words
    total_start = source_offset_ms
    total_end = source_offset_ms + duration_ms
    n = len(words)

    starts = [w.start_ms for w in words]
    ends = [w.end_ms for w in words]

    prev_end = total_start
    for i in range(n):
        st = max(total_start, prev_end, min(starts[i], total_end - 1))
        en = max(st + 1, min(ends[i], total_end))
        starts[i] = st
        ends[i] = en
        prev_end = en

    for i in range(n - 1, -1, -1):
        max_end = total_end if i == n - 1 else starts[i + 1]
        if ends[i] > max_end:
            ends[i] = max(total_start + i + 1, max_end)
        if starts[i] >= ends[i]:
            starts[i] = max(total_start + i, ends[i] - 1)

    return [
        w.model_copy(update={"start_ms": starts[i], "end_ms": ends[i]})
        for i, w in enumerate(words)
    ]


_INTRA_TOKEN_LOOP_RE = re.compile(r"(.{1,4})\1{4,}")
_REPETITION_FLAG = "REPETITION_HALLUCINATION"


def _norm_rep_token(text: str) -> str:
    cleaned = _clean_match_form(text)
    if cleaned:
        return cleaned
    return unicodedata.normalize("NFC", text).strip().casefold()


def _is_intra_token_loop(text: str) -> bool:
    norm = _norm_rep_token(text)
    if len(norm) < 6:
        return False
    match = _INTRA_TOKEN_LOOP_RE.search(norm)
    if match is None:
        return False
    return (match.end() - match.start()) >= max(5, len(norm) // 2)


def _suppress_repetition_loops(
    words: list[_AsrWord],
    *,
    max_consecutive_repeats: int = 4,
) -> tuple[list[_AsrWord], list[tuple[int, int]]]:
    """Strip contiguous n-gram (>max_consecutive_repeats) or intra-token hallucination loops."""
    if not words:
        return [], []
    suppressed_spans: list[tuple[int, int]] = []
    stage1: list[_AsrWord] = []
    for w in words:
        if _is_intra_token_loop(w.text):
            suppressed_spans.append((w.start_ms, max(w.start_ms, w.end_ms)))
            continue
        stage1.append(w)

    norms = [_norm_rep_token(w.text) for w in stage1]
    cleaned: list[_AsrWord] = []
    idx = 0
    total = len(stage1)
    while idx < total:
        matched_burst_end: int | None = None
        for n_gram in range(1, 9):
            if idx + n_gram * (max_consecutive_repeats + 1) > total:
                continue
            pattern = norms[idx : idx + n_gram]
            if not any(pattern):
                continue
            repeats = 1
            pos = idx + n_gram
            while pos + n_gram <= total and norms[pos : pos + n_gram] == pattern:
                repeats += 1
                pos += n_gram
            if repeats > max_consecutive_repeats:
                # Also strip a trailing partial prefix of the looped n-gram right after the burst.
                partial = 0
                while pos + partial < total and partial < n_gram and norms[pos + partial] == pattern[partial]:
                    partial += 1
                matched_burst_end = pos + partial
                break
        if matched_burst_end is not None:
            b_start = stage1[idx].start_ms
            b_end = max(b_start, stage1[matched_burst_end - 1].end_ms)
            suppressed_spans.append((b_start, b_end))
            idx = matched_burst_end
            continue
        cleaned.append(stage1[idx])
        idx += 1
    return cleaned, suppressed_spans


def suppress_text_repetition_loops(
    text: str,
    *,
    max_consecutive_repeats: int = 4,
) -> tuple[str, bool]:
    """Strip contiguous n-gram or intra-token repetition hallucinations from decoded text."""
    tokens = text.split()
    if not tokens:
        return text, False
    pseudo = [_AsrWord(text=tok, start_ms=i, end_ms=i + 1, probability=1.0) for i, tok in enumerate(tokens)]
    cleaned, spans = _suppress_repetition_loops(pseudo, max_consecutive_repeats=max_consecutive_repeats)
    return " ".join(w.text for w in cleaned), bool(spans)


def _assemble_aligned_words(
    canon: list[_CanonicalToken],
    matched: dict[int, tuple[int, int, float, float]],
    duration_ms: int,
    source_offset_ms: int,
    rms_env: np.ndarray,
    silence_thresh: float,
    onset_ms: int | None,
    offset_ms: int | None,
    *,
    suppressed_spans: list[tuple[int, int]] | None = None,
) -> tuple[list[AlignedWord], float, list[str]]:
    """Build AlignedWord entries from DP anchors, interpolating only inside anchored spans."""
    n = len(canon)
    total_start = source_offset_ms
    total_end = source_offset_ms + duration_ms
    anchor_indices = sorted(matched.keys())
    result_flags: list[str] = []
    rep_spans = suppressed_spans or []

    if not anchor_indices:
        # Unmatched completely: pack tightly at source_offset_ms (1ms/word), NEVER stretch linearly.
        per_word_flags = ["alignment_unmatched"]
        res_flags = ["alignment_unmatched", "no_matched_anchors"]
        if rep_spans:
            per_word_flags.append(_REPETITION_FLAG)
            res_flags.append(_REPETITION_FLAG)
        raw_words = [
            AlignedWord(
                text=tok.text,
                start_ms=total_start + i,
                end_ms=total_start + i + 1,
                lang=tok.lang,
                confidence=0.0,
                aligned=False,
                review_flags=list(per_word_flags),
            )
            for i, tok in enumerate(canon)
        ]
        bounded = _enforce_monotonic_bounds(raw_words, source_offset_ms, duration_ms)
        return bounded, 0.0, res_flags

    slots: list[AlignedWord | None] = [None] * n
    for idx in anchor_indices:
        raw_st, raw_en, prob, sim = matched[idx]
        st = max(total_start, min(total_end - 1, source_offset_ms + max(0, raw_st)))
        en = max(st + 1, min(total_end, source_offset_ms + max(1, raw_en)))
        conf = round(max(0.0, min(1.0, prob * sim)), 4)
        slots[idx] = AlignedWord(
            text=canon[idx].text,
            start_ms=st,
            end_ms=en,
            lang=canon[idx].lang,
            confidence=conf,
            aligned=True,
            review_flags=[],
        )

    # Leading unmatched words before first anchor: keep anchored near first_anchor.start_ms, no linear spread from 0.
    first_idx = anchor_indices[0]
    if first_idx > 0:
        first_anchor = slots[first_idx]
        assert first_anchor is not None
        anchor_st = first_anchor.start_ms
        start_base = max(total_start, anchor_st - first_idx)
        for k in range(first_idx):
            slots[k] = AlignedWord(
                text=canon[k].text,
                start_ms=start_base + k,
                end_ms=start_base + k + 1,
                lang=canon[k].lang,
                confidence=0.0,
                aligned=False,
                review_flags=["alignment_unmatched"],
            )

    # Trailing unmatched words after last anchor: anchor immediately after last_anchor.end_ms.
    last_idx = anchor_indices[-1]
    if last_idx < n - 1:
        last_anchor = slots[last_idx]
        assert last_anchor is not None
        tail_count = (n - 1) - last_idx
        tail_base = min(last_anchor.end_ms, total_end - tail_count)
        for offset, k in enumerate(range(last_idx + 1, n)):
            slots[k] = AlignedWord(
                text=canon[k].text,
                start_ms=tail_base + offset,
                end_ms=tail_base + offset + 1,
                lang=canon[k].lang,
                confidence=0.0,
                aligned=False,
                review_flags=["alignment_unmatched"],
            )

    # Interior gaps bounded by two real matched anchors: proportional interpolation inside anchor interval.
    for left_idx, right_idx in zip(anchor_indices, anchor_indices[1:]):
        gap_count = right_idx - left_idx - 1
        if gap_count <= 0:
            continue
        left_anchor = slots[left_idx]
        right_anchor = slots[right_idx]
        assert left_anchor is not None and right_anchor is not None
        gap_start = left_anchor.end_ms
        gap_end = right_anchor.start_ms
        gap_ms = gap_end - gap_start
        if gap_ms >= gap_count:
            weights = [max(1, len(canon[k].norm)) for k in range(left_idx + 1, right_idx)]
            total_w = float(sum(weights))
            cursor = gap_start
            rem_ms = gap_ms
            for pos, k in enumerate(range(left_idx + 1, right_idx)):
                words_after = gap_count - pos - 1
                if pos == gap_count - 1:
                    w_end = gap_end
                else:
                    share = max(1, int(round(gap_ms * weights[pos] / total_w)))
                    share = min(share, rem_ms - words_after)
                    w_end = cursor + share
                slots[k] = AlignedWord(
                    text=canon[k].text,
                    start_ms=cursor,
                    end_ms=w_end,
                    lang=canon[k].lang,
                    confidence=0.0,
                    aligned=False,
                    review_flags=["alignment_interpolated"],
                )
                rem_ms -= (w_end - cursor)
                cursor = w_end
        else:
            for offset, k in enumerate(range(left_idx + 1, right_idx)):
                slots[k] = AlignedWord(
                    text=canon[k].text,
                    start_ms=gap_start + offset,
                    end_ms=gap_start + offset + 1,
                    lang=canon[k].lang,
                    confidence=0.0,
                    aligned=False,
                    review_flags=["alignment_unmatched"],
                )

    assembled = [w for w in slots if w is not None]
    bounded = _enforce_monotonic_bounds(assembled, source_offset_ms, duration_ms)

    # Validate and refine matched word timestamps against short-frame RMS energy envelope.
    peak_env = float(np.max(rms_env)) if rms_env.size else 0.0
    any_low_energy = False
    aligned_words: list[AlignedWord] = []
    for w in bounded:
        flags = list(w.review_flags)
        new_st, new_en = w.start_ms, w.end_ms
        if w.aligned and peak_env > 1e-4 and rms_env.size:
            rel_s = max(0, w.start_ms - source_offset_ms)
            rel_e = max(rel_s + 1, w.end_ms - source_offset_ms)
            f0 = min(len(rms_env) - 1, rel_s // _FRAME_MS)
            f1 = min(len(rms_env), max(f0 + 1, (rel_e + _FRAME_MS - 1) // _FRAME_MS))
            seg_env = rms_env[f0:f1]
            if float(np.max(seg_env)) < silence_thresh:
                flags.append("low_speech_energy")
                any_low_energy = True
            else:
                active_rel = np.where(seg_env >= silence_thresh)[0]
                if active_rel.size:
                    act_s = max(rel_s, (f0 + int(active_rel[0])) * _FRAME_MS)
                    act_e = min(rel_e, (f0 + int(active_rel[-1]) + 1) * _FRAME_MS)
                    if act_e - act_s >= 20:
                        new_st = source_offset_ms + act_s
                        new_en = source_offset_ms + act_e
        if rep_spans:
            rel_s = max(0, new_st - source_offset_ms)
            rel_e = max(rel_s + 1, new_en - source_offset_ms)
            if any(rel_e >= sp_s - 500 and rel_s <= sp_e + 500 for sp_s, sp_e in rep_spans):
                if _REPETITION_FLAG not in flags:
                    flags.append(_REPETITION_FLAG)
        aligned_words.append(w.model_copy(update={"start_ms": new_st, "end_ms": new_en, "review_flags": flags}))
    aligned_words = _enforce_monotonic_bounds(aligned_words, source_offset_ms, duration_ms)

    matched_list = [w for w in aligned_words if w.aligned]
    matched_ratio = round(len(matched_list) / float(n), 4)
    if matched_ratio < 1.0:
        result_flags.append("partial_alignment")
    if any_low_energy:
        result_flags.append("low_speech_energy")
    if rep_spans:
        result_flags.append(_REPETITION_FLAG)
    if matched_list and onset_ms is not None and offset_ms is not None:
        first_rel_end = matched_list[0].end_ms - source_offset_ms
        last_rel_start = matched_list[-1].start_ms - source_offset_ms
        if first_rel_end < onset_ms - 150 or last_rel_start > offset_ms + 150:
            result_flags.append("speech_boundary_mismatch")

    return aligned_words, matched_ratio, result_flags


def _validate_en_model_vs_langs(model: str, langs: set[str]) -> None:
    if Path(model).name.endswith(".en") or model.endswith(".en"):
        non_en = [lg for lg in sorted(langs) if lg != "en"]
        if non_en:
            raise err(
                "UNSUPPORTED",
                f"English-only Whisper checkpoint {model!r} cannot align languages: {', '.join(non_en)}",
                location={"model": model, "languages": non_en},
            )


@contextlib.contextmanager
def _temporary_offline_hub_env(hub_cache: Path | None):
    """Temporarily force HF_HUB_OFFLINE=1 and local cache paths in-process."""
    hf_hub, hf_home = _resolve_hub_cache_dirs(hub_cache)
    keys = ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_HUB_CACHE", "HF_HOME")
    prev_env = {k: os.environ.get(k) for k in keys}
    try:
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        if hf_hub is not None:
            os.environ["HF_HUB_CACHE"] = str(hf_hub)
        if hf_home is not None:
            os.environ["HF_HOME"] = str(hf_home)
        yield
    finally:
        for k, v in prev_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _decode_in_process(
    audio: np.ndarray,
    model: str,
    decoder_lang: str | None,
    requested_langs: list[str],
    hub_cache: Path | None,
) -> tuple[list[_AsrWord], str]:
    with _temporary_offline_hub_env(hub_cache):
        from faster_whisper import WhisperModel

        mp = Path(model).expanduser()
        if mp.is_dir():
            model_path = str(mp.resolve())
        else:
            try:
                from faster_whisper.utils import download_model

                model_path = str(Path(download_model(model, local_files_only=True)).resolve())
            except Exception as exc:
                raise err(
                    "NEEDS_MODEL",
                    f"Whisper model {model!r} is unavailable in local offline cache",
                    location={"model": model},
                ) from exc
        if not (Path(model_path) / "tokenizer.json").is_file():
            raise err("NEEDS_MODEL", "Local Whisper model is missing tokenizer.json", location={"model": model})

        model_obj = WhisperModel(model_path, device="cpu", compute_type="int8", local_files_only=True)
        available = getattr(model_obj, "supported_languages", None)
        tokenizer = getattr(model_obj, "hf_tokenizer", None)
        for rlang in requested_langs:
            if available is not None:
                if available == ["en"] and rlang != "en":
                    raise err("UNSUPPORTED", f"Model supports English only, not {rlang}")
                if rlang not in available:
                    raise err("UNSUPPORTED", f"Model does not support language: {rlang}")
            if tokenizer is not None and tokenizer.token_to_id(f"<|{rlang}|>") is None:
                raise err("UNSUPPORTED", f"Tokenizer has no token for language: {rlang}")

        def _transcribe(vad_filter: bool) -> list[_AsrWord]:
            sig_params: Mapping[str, inspect.Parameter] = {}
            try:
                sig_params = inspect.signature(model_obj.transcribe).parameters
                accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values())
            except (ValueError, TypeError):
                accepts_kw = False
            decode_kwargs: dict[str, Any] = {
                "language": decoder_lang,
                "beam_size": 5,
                "temperature": 0.0,
                "vad_filter": vad_filter,
                "word_timestamps": True,
                "condition_on_previous_text": False,
            }
            for opt_name, opt_val in (
                ("compression_ratio_threshold", 2.4),
                ("no_speech_threshold", 0.6),
                ("hallucination_silence_threshold", 1.0),
            ):
                if accepts_kw or opt_name in sig_params:
                    decode_kwargs[opt_name] = opt_val
            segs, _info = model_obj.transcribe(audio, **decode_kwargs)
            extracted: list[_AsrWord] = []
            for sg in segs:
                for w in (getattr(sg, "words", None) or []):
                    wt = str(getattr(w, "word", "") or "").strip()
                    if not wt:
                        continue
                    extracted.append(
                        _AsrWord(
                            text=wt,
                            start_ms=int(round(float(w.start) * 1000.0)),
                            end_ms=int(round(float(w.end) * 1000.0)),
                            probability=float(getattr(w, "probability", 0.0) or 0.0),
                        )
                    )
            return extracted

        words = _transcribe(True)
        if not words:
            words = _transcribe(False)
        return words, model_path


def _decode_subprocess(
    audio: np.ndarray,
    py_path: Path,
    model: str,
    decoder_lang: str | None,
    requested_langs: list[str],
    hub_cache: Path | None,
) -> tuple[list[_AsrWord], str]:
    with tempfile.TemporaryDirectory(prefix="vidcraft_align_") as td:
        wav_path = Path(td) / "audio16k.wav"
        sf.write(str(wav_path), audio, _TARGET_SR, subtype="PCM_16")
        cmd = [
            str(py_path),
            "-I",
            "-c",
            _SUBPROCESS_DECODE_SCRIPT,
            str(wav_path),
            model,
            decoder_lang or "",
            json.dumps(requested_langs),
        ]
        proc = _ORIG_SUBPROCESS_RUN(
            cmd,
            env=_offline_env(hub_cache),
            capture_output=True,
            text=True,
            timeout=_SUBPROCESS_TIMEOUT_SEC,
            check=False,
            shell=False,
        )
    stdout = (proc.stdout or "").strip()
    payload: dict[str, Any] = {}
    if stdout:
        last_line = stdout.splitlines()[-1]
        try:
            parsed = json.loads(last_line)
            if isinstance(parsed, dict):
                payload = parsed
        except json.JSONDecodeError:
            payload = {}
    if proc.returncode != 0 or not payload.get("ok"):
        err_info = payload.get("error")
        if isinstance(err_info, dict) and err_info.get("code"):
            raise err(
                str(err_info["code"]),
                str(err_info.get("message", "Forced alignment failed")),
                location={"model": model, "python": str(py_path)},
            )
        detail = (proc.stderr or stdout or "unknown subprocess failure")[-500:]
        if proc.returncode == 2:
            raise err("NEEDS_EXTRA", f"Configured Whisper Python lacks faster-whisper: {detail}")
        raise err("MEDIA", f"Whisper alignment subprocess failed: {detail}")
    raw_words = payload.get("words")
    if raw_words is None:
        raw_words = []
    if not isinstance(raw_words, list):
        raise err("MEDIA", "Whisper alignment subprocess returned non-list words payload", location={"model": model})
    words: list[_AsrWord] = []
    for w in raw_words:
        if not isinstance(w, dict):
            continue
        try:
            wt = str(w.get("text", "")).strip()
            st_ms = int(w["start_ms"])
            en_ms = int(w["end_ms"])
        except (KeyError, TypeError, ValueError):
            continue
        if not wt or en_ms < st_ms:
            continue
        prob_raw = w.get("probability", 0.0)
        if isinstance(prob_raw, (int, float)) and not isinstance(prob_raw, bool):
            prob_f = float(prob_raw)
            prob = max(0.0, min(1.0, prob_f)) if math.isfinite(prob_f) else 0.0
        else:
            prob = 0.0
        words.append(_AsrWord(text=wt, start_ms=st_ms, end_ms=en_ms, probability=prob))
    return words, str(payload.get("model_path") or model)


def alignment_available(
    *,
    model: str = "small",
    whisper_python: Path | None = None,
    hub_cache: Path | None = None,
) -> dict[str, Any]:
    """Non-throwing capability check for forced alignment runtime and offline model cache."""
    hf_hub, _ = _resolve_hub_cache_dirs(hub_cache)
    cache_str = str(hf_hub) if hf_hub is not None else None
    if whisper_python is None and _has_in_process_faster_whisper():
        try:
            with _temporary_offline_hub_env(hub_cache):
                from faster_whisper.utils import download_model

                mp = Path(model).expanduser()
                model_path = str(mp.resolve()) if mp.is_dir() else str(Path(download_model(model, local_files_only=True)).resolve())
                cached = (Path(model_path) / "tokenizer.json").is_file()
                return {
                    "available": cached,
                    "backend": "in_process" if cached else None,
                    "python": None,
                    "model": model,
                    "model_cached": cached,
                    "model_path": model_path if cached else None,
                    "hub_cache": cache_str,
                    "reason": None if cached else "Missing tokenizer.json in local model cache",
                }
        except Exception as exc:  # noqa: BLE001
            return {
                "available": False,
                "backend": None,
                "python": None,
                "model": model,
                "model_cached": False,
                "model_path": None,
                "hub_cache": cache_str,
                "reason": f"Offline model unavailable: {exc}",
            }

    py = _resolve_whisper_python(whisper_python)
    if py is None or not py.is_file():
        return {
            "available": False,
            "backend": None,
            "python": str(py) if py is not None else None,
            "model": model,
            "model_cached": False,
            "model_path": None,
            "hub_cache": cache_str,
            "reason": "faster-whisper is not installed and VIDCRAFT_WHISPER_PYTHON is not configured",
        }
    try:
        proc = _ORIG_SUBPROCESS_RUN(
            [str(py), "-I", "-c", _SUBPROCESS_CHECK_SCRIPT, model],
            env=_offline_env(hub_cache),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            shell=False,
        )
        info = json.loads((proc.stdout or "{}").strip().splitlines()[-1]) if (proc.stdout or "").strip() else {}
    except Exception as exc:  # noqa: BLE001
        return {
            "available": False,
            "backend": None,
            "python": str(py),
            "model": model,
            "model_cached": False,
            "model_path": None,
            "hub_cache": cache_str,
            "reason": f"Failed to probe Whisper Python: {exc}",
        }
    if not info.get("ok"):
        return {
            "available": False,
            "backend": None,
            "python": str(py),
            "model": model,
            "model_cached": False,
            "model_path": None,
            "hub_cache": cache_str,
            "reason": info.get("detail") or info.get("code") or "Whisper runtime/model unavailable",
        }
    return {
        "available": True,
        "backend": "subprocess",
        "python": str(py),
        "model": model,
        "model_cached": True,
        "model_path": info.get("model_path"),
        "hub_cache": cache_str,
        "reason": None,
    }


def align_script_to_audio(
    audio_path: Path,
    script: str,
    *,
    lang: str = "en",
    language_spans: list[dict[str, Any]] | None = None,
    model: str = "small",
    source_offset_ms: int = 0,
    whisper_python: Path | None = None,
    hub_cache: Path | None = None,
) -> AlignmentResult:
    """Align a canonical script to speech audio using offline Whisper ASR + DP matching."""
    if source_offset_ms < 0:
        raise err("SCHEMA", "source_offset_ms must be >= 0", location={"source_offset_ms": source_offset_ms})
    try:
        norm_lang = normalize_tag(lang)
    except ValueError as exc:
        raise err("SCHEMA", f"Invalid BCP-47 language tag: {lang!r}", location={"lang": lang}) from exc

    canon = _tokenize_script(script, norm_lang, language_spans)
    primary_langs = {
        wlang
        for tok in canon
        if (wlang := whisper_language(tok.lang)) is not None
    }
    if (wdefault := whisper_language(norm_lang)) is not None:
        primary_langs.add(wdefault)
    _validate_en_model_vs_langs(model, primary_langs)

    # Resolve engine before heavy audio loading when missing optional runtime.
    use_in_process = whisper_python is None and _has_in_process_faster_whisper()
    py_path = None if use_in_process else _resolve_whisper_python(whisper_python)
    if not use_in_process and (py_path is None or not py_path.is_file()):
        raise err(
            "NEEDS_EXTRA",
            "Forced alignment needs faster-whisper in-process or VIDCRAFT_WHISPER_PYTHON configured",
            location={"model": model},
            recoverable=True,
            suggestions=[{"hint": "Install the stt extra or set VIDCRAFT_WHISPER_PYTHON to a local faster-whisper env"}],
        )

    audio, duration_ms = _load_audio_16k(Path(audio_path))
    if duration_ms < len(canon):
        raise err(
            "MEDIA",
            f"Audio ({duration_ms} ms) is shorter than {len(canon)} script words",
            location={"audio_path": str(audio_path), "duration_ms": duration_ms},
        )
    rms_env, silence_thresh, onset_ms, offset_ms = _compute_rms_envelope(audio)

    # Respect explicit primary language when provided; only auto-detect when lang is mul/und.
    explicit_decoder_lang = whisper_language(norm_lang)
    decoder_lang = explicit_decoder_lang if explicit_decoder_lang is not None else (
        next(iter(primary_langs)) if len(primary_langs) == 1 else None
    )
    requested_langs = sorted(primary_langs)

    try:
        if use_in_process:
            raw_asr_words, resolved_model = _decode_in_process(audio, model, decoder_lang, requested_langs, hub_cache)
            backend_name = "faster-whisper"
        else:
            assert py_path is not None
            raw_asr_words, resolved_model = _decode_subprocess(audio, py_path, model, decoder_lang, requested_langs, hub_cache)
            backend_name = "faster-whisper-subprocess"
    except DomainError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise err("MEDIA", f"Forced alignment failed: {exc}", location={"audio_path": str(audio_path)}) from exc

    asr_words, suppressed_spans = _suppress_repetition_loops(raw_asr_words)
    asr_words = [w for w in asr_words if w.end_ms > w.start_ms]
    matched = _dp_align(canon, asr_words)
    aligned_words, matched_ratio, review_flags = _assemble_aligned_words(
        canon,
        matched,
        duration_ms,
        source_offset_ms,
        rms_env,
        silence_thresh,
        onset_ms,
        offset_ms,
        suppressed_spans=suppressed_spans,
    )
    return AlignmentResult(
        backend=backend_name,
        model=resolved_model,
        duration_ms=duration_ms,
        source_offset_ms=source_offset_ms,
        words=aligned_words,
        matched_ratio=matched_ratio,
        review_flags=review_flags,
        timing_source="forced_alignment",
    )

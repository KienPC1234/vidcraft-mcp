"""Optional local speech-to-text.

The model must already be on disk. This
module never downloads weights. Missing extra or missing weights yield a
clear NEEDS_EXTRA / NEEDS_MODEL error with setup instructions, never a
traceback and never a network fetch. Device auto-selects CUDA float16 when
ctranslate2 sees a GPU, else CPU int8 (no torch needed either way).
"""
from __future__ import annotations

import json
import math
import wave
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

from vidcraft.ai.options import SttOptions, SttSourceRange
from vidcraft.domain.errors import err
from vidcraft.domain.language import normalize_tag
from vidcraft.settings import Settings
from vidcraft.storage.jobs import JobContext

MAX_SEC_DEFAULT = 600.0


def lang_tag(*candidates: str | None) -> str:
    """BCP-47 tag for a transcript: explicit request wins, then the engine's
    detected language, then the honest 'und'. 'auto'/empty never become 'en':
    a tag says what the content is, not what we hoped it was (AGENTS §0.12).
    """
    for cand in candidates:
        if not cand:
            continue
        val = str(cand).strip()
        if val and val.lower() not in ("auto", "und"):
            try:
                return normalize_tag(val)
            except ValueError:
                continue
    return "und"


def whisper_language(language: str) -> str | None:
    """Convert a locale hint to a decoder language while retaining the full tag in results."""
    primary = language.split("-")[0].lower()
    if primary in ("", "auto", "und"):
        return None
    return {"cmn": "zh", "fil": "tl", "nb": "no", "nn": "no", "jv": "jw"}.get(primary, primary)


def _pick_device(prefer: str | None = None) -> tuple[str, str]:
    """Compute device, CPU-first by design.

    None/"auto" = CUDA float16 when ctranslate2 sees a GPU, else CPU int8.
    "cpu" pins CPU (no NVIDIA needed, ever). "cuda" pins GPU and fails
    loudly at load time if none exists — never a silent fallback.
    """
    want = (prefer or "auto").strip().lower()
    if want not in ("auto", "cpu", "cuda"):
        from vidcraft.domain.errors import err as _err

        raise _err("SCHEMA", "device must be auto|cpu|cuda",
                   location={"device": prefer})
    if want == "cpu":
        return "cpu", "int8"
    try:
        import ctranslate2

        has_cuda = int(ctranslate2.get_cuda_device_count() or 0) > 0
    except Exception:  # noqa: BLE001
        has_cuda = False
    if want == "cuda" or has_cuda:
        return "cuda", "float16"
    return "cpu", "int8"


def _local_model_path(want: str) -> Path:
    lp = Path(want).expanduser()
    if not lp.is_dir():
        try:
            from faster_whisper.utils import download_model

            lp = Path(download_model(want, local_files_only=True))
        except (OSError, ValueError, RuntimeError) as exc:
            raise err("NEEDS_MODEL", "Whisper model is unavailable in the local cache",
                      location={"model": want},
                      suggestions=[{"hint": "vidcraft models fetch --stt tiny or configure a local model"}]) from exc
    if not (lp / "tokenizer.json").is_file():
        raise err("NEEDS_MODEL", "The local Whisper model is missing tokenizer.json",
                  location={"model": want})
    return lp.resolve()


def _load_model(s: Settings, model: str | None, device: str | None = None,
                compute_type: str | None = None):
    # cheap local validation first: bad device fails before any heavy import.
    dev, _compute = _pick_device(device)
    try:
        import faster_whisper  # noqa: F401
    except ImportError as e:
        from vidcraft.domain.errors import err as _err

        raise _err("NEEDS_EXTRA", "Speech-to-text needs the optional stt extra "
                                  "(uv sync --extra stt); the editor never requires it",
                   location={}, recoverable=True,
                   suggestions=[{"hint": "uv sync --extra stt, then retry"}]) from e
    from faster_whisper import WhisperModel

    from vidcraft.media import model_cache as _mc

    want = model or s.whisper_model or "tiny"
    allow_cpu = (device or "auto").strip().lower() != "cuda"
    ct_key = (compute_type or "").strip().lower()
    lp = _local_model_path(want)
    # Changing vocabulary or config must invalidate a previously loaded model.
    files = (lp / name for name in ("model.bin", "tokenizer.json", "config.json",
                                    "vocabulary.json", "vocabulary.txt", "preprocessor_config.json"))
    stamps = tuple((file.name, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino)
                   for file in files if file.is_file() for st in (file.stat(),))
    key = ("fw", str(lp), stamps, dev, ct_key)
    model_obj, ref = _mc.get_or_load(
        key, lambda: _init_with_fallback(WhisperModel, str(lp), dev,
                                        allow_cpu=allow_cpu, compute_type=compute_type))
    return model_obj, ref


_CUDA_PRELOADED = False


def _preload_cuda_libs() -> list[str]:
    """Best-effort preload of pip-provided CUDA libs for ctranslate2.

    ctranslate2 4.9 links `libcublas.so.12`, while a modern host may only
    ship CUDA 13 and torch's cu13 wheels (whose libs sit in site-packages,
    not on the loader path). Loading the sonames by absolute path with
    RTLD_GLOBAL lets ctranslate2's later dlopen resolve them without a
    process-wide LD_LIBRARY_PATH. Order matters for cuDNN: sublibs first,
    dispatcher last. Never raises — a miss simply means the smoke probe
    below will fall back to CPU.
    """
    import ctypes
    import glob
    import sysconfig
    from pathlib import Path

    try:
        roots = {sysconfig.get_paths().get("purelib", ""),
                 sysconfig.get_paths().get("platlib", "")}
    except Exception:  # noqa: BLE001
        return []
    patterns = (
        "nvidia/cu13/lib/libcudart.so.13*",
        "nvidia/cu13/lib/libcublasLt.so.13*",
        "nvidia/cu13/lib/libcublas.so.13*",
        "nvidia/cuda_runtime/lib/libcudart.so.12*",
        "nvidia/cuda_nvrtc/lib/libnvrtc.so.12*",
        "nvidia/cublas/lib/libcublasLt.so.12*",
        "nvidia/cublas/lib/libcublas.so.12*",
        "nvidia/cudnn/lib/libcudnn_*.so.9*",
        "nvidia/cudnn/lib/libcudnn.so.9*",
    )
    loaded: list[str] = []
    for root in sorted(r for r in roots if r):
        for pat in patterns:
            for p in sorted(glob.glob(str(Path(root) / pat))):
                try:
                    ctypes.CDLL(p, mode=ctypes.RTLD_GLOBAL)
                    loaded.append(p)
                except Exception:  # noqa: BLE001 — try the next candidate
                    pass
    return loaded


def _ensure_cuda_libs() -> None:
    global _CUDA_PRELOADED
    if _CUDA_PRELOADED:
        return
    _CUDA_PRELOADED = True
    _preload_cuda_libs()


def _init_with_fallback(WhisperModel, name: str, dev: str,
                        allow_cpu: bool = False,
                        compute_type: str | None = None):
    """Init with compute fallback: float16 first on CUDA (fast), float32 if
    the GPU predates FP16 compute; int8 on CPU. Returns (model, ref).

    allow_cpu: device=auto may land on a GPU whose CUDA libs ctranslate2
    cannot load (e.g. a cuBLAS 12 build on a CUDA-13-only host). Falling back
    to the universal CPU int8 path keeps STT working; device=cuda stays loud.

    compute_type: explicit advanced option ("int8", "float16", ...); when set
    it is used verbatim instead of the automatic ladder, so a user asking for
    int8 on a GPU gets exactly that (and a loud error if it is unsupported).
    """
    if dev == "cuda":
        _ensure_cuda_libs()
    explicit = (compute_type or "").strip().lower()
    if explicit and explicit != "auto":
        computes = [explicit]
    else:
        computes = ["float16", "float32"] if dev == "cuda" else ["int8"]
    last: Exception | None = None
    for ct in computes:
        try:
            m = WhisperModel(name, device=dev, compute_type=ct)
            if dev == "cuda":
                # ctranslate2 loads cuBLAS/cuDNN lazily on the first encode;
                # a missing lib would otherwise explode mid-transcription
                # after the model already looked healthy. Force it now.
                import numpy as _np

                list(m.transcribe(_np.zeros(16000, dtype=_np.float32),
                                  vad_filter=False, word_timestamps=False)[0])
            tag = f"@{dev}/{ct}" if ct != computes[0] else f"@{dev}"
            return m, f"{name}{tag}"
        except Exception as e:  # noqa: BLE001 — try the next compute type
            last = e
    if dev == "cuda" and allow_cpu:
        try:
            m = WhisperModel(name, device="cpu", compute_type="int8")
            return m, f"{name}@cpu"
        except Exception:  # noqa: BLE001 — report the original CUDA failure
            pass
    from vidcraft.domain.errors import err as _err

    raise _err("MEDIA", f"Whisper init failed on {dev} ({last})",
               location={"model": name}, recoverable=True,
               suggestions=[{"hint": "use device=cpu for the universal int8 path"}]) from last


def _has_faster_whisper() -> bool:
    """Presence check without importing (import costs seconds)."""
    import importlib.util as _ilu

    try:
        return _ilu.find_spec("faster_whisper") is not None
    except Exception:  # noqa: BLE001
        return False


_ENGINE_ALIASES = {"whispercpp": "whisper.cpp", "cpp": "whisper.cpp",
                   "faster_whisper": "faster-whisper"}


def _pick_engine(explicit: str | None) -> str:
    """Resolve an STT backend through the open registry.

    Explicit names are only validated (so a caller can inspect a backend it
    will install later); `auto` requires at least one usable backend, with a
    typed NEEDS_EXTRA error when none is present. Third-party engines appear
    here as soon as they register, with no change to this module.
    """
    from vidcraft.ai.registry import registry as _reg

    want = (explicit or "auto").strip()
    if want.lower() in _ENGINE_ALIASES:
        want = _ENGINE_ALIASES[want.lower()]
    if want.lower() != "auto":
        backend = _reg.get("stt", want)
        if backend is None:
            from vidcraft.domain.errors import err as _err

            names = [b.name for b in _reg.list("stt")]
            raise _err("SCHEMA",
                       f"engine must be auto|{'|'.join(names)}",
                       location={"engine": explicit},
                       suggestions=[{"engine": n} for n in ["auto", *names]])
        return backend.name
    return _reg.resolve("stt", "auto").name


def _stt_opts(*, model: str | None = None, language: str | None = None,
              max_sec: float = MAX_SEC_DEFAULT, device: str | None = None,
              engine: str | None = None, binary: str | None = None,
              compute_type: str | None = None, beam_size: int | None = None,
              vad: bool | None = None, word_timestamps: bool | None = None,
              temperature: float | None = None,
              task: str | None = None, vad_threshold: float | None = None,
              min_silence_ms: int | None = None,
              speech_pad_ms: int | None = None,
              initial_prompt: str | None = None, mixed_language: bool | None = None,
              hotwords: list[str] | None = None) -> tuple[SttOptions, Any]:
    """Build typed SttOptions, resolving named model presets first.

    A preset name (from the user models file) wins over a raw path; raw paths
    and HF cache names pass through unchanged. Backend-specific extras ride
    in preset options and are merged with explicit kwargs winning.
    """
    from vidcraft.ai import models as _models

    preset, model_arg = _models.resolve_for("stt", (model or "").strip())
    base: dict[str, Any] = {"backend": engine or "auto",
                            "model": model_arg,
                            "device": device or "auto",
                            "language": language or "",
                            "max_sec": max_sec,
                            "binary": binary or ""}
    if preset is not None:
        base.update(dict(preset.options or {}))
        base["backend"] = engine if engine and engine != "auto" else preset.backend
        base["language"] = language if language is not None else ("" if mixed_language else preset.language)
        base["device"] = device if device and device != "auto" else preset.device
        base["model"] = model_arg
        base["max_sec"] = max_sec
        if binary:
            base["binary"] = binary
    if compute_type is not None:
        base["compute_type"] = compute_type
    if beam_size is not None:
        base["beam_size"] = beam_size
    if vad is not None:
        base["vad"] = vad
    if word_timestamps is not None:
        base["word_timestamps"] = word_timestamps
    if temperature is not None:
        base["temperature"] = temperature
    if task is not None:
        base["task"] = task
    if vad_threshold is not None:
        base["vad_threshold"] = vad_threshold
    if min_silence_ms is not None:
        base["min_silence_ms"] = min_silence_ms
    if speech_pad_ms is not None:
        base["speech_pad_ms"] = speech_pad_ms
    if initial_prompt is not None:
        base["initial_prompt"] = initial_prompt
    if mixed_language is not None:
        base["mixed_language"] = mixed_language
    if hotwords is not None:
        base["hotwords"] = hotwords
    if base.get("mixed_language"):
        base.setdefault("min_silence_ms", 600)
    try:
        return SttOptions(**base), preset
    except Exception as e:  # noqa: BLE001 — pydantic message is machine-first
        from vidcraft.domain.errors import err as _err

        raise _err("SCHEMA", f"bad STT options: {e}",
                   location={"model": model, "engine": engine}) from e


def run_faster_whisper(s: Settings, wav: str, opts: Any) -> dict:
    """faster-whisper transcription of an extracted 16 kHz mono wav.

    The wav is already decoded by the pinned ffmpeg; it is read with
    soundfile (instead of faster-whisper's PyAV path) and transcribed with
    VAD + word timings. Returns cues + detected language + word count.
    """
    model_name = opts.model or s.whisper_model
    if opts.task == "translate" and (
            model_name == "turbo" or "large-v3-turbo" in model_name.lower()):
        raise err("UNSUPPORTED", "Whisper Turbo does not translate speech into English",
                  suggestions=[{"action": "use a multilingual Whisper checkpoint such as small or large-v3"}])
    model_obj, model_ref = _load_model(s, opts.model or None,
                                       opts.device,
                                       compute_type=opts.compute_type or None)
    if opts.task == "translate" and "large-v3-turbo" in model_ref.lower():
        raise err("UNSUPPORTED", "Whisper Turbo does not translate speech into English")
    language = whisper_language(opts.language)
    available = getattr(model_obj, "supported_languages", None)
    if available is not None:
        if available == ["en"] and (opts.mixed_language or opts.task == "translate"):
            raise err("UNSUPPORTED", "This Whisper checkpoint supports English transcription only")
        tokenizer = getattr(model_obj, "hf_tokenizer", None)
        if language and (language not in available or (
                tokenizer is not None and tokenizer.token_to_id(f"<|{language}|>") is None)):
            raise err("UNSUPPORTED", "The Whisper checkpoint does not support the requested language",
                      location={"language": opts.language, "decoder_language": language},
                      suggestions=[{"action": "use auto language detection or a suitable multilingual checkpoint"}])
    # Feed a 16 kHz mono float32 array instead of the file path:
    # faster-whisper's own decoder goes through PyAV (`metadata_errors=...`),
    # which some PyAV releases reject. The caller already extracted exactly
    # this layout with the pinned ffmpeg, so decode with soundfile and skip
    # that path entirely.
    import soundfile as _sf

    audio, audio_sr = _sf.read(wav, dtype="float32", always_2d=False)
    if getattr(audio, "ndim", 1) > 1:
        audio = audio.mean(axis=1, dtype="float32")
    if int(audio_sr) != 16000:
        raise RuntimeError(f"STT audio extract gave {audio_sr} Hz, expected 16000")
    gen: dict[str, Any] = {"beam_size": int(opts.beam_size),
                           "vad_filter": bool(opts.vad),
                           "word_timestamps": bool(opts.word_timestamps),
                           "temperature": float(opts.temperature),
                           "task": str(getattr(opts, "task", "") or "transcribe")}
    if bool(opts.vad):
        gen["vad_parameters"] = {
            "threshold": float(getattr(opts, "vad_threshold", 0.5) or 0.0),
            "min_silence_duration_ms": int(getattr(opts, "min_silence_ms", 2000) or 0),
            "speech_pad_ms": int(getattr(opts, "speech_pad_ms", 400) or 0),
        }
    if opts.initial_prompt:
        gen["initial_prompt"] = opts.initial_prompt
    if opts.mixed_language:
        gen["multilingual"] = True
        gen["condition_on_previous_text"] = False
    if opts.hotwords:
        gen["hotwords"] = ", ".join(opts.hotwords)
    decode = True
    if (opts.mixed_language or opts.vad_separate_windows) and opts.vad:
        from faster_whisper.vad import VadOptions, get_speech_timestamps

        # Separate the source windows to preserve long pauses and give
        # mixed-language requests fresh detection at each speech boundary.
        gen["condition_on_previous_text"] = False
        windows = get_speech_timestamps(audio, VadOptions(**gen.pop("vad_parameters")))
        decode = bool(windows)
        gen["clip_timestamps"] = [position / audio_sr for cue in windows
                                  for position in (cue["start"], cue["end"])]
        gen["vad_filter"] = False
    segments, info = model_obj.transcribe(audio, language=language, **gen) if decode else ((), None)
    detected = str(getattr(info, "language", "") or "")
    cues: list[dict[str, Any]] = []
    for sg in segments:
        text = (sg.text or "").strip()
        st, en = int(round(sg.start * 1000.0)), int(round(sg.end * 1000.0))
        if not text or en <= st:
            continue
        words: list[dict[str, Any]] = []
        for w in (getattr(sg, "words", None) or []):
            try:
                ws, we = int(round(w.start * 1000.0)), int(round(w.end * 1000.0))
            except (AttributeError, TypeError, ValueError):
                continue
            wt = str(getattr(w, "word", "") or "").strip()
            if wt and min(we, en) > max(ws, st) and ws >= st - 200 and we <= en + 200:
                item: dict[str, Any] = {
                    "start_ms": max(ws, st),
                    "end_ms": min(we, en),
                    "text": wt,
                }
                prob = getattr(w, "probability", None)
                if isinstance(prob, (int, float)) and not isinstance(prob, bool) and math.isfinite(prob):
                    item["confidence"] = round(max(0.0, min(1.0, float(prob))), 4)
                words.append(item)
        words.sort(key=lambda x: (x["start_ms"], x["end_ms"]))
        clean_words: list[dict[str, Any]] = []
        prev_end = st
        for item in words:
            w_st = max(item["start_ms"], prev_end)
            w_en = item["end_ms"]
            if w_en <= w_st:
                continue
            item["start_ms"] = w_st
            item["end_ms"] = w_en
            clean_words.append(item)
            prev_end = w_en
        words = clean_words
        cue: dict[str, Any] = {"start_ms": st, "end_ms": en, "text": text, "words": words}
        signals: dict[str, float] = {}
        for key in ("avg_logprob", "no_speech_prob", "compression_ratio"):
            score = getattr(sg, key, None)
            if score is not None and math.isfinite(score):
                signals[key] = round(float(score), 4)
        cue.update(signals)
        review = []
        terms = text.casefold().split()
        if signals.get("compression_ratio", 0) > 2.4 or (
                len(terms) >= 6 and Counter(terms).most_common(1)[0][1] * 4 >= len(terms) * 3):
            review.append("repeated_text")
        if signals.get("avg_logprob", 0) < -1.0:
            review.append("low_decode_score")
        if signals.get("no_speech_prob", 0) > 0.6:
            review.append("high_no_speech_probability")
        if review:
            cue["review_flags"] = review
        cues.append(cue)
    backend_name = ("cpu" if model_ref.endswith("@cpu") else
                    "cuda" if "@cuda" in model_ref else "cpu")
    probability = getattr(info, "language_probability", None)
    if (language is not None or not cues or not isinstance(probability, (int, float))
            or not math.isfinite(probability) or not 0 <= probability <= 1):
        probability = None
    return {"cues": cues, "model": model_ref, "detected": detected,
            "language_probability": probability,
            "backend": backend_name,
            "words": sum(len(c.get("words", [])) for c in cues)}


def run_whisper_cpp(s: Settings, wav: str, opts: Any) -> dict:
    """whisper.cpp transcription of an extracted 16 kHz mono wav.

    Segment timings only (no word tokens on long-stable flags); the caller
    marks word_timestamps as unavailable. Model is the preset path, the
    opts.model path, or the legacy WHISPER_MODEL value.
    """
    if str(getattr(opts, "task", "") or "transcribe") == "translate":
        from vidcraft.domain.errors import err as _err

        raise _err("UNSUPPORTED", "task=translate needs backend=faster-whisper; "
                                  "whisper.cpp only transcribes",
                   location={"task": "translate", "backend": "whisper.cpp"},
                   suggestions=[{"backend": "faster-whisper"}])
    from vidcraft.media import stt_cpp as _cpp

    model_name = opts.model or s.whisper_model or "tiny"
    if opts.mixed_language or opts.hotwords:
        raise err("UNSUPPORTED", "Mixed-language decoding and hotwords require faster-whisper")
    rep = _cpp.transcribe_wav(s, wav, model_name, whisper_language(opts.language),
                              opts.binary or None, float(opts.max_sec))
    # whisper.cpp -oj emits segment timings only (no word tokens on
    # long-stable flags); word timings need the faster-whisper engine.
    for c in rep.get("cues", []) or []:
        c.setdefault("words", [])
    rep["words"] = 0
    rep["note"] = (rep.get("note", "")
                   + " word timings need backend=faster-whisper.").strip()
    return rep


def _source_range_cues(cues: list[dict], window: SttSourceRange, samples: int) -> list[dict]:
    """Translate decoder-local millisecond timings back to source milliseconds."""
    # 16 kHz PCM has exactly 16 samples per millisecond. Do not report a
    # timestamp past the audio returned by the bounded decode.
    limit = min(window.duration_ms, samples // 16)
    result = []
    for cue in cues:
        start = max(0, min(limit, round(cue["start_ms"])))
        end = max(0, min(limit, round(cue["end_ms"])))
        if end <= start:
            continue
        words = []
        for word in cue.get("words") or ():
            word_start = max(start, round(word["start_ms"]))
            word_end = min(end, round(word["end_ms"]))
            if word_end > word_start:
                words.append({**word, "start_ms": window.start_ms + word_start,
                              "end_ms": window.start_ms + word_end})
        result.append({**cue, "start_ms": window.start_ms + start,
                       "end_ms": window.start_ms + end, "words": words})
    return result


def _decode_stt(s: Settings, source: Path, opts: SttOptions, source_range: SttSourceRange | None,
                ctx: JobContext | None, *, report_progress: bool = True) -> dict:
    import tempfile

    from vidcraft.ai.registry import registry
    from vidcraft.render.ffmpeg_backend import extract_analysis_audio

    with tempfile.TemporaryDirectory(prefix="vidcraft_stt_") as td:
        wav = Path(td) / "in.wav"
        if ctx is not None and report_progress:
            ctx.progress("extracting_audio", 0, 2)
        bounds = (source_range.start_ms, source_range.end_ms) if source_range is not None else None
        extract_analysis_audio(s, source, wav, opts.max_sec, ctx, source_range_ms=bounds)
        samples = 0
        if source_range is not None:
            try:
                with wave.open(str(wav), "rb") as buffer:
                    samples = buffer.getnframes()
            except (OSError, EOFError, wave.Error) as exc:
                raise err("MEDIA", "The requested source audio window could not be decoded") from exc
        if ctx is not None:
            ctx.check()
            if report_progress:
                ctx.progress("transcribing", 1, 2)
        plugin = registry.resolve("stt", opts.backend)
        if source_range is not None and samples == 0:
            return {"cues": [], "words": 0, "note": "No audio samples in the source range. "}
        result = plugin.handler.transcribe(s, str(wav), opts)
        if ctx is not None:
            ctx.check()
        if source_range is not None:
            result["cues"] = _source_range_cues(result["cues"], source_range, samples)
            result["words"] = sum(len(cue["words"]) for cue in result["cues"])
        return result


def transcribe(s: Settings, project_id: str, asset_id: str,
               model: str | None = None, language: str | None = None,
               max_sec: float = MAX_SEC_DEFAULT,
               device: str | None = None, engine: str | None = None,
               binary: str | None = None,
               compute_type: str | None = None,
               beam_size: int | None = None, vad: bool | None = None,
               word_timestamps: bool | None = None,
               temperature: float | None = None,
               task: str | None = None, vad_threshold: float | None = None,
               min_silence_ms: int | None = None,
               speech_pad_ms: int | None = None,
               initial_prompt: str | None = None, *, mixed_language: bool | None = None,
               hotwords: list[str] | None = None,
               source_range: SttSourceRange | None = None,
               chunked: bool = False,
               ctx: JobContext | None = None) -> dict:
    """Transcribe an ingested audio/video asset to timed cues (local only).

    device: auto (CUDA when present, else CPU) | cpu (never needs NVIDIA) |
    cuda (fails loudly without a GPU). Tiny models run realtime-ish on CPU.
    engine: auto | faster-whisper | whisper.cpp | <registered plugin>
    (Vulkan-capable whisper.cpp builds exist; point WHISPER_CPP_BIN at one).
    model: preset name, local path, or HF cache name. task: transcribe keeps
    the source language, translate renders English (faster-whisper only;
    whisper.cpp ignores it). The advanced options (compute_type, beam_size,
    vad + vad_threshold/min_silence_ms/speech_pad_ms, word_timestamps,
    temperature, initial_prompt) are validated up front and override preset
    values. No engine ever downloads weights. A source range returns review
    cues on the full source clock and cannot be attached as a whole transcript.
    """
    from vidcraft.app.assets import _resolve_asset, get_assets_manifest
    from vidcraft.media import probe as _probe
    from vidcraft.settings import is_path_allowed
    from vidcraft.storage.store import sha256_file

    if chunked and source_range is not None:
        raise err("SCHEMA", "Chunked transcription cannot be combined with a source range")
    manifest = get_assets_manifest(s, project_id)
    info = manifest.get(asset_id)
    if info is None:
        from vidcraft.domain.errors import err as _err

        raise _err("NOT_FOUND", f"Asset {asset_id} not ingested",
                   location={"asset_id": asset_id})
    src = _resolve_asset(s, project_id, info).resolve()
    if not is_path_allowed(s, src):
        raise err("POLICY", "Media is outside approved roots", location={"asset_id": asset_id})
    if not src.is_file():
        from vidcraft.domain.errors import err as _err

        raise _err("ASSET_OFFLINE", f"Footage for {asset_id} is offline",
                   location={"asset_id": asset_id})
    try:
        meta = _probe.probe(s, src)
        duration = float(meta.get("duration", 0) or 0)
    except Exception as e:  # noqa: BLE001
        from vidcraft.domain.errors import err as _err

        raise _err("MEDIA", f"Cannot probe {asset_id}: {e}",
                   location={"asset_id": asset_id}) from e
    if not math.isfinite(duration) or duration <= 0 or (source_range is None and duration > max_sec):
        from vidcraft.domain.errors import err as _err

        raise _err("SCHEMA", f"STT needs 0 < duration <= {max_sec}s (got {duration:.1f}s); "
                             "split the asset or raise max_sec deliberately",
                   location={"asset_id": asset_id, "duration": duration})
    if source_range is not None and (
            source_range.end_ms > Decimal(str(duration)) * 1000
            or not math.isfinite(max_sec)
            or source_range.duration_ms > Decimal(str(max_sec)) * 1000):
        raise err("SCHEMA", "Source range exceeds the asset duration or the requested analysis limit",
                  location={"asset_id": asset_id, "source_range": source_range.model_dump()})
    if not meta["has_audio"]:
        from vidcraft.domain.errors import err as _err

        raise _err("SCHEMA", f"Asset {asset_id} has no audio track to transcribe",
                   location={"asset_id": asset_id})
    opts, preset = _stt_opts(
        model=model, language=language, max_sec=max_sec, device=device,
        engine=engine, binary=binary, compute_type=compute_type,
        beam_size=beam_size, vad=vad, word_timestamps=word_timestamps,
        temperature=temperature, task=task, vad_threshold=vad_threshold,
        min_silence_ms=min_silence_ms, speech_pad_ms=speech_pad_ms,
        initial_prompt=initial_prompt, mixed_language=mixed_language, hotwords=hotwords)
    if ctx is not None and opts.binary:
        raise err("POLICY", "Configure the whisper.cpp binary in the host environment")
    eng = _pick_engine(opts.backend)
    if eng == "whisper.cpp" and (opts.task == "translate" or opts.mixed_language or opts.hotwords):
        raise err("UNSUPPORTED", "Translation, mixed-language decoding and hotwords require faster-whisper")
    source_stat = src.stat()
    source_sha = info.get("sha256", "")
    if chunked:
        from vidcraft.media.stt_chunks import transcribe_chunks

        return transcribe_chunks(
            s, project_id, asset_id, src, source_stat, source_sha, int(Decimal(str(duration)) * 1000),
            opts, eng, allow_registered_path=preset is not None or not opts.model, ctx=ctx,
        )
    if not info.get("rel") and source_sha and sha256_file(src) != source_sha:
        raise err("CONFLICT", "Linked media differs from the ingested source",
                  location={"asset_id": asset_id},
                  suggestions=[{"action": "project_maintain(relink)"}])
    rep = _decode_stt(s, src, opts, source_range, ctx)
    final_stat = src.stat()
    if (final_stat.st_size, final_stat.st_mtime_ns, final_stat.st_ino) != (
            source_stat.st_size, source_stat.st_mtime_ns, source_stat.st_ino):
        raise err("CONFLICT", "Media changed while transcribing", location={"asset_id": asset_id})
    rep["source_sha256"] = source_sha
    rep["task"] = opts.task
    rep["asset_id"] = asset_id
    rep["engine"] = eng
    if source_range is not None:
        rep["source_range"] = source_range.model_dump()
        rep["attached"] = False
        rep["requires_review"] = bool(rep["cues"])
    detected = rep.pop("detected", "") if rep["cues"] else ""
    rep["language"] = "mul" if opts.mixed_language and rep["cues"] else lang_tag(opts.language, detected)
    rep["language_mode"] = "mixed" if opts.mixed_language else ("hint" if opts.language else "auto")
    rep["detected_language"] = lang_tag(detected) if not opts.language else None
    rep["model"] = str(rep.get("model") or "")
    rep.setdefault("note", "")
    rep["note"] = (rep["note"] +
                   "machine transcript, unverified — review before captioning").strip()
    if source_range is not None and len(json.dumps(rep, ensure_ascii=False).encode("utf-8")) > 256 * 1024:
        raise err("SCHEMA", "The source-range transcript exceeds the response limit",
                  suggestions=[{"action": "request a shorter source range"}])
    return rep

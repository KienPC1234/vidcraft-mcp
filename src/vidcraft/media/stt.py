"""Optional local speech-to-text (P3 extra, never a default dependency).

faster-whisper only, fully offline: the model must already be on disk — this
module never downloads weights. Missing extra or missing weights yield a
clear NEEDS_EXTRA / NEEDS_MODEL error with setup instructions, never a
traceback and never a network fetch. Device auto-selects CUDA float16 when
ctranslate2 sees a GPU, else CPU int8 (no torch needed either way).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from vidcraft.settings import Settings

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
            return val
    return "und"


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
    lp = Path(str(want)).expanduser()
    if lp.exists():
        key = ("fw", f"path:{lp}", dev, ct_key)
    else:
        key = ("fw", f"cached:{want}", dev, ct_key)

    def _init():
        # local path wins; otherwise only an already-cached checkpoint is used.
        # faster-whisper would download from the Hub on first use — we refuse
        # to trigger that implicitly (license-by-design + offline-first), so
        # force the Hub client offline for the duration of the load.
        import os as _os

        _prev = _os.environ.get("HF_HUB_OFFLINE")
        _os.environ["HF_HUB_OFFLINE"] = "1"
        try:
            if lp.exists():
                return _init_with_fallback(WhisperModel, str(lp), dev,
                                           allow_cpu=allow_cpu,
                                           compute_type=compute_type)
            try:
                from huggingface_hub import scan_cache_dir  # type: ignore
            except ImportError:
                scan_cache_dir = None  # type: ignore
            cached = False
            if scan_cache_dir is not None:
                try:
                    for repo in scan_cache_dir().repos:
                        if want.replace("/", "--") in str(repo.repo_id):
                            cached = True
                            break
                except Exception:  # noqa: BLE001 — unreadable means not cached
                    cached = False
            if not cached:
                from vidcraft.domain.errors import err as _err

                raise _err("NEEDS_MODEL", f"Whisper model '{want}' is not on disk; "
                                          "VIDCraft never downloads weights implicitly",
                           location={"model": want}, recoverable=True,
                           suggestions=[{"hint": "explicit opt-in fetch: "
                                                 "vidcraft models fetch --stt tiny "
                                                 "(or set WHISPER_MODEL to a local directory)"}])
            return _init_with_fallback(WhisperModel, want, dev,
                                       allow_cpu=allow_cpu,
                                       compute_type=compute_type)
        finally:
            if _prev is None:
                _os.environ.pop("HF_HUB_OFFLINE", None)
            else:
                _os.environ["HF_HUB_OFFLINE"] = _prev

    model_obj, ref = _mc.get_or_load(key, _init)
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
              initial_prompt: str | None = None) -> Any:
    """Build typed SttOptions, resolving named model presets first.

    A preset name (from the user models file) wins over a raw path; raw paths
    and HF cache names pass through unchanged. Backend-specific extras ride
    in preset options and are merged with explicit kwargs winning.
    """
    from vidcraft.ai import SttOptions
    from vidcraft.ai import models as _models

    preset, model_arg = _models.resolve_for("stt", (model or "").strip())
    base: dict[str, Any] = {"backend": engine or "auto",
                            "model": model_arg,
                            "device": device or "auto",
                            "language": language or "",
                            "max_sec": max_sec,
                            "binary": binary or ""}
    if preset is not None:
        base["backend"] = (engine or preset.backend or "auto")
        base["language"] = (language or preset.language or "")
        base["device"] = (device or preset.device or "auto")
        base.update(dict(preset.options or {}))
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
    model_obj, model_ref = _load_model(s, opts.model or None,
                                       opts.device,
                                       compute_type=opts.compute_type or None)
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
    segments, info = model_obj.transcribe(
        audio, language=opts.language or None, **gen)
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
            if wt and we > ws and ws >= st - 200 and we <= en + 200:
                words.append({"start_ms": max(ws, st), "end_ms": min(we, en),
                              "text": wt})
        words.sort(key=lambda x: x["start_ms"])
        cues.append({"start_ms": st, "end_ms": en, "text": text, "words": words})
    backend_name = ("cpu" if model_ref.endswith("@cpu") else
                    "cuda" if "@cuda" in model_ref else "cpu")
    return {"cues": cues, "model": model_ref, "detected": detected,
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
    rep = _cpp.transcribe_wav(s, wav, model_name, opts.language or None,
                              opts.binary or None, float(opts.max_sec))
    # whisper.cpp -oj emits segment timings only (no word tokens on
    # long-stable flags); word timings need the faster-whisper engine.
    for c in rep.get("cues", []) or []:
        c.setdefault("words", [])
    rep["words"] = 0
    rep["detected"] = ""
    rep["note"] = (rep.get("note", "")
                   + " word timings need backend=faster-whisper.").strip()
    return rep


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
               initial_prompt: str | None = None) -> dict:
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
    values. No engine ever downloads weights.
    """
    import subprocess
    import tempfile

    from vidcraft.app.assets import _resolve_asset, get_assets_manifest
    from vidcraft.media import probe as _probe

    manifest = get_assets_manifest(s, project_id)
    info = manifest.get(asset_id)
    if info is None:
        from vidcraft.domain.errors import err as _err

        raise _err("NOT_FOUND", f"Asset {asset_id} not ingested",
                   location={"asset_id": asset_id})
    src = _resolve_asset(s, project_id, info)
    if not src.exists():
        from vidcraft.domain.errors import err as _err

        raise _err("ASSET_OFFLINE", f"Footage for {asset_id} is offline",
                   location={"asset_id": asset_id})
    try:
        duration = float(_probe.probe(s, src).get("duration", 0) or 0)
    except Exception as e:  # noqa: BLE001
        from vidcraft.domain.errors import err as _err

        raise _err("MEDIA", f"Cannot probe {asset_id}: {e}",
                   location={"asset_id": asset_id}) from e
    if duration <= 0 or duration > max_sec:
        from vidcraft.domain.errors import err as _err

        raise _err("SCHEMA", f"STT needs 0 < duration <= {max_sec}s (got {duration:.1f}s); "
                             "split the asset or raise max_sec deliberately",
                   location={"asset_id": asset_id, "duration": duration})
    if info.get("kind") not in ("audio", "video") and not info.get("has_audio"):
        from vidcraft.domain.errors import err as _err

        raise _err("SCHEMA", f"Asset {asset_id} has no audio track to transcribe",
                   location={"asset_id": asset_id})
    opts, _preset = _stt_opts(
        model=model, language=language, max_sec=max_sec, device=device,
        engine=engine, binary=binary, compute_type=compute_type,
        beam_size=beam_size, vad=vad, word_timestamps=word_timestamps,
        temperature=temperature, task=task, vad_threshold=vad_threshold,
        min_silence_ms=min_silence_ms, speech_pad_ms=speech_pad_ms,
        initial_prompt=initial_prompt)
    eng = _pick_engine(opts.backend)
    with tempfile.TemporaryDirectory(prefix="vidcraft_stt_") as td:
        wav = str(Path(td) / "in.wav")
        cmd = [s.ffmpeg_bin, "-hide_banner", "-y", "-i", str(src),
               "-vn", "-ac", "1", "-ar", "16000", "-f", "wav", wav]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=300, shell=False)
        except FileNotFoundError as e:
            raise RuntimeError("ffmpeg not found") from e
        if r.returncode != 0:
            raise RuntimeError(f"audio extract failed: {(r.stderr or '')[-500:]}")
        from vidcraft.ai.registry import registry as _reg

        plugin = _reg.resolve("stt", opts.backend)
        rep = plugin.handler.transcribe(s, wav, opts)
        backend_name = str(rep.get("backend") or "")
        model_ref = str(rep.get("model") or "")
        if engine is None or str(engine).strip().lower() == "auto":
            if backend_name == "cpu" and opts.device != "cpu":
                rep["note"] = ("CUDA init failed in this environment; STT ran on "
                               "CPU int8 instead. ")
        rep["asset_id"] = asset_id
        rep["engine"] = eng
        rep["language"] = lang_tag(opts.language, rep.pop("detected", ""))
        rep["model"] = str(rep.get("model") or model_ref)
        rep.setdefault("note", "")
        rep["note"] = (rep["note"] +
                       "machine transcript, unverified — review before captioning").strip()
        return rep

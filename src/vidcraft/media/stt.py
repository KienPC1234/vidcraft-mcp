"""Optional local speech-to-text (P3 extra, never a default dependency).

faster-whisper only, fully offline: the model must already be on disk — this
module never downloads weights. Missing extra or missing weights yield a
clear NEEDS_EXTRA / NEEDS_MODEL error with setup instructions, never a
traceback and never a network fetch. Device auto-selects CUDA float16 when
ctranslate2 sees a GPU, else CPU int8 (no torch needed either way).
"""
from __future__ import annotations

from pathlib import Path

from vidcraft.settings import Settings

MAX_SEC_DEFAULT = 600.0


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


def _load_model(s: Settings, model: str | None, device: str | None = None):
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
    lp = Path(str(want)).expanduser()
    if lp.exists():
        key = ("fw", f"path:{lp}", dev)
    else:
        key = ("fw", f"cached:{want}", dev)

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
                return _init_with_fallback(WhisperModel, str(lp), dev)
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
            return _init_with_fallback(WhisperModel, want, dev)
        finally:
            if _prev is None:
                _os.environ.pop("HF_HUB_OFFLINE", None)
            else:
                _os.environ["HF_HUB_OFFLINE"] = _prev

    model_obj, ref = _mc.get_or_load(key, _init)
    return model_obj, ref


def _init_with_fallback(WhisperModel, name: str, dev: str):
    """Init with compute fallback: float16 first on CUDA (fast), float32 if
    the GPU predates FP16 compute; int8 on CPU. Returns (model, ref)."""
    computes = ["float16", "float32"] if dev == "cuda" else ["int8"]
    last: Exception | None = None
    for ct in computes:
        try:
            m = WhisperModel(name, device=dev, compute_type=ct)
            tag = f"@{dev}/{ct}" if ct != computes[0] else f"@{dev}"
            return m, f"{name}{tag}"
        except Exception as e:  # noqa: BLE001 — try the next compute type
            last = e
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


def _pick_engine(explicit: str | None) -> str:
    """auto prefers the best-tested local engine; explicit names validated.

    faster-whisper (ctranslate2: CPU int8 everywhere, CUDA float16 when seen)
    is the default. whisper.cpp runs whatever the user-built binary supports
    (CPU/CUDA/Metal/OpenCL/Vulkan variants exist) — same no-download rules.
    """
    want = (explicit or "auto").strip().lower()
    if want not in ("auto", "faster-whisper", "whisper.cpp", "whispercpp", "cpp"):
        from vidcraft.domain.errors import err as _err

        raise _err("SCHEMA", "engine must be auto|faster-whisper|whisper.cpp",
                   location={"engine": explicit})
    if want in ("whisper.cpp", "whispercpp", "cpp"):
        return "whisper.cpp"
    if want == "faster-whisper":
        return "faster-whisper"
    if _has_faster_whisper():
        return "faster-whisper"
    from vidcraft.media import stt_cpp as _cpp

    try:
        _cpp.resolve_binary(None)
        return "whisper.cpp"
    except Exception:  # noqa: BLE001 — DomainError means "no binary"
        from vidcraft.domain.errors import err as _err

        raise _err("NEEDS_EXTRA", "No local STT engine: install the stt extra "
                                  "(uv sync --extra stt) for faster-whisper, or point "
                                  "WHISPER_CPP_BIN at a whisper.cpp build",
                   location={}, recoverable=True) from None


def transcribe(s: Settings, project_id: str, asset_id: str,
               model: str | None = None, language: str | None = None,
               max_sec: float = MAX_SEC_DEFAULT,
               device: str | None = None, engine: str | None = None,
               binary: str | None = None) -> dict:
    """Transcribe an ingested audio/video asset to timed cues (local only).

    device: auto (CUDA when present, else CPU) | cpu (never needs NVIDIA) |
    cuda (fails loudly without a GPU). Tiny models run realtime-ish on CPU.
    engine: auto | faster-whisper | whisper.cpp (Vulkan-capable builds exist;
    point WHISPER_CPP_BIN at one). No engine ever downloads weights.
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
    eng = _pick_engine(engine)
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
        if eng == "whisper.cpp":
            from vidcraft.media import stt_cpp as _cpp

            rep = _cpp.transcribe_wav(s, wav, model or s.whisper_model or "tiny",
                                      language, binary, duration)
            # whisper.cpp -oj emits segment timings only (no word tokens on
            # long-stable flags); word timings need the faster-whisper engine.
            for c in rep.get("cues", []) or []:
                c.setdefault("words", [])
            rep["words"] = 0
            rep["note"] = (rep.get("note", "") + " word timings need engine=faster-whisper."
                           ).strip()
        else:
            model_obj, model_ref = _load_model(s, model, device)
            segments, _ = model_obj.transcribe(wav, language=language or None,
                                               beam_size=5, vad_filter=True,
                                               word_timestamps=True)
            cues = []
            for sg in segments:
                text = (sg.text or "").strip()
                st, en = int(round(sg.start * 1000.0)), int(round(sg.end * 1000.0))
                if not text or en <= st:
                    continue
                words = []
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
                cues.append({"start_ms": st, "end_ms": en, "text": text,
                             "words": words})
            rep = {"cues": cues, "model": model_ref,
                   "backend": _pick_device(device)[0],
                   "words": sum(len(c.get("words", [])) for c in cues)}
        rep["asset_id"] = asset_id
        rep["engine"] = eng
        rep["language"] = language or "auto"
        rep.setdefault("note", "machine transcript, unverified — review before captioning")
        return rep

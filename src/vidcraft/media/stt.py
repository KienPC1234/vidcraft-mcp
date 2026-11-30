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


def _pick_device() -> tuple[str, str]:
    """Prefer CUDA float16 when ctranslate2 sees a GPU, else CPU int8."""
    try:
        import ctranslate2

        if int(ctranslate2.get_cuda_device_count() or 0) > 0:
            return "cuda", "float16"
    except Exception:  # noqa: BLE001
        pass
    return "cpu", "int8"


def _load_model(s: Settings, model: str | None):
    try:
        import faster_whisper  # noqa: F401
    except ImportError as e:
        from vidcraft.domain.errors import err as _err

        raise _err("NEEDS_EXTRA", "Speech-to-text needs the optional stt extra "
                                  "(uv sync --extra stt); the editor never requires it",
                   location={}, recoverable=True,
                   suggestions=[{"hint": "uv sync --extra stt, then retry"}]) from e
    from faster_whisper import WhisperModel

    want = model or s.whisper_model or "tiny"
    device, compute = _pick_device()
    # local path wins; otherwise only an already-cached checkpoint is used.
    # faster-whisper would download from the Hub on first use — we refuse to
    # trigger that implicitly (license-by-design + offline-first).
    if Path(str(want)).expanduser().exists():
        return WhisperModel(str(Path(str(want)).expanduser()), device=device,
                            compute_type=compute), f"path:{want}@{device}"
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
        except Exception:  # noqa: BLE001 — cache unreadable means not cached
            cached = False
    else:
        from vidcraft.domain.errors import err as _err

        raise _err("NEEDS_EXTRA", "Model check needs huggingface_hub (ships with the stt extra)",
                   location={}, recoverable=True) from None
    if not cached:
        from vidcraft.domain.errors import err as _err

        raise _err("NEEDS_MODEL", f"Whisper model '{want}' is not on disk; "
                                  "VIDCraft never downloads weights implicitly",
                   location={"model": want}, recoverable=True,
                   suggestions=[{"hint": "set WHISPER_MODEL to a local faster-whisper "
                                         "directory, or pre-fetch the checkpoint once "
                                         "with your own tooling"}])
    return WhisperModel(want, device=device, compute_type=compute), f"cached:{want}@{device}"


def transcribe(s: Settings, project_id: str, asset_id: str,
               model: str | None = None, language: str | None = None,
               max_sec: float = MAX_SEC_DEFAULT) -> dict:
    """Transcribe an ingested audio/video asset to timed cues (local only)."""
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
    model_obj, model_ref = _load_model(s, model)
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
        segments, _ = model_obj.transcribe(wav, language=language or None,
                                           beam_size=5, vad_filter=True)
        cues = [{"start_ms": int(round(sg.start * 1000.0)),
                 "end_ms": int(round(sg.end * 1000.0)),
                 "text": (sg.text or "").strip()}
                for sg in segments]
    cues = [c for c in cues if c["text"] and c["end_ms"] > c["start_ms"]]
    return {"asset_id": asset_id, "cues": cues, "model": model_ref,
            "language": language or "auto",
            "note": "machine transcript, unverified — review before captioning"}

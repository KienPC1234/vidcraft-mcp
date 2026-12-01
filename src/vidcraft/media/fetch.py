"""Explicit model fetch (opt-in only, never implicit).

License-by-design stays: the editor NEVER downloads weights on its own
(transcribe/embed refuse with NEEDS_MODEL). This module is the one blessed
exception — it runs only when the human/agent explicitly calls
`vidcraft models fetch`, logs exactly what was fetched, and records the
license the user accepted by running it.

Supported:
- STT (faster-whisper / ctranslate2): tiny, base, small, medium, large-v3.
  Source: Hugging Face `Systran/faster-whisper-*`. License: MIT (code) +
  Whisper model weights follow OpenAI Whisper MIT terms; user verifies.
- CLIP (open-clip ViT-B-32): laion2b_s34b_b79k checkpoint.
  Source: Hugging Face `laion/CLIP-ViT-B-32-laion2B-s34B-b79K`.
  License: MIT (code) + LAION checkpoint terms; user verifies.
- Detection (Ultralytics YOLO): yolov8n.
  Source: pinned Ultralytics release asset. License: AGPL-3.0 (weights +
  code), compatible with this project's AGPL-3.0-only license.

Network use is confined here (plus provider key tests). No other module
may fetch.
"""
from __future__ import annotations

from pathlib import Path

STT_REPO = "Systran/faster-whisper-{}"
STT_MODELS = ("tiny", "base", "small", "medium", "large-v3")
CLIP_REPO = "laion/CLIP-ViT-B-32-laion2B-s34B-b79K"
CLIP_FILE = "open_clip_pytorch_model.bin"


def status() -> dict:
    """Report which optional engines/models are present (no network)."""
    out: dict = {"stt_engine": None, "clip": None}
    try:
        import importlib.util as _ilu

        out["stt_engine"] = ("faster-whisper"
                             if _ilu.find_spec("faster_whisper") is not None
                             else None)
    except Exception:  # noqa: BLE001
        out["stt_engine"] = None
    try:
        from huggingface_hub import scan_cache_dir  # type: ignore

        repos = {str(r.repo_id) for r in scan_cache_dir().repos}
        out["stt_cached"] = sorted(r for r in repos if "faster-whisper" in r)
        out["clip_cached"] = sorted(r for r in repos if "CLIP-ViT-B-32" in r)
    except Exception:  # noqa: BLE001
        out["stt_cached"] = []
        out["clip_cached"] = []
    try:
        from vidcraft.media.detect import cache_dir  # noqa: PLC0415

        out["detect_cached"] = sorted(p.name for p in cache_dir().glob("*.pt"))
    except Exception:  # noqa: BLE001
        out["detect_cached"] = []
    return out


def fetch_detect(model: str = "yolov8n") -> dict:
    """Download one YOLO checkpoint with explicit user consent.

    Pinned release asset over plain HTTPS (urllib, timeout, size floor, sha256
    receipt). The file is validated by loading it through ultralytics when
    the package is present; otherwise the receipt records bytes + hash and
    loading is deferred to first use (which fails loudly if corrupt).
    """
    from vidcraft.media.detect import DETECT_ASSETS, cache_dir

    if model not in DETECT_ASSETS:
        from vidcraft.domain.errors import err as _err

        raise _err("SCHEMA", f"detect model must be one of {list(DETECT_ASSETS)}",
                   location={"model": model})
    spec = DETECT_ASSETS[model]
    dest_dir = cache_dir()
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{model}.pt"
    import hashlib
    import urllib.request

    req = urllib.request.Request(spec["url"],
                                 headers={"User-Agent": "vidcraft-models-fetch/1.0"})
    digest = hashlib.sha256()
    size = 0
    try:
        with urllib.request.urlopen(req, timeout=300) as r, \
                open(dest, "wb") as f:
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
                digest.update(chunk)
                size += len(chunk)
    except Exception as e:  # noqa: BLE001 — network trouble is a plain error
        try:
            dest.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass
        raise RuntimeError(f"detect fetch failed: {e}") from e
    if size < 1_000_000:
        dest.unlink(missing_ok=True)
        raise RuntimeError(f"detect fetch too small ({size} bytes); "
                           "release asset may have moved")
    receipt = {"model": model, "url": spec["url"], "path": str(dest),
               "sha256": digest.hexdigest(), "bytes": size,
               "license_note": f"YOLO weights: {spec['license']}; user verifies"}
    try:
        (dest_dir / f"{model}.receipt.json").write_text(
            __import__("json").dumps(receipt, indent=2), encoding="utf-8")
    except Exception:  # noqa: BLE001 — receipt is advisory
        pass
    try:
        from ultralytics import YOLO  # noqa: PLC0415

        YOLO(str(dest))  # validates the checkpoint format now, loudly
        receipt["validated"] = True
    except ImportError:
        receipt["validated"] = False
        receipt["note"] = ("ultralytics not installed; checkpoint saved, "
                           "format checked on first use")
    return receipt


def fetch_stt(model: str = "tiny") -> dict:
    """Download one faster-whisper checkpoint with explicit user consent."""
    if model not in STT_MODELS:
        from vidcraft.domain.errors import err as _err

        raise _err("SCHEMA", f"STT model must be one of {list(STT_MODELS)}",
                   location={"model": model})
    try:
        from huggingface_hub import snapshot_download  # type: ignore
    except ImportError as e:
        from vidcraft.domain.errors import err as _err

        raise _err("NEEDS_EXTRA", "Fetching needs the stt extra "
                                  "(uv sync --extra stt)",
                   location={}, recoverable=True) from e
    dest = snapshot_download(repo_id=STT_REPO.format(model))
    return {"model": model, "repo": STT_REPO.format(model),
            "path": dest,
            "license_note": "Whisper weights: verify OpenAI Whisper MIT terms; "
                            "faster-whisper code is MIT"}


def fetch_clip() -> dict:
    """Download the default CLIP ViT-B-32 checkpoint (explicit consent)."""
    try:
        from huggingface_hub import hf_hub_download  # type: ignore
    except ImportError as e:
        from vidcraft.domain.errors import err as _err

        raise _err("NEEDS_EXTRA", "Fetching needs the vision extra "
                                  "(uv sync --extra vision)",
                   location={}, recoverable=True) from e
    dest = hf_hub_download(repo_id=CLIP_REPO, filename=CLIP_FILE)
    return {"repo": CLIP_REPO, "file": CLIP_FILE, "path": str(Path(dest)),
            "license_note": "LAION checkpoint terms apply; open-clip code is MIT"}
